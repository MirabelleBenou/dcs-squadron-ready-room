"""Lot « Rejoindre une escadrille depuis Discord », second lot : « Sur validation du chef ou adjoint ».

Sur une escadrille `validation`, un clic ne donne pas le rôle : il fait une demande (`demande_escadrille`). Après la
réponse à la personne, un message privé part à chaque chef et adjoint ; sans l'un ni l'autre, aux porteurs du rôle
délégué que la base connaît. Ils répondent là, ou au Centre (chef, adjoint, administrateur).

- `trancher` : LA seule fonction qui répond à une demande, pour le message privé et pour le Centre, sous le verrou de
  la personne qui demande ; demander et annuler prennent le même. La première réponse vaut.
- L'écriture du rôle est celle de `rejoindre.ecrire_role` : il n'y en a pas d'autre. Rien du `custom_id` n'est cru :
  la demande, l'escadrille, la garde et le droit de qui répond se relisent, ce droit aussi sur Discord (sauf pour un
  administrateur).
- Un rôle déjà donné ne se dit jamais refusé ni annulé : refuser et annuler relisent d'abord qui demande ; s'il porte
  le rôle de l'escadrille, la demande finit `acceptee`, sans aucune écriture de rôle.
- Aucune connexion à la base n'est tenue pendant un appel à Discord.

Ce module et `app.rejoindre` s'importent l'un l'autre : aucun des deux ne lit l'autre au chargement."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from typing import Optional

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import langue, rejoindre, taches
from app import squadron as squadron_module
from app.capabilities import can_admin_squadron, is_admin
from app.command import journal
from app.config import settings
from app.models import DemandeEscadrille, Profile, Squadron, SquadronMembership

logger = logging.getLogger(__name__)

DELAI_REFUS = timedelta(hours=24)         # après un refus, la même escadrille se redemande au bout de
DELAI_ANNULATION = timedelta(minutes=10)  # après une annulation par la personne
PURGE = timedelta(days=30)                # une demande close s'efface, à la demande neuve suivante
PORTEURS_MAX = 10                         # porteurs du rôle délégué prévenus, au plus
UNKNOWN_MEMBER = 10007                    # code de Discord : ce membre n'est pas sur le serveur


def _maintenant() -> datetime:
    return datetime.now(timezone.utc)


def _succes(reponse) -> bool:
    return reponse is not None and 200 <= reponse.status_code < 300


# --- Les lectures de la base ---------------------------------------------------------


async def _relue(db: AsyncSession, demande_id: int) -> Optional[DemandeEscadrille]:
    return await db.get(DemandeEscadrille, demande_id, populate_existing=True)


async def _de(db: AsyncSession, uid: int) -> list[DemandeEscadrille]:
    """Les demandes d'une personne, de tout statut (les closes vivent trente jours)."""
    return list((await db.execute(
        select(DemandeEscadrille).where(DemandeEscadrille.profile_id == uid)
        .execution_options(populate_existing=True)
    )).scalars().all())


def _esc_nom(texte: str) -> str:
    """Un nom ne fait pas de lien : le Markdown s'échappe, et les crochets."""
    return rejoindre._esc(texte).replace("[", "\\[").replace("]", "\\]")


def _porte(sq: Squadron, roles: set) -> bool:
    return bool(sq.discord_role_id) and str(sq.discord_role_id) in roles


async def _noms(db: AsyncSession, ids: list) -> dict[int, str]:
    if not ids:
        return {}
    lignes = (await db.execute(
        select(Profile.id, Profile.global_name, Profile.username).where(Profile.id.in_(ids))
    )).all()
    return {uid: nom or identifiant for uid, nom, identifiant in lignes}


async def _langues(db: AsyncSession, ids: list[int]) -> dict[int, str]:
    """La langue de chaque destinataire : celle de son profil, sinon `digest_locale`."""
    locales = {}
    if ids:
        locales = dict((await db.execute(select(Profile.id, Profile.locale).where(Profile.id.in_(ids)))).all())
    return {uid: langue.langue_discord(locales.get(uid) or settings.digest_locale) for uid in ids}


async def _chefs(db: AsyncSession, sid: int) -> dict[str, list[int]]:
    """Les appartenances ouvertes de chef et d'adjoint de l'escadrille."""
    lignes = (await db.execute(
        select(SquadronMembership.profile_id, SquadronMembership.role).where(
            SquadronMembership.squadron_id == sid,
            SquadronMembership.ended_at.is_(None),
            SquadronMembership.role.in_(("leader", "deputy")),
        )
    )).all()
    out: dict[str, list[int]] = {"leader": [], "deputy": []}
    for uid, rang in lignes:
        out[rang].append(uid)
    return out


async def _porteurs(db: AsyncSession, role: str) -> list[int]:
    """Les porteurs du rôle connus de la base, non archivés, les connexions les plus récentes d'abord."""
    return list((await db.execute(
        select(Profile.id)
        .where(Profile.archived_at.is_(None), Profile.roles_snapshot.contains([role]))
        .order_by(Profile.last_login_at.desc().nulls_last(), Profile.id.asc())
    )).scalars().all())


async def _delegue_en_droit(db: AsyncSession) -> Optional[str]:
    return rejoindre.delegue_en_droit(await rejoindre.lire_delegue(db), await rejoindre._escadrilles(db))


async def resume(db: AsyncSession, sid: int, delegue: Optional[str]) -> dict:
    """Pour l'écran : à qui vont les demandes d'une escadrille `validation`."""
    chefs = await _chefs(db, sid)
    noms = await _noms(db, chefs["leader"] + chefs["deputy"])
    return {
        "chef": noms.get(chefs["leader"][0]) if chefs["leader"] else None,
        "adjoint": noms.get(chefs["deputy"][0]) if chefs["deputy"] else None,
        "porteurs": len(await _porteurs(db, delegue)) if delegue else 0,
    }


async def pour_panneau(
    db: AsyncSession, uid: int, squadrons: list[Squadron],
) -> tuple[list[Squadron], list[Squadron]]:
    """Les escadrilles demandées par la personne, et celles qui l'ont refusée depuis moins de 24 h."""
    if not any(sq.entree_discord == "validation" for sq in squadrons):
        return [], []
    miennes = await _de(db, uid)
    seuil = _maintenant() - DELAI_REFUS
    attente = {d.squadron_id for d in miennes if d.statut == "attente"}
    refusees = {d.squadron_id for d in miennes if d.statut == "refusee" and d.repondue_le > seuil} - attente
    return [sq for sq in squadrons if sq.id in attente], [sq for sq in squadrons if sq.id in refusees]


# --- Demander, annuler, clore ----------------------------------------------------------


@dataclass
class Depot:
    """Ce que rend une demande : la phrase (clé de `langue`), l'escadrille, l'échéance d'un « trop tôt », et
    l'identifiant de la demande neuve (`None` : rien n'a été écrit)."""

    cle: str
    designation: str = ""
    quand: str = ""
    demande: Optional[int] = None


async def creer(db: AsyncSession, uid: int, sid: int, role: str, nom: str, lang: str) -> Depot:
    """Écrit la demande d'une personne. L'appelant tient son verrou et a passé la garde."""
    # La ligne de l'escadrille se verrouille : une sortie de `validation` en cours passe avant, ou clôt cette demande.
    sq = await db.get(Squadron, sid, with_for_update=True, populate_existing=True)
    if sq is None or sq.entree_discord != "validation" or str(sq.discord_role_id) != role:
        await db.commit()
        return Depot("rj_fermee")
    designation = sq.designation
    siennes = [d for d in await _de(db, uid) if d.squadron_id == sid]
    maintenant = _maintenant()
    if any(d.statut == "attente" for d in siennes):
        await db.commit()
        return Depot("rj_demande_deja", designation)
    delais = {"refusee": DELAI_REFUS, "annulee": DELAI_ANNULATION}
    fins = [d.repondue_le + delais[d.statut] for d in siennes if d.statut in delais]
    fin = max((f for f in fins if f > maintenant), default=None)
    if fin is not None:
        await db.commit()
        return Depot("rj_trop_tot", designation, quand=f"<t:{int(fin.timestamp())}:R>")
    await db.execute(
        delete(DemandeEscadrille)
        .where(DemandeEscadrille.statut != "attente", DemandeEscadrille.repondue_le < maintenant - PURGE)
        .execution_options(synchronize_session=False)
    )
    demande = DemandeEscadrille(
        profile_id=uid, nom=nom, langue=lang, squadron_id=sid, statut="attente", demandee_le=maintenant, messages=[],
    )
    db.add(demande)
    await db.commit()
    return Depot("rj_demandee", designation, demande=demande.id)


async def annuler(db: AsyncSession, uid: int, sid: int, lang: str, suites: Optional[list] = None) -> str:
    """Annule la demande en attente de la personne elle-même pour cette escadrille. Rend la phrase. Son membre se relit
    d'abord sur Discord : s'il porte déjà le rôle, la demande finit acceptée."""
    t = langue.textes(lang)
    async with squadron_module.verrou_personne(uid):
        sq = await db.get(Squadron, sid)
        if sq is None:
            return t["rj_fermee"]
        nom = rejoindre._esc(sq.designation)
        attentes = [d.id for d in await _de(db, uid) if d.squadron_id == sid and d.statut == "attente"]
        if not attentes:
            await db.commit()
            return t["rj_sans_demande"].format(e=nom)
        await db.commit()
        etat, membre = await _membre(uid)
        if etat == "muet":
            return t["rj_indispo"]
        demande = await _relue(db, attentes[0])
        sq = await db.get(Squadron, sid, populate_existing=True)
        if demande is None or demande.statut != "attente" or sq is None:
            await db.commit()
            return t["rj_sans_demande"].format(e=nom)
        roles = _roles(membre) if etat == "ok" else set()
        if _porte(sq, roles):
            # Pas de ligne au journal : c'est un geste d'annulation, et qui demande n'a souvent pas encore de fiche.
            demande_id = demande.id
            if not await _conclure(db, demande, "acceptee", uid, sq.designation, consigne=False):
                return t["rj_sans_demande"].format(e=nom)
            roles = await _appliquer(db, uid) or roles
            if suites is not None:
                suites.append(partial(annoncer, [demande_id], "acceptee", roles, dire=False))
            return t["rj_deja"].format(e=nom)
        annulees = list((await db.execute(
            update(DemandeEscadrille)
            .where(
                DemandeEscadrille.profile_id == uid, DemandeEscadrille.squadron_id == sid,
                DemandeEscadrille.statut == "attente",
            )
            .values(statut="annulee", repondue_le=_maintenant())
            .returning(DemandeEscadrille.id)
            .execution_options(synchronize_session=False)
        )).scalars().all())
        await db.commit()
    if not annulees:
        return t["rj_sans_demande"].format(e=nom)
    if suites is not None:
        suites.append(partial(annoncer, annulees, "annulee"))
    return t["rj_annulee"].format(e=nom)


async def clore(db: AsyncSession, sid: int) -> list[int]:
    """L'escadrille quitte `validation` : ses demandes en attente se closent, DANS la transaction de l'appelant. Après
    son `commit`, `annoncer_cloture` referme les messages."""
    await db.flush()   # la ligne de l'escadrille d'abord : une demande qui s'écrit attend, ou se voit ici
    return list((await db.execute(
        update(DemandeEscadrille)
        .where(DemandeEscadrille.squadron_id == sid, DemandeEscadrille.statut == "attente")
        .values(statut="close", repondue_le=_maintenant())
        .returning(DemandeEscadrille.id)
        .execution_options(synchronize_session=False)
    )).scalars().all())


def annoncer_cloture(ids: list[int]) -> None:
    if ids:
        taches.lancer(annoncer(ids, "close"))


# --- Les messages privés -------------------------------------------------------------


def _titre(t: dict[str, str], demande: DemandeEscadrille, designation: str) -> str:
    return t["rj_mp_titre"].format(nom=_esc_nom(demande.nom), e=rejoindre._esc(designation))[:256]


def _embed(titre: str, description: str, pied: Optional[str] = None) -> dict:
    from app.discord_rsvp import _EMBED_COLOR

    embed = {"title": titre, "description": description[:rejoindre.DESCRIPTION_MAX], "color": _EMBED_COLOR}
    if pied:
        embed["footer"] = {"text": pied}
    return embed


def message_demande(
    demande: DemandeEscadrille, designation: str, deja: list[str], depuis: Optional[str], lang: str, centre: bool,
) -> dict:
    """Le message privé d'une demande. `depuis` : `joined_at` du membre ; `centre` : la phrase qui renvoie au Centre,
    pour un chef ou un adjoint seulement. Pur."""
    t = langue.textes(lang)
    lignes = [
        t["rj_mp_deja"].format(liste=", ".join(_esc_nom(d) for d in deja)) if deja else t["rj_mp_aucune"]
    ]
    try:
        arrivee = datetime.fromisoformat(depuis) if depuis else None
    except (TypeError, ValueError):
        arrivee = None
    if arrivee is not None:
        lignes.append(t["rj_mp_depuis"].format(date=f"<t:{int(arrivee.timestamp())}:D>"))
    boutons = [
        {"type": 2, "style": 3, "label": t["rj_accepter"], "custom_id": f"{rejoindre.PREFIXE}acc:{demande.id}"},
        {"type": 2, "style": 4, "label": t["rj_refuser"], "custom_id": f"{rejoindre.PREFIXE}ref:{demande.id}"},
    ]
    return {
        "embeds": [_embed(
            _titre(t, demande, designation), "\n".join(lignes), t["rj_mp_centre"] if centre else None,
        )],
        "components": [{"type": 1, "components": boutons}],
        "allowed_mentions": {"parse": []},
    }


def message_clos(demande: DemandeEscadrille, designation: str, par: Optional[str], lang: str) -> dict:
    """Le même message une fois la demande sortie de l'attente : le titre, la réponse, plus de bouton. Pur."""
    t = langue.textes(lang)
    nom_de_qui = _esc_nom(par or "?")
    if demande.statut == "acceptee":
        ligne = t["rj_mp_acceptee"].format(par=nom_de_qui)
    elif demande.statut == "refusee":
        ligne = t["rj_mp_refusee"].format(par=nom_de_qui)
    elif demande.statut == "annulee":
        ligne = t["rj_mp_annulee"]
    elif demande.repondue_par is None:   # close : l'escadrille a quitté `validation`
        ligne = t["rj_mp_close"]
    else:                                # close au moment de répondre : la personne n'est plus là
        ligne = t["rj_mp_partie"].format(nom=_esc_nom(demande.nom))
    return {
        "content": "",
        "embeds": [_embed(_titre(t, demande, designation), ligne)],
        "components": [],
        "allowed_mentions": {"parse": []},
    }


async def _envoyer_mp(uid: int, corps: dict) -> Optional[tuple[str, str]]:
    """Un message privé en deux appels ; rend (salon, message), ou `None` avec une ligne au journal du serveur."""
    from app.discord_rsvp import _bot_request

    reponse = await _bot_request("POST", "/users/@me/channels", json_body={"recipient_id": str(uid)})
    try:
        if _succes(reponse):
            salon = str(reponse.json()["id"])
            reponse = await _bot_request("POST", f"/channels/{salon}/messages", json_body=corps)
            if _succes(reponse):
                return salon, str(reponse.json()["id"])
    except (ValueError, KeyError, TypeError):   # 2xx illisible, ou sans `id`
        pass
    logger.warning(
        "Demande d'entrée : message privé non parti au compte %s (status=%s)",
        uid, None if reponse is None else reponse.status_code,
    )
    return None


async def _refermer(
    db: AsyncSession, demande: DemandeEscadrille, designation: str, par: Optional[str], messages: list,
) -> None:
    """Modifie des messages envoyés, chacun dans la langue de son destinataire. Un échec laisse une ligne au journal."""
    from app.discord_rsvp import _bot_request

    langues = await _langues(db, [int(m["a"]) for m in messages])
    await db.commit()
    for m in messages:
        reponse = await _bot_request(
            "PATCH", f"/channels/{m['salon']}/messages/{m['message']}",
            json_body=message_clos(demande, designation, par, langues[int(m["a"])]),
        )
        if not _succes(reponse):
            logger.warning(
                "Demande d'entrée : message privé du compte %s non refermé (status=%s)",
                m["a"], None if reponse is None else reponse.status_code,
            )


async def _nom_de_qui(db: AsyncSession, demande: DemandeEscadrille) -> Optional[str]:
    """Le nom de qui a répondu. La personne elle-même (à l'annulation) n'a souvent pas de fiche : son nom de demande."""
    par_id = demande.repondue_par
    if par_id is None:
        return None
    if par_id == demande.profile_id:
        return demande.nom
    return (await _noms(db, [par_id])).get(par_id)


async def _prevenir(db: AsyncSession, demande_id: int, deja: list[str], depuis: Optional[str]) -> None:
    demande = await _relue(db, demande_id)
    if demande is None or demande.statut != "attente":
        return
    sid, demandeur = demande.squadron_id, demande.profile_id
    sq = await db.get(Squadron, sid)
    if sq is None:
        return
    designation = sq.designation
    chefs = await _chefs(db, sid)
    # Personne ne reçoit sa propre demande.
    destinataires = [uid for uid in dict.fromkeys(chefs["leader"] + chefs["deputy"]) if uid != demandeur]
    centre = bool(destinataires)
    if not centre:
        delegue = await _delegue_en_droit(db)
        if delegue is not None:
            destinataires = [uid for uid in await _porteurs(db, delegue) if uid != demandeur][:PORTEURS_MAX]
    langues = await _langues(db, destinataires)
    for uid in destinataires:
        demande = await _relue(db, demande_id)   # une réponse arrivée entre deux envois : on s'arrête
        if demande is None or demande.statut != "attente":
            return
        corps = message_demande(demande, designation, deja, depuis, langues[uid], centre)
        await db.commit()
        envoye = await _envoyer_mp(uid, corps)
        if envoye is None:
            continue
        entree = {"a": str(uid), "salon": envoye[0], "message": envoye[1]}
        # Ajout en une écriture : aucun message ne se perd, et le statut dit si la réponse l'a manqué.
        statut = (await db.execute(
            update(DemandeEscadrille)
            .where(DemandeEscadrille.id == demande_id)
            .values(messages=DemandeEscadrille.messages.concat([entree]))
            .returning(DemandeEscadrille.statut)
            .execution_options(synchronize_session=False)
        )).scalar_one_or_none()
        await db.commit()
        if statut != "attente":
            demande = await _relue(db, demande_id)
            if demande is not None:
                await _refermer(db, demande, designation, await _nom_de_qui(db, demande), [entree])
            return


async def prevenir(demande_id: int, deja: list[str], depuis: Optional[str]) -> None:
    """La tâche de fond d'une demande neuve. Ne lève jamais."""
    try:
        async with rejoindre.AsyncSessionLocal() as db:
            await _prevenir(db, demande_id, deja, depuis)
    except Exception:
        logger.exception("Demande d'entrée : envoi aux destinataires en échec (demande %s)", demande_id)


async def _annoncer_une(db: AsyncSession, demande_id: int, statut: str, roles: Optional[set], dire: bool) -> None:
    demande = await _relue(db, demande_id)
    if demande is None:
        return
    demandeur = demande.profile_id
    await db.commit()
    # Une clôture tombée pendant une acceptation attend sa fin : devenue acceptée, elle ne s'annonce pas. Le verrou
    # se rend avant les appels à Discord.
    async with squadron_module.verrou_personne(demandeur):
        demande = await _relue(db, demande_id)
        await db.commit()
    if demande is None or demande.statut != statut:
        return
    sq = await db.get(Squadron, demande.squadron_id)
    if sq is None:
        return
    designation, uid, lang, par_id = sq.designation, demande.profile_id, demande.langue, demande.repondue_par
    await _refermer(db, demande, designation, await _nom_de_qui(db, demande), list(demande.messages or []))
    # Annulée par la personne, ou partie du serveur : elle n'a rien à apprendre.
    if not dire or statut == "annulee" or (statut == "close" and par_id is not None):
        return
    t = langue.textes(lang)
    cle = {"acceptee": "rj_rep_oui", "refusee": "rj_rep_non", "close": "rj_rep_close"}[statut]
    corps = {"content": t[cle].format(e=rejoindre._esc(designation)), "allowed_mentions": {"parse": []}}
    if statut == "acceptee" and await rejoindre._passe_la_porte(db, uid, set(roles or ()), False):
        corps["components"] = [rejoindre._bouton_ouvrir(lang)]
    await db.commit()
    await _envoyer_mp(uid, corps)


async def annoncer(ids: list[int], statut: str, roles: Optional[set] = None, dire: bool = True) -> None:
    """Après la sortie de l'attente : les messages envoyés se referment et la personne l'apprend (`dire`). Un échec ne
    change pas la réponse. Ne lève jamais."""
    for demande_id in ids:
        try:
            async with rejoindre.AsyncSessionLocal() as db:
                await _annoncer_une(db, demande_id, statut, roles, dire)
        except Exception:
            logger.exception("Demande d'entrée : annonce de la réponse en échec (demande %s)", demande_id)


# --- Répondre ------------------------------------------------------------------------


@dataclass
class Verdict:
    """`fait` · `traitee` (déjà répondue) · `partie` (plus sur le serveur : close) · `pas_droit` · `introuvable` ·
    `indispo` (Discord se tait) · `echec` (Discord refuse d'écrire) · `garde` (`motif` : le code de `refus`) ·
    `porte` (un refus demandé, mais la personne porte déjà le rôle : la demande finit acceptée).
    `roles` : ceux de la personne qui demande, quand elle est acceptée."""

    code: str
    motif: Optional[str] = None
    roles: Optional[set] = None


async def _membre(uid: int) -> tuple[str, Optional[dict]]:
    """(`ok`, le membre relu) · (`parti`, None) : absent du serveur · (`muet`, None) : Discord ne le dit pas."""
    from app.discord_rsvp import _bot_request

    reponse = await _bot_request("GET", f"/guilds/{settings.DISCORD_GUILD_ID}/members/{uid}")
    if reponse is None:
        return "muet", None
    try:
        corps = reponse.json()
    except ValueError:
        return "muet", None
    if not isinstance(corps, dict):
        return "muet", None
    if reponse.status_code == 404 and corps.get("code") == UNKNOWN_MEMBER:
        return "parti", None
    if _succes(reponse) and isinstance(corps.get("roles"), list):
        return "ok", corps
    return "muet", None


def _roles(membre: dict) -> set[str]:
    return {str(r) for r in membre["roles"]}


async def _roles_du_repondant(repondant: int) -> tuple[Optional[str], set[str]]:
    """Le droit de qui répond se lit sur Discord juste avant d'écrire, sauf pour un administrateur. Rend (le code du
    refus ou `None`, ses rôles)."""
    if is_admin({"id": str(repondant)}):
        return None, set()
    etat, membre = await _membre(repondant)
    if etat == "muet":
        return "indispo", set()
    if etat == "parti":
        return "pas_droit", set()
    return None, _roles(membre)


async def _droit_en_base(
    db: AsyncSession, demande: DemandeEscadrille, repondant: int, recu: bool, roles_repondant: set,
) -> bool:
    """Administrateur ; chef ou adjoint de l'escadrille qui porte encore son rôle ; ou qui a reçu CETTE demande et
    porte encore le rôle délégué du moment (`roles_repondant`, relus sur Discord). Personne ne répond à sa propre
    demande, sauf un administrateur."""
    user = {"id": str(repondant)}
    if is_admin(user):
        return True
    if repondant == demande.profile_id:
        return False
    if await can_admin_squadron(db, user, demande.squadron_id):
        sq = await db.get(Squadron, demande.squadron_id, populate_existing=True)
        if sq is not None and _porte(sq, roles_repondant):
            return True
    if not recu:
        return False
    delegue = await _delegue_en_droit(db)
    return delegue is not None and delegue in roles_repondant


async def _conclure(
    db: AsyncSession, demande: DemandeEscadrille, statut: str, repondant: int, designation: str,
    depuis: tuple = ("attente",), consigne: bool = True,
) -> bool:
    """Sort la demande de l'attente. Une réponse s'écrit au journal du Centre ; une clôture, non."""
    nom, demande_id = demande.nom, demande.id
    ecrite = (await db.execute(
        update(DemandeEscadrille)
        .where(DemandeEscadrille.id == demande_id, DemandeEscadrille.statut.in_(depuis))
        .values(statut=statut, repondue_le=_maintenant(), repondue_par=repondant)
        .returning(DemandeEscadrille.id)
        .execution_options(synchronize_session=False)
    )).scalars().first()
    if ecrite is not None and statut != "close" and consigne:
        journal.consigner(
            db, {"id": repondant}, "squadron.demande", objet=designation,
            lignes=journal.ecarts({}, {"demandeur": nom, "reponse": statut}),
        )
    await db.commit()
    return ecrite is not None


async def _appliquer(db: AsyncSession, demandeur: int) -> Optional[set[str]]:
    """L'App applique ce que Discord dit du membre. `None` : à faire par l'appel, demandé ici."""
    from app import appel

    try:
        relus = await rejoindre._relire_et_appliquer(db, demandeur)
    except Exception:
        logger.exception("Demande d'entrée : application des rôles en échec pour le membre %s", demandeur)
        await db.rollback()
        relus = None
    if relus is None:
        appel.demander_appel("escadrilles")
    return relus


async def _accepter(db: AsyncSession, demande: DemandeEscadrille, repondant: int, recu: bool) -> Verdict:
    """Sous le verrou de la personne qui demande."""
    demande_id, sid, demandeur = demande.id, demande.squadron_id, demande.profile_id
    await db.commit()
    discord = await rejoindre._lire_discord(frais=True)
    if discord is None:
        return Verdict("indispo")
    sq = await db.get(Squadron, sid, populate_existing=True)
    if sq is None:
        return Verdict("introuvable")
    motif = rejoindre._refus_de(sq, await rejoindre._capacites(db), discord, await rejoindre.lire_delegue(db))
    if motif is not None:
        await db.commit()
        return Verdict("garde", motif)
    role = str(sq.discord_role_id)
    await db.commit()
    etat, membre = await _membre(demandeur)
    if etat == "muet":
        return Verdict("indispo")
    code, siens = await _roles_du_repondant(repondant)
    if code is not None:
        return Verdict(code)

    # Juste avant d'écrire, ce que la base dit maintenant : la demande, le droit, l'escadrille, la garde.
    demande = await _relue(db, demande_id)
    if demande is None:
        return Verdict("introuvable")
    if demande.statut != "attente":
        return Verdict("traitee")
    if not await _droit_en_base(db, demande, repondant, recu, siens):
        return Verdict("pas_droit")
    sq = await db.get(Squadron, sid, populate_existing=True)
    if sq is None or sq.entree_discord != "validation":
        return Verdict("traitee")
    designation = sq.designation
    if etat == "parti" or membre.get("pending"):
        if not await _conclure(db, demande, "close", repondant, designation):
            return Verdict("traitee")
        return Verdict("partie")
    if str(sq.discord_role_id) != role:
        return Verdict("indispo")   # le rôle vient de changer : à refaire
    motif = rejoindre._refus_de(sq, await rejoindre._capacites(db), discord, await rejoindre.lire_delegue(db))
    if motif is not None:
        return Verdict("garde", motif)

    roles = _roles(membre)
    await db.commit()
    try:
        if role not in roles:
            echec = await rejoindre.ecrire_role(
                "PUT", demandeur, role, f"Ready Room : {designation}, demande acceptée",
            )
            if echec is not None:
                return Verdict("echec" if echec == "rj_echec" else "indispo")
            roles = roles | {role}
        # Le rôle est donné : une clôture arrivée pendant l'écriture ne le défait pas.
        demande = await _relue(db, demande_id)
        if demande is None or not await _conclure(
            db, demande, "acceptee", repondant, designation, depuis=("attente", "close"),
        ):
            return Verdict("traitee")
    except Exception:
        # Le rôle a pu être écrit : ne pas le dire refusé. La demande reste à répondre.
        logger.exception("Demande d'entrée : réponse non écrite, le rôle a pu l'être (demande %s)", demande_id)
        await db.rollback()
        return Verdict("indispo")
    return Verdict("fait", roles=await _appliquer(db, demandeur) or roles)


async def _refuser(db: AsyncSession, demande: DemandeEscadrille, repondant: int, recu: bool) -> Verdict:
    """Sous le verrou de la personne qui demande. Son membre se relit d'abord : un rôle déjà porté ne se dit pas
    refusé, la demande finit acceptée, sans écriture de rôle."""
    demande_id, sid, demandeur = demande.id, demande.squadron_id, demande.profile_id
    await db.commit()
    etat, membre = await _membre(demandeur)
    if etat == "muet":
        return Verdict("indispo")
    code, siens = await _roles_du_repondant(repondant)
    if code is not None:
        return Verdict(code)
    demande = await _relue(db, demande_id)
    if demande is None:
        return Verdict("introuvable")
    if demande.statut != "attente":
        return Verdict("traitee")
    if not await _droit_en_base(db, demande, repondant, recu, siens):
        return Verdict("pas_droit")
    sq = await db.get(Squadron, sid, populate_existing=True)
    if sq is None:
        return Verdict("introuvable")
    if etat == "parti":
        if not await _conclure(db, demande, "close", repondant, sq.designation):
            return Verdict("traitee")
        return Verdict("partie")
    roles = _roles(membre)
    if _porte(sq, roles):
        if not await _conclure(db, demande, "acceptee", repondant, sq.designation):
            return Verdict("traitee")
        return Verdict("porte", roles=await _appliquer(db, demandeur) or roles)
    if not await _conclure(db, demande, "refusee", repondant, sq.designation):
        return Verdict("traitee")
    return Verdict("fait")


async def trancher(db: AsyncSession, demande_id: int, reponse: str, repondant: int, mp: bool) -> Verdict:
    """Répond à une demande (`acceptee` ou `refusee`), pour le message privé (`mp`) comme pour le Centre. Sous le
    verrou de la personne qui demande, tout se relit ; la première réponse vaut."""
    demande = await db.get(DemandeEscadrille, demande_id)
    if demande is None:
        return Verdict("introuvable")
    demandeur = demande.profile_id
    await db.commit()
    async with squadron_module.verrou_personne(demandeur):
        demande = await _relue(db, demande_id)
        if demande is None:
            return Verdict("introuvable")
        recu = mp and any(str(m.get("a")) == str(repondant) for m in demande.messages or [])
        admin = is_admin({"id": str(repondant)})
        chef = await can_admin_squadron(db, {"id": str(repondant)}, demande.squadron_id)
        if demande.statut != "attente":
            return Verdict("traitee" if chef or recu else "pas_droit")
        # Qui n'a aucun droit selon la base ne fait rien lire sur Discord.
        if not admin and (
            repondant == demandeur or not (chef or (recu and await _delegue_en_droit(db) is not None))
        ):
            return Verdict("pas_droit")
        if reponse == "acceptee":
            return await _accepter(db, demande, repondant, recu)
        return await _refuser(db, demande, repondant, recu)


async def _repondre_mp(
    db: AsyncSession, demande_id: int, reponse: str, uid: int, lang: str, suites: list,
) -> dict:
    """La modification du message privé cliqué."""
    t = langue.textes(lang)
    verdict = await trancher(db, demande_id, reponse, uid, mp=True)
    if verdict.code in ("fait", "traitee", "partie", "porte"):
        demande = await _relue(db, demande_id)
        sq = None if demande is None else await db.get(Squadron, demande.squadron_id)
        if demande is not None and sq is not None and demande.statut != "attente":
            if verdict.code != "traitee":
                suites.append(partial(annoncer, [demande_id], demande.statut, verdict.roles))
            par = await _nom_de_qui(db, demande)
            langues = await _langues(db, [uid])
            donnees = message_clos(demande, sq.designation, par, langues[uid])
            await db.commit()
            return donnees
    if verdict.code in ("pas_droit", "introuvable"):
        return {"content": t["rj_mp_pas_droit"], "components": []}
    # La demande reste en attente, et les boutons avec elle.
    cle = {"indispo": "rj_indispo", "echec": "rj_echec"}.get(verdict.code, "rj_fermee")
    return {"content": t[cle]}


async def travail_mp(jeton: str, demande_id: int, reponse: str, user: dict, lang: str) -> None:
    """La tâche de fond d'un clic « Accepter » ou « Refuser » en message privé. Ne lève jamais."""
    suites: list = []
    try:
        try:
            async with rejoindre.AsyncSessionLocal() as db:
                donnees = await _repondre_mp(db, demande_id, reponse, int(user["id"]), lang, suites)
        except Exception:
            logger.exception("Demande d'entrée : réponse en message privé en échec (demande %s)", demande_id)
            # Le rôle a pu être écrit : ne pas le dire refusé.
            donnees = {"content": langue.textes(lang)["rj_indispo"]}
        await rejoindre._editer(jeton, donnees)
    except Exception:
        logger.exception("Demande d'entrée : message privé non édité")
    finally:
        for suite in suites:
            taches.lancer(suite())


async def trancher_centre(db: AsyncSession, demande_id: int, reponse: str, user: dict) -> Optional[str]:
    """La réponse depuis le Centre. `None` : c'est fait ; sinon le code du refus (`introuvable` : inconnue, ou que la
    personne n'a pas le droit de voir)."""
    uid = int(user["id"])
    demande = await db.get(DemandeEscadrille, demande_id) if 0 < demande_id < 2 ** 63 else None
    if demande is None or not await can_admin_squadron(db, user, demande.squadron_id):
        return "introuvable"
    if demande.profile_id == uid and not is_admin(user):
        return "introuvable"
    verdict = await trancher(db, demande_id, reponse, uid, mp=False)
    if verdict.code == "fait":
        taches.lancer(annoncer([demande_id], reponse, verdict.roles))
        return None
    if verdict.code == "partie":
        taches.lancer(annoncer([demande_id], "close"))
        return "partie"
    if verdict.code == "porte":   # le rôle était déjà donné : la demande a sa réponse, acceptée
        taches.lancer(annoncer([demande_id], "acceptee", verdict.roles))
        return "traitee"
    if verdict.code == "garde":
        return verdict.motif
    return {
        "traitee": "traitee", "echec": "role", "indispo": "discord_injoignable",
    }.get(verdict.code, "introuvable")


async def lister(db: AsyncSession, user: dict) -> dict:
    """`{"concerne", "demandes"}` : toutes les demandes en attente pour un administrateur, celles de ses escadrilles
    pour un chef ou un adjoint (jamais la sienne), la plus ancienne d'abord. Aucun appel à Discord."""
    uid = int(user["id"])
    squadrons = await rejoindre._escadrilles(db)
    admin = is_admin(user)
    if admin:
        visibles = squadrons
    else:
        miennes = set((await db.execute(
            select(SquadronMembership.squadron_id).where(
                SquadronMembership.profile_id == uid,
                SquadronMembership.ended_at.is_(None),
                SquadronMembership.role.in_(("leader", "deputy")),
            )
        )).scalars().all())
        visibles = [sq for sq in squadrons if sq.id in miennes]
    if not any(sq.entree_discord == "validation" for sq in visibles):
        return {"concerne": False, "demandes": []}

    designations = {sq.id: sq.designation for sq in visibles}
    demandes = list((await db.execute(
        select(DemandeEscadrille)
        .where(DemandeEscadrille.statut == "attente", DemandeEscadrille.squadron_id.in_(list(designations)))
        .order_by(DemandeEscadrille.demandee_le.asc(), DemandeEscadrille.id.asc())
    )).scalars().all())
    if not admin:
        demandes = [d for d in demandes if d.profile_id != uid]

    deja: dict[int, set] = {}
    if demandes:
        for pid, sid in (await db.execute(
            select(SquadronMembership.profile_id, SquadronMembership.squadron_id).where(
                SquadronMembership.profile_id.in_([d.profile_id for d in demandes]),
                SquadronMembership.ended_at.is_(None),
            )
        )).all():
            deja.setdefault(pid, set()).add(sid)
    return {"concerne": True, "demandes": [
        {
            "id": d.id, "nom": d.nom, "squadron_id": d.squadron_id, "designation": designations[d.squadron_id],
            "deja": [
                sq.designation for sq in squadrons
                if sq.id in deja.get(d.profile_id, ()) and sq.status == "actif" and not sq.amie
            ],
            "demandee_le": d.demandee_le.isoformat(),
        }
        for d in demandes
    ]}
