"""Lot « Un vol tiré du journal du serveur DCS est complet » (`rr-v1.1.0+16`, R1030, R1031) --
un `.rrlog` sans ligne `Z` fait foi quelle que soit sa version, et ses vols sont complets ;
un `.rrlog` endormi seul tient pour complets les vols terminés avant sa ligne `Z`.

Hors ligne : le banc de `tests/test_rrlog_ingestion.py` (la fausse base, `lire_rrlog`,
`deposer`), importé tel quel, sur les fixtures anonymisées de `tests/fixtures/rrlog/`.

1. `test_lecteur_t_sommeil` -- `t_sommeil` et `fait_foi` du lecteur, v2, v3, v4, endormi.
2. `test_vols_complets_seul` -- v2, v3, v4 seuls : tous les vols `serveur_complet`, fiables,
   sans dépôt (9, 4, 8 vols).
3. `test_vols_complets_avec_debrief` -- `debrief_v4` puis `rrlog_v4` : tous complets ; le vol
   du déposant (A3) garde `pilot_deposited`.
4. `test_endormi_seul` -- le v4 endormi à t = 3000.0 : complets avant ou à ce `t`, pas après.
5. `test_endormi_avec_debrief` -- `debrief_v4` et le v4 endormi : aucun vol complet, les
   chiffres du `debrief.log` seul.
6. `test_jauge_pleine` -- `_named_pilots` : la jauge pleine sur le v4 seul ; `debrief_v4` seul
   inchangé.
7. `test_dossier_vol_serveur` -- un vol `serveur_complet` compte dans `vols_fiables` du dossier.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_rrlog_ingestion import (  # noqa: F401 -- `banc` est une fixture pytest
    DEPOSANT,
    FIXTURES,
    _base,
    _octets,
    _vies_du_journal,
    banc,
    chiffres,
    deposer,
    lire_rrlog,
)

from app.debrief import rrlog
from app.debrief.api import _dossier_prive, _named_pilots
from app.debrief_models import DebriefFlight

# Le `t` de la ligne `Z` des tests endormis : entre deux `t_end` des vols du v4
# (2727.7 et 3233.0), quatre vols finissent avant, quatre après.
T_SOMMEIL = 3000.0


def _endormi(t: float = T_SOMMEIL) -> bytes:
    """Le v4 de la fixture, une ligne `Z` ajoutée à la fin."""
    lignes = _octets("rrlog_v4.rrlog.gz").rstrip(b"\n").split(b"\n")
    return b"\n".join(lignes + [f"Z\t2026-11-23T21:20:00Z\t{t:.3f}\tcollecteur:pont muet".encode()]) + b"\n"


def _vols(db, session_id) -> list:
    return [f for f in db.lignes[DebriefFlight] if f.session_id == session_id]


def test_lecteur_t_sommeil(tmp_path) -> None:
    v4 = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    assert v4.t_sommeil is None and v4.sommeil is False
    assert rrlog.fait_foi(v4) is True
    assert rrlog.fait_foi(FIXTURES / "rrlog_v4.rrlog.gz") is True

    chemin = tmp_path / "endormi.rrlog"
    chemin.write_bytes(_endormi())
    endormi = rrlog.lire(chemin)
    assert endormi.t_sommeil == T_SOMMEIL and endormi.sommeil is True
    assert rrlog.fait_foi(endormi) is False
    assert rrlog.fait_foi(chemin) is False

    for v in ("v2", "v3"):
        lu = rrlog.lire(FIXTURES / f"rrlog_{v}.rrlog.gz")
        assert lu.version == int(v[1]) and lu.t_sommeil is None
        assert rrlog.fait_foi(lu) is True
        assert rrlog.fait_foi(FIXTURES / f"rrlog_{v}.rrlog.gz") is True


def test_vols_complets_seul(banc) -> None:
    for v, n in (("v2", 9), ("v3", 4), ("v4", 8)):
        db = _base()
        recu = lire_rrlog(db, banc, f"rrlog_{v}.rrlog.gz")
        vols = _vols(db, recu.session_id)
        assert len(vols) == n, v
        for f in vols:
            assert f.stats["serveur_complet"] is True, v
            assert f.stats["precision_reliability"] == "fiable", v
            assert f.stats["pilot_deposited"] is False, v


def test_vols_complets_avec_debrief(banc) -> None:
    db = _base()
    session_id = uuid.UUID(deposer(db, "debrief_v4.log.gz")["session_id"])
    lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    vies = _vies_du_journal("debrief_v4.log.gz")
    vols = _vols(db, session_id)
    assert vols and all(f.stats["serveur_complet"] is True for f in vols)
    assert all(f.stats["precision_reliability"] == "fiable" for f in vols)
    du_deposant = [f for f in vols if f.object_id in vies]
    autres = [f for f in vols if f.object_id not in vies]
    assert du_deposant and autres
    assert all(f.pilote_profile_id == DEPOSANT and f.stats["pilot_deposited"] is True for f in du_deposant)
    assert all(f.stats["pilot_deposited"] is False for f in autres)


def test_endormi_seul(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, _endormi())
    vols = _vols(db, recu.session_id)
    avant = [f for f in vols if f.t_end is not None and f.t_end <= T_SOMMEIL]
    apres = [f for f in vols if f not in avant]
    assert avant and apres
    for f in avant:
        assert f.stats["serveur_complet"] is True
        assert f.stats["precision_reliability"] == "fiable"
    for f in apres:
        assert f.stats["serveur_complet"] is False
        assert f.stats["precision_reliability"] == "partielle"
    assert all(f.stats["pilot_deposited"] is False for f in vols)


def test_endormi_avec_debrief(banc) -> None:
    seul = _base()
    attendu = chiffres(seul, uuid.UUID(deposer(seul, "debrief_v4.log.gz")["session_id"]))

    db = _base()
    recu = lire_rrlog(db, banc, _endormi())
    session_id = uuid.UUID(deposer(db, "debrief_v4.log.gz")["session_id"])
    assert session_id == recu.session_id
    vols = _vols(db, session_id)
    assert vols and all(f.stats["serveur_complet"] is False for f in vols)
    assert chiffres(db, session_id) == attendu


def test_jauge_pleine(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    vols = _vols(db, recu.session_id)
    _n_named, _sample, _n_anon, n_deposited, n_known = _named_pilots(vols, vols)
    assert n_known > 0 and n_deposited == n_known

    db = _base()
    session_id = uuid.UUID(deposer(db, "debrief_v4.log.gz")["session_id"])
    vols = _vols(db, session_id)
    _n_named, _sample, _n_anon, n_deposited, n_known = _named_pilots(vols, vols)
    assert n_deposited == 1 and n_known > n_deposited


def test_dossier_vol_serveur() -> None:
    s = SimpleNamespace(id="s1", mission_date=None, display_name="M", title="M", campaign_id=None)

    def vol(serveur_complet: bool):
        stats = {
            "pilot_deposited": False,
            "serveur_complet": serveur_complet,
            "precision_reliability": "fiable" if serveur_complet else "partielle",
            "shots_by_weapon": {"9M114": {"shots": 4, "touched": 3, "precision": 0.75}},
        }
        return SimpleNamespace(id="f1", stats=stats, aircraft_type="Mi-24P", t_start=0.0, t_end=1.0)

    d = _dossier_prive([(vol(True), s)], {}, {})
    assert d["vols_fiables"] == 1
    assert [(p["arme"], p["tirs"], p["touches"]) for p in d["precision"]] == [("9M114", 4, 3)]

    d = _dossier_prive([(vol(False), s)], {}, {})
    assert d["vols_fiables"] == 0
    assert d["precision"] == []
