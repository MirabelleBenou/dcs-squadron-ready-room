"""Lot « La connexion de secours » (R325) -- deux portes de secours quand la
connexion par Discord (OAuth) ne passe pas :

- la commande `/readyroom`, tapée dans le serveur Discord de l'escadre : le
  pilote reçoit, visible de lui seul, un lien d'entrée valable 5 minutes, une
  seule fois ; son identité et ses rôles viennent de l'interaction, signée par
  Discord (`discord_rsvp.discord_interactions`) ;
- le lien émis par un administrateur au Centre de Commandement, pour un membre
  connu : valable 24 heures, une seule fois, droits lus sur le profil.

Le jeton voyage dans le FRAGMENT de l'URL (`/auth/lien#<jeton>`) : le
navigateur ne l'envoie jamais au serveur, il n'apparaît ni dans les journaux
d'accès ni dans un `Referer`, et un robot d'aperçu qui visite l'URL ne le
consomme pas. Seule son empreinte (SHA-256) est stockée (`login_links`).

Ce module ne change pas le flux OAuth : le prédicat de la porte s'y réécrit à
l'identique (administrateur d'abord, puis rôles ∩ `_app_access_role_ids`),
comme le clic RSVP le fait déjà.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from datetime import datetime, timedelta, timezone
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import agent as agent_mod
from app import discord_etat, taches
from app.auth import _app_access_role_ids, _ouvrir_session, acces_serveur_ouvert, has_app_access
from app.command import journal
from app.config import settings
from app.db import AsyncSessionLocal, get_db
from app import langue
from app.defense import est_json, origine_autorisee
from app.models import LoginLink, Profile
from app.squadron import appliquer_roles

logger = logging.getLogger(__name__)

router = APIRouter()

DUREE_DISCORD = timedelta(minutes=5)
DUREE_ADMIN = timedelta(hours=24)


# --- Les fonctions pures -----------------------------------------------------


def nouveau_jeton() -> str:
    """Un jeton neuf : 32 octets aléatoires, alphabet URL-safe (43 caractères)."""
    return secrets.token_urlsafe(32)


def empreinte(jeton: str) -> str:
    """Le SHA-256 hexadécimal de l'UTF-8 du jeton -- ce que la base stocke."""
    return hashlib.sha256(jeton.encode("utf-8")).hexdigest()


def url_du_lien(jeton: str) -> str:
    """L'URL d'entrée : `BASE_URL` sans `/` final, `/auth/lien#`, le jeton. Le
    jeton est dans le fragment, jamais dans le chemin ni la requête."""
    return settings.BASE_URL.rstrip("/") + "/auth/lien#" + jeton


def commande_readyroom() -> dict:
    """La définition de la commande, telle que Discord la reçoit."""
    return {
        "name": "readyroom",
        "type": 1,
        # Lot « rr-public-pages-bilingues » : l'anglais par défaut, le français déclaré à Discord.
        "description": langue.DESCRIPTION_COMMANDE["en"],
        "description_localizations": {"fr": langue.DESCRIPTION_COMMANDE["fr"]},
    }


def reponse_commande(url: str, lang: str = "en") -> dict:
    """La réponse à l'interaction : un message éphémère (64) sans aperçu (4),
    avec un seul bouton lien, dans la langue de Discord de la personne."""
    t = langue.textes(lang)
    return {
        "type": 4,
        "data": {
            "flags": 68,
            "content": t["cmd_lien"],
            "components": [
                {
                    "type": 1,
                    "components": [
                        {
                            "type": 2,
                            "style": 5,
                            "label": t["cmd_bouton"],
                            "url": url,
                        }
                    ],
                }
            ],
            "allowed_mentions": {"parse": []},
        },
    }


def _ephemere(contenu: str) -> dict:
    """Une réponse éphémère simple -- jamais d'« interaction failed » côté Discord."""
    return {"type": 4, "data": {"flags": 64, "content": contenu}}


# --- L'émission --------------------------------------------------------------


async def emettre_lien(
    db: AsyncSession, profile_id: int, source: str, created_by: int | None
) -> tuple[str, datetime]:
    """Émet un lien pour `profile_id` : supprime les liens NON utilisés du même
    profil et de la même source (en émettre un annule le précédent), insère le
    nouveau (empreinte seule) et rend `(url, expires_at)`. Ne commite pas :
    l'appelant commite. L'heure est celle de Python, la même que celle de la
    consommation."""
    jeton = nouveau_jeton()
    expire = datetime.now(timezone.utc) + (
        DUREE_DISCORD if source == "discord" else DUREE_ADMIN
    )
    await db.execute(
        delete(LoginLink).where(
            LoginLink.profile_id == profile_id,
            LoginLink.source == source,
            LoginLink.used_at.is_(None),
        )
    )
    db.add(
        LoginLink(
            token_hash=empreinte(jeton),
            profile_id=profile_id,
            source=source,
            created_by=created_by,
            expires_at=expire,
        )
    )
    return url_du_lien(jeton), expire


# --- La commande /readyroom --------------------------------------------------


async def _traiter(db: AsyncSession, body: dict) -> dict:
    data = body.get("data") or {}
    t = langue.textes(langue.langue_discord(body.get("locale")))
    if data.get("name") != "readyroom":
        return _ephemere(t["cmd_inconnue"])

    member = body.get("member")
    if not member:
        # Message privé : la commande ne vaut que dans le serveur.
        return _ephemere(t["cmd_hors_serveur"])

    user = member.get("user") or {}
    user_id = int(user["id"])
    username = user["username"]
    member_role_ids = {str(r) for r in member.get("roles", [])}

    # La porte : le prédicat du login, réécrit à l'identique -- administrateur
    # d'abord, puis rôles ∩ rôles d'accès.
    allowed_role_ids = await _app_access_role_ids(db)
    if str(user_id) not in settings.admin_ids_set:
        if not (member_role_ids & allowed_role_ids):
            # Lot « L'accès de tout le serveur » : comme à la connexion, l'option laisse entrer un
            # membre sans rôle, sauf s'il n'a pas encore accepté le règlement du serveur.
            ouvert = await acces_serveur_ouvert(db)
            if not ouvert or member.get("pending"):
                logger.warning(
                    "Commande /readyroom refusée (%s) : compte Discord %s (@%s)",
                    "règlement du serveur non accepté" if ouvert else "aucun rôle d'accès",
                    user_id, username,
                )
                return _ephemere(t["cmd_reglement"] if ouvert else t["cmd_sans_acces"])

    # Le profil, comme une connexion (sans `last_login_at` : il se pose à
    # l'entrée). Nom affiché : la règle du callback.
    display_name = member.get("nick") or user.get("global_name") or username
    roles_snapshot = sorted(member_role_ids)
    stmt = pg_insert(Profile).values(
        id=user_id,
        username=username,
        global_name=display_name,
        avatar_hash=user.get("avatar"),
        roles_snapshot=roles_snapshot,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[Profile.id],
        set_={
            "username": username,
            "global_name": display_name,
            "avatar_hash": user.get("avatar"),
            "roles_snapshot": roles_snapshot,
        },
    )
    await db.execute(stmt)
    await db.commit()
    await appliquer_roles(db, user_id, member_role_ids, True)

    url, _expire = await emettre_lien(db, user_id, "discord", None)
    await db.commit()
    return reponse_commande(url, langue.langue_discord(body.get("locale")))


async def traiter_commande(db: AsyncSession, body: dict) -> dict:
    """Traite une interaction de type 2 (commande) pour `discord_interactions` :
    ne lève jamais -- toute exception imprévue se journalise et rend un
    éphémère propre."""
    try:
        return await _traiter(db, body)
    except Exception:
        logger.exception("Commande /readyroom : erreur imprévue")
        try:
            await db.rollback()
        except Exception:
            logger.exception("Commande /readyroom : annulation de la transaction impossible")
        return _ephemere(langue.textes(langue.langue_discord(body.get("locale")))["cmd_erreur"])


async def enregistrer_commande() -> None:
    """Déclare les commandes `/readyroom` puis `/rr-agent` sur le serveur de l'escadre, un `POST` chacune. Discord crée ou
    met à jour la commande de même nom : l'appel est idempotent, et rien d'autre n'est écrasé. Ne propage jamais d'exception ;
    un journal par commande. L'import de `_bot_request` est local : `discord_rsvp` importe ce module.

    Lot « /dcs et « Piloter l'agent » » (rr-v1.3.0+61) : la commande des ordres à l'agent s'enregistre à la suite de
    `/readyroom`. Lot « `/dcs` devient `/rr-agent` » (rr-v1.3.0+62) : elle s'appelle `/rr-agent`, et l'ancienne `/dcs` de notre
    application est retirée du serveur (`_retirer_commande_dcs`).

    Lot « Plusieurs serveurs DCS : Discord » : la définition de `/rr-agent` suit le nombre de serveurs ; illisible, elle
    n'est pas redéclarée (Discord garde la dernière)."""
    await _declarer([("readyroom", commande_readyroom())])
    await redeclarer_commande_agent()      # le nombre de serveurs se lit après `/readyroom`, qui peut attendre Discord
    await _retirer_commande_dcs()


async def _plusieurs_serveurs() -> bool | None:
    """Lot « Plusieurs serveurs DCS : Discord » : vrai à partir de deux serveurs non retirés ; la session se ferme avant tout
    appel à Discord. `None` quand la lecture est impossible (une ligne au journal)."""
    try:
        async with AsyncSessionLocal() as db:
            return len(await agent_mod.serveurs(db)) >= 2
    except Exception as exc:
        logger.warning("Commande /rr-agent : nombre de serveurs illisible, commande non redéclarée (%s).", type(exc).__name__)
        return None


async def _declarer(commandes: list[tuple[str, dict]]) -> None:
    """Un `POST` par commande, un journal chacune ; ne propage jamais d'exception.

    Lot « L'état chez Discord » : la réponse à `readyroom`, et à elle seule, se note (`discord_etat.noter_commande`)."""
    from app.discord_rsvp import _bot_request

    for nom, commande in commandes:
        reponse = None
        try:
            reponse = await _bot_request(
                "POST",
                f"/applications/{settings.DISCORD_CLIENT_ID}/guilds/{settings.DISCORD_GUILD_ID}/commands",
                json_body=commande,
            )
            if reponse is None:
                logger.warning("Commande /%s : pas de réponse de Discord à l'enregistrement.", nom)
            elif reponse.status_code in (200, 201):
                logger.info("Commande /%s enregistrée sur le serveur.", nom)
            else:
                logger.warning(
                    "Commande /%s : enregistrement refusé (%s) : %s",
                    nom, reponse.status_code, reponse.text[:300],
                )
        except Exception:
            logger.exception("Commande /%s : erreur à l'enregistrement", nom)
        if nom == "readyroom":
            discord_etat.noter_commande(reponse)


# Un verrou par boucle d'évènements (l'App n'en a qu'une) : un `asyncio.Lock` qui a fait attendre reste lié à sa boucle.
_VERROUS_AGENT: WeakKeyDictionary = WeakKeyDictionary()


def _verrou_agent() -> asyncio.Lock:
    return _VERROUS_AGENT.setdefault(asyncio.get_running_loop(), asyncio.Lock())


async def redeclarer_commande_agent() -> None:
    """Lot « Plusieurs serveurs DCS : Discord » : le seul chemin qui déclare `/rr-agent` -- au démarrage, après un réglage,
    au passage de un à deux serveurs et de deux à un. Sous le verrou, le nombre de serveurs se lit puis la commande part :
    la dernière déclaration reçue par Discord n'est jamais périmée. Ne propage jamais d'exception."""
    from app.agent_discord import commande_dcs

    try:
        async with _verrou_agent():
            plusieurs = await _plusieurs_serveurs()
            if plusieurs is not None:
                await _declarer([("rr-agent", commande_dcs(plusieurs))])
    except Exception:
        logger.exception("Commande /rr-agent : erreur à la déclaration")


def lancer_redeclaration_agent() -> None:
    """La redéclaration en tâche de fond, jamais attendue : sous les conditions du démarrage (bot et clé publique
    renseignés, hors mode démo)."""
    if settings.bot_token_present and settings.DISCORD_PUBLIC_KEY and not settings.MODE_DEMO:
        taches.lancer(redeclarer_commande_agent())


async def _retirer_commande_dcs() -> None:
    """Lot « `/dcs` devient `/rr-agent` » (rr-v1.3.0+62) : retire du serveur l'ancienne commande `dcs` de notre application.
    Un `GET` de la liste des commandes de l'application sur le serveur, puis un `DELETE` par entrée dont le nom est `dcs` --
    jamais un autre nom, jamais le `PUT` qui remplace toute la liste. Ne propage jamais d'exception : un échec se journalise
    (`warning`), un retrait réussi aussi (`info`)."""
    from app.discord_rsvp import _bot_request

    base = f"/applications/{settings.DISCORD_CLIENT_ID}/guilds/{settings.DISCORD_GUILD_ID}/commands"
    try:
        reponse = await _bot_request("GET", base)
        if reponse is None:
            logger.warning("Commande /dcs : pas de réponse de Discord à la lecture des commandes.")
            return
        if reponse.status_code != 200:
            logger.warning("Commande /dcs : lecture des commandes refusée (%s).", reponse.status_code)
            return
        liste = reponse.json()
        anciennes = [c.get("id") for c in liste if isinstance(c, dict) and c.get("name") == "dcs"] if isinstance(liste, list) else []
    except Exception as exc:
        logger.warning("Commande /dcs : lecture des commandes impossible (%s).", type(exc).__name__)
        return
    for ident in anciennes:
        if not ident:
            continue
        try:
            reponse = await _bot_request("DELETE", f"{base}/{ident}")
            if reponse is None:
                logger.warning("Commande /dcs : pas de réponse de Discord au retrait.")
            elif reponse.status_code == 204:
                logger.info("Ancienne commande /dcs retirée du serveur.")
            else:
                logger.warning("Commande /dcs : retrait refusé (%s).", reponse.status_code)
        except Exception as exc:
            logger.warning("Commande /dcs : retrait impossible (%s).", type(exc).__name__)


# --- L'entrée : POST /auth/lien ----------------------------------------------


@router.post("/auth/lien")
async def entrer_par_lien(request: Request, db: AsyncSession = Depends(get_db)):
    """Consomme un lien d'entrée et ouvre la session. Corps JSON `{"token": …}`.
    `400` corps illisible ou jeton absent · `410` lien expiré ou déjà servi ·
    `403` plus de droit de connexion (le lien reste consommé) · `204` entré.

    Lot « La défense de l'App exposée » (R7, ARC-12) : un `Content-Type` qui n'est pas
    `application/json` → `415`, avant toute lecture du corps ; un `Origin` présent
    et différent de l'origine de `BASE_URL` → `403` ; un `Origin` absent passe."""
    t = langue.textes(langue.langue_requete(request))
    if not est_json(request.headers.get("content-type")):
        raise HTTPException(status_code=415, detail=t["auth_415"])
    if not origine_autorisee(request.headers.get("origin"), settings.BASE_URL):
        raise HTTPException(status_code=403, detail=t["auth_403_origine"])
    try:
        corps = await request.json()
        jeton = corps.get("token") if isinstance(corps, dict) else None
    except ValueError:
        jeton = None
    if not isinstance(jeton, str) or not jeton.strip():
        raise HTTPException(status_code=400, detail=t["auth_400"])

    # Une seule requête atomique consomme le lien : deux entrées simultanées
    # ne peuvent pas passer toutes les deux.
    now = datetime.now(timezone.utc)
    resultat = await db.execute(
        update(LoginLink)
        .where(
            LoginLink.token_hash == empreinte(jeton),
            LoginLink.used_at.is_(None),
            LoginLink.expires_at > now,
        )
        .values(used_at=now)
        .returning(LoginLink.profile_id, LoginLink.source)
    )
    ligne = resultat.first()
    await db.commit()
    if ligne is None:
        logger.info("Lien de secours refusé : expiré, déjà servi ou inconnu")
        raise HTTPException(
            status_code=410,
            detail=t["auth_410"],
        )
    profile_id, source = ligne

    # La porte, sur le profil (rôles relevés par l'appel quotidien ou la
    # dernière connexion), sans appel à Discord.
    profile = await db.get(Profile, profile_id)
    if (
        profile is None
        or profile.archived_at is not None
        or not (
            str(profile.id) in settings.admin_ids_set
            or await has_app_access(
                db, {"id": profile.id, "roles": profile.roles_snapshot, "archive": False}
            )
        )
    ):
        logger.info(
            "Lien de secours refusé : le profil %s n'a plus le droit de connexion", profile_id
        )
        raise HTTPException(
            status_code=403,
            detail=t["auth_403_droit"],
        )

    profile.last_login_at = now
    if source == "admin":
        journal.consigner(db, {"id": profile_id}, "auth.lien_secours", toujours=True)
    await db.commit()

    _ouvrir_session(request, profile, profile.roles_snapshot, profile.squadron, now)
    logger.info("Entrée par lien de secours : profil %s, source %s", profile_id, source)
    return Response(status_code=204)
