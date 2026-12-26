"""Lot « La zone de frappe au débrief » (`rr-v1.3.0+46`) -- le point d'impact de chaque arme air-sol tombée.

Hors ligne, sur un `.rrlog` v6 SYNTHÉTIQUE construit ici (noms inventés, aucune donnée de production) et sur une base
factice (même patron que `test_debrief_carte.py`) ; neuf tests (mis à la règle du lot `rr-v2.0.0+1` : un coup au but ne déplace plus l'impact) :

1. `test_arme_air_sol` -- bombe, roquette, missile air-sol vrais ; air-air, sol-air, inconnu, obus faux.
2. `test_point_d_impact` -- la fonction pure : mesuré (par l'`agl`, par la vitesse) ; prolongé et son calcul ;
   estimé (sans `agl`, un seul point, une arme qui ne descend pas) ; prolongé au-delà de 1 500 m : estimé.
3. `test_extraire_les_impacts` -- `pistes.extraire` : l'`agl` lu à côté des morceaux, le point toujours celui de l'arme
   (un `hit` ne le déplace pas), une arme sans `shot` ou air-air sans impact ; les colonnes des morceaux inchangées.
4. `test_tireur_renaissant` -- le tireur d'un `shot` passe par la table des renaissances (`100#2`).
5. `test_format_2` -- le fichier (format 3) écrit puis relu ; un format 1 relu avec `impacts = []` ; `fusionner` ; `resume`.
6. `test_route_carte_impacts` -- `/carte` : les champs, le `vol` du tireur, `null` pour une IA ; `[]` sans fichier, avec
   un fichier illisible ou sans pistes ; le nombre de requêtes ne change pas.
7. `test_mesure_par_la_vitesse_sans_agl` -- la vitesse ne mesure un point que sans `agl` : `agl` connue > 5 m, dernier
   segment lent : prolongé.
8. `test_arme_sans_point` -- un tir sans tireur, une arme sans `P` : aucun impact ; un `hit` seul ne suffit plus.
9. `test_sans_agl_v5` -- un journal v5 (aucun `agl`) : les points sont estimés, sauf le point immobile.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api, carte, engine, pistes
from test_debrief_carte import XY, _FauxDb, _monde, _session

EN_TETE = "H\trrlog\t6\t1.2.0\tMission_Essai\tGermanyCW\t1985-06-12\t25200\t2026-12-10T20:00:00Z"


def _l(*champs) -> str:
    return "\t".join("" if c is None else str(c) for c in champs)


def _o_arme(oid, type_, categorie, missile=None) -> str:
    """Une `O` d'arme : les champs 12 et 13 sont `desc.category` et `desc.missileCategory`."""
    return _l("O", 1.0, oid, "", "arme", type_, "", 2, 2, "", "", categorie, missile, "")


def _p(t, oid, x, y, alt, agl=None) -> str:
    return _l("P", t, oid, x, y, alt, 90, 100, agl)


def _e(t, nom, init, cible="", arme_id="", arme="", pos_cible=("", "", "")) -> str:
    """Une `E` : t, code, nom, initiateur (4), cible (5), id de l'arme (6), arme (7), lieu, x y alt, xc yc altc (12-14)."""
    return _l("E", t, 1, nom, init, cible, arme_id, arme, "", "", "", "", *pos_cible, "", "", "", "", "")


def _journal(*lignes: str, entete: str = EN_TETE) -> str:
    return "\n".join([entete, *lignes]) + "\n"


def _ecrire(tmp_path: Path, texte: str, nom: str = "essai.rrlog.gz") -> Path:
    chemin = tmp_path / nom
    chemin.write_bytes(gzip.compress(texte.encode("utf-8")))
    return chemin


def _texte() -> str:
    objets = [
        _l("O", 1.0, 100, "SLOT-A", "avion", "F-4E-45MC", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _l("O", 1.0, 110, "", "avion", "A-10C", "Unite-B", 2, 2, "Groupe-B", ""),
        _l("O", 1.0, 300, "", "sol", "T-72B", "Unite-C", 1, 1, "Groupe-C", ""),
        _l("O", 1.0, 400, "", "decor", "HANGAR_A", "", 1, 1, "", ""),        # un bâtiment du décor : une cible
        _l("O", 1.0, 410, "", "decor", "Arbre", "", 1, 1, "", ""),           # un arbre : pas une cible
        _o_arme(201, "BLU_107", "3"), _o_arme(202, "BLU_107", "3"), _o_arme(203, "S-8KOM", "2"),
        _o_arme(204, "AGM_65D", "1", "3"), _o_arme(205, "Mk-82", "3"), _o_arme(206, "Mk-82", "3"),
        _o_arme(207, "Mk-82", "3"), _o_arme(208, "Mk-82", "3"), _o_arme(209, "Mk-82", "3"),
        _o_arme(210, "Mk-82", "3"), _o_arme(211, "Mk-82", "3"), _o_arme(212, "Mk-82", "3"),
        _o_arme(213, "AIM-9J", "1", "1"), _o_arme(214, "SA-6", "1", "2"), _o_arme(215, "Inconnue", ""),
        _o_arme(216, "Obus", "0"), _o_arme(217, "Mk-82", "3"), _o_arme(220, "Mk-82", "3"),
    ]
    avions = [_p(10.0, 100, 0, 0, 3000, 2900), _p(400.0, 100, 9000, 9000, 3000, 2900),
              _p(10.0, 110, 0, 0, 3000, 2900), _p(400.0, 110, 9000, 9000, 3000, 2900),
              _p(10.0, 300, 5000, 6000, 10, 0)]
    trajets = [
        # 201 : l'`agl` du dernier point est de 3 m -> mesuré.
        _p(20.0, 201, 1000, 2000, 300, 290), _p(21.0, 201, 1100, 2000, 100, 3),
        # 202 : sans `agl`, 3 m en 1 s -> mesuré par la vitesse.
        _p(30.0, 202, 500, 500, 80), _p(31.0, 202, 503, 500, 80),
        # 203 : prolongé, k = 100 / (300 - 200) = 1.
        _p(40.0, 203, 1000, 2000, 300, 310), _p(41.0, 203, 1100, 2000, 200, 100),
        # 204 : prolongé, k = 50 / (500 - 400) = 0,5 -> (200 + 0,5 × 200, 100 + 0,5 × 100).
        _p(50.0, 204, 0, 0, 500, 480), _p(51.0, 204, 200, 100, 400, 50),
        # 205 : estimé, sans `agl`.
        _p(60.0, 205, 0, 0, 300), _p(61.0, 205, 100, 0, 200),
        # 206 : estimé, un seul point.
        _p(70.0, 206, 7, 8, 100, 50),
        # 207 : estimé, l'arme ne descend pas.
        _p(80.0, 207, 0, 0, 100, 40), _p(81.0, 207, 100, 0, 150, 40),
        # 208 : prolongé au-delà de 1 500 m -> estimé.
        _p(90.0, 208, 0, 0, 1000, 900), _p(91.0, 208, 1000, 0, 999, 900),
        # 209 : touché ; la trajectoire ne compte pas.
        _p(100.0, 209, 10, 10, 500, 400), _p(101.0, 209, 20, 20, 300, 200),
        # 210 : trois coups au but, les deux premiers sur une cible sans `O` ou sur un arbre ; le troisième compte.
        _p(110.0, 210, 10, 10, 500, 400), _p(111.0, 210, 20, 20, 300, 200),
        # 211 : un coup au but sur une cible sans `O` : ignoré, le point est prolongé (k = 60 / 50 = 1,2).
        _p(120.0, 211, 0, 0, 200, 100), _p(121.0, 211, 50, 0, 150, 60),
        # 212 : sans `shot`.
        _p(125.0, 212, 0, 0, 200, 100), _p(126.0, 212, 50, 0, 150, 1),
        # 213 à 216 : air-air, sol-air, catégorie inconnue, obus -- un `shot` chacun, aucun impact.
        _p(130.0, 213, 0, 0, 200, 100), _p(131.0, 213, 50, 0, 150, 1),
        _p(130.0, 214, 0, 0, 200, 100), _p(131.0, 214, 50, 0, 150, 1),
        _p(130.0, 215, 0, 0, 200, 100), _p(131.0, 215, 50, 0, 150, 1),
        _p(130.0, 216, 0, 0, 200, 100), _p(131.0, 216, 50, 0, 150, 1),
        # 217 : tirée par l'IA 110.
        _p(140.0, 217, 4000, 4000, 100, 20), _p(141.0, 217, 4010, 4000, 20, 2),
        # 220 : tirée après la renaissance de 100.
        _p(171.0, 220, 800, 800, 100, 20), _p(172.0, 220, 810, 800, 20, 2),
    ]
    evenements = [
        _e(19.0, "S_EVENT_SHOT", 100, arme_id=201, arme="BLU_107"),
        _e(29.0, "S_EVENT_SHOT", 100, arme_id=202, arme="BLU_107"),
        _e(39.0, "S_EVENT_SHOT", 100, arme_id=203, arme="S-8KOM"),
        _e(49.0, "S_EVENT_SHOT", 100, arme_id=204, arme="AGM_65D"),
        _e(59.0, "S_EVENT_SHOT", 100, arme_id=205, arme="Mk-82"),
        _e(69.0, "S_EVENT_SHOT", 100, arme_id=206, arme="Mk-82"),
        _e(79.0, "S_EVENT_SHOT", 100, arme_id=207, arme="Mk-82"),
        _e(89.0, "S_EVENT_SHOT", 100, arme_id=208, arme="Mk-82"),
        _e(99.0, "S_EVENT_SHOT", 100, arme_id=209, arme="Mk-82"),
        _e(109.0, "S_EVENT_SHOT", 100, arme_id=210, arme="Mk-82"),
        _e(119.0, "S_EVENT_SHOT", 100, arme_id=211, arme="Mk-82"),
        _e(129.0, "S_EVENT_SHOT", 100, arme_id=213, arme="AIM-9J"),
        _e(129.0, "S_EVENT_SHOT", 100, arme_id=214, arme="SA-6"),
        _e(129.0, "S_EVENT_SHOT", 100, arme_id=215, arme="Inconnue"),
        _e(129.0, "S_EVENT_SHOT", 100, arme_id=216, arme="Obus"),
        _e(139.0, "S_EVENT_SHOT", 110, arme_id=217, arme="Mk-82"),
        # 209 : deux coups au but, le premier (t = 101,5) compte.
        _e(102.0, "S_EVENT_HIT", 100, 400, 209, "Mk-82", pos_cible=(7000, 8000, 5)),
        _e(101.5, "S_EVENT_HIT", 100, 300, 209, "Mk-82", pos_cible=(5000, 6000, 10)),
        # 210 : une cible sans `O` (999), un arbre (410), puis un hangar du décor (400).
        _e(111.0, "S_EVENT_HIT", 100, 999, 210, "Mk-82", pos_cible=(1, 1, 1)),
        _e(111.5, "S_EVENT_HIT", 100, 410, 210, "Mk-82", pos_cible=(2, 2, 2)),
        _e(112.0, "S_EVENT_HIT", 100, 400, 210, "Mk-82", pos_cible=(7000, 8000, 5)),
        # 211 : une cible sans `O` seulement.
        _e(121.0, "S_EVENT_HIT", 100, 999, 211, "Mk-82", pos_cible=(3, 3, 3)),
        # La renaissance : l'objet 100 meurt, un autre naît sous le même id, et tire.
        _l("D", 150.0, 100),
        _e(160.0, "S_EVENT_BIRTH", 100),
        _e(170.0, "S_EVENT_SHOT", 100, arme_id=220, arme="Mk-82"),
    ]
    return _journal(*objets, *avions, *trajets, *evenements)


def _vus(impacts: list[dict]) -> dict[str, tuple]:
    return {i["arme_id"]: (i["t"], i["x"], i["y"], i["etat"], i["tireur_id"], i["arme"]) for i in impacts}


# =============================================================================
# 1. Les armes retenues
# =============================================================================


def test_arme_air_sol() -> None:
    assert pistes.arme_air_sol("3", None) is True                         # une bombe, sans famille
    assert pistes.arme_air_sol("3", "") is True
    assert pistes.arme_air_sol("2", None) is True                         # une roquette (33)
    for missile in ("3", "4", "5", "6"):                                  # air-sol, antichar, anti-navire, croisière (8)
        assert pistes.arme_air_sol("1", missile) is True
    assert pistes.arme_air_sol("1", "1") is False                         # air-air (7)
    assert pistes.arme_air_sol("1", "2") is False                         # sol-air (34)
    assert pistes.arme_air_sol("1", None) is False and pistes.arme_air_sol("1", "9") is False
    assert pistes.arme_air_sol(None, None) is False and pistes.arme_air_sol("", "") is False
    assert pistes.arme_air_sol("0", None) is False and pistes.arme_air_sol("9", "3") is False   # un obus, l'inconnu


# =============================================================================
# 2. Le point d'impact
# =============================================================================


def _m(*points) -> dict:
    """Un morceau `(t, x, y, alt)` par point."""
    return {k: [p[i] for p in points] for i, k in enumerate(("t", "x", "y", "alt"))}


def test_point_d_impact() -> None:
    # Mesuré par l'`agl` (5 m inclus), le point est le dernier ; plus d'état `touche`, plus de cible.
    for agl in (0, 3, 5):
        assert pistes.point_d_impact(_m((20.0, 1000, 2000, 300), (21.0, 1100, 2000, 100)), [290, agl]) == {
            "t": 21.0, "x": 1100, "y": 2000, "etat": "mesure"}
    # Mesuré par la vitesse : 4,5 m/s ; à 5 m/s juste, pas mesuré (estimé : pas d'`agl`).
    assert pistes.point_d_impact(_m((30.0, 500, 500, 80), (31.0, 504, 502, 80)), None)["etat"] == "mesure"
    assert pistes.point_d_impact(_m((30.0, 500, 500, 80), (31.0, 505, 500, 80)), None)["etat"] == "estime"
    # Un point d'une `agl` ≤ 5 m sans point d'avant : mesuré.
    assert pistes.point_d_impact(_m((30.0, 500, 500, 80)), [4])["etat"] == "mesure"
    # Prolongé : k = agl(P1) / (alt(P0) - alt(P1)), à partir de P1 le long de P0 -> P1.
    assert pistes.point_d_impact(_m((40.0, 1000, 2000, 300), (41.0, 1100, 2000, 200)), [310, 100]) == {
        "t": 41.0, "x": 1200, "y": 2000, "etat": "prolonge"}
    p = pistes.point_d_impact(_m((50.0, 0, 0, 500), (51.0, 200, 100, 400)), [480, 50])
    assert (p["x"], p["y"], p["etat"]) == (300, 150, "prolonge")                      # k = 0,5
    p = pistes.point_d_impact(_m((60.0, 0, 0, 300), (61.0, 100, 0, 250)), [60, 50])
    assert (p["x"], p["y"], p["etat"]) == (200, 0, "prolonge")                        # k = 1, mais l'arme a bougé de 100 m
    # Estimé : pas d'`agl`, un seul point à `agl` > 5, une arme qui ne descend pas, une altitude inconnue.
    assert pistes.point_d_impact(_m((60.0, 0, 0, 300), (61.0, 100, 0, 200)), None)["etat"] == "estime"
    p = pistes.point_d_impact(_m((70.0, 7, 8, 100)), [50])
    assert (p["x"], p["y"], p["t"], p["etat"]) == (7, 8, 70.0, "estime")
    assert pistes.point_d_impact(_m((80.0, 0, 0, 100), (81.0, 100, 0, 150)), [40, 40])["etat"] == "estime"
    assert pistes.point_d_impact(_m((80.0, 0, 0, 100), (81.0, 100, 0, 100)), [40, 40])["etat"] == "estime"
    assert pistes.point_d_impact(_m((80.0, 0, 0, None), (81.0, 100, 0, 100)), [40, 40])["etat"] == "estime"
    # Prolongé au-delà de 1 500 m : estimé, au dernier point. 1 500 m exactement : prolongé.
    p = pistes.point_d_impact(_m((90.0, 0, 0, 1000), (91.0, 1000, 0, 999)), [900, 900])
    assert (p["x"], p["y"], p["etat"]) == (1000, 0, "estime")
    p = pistes.point_d_impact(_m((90.0, 0, 0, 1000), (91.0, 1000, 0, 500)), [750, 750])
    assert (p["x"], p["etat"]) == (2500, "prolonge")                                  # k = 1,5 : 1 500 m au-delà de P1
    p = pistes.point_d_impact(_m((90.0, 0, 0, 1000), (91.0, 1000, 0, 500)), [751, 751])
    assert (p["x"], p["etat"]) == (1000, "estime")
    # Sans point : rien.
    assert pistes.point_d_impact(None, None) is None
    assert pistes.point_d_impact({"t": [], "x": [], "y": [], "alt": []}, []) is None


def test_mesure_par_la_vitesse_sans_agl() -> None:
    # La vitesse ne mesure un point que si l'`agl` du dernier point est inconnue.
    lent = _m((30.0, 500, 500, 80), (31.0, 502, 500, 70))                              # 2 m/s
    assert pistes.point_d_impact(lent, None)["etat"] == "mesure"
    assert pistes.point_d_impact(lent, [None, None])["etat"] == "mesure"
    # `agl` connue > 5 m et dernier segment lent : prolongé (k = 40 / 10 = 4, soit 8 m), quelle que soit la vitesse.
    p = pistes.point_d_impact(lent, [50, 40])
    assert (p["x"], p["y"], p["etat"]) == (510, 500, "prolonge")
    # `agl` connue > 5 m, lent et qui ne descend pas : estimé, jamais mesuré.
    assert pistes.point_d_impact(_m((30.0, 500, 500, 80), (31.0, 502, 500, 80)), [40, 40])["etat"] == "estime"
    # `agl` connue <= 5 m : mesuré, vite ou lent.
    assert pistes.point_d_impact(_m((30.0, 500, 500, 80), (31.0, 900, 500, 20)), [40, 5])["etat"] == "mesure"

# =============================================================================
# 3. La lecture du `.rrlog`
# =============================================================================


def test_extraire_les_impacts(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    vus = _vus(p.impacts)
    assert vus == {
        "201": (21.0, 1100, 2000, "mesure", "100", "BLU_107"),
        "202": (31.0, 503, 500, "mesure", "100", "BLU_107"),
        "203": (41.0, 1200, 2000, "prolonge", "100", "S-8KOM"),
        "204": (51.0, 300, 150, "prolonge", "100", "AGM_65D"),
        "205": (61.0, 100, 0, "estime", "100", "Mk-82"),
        "206": (70.0, 7, 8, "estime", "100", "Mk-82"),
        "207": (81.0, 100, 0, "estime", "100", "Mk-82"),
        "208": (91.0, 1000, 0, "estime", "100", "Mk-82"),
        "209": (101.0, 30, 30, "prolonge", "100", "Mk-82"),           # deux coups au but : le point reste celui de l'arme (k = 1)
        "210": (111.0, 30, 30, "prolonge", "100", "Mk-82"),           # trois coups au but : idem
        "211": (121.0, 110, 0, "prolonge", "100", "Mk-82"),           # le coup au but sans `O` ne change rien
        "217": (141.0, 4010, 4000, "mesure", "110", "Mk-82"),            # tirée par l'IA
        "220": (172.0, 810, 800, "mesure", "100#2", "Mk-82"),            # tirée par le tireur renaissant
    }
    # Aucune arme sans `shot` (212), air-air (213), sol-air (214), inconnue (215), obus (216).
    assert not {"212", "213", "214", "215", "216"} & set(vus)
    # Trié par `t` puis `arme_id` ; les clés dans l'ordre du fichier.
    assert [(i["t"], i["arme_id"]) for i in p.impacts] == sorted((i["t"], i["arme_id"]) for i in p.impacts)
    assert list(p.impacts[0]) == ["t", "arme_id", "arme", "tireur_id", "x", "y", "etat", "piste", "coups", "but"]
    # Un coup au but ne déplace jamais l'impact ; il est dans `coups` (un par objet) -- 209 : le T-72B (101,5 s) puis le hangar.
    c209 = next(i for i in p.impacts if i["arme_id"] == "209")["coups"]
    assert [(c["objet"], c["genre"], c["type"], c["t"], c["detruit"]) for c in c209] == [
        ("300", "unite", "T-72B", 101.5, False), ("400", "installation", "HANGAR_A", 102.0, False)]
    assert [c["d"] for c in c209] == [round(((5000 - 30) ** 2 + (6000 - 30) ** 2) ** 0.5), round(((7000 - 30) ** 2 + (8000 - 30) ** 2) ** 0.5)]
    # 210 : la cible sans `O` est du décor (comptée), l'arbre aussi ; le hangar suit -- les trois coups, par objet.
    assert [(c["objet"], c["genre"]) for c in next(i for i in p.impacts if i["arme_id"] == "210")["coups"]] == [
        ("999", "decor"), ("410", "decor"), ("400", "installation")]
    # Les colonnes des morceaux restent `t, x, y, alt` (l'`agl` n'y entre jamais).
    armes = [o for o in p.objets if o["categorie"] == "arme"]
    assert armes and all(list(m) == ["t", "x", "y", "alt"] for o in p.objets for m in o["morceaux"])
    assert all(o["id"] != "400" and o["id"] != "410" for o in p.objets)              # le décor n'est jamais une piste


def test_tireur_renaissant(tmp_path) -> None:
    # `100` meurt (`D`), un autre naît sous le même id : le `shot` d'après est de `100#2`, comme l'`object_id` de son vol.
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    assert next(i for i in p.impacts if i["arme_id"] == "220")["tireur_id"] == "100#2"
    assert next(i for i in p.impacts if i["arme_id"] == "209")["tireur_id"] == "100"
    assert pistes.resume(p, 1)["impacts_par_tireur"] == {"100": 11, "110": 1, "100#2": 1}


def test_arme_sans_point(tmp_path) -> None:
    texte = _journal(
        _l("O", 1.0, 100, "SLOT-A", "avion", "F-4E-45MC", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _l("O", 1.0, 300, "", "sol", "T-72B", "Unite-C", 1, 1, "Groupe-C", ""),
        _o_arme(301, "Mk-82", "3"), _o_arme(302, "Mk-82", "3"), _o_arme(303, "Mk-82", "3"),
        _p(10.0, 100, 0, 0, 3000, 2900), _p(10.0, 300, 5000, 6000, 10, 0),
        _p(20.0, 301, 0, 0, 100, 50), _p(21.0, 301, 10, 0, 10, 1),
        _e(19.0, "S_EVENT_SHOT", "", arme_id=301, arme="Mk-82"),                          # un tir sans tireur
        _e(29.0, "S_EVENT_SHOT", 100, arme_id=302, arme="Mk-82"),                         # ni `P`, ni `hit`
        _e(39.0, "S_EVENT_SHOT", 100, arme_id=303, arme="Mk-82"),                         # un `hit` seul : plus de point
        _e(40.0, "S_EVENT_HIT", 100, 300, 303, "Mk-82"),                                  # une cible sans position : ignoré
        _e(41.0, "S_EVENT_HIT", 100, 300, 303, "Mk-82", pos_cible=(5000, 6000, 10)),
        _e(42.0, "S_EVENT_HIT", 100, 300, 304, "Mk-82", pos_cible=(5000, 6000, 10)),      # un `hit` sans `shot` : rien
    )
    p = pistes.extraire(_ecrire(tmp_path, texte))
    assert _vus(p.impacts) == {}


def test_sans_agl_v5(tmp_path) -> None:
    # Un journal v5 : aucun `agl`, la v6 n'existe pas encore -- seul le point immobile est sûr.
    texte = _texte().replace("H\trrlog\t6\t1.2.0", "H\trrlog\t5\t1.1.0", 1)
    lignes = []
    for ligne in texte.split("\n"):
        c = ligne.split("\t")
        lignes.append("\t".join(c[:8]) if c[0] == "P" else ligne)
    p = pistes.extraire(_ecrire(tmp_path, "\n".join(lignes)))
    etats = {i["arme_id"]: i["etat"] for i in p.impacts}
    assert etats["201"] == "estime" and etats["203"] == "estime" and etats["204"] == "estime"
    assert etats["202"] == "mesure" and etats["209"] == "estime" and etats["210"] == "estime"
    assert set(etats.values()) <= set(pistes.ETATS_IMPACT)


# =============================================================================
# 4. Le fichier, format 2
# =============================================================================


def test_format_2(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    p.sources = ["abc"]
    chemin = tmp_path / "pistes.json.gz"
    pistes.ecrire(p, chemin)
    donnees = json.loads(gzip.decompress(chemin.read_bytes()))
    assert list(donnees) == ["format", "sources", "objets", "impacts", "atterrissages"] and donnees["format"] == 4      # lot « Le profil d'atterrissage »
    assert donnees["impacts"] == p.impacts and list(donnees["objets"][0]) == ["id", "categorie", "type", "coalition", "morceaux"]
    assert pistes.lire_fichier(chemin) == p and pistes.lire_fichier(chemin).impacts == p.impacts
    # Un fichier de format 1 se relit : aucun impact.
    ancien = tmp_path / "ancien.json.gz"
    ancien.write_bytes(gzip.compress(json.dumps({"format": 1, "sources": ["x"], "objets": p.objets}).encode("utf-8")))
    lu = pistes.lire_fichier(ancien)
    assert lu.impacts == [] and lu.objets == p.objets and lu.sources == ["x"]
    # `resume` : le nombre d'impacts de chaque tireur, rien d'autre de neuf ; sans impact, un dict vide.
    r = pistes.resume(p, 1234)
    assert r["format"] == 4 and r["impacts_par_tireur"] == {"100": 11, "110": 1, "100#2": 1} and r["octets"] == 1234
    assert pistes.resume(lu, 1)["impacts_par_tireur"] == {} and pistes.resume(pistes.Pistes(), 0)["impacts_par_tireur"] == {}
    # `fusionner` met les impacts de plusieurs sources bout à bout, dans l'ordre du temps, sans modifier les sources.
    a = pistes.Pistes(sources=["a"], impacts=[
        {"t": 30.0, "arme_id": "2", "arme": "X", "tireur_id": "1", "x": 1, "y": 2, "etat": "estime", "piste": None, "coups": []}])
    b = pistes.Pistes(sources=["b"], impacts=[
        {"t": 10.0, "arme_id": "9", "arme": "X", "tireur_id": "1", "x": 3, "y": 4, "etat": "mesure", "piste": None, "coups": []},
        {"t": 30.0, "arme_id": "1", "arme": "X", "tireur_id": "5", "x": 5, "y": 6, "etat": "mesure", "piste": None, "coups": []}])
    f = pistes.fusionner([a, b])
    assert [(i["t"], i["arme_id"]) for i in f.impacts] == [(10.0, "9"), (30.0, "1"), (30.0, "2")]
    assert len(a.impacts) == 1 and len(b.impacts) == 2 and f.sources == ["a", "b"]
    assert pistes.resume(f, 0)["impacts_par_tireur"] == {"1": 2, "5": 1}


# =============================================================================
# 5. Les routes
# =============================================================================


def _impact(t, arme_id, tireur, etat, xy, coups=None, arme="BLU_107", piste=None) -> dict:
    return {"t": t, "arme_id": arme_id, "arme": arme, "tireur_id": tireur, "x": xy[0], "y": xy[1], "etat": etat,
            "piste": piste, "coups": coups or []}


def _coup(objet, genre, type_, xy, t, d, detruit=False, coalition="1") -> dict:
    """Un coup au but du fichier des pistes (`pistes.Pistes.impacts[i]["coups"]`)."""
    return {"objet": objet, "genre": genre, "type": type_, "coalition": coalition, "x": xy[0], "y": xy[1], "t": t, "d": d, "detruit": detruit}


def _fichier(tmp_path) -> Path:
    morceau = {"t": [1.0], "x": [1], "y": [2], "alt": [3]}
    objets = [
        {"id": "100", "categorie": "avion", "type": "Mi-24P", "coalition": "2", "morceaux": [morceau]},
        {"id": "900", "categorie": "avion", "type": "F-4E-45MC", "coalition": "2", "morceaux": [morceau]},
        {"id": "901", "categorie": "avion", "type": "MiG-21Bis", "coalition": "1", "morceaux": [morceau]},
    ]
    impacts = [
        _impact(100.4, "5", "100", "mesure", XY["a"]),
        _impact(120.0, "6", "900", "mesure", XY["b"], [_coup("300", "unite", "T-72B", XY["a"], 119.5, 61, True),
                                                       _coup("400", "balise", "RUNWAY_OMNI_WHITE", XY["c"], 119.0, 21)], "AGM_65D"),   # une IA, deux coups au but
        _impact(130.6, "7", "100", "prolonge", XY["c"]),
        _impact(140.0, "8", "901", "estime", XY["d"]),                                    # une IA rouge
    ]
    chemin = tmp_path / "pistes.json.gz"
    pistes.ecrire(pistes.Pistes(sources=["s"], objets=objets, impacts=impacts), chemin)
    return chemin


def test_route_carte_impacts(monkeypatch, tmp_path) -> None:
    chemin = _fichier(tmp_path)
    monkeypatch.setattr(engine, "_chemin_pistes", lambda session_id: chemin)
    vols, evenements, cimetiere = _monde()
    session = _session()
    session.jeu = {"theatre": "GermanyCW"}                                          # le théâtre du journal : la condition de `/pistes`
    session.pistes = {"impacts_par_tireur": {"100": 2, "900": 1, "901": 1}}
    db = _FauxDb(session, vols, evenements, cimetiere, [(7, "Wren-nom", "wren")])
    r = asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=db))
    assert "impacts" in r and len(r["impacts"]) == 4
    cles = {"t", "vol", "tireur_type", "tireur_cle", "tireur_camp", "arme", "lon", "lat", "etat", "coups", "but", "piste"}
    assert all(set(i) == cles for i in r["impacts"])
    a, b, c, d = r["impacts"]
    # Le tireur d'un vol humain : son `vol` ; une IA : `null`, et son type, son camp.
    assert (a["t"], a["vol"], a["tireur_type"], a["tireur_cle"], a["tireur_camp"], a["etat"]) == (100, "F1", "Mi-24P", "Mi-24P", "blue", "mesure")
    assert (b["vol"], b["tireur_cle"], b["tireur_camp"]) == (None, "F-4E-45MC", "blue")
    assert (d["vol"], d["tireur_camp"], d["tireur_cle"]) == (None, "red", "MiG-21Bis")
    # Ce que l'arme a touché : `coups`, dans l'ordre du fichier, la projection du théâtre ; plus de `cible`.
    assert (b["etat"], b["arme"]) == ("mesure", "AGM_65D") and a["coups"] == c["coups"] == []
    assert [(k["objet"], k["genre"], k["cle"], k["nom"], k["camp"], k["t"], k["d"], k["detruit"]) for k in b["coups"]] == [
        ("300", "unite", "T-72B", carte._nom_affichage("T-72B"), "red", 120, 61, True),
        ("400", "balise", "RUNWAY_OMNI_WHITE", carte._nom_affichage("RUNWAY_OMNI_WHITE"), "neutral", 119, 21, False)]
    klon, klat = carte.dcs_vers_lonlat("germanycw", *XY["a"])
    assert (b["coups"][0]["lon"], b["coups"][0]["lat"]) == (round(klon, 6), round(klat, 6))
    # Les positions : la projection du théâtre, à six décimales ; `t` à la seconde.
    lon, lat = carte.dcs_vers_lonlat("germanycw", *XY["a"])
    assert (a["lon"], a["lat"]) == (round(lon, 6), round(lat, 6))
    assert c["t"] == 131 and [i["etat"] for i in r["impacts"]] == ["mesure", "mesure", "prolonge", "estime"]
    # Le nombre de requêtes ne change pas : sans pistes, un fichier absent ou illisible, le même compte.
    sans = _session()
    sans.pistes = None
    db_sans = _FauxDb(sans, vols, evenements, cimetiere, [(7, "Wren-nom", "wren")])
    r_sans = asyncio.run(api.get_session_carte(session_id=sans.id, user={}, db=db_sans))
    assert r_sans["impacts"] == [] and db_sans.requetes == db.requetes
    monkeypatch.setattr(engine, "_chemin_pistes", lambda session_id: tmp_path / "absent.json.gz")
    assert asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=_FauxDb(session, vols, evenements, cimetiere)))["impacts"] == []
    (tmp_path / "abime.json.gz").write_bytes(b"pas du gzip")
    monkeypatch.setattr(engine, "_chemin_pistes", lambda session_id: tmp_path / "abime.json.gz")
    assert asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=_FauxDb(session, vols, evenements, cimetiere)))["impacts"] == []
    # Un théâtre inconnu du journal (même si les lieux des évènements le disent) : le fichier n'est pas lu, aucun impact.
    monkeypatch.setattr(engine, "_chemin_pistes", lambda session_id: chemin)
    sans_jeu = _session()
    sans_jeu.pistes = {"impacts_par_tireur": {"100": 2}}
    r_jeu = asyncio.run(api.get_session_carte(session_id=sans_jeu.id, user={}, db=_FauxDb(sans_jeu, vols, evenements, cimetiere)))
    assert r_jeu["theatre"] == "germanycw" and r_jeu["impacts"] == []
