"""Lot `rr-v1.1.0+19` (`rr-rrlog-noms-armes`) : une mission tirée du journal du serveur
DCS (`.rrlog`) montre les noms d'arme du `debrief.log`, par la table d'équivalence de
`lexique._ALIAS_ARME` (seize `typeName` mesurés sur les soirées appariées). Quatre tests,
hors ligne, sur les fixtures réduites de `tests/fixtures/rrlog/`.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.debrief import engine, lexique, rrlog
from app.debrief_models import DebriefUpload

_FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rrlog"

_MESUREE = {
    "53-UOR-281U": "UOR-281 (57mm HE-T)",
    "AGM_45B": "AGM-45B Shrike ARM",
    "AGM_65B": "AGM-65B",
    "AGM_65D": "AGM-65D",
    "AGM_65G": "AGM-65G",
    "AGM_88": "AGM-88C",
    "AT_6": "9M114 Shturm (AT-6 Spiral)",
    "Ataka_9M120": "9M120 Ataka (AT-9 Spiral-2)",
    "CBU_87": "CBU-87",
    "CBU_97": "CBU-97",
    "C_13": "S-13OF",
    "KS19_100HE": "UOF412 (100mm HE)",
    "MIM_72G": "MIM-72G Chaparrel",
    "SA2V755": "V755 S-75",
    "SA9M31": "9M31 Strela-1 (SA-9 Gaskin)",
    "Super_530F": "S530F",
}


def _armes(fixture: str) -> set[str]:
    """Les armes des tirs, impacts et destructions de la session que fait le seul
    `.rrlog`, après la fusion du moteur (là où `canon_arme` s'applique)."""
    upload = DebriefUpload(id=fixture, sha256=fixture, kind="rrlog", filename=fixture)
    fusion = engine._merge_events([(upload, rrlog.lire(_FIXTURES / fixture))])
    return {e.weapon for e in fusion if e.type in ("shot", "hit", "kill") and e.weapon}


def test_table_mesuree():
    for type_name, nom in _MESUREE.items():
        assert lexique.canon_arme(type_name) == nom, type_name
        assert lexique.canon_arme(nom) == nom, nom


def test_session_v4_noms_du_debrief():
    armes = _armes("rrlog_v4.rrlog.gz")
    assert not armes & set(_MESUREE)
    assert {"9M120 Ataka (AT-9 Spiral-2)", "AGM-88C", "S530F", "AGM-65G", "S-13OF", "CBU-97",
            "CBU-87"} <= armes


def test_sessions_v2_v3_noms_du_debrief():
    v2, v3 = _armes("rrlog_v2.rrlog.gz"), _armes("rrlog_v3.rrlog.gz")
    assert not (v2 | v3) & set(_MESUREE)
    assert {"UOF412 (100mm HE)", "UOR-281 (57mm HE-T)", "V755 S-75", "AGM-45B Shrike ARM",
            "9M31 Strela-1 (SA-9 Gaskin)", "CBU-87"} <= v2
    assert {"UOR-281 (57mm HE-T)", "AGM-65D", "AGM-65B", "UOF412 (100mm HE)"} <= v3


def test_sans_paire_inchange():
    for type_name in ("2A7_23_HE", "AK630_30_HE", "Mk_82"):
        assert lexique.canon_arme(type_name) == type_name
    assert lexique.canon_arme("UOF412_100HE") == "UOF412 (100mm HE)"
    assert lexique.canon_arme("S-13OF Blast/Fragmentation") == "S-13OF"
