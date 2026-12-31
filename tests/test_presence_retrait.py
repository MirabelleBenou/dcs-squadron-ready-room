"""Lot « La Planche plus lisible » (v1.3.0+11) : retirer sa réponse à une soirée,
`DELETE /api/events/{event_id}/occurrences/{occ_date}/presence`. Hors ligne -- ni base, ni réseau :
la base est une doublure en mémoire qui lit les requêtes de l'application (patron de
`test_planif_prive.py`), les trois effets de bord se simulent.

1. `test_retrait_efface_la_ligne` -- 204 ; la ligne n'existe plus (les autres réponses restent) ;
   l'invalidation, le digest et le message Discord de l'occurrence appelés une fois chacun,
   avec l'évènement et la date ;
2. `test_retrait_sans_reponse_rend_204` -- aucune ligne : 204, les trois effets appelés ;
3. `test_retrait_prive_cache_404` -- un évènement privé caché à l'appelant : 404, rien d'effacé ;
4. `test_retrait_evenement_inconnu_404` -- un évènement inconnu : 404, aucun effet.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete

import app.discord_notify as discord_notify
import app.events as events
from app import auth
from app.config import settings
from app.models import Event, RoleCapability

# Des identifiants fictifs de 18 chiffres.
ROLE_PILOTE = "700000000000000501"
ROLE_AMI = "700000000000000502"
ADMIN = {"id": "700000000000000900", "roles": [ROLE_AMI]}
MEMBRE = {"id": "700000000000000901", "roles": [ROLE_PILOTE]}
AMI = {"id": "700000000000000902", "roles": [ROLE_AMI]}
AUTRE = {"id": "700000000000000903", "roles": [ROLE_PILOTE]}


class _Base:
    """Une base en mémoire : des évènements et des réponses `(event_id, occ_date, profile_id)`.
    Elle lit le `delete(Presence)` que l'application lui passe ; `commits` compte les validations."""

    def __init__(self, events_=(), presences=(), capacites=()):
        self.events = {e.id: e for e in events_}
        self.presences = set(presences)
        self.capacites = set(capacites)
        self.commits = 0

    async def get(self, modele, cle, **_kw):
        assert modele is Event, modele
        return self.events.get(cle)

    async def execute(self, stmt):
        if isinstance(stmt, Delete):
            assert stmt.table.name == "presences", stmt.table.name
            valeurs = list(stmt.compile(dialect=postgresql.dialect()).params.values())
            ev = next(v for v in valeurs if isinstance(v, uuid.UUID))
            jour = next(v for v in valeurs if isinstance(v, date))
            profil = next(v for v in valeurs if isinstance(v, int))
            self.presences.discard((ev, jour, profil))
            return None
        # La seule lecture : parmi les rôles de l'appelant, ceux qui portent `planif.ami` (le privé caché aux amis).
        assert stmt.column_descriptions[0]["entity"] is RoleCapability
        roles = next(v for v in stmt.compile(dialect=postgresql.dialect()).params.values() if isinstance(v, list))
        return _Resultat(sorted(r for r, c in self.capacites if c == "planif.ami" and r in roles))

    async def commit(self):
        self.commits += 1


class _Resultat:
    def __init__(self, valeurs):
        self._valeurs = list(valeurs)

    def scalars(self):
        return self

    def all(self):
        return self._valeurs

    def first(self):
        return self._valeurs[0] if self._valeurs else None


def _evenement(prive=False):
    jour = datetime.now(timezone.utc).date() + timedelta(days=1)
    debut = datetime.combine(jour, datetime.min.time()).replace(hour=20, tzinfo=timezone.utc)
    return Event(id=uuid.uuid4(), type="jeulibre", game_label=None, map_name=None, title="Soirée",
                 description="", start_at=debut, duration_min=None, recurrence=None, prive=prive,
                 created_by=int(ADMIN["id"]), created_at=debut, updated_at=debut)


def _effets(monkeypatch):
    """Les trois effets de bord, notés : l'invalidation SSE, le digest, le message Discord."""
    appels: dict[str, list] = {"sse": [], "digest": [], "discord": []}
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "ADMINS_NOMMES", frozenset())
    monkeypatch.setattr(auth, "_acces_serveur_cache", False)   # l'ouverture à tout le serveur éteinte
    monkeypatch.setattr(events, "publish_invalidate", lambda *a, **k: appels["sse"].append(a))
    monkeypatch.setattr(discord_notify, "schedule_digest_refresh", lambda *a, **k: appels["digest"].append(a))
    monkeypatch.setattr(events, "_schedule_reproject_occurrence_safe", lambda *a, **k: appels["discord"].append(a))
    return appels


def _retirer(base, ev_id, jour, user=MEMBRE):
    return asyncio.run(events.retirer_presence(ev_id, jour, user=user, db=base))


def test_retrait_efface_la_ligne(monkeypatch):
    appels = _effets(monkeypatch)
    ev = _evenement()
    jour = ev.start_at.date()
    moi, autre = int(MEMBRE["id"]), int(AUTRE["id"])
    base = _Base(events_=[ev], presences=[(ev.id, jour, moi), (ev.id, jour, autre)])

    assert _retirer(base, ev.id, jour) is None   # 204 : le corps est vide
    assert base.presences == {(ev.id, jour, autre)}   # la mienne est partie, celle d'un autre reste
    assert base.commits == 1
    assert appels["sse"] == [("presences", str(ev.id), jour.isoformat())]
    assert appels["digest"] == [(jour, str(ev.id))]
    assert appels["discord"] == [(ev.id, jour)]


def test_retrait_sans_reponse_rend_204(monkeypatch):
    appels = _effets(monkeypatch)
    ev = _evenement()
    jour = ev.start_at.date()
    base = _Base(events_=[ev])

    assert _retirer(base, ev.id, jour) is None
    assert base.presences == set()
    assert appels["sse"] == [("presences", str(ev.id), jour.isoformat())]
    assert appels["digest"] == [(jour, str(ev.id))]
    assert appels["discord"] == [(ev.id, jour)]


def test_retrait_prive_cache_404(monkeypatch):
    appels = _effets(monkeypatch)
    prive = _evenement(prive=True)
    jour = prive.start_at.date()
    ami, moi = int(AMI["id"]), int(MEMBRE["id"])
    base = _Base(events_=[prive], presences=[(prive.id, jour, ami), (prive.id, jour, moi)],
                 capacites={(ROLE_AMI, "planif.ami")})

    with pytest.raises(HTTPException) as e:
        _retirer(base, prive.id, jour, user=AMI)
    assert e.value.status_code == 404 and e.value.detail == "Évènement introuvable"
    assert base.presences == {(prive.id, jour, ami), (prive.id, jour, moi)}
    assert base.commits == 0
    assert appels == {"sse": [], "digest": [], "discord": []}

    # Un membre sans rôle ami voit le privé : sa réponse se retire.
    assert _retirer(base, prive.id, jour, user=MEMBRE) is None
    assert base.presences == {(prive.id, jour, ami)}


def test_retrait_evenement_inconnu_404(monkeypatch):
    appels = _effets(monkeypatch)
    base = _Base()

    with pytest.raises(HTTPException) as e:
        _retirer(base, uuid.uuid4(), date(2026, 12, 15))
    assert e.value.status_code == 404 and e.value.detail == "Évènement introuvable"
    assert base.commits == 0
    assert appels == {"sse": [], "digest": [], "discord": []}
