"""Lot « Les bâtiments détruits comptent, en deux catégories, et le balisage de piste fait une touche de
piste » (`rr-v1.3.0+17`, R1424, R1426, R1427, R1430) -- le moteur et le bilan, sur un `.rrlog` v6 que le
test écrit (la fixture v4 en v6, plus des objets du décor et leurs évènements) ; ni ACMI ni `debrief.log`.

1. `test_pistes_touchees_par_passe` -- les balises de piste détruites par un vol, par passes de moins
   de 30 s d'écart : `stats["pistes_touchees"]`, une entrée (`t`, `weapon`) par passe ; un vol sans
   balise : `[]`.
2. `test_batiment_dans_le_bilan` -- un hangar d'aéroport et une maison détruits par un vol : le bilan
   des destructions du vol les compte (`kills_by_category`, `n_kills_validated`), hors fratricide.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api
from app.debrief_models import DebriefFlight, DebriefGraveyard
from test_rrlog_ingestion import _base, banc, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest
from test_rrlog_lecteur import _e, _o_decor
from test_rrlog_v5 import _en_v5, _v4
from test_rrlog_v6 import _en_v6

AVION = "16777732"      # le Mirage F1EE de la fixture : en l'air de 1160 s à 2005 s
AUTRE = "16777733"      # le F-16 : aucune balise


def _journal(*lignes: list[str]) -> bytes:
    """La fixture v4 en v6, puis les lignes données (`O` `decor` et `E`)."""
    texte = _en_v6(_en_v5(_v4())[0]).rstrip("\n")
    return (texte + "\n" + "\n".join("\t".join(c) for c in lignes) + "\n").encode("utf-8")


def _vols(db, session_id) -> dict:
    return {f.object_id: f for f in db.lignes[DebriefFlight] if f.session_id == session_id}


def test_pistes_touchees_par_passe(banc) -> None:
    balises = [("1700000030", "1800.000", "Mk-84"), ("1700000031", "1805.000", "Mk-84"),
               ("1700000032", "1840.000", "Mk-82")]
    lignes = [_o_decor(oid, "RUNWAY_OMNI_WHITE") for oid, _t, _a in balises]
    lignes += [_e(t, str(9200 + i), "S_EVENT_KILL", AVION, oid, arme) for i, (oid, t, arme) in enumerate(balises)]
    db = _base()
    recu = lire_rrlog(db, banc, _journal(*lignes))
    vols = _vols(db, recu.session_id)
    # Deux passes, une par groupe à moins de 30 s : le `t` et l'arme de la première balise de chacune.
    assert vols[AVION].stats["pistes_touchees"] == [
        {"t": 1800.0, "weapon": "Mk-84"}, {"t": 1840.0, "weapon": "Mk-82"},
    ]
    # Un vol sans balise, comme tous les autres : une liste vide.
    assert vols[AUTRE].stats["pistes_touchees"] == []
    assert all(v.stats["pistes_touchees"] == [] for oid, v in vols.items() if oid != AVION)

    # Un écart de 30 s ouvre une autre passe ; 29 s, non.
    balises = [("1700000040", "1900.000", "Mk-84"), ("1700000041", "1929.000", "Mk-84"),
               ("1700000042", "1959.000", "Mk-82")]
    lignes = [_o_decor(oid, "RUNWAY_OMNI_WHITE_YELLOW") for oid, _t, _a in balises]
    lignes += [_e(t, str(9300 + i), "S_EVENT_KILL", AVION, oid, arme) for i, (oid, t, arme) in enumerate(balises)]
    db2 = _base()
    recu2 = lire_rrlog(db2, banc, _journal(*lignes))
    assert _vols(db2, recu2.session_id)[AVION].stats["pistes_touchees"] == [
        {"t": 1900.0, "weapon": "Mk-84"}, {"t": 1959.0, "weapon": "Mk-82"},
    ]


def test_batiment_dans_le_bilan(banc) -> None:
    hangar, maison = "1700000050", "1700000051"
    lignes = [_o_decor(hangar, "HANGAR_BOX_02"), _o_decor(maison, "SYRIA_CITY_HOUSE_05")]
    for rang, (oid, t) in enumerate(((hangar, "1800.000"), (maison, "1810.000"))):
        lignes += [
            _e(t, str(9400 + 3 * rang), "S_EVENT_HIT", AVION, oid, "Mk-84"),
            _e(t, str(9401 + 3 * rang), "S_EVENT_KILL", AVION, oid, "Mk-84"),
            _e(t, str(9402 + 3 * rang), "S_EVENT_DEAD", oid, pos_i=("91000", "-2000", "10")),
        ]
    db = _base()
    recu = lire_rrlog(db, banc, _journal(*lignes))
    vol = _vols(db, recu.session_id)[AVION]
    assert {k["target_unit_type"] for k in vol.stats["kills"]} >= {"HANGAR_BOX_02", "SYRIA_CITY_HOUSE_05"}
    bilan = api._bilan_des_vols([vol], {})
    comptes = {r["category"]: r["count"] for r in bilan["kills_by_category"]}
    assert comptes["Installations aéroportuaires"] == 1 and comptes["Bâtiments"] == 1
    # Comptés comme victoires au sol (R1427), jamais comme fratricides.
    assert bilan["n_kills_validated"] == sum(comptes.values())
    assert bilan["n_fratricides"] == 0
    # Les bâtiments morts vont au cimetière.
    morts = [g.unit_type for g in db.lignes[DebriefGraveyard] if g.session_id == recu.session_id]
    assert "HANGAR_BOX_02" in morts and "SYRIA_CITY_HOUSE_05" in morts
