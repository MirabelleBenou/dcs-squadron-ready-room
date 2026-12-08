"""Lot « La météo et le théâtre de la mission tirés du journal du serveur DCS » (`rr-v1.1.0+33`) --
le lecteur du `.rrlog` lit la ligne `M` (`meteo_m`) ; le moteur garde la mission en jeu sur la
séance (`debrief_session.jeu`) ; la carte se fie au théâtre de la ligne `H` (`theatre_connu`).

1. `test_meteo_m_regles` -- les règles de `meteo_m` sur des lignes écrites ici.
2. `test_meteo_fixture_v4` -- la fixture v4 porte la météo de Lattaquié ; la v3 n'a pas de `M`.
3. `test_seance_jeu_rrlog` -- le moteur pose `session.jeu` ; `theatre_connu`.
4. `test_debrief_log_sans_jeu` -- un `debrief.log` seul : `session.jeu` vaut `None`.
5. `test_meteo_m_cas_limites` -- lot `rr-v1.1.0+35` : espaces seuls, ligne illisible.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import carte, engine, rrlog
from app.debrief_models import DebriefSession
from test_rrlog_ingestion import FIXTURES, _base, banc, deposer, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest

LATTAQUIE = "M\t90\t3.71\t110\t8.16\t110\t11.16\t28\t760\t2000\t200\t0\t\t80000\t0\t0\t0\t0\t0\t2"
ENTRAINEMENT = "M\t177\t0.5154\t108\t6.1848\t30\t14.9466\t18\t761\t1300\t200\t0\tPreset2\t80000\t0\t0\t0\t0\t0\t3.6576"
EPREUVE = "M\t35\t12.4\t40\t15\t45\t30\t-3\t742\t450\t300\t0\tRainyPreset1\t6000\t1\t800\t120\t1\t400\t0"

METEO_LATTAQUIE = {
    "vent_dir": 270, "vent_ms": 3.71, "temp_c": 28.0, "qnh_mmhg": 760.0, "nuages_preset": None,
    "nuages_base_m": 2000.0, "nuages_densite": 0, "visibilite_m": 80000.0, "brouillard": None,
    "poussiere": None, "turbulence_ms": 2.0,
}


def test_meteo_m_regles() -> None:
    d = rrlog.meteo_m(LATTAQUIE.split("\t"))
    assert d == METEO_LATTAQUIE
    assert type(d["vent_dir"]) is int and type(d["nuages_densite"]) is int
    assert list(d) == [
        "vent_dir", "vent_ms", "temp_c", "qnh_mmhg", "nuages_preset", "nuages_base_m",
        "nuages_densite", "visibilite_m", "brouillard", "poussiere", "turbulence_ms",
    ]
    assert rrlog.meteo_m(ENTRAINEMENT.split("\t")) == {
        "vent_dir": 357, "vent_ms": 0.5154, "temp_c": 18.0, "qnh_mmhg": 761.0,
        "nuages_preset": "Preset2", "nuages_base_m": 1300.0, "nuages_densite": 0,
        "visibilite_m": 80000.0, "brouillard": None, "poussiere": None, "turbulence_ms": 3.6576,
    }
    assert rrlog.meteo_m(EPREUVE.split("\t")) == {
        "vent_dir": 215, "vent_ms": 12.4, "temp_c": -3.0, "qnh_mmhg": 742.0,
        "nuages_preset": "RainyPreset1", "nuages_base_m": 450.0, "nuages_densite": 0,
        "visibilite_m": 6000.0, "brouillard": {"visibilite_m": 800.0, "epaisseur_m": 120.0},
        "poussiere": {"densite": 400.0}, "turbulence_ms": 0.0,
    }
    # Courte, champs illisibles : la direction et la vitesse du vent tombent ensemble.
    assert rrlog.meteo_m("M\tnord\t3\t\t\t\t\tchaud\t760".split("\t")) == {
        "vent_dir": None, "vent_ms": None, "temp_c": None, "qnh_mmhg": 760.0,
        "nuages_preset": None, "nuages_base_m": None, "nuages_densite": None,
        "visibilite_m": None, "brouillard": None, "poussiere": None, "turbulence_ms": None,
    }
    assert rrlog.meteo_m(("M" + "\t" * 19).split("\t")) is None


def test_meteo_m_cas_limites() -> None:
    """Lot `rr-v1.1.0+35` : les espaces seuls valent un champ vide ; une ligne dont rien ne se lit,
    `None`."""
    assert rrlog.meteo_m(("M" + "\t  " * 19).split("\t")) is None
    assert rrlog.meteo_m(LATTAQUIE.replace("\t0\t\t80000", "\t0\t  \t80000").split("\t")) == METEO_LATTAQUIE
    assert rrlog.meteo_m("M\tnord\test\t\t\t\t\tchaud\tfroid\tbas\t\tdense\t\tloin".split("\t")) is None


def test_meteo_fixture_v4() -> None:
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    assert lu.meteo == METEO_LATTAQUIE
    assert lu.theatre == "Syria"
    assert lu.date_mission == "1989-06-12"
    assert rrlog.lire(FIXTURES / "rrlog_v3.rrlog.gz").meteo is None


def test_seance_jeu_rrlog(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    session = next(s for s in db.lignes[DebriefSession] if s.id == recu.session_id)
    assert session.jeu == {"theatre": "Syria", "date": "1989-06-12", "meteo": METEO_LATTAQUIE}
    assert carte.theatre_connu("Syria") == "syria"
    assert carte.theatre_connu("GermanyCW") == "germanycw"
    assert carte.theatre_connu("Iraq") is None
    assert carte.theatre_connu("Kola") == "kola"
    assert carte.theatre_connu("SinaiMap") == "sinai"
    assert carte.theatre_connu("Nevada") == "nevada"
    assert carte.theatre_connu(None) is None
    assert carte.theatre_connu("") is None
    # Une date impossible ou en chiffres non ASCII ne passe pas : l'écran la découpe telle quelle.
    for faux in ("1989-13-12", "1989-00-12", "1989-02-30", "0000-00-00", "\u0661\u0669\u0668\u0669-06-12"):
        assert engine._jeu_rrlog(SimpleNamespace(theatre=None, date_mission=faux, meteo=None)) is None
    assert engine._jeu_rrlog(SimpleNamespace(theatre="Syria", date_mission="1989-13-12", meteo=None)) == {
        "theatre": "Syria", "date": None, "meteo": None,
    }


def test_debrief_log_sans_jeu(banc) -> None:
    db = _base()
    resume = deposer(db, "debrief_v4.log.gz")
    session_id = uuid.UUID(resume["session_id"])
    session = next(s for s in db.lignes[DebriefSession] if s.id == session_id)
    # Une séance qui avait une mission en jeu la perd quand aucun `.rrlog` ne fait foi.
    session.jeu = {"theatre": "Syria", "date": None, "meteo": None}
    asyncio.run(engine.recompute_session(db, session_id))
    session = next(s for s in db.lignes[DebriefSession] if s.id == session_id)
    assert session.jeu is None
