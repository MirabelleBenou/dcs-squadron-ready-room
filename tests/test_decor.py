"""Lot « Les bâtiments détruits comptent, en deux catégories, et le balisage de piste fait une touche de
piste » (`rr-v1.3.0+17`, R1424, R1426, R1430) -- le classement des objets du décor (`app/debrief/decor.py`).

1. `test_classer_les_types_reels` -- seize types du `.rrlog` v6 du 14 décembre (et le type vide) et leur classe.
2. `test_decor_dans_l_empreinte` -- `decor.py` est le huitième et dernier module de l'empreinte du moteur.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.debrief import decor, revision

TYPES_REELS = [
    ("RUNWAY_OMNI_WHITE_YELLOW", decor.BALISE),
    ("RUNWAY_OMNI_WHITE", decor.BALISE),
    ("INDUSTRIAL_FLOOD_LIGHT_ON", None),
    ("TAXI_OMNI_BLUE", None),
    ("TANKHANGAR", decor.BATIMENTS),
    ("WAREHOUSE", decor.BATIMENTS),
    ("MBY_TANK_02", decor.BATIMENTS),
    ("SYRIA_CITY_HOUSE_05", decor.BATIMENTS),
    ("HANGAR_BOX_02", decor.INSTALLATIONS),
    ("hangar_type_5", decor.INSTALLATIONS),
    ("AIRBASE_WAREHOUSE_01", decor.INSTALLATIONS),
    ("AIRFIELDS_BUILDING_13", decor.INSTALLATIONS),
    ("JUNIPERUS", None),
    ("FANAR", None),
    ("", None),
    (None, None),
]


def test_classer_les_types_reels() -> None:
    for type_dcs, attendu in TYPES_REELS:
        assert decor.classer(type_dcs) == attendu, type_dcs


def test_decor_dans_l_empreinte() -> None:
    assert revision._MODULES[-1] == "decor.py"
    assert revision._MODULES[:-1] == (
        "engine.py", "debriefer.py", "acmi.py", "categorize.py", "lexique.py", "rrlog.py", "pistes.py",
    )
    assert (Path(revision.__file__).parent / "decor.py").is_file()
