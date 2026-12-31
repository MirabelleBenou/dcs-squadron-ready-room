"""L'appel -- l'effectif suit Discord (lot « L'appel », R183 à R185).

Une passe du bot REST déjà en place (celui des RSVP et de l'écran Droits,
`discord_rsvp._bot_request`) : pour chaque profil,
`GET /guilds/{guild}/members/{id}`, la lecture d'un membre par son
identifiant -- sans intent privilégié. Au démarrage (après
`DELAI_DEMARRAGE_S`), puis toutes les `INTERVALLE_S` secondes -- par
intervalle, jamais à heure fixe : l'horloge de la VM n'est pas réglée --, et
à la demande, par le bouton « Faire l'appel » de l'écran Membres du Centre.

L'appel LIT TOUT avant d'écrire quoi que ce soit : une réponse inattendue ou
un Discord injoignable, et rien n'est écrit -- le compte rendu porte
`erreur`. Seuls « membre inconnu » (10007) et « compte supprimé » (10013)
valent départ. Puis chaque profil passe par `squadron.appliquer_roles`, la
fonction unique qu'appellent aussi la connexion OAuth et le clic RSVP.

La règle (R183) : le rôle d'une escadrille active place dans cette
escadrille ; sinon le droit de connexion place en Free Agent ; sinon le
profil sort de l'effectif, archivé (R184). Le droit de connexion est le
prédicat de la porte (`auth.callback`) : présent sur le serveur, et
administrateur ou porteur d'un rôle de l'écran Droits. Le rôle Free Agent
n'est pas lu -- le repli le couvre. Lot « rr-planif-amis-bot » : un rôle ami (`planif.ami`)
garde en Free Agent une fiche existante, sans l'archiver, mais n'en crée pas : la fiche
d'un ami naît au clic RSVP. Lot « Les escadrilles amies » : le rôle d'une escadrille amie garde
une fiche de même (`peut_entrer(..., porte | amis | roles_amies)`), sans en créer
(`_entrants` reste à la porte seule).

Lot « L'accès de tout le serveur » : l'option de l'écran Droits allumée, tout membre du serveur
(ni bot, ni `pending` -- règlement du serveur pas encore accepté) passe la porte de l'appel :
il reçoit un profil, ou revient des archives. Un `pending` que rien d'autre ne fait entrer n'est
ni créé ni ramené ; déjà à l'effectif, il y reste. Option éteinte : les règles ci-dessus.

Lot « L'effectif complet » (R195) : avant d'écrire, l'appel lit aussi la
liste du serveur (`lister_serveur`, `GET /guilds/{guild}/members`) -- sa
seule lecture qui demande l'intent « Server Members ». Tout membre sans
profil qui passe R183 reçoit un profil, nommé comme à la connexion et au clic
RSVP, puis passe par `appliquer_roles`. Un départ reste une lecture
10007/10013 par identifiant, jamais une absence de la liste ; si la liste
manque ou se contredit, personne n'entre, le reste de l'appel se fait, et le
compte rendu porte `liste`.

Lot « rr-acces-premiere-connexion » : une fiche jamais venue avant l'appel (sans rôle, ni connexion
ni réponse) compte comme nouvelle au seul compte rendu : un rôle reçu en fait une arrivée, et son
départ ne la nomme pas.

Les noms et les avatars des profils existants ne sont pas touchés : le
moteur rattache les vols par le nom. Déploiement mono-processus (`entrypoint.sh`, un seul uvicorn) :
le verrou et le dernier compte rendu vivent en mémoire de processus, comme le
cache de la porte (`auth._app_access_cache`).
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from functools import partial
from typing import Awaitable, Callable, Iterable, Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app import effectif, relances, taches
from app.auth import _app_access_role_ids, acces_serveur_ouvert
from app.capabilities import _amis_role_ids, _roles_amies
from app.config import settings
from app.db import AsyncSessionLocal
from app.discord_rsvp import _bot_request
from app.models import Profile, Squadron, SquadronMembership
from app.squadron import (
    _resolve_squadron_ids, appliquer_roles, joindre_escadrilles, role_ecrit_depuis, verrou_personne,
)

logger = logging.getLogger(__name__)

DELAI_DEMARRAGE_S = 60
INTERVALLE_S = 24 * 3600
REESSAI_S = 15 * 60  # lot « rr-appel-apres-config » : l'attente après un appel en échec
PAUSE_S = 0.25
_DEPARTS = (10007, 10013)  # membre inconnu, compte supprimé
PAGE = 1000  # lot « L'effectif complet » : le maximum de Discord par page
PAGES_MAX = 50

HORS = "hors"
FA = "FA"
RESERVE = "reserve"  # lot « plusieurs escadrilles » : le repère d'un membre réserve seule, jamais une case
AMIE = "amie:"  # lot « rr-v1.1.0+34 » : le préfixe de la case d'une escadrille amie

_verrou = asyncio.Lock()
_dernier: Optional[dict] = None
# Lot « rr-appel-apres-config » : l'état de `demander_appel`. `_en_cours` : un
# appel demandé tourne ; `_suivant` : la source du seul appel de plus à faire
# après lui, None s'il n'y en a pas.
_en_cours = False
_suivant: Optional[str] = None


class AppelInterrompu(Exception):
    """Une réponse que l'appel ne sait pas lire : il n'écrit rien."""


def dernier_appel() -> Optional[dict]:
    """Le compte rendu du dernier appel, None s'il n'y en a pas encore eu."""
    return _dernier


def lecture(statut: Optional[int], corps) -> Optional[set[str]]:
    """Ce qu'une réponse de Discord dit d'un membre. Pure. `statut` None :
    Discord injoignable. 200 -> ses rôles ; 404 « membre inconnu » ou
    « compte supprimé » -> None, il est parti ; tout le reste lève
    `AppelInterrompu`."""
    if statut is None:
        raise AppelInterrompu("Discord injoignable")
    if statut == 200 and isinstance(corps, dict):
        return {str(r) for r in corps.get("roles", [])}
    if statut == 404 and isinstance(corps, dict) and corps.get("code") in _DEPARTS:
        return None
    raise AppelInterrompu(f"réponse HTTP {statut}")


def en_attente(corps) -> bool:
    """Lot « L'accès de tout le serveur » : le membre n'a pas encore accepté le règlement du
    serveur (`pending`, dans la réponse que l'appel lit déjà). Pure."""
    return isinstance(corps, dict) and bool(corps.get("pending"))


def peut_entrer(profile_id: int, roles: Optional[set[str]], porte: set[str]) -> bool:
    """Le prédicat de la porte, celui d'`auth.callback`. Pure : présent sur
    le serveur (`roles` non None), et administrateur ou porteur d'un rôle de
    l'écran Droits (`porte`)."""
    if roles is None:
        return False
    return str(profile_id) in settings.admin_ids_set or bool(roles & porte)


async def collecter(
    ids: Iterable[int],
    lire: Callable[[int], Awaitable[Optional[set[str]]]],
    pause: float = PAUSE_S,
) -> dict:
    """Lit chaque membre, dans l'ordre, sans rien écrire. `AppelInterrompu`
    remonte telle quelle : l'appelant n'applique alors rien."""
    lus: dict = {}
    for pid in ids:
        lus[pid] = await lire(pid)
        if pause:
            await asyncio.sleep(pause)
    return lus


def est_amie(case) -> bool:
    """Lot « rr-v1.1.0+34 » : vrai pour la case d'une escadrille amie (`AMIE` + désignation). Pure."""
    return isinstance(case, str) and case.startswith(AMIE)


def case_de(dehors: bool, escadrille: Optional[str], amie: Optional[str]) -> str:
    """Lot « rr-v1.1.0+34 » : la case d'un profil. Pure. `HORS` s'il est archivé ou hors effectif ;
    sinon la désignation de son escadrille active ; sinon `AMIE` + la désignation de son escadrille
    amie ; sinon `FA`."""
    if dehors:
        return HORS
    if escadrille:
        return escadrille
    if amie:
        return AMIE + amie
    return FA


def compte_rendu(avant: dict, apres: dict, noms: dict) -> dict:
    """Ce qui a changé, d'une case à l'autre. Pure. Une case vaut
    l'identifiant de l'escadrille active, `FA` ou `HORS`. Les destinations
    d'escadrille d'abord, par identifiant ; les passages en Free Agent
    ensuite ; les noms par
    ordre alphabétique, sans tenir compte de la casse.

    Lot « L'effectif complet » (R195) : un profil absent d'`avant` est une
    arrivée -- groupée par destination comme un changement de case.

    Lot « rr-v1.1.0+34 » (R1120) : une case vaut aussi `AMIE` + la désignation d'une escadrille
    amie. Un groupe vers une amie porte `"amie": True` et se range après l'escadre, avant les
    Free Agents ; une amie qui part (vers `HORS`) va à `quittent`, groupée par amie (`de`), jamais à
    `sortent` ; un retour de `HORS` vers une amie est un passage (`bougent`), jamais `reviennent`."""
    def tri(ids):
        return sorted((noms[i] for i in ids), key=str.casefold)

    def groupe(v, ids):
        if est_amie(v):
            return {"vers": v[len(AMIE):], "amie": True, "noms": tri(ids)}
        return {"vers": None if v == FA else v, "noms": tri(ids)}

    def groupes(par_case):
        return [
            groupe(v, ids)
            for v, ids in sorted(par_case.items(), key=lambda kv: (kv[0] == FA, est_amie(kv[0]), kv[0]))
        ]
    sortent = [i for i in apres if apres[i] == HORS and avant.get(i) not in (HORS, None) and not est_amie(avant[i])]
    reviennent = [i for i in apres if avant.get(i) == HORS and apres[i] != HORS and not est_amie(apres[i])]
    quittent: dict = {}
    vers: dict = {}
    arrivent: dict = {}
    for i, b in apres.items():
        a = avant.get(i)
        if a is None:
            if b != HORS:
                arrivent.setdefault(b, []).append(i)
        elif b == HORS and est_amie(a):
            quittent.setdefault(a[len(AMIE):], []).append(i)
        elif a != b and (HORS not in (a, b) or (a == HORS and est_amie(b))):
            vers.setdefault(b, []).append(i)
    return {
        "sortent": tri(sortent),
        "quittent": [{"de": d, "noms": tri(ids)} for d, ids in sorted(quittent.items())],
        "bougent": groupes(vers),
        "reviennent": tri(reviennent),
        "arrivent": groupes(arrivent),
    }


def liste_incomplete(listes: set, avant: dict, lus: dict) -> bool:
    """Lot « L'effectif complet » (R195). Pure. La liste du serveur se
    contredit si un profil de l'effectif (case autre que `HORS`) en est
    absent alors que sa lecture directe le dit présent (`lus` non None)."""
    return any(c != HORS and pid not in listes and lus.get(pid) is not None for pid, c in avant.items())


async def _cases(db) -> tuple[dict, dict]:
    """La case de chaque profil, et son nom : l'identifiant de son escadrille
    active, `FA`, ou `HORS` s'il est archivé -- la lecture de l'organigramme.
    Lot « rr-v1.1.0+34 » : ou `AMIE` + la désignation de son escadrille amie (`case_de`).

    Lot « Un membre peut appartenir à plusieurs escadrilles » : un membre de plusieurs
    escadrilles non réserve a pour case leurs désignations jointes (« · », ordre des ids) ; une
    escadrille de réserve ne compte pas dans la case, et un membre RÉSERVE SEULE n'a pas de case
    (`effectif.reserve_seule`) : ni dans les comptes ni dans les mouvements de l'appel."""
    par_profil: dict[int, list[str]] = {}
    for pid, designation in (await db.execute(
        select(SquadronMembership.profile_id, Squadron.designation)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(
            SquadronMembership.ended_at.is_(None),
            Squadron.status == "actif",
            Squadron.reserve.is_(False),
        )
        .order_by(Squadron.id.asc())
    )).all():
        par_profil.setdefault(pid, []).append(designation)
    ouvertes = {pid: joindre_escadrilles(designations) for pid, designations in par_profil.items()}
    dehors = await effectif.hors_effectif(db)
    reserve = await effectif.reserve_seule(db)
    # Lot « rr-v1.1.0+34 » (R1120) : la désignation de chaque escadrille amie, pour la case
    # de ses pilotes (`Profile.escadrille_amie_id`).
    amies = dict((await db.execute(
        select(Squadron.id, Squadron.designation).where(Squadron.amie.is_(True))
    )).all())
    cases, noms = {}, {}
    for p in (await db.execute(select(Profile))).scalars().all():
        if p.id in reserve:
            continue
        # Lot « rr-admin-hors-effectif » (R1004) : l'administrateur hors
        # effectif se range en HORS, comme un archivé -- sans être archivé.
        cases[p.id] = case_de(
            p.archived_at is not None or p.id in dehors, ouvertes.get(p.id), amies.get(p.escadrille_amie_id)
        )
        noms[p.id] = p.global_name or p.username
    return cases, noms


async def _lire_membre(profile_id: int, attente: Optional[set] = None) -> Optional[set[str]]:
    """Les rôles d'un membre (`lecture`) ; `attente`, s'il est donné, recueille les `pending`."""
    reponse = await _bot_request("GET", f"/guilds/{settings.DISCORD_GUILD_ID}/members/{profile_id}")
    if reponse is None:
        return lecture(None, None)
    try:
        corps = reponse.json()
    except ValueError:
        corps = None
    roles = lecture(reponse.status_code, corps)
    if attente is not None and roles is not None and en_attente(corps):
        attente.add(profile_id)
    return roles


async def lister_serveur() -> tuple[Optional[list], Optional[str]]:
    """Lot « L'effectif complet » (R195) : tous les membres du serveur, page
    par page -- la seule lecture de l'appel qui demande l'intent « Server
    Members ». Rend `(membres, None)` ou `(None, motif)`, jamais d'exception.
    Une liste vide est un motif, jamais un serveur vide : le bot en est
    membre."""
    membres: list = []
    apres = "0"
    for _ in range(PAGES_MAX):
        reponse = await _bot_request(
            "GET", f"/guilds/{settings.DISCORD_GUILD_ID}/members?limit={PAGE}&after={apres}"
        )
        if reponse is None:
            return None, "Discord injoignable"
        if reponse.status_code != 200:
            return None, f"HTTP {reponse.status_code}"
        try:
            page = reponse.json()
        except ValueError:
            page = None
        if not isinstance(page, list):
            return None, "réponse illisible"
        membres += page
        if len(page) < PAGE:
            break
        apres = str(max(int(m["user"]["id"]) for m in page))
    else:
        return None, f"plus de {PAGES_MAX} pages"
    if not membres:
        return None, "liste vide"
    return membres, None


async def _entrants(db, avant: dict, lus: dict, porte: set[str], ouvert: bool = False) -> tuple[list, Optional[str]]:
    """Lot « L'effectif complet » (R195) : les membres du serveur sans
    profil qui passent R183 -- le rôle d'une escadrille active, ou le droit
    d'entrée --, ou, option « tout le serveur » allumée (`ouvert`), qui ne
    sont pas `pending` ; avec leurs rôles. Lecture seule. Rend `(entrants, motif)` :
    si la liste manque ou se contredit, personne n'entre et `motif` dit
    pourquoi. Les bots n'entrent jamais."""
    membres, motif = await lister_serveur()
    if motif:
        return [], motif
    humains = [m for m in membres if not (m.get("user") or {}).get("bot")]
    if liste_incomplete({int(m["user"]["id"]) for m in humains}, avant, lus):
        return [], "liste incomplète"
    entrants = []
    for m in humains:
        uid = int(m["user"]["id"])
        if uid in avant:
            continue
        roles = {str(r) for r in m.get("roles", [])}
        if peut_entrer(uid, roles, porte) or await _resolve_squadron_ids(db, roles) or (ouvert and not en_attente(m)):
            entrants.append((m, roles))
    return entrants, None


async def _creer_profil(db, membre: dict, roles: set[str]) -> int:
    """Lot « L'effectif complet » (R195) : le profil d'un membre jamais vu,
    nommé comme à la connexion et au clic RSVP -- pseudo du serveur, sinon
    nom global, sinon identifiant --, avec son avatar et sans
    `last_login_at`. Un profil né entre-temps n'est jamais réécrit (R185)."""
    u = membre["user"]
    await db.execute(
        pg_insert(Profile)
        .values(
            id=int(u["id"]),
            username=u["username"],
            global_name=membre.get("nick") or u.get("global_name") or u["username"],
            avatar_hash=u.get("avatar"),
            roles_snapshot=sorted(roles),
        )
        .on_conflict_do_nothing(index_elements=[Profile.id])
    )
    await db.commit()
    return int(u["id"])


async def _appel(source: str) -> dict:
    cr = {"at": datetime.now(timezone.utc).isoformat(), "source": source, "lus": 0,
          "sortent": [], "bougent": [], "reviennent": [], "arrivent": [], "liste": None,
          "erreur": None}
    if not settings.DISCORD_BOT_TOKEN:
        cr["erreur"] = "pas de jeton bot"
        return cr
    async with AsyncSessionLocal() as db:
        avant, _noms = await _cases(db)
        # Lot « rr-acces-premiere-connexion » : les jamais venues d'avant l'appel, option allumée
        # ou non ; seul le compte rendu les tient pour absentes d'`avant`.
        jamais = await effectif.sans_role_jamais_venus(db)
        # Lot « plusieurs escadrilles » : un membre réserve seule n'a pas de case, mais
        # l'appel le lit et applique ses rôles comme ceux de tous ; `connus` le garde hors des
        # entrants et de la liste du serveur, `avant` seul fait les comptes.
        # Lot « rr-acces-premiere-connexion » : masquée de l'effectif, une jamais venue reste une
        # fiche en place pour l'appel (lecture, contrôle de la liste, entrants).
        connus = {**avant, **{pid: FA for pid in jamais},
                  **{pid: RESERVE for pid in await effectif.reserve_seule(db)}}
        attente: set = set()  # les `pending`
        # Lot « Rejoindre une escadrille depuis Discord » : un rôle écrit par le bot à partir d'ici rend la
        # lecture de ce pilote périmée -- son geste a déjà appliqué les rôles d'après.
        debut = time.monotonic()
        try:
            lus = await collecter(sorted(connus), partial(_lire_membre, attente=attente))
        except AppelInterrompu as exc:
            cr["erreur"] = str(exc)
            return cr
        porte = await _app_access_role_ids(db)
        amis = await _amis_role_ids(db)
        roles_amies = await _roles_amies(db)  # lot « Les escadrilles amies »
        ouvert = await acces_serveur_ouvert(db)  # lot « L'accès de tout le serveur »
        entrants, cr["liste"] = await _entrants(db, connus, lus, porte, ouvert)
        # Les fiches en place (non archivées) : un `pending` déjà à l'effectif y reste sous l'option.
        en_place = set()
        if ouvert and attente:
            en_place = set((await db.execute(select(Profile.id).where(Profile.archived_at.is_(None)))).scalars().all())
        for pid, roles in lus.items():
            entre = peut_entrer(pid, roles, porte | amis | roles_amies) or (
                ouvert and roles is not None and (pid not in attente or pid in en_place)
            )
            async with verrou_personne(pid):
                if not role_ecrit_depuis(pid, debut):
                    await appliquer_roles(db, pid, roles or set(), entre)
        for membre, roles in entrants:
            pid = int(membre["user"]["id"])
            async with verrou_personne(pid):
                if not role_ecrit_depuis(pid, debut):
                    uid = await _creer_profil(db, membre, roles)
                    await appliquer_roles(
                        db, uid, roles, peut_entrer(uid, roles, porte) or (ouvert and not en_attente(membre))
                    )
        apres, noms = await _cases(db)
    cr["lus"] = sum(1 for pid in lus if pid in avant)   # un membre réserve seule n'est lu que pour ses rôles : aucun compte de l'appel
    cr.update(compte_rendu({pid: case for pid, case in avant.items() if pid not in jamais}, apres, noms))
    return cr


async def faire_appel(source: str) -> dict:
    """Fait l'appel, un seul à la fois. Un appel déjà en cours n'en lance pas
    un second : on attend sa fin et l'on rend son compte rendu."""
    global _dernier
    if _verrou.locked():
        async with _verrou:
            return _dernier
    async with _verrou:
        _dernier = await _appel(source)
        # Lot « Les relances » (R3) : la passe tourne à la fin de chaque appel
        # réussi, sous le même verrou, et se termine avant que la main soit
        # rendue. Une erreur de la passe se journalise : elle ne change ni le
        # compte rendu de l'appel, ni son issue.
        if not _dernier.get("erreur"):
            try:
                bilan = await relances.passe()
                logger.info("Relances (%s) : %s", source, bilan)
            except Exception:
                logger.exception("Relances : erreur de la passe")
    logger.info("Appel (%s) : %s", source, _dernier)
    return _dernier


async def passe_apres_reglage() -> None:
    """Lot « Les relances nominatives » (R5). Après chaque enregistrement
    réussi de `PUT /command/rights/relances`, la passe des relances tourne SOUS
    le verrou de l'appel -- jamais en même temps qu'un appel ni qu'une autre
    passe -- et se termine avant que la route réponde. Un destinataire ajouté
    reçoit ainsi aussitôt la liste en cours ; c'est la règle R4 des relances
    qui décide de ce qui part (un destinataire déjà prévenu ne reçoit rien).
    Sans jeton bot, `relances.passe` ne fait rien. Une erreur se journalise :
    l'enregistrement du réglage tient, la route répond 200."""
    async with _verrou:
        try:
            bilan = await relances.passe()
            logger.info("Relances (reglage) : %s", bilan)
        except Exception:
            logger.exception("Relances : erreur de la passe")


def prochaine_attente(cr: Optional[dict]) -> tuple[int, str]:
    """Lot « rr-appel-apres-config ». Pure. L'attente avant le prochain appel
    de la boucle et sa source : `REESSAI_S` et `"reessai"` après un appel dont
    le compte rendu porte `erreur` (ou qui n'a rien rendu), `INTERVALLE_S` et
    `"quotidien"` après un appel réussi."""
    if not cr or cr.get("erreur"):
        return REESSAI_S, "reessai"
    return INTERVALLE_S, "quotidien"


async def _appels_demandes() -> None:
    """Fait l'appel demandé -- après celui qui tourne déjà, s'il y en a un --,
    puis, si d'autres demandes sont arrivées pendant qu'il tournait, UN seul
    appel de plus, de la dernière source retenue. Jamais fatale : une erreur
    se journalise."""
    global _en_cours, _suivant
    try:
        while True:
            if _verrou.locked():
                async with _verrou:  # un appel (boucle, bouton) tourne : on passe après lui
                    pass
            source, _suivant = _suivant, None
            try:
                await faire_appel(source)
            except Exception:
                logger.exception("Appel (%s) : erreur non bloquante", source)
            if _suivant is None:
                return
    finally:
        # Même une tâche annulée libère les demandes suivantes.
        _en_cours = False


def demander_appel(source: str) -> None:
    """Lot « rr-appel-apres-config ». Synchrone, sans attente : l'appel que
    réclame un réglage enregistré (jeton du bot, rôles d'accès, rôle d'une
    escadrille). Aucun appel en cours : il part en tâche de fond. Un appel en
    cours : UN seul appel de plus, après lui, quel que soit le nombre de
    demandes reçues entre-temps (la source retenue est la dernière). Le verrou
    `_verrou` reste le seul garde de `faire_appel`."""
    global _en_cours, _suivant
    _suivant = source
    if _en_cours:
        return
    _en_cours = True
    taches.lancer(_appels_demandes())


async def boucle_appel() -> None:
    """Tâche de fond lancée par le lifespan (`app/main.py`) : un appel après
    `DELAI_DEMARRAGE_S`, puis, selon `prochaine_attente`, `INTERVALLE_S`
    secondes après un appel réussi ou `REESSAI_S` après un échec. Jamais
    fatale : une erreur se journalise, la boucle continue."""
    await asyncio.sleep(DELAI_DEMARRAGE_S)
    source = "demarrage"
    while True:
        cr = None
        try:
            cr = await faire_appel(source)
        except Exception:
            logger.exception("Appel : erreur non bloquante")
        attente, source = prochaine_attente(cr)
        await asyncio.sleep(attente)
