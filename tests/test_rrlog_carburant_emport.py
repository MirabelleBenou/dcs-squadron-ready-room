"""Lot « Le carburant consommé, l'emport et le temps de vol exact tirés du journal du serveur
DCS » (`rr-v1.1.0+32`) -- le lecteur du `.rrlog` garde les lignes `A` de chaque objet ; `bilan_a`
en tire le temps en l'air, le carburant et l'emport ; le moteur pose `stats["rrlog_vol"]`.

1. `test_bilan_a_regles` -- les règles de `bilan_a` sur une liste écrite ici.
2. `test_lignes_a_fixture_v4` -- les huit vies de la fixture v4 : les valeurs mesurées.
3. `test_stats_rrlog_vol` -- le moteur pose `rrlog_vol` sur chaque vol d'une session `.rrlog`.
4. `test_debrief_log_sans_rrlog_vol` -- un `debrief.log` seul : `rrlog_vol` vaut `None`.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import engine, rrlog
from app.debrief_models import DebriefFlight
from test_rrlog_ingestion import FIXTURES, _base, banc, deposer, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest

ATAKA = "9M120 Ataka (AT-9 Spiral-2)"
EMPORT_DECOLLAGE = "weapons.shells.GSh_30_2K_HE=250;weapons.missiles.Ataka_9M120=4;weapons.nurs.C_13=10"

# (emportées, tirées, ramenées) par arme, dans l'ordre de la liste ; puis le canon.
ATTENDU_V4 = {
    "16777732": (844.0, 1, 0.417, [("AIM-9JULI", 2, 1, 1), ("S530F", 2, 1, 1)], (270, 0, 270)),
    "16777730": (2324.3, 1, 0.289, [(ATAKA, 4, 2, 2), ("S-13OF", 10, 10, 0)], (250, 0, 250)),
    "16777731": (2137.3, 1, 1.144, [("AGM-65G", 2, 2, 0), ("AIM_7", 3, 0, 3), ("CBU-87", 4, 4, 0)], (639, 0, 639)),
    "16777992": (1071.8, 1, 0.754, [("R_550", 2, 1, 1), ("S530F", 2, 2, 0)], (270, 0, 270)),
    "16777735": (2289.0, 1, 0.286, [(ATAKA, 4, 3, 1), ("S-13OF", 10, 10, 0)], (250, 169, 81)),
    "16777734": (2151.7, 1, 0.938, [("AGM-65G", 2, 2, 0), ("AIM_7", 3, 0, 3), ("CBU-87", 4, 4, 0)], (639, 0, 639)),
}
SANS_SORTIE_V4 = {"16777736", "16777733"}


def _attendu(oid):
    temps, sorties, carburant, armes, canon = ATTENDU_V4[oid]
    return temps, sorties, carburant, [
        {"arme": a, "emportees": e, "tirees": t, "ramenees": r} for a, e, t, r in armes
    ], {"emportes": canon[0], "tires": canon[1], "ramenes": canon[2]}


def _verifie(bilan, oid) -> None:
    temps, sorties, carburant, emport, canon = _attendu(oid)
    assert list(bilan) == ["temps_vol_s", "sorties", "carburant", "emport", "canon"]
    assert bilan["temps_vol_s"] == temps
    assert bilan["sorties"] == sorties
    assert bilan["carburant"] == pytest.approx(carburant)
    assert bilan["emport"] == emport
    assert bilan["canon"] == canon


def test_bilan_a_regles() -> None:
    lignes = [
        (10.0, "debut", 1.0, EMPORT_DECOLLAGE),
        (100.0, "decollage", 0.95, EMPORT_DECOLLAGE),
        (1300.0, "atterrissage", 0.5, "weapons.shells.GSh_30_2K_HE_Tr=81;weapons.missiles.Ataka_9M120=1;bidon"),
        (1500.0, "decollage", 0.48, "weapons.shells.GSh_30_2K_HE=250;weapons.missiles.Ataka_9M120=4"),
        (2100.0, "atterrissage", 0.3, "weapons.shells.GSh_30_2K_HE=120;weapons.missiles.Ataka_9M120=2"),
        (2200.0, "decollage", 0.29, "weapons.missiles.Ataka_9M120=2"),
    ]
    bilan = rrlog.bilan_a(lignes)
    assert bilan == {
        "temps_vol_s": 1800.0, "sorties": 2, "carburant": pytest.approx(0.63),
        "emport": [
            {"arme": ATAKA, "emportees": 7, "tirees": 5, "ramenees": 2},
            {"arme": "S-13OF", "emportees": 10, "tirees": 10, "ramenees": 0},
        ],
        "canon": {"emportes": 419, "tires": 299, "ramenes": 120},
    }
    assert list(bilan) == ["temps_vol_s", "sorties", "carburant", "emport", "canon"]
    # Une sortie sans fin n'est pas comptée : rien de fermé, rien à dire.
    assert rrlog.bilan_a(lignes[:2]) is None
    assert rrlog.bilan_a([]) is None


def test_lignes_a_fixture_v4() -> None:
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    assert sum(len(v) for v in lu.lignes_a.values()) == 23
    for oid in ATTENDU_V4:
        _verifie(rrlog.bilan_a(lu.lignes_a[oid]), oid)
    for oid in SANS_SORTIE_V4:
        assert rrlog.bilan_a(lu.lignes_a.get(oid, [])) is None, oid


def _vols(db, session_id) -> dict:
    return {f.object_id: f for f in db.lignes[DebriefFlight] if f.session_id == session_id}


def test_stats_rrlog_vol(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    vols = _vols(db, recu.session_id)
    non_nuls = 0
    for oid, vol in vols.items():
        assert "rrlog_vol" in vol.stats
        attendu = rrlog.bilan_a(lu.lignes_a[oid]) if oid in lu.lignes_a else None
        assert vol.stats["rrlog_vol"] == attendu, oid
        non_nuls += attendu is not None
    assert non_nuls >= 1
    for oid in ATTENDU_V4:
        _verifie(vols[oid].stats["rrlog_vol"], oid)


def test_debrief_log_sans_rrlog_vol() -> None:
    db = _base()
    resume = deposer(db, "debrief_v4.log.gz")
    vols = _vols(db, uuid.UUID(resume["session_id"]))
    assert vols
    assert all("rrlog_vol" in f.stats and f.stats["rrlog_vol"] is None for f in vols.values())
