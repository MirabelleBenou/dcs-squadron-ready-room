"""Lot « Rejoindre une escadrille depuis Discord » : « Libre », puis « Sur validation du chef ou adjoint ».

Une escadrille ouverte (`squadron.entree_discord`) se rejoint et se quitte depuis Discord. `libre` : le bot donne ou
retire son rôle. `validation` : le clic fait une demande, et le rôle n'est donné qu'à son acceptation
(`app/demandes.py`) ; la quitter se fait sans validation. Après l'écriture d'un rôle, l'App applique les rôles que
Discord dit alors du membre (`squadron.appliquer_roles`). Trois portes : les boutons d'un message publié par un
administrateur, le panneau éphémère, et la commande `/readyroom` (`connexion_secours`), dont la réponse reçoit le
panneau.

- `refus(...)` : pure, LA garde. L'écran, l'ouverture, le message et chaque clic passent par elle.
- Les clics (`clic`, préfixe `rj:v1:`, aiguillé par `discord_rsvp`) : Discord a sa réponse sous 3 s (différée), le
  travail part en tâche de fond avec sa session, puis édite `@original`. Rien du `custom_id` n'est cru : il se relit
  en base.
- Les routes du Centre (`router`, monté par `app/api.py` derrière la porte du Centre), à l'administrateur seul, sauf
  les deux routes des demandes, ouvertes au chef et à l'adjoint.
- `ecrire_role` : le SEUL endroit du code qui donne ou retire un rôle d'escadrille.

Un geste d'un même pilote à la fois (`squadron.verrou_personne`), et l'appel ne défait pas un geste fait pendant
qu'il lisait (`squadron.noter_ecriture_role`). Le message publié tient dans une ligne interne de `reglage`.

`discord_rsvp` importe ce module : son `_bot_request`, et l'appel, ne se lisent qu'à l'usage. Ce module et
`app.demandes` s'importent l'un l'autre : aucun des deux ne lit l'autre au chargement."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from functools import partial
from typing import Literal, Optional
from weakref import WeakKeyDictionary

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import demandes, discord_droits, langue, taches
from app import squadron as squadron_module
from app.auth import _app_access_role_ids, acces_serveur_ouvert, get_current_user
from app.capabilities import _amis_role_ids, _roles_amies, est_invite, is_admin
from app.command import journal
from app.config import settings
from app.db import AsyncSessionLocal, get_db
from app.models import Profile, Reglage, RoleCapability, Squadron, SquadronMembership

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/command")

PREFIXE = "rj:v1:"
# La ligne interne de `reglage` qui tient le message publié : {"salon", "message", "empreinte"} en JSON.
CLE_MESSAGE = "_rejoindre_discord"
# La ligne interne de `reglage` qui tient le rôle délégué : l'identifiant du rôle ; absente, aucun.
CLE_DELEGUE = "_rejoindre_delegue"
OUVERTES = ("libre", "validation")  # les entrées d'une escadrille ouverte à Discord
PLAFOND = 24  # escadrilles ouvertes : 25 boutons au plus sur un message, dont « Mes escadrilles »
CHOIX_MAX = 25  # choix d'un menu de Discord
APPAREILS_MAX = 60  # caractères de la liste d'appareils d'une escadrille
DESCRIPTION_MAX = 4096  # la description d'un embed de Discord
REQUETE_INVALIDE = "Requête invalide."

# --- Les permissions de Discord ----------------------------------------------
# Une constante par bit, d'après la documentation de Discord. Ce qu'un rôle ouvert à tous peut donner de plus que
# `@everyone` : les permissions ordinaires ci-dessous, et elles seules. Tout autre bit, connu ou non, est sensible.

CREATE_INSTANT_INVITE = 1 << 0
ADD_REACTIONS = 1 << 6
STREAM = 1 << 9
VIEW_CHANNEL = 1 << 10
SEND_MESSAGES = 1 << 11
EMBED_LINKS = 1 << 14
ATTACH_FILES = 1 << 15
READ_MESSAGE_HISTORY = 1 << 16
USE_EXTERNAL_EMOJIS = 1 << 18
CONNECT = 1 << 20
SPEAK = 1 << 21
USE_VAD = 1 << 25
CHANGE_NICKNAME = 1 << 26
MANAGE_ROLES = 1 << 28  # au bot, pour donner et retirer ; sensible sur un rôle d'escadrille
USE_APPLICATION_COMMANDS = 1 << 31
REQUEST_TO_SPEAK = 1 << 32
CREATE_PUBLIC_THREADS = 1 << 35
CREATE_PRIVATE_THREADS = 1 << 36
USE_EXTERNAL_STICKERS = 1 << 37
SEND_MESSAGES_IN_THREADS = 1 << 38
USE_EMBEDDED_ACTIVITIES = 1 << 39
USE_SOUNDBOARD = 1 << 42
USE_EXTERNAL_SOUNDS = 1 << 45
SEND_VOICE_MESSAGES = 1 << 46
SEND_POLLS = 1 << 49
USE_EXTERNAL_APPS = 1 << 50

ORDINAIRES = (
    CREATE_INSTANT_INVITE | ADD_REACTIONS | STREAM | VIEW_CHANNEL | SEND_MESSAGES | EMBED_LINKS | ATTACH_FILES
    | READ_MESSAGE_HISTORY | USE_EXTERNAL_EMOJIS | CONNECT | SPEAK | USE_VAD | CHANGE_NICKNAME
    | USE_APPLICATION_COMMANDS | REQUEST_TO_SPEAK | CREATE_PUBLIC_THREADS | CREATE_PRIVATE_THREADS
    | USE_EXTERNAL_STICKERS | SEND_MESSAGES_IN_THREADS | USE_EMBEDDED_ACTIVITIES | USE_SOUNDBOARD
    | USE_EXTERNAL_SOUNDS | SEND_VOICE_MESSAGES | SEND_POLLS | USE_EXTERNAL_APPS
)

# Les seules capacités de la Ready Room qu'un rôle ouvert à tous peut porter.
CAPACITES_ADMISES = frozenset({"app.access", "debrief.access", "event.create"})


# --- La garde ------------------------------------------------------------------


def refus(
    *, statut: str, role_id: Optional[str], amie: bool, capacites: set[str],
    serveur: Optional[dict] = None, rang_du_bot: Optional[int] = None, salons: Optional[list] = None,
    delegue: Optional[str] = None,
) -> Optional[str]:
    """Le premier motif qui ferme une escadrille à Discord, ou `None`. Pure.

    `serveur` : l'objet de `GET /guilds/{g}` ; `rang_du_bot` : la position du plus haut rôle du bot ; `salons` :
    ceux de `GET /guilds/{g}/channels`, dont les accords faits au rôle comptent comme les siens. Sans
    `serveur` (Discord ne répond pas), seuls les motifs lus en base se disent : un appelant qui ÉCRIT passe
    toujours un serveur relu. `delegue` : le rôle qui répond aux demandes, tel que réglé au Centre."""
    if statut != "actif":
        return "sommeil"
    if not role_id:
        return "sans_role"
    if amie:
        return "amie"
    role = None
    if serveur is not None:
        roles = {str(r.get("id")): r for r in serveur.get("roles") or []}
        role = roles.get(str(role_id))
        if role is None:
            return "role_absent"
        if role.get("managed"):
            return "role_gere"
    if delegue and str(role_id) == str(delegue):
        return "role_delegue"
    if role is not None:
        de_tous = discord_droits._entier((roles.get(str(serveur.get("id"))) or {}).get("permissions"))
        if discord_droits._entier(role.get("permissions")) & ~de_tous & ~ORDINAIRES:
            return "droits_discord"
        for salon in salons or []:
            for accord in salon.get("permission_overwrites") or []:
                if discord_droits._entier(accord.get("type")) != 0 or str(accord.get("id")) != str(role_id):
                    continue
                if discord_droits._entier(accord.get("allow")) & ~de_tous & ~ORDINAIRES:
                    return "droits_salon"
    if set(capacites) - CAPACITES_ADMISES:
        return "droits_centre"
    if role is not None and discord_droits._entier(role.get("position")) >= (rang_du_bot or 0):
        return "trop_haut"
    return None


@dataclass
class _Discord:
    """Ce qui se lit sur Discord pour juger une escadrille."""

    serveur: dict
    bot: dict
    salons: list

    @property
    def rang(self) -> int:
        positions = {str(r.get("id")): discord_droits._entier(r.get("position")) for r in self.serveur.get("roles") or []}
        return max((positions.get(str(r), 0) for r in self.bot.get("roles") or []), default=0)

    @property
    def gerer_roles(self) -> bool:
        return bool(discord_droits.permissions(self.serveur, self.bot) & MANAGE_ROLES)


async def _lire_objet(chemin: str) -> dict:
    return discord_droits._corps(await discord_droits._lire(chemin), dict)


async def _lire_discord(frais: bool = False) -> Optional[_Discord]:
    """Le serveur, le membre du bot et les salons ; `None` si Discord ne répond pas. `frais` : sans le cache de 60 s -- tout ce
    qui précède l'écriture d'un rôle."""
    try:
        if not frais:
            return _Discord(
                await discord_droits._serveur(), await discord_droits._membre_du_bot(), await discord_droits._salons(),
            )
        guilde = settings.DISCORD_GUILD_ID
        serveur = await _lire_objet(f"/guilds/{guilde}")
        bot = await _lire_objet(f"/guilds/{guilde}/members/{await discord_droits._identifiant_du_bot()}")
        salons = discord_droits._corps(await discord_droits._lire(f"/guilds/{guilde}/channels"), list)
        return _Discord(serveur, bot, salons)
    except discord_droits.DiscordIndisponible:
        return None


async def _lire_membre(uid: int) -> Optional[dict]:
    """Le membre, relu sur Discord ; `None` s'il ne se lit pas."""
    try:
        membre = await _lire_objet(f"/guilds/{settings.DISCORD_GUILD_ID}/members/{uid}")
    except discord_droits.DiscordIndisponible:
        return None
    return membre if isinstance(membre.get("roles"), list) else None


async def _escadrilles(db: AsyncSession) -> list[Squadron]:
    return list((await db.execute(select(Squadron).order_by(Squadron.id.asc()))).scalars().all())


async def _capacites(db: AsyncSession) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for role_id, capacite in (await db.execute(select(RoleCapability.role_id, RoleCapability.capability))).all():
        out.setdefault(str(role_id), set()).add(capacite)
    return out


async def lire_delegue(db: AsyncSession) -> Optional[str]:
    """Le rôle délégué tel que réglé au Centre, ou `None`."""
    return (await db.execute(select(Reglage.valeur).where(Reglage.cle == CLE_DELEGUE))).scalar_one_or_none() or None


def delegue_en_droit(delegue: Optional[str], squadrons: list[Squadron]) -> Optional[str]:
    """Le rôle délégué qui donne un droit et reçoit des demandes : `None` s'il est aussi celui d'une escadrille
    ouverte (un rôle d'escadrille changé après coup). Pure."""
    if delegue is None or any(
        sq.entree_discord in OUVERTES and str(sq.discord_role_id) == delegue for sq in squadrons
    ):
        return None
    return delegue


def _refus_de(
    sq: Squadron, capacites: dict[str, set[str]], discord: Optional[_Discord], delegue: Optional[str],
) -> Optional[str]:
    role_id = str(sq.discord_role_id) if sq.discord_role_id else None
    return refus(
        statut=sq.status, role_id=role_id, amie=bool(sq.amie), capacites=capacites.get(role_id, set()),
        serveur=discord.serveur if discord else None, rang_du_bot=discord.rang if discord else None,
        salons=discord.salons if discord else None, delegue=delegue,
    )


def _ouvertes(
    squadrons: list[Squadron], capacites: dict, discord: Optional[_Discord], delegue: Optional[str],
) -> list[Squadron]:
    """Les escadrilles ouvertes (`libre` ou `validation`) et sans refus ; aucune sans lecture de Discord : rien ne
    s'ouvre « dans le doute »."""
    if discord is None:
        return []
    return [
        sq for sq in squadrons
        if sq.entree_discord in OUVERTES and _refus_de(sq, capacites, discord, delegue) is None
    ]


# --- Les messages --------------------------------------------------------------


def _esc(texte: str) -> str:
    from app.discord_rsvp import _esc_md

    return _esc_md(texte)


def _appareils(sq: Squadron, limite: int = APPAREILS_MAX) -> str:
    liste = ", ".join(sq.aircraft or [])
    if len(liste) <= limite:
        return liste
    return liste[:limite - 1].rstrip(" ,") + "…" if limite else ""


def _mention(sq: Squadron, t: dict[str, str]) -> str:
    return t["rj_validation"] if sq.entree_discord == "validation" else t["rj_libre"]


def _libelle_bouton(sq: Squadron, t: dict[str, str]) -> str:
    """80 caractères au plus : sur validation, c'est le nom qui se coupe, jamais la mention."""
    if sq.entree_discord != "validation":
        return sq.designation[:80]
    forme = t["rj_bouton_validation"]
    return forme.format(e=sq.designation[:80 - len(forme.format(e=""))])


def payload_message(ouvertes: list[Squadron], lang: str) -> dict:
    """Le message publié : un embed, un bouton par escadrille ouverte, puis « Mes escadrilles ». Pur."""
    from app.discord_rsvp import _EMBED_COLOR

    t = langue.textes(lang)
    boutons = [
        {"type": 2, "style": 1, "label": _libelle_bouton(sq, t), "custom_id": f"{PREFIXE}j:{sq.id}"}
        for sq in ouvertes[:PLAFOND]
    ]
    # L'échappement peut doubler une liste : au plafond, elle se coupe plus court, puis disparaît.
    for limite in (APPAREILS_MAX, APPAREILS_MAX // 2, 0):
        lignes = []
        for sq in ouvertes[:PLAFOND]:
            titre = f"**{_esc(sq.designation)}**"
            appareils = _appareils(sq, limite)
            if appareils:
                titre += f" · {_esc(appareils)}"
            lignes.append(f"{titre}\n-# {_mention(sq, t)}")
        description = "\n\n".join([t["rj_intro"], *lignes])
        if len(description) <= DESCRIPTION_MAX:
            break
    boutons.append({"type": 2, "style": 2, "label": t["rj_mes"], "custom_id": f"{PREFIXE}mes"})
    return {
        "embeds": [{
            "title": t["rj_titre"],
            "description": description[:DESCRIPTION_MAX],
            "color": _EMBED_COLOR,
        }],
        "components": [{"type": 1, "components": boutons[i:i + 5]} for i in range(0, len(boutons), 5)],
        "allowed_mentions": {"parse": []},
    }


def empreinte(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _liste(noms: list[str], et: str) -> str:
    gras = [f"**{_esc(n)}**" for n in noms]
    return gras[0] if len(gras) == 1 else f"{', '.join(gras[:-1])} {et} {gras[-1]}"


def _menu(action: str, placeholder: str, options: list[dict]) -> dict:
    return {"type": 1, "components": [
        {"type": 3, "custom_id": PREFIXE + action, "placeholder": placeholder, "options": options},
    ]}


def _dedans(squadrons: list[Squadron], roles: set[str]) -> list[str]:
    """Les escadrilles actives de l'escadre dont la personne porte le rôle."""
    return [
        sq.designation for sq in squadrons
        if sq.status == "actif" and not sq.amie and sq.discord_role_id and str(sq.discord_role_id) in roles
    ]


def panneau(
    squadrons: list[Squadron], ouvertes: list[Squadron], roles: set[str], lang: str,
    attente: tuple = (), refusees: tuple = (),
) -> tuple[str, list[dict]]:
    """Le panneau : où en est la personne (ses escadrilles, ses demandes en attente, les refus de moins de 24 h),
    puis les menus « Rejoindre » et « Quitter » ; un menu sans choix ne s'affiche pas. Une escadrille déjà demandée
    n'est pas proposée ; « Quitter » porte aussi l'annulation d'une demande. Pur."""
    t = langue.textes(lang)
    dedans = _dedans(squadrons, roles)
    texte = t["rj_tu_es"].format(liste=_liste(dedans, t["rj_et"])) if dedans else t["rj_aucune"]
    for cle, liste in (("rj_attente", attente), ("rj_refusees", refusees)):
        if liste:
            texte += "\n" + t[cle].format(liste=_liste([sq.designation for sq in liste], t["rj_et"]))
    demandees = {sq.id for sq in attente}
    if not ouvertes:
        texte += "\n" + t["rj_rien"]
    a_rejoindre, a_quitter = [], []
    for sq in ouvertes:
        option = {"label": sq.designation[:100], "value": str(sq.id)}
        if str(sq.discord_role_id) in roles:
            a_quitter.append(option)
        elif sq.id not in demandees:
            mention = _mention(sq, t)[0].lower() + _mention(sq, t)[1:]
            option["description"] = " · ".join(x for x in (_appareils(sq), mention) if x)[:100]
            a_rejoindre.append(option)
    a_quitter += [
        {"label": t["rj_annuler_de"].format(e=sq.designation)[:100], "value": f"a{sq.id}"} for sq in attente
    ]
    rangees = []
    if a_rejoindre:
        rangees.append(_menu("rejoindre", t["rj_menu_rejoindre"], a_rejoindre[:CHOIX_MAX]))
    if a_quitter:
        rangees.append(_menu("quitter", t["rj_menu_quitter"], a_quitter[:CHOIX_MAX]))
    return texte, rangees


def _bouton_ouvrir(lang: str) -> dict:
    return {"type": 1, "components": [
        {"type": 2, "style": 5, "label": langue.textes(lang)["rj_ouvrir"], "url": settings.BASE_URL},
    ]}


def _entree_de_readyroom(message) -> Optional[list]:
    """Les rangées du lien d'entrée de `/readyroom`, quand le message qui porte le composant en a un."""
    if not isinstance(message, dict):
        return None
    prefixe = settings.BASE_URL.rstrip("/") + "/auth/lien#"
    gardees = [
        rangee for rangee in message.get("components") or []
        if any(str(c.get("url") or "").startswith(prefixe) for c in rangee.get("components") or [])
    ]
    return gardees or None


# --- Le geste ------------------------------------------------------------------


@dataclass
class _Issue:
    """Ce qu'un geste rend : la phrase, les rôles que Discord dit alors du membre (`None` : pas relus), le rang
    à confirmer avant de quitter, et, pour une demande, les seules rangées sous la réponse du bouton public (`None` :
    le lien d'entrée, selon la porte)."""

    texte: str
    roles: Optional[set[str]] = None
    a_confirmer: Optional[str] = None
    rangees: Optional[list] = None


async def _rang(db: AsyncSession, uid: int, sid: int) -> Optional[SquadronMembership]:
    """L'appartenance ouverte de chef ou d'adjoint, s'il y en a une."""
    ligne = (await db.execute(
        select(SquadronMembership).where(
            SquadronMembership.profile_id == uid,
            SquadronMembership.squadron_id == sid,
            SquadronMembership.ended_at.is_(None),
        )
    )).scalars().first()
    return ligne if ligne is not None and ligne.role in ("leader", "deputy") else None


async def _rendre_le_rang(db: AsyncSession, uid: int, designation: str, appartenance: SquadronMembership) -> None:
    """Le rang revient à membre AVANT que l'appartenance se ferme, et le Centre le note."""
    ancien = appartenance.role
    appartenance.role = "member"
    appartenance.role_granted_by = uid
    appartenance.role_granted_at = func.now()
    journal.consigner(
        db, {"id": uid}, f"squadron.{ancien}", objet=designation,
        lignes=journal.ecarts({"profile_id": uid}, {"profile_id": None}),
    )
    await db.commit()


async def _relire_et_appliquer(db: AsyncSession, uid: int) -> Optional[set[str]]:
    """Relit le membre sur Discord et applique CES rôles -- jamais ceux du clic : deux clics rapprochés sur deux
    escadrilles ne s'effacent pas. La fiche se crée ou se met à jour comme au clic RSVP (sans `last_login_at`).
    `None` : le membre ne se relit pas, rien n'est écrit."""
    membre = await _lire_membre(uid)
    if membre is None:
        return None
    from app import appel

    roles = {str(r) for r in membre["roles"]}
    user = membre.get("user") or {}
    fiche = {
        "username": user["username"],
        "global_name": membre.get("nick") or user.get("global_name") or user["username"],
        "avatar_hash": user.get("avatar"),
        "roles_snapshot": sorted(roles),
    }
    await db.execute(
        pg_insert(Profile).values(id=uid, **fiche).on_conflict_do_update(index_elements=[Profile.id], set_=fiche)
    )
    porte = await _app_access_role_ids(db) | await _amis_role_ids(db) | await _roles_amies(db)
    peut_entrer = appel.peut_entrer(uid, roles, porte) or (
        await acces_serveur_ouvert(db) and not membre.get("pending")
    )
    await squadron_module.appliquer_roles(db, uid, roles, peut_entrer)
    return roles


async def ecrire_role(methode: str, uid: int, role: str, motif: str) -> Optional[str]:
    """Donne (`PUT`) ou retire (`DELETE`) le rôle d'une escadrille : le SEUL endroit du code qui l'écrit. L'appelant a
    tout relu, et ne tient aucune connexion à la base. `None` : le rôle est écrit. Sinon la clé de la phrase :
    `rj_echec` (Discord refuse) ou `rj_indispo` (il se tait, et le membre relu ne dit pas que c'est fait)."""
    from app import appel, discord_rsvp

    reponse = await discord_rsvp._bot_request(
        methode, f"/guilds/{settings.DISCORD_GUILD_ID}/members/{uid}/roles/{role}", motif=motif,
    )
    # Sans réponse, le rôle a pu être écrit : l'appel en cours ne doit pas appliquer ce qu'il a lu avant.
    squadron_module.noter_ecriture_role(uid)
    statut = None if reponse is None else reponse.status_code
    if statut is None or not 200 <= statut < 300:
        logger.warning(
            "Rejoindre depuis Discord : %s du rôle %s non confirmé par Discord (status=%s) pour le membre %s",
            "don" if methode == "PUT" else "retrait", role, statut, uid,
        )
        if statut is not None and statut < 500:
            return "rj_echec"
        # Sans réponse, ou en 5xx, le rôle a pu changer : le membre le dit.
        membre = await _lire_membre(uid)
        if membre is None:
            appel.demander_appel("escadrilles")
            return "rj_indispo"
        if (role in {str(r) for r in membre["roles"]}) != (methode == "PUT"):
            return "rj_indispo"
    return None


async def _geste(
    db: AsyncSession, uid: int, sid: int, sens: str, confirme: bool, lang: str, suites: Optional[list] = None,
) -> _Issue:
    """Rejoindre (`sens == "rejoindre"`) ou quitter. Sous le verrou de la personne, tout se relit : l'escadrille en
    base, la garde sur un serveur frais, le membre sur Discord. Aucun autre rôle n'est touché. Rejoindre une
    escadrille `validation` ne donne aucun rôle : une demande, dont l'envoi s'ajoute à `suites`."""
    t = langue.textes(lang)
    async with squadron_module.verrou_personne(uid):
        sq = await db.get(Squadron, sid)
        if sq is None or sq.entree_discord not in OUVERTES:
            return _Issue(t["rj_fermee"])
        capacites, delegue = await _capacites(db), await lire_delegue(db)
        # La connexion retourne au pool avant chaque appel à Discord : des clics en nombre, sous ses limites de
        # débit, ne la gardent pas au portail.
        await db.commit()
        discord = await _lire_discord(frais=True)
        if discord is None:
            return _Issue(t["rj_indispo"])
        if _refus_de(sq, capacites, discord, delegue) is not None:
            return _Issue(t["rj_fermee"])
        membre = await _lire_membre(uid)
        if membre is None:
            return _Issue(t["rj_indispo"])
        if membre.get("pending"):
            return _Issue(t["cmd_reglement"])
        roles = {str(r) for r in membre["roles"]}
        role, designation = str(sq.discord_role_id), sq.designation
        nom = _esc(designation)
        if sens == "rejoindre" and role in roles:
            return _Issue(t["rj_deja"].format(e=nom), roles)
        if sens == "quitter" and role not in roles:
            return _Issue(t["rj_pas_dedans"].format(e=nom), roles)
        rang = await _rang(db, uid, sid) if sens == "quitter" else None
        if rang is not None and not confirme:
            cle = "rj_chef" if rang.role == "leader" else "rj_adjoint"
            return _Issue(t[cle].format(e=nom), roles, a_confirmer=rang.role)

        from app import appel

        # Juste avant d'écrire, ce que la base dit maintenant : l'escadrille, son entrée, son rôle, les capacités, le
        # rôle délégué. La garde se rejoue sur le serveur déjà lu ; entre elle et l'écriture, le seul `commit`.
        sq = await db.get(Squadron, sid, populate_existing=True)
        if (
            sq is None or sq.entree_discord not in OUVERTES or str(sq.discord_role_id) != role
            or _refus_de(sq, await _capacites(db), discord, await lire_delegue(db)) is not None
        ):
            return _Issue(t["rj_fermee"])
        # Un rôle ne se donne ici qu'à une entrée `libre` ; `validation` : une demande, jamais le rôle.
        if sens == "rejoindre" and sq.entree_discord != "libre":
            return await _demander(db, uid, sid, role, membre, roles, lang, suites)
        await db.commit()
        echec = await ecrire_role(
            "PUT" if sens == "rejoindre" else "DELETE", uid, role, f"Ready Room : {designation}",
        )
        if echec is not None:
            return _Issue(t[echec])

        fait = "rj_dedans" if sens == "rejoindre" else "rj_sorti"
        attendus = roles | {role} if sens == "rejoindre" else roles - {role}
        try:
            if rang is not None:
                await _rendre_le_rang(db, uid, designation, rang)
            relus = await _relire_et_appliquer(db, uid)
        except Exception:
            # Le rôle est écrit : ne pas le dire refusé. L'appel reprendra.
            logger.exception("Rejoindre depuis Discord : rôle écrit, application en échec pour le membre %s", uid)
            await db.rollback()
            relus = None
        if relus is None:
            appel.demander_appel("escadrilles")
            return _Issue(t[fait + "_retard"].format(e=nom), attendus)
        return _Issue(t[fait].format(e=nom), relus)


async def _demander(
    db: AsyncSession, uid: int, sid: int, role: str, membre: dict, roles: set[str], lang: str,
    suites: Optional[list],
) -> _Issue:
    """La demande d'entrée d'un clic, sous le verrou de la personne. Les destinataires sont prévenus après la réponse
    (`suites`)."""
    t = langue.textes(lang)
    user = membre.get("user") or {}
    nom = membre.get("nick") or user.get("global_name") or user.get("username") or str(uid)
    # Ce que l'envoi doit savoir se lit avant la demande : rien ne se lit entre son `commit` et l'ajout à `suites`.
    deja = _dedans(await _escadrilles(db), roles)
    issue = await demandes.creer(db, uid, sid, role, nom, lang)
    if issue.cle == "rj_fermee":
        return _Issue(t["rj_fermee"])
    texte = t[issue.cle].format(e=_esc(issue.designation), quand=issue.quand)
    if issue.demande is None:   # déjà en attente, ou trop tôt : la phrase, rien de plus
        return _Issue(texte, roles, rangees=[])
    if suites is not None:
        suites.append(partial(demandes.prevenir, issue.demande, deja, membre.get("joined_at")))
    annuler = {"type": 2, "style": 2, "label": t["rj_annuler"], "custom_id": f"{PREFIXE}an:{sid}"}
    return _Issue(texte, roles, rangees=[{"type": 1, "components": [annuler]}])


async def _passe_la_porte(db: AsyncSession, uid: int, roles: set[str], pending: bool) -> bool:
    """Le bouton « Ouvrir la Ready Room » : seulement à qui passe la porte. Ne lève jamais (le résultat prime)."""
    try:
        if str(uid) in settings.admin_ids_set or roles & await _app_access_role_ids(db):
            return True
        return not pending and await acces_serveur_ouvert(db)
    except Exception:
        logger.exception("Rejoindre depuis Discord : porte illisible")
        await db.rollback()
        return False


async def _contenu_du_panneau(
    db: AsyncSession, uid: int, roles: set[str], lang: str,
) -> Optional[tuple[str, list[dict]]]:
    """`None` quand le panneau ne se calcule pas : le résultat d'un geste se dit quand même."""
    try:
        await db.commit()  # aucune connexion tenue pendant la lecture de Discord
        discord = await _lire_discord()
        if discord is None:
            return None
        squadrons = await _escadrilles(db)
        ouvertes = _ouvertes(squadrons, await _capacites(db), discord, await lire_delegue(db))
        attente, refusees = await demandes.pour_panneau(db, uid, squadrons)
        return panneau(squadrons, ouvertes, roles, lang, attente, refusees)
    except Exception:
        logger.exception("Rejoindre depuis Discord : panneau en échec")
        await db.rollback()
        return None


async def _repondre(
    db: AsyncSession, action: str, sid: Optional[int], member: dict, message, lang: str,
    suites: Optional[list] = None,
) -> dict:
    """La réponse finale d'un clic : `{"content", "components"}`. Ce qui se fait après elle (prévenir, refermer des
    messages privés) s'ajoute à `suites`."""
    t = langue.textes(lang)
    uid = int(member["user"]["id"])
    roles = {str(r) for r in member.get("roles") or []}
    pending = bool(member.get("pending"))
    issue = None
    if action in ("j", "rejoindre"):
        issue = await _geste(db, uid, sid, "rejoindre", False, lang, suites)
    elif action in ("quitter", "ok"):
        issue = await _geste(db, uid, sid, "quitter", action == "ok", lang)
    elif action in ("an", "annuler"):
        issue = _Issue(await demandes.annuler(db, uid, sid, lang, suites))
    if action == "an":   # le bouton sous la réponse du bouton public : la phrase seule
        if issue.texte == t["rj_indispo"]:
            return {"content": issue.texte}   # rien n'a changé : le bouton reste
        return {"content": issue.texte, "components": []}
    if issue is not None and issue.roles is not None:
        roles = issue.roles

    if action == "j":
        # Le bouton du message public : le résultat seul, et le lien pour qui passe la porte ; une demande a ses
        # propres rangées.
        if issue.rangees is not None:
            return {"content": issue.texte, "components": issue.rangees}
        ouvre = await _passe_la_porte(db, uid, roles, pending)
        return {"content": issue.texte, "components": [_bouton_ouvrir(lang)] if ouvre else []}

    if issue is not None and issue.a_confirmer:
        choix = {"type": 1, "components": [
            {"type": 2, "style": 4, "label": t["rj_quitter"], "custom_id": f"{PREFIXE}ok:{sid}"},
            {"type": 2, "style": 2, "label": t["rj_rester"], "custom_id": f"{PREFIXE}non"},
        ]}
        entree = _entree_de_readyroom(message)
        if entree:
            return {"content": f"{t['cmd_lien']}\n\n{issue.texte}", "components": [*entree, choix]}
        return {"content": issue.texte, "components": [choix]}

    # Le panneau se redessine, le résultat en tête ; le lien d'entrée de `/readyroom` reste au-dessus de lui.
    rendu = await _contenu_du_panneau(db, uid, roles, lang)
    parties = [issue.texte] if issue is not None else []
    rangees: list[dict] = []
    entree = _entree_de_readyroom(message)
    if entree:
        parties.insert(0, t["cmd_lien"])
        rangees += entree
    if rendu is not None:
        parties.append(rendu[0])
        rangees += rendu[1]
    elif issue is None:
        parties.append(t["rj_indispo"])
    if not entree and issue is not None and await _passe_la_porte(db, uid, roles, pending):
        rangees.append(_bouton_ouvrir(lang))
    return {"content": "\n\n".join(parties), "components": rangees[:5]}


async def _editer(jeton: str, donnees: dict) -> None:
    """Édite la réponse d'une interaction par son jeton. Un 404 (la réponse n'est pas encore posée chez Discord) se
    réessaie une fois ; tout échec laisse une ligne au journal, sans le jeton."""
    from app.discord_rsvp import _bot_request

    for essai in (1, 2):
        reponse = await _bot_request(
            "PATCH", f"/webhooks/{settings.DISCORD_CLIENT_ID}/{jeton}/messages/@original",
            json_body={**donnees, "allowed_mentions": {"parse": []}},
        )
        statut = None if reponse is None else reponse.status_code
        if statut != 404 or essai == 2:
            break
        await asyncio.sleep(1)
    if statut is None or not 200 <= statut < 300:
        logger.warning("Rejoindre depuis Discord : réponse d'un clic non éditée (status=%s)", statut)


async def _travail(jeton: str, action: str, sid: Optional[int], member: dict, message, lang: str) -> None:
    """La tâche de fond d'un clic. Ne lève jamais, et finit toujours par une réponse lisible."""
    suites: list = []
    try:
        try:
            async with AsyncSessionLocal() as db:
                donnees = await _repondre(db, action, sid, member, message, lang, suites)
        except Exception:
            logger.exception("Rejoindre depuis Discord : clic en échec")
            donnees = {"content": langue.textes(lang)["rj_echec"], "components": []}
        await _editer(jeton, donnees)
    except Exception:
        logger.exception("Rejoindre depuis Discord : réponse non éditée")
    finally:
        # Après la réponse à la personne, en tâche de fond.
        for suite in suites:
            taches.lancer(suite())


_ID = r"[1-9][0-9]{0,8}"
_ID_DEMANDE = r"[1-9][0-9]{0,17}"


def _lire_custom_id(data: dict) -> Optional[tuple[str, Optional[int]]]:
    """(action, escadrille) d'un composant du lot, ou `None`."""
    reste = str(data.get("custom_id") or "")[len(PREFIXE):]
    if reste in ("mes", "non"):
        return reste, None
    trouve = re.fullmatch(rf"(j|ok|an):({_ID})", reste) or re.fullmatch(rf"(acc|ref):({_ID_DEMANDE})", reste)
    if trouve:
        return trouve.group(1), int(trouve.group(2))
    if reste in ("rejoindre", "quitter"):
        valeurs = data.get("values")
        if isinstance(valeurs, list) and len(valeurs) == 1:
            if re.fullmatch(_ID, str(valeurs[0])):
                return reste, int(valeurs[0])
            # « Quitter » porte aussi l'annulation d'une demande : `a` puis l'escadrille.
            if reste == "quitter" and re.fullmatch(f"a{_ID}", str(valeurs[0])):
                return "annuler", int(valeurs[0][1:])
    return None


async def clic(db: AsyncSession, body: dict) -> dict:
    """Un composant `rj:v1:` : la réponse immédiate à Discord ; le travail part en tâche de fond. Un clic en message
    privé porte `user`, ni `member` ni `guild_id` : « Accepter » et « Refuser » s'admettent là, et là seulement."""
    lang = langue.langue_discord(body.get("locale"))
    member = body.get("member")
    lu = _lire_custom_id(body.get("data") or {})
    jeton = body.get("token")
    invalide = {"type": 4, "data": {"flags": 64, "content": REQUETE_INVALIDE}}
    if lu is None or not jeton:
        return invalide
    action, sid = lu
    if action in ("acc", "ref"):
        user = body.get("user")
        if member or body.get("guild_id") or not isinstance(user, dict) or not str(user.get("id") or "").isdigit():
            return invalide
        reponse = "acceptee" if action == "acc" else "refusee"
        taches.lancer(demandes.travail_mp(jeton, sid, reponse, user, lang))
        return {"type": 6}
    if not member or not (member.get("user") or {}).get("id"):
        return invalide
    if member.get("pending"):
        return {"type": 4, "data": {"flags": 64, "content": langue.textes(lang)["cmd_reglement"]}}
    taches.lancer(_travail(jeton, action, sid, member, body.get("message"), lang))
    # Un bouton du message public ouvre une réponse à soi ; un composant du panneau le redessine.
    return {"type": 5, "data": {"flags": 64}} if action in ("j", "mes") else {"type": 6}


# --- /readyroom ------------------------------------------------------------------


async def _completer_readyroom(
    jeton: str, uid: int, roles: set[str], lang: str, contenu: str, composants: list,
) -> None:
    """Ajoute le panneau sous la réponse de `/readyroom`, qui reste telle quelle. Aucune escadrille ouverte : rien,
    et aucun appel à Discord. Un échec laisse le lien d'entrée. Ne lève jamais."""
    try:
        async with AsyncSessionLocal() as db:
            ouverte = (await db.execute(
                select(Squadron.id).where(Squadron.entree_discord.in_(OUVERTES)).limit(1)
            )).first()
            if ouverte is None:
                return
            await db.commit()  # aucune connexion tenue pendant la lecture de Discord
            discord = await _lire_discord()
            squadrons = await _escadrilles(db)
            ouvertes = _ouvertes(squadrons, await _capacites(db), discord, await lire_delegue(db))
            if not ouvertes:
                return
            attente, refusees = await demandes.pour_panneau(db, uid, squadrons)
            texte, rangees = panneau(squadrons, ouvertes, roles, lang, attente, refusees)
        donnees = {"content": f"{contenu}\n\n{texte}", "components": (composants + rangees)[:5]}
        await _editer(jeton, donnees)
    except Exception:
        logger.exception("Rejoindre depuis Discord : panneau de /readyroom en échec")


def apres_readyroom(body: dict, reponse: dict) -> None:
    """Après la réponse de `/readyroom` : lance l'ajout du panneau. Un membre `pending` n'a que la réponse."""
    member = body.get("member")
    jeton = body.get("token")
    if (body.get("data") or {}).get("name") != "readyroom" or not member or member.get("pending") or not jeton:
        return
    donnees = reponse.get("data") or {}
    uid = int((member.get("user") or {}).get("id") or 0)
    taches.lancer(_completer_readyroom(
        jeton, uid, {str(r) for r in member.get("roles") or []}, langue.langue_discord(body.get("locale")),
        donnees.get("content") or "", list(donnees.get("components") or []),
    ))


# --- Les routes du Centre ----------------------------------------------------------

# Un verrou par boucle d'évènements (l'App n'en a qu'une) : un réglage à la fois.
_VERROUS: WeakKeyDictionary = WeakKeyDictionary()


def _verrou() -> asyncio.Lock:
    return _VERROUS.setdefault(asyncio.get_running_loop(), asyncio.Lock())


class EntreePayload(BaseModel):
    entree: Literal["fermee", "libre", "validation"]


class MessagePayload(BaseModel):
    salon: str


class DeleguePayload(BaseModel):
    role: Optional[str]   # obligatoire au corps ; `null` : aucun


class ReponsePayload(BaseModel):
    reponse: Literal["acceptee", "refusee"]


def _admin_seul(user: dict) -> None:
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")


def _bot_pret() -> bool:
    return bool(settings.bot_token_present and settings.DISCORD_PUBLIC_KEY)


def _erreur(code: str, statut: int = 409) -> HTTPException:
    return HTTPException(status_code=statut, detail={"code": code})


def _salons_ecrivables(discord: _Discord) -> list[dict]:
    """Les salons texte où le bot peut voir, écrire et poser un embed."""
    besoin = VIEW_CHANNEL | SEND_MESSAGES | EMBED_LINKS
    salons = [
        s for s in discord.salons
        if s.get("type") == 0 and discord_droits.permissions(discord.serveur, discord.bot, s) & besoin == besoin
    ]
    salons.sort(key=lambda s: (discord_droits._entier(s.get("position")), str(s.get("id"))))
    return [{"id": str(s.get("id")), "nom": s.get("name") or str(s.get("id"))} for s in salons]


async def _lire_message(db: AsyncSession) -> Optional[dict]:
    valeur = (await db.execute(select(Reglage.valeur).where(Reglage.cle == CLE_MESSAGE))).scalar_one_or_none()
    if not valeur:
        return None
    try:
        ligne = json.loads(valeur)
    except ValueError:
        return None
    return ligne if isinstance(ligne, dict) and ligne.get("salon") and ligne.get("message") else None


def _choix_delegue(discord: _Discord, squadrons: list[Squadron]) -> list[dict]:
    """Les rôles qui peuvent répondre aux demandes : ni `@everyone`, ni un rôle géré, ni celui d'une escadrille
    ouverte."""
    pris = {str(sq.discord_role_id) for sq in squadrons if sq.entree_discord in OUVERTES and sq.discord_role_id}
    choix = [
        {"id": str(r.get("id")), "nom": r.get("name") or str(r.get("id"))}
        for r in discord.serveur.get("roles") or []
        if str(r.get("id")) != str(discord.serveur.get("id")) and not r.get("managed") and str(r.get("id")) not in pris
    ]
    choix.sort(key=lambda c: (c["nom"].casefold(), c["id"]))
    return choix


def _nom_et_roles_du_bot(discord: _Discord) -> tuple[Optional[str], list[str]]:
    """Le nom du bot sur le serveur et ses rôles, du plus haut au plus bas."""
    user = discord.bot.get("user") or {}
    nom = discord.bot.get("nick") or user.get("global_name") or user.get("username")
    roles = {str(r.get("id")): r for r in discord.serveur.get("roles") or []}
    siens = [roles[str(r)] for r in discord.bot.get("roles") or [] if str(r) in roles]
    siens.sort(key=lambda r: discord_droits._entier(r.get("position")), reverse=True)
    return nom, [r.get("name") or str(r.get("id")) for r in siens]


@router.get("/rejoindre")
async def get_rejoindre(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """L'état du réglage. Discord muet n'est jamais un 5xx : `discord: "injoignable"`, et ce qui se lit chez lui
    vaut `null`."""
    _admin_seul(user)
    await db.commit()  # aucune connexion tenue pendant la lecture de Discord
    discord = await _lire_discord() if settings.bot_token_present else None
    salons = _salons_ecrivables(discord) if discord is not None else []
    squadrons = await _escadrilles(db)
    capacites = await _capacites(db)
    ouvert = await acces_serveur_ouvert(db)
    delegue = await lire_delegue(db)
    en_droit = delegue_en_droit(delegue, squadrons)

    ligne = await _lire_message(db)
    etat = "aucun"
    if ligne is not None:
        etat = "publie"
        if discord is not None:
            aujourdhui = payload_message(_ouvertes(squadrons, capacites, discord, delegue), settings.digest_locale)
            if empreinte(aujourdhui) != ligne.get("empreinte"):
                etat = "perime"

    escadrilles = []
    for sq in squadrons:
        siennes = capacites.get(str(sq.discord_role_id), set()) if sq.discord_role_id else set()
        savoir = [
            mot for mot, vrai in (
                ("app", "app.access" in siennes),
                ("escadre", "debrief.access" in siennes),
                ("creer", "event.create" in siennes),
                ("sans_acces", bool(sq.discord_role_id) and "app.access" not in siennes and not ouvert),
                ("reserve", bool(sq.reserve)),
            ) if vrai
        ]
        escadrilles.append({
            "id": sq.id, "designation": sq.designation, "entree": sq.entree_discord,
            "refus": _refus_de(sq, capacites, discord, delegue), "savoir": savoir,
            "demandes": await demandes.resume(db, sq.id, en_droit) if sq.entree_discord == "validation" else None,
        })

    nom_bot, roles_bot = _nom_et_roles_du_bot(discord) if discord is not None else (None, None)
    choix = _choix_delegue(discord, squadrons) if discord is not None else []
    noms_roles = {str(r.get("id")): r.get("name") for r in discord.serveur.get("roles") or []} if discord else {}
    if delegue is None:
        valable = None
    elif delegue != en_droit:
        valable = False
    else:   # Discord muet : on ne sait pas
        valable = None if discord is None else delegue in {c["id"] for c in choix}

    return {
        "bot": {
            "pret": _bot_pret(),
            "discord": "ok" if discord is not None else "injoignable",
            "gerer_roles": discord.gerer_roles if discord is not None else None,
            "nom": nom_bot,
            "roles": roles_bot,
        },
        "delegue": {"role": delegue, "nom": noms_roles.get(delegue), "valable": valable, "choix": choix},
        "salons": salons,
        "message": {"etat": etat, "salon": ligne["salon"] if ligne else None},
        "escadrilles": escadrilles,
    }


@router.put("/squadrons/{squadron_id}/entree")
async def put_entree(
    squadron_id: int,
    payload: EntreePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Ouvrir (`libre` ou `validation`) ou fermer une escadrille à Discord. Ouvrir exige le bot prêt, « Gérer les
    rôles » et aucun refus ; fermer passe toujours. Même valeur : rien n'est écrit. Quitter `validation` clôt les
    demandes en attente, dans la même transaction."""
    _admin_seul(user)
    async with _verrou():
        sq = await db.get(Squadron, squadron_id)
        if sq is None:
            raise HTTPException(status_code=404, detail="Escadrille introuvable.")
        if sq.entree_discord != payload.entree and payload.entree in OUVERTES:
            if not _bot_pret():
                raise _erreur("pas_pret")
            await db.commit()  # aucune connexion tenue pendant la lecture de Discord
            discord = await _lire_discord(frais=True)
            if discord is None:
                raise _erreur("discord_injoignable", 503)
            if not discord.gerer_roles:
                raise _erreur("droit")
            # La ligne se relit et se verrouille : la garde juge ce qui va être ouvert.
            sq = await db.get(Squadron, squadron_id, with_for_update=True, populate_existing=True)
            if sq is None:
                raise HTTPException(status_code=404, detail="Escadrille introuvable.")
            motif = _refus_de(sq, await _capacites(db), discord, await lire_delegue(db))
            if motif is not None:
                raise _erreur(motif)
            ouvertes = (await db.execute(
                select(Squadron.id).where(Squadron.entree_discord.in_(OUVERTES))
            )).all()
            if sq.entree_discord not in OUVERTES and len(ouvertes) >= PLAFOND:
                raise _erreur("plafond")
        avant = sq.entree_discord
        if avant != payload.entree:
            sq.entree_discord = payload.entree
            closes = await demandes.clore(db, squadron_id) if avant == "validation" else []
            journal.consigner(
                db, user, "squadron.entree", objet=sq.designation,
                lignes=journal.ecarts({"entree": avant}, {"entree": payload.entree}),
            )
            await db.commit()
            demandes.annoncer_cloture(closes)
    return {"id": squadron_id, "entree": payload.entree}


@router.put("/rejoindre/message")
async def put_message(
    payload: MessagePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Publier ou mettre à jour le message : même salon, il s'édite (supprimé à la main, il se repose) ; autre
    salon, le nouveau se poste, s'enregistre, puis l'ancien se supprime."""
    _admin_seul(user)
    from app.discord_rsvp import _bot_request

    async with _verrou():
        if not _bot_pret():
            raise _erreur("pas_pret")
        await db.commit()  # aucune connexion tenue pendant un appel à Discord, ici et plus bas
        discord = await _lire_discord(frais=True)
        if discord is None:
            raise _erreur("discord_injoignable", 503)
        squadrons = await _escadrilles(db)
        ouvertes = _ouvertes(squadrons, await _capacites(db), discord, await lire_delegue(db))
        if not ouvertes:
            raise _erreur("aucune")
        salons = {s["id"]: s["nom"] for s in _salons_ecrivables(discord)}
        if payload.salon not in salons:
            raise _erreur("salon")

        message = payload_message(ouvertes, settings.digest_locale)
        ancien = await _lire_message(db)
        await db.commit()
        identifiant = None
        if ancien is not None and ancien["salon"] == payload.salon:
            reponse = await _bot_request(
                "PATCH", f"/channels/{payload.salon}/messages/{ancien['message']}", json_body=message
            )
            if reponse is None:
                raise _erreur("discord_injoignable", 503)
            if 200 <= reponse.status_code < 300:
                identifiant = ancien["message"]
            elif reponse.status_code != 404:
                raise _erreur("envoi")
        if identifiant is None:
            reponse = await _bot_request("POST", f"/channels/{payload.salon}/messages", json_body=message)
            if reponse is None:
                raise _erreur("discord_injoignable", 503)
            if not 200 <= reponse.status_code < 300:
                raise _erreur("envoi")
            try:
                identifiant = str(reponse.json()["id"])
            except (ValueError, KeyError, TypeError):  # 2xx illisible, ou sans `id`
                raise _erreur("envoi")

        valeur = json.dumps({"salon": payload.salon, "message": identifiant, "empreinte": empreinte(message)})
        poser = {"valeur": valeur, "maj_le": func.now(), "maj_par": int(user["id"])}
        await db.execute(
            pg_insert(Reglage).values(cle=CLE_MESSAGE, **poser)
            .on_conflict_do_update(index_elements=[Reglage.cle], set_=poser)
        )
        avant = f"#{salons.get(ancien['salon'], ancien['salon'])}" if ancien else None
        journal.consigner(
            db, user, "rejoindre.message",
            lignes=journal.ecarts({"salon": avant}, {"salon": f"#{salons[payload.salon]}"}), toujours=True,
        )
        await db.commit()
        if ancien is not None and ancien["salon"] != payload.salon:
            await _bot_request("DELETE", f"/channels/{ancien['salon']}/messages/{ancien['message']}")
    return {"message": {"etat": "publie", "salon": payload.salon}}


@router.delete("/rejoindre/message")
async def delete_message(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Retirer le message : sur Discord d'abord (404 = déjà fait), puis en base."""
    _admin_seul(user)
    from app.discord_rsvp import _bot_request

    async with _verrou():
        ligne = await _lire_message(db)
        await db.commit()
        if ligne is not None:
            reponse = await _bot_request("DELETE", f"/channels/{ligne['salon']}/messages/{ligne['message']}")
            if reponse is None:
                raise _erreur("discord_injoignable", 503)
            if not (200 <= reponse.status_code < 300 or reponse.status_code == 404):
                raise _erreur("envoi")
            await db.execute(delete(Reglage).where(Reglage.cle == CLE_MESSAGE))
            journal.consigner(db, user, "rejoindre.message", toujours=True)
            await db.commit()
    return {"message": {"etat": "aucun", "salon": None}}


@router.put("/rejoindre/delegue")
async def put_delegue(
    payload: DeleguePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Le rôle qui répond aux demandes des escadrilles sans chef ni adjoint. `null` passe toujours."""
    _admin_seul(user)
    async with _verrou():   # le même qu'à l'ouverture : un rôle ne devient pas les deux à la fois
        if payload.role is not None:
            await db.commit()   # aucune connexion tenue pendant la lecture de Discord
            discord = await _lire_discord(frais=True)
            if discord is None:
                raise _erreur("discord_injoignable", 503)
            if payload.role not in {c["id"] for c in _choix_delegue(discord, await _escadrilles(db))}:
                raise _erreur("delegue")
        avant = await lire_delegue(db)
        if avant != payload.role:
            if payload.role is None:
                await db.execute(delete(Reglage).where(Reglage.cle == CLE_DELEGUE))
            else:
                poser = {"valeur": payload.role, "maj_le": func.now(), "maj_par": int(user["id"])}
                await db.execute(
                    pg_insert(Reglage).values(cle=CLE_DELEGUE, **poser)
                    .on_conflict_do_update(index_elements=[Reglage.cle], set_=poser)
                )
            journal.consigner(
                db, user, "rejoindre.delegue",
                lignes=journal.ecarts({"discord_role_id": avant}, {"discord_role_id": payload.role}),
            )
            await db.commit()
    return {"role": payload.role}


@router.get("/rejoindre/demandes")
async def get_demandes(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Les demandes en attente que la personne peut voir. Aucun appel à Discord."""
    if est_invite(user):
        raise HTTPException(status_code=403, detail="Réservé aux membres.")
    return await demandes.lister(db, user)


@router.put("/rejoindre/demandes/{demande_id}")
async def put_demande(
    demande_id: int,
    payload: ReponsePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Accepter ou refuser une demande depuis le Centre : administrateur, chef ou adjoint de l'escadrille."""
    if est_invite(user):
        raise HTTPException(status_code=403, detail="Réservé aux membres.")
    code = await demandes.trancher_centre(db, demande_id, payload.reponse, user)
    if code is None:
        return {"id": demande_id, "statut": payload.reponse}
    if code == "introuvable":
        raise HTTPException(status_code=404, detail="Demande introuvable.")
    raise _erreur(code, 503 if code == "discord_injoignable" else 409)
