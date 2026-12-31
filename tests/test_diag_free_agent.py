"""Lot « rr-diag-garde-free-agent » : ce qui garde la fiche d'un membre sans escadrille,
hors ligne -- ni base, ni réseau ; noms et identifiants inventés.

1. `test_gardes_un_type_par_role` -- accès, ami, escadrille amie : chacun son type et son `role_id`.
2. `test_gardes_plusieurs_roles` -- l'ordre de `sorted` ; accès et ami à la fois : une fois, `acces`.
3. `test_gardes_administrateur` -- seul sans rôle ; en tête avec un rôle d'accès.
4. `test_gardes_rien_ne_garde` -- liste vide.
5. `test_gardes_equivalent_a_la_porte` -- même verdict que `appel.peut_entrer`.
6. `test_lire_gardes` -- archivé, en escadrille ou rattaché à une escadrille par ses rôles : `None` ;
   sinon la liste.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import appel
from app.command import acces
from app.config import settings

ACCES = "910000000000000001"
AMI = "910000000000000002"
AMIE = "910000000000000003"
DOUBLE = "910000000000000004"      # à la fois d'accès et ami
ETRANGER = "910000000000000009"
ADMIN = 920000000000000001
MEMBRE = 920000000000000002

PORTE = {ACCES, DOUBLE}
AMIS = {AMI, DOUBLE}
AMIES = {AMIE}


def _gardes(pid, roles, admins=(str(ADMIN),)):
    return acces.gardes(pid, roles, set(admins), PORTE, AMIS, AMIES)


def test_gardes_un_type_par_role():
    assert _gardes(MEMBRE, [ACCES]) == [{"type": "acces", "role_id": ACCES}]
    assert _gardes(MEMBRE, [AMI]) == [{"type": "ami", "role_id": AMI}]
    assert _gardes(MEMBRE, [AMIE]) == [{"type": "amie", "role_id": AMIE}]


def test_gardes_plusieurs_roles():
    assert _gardes(MEMBRE, [ETRANGER, DOUBLE, AMIE, AMI, ACCES]) == [
        {"type": "acces", "role_id": ACCES},
        {"type": "ami", "role_id": AMI},
        {"type": "amie", "role_id": AMIE},
        {"type": "acces", "role_id": DOUBLE},
    ]


def test_gardes_administrateur():
    assert _gardes(ADMIN, []) == [{"type": "admin"}]
    assert _gardes(ADMIN, [ACCES]) == [{"type": "admin"}, {"type": "acces", "role_id": ACCES}]


def test_gardes_rien_ne_garde():
    assert _gardes(MEMBRE, []) == []
    assert _gardes(MEMBRE, [ETRANGER]) == []


def test_gardes_equivalent_a_la_porte(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", str(ADMIN))
    tous = [ACCES, AMI, AMIE, DOUBLE, ETRANGER]
    for n in range(len(tous) + 1):
        for roles in combinations(tous, n):
            for pid in (ADMIN, MEMBRE):
                gardee = bool(acces.gardes(pid, list(roles), settings.admin_ids_set, PORTE, AMIS, AMIES))
                assert gardee == appel.peut_entrer(pid, set(roles), PORTE | AMIS | AMIES), (pid, roles)


class _Base:
    """Une base qui répond à la seule lecture des appartenances."""

    def __init__(self, appartenance):
        self.appartenance = appartenance
        self.requetes: list[str] = []

    async def execute(self, stmt):
        self.requetes.append(str(stmt))
        return SimpleNamespace(first=lambda: self.appartenance)


def test_lire_gardes(monkeypatch):
    def lecture(valeur):
        async def lire(db):
            return valeur
        return lire

    monkeypatch.setattr(acces, "_app_access_role_ids", lecture(PORTE))
    monkeypatch.setattr(acces, "_amis_role_ids", lecture(AMIS))
    monkeypatch.setattr(acces, "_roles_amies", lecture(AMIES))
    monkeypatch.setattr(acces, "acces_serveur_ouvert", lecture(False))
    rattachees: list[int] = []

    async def resoudre(db, roles):
        return rattachees

    monkeypatch.setattr(acces, "_resolve_squadron_ids", resoudre)

    archive = SimpleNamespace(id=MEMBRE, archived_at=datetime(2026, 1, 1, tzinfo=timezone.utc))
    libre = SimpleNamespace(id=MEMBRE, archived_at=None)

    assert asyncio.run(acces.lire_gardes(_Base(None), archive, [ACCES])) is None
    en_escadrille = _Base((MEMBRE,))
    assert asyncio.run(acces.lire_gardes(en_escadrille, libre, [ACCES])) is None
    # Seule une appartenance OUVERTE compte.
    assert "squadron_membership.ended_at IS NULL" in en_escadrille.requetes[0]
    assert asyncio.run(acces.lire_gardes(_Base(None), libre, [AMI])) == [{"type": "ami", "role_id": AMI}]
    assert asyncio.run(acces.lire_gardes(_Base(None), libre, [])) == []
    # Ses rôles la rattachent à une escadrille : l'appel y rangera la fiche.
    rattachees.append(1)
    assert asyncio.run(acces.lire_gardes(_Base(None), libre, [ACCES])) is None
