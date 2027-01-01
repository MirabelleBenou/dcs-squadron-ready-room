"""Lot « Préparer dans Mission Plan » : le « contexte de mission » d'une occurrence (`dcs-mission-context-v1`), ce que
Mission Plan lit quand un pilote touche « Préparer dans Mission Plan » sur la fiche d'un évènement.

Une route, montée sous `/api` à côté de celles des dépôts (`app/api.py`) :

- `GET /api/events/{event_id}/occurrences/{occ_date}/contexte` -- lecture seule : rien ne s'écrit, aucun signal.

Qui : tout membre qui peut ouvrir la fiche, inscrit ou non ; un invité : 403. Puis les deux 404 de la fiche. La réponse
ne porte ni identifiant de compte ni avatar. Le format est figé par `tests/test_contexte_mission.py` : un champ s'ajoute
sans changer de version ; un champ retiré, ou dont le sens change, fait `-v2`."""
from __future__ import annotations

from datetime import date, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.capabilities import est_invite
from app.db import get_db
from app.depots import _est_responsable, _occurrence_ou_404
from app.events import _build_name_strip_regex, _callsign, trier_roster
from app.models import Depot, Presence, Profile, Squadron, SquadronMembership
from app.schemas import THEATRES_DCS
from app.wing_config import _sans_doublon, _texte, _types_dcs, retenues

router = APIRouter()

FORMAT_CONTEXTE = "dcs-mission-context-v1"


def _rang(escadrille) -> tuple:
    """Un membre de plusieurs escadrilles n'en a qu'une dans le contexte : la première dans l'ordre du Dossier
    (l'active d'abord, puis les réserves, par id) ; une escadrille en sommeil passe après les autres."""
    return (escadrille.status != "actif", bool(escadrille.reserve), escadrille.id)


@router.get("/events/{event_id}/occurrences/{occ_date}/contexte")
async def lire_contexte(
    event_id: UUID,
    occ_date: date,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # Un invité est refusé avant toute lecture ; l'absence de session l'est par `get_current_user`.
    if est_invite(user):
        raise HTTPException(status_code=403, detail="Réservé aux membres")
    event, occ = await _occurrence_ou_404(db, user, event_id, occ_date)
    moi = int(user["id"])

    # Un nombre de requêtes fixe, quel que soit le nombre d'inscrits.
    reponses = await db.execute(
        select(
            Presence.state,
            Presence.aircraft,
            Profile.id,
            Profile.username,
            Profile.global_name,
            Profile.escadrille_amie_id,
        )
        .join(Profile, Profile.id == Presence.profile_id)
        .where(Presence.event_id == event_id, Presence.occ_date == occ_date)
    )
    roster: dict[str, list[dict]] = {"present": [], "maybe": [], "absent": []}
    for etat, appareils, profile_id, username, global_name, amie_id in reponses.all():
        roster[etat].append(
            {
                "profile_id": str(profile_id),
                "name": global_name or username,
                "appareils": appareils,
                "amie_id": amie_id,
            }
        )
    # L'ordre de la fiche.
    roster = trier_roster(roster)

    rx = await _build_name_strip_regex(db)
    escadrilles = {e.id: e for e in (await db.execute(select(Squadron))).scalars().all()}
    # Les callsigns de `wing-config.json` : ceux des escadrilles de l'escadre que la config retient.
    callsigns = {
        e.id: _texte(e.callsign) for e in retenues(e for e in escadrilles.values() if not e.amie)
    }
    inscrits_ids = [int(p["profile_id"]) for etat in ("present", "maybe") for p in roster[etat]]
    appartenances = await db.execute(
        select(SquadronMembership.profile_id, SquadronMembership.squadron_id).where(
            SquadronMembership.profile_id.in_(inscrits_ids), SquadronMembership.ended_at.is_(None)
        )
    )
    des_membres: dict[int, list] = {}
    for profile_id, squadron_id in appartenances.all():
        des_membres.setdefault(profile_id, []).append(escadrilles[squadron_id])

    def escadrille(pilote: dict) -> dict | None:
        # Comme sur la fiche : l'escadrille amie d'abord, puis l'appartenance ; sinon « Free Agent ».
        retenue = escadrilles.get(pilote["amie_id"])
        if retenue is None:
            siennes = des_membres.get(int(pilote["profile_id"]))
            if not siennes:
                return None
            retenue = min(siennes, key=_rang)
        return {"designation": retenue.designation, "callsign": callsigns.get(retenue.id)}

    inscrits = [
        {
            "nom": _callsign(p["name"], rx),
            "etat": etat,
            "moi": int(p["profile_id"]) == moi,
            "escadrille": escadrille(p),
            "types": _sans_doublon(t for a in (p["appareils"] or []) for t in _types_dcs(str(a))),
        }
        for etat in ("present", "maybe")
        for p in roster[etat]
    ]

    travail = (
        await db.execute(
            select(Depot).where(
                Depot.event_id == event_id,
                Depot.occ_date == occ_date,
                Depot.profile_id == moi,
                Depot.kind == "travail",
            )
        )
    ).scalar_one_or_none()

    return JSONResponse(
        {
            "format": FORMAT_CONTEXTE,
            "event_id": str(event.id),
            "occ_date": occ_date.isoformat(),
            "titre": occ.title,
            "type": occ.type,
            "debut": occ.start_at_utc.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "duree_min": occ.duration_min,
            "theatre": THEATRES_DCS.get(occ.map_name),
            "map_name": occ.map_name,
            "inscrits": inscrits,
            "mon_travail": None if travail is None else {
                "id": str(travail.id),
                "nom": travail.nom,
                "le": travail.updated_at.isoformat(),
            },
            "peut_deposer": any(int(p["profile_id"]) == moi for p in roster["present"]),
            # Lot « Préparer dans Mission Generator » : vrai pour un responsable, inscrit ou non ; Mission Generator en
            # tire la remise de la mission.
            "peut_deposer_mission": await _est_responsable(db, user, event),
        },
        headers={"Cache-Control": "no-store"},
    )
