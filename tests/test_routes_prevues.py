"""Lot « La route prévue » (`rr-v2.0.1+17`) -- le module pur `app/debrief/routes_prevues.py` : lire les routes d'un
travail partagé, les heures prévues, les passages de la trace, les écarts, le groupe DCS et la route d'un vol. Ni
base, ni réseau. Les données sont fictives.

`tests/fixtures/heures_de_route.json` : 80 routes et les heures que rend le calcul de Mission Plan.
"""
from __future__ import annotations

import gzip
import json
import math
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.debrief import revision
from app.debrief import routes_prevues as rp

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "heures_de_route.json"
CAS = json.loads(FIXTURE.read_text(encoding="utf-8"))


def _a_peu_pres(obtenu, attendu):
    assert len(obtenu) == len(attendu)
    for o, a in zip(obtenu, attendu):
        if a is None:
            assert o is None, (obtenu, attendu)
        else:
            assert o is not None and abs(o - a) <= 0.01, (obtenu, attendu)


# --- Les heures ------------------------------------------------------------------------------


@pytest.mark.parametrize("cas", CAS, ids=[c["nom"] for c in CAS])
def test_heures_comme_le_calcul_d_origine(cas):
    t, ecoule = rp.heures(cas["points"], cas["vitesse"], cas.get("marge"))
    _a_peu_pres(t, cas["attendu"]["t"])
    _a_peu_pres(ecoule, cas["attendu"]["el"])


def test_la_fixture_porte_80_cas():
    assert len(CAS) == 80


@pytest.mark.parametrize("texte", ["9:00:00", "24:00:00", "12:60:00", "12:00:60", "12:00:00\n", "١٢:00:00",
                                   "12:00", "", None, True, 43200, ["12:00:00"]])
def test_heure_fixe_illisible(texte):
    points = [{"lat": 35.0, "lon": 35.0, "t": texte}, {"lat": 35.1, "lon": 35.0}]
    assert rp.heures(points, 220, 15)[0] == [None, None]


def test_un_booleen_n_est_pas_une_vitesse():
    points = [{"lat": 35.0, "lon": 35.0}, {"lat": 35.1, "lon": 35.0, "gs": True}]
    reference = rp.heures([{"lat": 35.0, "lon": 35.0}, {"lat": 35.1, "lon": 35.0}], 220, 15)
    assert rp.heures(points, 220, 15) == reference
    assert rp.heures(points, True, 15)[1] == [0, None]


# --- Lire un travail -------------------------------------------------------------------------


def _point(lat=35.0, lon=36.0, **plus):
    return {"name": "P", "lat": lat, "lon": lon, "alt": 500, "altRef": "AGL", **plus}


def _route(rid="r1", **plus):
    return {"rid": rid, "name": f"ROUTE {rid}", "theatre": "syria",
            "points": [_point(35.0, t="10:00:00"), _point(35.1), _point(35.2)], **plus}


def _vol(fc="f1", rid="r1", nom="ALPHA", types=("Mi-24P", "Mi-24P"), **plus):
    return {"fcId": fc, "name": nom, "routeLink": {"rid": rid}, "units": [{"type": t} for t in types], **plus}


def _travail(routes=(), vols=(), etat=None, theatre="syria", **racine) -> bytes:
    cles = {"route_set_v1": json.dumps({"routes": list(routes)}),
            "flight_set_v1": json.dumps({"flights": list(vols)})}
    if etat is not None:
        cles["route_state_v1"] = json.dumps(etat)
    return json.dumps({"format": "dcs-mission-plan-work-v1", "theatre": theatre, "keys": cles, **racine}).encode()


def test_une_route_de_vol():
    (r,) = rp.lire_travail(_travail([_route()], [_vol(types=("Mi-24P", "Mi-8MT", "Mi-24P"))], {"groundSpeed": 200}))
    assert r["cle"] == "v:f1" and r["vol"] == "ALPHA" and r["route"] == "ROUTE r1" and r["theatre"] == "syria"
    assert r["types"] == ["Mi-24P", "Mi-8MT"]
    assert set(r) == {"cle", "vol", "types", "route", "theatre", "points"}
    assert set(r["points"][0]) == {"nom", "lat", "lon", "alt", "ref", "t", "ecoule"}
    assert r["points"][0]["t"] == 36000 and r["points"][0]["ecoule"] == 0
    attendu = 11.11951 / 200 * 3600
    assert abs(r["points"][1]["ecoule"] - attendu) < 0.01 and r["points"][1]["t"] != int(r["points"][1]["t"])
    assert (r["points"][0]["alt"], r["points"][0]["ref"], r["points"][0]["nom"]) == (500, "AGL", "P")


def test_route_sans_vol_et_vol_sans_route():
    routes = rp.lire_travail(_travail(
        [_route("r1"), _route("r2")], [_vol("f1", "r2"), _vol("f2", "absente"), _vol("f3", None)]))
    assert [(r["cle"], r["vol"], r["types"]) for r in routes] == [
        ("v:f1", "ALPHA", ["Mi-24P"]), ("r:r1", "ROUTE r1", [])]


@pytest.mark.parametrize("octets", [
    b"", b"pas du JSON", b"[1, 2]", b"null", b"\xff\xfe\x00", b"{}", b'{"keys": 3}', b'{"keys": []}',
    b'{"keys": {"route_set_v1": 5}}', b'{"keys": {"route_set_v1": "[1"}}', b'{"keys": {"route_set_v1": "[]"}}',
    b'{"keys": {"route_set_v1": "{\\"routes\\": 3}"}}', b'{"keys": {"route_set_v1": "{\\"routes\\": [1, null]}"}}',
])
def test_ce_qui_ne_se_lit_pas_rend_une_liste_vide(octets):
    assert rp.lire_travail(octets) == []


def test_json_trop_profond(caplog):
    caplog.set_level(logging.WARNING)
    profond = "[" * 100000 + "]" * 100000
    assert rp.lire_travail(profond.encode()) == []
    assert rp.lire_travail(json.dumps({"keys": {"route_set_v1": profond}}).encode()) == []
    assert "ne se décode pas" in caplog.text


@pytest.mark.parametrize("champ, valeur", [
    ("lat", None), ("lat", "35"), ("lat", True), ("lat", 90.5), ("lat", -91), ("lon", 180.5), ("lon", None),
    ("lon", 10 ** 400),
])
def test_une_route_entiere_ou_rien(champ, valeur):
    abime = _route("r1")
    abime["points"][1] = {**abime["points"][1], champ: valeur}
    if valeur is None:
        del abime["points"][1][champ]
    assert [r["cle"] for r in rp.lire_travail(_travail([abime, _route("r2")]))] == ["r:r2"]


@pytest.mark.parametrize("points", [[], [_point()], [_point()] * 31, "non", [_point(), 3]])
def test_nombre_de_points(points):
    assert rp.lire_travail(_travail([_route(points=points)])) == []


def test_bornes_admises():
    bornes = _route(points=[_point(90, 180), _point(-90, -180)])
    assert len(rp.lire_travail(_travail([bornes, _route("r2", points=[_point()] * 30)]))) == 2


@pytest.mark.parametrize("plus, attendu", [
    ({}, {"nom": "P", "alt": 500, "ref": "AGL"}),
    ({"name": 3, "alt": "500", "altRef": "agl"}, {"nom": "", "alt": None, "ref": None}),
    ({"name": None, "alt": True, "altRef": None}, {"nom": "", "alt": None, "ref": None}),
    ({"alt": -20.5, "altRef": "MSL"}, {"nom": "P", "alt": -20.5, "ref": "MSL"}),
])
def test_champs_facultatifs_d_un_point(plus, attendu):
    points = [_point(**plus), _point(35.1)]
    (r,) = rp.lire_travail(_travail([_route(points=points)]))
    assert {k: r["points"][0][k] for k in attendu} == attendu


def test_champs_absents():
    nue = {"rid": "r1", "points": [{"lat": 35, "lon": 36}, {"lat": 35.1, "lon": 36}]}
    (r,) = rp.lire_travail(_travail([nue], [{"fcId": "f1", "routeLink": {"rid": "r1"}}]))
    assert (r["vol"], r["route"], r["types"]) == ("", "", [])
    assert r["points"][0] == {"nom": "", "lat": 35, "lon": 36, "alt": None, "ref": None, "t": None, "ecoule": 0}


@pytest.mark.parametrize("etat, vitesse", [
    (None, 220), ({}, 220), ({"groundSpeed": "200"}, 220), ({"groundSpeed": -1}, 220), ({"groundSpeed": True}, 220),
    ({"groundSpeed": 300}, 300),
])
def test_vitesse_par_defaut(etat, vitesse):
    (r,) = rp.lire_travail(_travail([_route()], etat=etat))
    assert abs(r["points"][1]["ecoule"] - 11.11951 / vitesse * 3600) < 0.01


def test_vitesse_nulle_admise():
    (r,) = rp.lire_travail(_travail([_route()], etat={"groundSpeed": 0}))
    assert [p["ecoule"] for p in r["points"]] == [0, None, None]


def test_heures_infinies_ne_sortent_pas():
    points = [_point(t="10:00:00"), _point(35.1, gs=1e-320), _point(35.2, gs=1e-320)]
    (r,) = rp.lire_travail(_travail([_route(points=points)]))
    assert [p["ecoule"] for p in r["points"]] == [0, None, None]
    json.dumps(r, allow_nan=False)


@pytest.mark.parametrize("brut", ['{"routes": [], "x": NaN}', '{"x": Infinity}'])
def test_constantes_hors_json(brut):
    assert rp.lire_travail(json.dumps({"keys": {"route_set_v1": brut}}).encode()) == []


@pytest.mark.parametrize("theatre, racine, attendu", [
    ("SinaiMap", "syria", "sinai"), ("Syria", None, "syria"), ("Iraq", "syria", None),
    ("MarianaIslandsWWII", "syria", None), (None, "Caucasus", "caucasus"), ("", "syria", "syria"),
    (7, "syria", "syria"), (None, None, None), (None, 3, None), (None, "Iraq", None),
])
def test_theatre(theatre, racine, attendu):
    route = _route(theatre=theatre)
    if theatre is None:
        del route["theatre"]
    routes = rp.lire_travail(_travail([route], theatre=racine))
    assert [r["theatre"] for r in routes] == ([attendu] if attendu else [])


@pytest.mark.parametrize("ident", [None, "", "x" * 65, 12, True, "a\u0000b", "a\ud800"])
def test_identifiants_ecartes(ident):
    assert rp.lire_travail(_travail([_route(rid=ident)])) == []
    # Un vol sans `fcId` lisible ne porte pas sa route : elle reste, sans vol.
    assert [r["cle"] for r in rp.lire_travail(_travail([_route()], [_vol(fc=ident)]))] == ["r:r1"]


def test_cles_en_double_la_premiere():
    routes = rp.lire_travail(_travail(
        [_route("r1", name="UNE"), _route("r1", name="DEUX"), _route("r2")],
        [_vol("f1", "r1", "PREMIER"), _vol("f1", "r2", "SECOND")]))
    # La route du vol écarté (`fcId` en double) n'a plus de vol : elle reste, sans vol.
    assert [(r["cle"], r["vol"], r["route"]) for r in routes] == [
        ("v:f1", "PREMIER", "UNE"), ("r:r2", "ROUTE r2", "ROUTE r2")]


def test_deux_vols_sur_la_meme_route():
    routes = rp.lire_travail(_travail([_route()], [_vol("f1", nom="A"), _vol("f2", nom="B")]))
    assert [r["cle"] for r in routes] == ["v:f1", "v:f2"]
    routes[0]["points"][0]["nom"] = "changé"
    assert routes[1]["points"][0]["nom"] == "P"


def test_plafonds():
    routes = [_route(f"r{i}") for i in range(70)]
    vols = [_vol("fin", "r69")]
    lues = rp.lire_travail(_travail(routes, vols))
    assert len(lues) == 60 and lues[0]["cle"] == "v:fin" and lues[1]["cle"] == "r:r0" and lues[-1]["cle"] == "r:r58"


def test_noms_coupes_et_nettoyes():
    long = _route(name="  " + "n" * 100, points=[_point(name="\tp" + "p" * 60), _point(35.1, name="a\u0000b\nc")])
    types = ["t" * 50] + [f"T{i}" for i in range(12)] + ["  ", 4]
    (r,) = rp.lire_travail(_travail([long], [_vol(nom=" AL\nPHA\u0000 " + "x" * 90, types=types)]))
    assert r["route"] == "n" * 80 and r["vol"].startswith("AL PHA") and len(r["vol"]) == 80
    assert r["types"] == ["t" * 40] + [f"T{i}" for i in range(7)]
    assert r["points"][0]["nom"] == "p" * 40 and r["points"][1]["nom"] == "a b c"


def test_hors_de_l_empreinte_du_moteur():
    assert not any("routes_" in m for m in revision._MODULES)


# --- Les passages ----------------------------------------------------------------------------
#
# Des points alignés sur un méridien, à 0,1° (11,12 km) l'un de l'autre ; le rayon est de 2 km.


def _wp(*rangs):
    return [{"lat": 35 + r / 10, "lon": 36.0} for r in rangs]


def _trace(*positions, depart=0, pas=10):
    """Une position toutes les `pas` secondes ; `positions` : des rangs (dixièmes de degré de latitude)."""
    return [(depart + i * pas, 35 + r / 10, 36.0) for i, r in enumerate(positions)]


def _instants(passages):
    return [p["t"] for p in passages]


def test_passages_simples():
    rendus = rp.passages([_trace(0, 0.5, 1, 1.5, 2)], _wp(0, 1, 2), 2.0, [], [])
    assert _instants(rendus) == [0, 20, 40] and all(p["km"] < 1e-6 for p in rendus)


def test_la_visite_prend_la_position_la_plus_proche():
    trace = [(0, 35 - 0.015, 36.0), (10, 35 + 0.005, 36.0), (20, 35 - 0.005, 36.0)]
    (p,) = rp.passages([trace], _wp(0), 2.0, [], [])
    assert p["t"] == 10 and abs(p["km"] - 0.005 * 111.195) < 1e-6


def test_point_rate_a_l_aller_survole_au_retour():
    # Le point 1 n'est survolé qu'au retour, après les points 2 et 3 : ceux-ci restent passés.
    trace = _trace(0, 1.5, 2, 3, 1)
    rendus = rp.passages([trace], _wp(0, 1, 2, 3), 2.0, [], [])
    assert _instants(rendus) == [0, None, 20, 30]
    # Entre les passages voisins (0 s et 20 s), au plus près à 5,6 km ; le survol du retour (40 s) n'y est pas.
    assert abs(rendus[1]["km"] - 0.05 * 111.195) < 1e-3


def test_a_egalite_le_plus_petit_rang_a_sa_visite_la_plus_tot():
    assert _instants(rp.passages([_trace(2, 1)], _wp(1, 2), 2.0, [], [])) == [10, None]
    assert _instants(rp.passages([_trace(1, 5, 1, 2)], _wp(1, 2), 2.0, [], [])) == [0, 30]


def test_depart_et_arrivee_au_meme_endroit():
    trace = _trace(0, 1, 2, 1, 0)
    rendus = rp.passages([trace], _wp(0, 2, 0), 2.0, [1], [39])
    assert _instants(rendus) == [1, 20, 39] and rendus[0]["km"] == 0 and rendus[2]["km"] == 0


def test_deux_decollages_avant_de_partir():
    trace = _trace(0, 0, 0, 0, 1)
    rendus = rp.passages([trace], _wp(0, 1), 2.0, [3, 22], [])
    assert _instants(rendus) == [22, 40] and rendus[0]["km"] == 0


def test_la_premiere_visite_qui_porte_un_decollage():
    trace = _trace(0, 5, 0, 5, 1)
    assert _instants(rp.passages([trace], _wp(0, 1), 2.0, [21], [])) == [21, 40]


def test_posee_puis_nouveau_pose():
    trace = _trace(0, 1, 1, 1, 1)
    assert _instants(rp.passages([trace], _wp(0, 1), 2.0, [], [21, 38])) == [0, 21]
    # La dernière visite qui porte un posé.
    trace = _trace(0, 1, 5, 1, 5, 1)
    assert _instants(rp.passages([trace], _wp(0, 1), 2.0, [], [10, 31])) == [0, 31]


def test_decollage_a_cinq_secondes_de_la_visite():
    trace = _trace(0, 1, depart=100, pas=100)
    assert _instants(rp.passages([trace], _wp(0, 1), 2.0, [105], [195])) == [105, 195]
    assert _instants(rp.passages([trace], _wp(0, 1), 2.0, [106], [194])) == [100, 200]


def test_aucun_decollage():
    rendus = rp.passages([_trace(0.01, 1)], _wp(0, 1), 2.0, [], [])
    assert _instants(rendus) == [0, 10] and abs(rendus[0]["km"] - 0.001 * 111.195) < 1e-6


def test_un_trou_coupe_la_visite():
    # Deux morceaux dans le rayon : deux visites ; le décollage du second ne tire que la seconde.
    morceaux = [_trace(0), _trace(0, 1, depart=500)]
    assert _instants(rp.passages(morceaux, _wp(0, 1), 2.0, [500], [])) == [500, 510]
    assert _instants(rp.passages(morceaux, _wp(0, 1), 2.0, [], [])) == [0, 510]


def test_non_passe_distance_entre_les_voisins():
    # Le point 1 est approché à 3,3 km entre ses voisins ; il est survolé AVANT le point 0, ce qui ne compte pas.
    trace = _trace(1, 0, 0.97, 2)
    rendus = rp.passages([trace], _wp(0, 1.3, 2), 2.0, [], [])
    assert _instants(rendus) == [10, None, 30]
    assert abs(rendus[1]["km"] - 0.033 * 111.195) < 1e-3


def test_non_passe_bornes_ouvertes_et_intervalle_vide():
    rendus = rp.passages([_trace(0, 1)], _wp(5), 2.0, [], [])
    assert rendus == [{"t": None, "km": pytest.approx(0.4 * 111.195)}]
    # Aucune position entre deux passages consécutifs : pas de distance.
    assert rp.passages([_trace(0, 2)], _wp(0, 1, 2), 2.0, [], [])[1] == {"t": None, "km": None}
    assert rp.passages([], _wp(0, 1), 2.0, [], []) == [{"t": None, "km": None}] * 2


def test_rayon():
    trace = [(0, 35.03, 36.0)]   # 3,3 km
    assert rp.passages([trace], _wp(0), 2.0, [], [])[0]["t"] is None
    assert rp.passages([trace], _wp(0), 5.0, [], [])[0]["t"] == 0
    # En longitude, à la latitude du point.
    trace = [(0, 35.0, 36.0 + 1.9 / (111.195 * 0.8191520442889918))]
    assert rp.passages([trace], _wp(0), 2.0, [], [])[0]["km"] == pytest.approx(1.9)


def test_la_grille_ne_change_rien():
    """Une longue trace en biais, beaucoup de cellules : les mêmes visites qu'en parcourant tout."""
    morceau = [(i, 35 + i * 0.001, 36 + i * 0.0013) for i in range(3000)]
    points = [{"lat": 35 + k / 4, "lon": 36 + 1.3 * k / 4} for k in range(12)]
    rendus = rp.passages([morceau], points, 5.0, [], [])
    assert _instants(rendus) == [k * 250 for k in range(12)]
    assert rp.passages([morceau], [{"lat": 90, "lon": 0}], 5.0, [], [])[0]["km"] > 1000


# --- Les écarts ------------------------------------------------------------------------------


def _prevu(*valeurs):
    return [{"t": t, "ecoule": e} for t, e in valeurs]


def _passe(*instants):
    return [{"t": t, "km": 0.0} for t in instants]


def test_ecarts_a_l_heure():
    e = rp.ecarts(_prevu((36000, 0), (36600, 600)), _passe(100, 760), 35960)
    assert e == {"mode": "heure", "depuis": None, "ecarts": [60, 120]}


def test_ecarts_minuit_franchi():
    e = rp.ecarts(_prevu((86390, 0), (87000, 610)), _passe(30, 600), 86380)
    assert e["mode"] == "heure" and e["ecarts"] == [20, -20]


def test_ecarts_deux_heures_pile_et_au_dela():
    points = _prevu((36000, 0), (36600, 600))
    assert rp.ecarts(points, _passe(100, 700), 43100)["mode"] == "heure"
    assert rp.ecarts(points, _passe(100, 700), 28700)["ecarts"][0] == -7200
    au_dela = rp.ecarts(points, _passe(100, 760), 43101)
    assert au_dela == {"mode": "ecoule", "depuis": 0, "ecarts": [0, 60]}


def test_ecarts_sans_horloge():
    assert rp.ecarts(_prevu((36000, 0), (36600, 600)), _passe(100, 650), None) == {
        "mode": "ecoule", "depuis": 0, "ecarts": [0, -50]}


def test_ecarts_sans_heure_prevue():
    e = rp.ecarts(_prevu((None, 0), (None, 600)), _passe(100, 760), 36000)
    assert e == {"mode": "ecoule", "depuis": 0, "ecarts": [0, 60]}
    rien = rp.ecarts(_prevu((None, None), (None, None)), _passe(100, 760), 36000)
    assert rien == {"mode": None, "depuis": None, "ecarts": [None, None]}
    assert rp.ecarts(_prevu((36000, 0)), _passe(None), 36000)["mode"] is None


def test_ecarts_premier_point_non_passe():
    e = rp.ecarts(_prevu((36000, 0), (36600, 600), (37200, 1200), (None, None)),
                  _passe(None, 700, 1330, 1500), None)
    assert e == {"mode": "ecoule", "depuis": 1, "ecarts": [None, 0, 30, None]}
    # À l'heure : le premier point passé qui a une heure prévue décide.
    e = rp.ecarts(_prevu((0, 0), (36600, None)), _passe(None, 600), 36000)
    assert e == {"mode": "heure", "depuis": None, "ecarts": [None, 0]}


# --- Le choix --------------------------------------------------------------------------------

T0 = datetime(2026, 11, 20, tzinfo=timezone.utc)


def _candidate(cle, vol="ALPHA", types=("Mi-24P",), points=5, jour=0, lat=35.0):
    return {"cle": cle, "vol": vol, "types": list(types), "depose_le": T0 + timedelta(days=jour),
            "points": [{"lat": lat + i / 10, "lon": 36.0} for i in range(points)]}


def _passes(**par_cle):
    """`cle="3:0.5"` : trois points passés, à 0,5 km."""
    def passes_de(r):
        n, km = par_cle.get(r["cle"].replace("/", "_").replace(":", "_"), "0:0").split(":")
        return [(i, float(km)) if i < int(n) else None for i in range(len(r["points"]))]
    return passes_de


def _choisir(routes, choix, groupe, type_vol, passes_de):
    return rp.choisir(rp.grouper_copies(routes), choix, groupe, type_vol, passes_de)


def test_choix_a_la_main():
    routes = [_candidate("d/v:1"), _candidate("d/r:2", vol="LIBRE")]
    assert _choisir(routes, {"cle": "d/r:2"}, "ALPHA", "Mi-24P", _passes()) == ("d/r:2", "main")
    assert _choisir(routes, {"cle": None}, "ALPHA", "Mi-24P", _passes()) == (None, "main")
    # Le choix peut nommer n'importe quelle copie : il vaut pour le groupe.
    copiees = routes + [_candidate("e/v:9", jour=-1)]
    assert _choisir(copiees, {"cle": "e/v:9"}, None, None, _passes()) == ("d/v:1", "main")
    # Une clé qui n'existe plus : comme s'il n'y avait pas de choix.
    assert _choisir(routes, {"cle": "d/v:9"}, "ALPHA", "Mi-24P", _passes()) == ("d/v:1", "groupe")


@pytest.mark.parametrize("groupe", ["ALPHA", "al pha", " Alpha ", "ALPHA\u00a0"])
def test_choix_par_le_groupe(groupe):
    routes = [_candidate("d/v:1"), _candidate("d/v:2", vol="AIGLE")]
    assert _choisir(routes, None, groupe, "F-16C", _passes(d_v_2="5:0")) == ("d/v:1", "groupe")


def test_groupe_vide_ne_choisit_pas():
    routes = [_candidate("d/v:1", vol="")]
    for groupe in (None, "", "  "):
        assert _choisir(routes, None, groupe, "F-16C", _passes()) == (None, None)


def test_une_route_sans_vol_ne_se_choisit_qu_a_la_main():
    routes = [_candidate("d/r:1", types=("Mi-24P",))]
    assert _choisir(routes, None, "ALPHA", "Mi-24P", _passes(d_r_1="5:0")) == (None, None)


@pytest.mark.parametrize("points, passes, choisie", [
    (5, 3, True), (30, 18, True), (30, 17, False), (27, 16, False), (5, 2, False), (2, 2, False), (3, 3, True),
    (4, 3, True), (6, 3, False),
])
def test_choix_par_la_trace(points, passes, choisie):
    routes = [_candidate("d/v:1", points=points)]
    obtenu = _choisir(routes, None, None, "mi-24p", _passes(d_v_1=f"{passes}:1"))
    assert obtenu == (("d/v:1", "trace") if choisie else (None, None))


def test_choix_par_la_trace_exige_le_type():
    routes = [_candidate("d/v:1", types=("Mi-8MT",))]
    assert _choisir(routes, None, None, "Mi-24P", _passes(d_v_1="5:0")) == (None, None)


@pytest.mark.parametrize("par_cle, jours, gagnante", [
    (dict(d_v_1="4:0.1", d_v_2="5:1.5"), (0, 0), "d/v:2"),     # la plus grande part
    (dict(d_v_1="4:1.0", d_v_2="4:0.5"), (1, 0), "d/v:2"),     # la plus petite distance moyenne
    (dict(d_v_1="4:1.0", d_v_2="4:1.0"), (0, 1), "d/v:2"),     # la plus récente
    (dict(d_v_1="4:1.0", d_v_2="4:1.0"), (0, 0), "d/v:1"),     # la clé
])
def test_departages(par_cle, jours, gagnante):
    routes = [_candidate(f"d/v:{i + 1}", jour=j, lat=35 + i) for i, j in enumerate(jours)]
    for groupe in (None, "alpha"):
        assert _choisir(routes, None, groupe, "Mi-24P", _passes(**par_cle))[0] == gagnante


def test_le_groupe_passe_avant_la_trace():
    routes = [_candidate("d/v:1", vol="AIGLE"), _candidate("d/v:2")]
    assert _choisir(routes, None, "ALPHA", "Mi-24P", _passes(d_v_1="5:0")) == ("d/v:2", "groupe")


def _ordre(routes):
    return [[r["cle"] for r in membres] for membres in rp.grouper_copies(routes)]


def test_copies():
    ancienne = _candidate("a/v:1", vol="Alpha", jour=0)
    recente = _candidate("b/v:1", vol="AL PHA", jour=1)
    recente["points"][0]["lat"] += 0.000001          # la même à 5 décimales
    autre = _candidate("c/v:1", lat=35.0001)         # d'autres points
    autre_nom = _candidate("d/v:1", vol="AIGLE")
    assert sorted(_ordre([ancienne, recente, autre, autre_nom])) == [["b/v:1", "a/v:1"], ["c/v:1"], ["d/v:1"]]
    # À date égale : la clé.
    assert _ordre([_candidate("b/v:1"), _candidate("a/v:1")]) == [["a/v:1", "b/v:1"]]
    # Une route de vol avant une route sans vol, même plus récente.
    assert _ordre([_candidate("a/r:1", jour=5), _candidate("b/v:1", jour=0), _candidate("c/v:1", jour=1)]) == [
        ["c/v:1", "b/v:1", "a/r:1"]]


def test_un_groupe_se_lit_par_son_premier_membre():
    """Le type, la date et la clé d'un groupe sont ceux de son premier membre."""
    routes = [_candidate("a/r:1", types=(), jour=5), _candidate("b/v:1")]
    assert _choisir(routes, None, None, "Mi-24P", _passes(b_v_1="5:0")) == ("b/v:1", "trace")
    routes = [_candidate("a/v:1", types=("Mi-8MT",), jour=1), _candidate("b/v:1", jour=0)]
    assert _choisir(routes, None, None, "Mi-24P", _passes(a_v_1="5:0", b_v_1="5:0")) == (None, None)


# --- Un point loin de la trace, un point déjà vu ----------------------------------------------


def test_hors_de_la_boite_des_positions_rien_ne_se_calcule():
    trace = rp.Trace([_trace(0, 0.5, 1)])
    trace.lat = trace.lon = None   # toute distance calculée lèverait
    for point in ({"lat": 90, "lon": 36.0}, {"lat": -90, "lon": 36.0}, {"lat": 36, "lon": 36.0},
                  {"lat": 35, "lon": 37.0}):
        assert trace.visites(point, 2.0) == []
    assert rp.Trace([]).visites({"lat": 35, "lon": 36}, 2.0) == []


@pytest.mark.parametrize("km, passe", [(1.9, True), (2.1, False)])
@pytest.mark.parametrize("sens", ["nord", "sud", "est", "ouest"])
def test_la_boite_s_elargit_du_rayon(sens, km, passe):
    trace = rp.Trace([[(0, 35.0, 36.0)]])
    degres = km / 111.195
    dlat = {"nord": degres, "sud": -degres}.get(sens, 0)
    dlon = {"est": degres, "ouest": -degres}.get(sens, 0) / math.cos(math.radians(35))
    assert bool(trace.visites({"lat": 35.0 + dlat, "lon": 36.0 + dlon}, 2.0)) is passe


def test_les_visites_d_un_point_ne_se_calculent_qu_une_fois():
    trace = rp.Trace([_trace(0, 0, 0)])
    point = {"lat": 35.0, "lon": 36.0}
    premieres = trace.visites(point, 2.0)
    assert premieres and trace.visites(dict(point), 2.0) is premieres
    assert trace.visites(point, 5.0) is not premieres
    # Les passages ne changent pas d'un appel à l'autre.
    route = _wp(0, 0)
    assert rp.passages(trace, route, 2.0, [0], [20]) == rp.passages(trace, route, 2.0, [0], [20])


# --- Le groupe DCS ---------------------------------------------------------------------------


def _o(ident, categorie, groupe="ALPHA", joueur="Joueur 1"):
    return ["O", "1.0", ident, "1000", categorie, "Mi-24P", "unité", "2", "2", groupe, joueur, "", "", ""]


def test_groupes_du_rrlog(tmp_path):
    lignes = [
        ["H", "rrlog", "6"],
        _o("1", "avion", "AIGLE"),
        _o("1", "avion", "AUTRE"),                     # seule la première `O` compte
        _o("2", "helico", "ALPHA"),
        _o("3", "helico", "IA", joueur=""),            # une unité d'IA
        _o("4", "vehicule", "CHARS"),
        _o("5", "decor", "MUR"),
        _o("5", "avion", "APRES DECOR"),               # la première `O` qui n'est pas `decor`
        _o("6", "avion", ""),
        ["P", "2.0", "2", "1", "2"],
        ["D", "3.0", "2"],
        ["E", "4.0", "x", "S_EVENT_BIRTH", "2", ""],    # la vie suivante, `2#2`, sans `O` neuve : pas de groupe
        ["D", "5.0", "1"],
        ["E", "6.0", "x", "S_EVENT_BIRTH", "1", ""],
        _o("1", "avion", "RENE"),                      # `1#2`, avec sa `O` neuve
    ]
    attendu = {"1": "AIGLE", "2": "ALPHA", "5": "APRES DECOR", "1#2": "RENE"}
    texte = "".join("\t".join(c) + "\n" for c in lignes).encode()
    clair, compresse = tmp_path / "a.rrlog", tmp_path / "a.rrlog.gz"
    clair.write_bytes(texte)
    compresse.write_bytes(gzip.compress(texte))
    assert rp.groupes_du_rrlog(clair) == attendu and rp.groupes_du_rrlog(compresse) == attendu
    with pytest.raises(OSError):
        rp.groupes_du_rrlog(tmp_path / "absent.rrlog")


# --- Le paquet de vol (`rr-v2.0.1+38`) ---------------------------------------------------------
#
# `tests/fixtures/mission_plan/` : des fichiers modèles de Mission Plan, inventés.

MODELES = Path(__file__).resolve().parent / "fixtures" / "mission_plan"


def _pt(x=0.0, y=-270000.0, **plus):
    return {"x": x, "y": y, "alt": 50, "alt_type": "RADIO", "speed": 50.0, "name": "P"} | plus


def _vol_remis(nom="ALPHA", points=None, times=None, **plus):
    route = {"points": points if points is not None else {"1": _pt(), "2": _pt(10000)}}
    if times is not None:
        route["times"] = times
    return {"groupName": nom, "route": route} | plus


def _paquet(*vols, theatre="Syria", format="dcs-flight-package-v2") -> bytes:
    return json.dumps({"format": format, "theatre": theatre, "flights": list(vols)}).encode("utf-8")


def test_paquet_modele_v2_comme_le_travail():
    travail = {r["vol"]: r for r in rp.lire_travail((MODELES / "work-v1.json").read_bytes())}
    paquet = {r["vol"]: r for r in rp.lire_paquet((MODELES / "flight-package-v2.json").read_bytes())}
    assert list(paquet) == ["HAMMER", "ANVIL"]
    for vol, r in paquet.items():
        assert list(r) == list(travail[vol]) + ["source"] and "source" not in travail[vol]
        assert (r["cle"], r["route"], r["source"], r["theatre"]) == (f"v:{vol}", "", "paquet", "syria")
        assert r["types"] == travail[vol]["types"]
        for i, (a, b) in enumerate(zip(r["points"], travail[vol]["points"], strict=True)):
            # Le premier point de HAMMER est posé sur la base : 3,6 m ; les autres, à 1 m près.
            assert rp._km_orthodromie(a, b) * 1000 < (4 if (vol, i) == ("HAMMER", 0) else 1)
            assert (a["alt"], a["ref"]) == (b["alt"], b["ref"])
            assert a["t"] is None if b["t"] is None else abs(a["t"] - b["t"]) <= 1
    assert [round(p["t"]) for p in paquet["HAMMER"]["points"]] == [34138, 34414, 34742, 35100, 35313, 36319]
    assert [p["t"] for p in paquet["ANVIL"]["points"]] == [None] * 4
    assert [round(p["ecoule"]) for p in paquet["ANVIL"]["points"]] == [0, 214, 473, 575]


def test_paquet_modele_v1():
    (r,) = rp.lire_paquet((MODELES / "flight-package-v1.json").read_bytes())
    assert (r["vol"], r["types"]) == ("HAMMER", ["Mi-24P"])   # sans type d'unité : `aircraftType`
    assert [p["t"] for p in r["points"]] == [None] * 4
    assert [round(p["ecoule"]) for p in r["points"]] == [0, 276, 604, 962]


def test_paquet_sans_route():
    for octets in (
        _paquet(_vol_remis(), format="dcs-mission-plan-work-v1"), _paquet(_vol_remis(), theatre="Iraq"),
        _paquet(_vol_remis(), theatre=None), b'[]', b'{"format": "dcs-flight-package-v2", "theatre": "Syria"}',
    ):
        assert rp.lire_paquet(octets) == []


def test_paquet_illisible(caplog):
    caplog.set_level(logging.WARNING)
    assert rp.lire_paquet(b"ALPHA pas du JSON") == []
    assert "un vol remis ne se décode pas" in caplog.text and "ALPHA" not in caplog.text


def test_paquet_un_vol_illisible_a_cote_d_un_bon():
    abimes = [
        {"1": _pt()}, {str(i): _pt() for i in range(31)}, {"1": _pt(), "a": _pt()}, {"1": _pt(), "\u0662": _pt()},
        {"1": _pt(), "2": "point"}, {"1": _pt(), "2": _pt(x="0")}, {"1": _pt(), "2": _pt(y=5_000_001)},
        [_pt(), _pt()],
    ]
    vols = [_vol_remis(f"V{i}", points) for i, points in enumerate(abimes)]
    vols += ["vol", _vol_remis("  "), {"groupName": "SANS"}, _vol_remis("BON")]
    assert [r["vol"] for r in rp.lire_paquet(_paquet(*vols))] == ["BON"]


def test_paquet_ordre_des_cles_en_nombres():
    points = {cle: _pt(1000 * int(cle), name=cle) for cle in ("10", "2", "9", "1")}
    (r,) = rp.lire_paquet(_paquet(_vol_remis(points=points)))
    assert [p["nom"] for p in r["points"]] == ["1", "2", "9", "10"]


def test_paquet_noms_types_points():
    points = {"1": _pt(alt_type="BARO", alt="haut", name=None), "2": _pt(10000, alt_type=["BARO"], inconnu=1)}
    unites = [{"type": "Mi-8MT"}, {"type": "Mi-8MT"}]
    routes = rp.lire_paquet(_paquet(
        _vol_remis(" AL\nPHA ", {"1": _pt()}),
        _vol_remis("AL PHA", points, aircraftType="Mi-24P", units=unites, kneeboardImages=["x" * 100]),
        _vol_remis("AL PHA", aircraftType="F-16C"),
    ))
    (r,) = routes   # le premier illisible, puis le premier lisible de ce nom
    assert (r["cle"], r["vol"], r["types"]) == ("v:AL PHA", "AL PHA", ["Mi-8MT"])
    assert [(p["nom"], p["alt"], p["ref"]) for p in r["points"]] == [("", None, "MSL"), ("P", 50, None)]
    assert len(rp.lire_paquet(_paquet(*(_vol_remis(f"V{i}") for i in range(70))))) == rp.ROUTES_MAX


def test_paquet_vitesse_d_une_branche():
    for note, attendu in (({}, 200), ({"speed": "locked"}, 200), ({"speed": "unset"}, None), ({"speed": "auto"}, None)):
        (r,) = rp.lire_paquet(_paquet(_vol_remis(times={"2": note})))   # 10 km à 50 m/s : 200 s
        ecoule = r["points"][1]["ecoule"]
        assert ecoule is None if attendu is None else abs(ecoule - attendu) < 2, note


# --- Le même vol (`rr-v2.0.1+38`) --------------------------------------------------------------


def _deposee(depot, n="1", jour=0, vol="ALPHA", event="ev", profil=1, lat=35.0):
    return _candidate(f"{depot}/v:{n}", vol=vol, jour=jour, lat=lat) | {
        "depot_id": depot, "event_id": event, "profile_id": profil}


def test_remplacer_le_depot_le_plus_recent():
    anciennes = [_deposee("a", "1"), _deposee("a", "2", vol="al pha"), _deposee("a", "3", vol="AIGLE")]
    recentes = [_deposee("b", "1", jour=1, lat=36), _deposee("b", "2", jour=1, lat=37)]
    routes = anciennes + recentes
    avant = [dict(r) for r in routes]
    restent = rp.remplacer(routes)
    assert [r["cle"] for r in restent] == ["a/v:3", "b/v:1", "b/v:2"] and routes == avant
    assert [r.get("anciennes") for r in restent] == [None, ["a/v:1", "a/v:2"], None]
    # À date égale : le plus petit `depot_id`.
    assert [r["cle"] for r in rp.remplacer([_deposee("b"), _deposee("a")])] == ["a/v:1"]


def test_remplacer_ne_touche_pas_les_autres():
    sans_vol = _deposee("b", jour=1) | {"cle": "b/r:1"}
    for deux in (_deposee("b", jour=1, profil=2), _deposee("b", jour=1, event="autre"),
                 _deposee("b", jour=1, vol="AIGLE"), sans_vol):
        une = _deposee("a")
        assert rp.remplacer([une, deux]) == [une, deux]
    sans_nom = [_deposee("a", vol=""), _deposee("b", vol="")]
    assert rp.remplacer(sans_nom) == sans_nom


def test_choix_a_la_main_d_une_route_remplacee():
    restent = rp.remplacer([_deposee("a"), _deposee("b", jour=1, lat=36)])
    assert _choisir(restent, {"cle": "a/v:1"}, None, None, _passes()) == ("b/v:1", "main")
