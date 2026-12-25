"""Lot « La route prévue » (`rr-v2.0.1+17`) -- les routes d'une séance, côté base : lire les travaux partagés, les
garder quand la purge les efface, porter le choix à la main d'un vol à travers une fusion. Le calcul, pur, est
dans `routes_prevues.py`.

Rien ici ne valide (`commit`) : l'appelant le fait. Les fichiers se lisent et les calculs se font hors de la
boucle d'évènements (`asyncio.to_thread`).
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import depots
from app.debrief import routes_prevues
from app.debrief_models import DebriefSession, RouteChoix, RouteGardee
from app.models import Depot

logger = logging.getLogger(__name__)

# Deux mémoires bornées, par `sha256` du fichier : les routes d'un travail, les groupes d'un `.rrlog`. La plus
# ancienne entrée sort. Rien d'autre ne reste en mémoire.
MEMOIRE_MAX = 64
_memoire_routes: dict[str, list[dict]] = {}
_memoire_groupes: dict[str, dict[str, str]] = {}


def _retenir(memoire: dict, cle: str, valeur) -> None:
    memoire[cle] = valeur
    while len(memoire) > MEMOIRE_MAX:
        del memoire[next(iter(memoire))]


def _lire_et_extraire(depot_id: uuid.UUID) -> tuple[list[dict], str] | None:
    lu = depots._lire_fichier(depot_id)
    if lu is None:
        return None
    octets, sha = lu
    return routes_prevues.lire_travail(octets), sha


async def _routes_du_travail(depot_id: uuid.UUID, sha256: str) -> list[dict]:
    """Les routes d'un travail déposé ; `[]` quand son fichier manque ou ne se lit pas (le journal le dit, sans
    nom). La liste rendue est celle de la mémoire : l'appelant ne la modifie pas."""
    if sha256 in _memoire_routes:
        return _memoire_routes[sha256]
    lu = await asyncio.to_thread(_lire_et_extraire, depot_id)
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
    dont le jour a au moins une séance se gardent (rien si la liste est vide ; une ligne déjà là se remplace)."""
    travaux = (
        await db.execute(select(Depot).where(Depot.id.in_(depot_ids), Depot.kind == "travail"))
    ).scalars().all()
    if not travaux:
        return
    jours = await _jours_avec_seance(db, {d.occ_date for d in travaux})
    for depot in travaux:
        if depot.occ_date not in jours:
            continue
        try:
            routes = await _routes_du_travail(depot.id, depot.sha256)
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
    """Les choix à la main de la séance absorbée rejoignent la séance gardée, sauf pour un objet qui y a déjà le
    sien. Ceux qui restent tombent avec la séance absorbée (`ON DELETE CASCADE`)."""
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
