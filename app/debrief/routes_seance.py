"""Lot « La route prévue » (`rr-v2.0.1+17`) -- les routes d'une séance, côté base : lire les travaux partagés et
les vols remis du jour, retrouver la route de chaque vol (`lire`), poser ou retirer un choix à la main, garder les routes quand la
purge efface ces dépôts, porter les choix à travers une fusion. Le calcul, pur, est dans `routes_prevues.py`.

Qui voit une route : quiconque voit la séance ; pour un évènement privé, ses seuls inscrits (`present`, `maybe`) --
ni un administrateur non inscrit, ni un invité, ni qui n'entre que par l'ouverture à tout le serveur. Les copies d'une route forment un groupe : la route d'un vol se
choisit entre les groupes, sans regarder qui lit, puis chacun voit du groupe le premier membre qu'il a le droit de
voir. Aucun : le groupe est masqué, et rien dans la réponse ne le dit.

Rien ici ne valide (`commit`) : l'appelant le fait. Les fichiers se lisent et les calculs se font hors de la
boucle d'évènements (`asyncio.to_thread`).
"""
from __future__ import annotations

import asyncio
import logging
import math
import uuid
import zlib
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import depots
from app.auth import entrant_sans_role
from app.capabilities import can_edit_session, est_invite
from app.debrief import carte, engine, routes_prevues
from app.debrief import pistes as pistes_mod
from app.debrief_models import DebriefEvent, DebriefFlight, DebriefSession, RouteChoix, RouteGardee
from app.events import _effective_occurrence
from app.models import Depot, Event, Presence

logger = logging.getLogger(__name__)

# Deux mémoires bornées, par `sha256` du fichier : les routes d'un dépôt, les groupes d'un `.rrlog`. La plus
# ancienne entrée sort. Rien d'autre ne reste en mémoire.
MEMOIRE_MAX = 64
_memoire_routes: dict[str, list[dict]] = {}
_memoire_groupes: dict[str, dict[str, str]] = {}


def _retenir(memoire: dict, cle: str, valeur) -> None:
    memoire[cle] = valeur
    while len(memoire) > MEMOIRE_MAX:
        del memoire[next(iter(memoire))]


# Lot « La route d'un vol remis » (`rr-v2.0.1+38`) : les dépôts qui portent des routes, et leur lecteur.
_LECTEURS = {"travail": routes_prevues.lire_travail, "paquet": routes_prevues.lire_paquet}


def _lire_et_extraire(depot_id: uuid.UUID, kind: str) -> tuple[list[dict], str] | None:
    lu = depots._lire_fichier(depot_id)
    if lu is None:
        return None
    octets, sha = lu
    return _LECTEURS[kind](octets), sha


async def _routes_du_travail(depot_id: uuid.UUID, sha256: str, kind: str) -> list[dict]:
    """Les routes d'un travail ou d'un vol remis (`kind`) ; `[]` quand son fichier manque ou ne se lit pas (le journal le dit, sans
    nom). La liste rendue est celle de la mémoire : l'appelant ne la modifie pas."""
    if sha256 in _memoire_routes:
        return _memoire_routes[sha256]
    lu = await asyncio.to_thread(_lire_et_extraire, depot_id, kind)
    if lu is None:
        return []
    routes, sha = lu
    _retenir(_memoire_routes, sha, routes)
    return routes


async def _jours_avec_seance(db: AsyncSession, jours: set[date]) -> set[date]:
    """Ceux des `jours` qui ont au moins une séance : une requête bornée, puis le filtre par `jour_de_soiree`."""
    from app.debrief.api import jour_de_soiree   # à l'appel : `api` importe ce module en tête

    def minuit(jour: date) -> datetime:
        return datetime(jour.year, jour.month, jour.day, tzinfo=timezone.utc)

    lignes = await db.execute(
        select(DebriefSession.reference_time, DebriefSession.mission_date).where(
            or_(
                and_(
                    DebriefSession.reference_time >= minuit(min(jours)) - timedelta(days=1),
                    DebriefSession.reference_time < minuit(max(jours)) + timedelta(days=2),
                ),
                and_(DebriefSession.reference_time.is_(None), DebriefSession.mission_date.in_(jours)),
            )
        )
    )
    return {jour_de_soiree(reference, mission) for reference, mission in lignes.all()} & jours


# --- La purge des dépôts --------------------------------------------------------------------


async def garder_routes(db: AsyncSession, depot_ids: list) -> None:
    """Avant que la purge n'efface les dépôts `depot_ids`, dans sa transaction : les routes de chaque `travail`
    ou `paquet` dont le jour a au moins une séance se gardent (rien si la liste est vide ; une ligne déjà là se remplace)."""
    travaux = (
        await db.execute(select(Depot).where(Depot.id.in_(depot_ids), Depot.kind.in_(tuple(_LECTEURS))))
    ).scalars().all()
    if not travaux:
        return
    jours = await _jours_avec_seance(db, {d.occ_date for d in travaux})
    for depot in travaux:
        if depot.occ_date not in jours:
            continue
        try:
            routes = await _routes_du_travail(depot.id, depot.sha256, depot.kind)
        except Exception as exc:   # un travail illisible n'arrête pas la purge : il s'efface comme les autres
            logger.warning("Route prévue : un travail échu ne se lit pas (%s)", type(exc).__name__)
            continue
        if not routes:
            continue
        valeurs = {
            "event_id": depot.event_id, "occ_date": depot.occ_date, "profile_id": depot.profile_id,
            "depose_le": depot.updated_at, "routes": routes,
        }
        await db.execute(
            pg_insert(RouteGardee)
            .values(depot_id=depot.id, **valeurs)
            .on_conflict_do_update(index_elements=[RouteGardee.depot_id], set_=valeurs)
        )


async def effacer_routes_sans_seance(db: AsyncSession) -> int:
    """Efface les routes gardées dont le jour n'a plus aucune séance ; rend leur compte."""
    gardees = (await db.execute(select(RouteGardee.depot_id, RouteGardee.occ_date))).all()
    if not gardees:
        return 0
    jours = await _jours_avec_seance(db, {jour for _depot_id, jour in gardees})
    orphelines = [depot_id for depot_id, jour in gardees if jour not in jours]
    if orphelines:
        await db.execute(delete(RouteGardee).where(RouteGardee.depot_id.in_(orphelines)))
    return len(orphelines)


# --- La fusion de deux séances --------------------------------------------------------------


async def fusionner_choix(db: AsyncSession, source_id: uuid.UUID, gardee_id: uuid.UUID) -> None:
    """Les choix à la main de la séance absorbée (fusion, ou source vidée par un déplacement) rejoignent la séance
    gardée, sauf pour un objet qui y a déjà le sien. Ceux qui restent tombent avec la séance absorbée
    (`ON DELETE CASCADE`) : à appeler avant sa suppression."""
    async def objets(session_id):
        return (
            await db.execute(select(RouteChoix.object_id).where(RouteChoix.session_id == session_id))
        ).scalars().all()

    source = await objets(source_id)
    if not source:
        return
    deja = set(await objets(gardee_id))
    a_deplacer = [o for o in source if o not in deja]
    if a_deplacer:
        await db.execute(
            update(RouteChoix)
            .where(RouteChoix.session_id == source_id, RouteChoix.object_id.in_(a_deplacer))
            .values(session_id=gardee_id)
        )


# --- Lire les routes d'une séance -----------------------------------------------------------

RAYON_HELICO_KM, RAYON_AVION_KM = 2.0, 5.0


async def _routes_du_jour(db: AsyncSession, user: dict, jour: date, theatre: str) -> list[list[dict]]:
    """Les routes du jour sur ce théâtre, par groupes de copies. Chaque route porte en plus `depose_le`,
    `profile_id`, `depot_id`, `event_id` et `visible` (`user` peut-il la voir ?).

    Les sources : les travaux et les vols remis déposés ce jour-là et les routes gardées du même jour, dont
    l'occurrence existe ; pour un même dépôt, le dépôt l'emporte. Pour un même vol, le dépôt le plus récent."""
    travaux = (
        await db.execute(select(Depot).where(Depot.kind.in_(tuple(_LECTEURS)), Depot.occ_date == jour))
    ).scalars().all()
    deposes = {d.id for d in travaux}
    gardees = [
        g for g in (await db.execute(select(RouteGardee).where(RouteGardee.occ_date == jour))).scalars().all()
        if g.depot_id not in deposes
    ]
    if not travaux and not gardees:
        return []

    ids = {x.event_id for x in (*travaux, *gardees)}
    evenements = {
        e.id: e for e in (await db.execute(select(Event).where(Event.id.in_(ids)))).scalars().all()
    }
    tenus = set()   # les évènements qui ont une occurrence ce jour-là
    for event_id, evenement in evenements.items():
        occurrence, _ = await _effective_occurrence(db, evenement, jour)
        if occurrence is not None:
            tenus.add(event_id)
    prives = {event_id for event_id in tenus if evenements[event_id].prive}
    inscrit: set = set()
    # Lot « L'accès de tout le serveur » : l'entrant sans rôle, comme l'invité, même inscrit autrefois.
    if prives and not est_invite(user) and not await entrant_sans_role(db, user["id"], user.get("roles", [])):
        reponses = await db.execute(
            select(Presence.event_id, Presence.state).where(
                Presence.profile_id == int(user["id"]), Presence.occ_date == jour, Presence.event_id.in_(prives),
            )
        )
        inscrit = {event_id for event_id, etat in reponses.all() if etat in ("present", "maybe")}

    toutes: list[dict] = []

    def ajouter(depot_id, event_id, profile_id, depose_le, routes) -> None:
        visible = event_id not in prives or event_id in inscrit
        toutes.extend(
            r | {"cle": f"{depot_id}/{r['cle']}", "depose_le": depose_le, "profile_id": profile_id,
                 "depot_id": depot_id, "event_id": event_id, "visible": visible}
            for r in routes if r["theatre"] == theatre
        )

    for d in travaux:
        if d.event_id in tenus:
            ajouter(d.id, d.event_id, d.profile_id, d.updated_at, await _routes_du_travail(d.id, d.sha256, d.kind))
    for g in gardees:
        if g.event_id in tenus:
            ajouter(g.depot_id, g.event_id, g.profile_id, g.depose_le, g.routes)
    return routes_prevues.grouper_copies(routes_prevues.remplacer(toutes))


def _lire_pistes(session_id: str, chemin: Path):
    """Le fichier des pistes, ou `None` s'il manque ou ne se lit pas (journalisé, comme `/pistes`)."""
    if not chemin.exists():
        return None
    try:
        return pistes_mod.lire_fichier(chemin)
    except (OSError, EOFError, ValueError, zlib.error) as exc:
        logger.warning("Route prévue : pistes illisibles pour la session %s : %r", session_id[:8], exc)
        return None


async def _groupes_de_la_session(db: AsyncSession, session_id: uuid.UUID) -> dict[str, str]:
    """Le groupe DCS de chaque objet, lu dans les `.rrlog` de la séance (ses parties, dans l'ordre du dépôt)."""
    groupes: dict[str, str] = {}
    depots_rrlog = await engine._rrlogs_de_la_session(db, session_id)
    for u in sorted(depots_rrlog, key=lambda u: (str(u.uploaded_at), u.sha256)):
        lus = _memoire_groupes.get(u.sha256)
        if lus is None:
            try:
                if not u.raw_stored_path:
                    raise FileNotFoundError
                lus = await asyncio.to_thread(routes_prevues.groupes_du_rrlog, u.raw_stored_path)
            except (OSError, EOFError, zlib.error) as exc:
                logger.warning("Route prévue : un journal du serveur DCS ne se lit pas (%s)", type(exc).__name__)
                continue
            _retenir(_memoire_groupes, u.sha256, lus)
        for objet, groupe in lus.items():
            groupes.setdefault(objet, groupe)
    return groupes


def _entier(secondes: float | None) -> int | None:
    """À la seconde, 0,5 vers le haut."""
    return None if secondes is None else math.floor(secondes + 0.5)


def _point_servi(p: dict) -> dict:
    t = _entier(p["t"])
    return {
        "nom": p["nom"], "lat": p["lat"], "lon": p["lon"], "alt": p["alt"], "ref": p["ref"],
        "t": None if t is None else t % 86400, "ecoule": _entier(p["ecoule"]),
    }


def _premiere_visible(membres: list[dict]) -> dict | None:
    """Le membre d'un groupe de copies que la personne voit : le premier qu'elle a le droit de voir."""
    return next((r for r in membres if r["visible"]), None)


def _calculer(theatre: str, horloge_s: float | None, objets: list[dict], vols: list[tuple], evenements: list[tuple],
              choix: dict[str, str | None], groupes: dict[str, str], copies: list[list[dict]]) -> dict[str, dict]:
    """Par vol qui a une trace : sa route, puis ses passages et ses écarts, arrondis à la sortie. Synchrone et sans
    base : l'appelant la passe à `asyncio.to_thread`. `vols` : `(id, object_id, type)`."""
    par_objet = {o["id"]: o for o in objets}
    vues = {membres[0]["cle"]: _premiere_visible(membres) for membres in copies}
    decollages: dict[str, list[float]] = defaultdict(list)
    poses: dict[str, list[float]] = defaultdict(list)
    for genre, objet, t in evenements:
        (decollages if genre == "takeoff" else poses)[objet].append(t)

    rendus: dict[str, dict] = {}
    for vol_id, objet, type_vol in vols:
        suivi = par_objet.get(objet) if objet else None
        if suivi is None:
            continue
        morceaux = []
        for m in suivi["morceaux"]:
            morceau = []
            for t, x, y in zip(m["t"], m["x"], m["y"]):
                lon, lat = carte.dcs_vers_lonlat(theatre, x, y)
                morceau.append((t, lat, lon))
            morceaux.append(morceau)
        if not any(morceaux):
            continue
        trace = routes_prevues.Trace(morceaux)
        rayon = RAYON_HELICO_KM if suivi["categorie"] == "helico" else RAYON_AVION_KM
        lus: dict[str, list] = {}

        def passes_de(route: dict) -> list:
            if route["cle"] not in lus:
                lus[route["cle"]] = routes_prevues.points_passes(
                    trace, route["points"], rayon, decollages.get(objet, ()), poses.get(objet, ()))
            return lus[route["cle"]]

        fait = {"cle": choix[objet]} if objet in choix else None
        tete, origine = routes_prevues.choisir(copies, fait, groupes.get(objet), type_vol, passes_de)
        route = None if tete is None else vues[tete]
        if tete is not None and route is None:
            origine = None
        entree = {
            "cle": None if route is None else route["cle"], "origine": origine,
            "mode": None, "depuis": None, "passages": [],
        }
        if route is not None:
            points = route["points"]   # ceux de la copie que la personne voit : ses heures
            passages = routes_prevues.completer(trace, points, passes_de(route))
            ecarts = routes_prevues.ecarts(points, passages, horloge_s)
            entree["mode"], entree["depuis"] = ecarts["mode"], ecarts["depuis"]
            entree["passages"] = [
                {
                    "t": None if p["t"] is None else round(p["t"], 1),
                    "km": None if p["km"] is None else round(p["km"], 2),
                    "ecart": _entier(e),
                }
                for p, e in zip(passages, ecarts["ecarts"])
            ]
        rendus[str(vol_id)] = entree
    return rendus


async def _contexte(db: AsyncSession, session: DebriefSession, user: dict, jour: date | None):
    """`(théâtre, routes par groupes de copies, pistes)`, ou `None` quand il n'y a rien à dire à `user` : sans jour,
    sans théâtre connu, sans aucune route qu'il voie ou sans pistes lisibles."""
    theatre = carte.theatre_connu((session.jeu or {}).get("theatre"))
    if jour is None or theatre is None or session.pistes is None:
        return None
    copies = await _routes_du_jour(db, user, jour, theatre)
    if not any(_premiere_visible(membres) for membres in copies):
        return None
    pistes = await asyncio.to_thread(_lire_pistes, str(session.id), engine._chemin_pistes(session.id))
    if pistes is None:
        return None
    return theatre, copies, pistes


async def cles_nommables(db: AsyncSession, session: DebriefSession, user: dict) -> set[str]:
    """Les clés que `user` peut choisir à la main : celles des routes qu'il a le droit de voir, copies comprises."""
    from app.debrief.api import jour_de_soiree   # à l'appel : `api` importe ce module en tête

    contexte = await _contexte(db, session, user, jour_de_soiree(session.reference_time, session.mission_date))
    if contexte is None:
        return set()
    return {r["cle"] for membres in contexte[1] for r in membres if r["visible"]}


async def lire(db: AsyncSession, session: DebriefSession, user: dict) -> dict:
    """La réponse de `GET /sessions/{id}/routes`, telle que `user` la voit. Sans jour, sans théâtre connu, sans
    pistes lisibles ou sans aucune route qu'il voie : `routes` et `vols` vides. Un nombre fixe de requêtes, quel que
    soit le nombre de vols (une par évènement du jour pour son occurrence)."""
    from app.debrief.api import (   # à l'appel : `api` importe ce module en tête
        _noms_membres_bulk, _peut_corriger_periode, jour_de_soiree,
    )

    editer = await can_edit_session(db, user)
    jour = jour_de_soiree(session.reference_time, session.mission_date)
    reponse = {
        "id": str(session.id), "jour": jour.isoformat() if jour else None, "peut_choisir": editer,
        "routes": [], "vols": {},
    }
    contexte = await _contexte(db, session, user, jour)
    if contexte is None:
        return reponse
    theatre, copies, pistes = contexte
    visibles = [r for membres in copies if (r := _premiere_visible(membres))]

    vols = (
        await db.execute(
            select(DebriefFlight.id, DebriefFlight.object_id, DebriefFlight.aircraft_type,
                   DebriefFlight.pilote_profile_id)
            .where(DebriefFlight.session_id == session.id)
        )
    ).all()
    evenements = (
        await db.execute(
            select(DebriefEvent.type, DebriefEvent.initiator_object_id, DebriefEvent.t)
            .where(DebriefEvent.session_id == session.id, DebriefEvent.type.in_(("takeoff", "land")))
        )
    ).all()
    choix = dict(
        (
            await db.execute(
                select(RouteChoix.object_id, RouteChoix.cle).where(RouteChoix.session_id == session.id)
            )
        ).all()
    )
    groupes = await _groupes_de_la_session(db, session.id)
    noms = await _noms_membres_bulk(db, {r["profile_id"] for r in visibles})

    calcules = await asyncio.to_thread(
        _calculer, theatre, session.horloge_mission_s, pistes.objets, [(v[0], v[1], v[2]) for v in vols],
        [tuple(e) for e in evenements], choix, groupes, copies,
    )
    invite = est_invite(user)
    for vol_id, _objet, _type, pilote in vols:
        entree = calcules.get(str(vol_id))
        if entree is not None:
            reponse["vols"][str(vol_id)] = {
                "cle": entree["cle"], "origine": entree["origine"],
                "peut_choisir": not invite and _peut_corriger_periode(pilote, user["id"], editer),
                "mode": entree["mode"], "depuis": entree["depuis"], "passages": entree["passages"],
            }
    reponse["routes"] = [
        {
            "cle": r["cle"], "vol": r["vol"], "route": r["route"], "types": list(r["types"]),
            "par": noms.get(r["profile_id"]), "points": [_point_servi(p) for p in r["points"]],
            "source": r.get("source", "travail"),   # `lire_travail` n'en donne pas
        }
        for r in sorted(visibles, key=lambda r: (r["vol"], r["route"], r["cle"]))
    ]
    return reponse


# --- Le choix à la main ---------------------------------------------------------------------


async def poser_choix(db: AsyncSession, session_id: uuid.UUID, object_id: str, cle: str | None,
                      profile_id: int) -> None:
    """La route choisie pour l'objet d'une séance (`cle` à `None` : aucune). Une seule instruction : deux choix
    simultanés font une ligne."""
    await db.execute(
        pg_insert(RouteChoix)
        .values(session_id=session_id, object_id=object_id, cle=cle, profile_id=profile_id)
        .on_conflict_do_update(
            index_elements=[RouteChoix.session_id, RouteChoix.object_id],
            set_={"cle": cle, "profile_id": profile_id, "updated_at": func.now()},
        )
    )


async def retirer_choix(db: AsyncSession, session_id: uuid.UUID, object_id: str) -> None:
    """Retour à l'automatique ; sans effet sans choix."""
    await db.execute(
        delete(RouteChoix).where(RouteChoix.session_id == session_id, RouteChoix.object_id == object_id)
    )
