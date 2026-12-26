"""Lot « Le profil d'atterrissage » (`rr-v2.0.1+20`) -- les atterrissages gardés par `pistes.py`, leur profil
(`atterrissages.py`) et la route de la fiche du vol.

Hors ligne et hors du navigateur : la fixture anonyme `tests/fixtures/rrlog/rrlog_pistes.rrlog.gz` (un atterrissage de
Mi-24P à Chukurova) de bout en bout, sur la fausse base de `test_rrlog_ingestion` ; de petits journaux écrits ici, aux
noms inventés ; des atterrissages construits sur les pistes de `app/data/pistes_dcs.json`.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import logging
import math
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api, atterrissages, engine, pistes, revision
from app.debrief_models import DebriefFlight, DebriefSession
from test_rrlog_ingestion import FIXTURES, _base, banc, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest

FIXTURE = FIXTURES / "rrlog_pistes.rrlog.gz"
JOUEUR, AUTRE = "16779266", "16779268"
EN_TETE = "H\trrlog\t5\t1.1.0\tMission_Essai\tSyria\t2000-01-01\t25200\t2026-12-10T20:00:00Z"
PILOTE = "Pilote Essai"


# --- De petits journaux ---------------------------------------------------------------


def _ligne(*champs) -> str:
    return "\t".join("" if c is None else str(c) for c in champs)


def _o(oid, categorie="helico", type_="Mi-24P", unite="Unite-Essai", joueur=PILOTE, t=1.0) -> str:
    return _ligne("O", t, oid, "", categorie, type_, unite, 2, 2, "Groupe-Essai", joueur)


def _e(t, nom, oid, lieu="", x=1000, y=2000, alt=10, joueur=PILOTE) -> str:
    return _ligne("E", t, 1, nom, oid, "", "", "", lieu, x, y, alt, "", "", "", joueur, "", "", "")


def _toucher(t, oid="100", **autres) -> str:
    return _e(t, "S_EVENT_RUNWAY_TOUCH", oid, **autres)


def _land(t, oid="100", **autres) -> str:
    return _e(t, "S_EVENT_LAND", oid, **autres)


def _decollage(t, oid="100", **autres) -> str:
    return _e(t, "S_EVENT_TAKEOFF", oid, **autres)


def _p(t, oid="100", x=1000, y=2000, alt=10, v=20.0) -> str:
    return _ligne("P", t, oid, x, y, alt, 90, v)


def _vol(debut, fin, oid="100", pas=2, alt=50) -> list[str]:
    """Des relevés toutes les 2 s, de `debut` à `fin` compris, à `alt` m : 40 m au-dessus des touchers de ces journaux."""
    return [_p(t, oid, x=1000 + t, alt=alt) for t in range(debut, fin + 1, pas)]


def _ecrire(dossier: Path, *lignes: str, nom: str = "essai.rrlog.gz", tete: str = EN_TETE) -> Path:
    chemin = dossier / nom
    chemin.write_bytes(gzip.compress(("\n".join([tete, *lignes]) + "\n").encode("utf-8")))
    return chemin


def _lus(dossier: Path, *lignes: str) -> list[dict]:
    return pistes.extraire(_ecrire(dossier, *lignes)).atterrissages


# --- La fixture, de bout en bout ------------------------------------------------------


def test_fixture_atterrissage(tmp_path) -> None:
    lu = pistes.extraire(FIXTURE)
    [a] = lu.atterrissages
    releves = a.pop("releves")
    assert a == {"objet": JOUEUR, "helico": True, "t": 5225.93, "dernier": 5225.93, "lieu": "Chukurova", "navire": False,
                 "x": 209052, "y": -68345, "alt": 5}
    assert list(releves) == ["t", "x", "y", "alt", "v"]
    assert len({len(c) for c in releves.values()}) == 1
    # De 240 s avant le toucher à 60 s après.
    assert 5225.93 - 240 <= releves["t"][0] < 5225.93 - 238 and 5225.93 + 58 < releves["t"][-1] <= 5225.93 + 60
    a["releves"] = releves
    chemin = tmp_path / "pistes.json.gz"
    octets = pistes.ecrire(lu, chemin)
    donnees = json.loads(gzip.decompress(chemin.read_bytes()))
    assert donnees["format"] == 4 and list(donnees) == ["format", "sources", "objets", "impacts", "atterrissages"]
    assert pistes.lire_fichier(chemin).atterrissages == lu.atterrissages
    assert pistes.resume(lu, octets)["atterrissages_par_objet"] == {JOUEUR: 1}

    profil = atterrissages.profil(a, "Syria")
    points = profil.pop("points")
    assert profil == {
        "t": 5225.93, "lieu": "Chukurova", "helico": True, "navire": False,
        "piste": {"aerodrome": "Chukurova", "nom": "03L", "longueur": 3418, "largeur": 60, "seuil": 181},
        "portee": 1000, "apres": 200,
        "faits": {"vitesse": 112.8, "descente": 1.21, "reperes": [{"d": 500, "h": 23.1, "v": 124.9}], "ecart": 8.6,
                  "lent": 0.0},
    }
    assert len(points) == 21 and (points[0][0], points[-1][0]) == (-1000.0, 200.0)
    assert [p for p in points if p[0] == 0] == [[0.0, 0.0, 112.8, 8.6]]


# --- Le relevé des atterrissages ------------------------------------------------------


def test_rebond_premier_toucher(tmp_path) -> None:
    [a] = _lus(tmp_path, _o("100"), _decollage(50), *_vol(60, 130), _toucher(101, x=1101), _toucher(105, x=1105),
               _land(108))
    assert (a["t"], a["dernier"], a["x"]) == (101, 105, 1101)
    # Plus de 30 s entre deux touchers : une chaîne neuve, le premier ne compte plus.
    [a] = _lus(tmp_path, _o("100"), *_vol(60, 180), _toucher(101), _toucher(140), _land(143))
    assert (a["t"], a["dernier"]) == (140, 140)


def test_toucher_decoller_puis_atterrissage(tmp_path) -> None:
    [a] = _lus(tmp_path, _o("100"), _decollage(20), *_vol(20, 90), _toucher(91), _decollage(95), *_vol(96, 240),
               _toucher(201), _land(204))
    assert a["t"] == 201
    # Jamais un relevé d'avant le dernier décollage.
    assert a["releves"]["t"][0] == 96


def test_land_redit(tmp_path) -> None:
    lignes = (_o("100"), *_vol(20, 200), _toucher(91), _land(93))
    # Redit dix secondes plus tard, avec un toucher ou sans : un seul atterrissage.
    assert [a["t"] for a in _lus(tmp_path, *lignes, _toucher(101), _land(103))] == [91]
    assert [a["t"] for a in _lus(tmp_path, *lignes, _land(103))] == [91]
    # Avec un décollage entre les deux : deux atterrissages.
    assert [a["t"] for a in _lus(tmp_path, *lignes, _decollage(95), *_vol(96, 112), _toucher(113), _land(115))] == [91, 113]


def test_land_sans_toucher_ou_trop_tard(tmp_path) -> None:
    assert _lus(tmp_path, _o("100"), *_vol(20, 100), _land(93)) == []
    assert _lus(tmp_path, _o("100"), *_vol(20, 100), _toucher(91), _land(212)) == []
    assert len(_lus(tmp_path, _o("100"), *_vol(20, 100), _toucher(91), _land(211))) == 1


def test_ia_et_autres_categories(tmp_path) -> None:
    assert _lus(tmp_path, _o("100", joueur=""), *_vol(20, 100), _toucher(91, joueur=""), _land(93, joueur="")) == []
    assert _lus(tmp_path, _o("100", categorie="sol"), *_vol(20, 100), _toucher(91), _land(93)) == []
    # Un toucher illisible : pas d'atterrissage.
    assert _lus(tmp_path, _o("100"), *_vol(20, 100), _toucher(91, alt=""), _land(93)) == []


def test_trop_peu_de_releves(tmp_path) -> None:
    quatre = [_p(t, alt=50) for t in (82, 84, 86, 88)]
    assert _lus(tmp_path, _o("100"), *quatre, _toucher(91), _land(93)) == []
    assert len(_lus(tmp_path, _o("100"), _p(80, alt=50), *quatre, _toucher(91), _land(93))) == 1
    # Des relevés trop anciens ne comptent pas parmi les 120 s d'avant.
    assert _lus(tmp_path, _o("100"), _p(1, alt=50), _p(3, alt=50), _p(5, alt=50), *quatre, _toucher(191), _land(193)) == []
    # Un relevé sans vitesse ou sans altitude n'est pas gardé.
    assert _lus(tmp_path, _o("100"), *quatre, _ligne("P", 90, "100", 1000, 2000, 10, 90, ""),
                _ligne("P", 90, "100", 1000, 2000, "", 90, 20), _toucher(91), _land(93)) == []


def test_lieu_et_navire(tmp_path) -> None:
    porte = _o("900", categorie="mer", type_="Navire", unite="Porteur-Essai", joueur="")
    [a] = _lus(tmp_path, porte, _o("100"), *_vol(20, 100), _toucher(91, lieu="Porteur-Essai"), _land(93))
    assert (a["lieu"], a["navire"]) == ("Porteur-Essai", True)
    # Le lieu du toucher, à défaut celui du `LAND`, à défaut aucun.
    [a] = _lus(tmp_path, porte, _o("100"), *_vol(20, 100), _toucher(91), _land(93, lieu="Base Essai"))
    assert (a["lieu"], a["navire"]) == ("Base Essai", False)
    [a] = _lus(tmp_path, _o("100"), *_vol(20, 100), _toucher(91), _land(93))
    assert (a["lieu"], a["navire"]) == (None, False)


def test_objet_qui_renait(tmp_path) -> None:
    [premier, second] = _lus(
        tmp_path, _o("100"), *_vol(20, 100), _toucher(91), _land(93), _ligne("D", 110, "100"),
        _e(200, "S_EVENT_BIRTH", "100"), _o("100", t=200.0), *_vol(202, 300), _toucher(291), _land(293),
    )
    assert [(premier["objet"], premier["t"]), (second["objet"], second["t"])] == [("100", 91), ("100#2", 291)]
    assert second["releves"]["t"][0] == 202


def test_deux_parties(tmp_path) -> None:
    """Les listes se mettent bout à bout et se retrient ; un atterrissage à cheval sur la coupure n'est pas reconstitué."""
    a = pistes.extraire(_ecrire(tmp_path, _o("200"), *_vol(20, 500, "200"), _toucher(401, "200"), _land(403, "200"),
                                _o("100"), *_vol(20, 500), _toucher(499), nom="a.rrlog.gz"))
    b = pistes.extraire(_ecrire(tmp_path, _o("100"), *_vol(502, 700), _land(503), _toucher(601), _land(603),
                                nom="b.rrlog.gz"))
    assert [(x["objet"], x["t"]) for x in pistes.fusionner([b, a]).atterrissages] == [("200", 401), ("100", 601)]


def test_format_3_relu(tmp_path) -> None:
    lu = pistes.extraire(FIXTURE)
    chemin = tmp_path / "pistes.json.gz"
    chemin.write_bytes(gzip.compress(json.dumps(
        {"format": 3, "sources": [], "objets": lu.objets, "impacts": lu.impacts}).encode("utf-8")))
    relu = pistes.lire_fichier(chemin)
    assert relu.atterrissages == [] and relu.objets == lu.objets and relu.impacts == lu.impacts
    assert pistes.resume(relu, 1)["atterrissages_par_objet"] == {}


def test_route_des_pistes_inchangee(tmp_path) -> None:
    """La réponse de `/pistes` ne porte rien des atterrissages : la même à l'octet avec et sans eux."""
    lu = pistes.extraire(FIXTURE)
    avec, sans = tmp_path / "avec.json.gz", tmp_path / "sans.json.gz"
    pistes.ecrire(lu, avec)
    assert lu.atterrissages
    lu.atterrissages = []
    pistes.ecrire(lu, sans)
    reponses = [api._pistes_compressees("essai", "syria", chemin, {}, set(), None) for chemin in (avec, sans)]
    assert reponses[0] == reponses[1]


def test_hors_empreinte() -> None:
    assert "atterrissages.py" not in revision._MODULES and "pistes.py" in revision._MODULES


# --- Lot « Un rebond au décollage n'est pas un atterrissage » ---------------------------
# Les touchers de ces journaux sont à `x=1000, y=2000, alt=10`.


def _releves(debut, fin, x=1000, alt=10, pas=2) -> list[str]:
    return [_p(t, x=x, alt=alt) for t in range(debut, fin + 1, pas)]


def test_rebond_au_decollage_puis_atterrissage(tmp_path) -> None:
    # Décollage, 9 m de haut et 250 m au plus, retouche une minute après ; puis le vol, et le poser.
    rebond = [_decollage(10), *_releves(12, 68, x=1250, alt=19), _toucher(70), _land(72)]
    lu = pistes.extraire(_ecrire(tmp_path, _o("100"), *rebond, _decollage(75), *_vol(76, 300), _toucher(301), _land(303)))
    assert [a["t"] for a in lu.atterrissages] == [301]
    assert pistes.resume(lu, 1)["atterrissages_par_objet"] == {"100": 1}
    # Le même sans second décollage : le vol qui suit le rebond compte depuis le premier.
    assert [a["t"] for a in _lus(tmp_path, _o("100"), *rebond, *_vol(76, 300), _toucher(301), _land(303))] == [301]


def test_rebond_seul(tmp_path) -> None:
    lu = pistes.extraire(_ecrire(tmp_path, _o("100"), _decollage(10), *_releves(12, 68, x=1250, alt=19), _toucher(70),
                                 _land(72)))
    assert lu.atterrissages == [] and pistes.resume(lu, 1)["atterrissages_par_objet"] == {}
    # Ce qui précède le dernier décollage ne compte pas : un vrai vol, son poser, puis un rebond au redécollage.
    assert [a["t"] for a in _lus(tmp_path, _o("100"), _decollage(10), *_vol(12, 100), _toucher(101), _land(103),
                                 _decollage(200), *_releves(202, 260, alt=19), _toucher(261), _land(263))] == [101]


def test_vrai_vol_les_deux_conditions(tmp_path) -> None:
    def gardes(x=1000, alt=10) -> int:
        return len(_lus(tmp_path, _o("100"), _decollage(10), *_releves(12, 68, x=x, alt=alt), _toucher(70), _land(72)))

    # Un vol rasant à 15 m sur 2 km : gardé.
    rasant = [_p(t, x=1000 + 2000 - (t - 12) * 34, alt=25) for t in range(12, 69, 2)]
    assert len(_lus(tmp_path, _o("100"), _decollage(10), *rasant, _toucher(70), _land(72))) == 1
    # Les seuils : 30 m au-dessus du toucher, 1 000 m à plat (l'est compte comme le nord).
    assert (gardes(alt=39), gardes(alt=40), gardes(x=1999), gardes(x=2000), gardes(x=0)) == (0, 1, 0, 1, 1)
    a_l_est = [_p(t, y=3000) for t in range(12, 69, 2)]
    assert len(_lus(tmp_path, _o("100"), _decollage(10), *a_l_est, _toucher(70), _land(72))) == 1


def test_tour_de_piste_puis_redecollage(tmp_path) -> None:
    # 40 m sans jamais s'éloigner de 1 km, posé, redécollé 60 s après, puis posé à nouveau après un autre tour.
    lus = _lus(tmp_path, _o("100"), _decollage(10), *_releves(12, 90, x=1600, alt=50), _toucher(91), _land(93),
               _decollage(153), *_releves(154, 240, x=1600, alt=50), _toucher(241), _land(243))
    assert [a["t"] for a in lus] == [91, 241]


def test_vol_sans_decollage_au_journal(tmp_path) -> None:
    # Depuis le premier relevé : haut bien avant les 240 s gardées, puis un long roulage bas avant le toucher.
    bas = _releves(400, 700, pas=10)
    [a] = _lus(tmp_path, _o("100"), *_releves(20, 40, alt=300), *bas, _toucher(701), _land(703))
    assert a["t"] == 701 and a["releves"]["t"][0] > 40 and set(a["releves"]["alt"]) == {10}
    assert _lus(tmp_path, _o("100"), *bas, _toucher(701), _land(703)) == []


# --- Le profil ------------------------------------------------------------------------


def _piste(aerodrome: str, nom: str) -> dict:
    return next(p for p in pistes._pistes_par_theatre()["syria"] if (p["aerodrome"], p["piste"]) == (aerodrome, nom))


INCIRLIK = ("Incirlik", "05-23")


def _construit(piste=INCIRLIK, sens=1, le_long=600.0, ecart=0.0, helico=False, v=70.0, pente=0.05, avant=60, apres=15,
               navire=False, pente_du_sol=0.0, vitesses=None) -> dict:
    """Un atterrissage posé sur une piste : le toucher à `le_long` mètres du seuil d'entrée et `ecart` à droite de l'axe,
    `avant` relevés d'avant et `apres` d'après, un toutes les 2 s, à `v` m/s (`vitesses(dt)` la remplace), en descente de
    pente `pente` ; `pente_du_sol` : la piste monte après le toucher."""
    p = _piste(*piste)
    u = (sens * math.cos(p["cap"]), sens * -math.sin(p["cap"]))
    droite = (-u[1], u[0])
    x = p["x"] - u[0] * p["longueur"] / 2 + u[0] * le_long + droite[0] * ecart
    y = p["y"] - u[1] * p["longueur"] / 2 + u[1] * le_long + droite[1] * ecart
    releves = {"t": [], "x": [], "y": [], "alt": [], "v": []}
    for k in range(-avant, apres):
        dt = 2 * k + 1
        vitesse = vitesses(dt) if vitesses else v
        releves["t"].append(1000 + dt)
        releves["x"].append(x + u[0] * v * dt)
        releves["y"].append(y + u[1] * v * dt)
        releves["alt"].append(100 + (-pente * v * dt if dt < 0 else pente_du_sol * v * dt))
        releves["v"].append(vitesse)
    return {"objet": "100", "helico": helico, "t": 1000, "dernier": 1000, "lieu": "Essai", "navire": navire,
            "x": x, "y": y, "alt": 100, "releves": releves}


@pytest.mark.parametrize("sens, nom", [(1, "05"), (-1, "23")])
def test_les_deux_sens(sens, nom) -> None:
    r = atterrissages.profil(_construit(sens=sens, ecart=12.0), "syria")
    assert r["piste"] == {"aerodrome": "Incirlik", "nom": nom, "longueur": 2945, "largeur": 65, "seuil": 600}
    assert r["faits"]["ecart"] == 12.0 and all(p[3] == 12.0 for p in r["points"])
    assert (r["portee"], r["apres"]) == (3000, 900)
    assert (r["points"][0][0], r["points"][-1][0]) == (-3000.0, 900.0)
    # 252 km/h ; 20 s avant le toucher, à 1 400 m, la pente de 0,05 donne 70 m, soit 3,5 m/s.
    assert r["faits"]["vitesse"] == 252.0 and r["faits"]["descente"] == 3.5 and r["faits"]["lent"] is None
    assert r["faits"]["reperes"] == [{"d": 2000, "h": 100.0, "v": 252.0}, {"d": 1000, "h": 50.0, "v": 252.0}]
    gauche = atterrissages.profil(_construit(sens=sens, ecart=-12.0), "syria")
    assert gauche["faits"]["ecart"] == -12.0


def test_toucher_avant_le_seuil() -> None:
    r = atterrissages.profil(_construit(le_long=-150.0), "syria")
    assert r["piste"]["seuil"] == -150
    # Au-delà des 300 m ajoutés à chaque bout : hors piste.
    assert atterrissages.profil(_construit(le_long=-320.0), "syria")["piste"] is None
    assert atterrissages.profil(_construit(ecart=53.0), "syria")["piste"] is None
    assert atterrissages.profil(_construit(ecart=52.0), "syria")["piste"] is not None


def test_deux_pistes_paralleles() -> None:
    for aerodrome_nom, bout in ((("Chukurova", "21R-03L"), "03L"), (("Chukurova", "21L-03R"), "03R")):
        piste = _piste(*aerodrome_nom)
        sens = 1 if math.cos(piste["cap"]) > 0 else -1
        r = atterrissages.profil(_construit(piste=aerodrome_nom, sens=sens, ecart=5.0), "syria")
        assert (r["piste"]["nom"], r["faits"]["ecart"]) == (bout, 5.0)


@pytest.mark.parametrize("theatre", ["persiangulf", "Inconnu", None])
def test_sans_table(theatre) -> None:
    r = atterrissages.profil(_construit(helico=True, v=30.0), theatre)
    assert r["piste"] is None and r["faits"]["ecart"] is None and all(p[3] is None for p in r["points"])
    assert (r["portee"], r["apres"], r["points"][-1][0]) == (1000, 60, 60.0)
    assert r["faits"]["reperes"] == [{"d": 500, "h": 25.0, "v": 108.0}]


def test_navire_sans_piste() -> None:
    r = atterrissages.profil(_construit(navire=True), "syria")
    assert r["piste"] is None and r["navire"] is True and r["faits"]["ecart"] is None


def test_vol_qui_commence_pres() -> None:
    # Trois relevés d'avant, le premier à 350 m : ni repère, ni 20 s.
    r = atterrissages.profil(_construit(avant=3, apres=3), "syria")
    assert r["points"][0][0] == -350.0
    assert r["faits"]["reperes"] == [] and r["faits"]["descente"] is None
    # Un hélicoptère qui n'est jamais monté à 10 m : pas de descente.
    assert atterrissages.profil(_construit(helico=True, v=2.0, avant=20), "syria")["faits"]["descente"] is None


def test_tombe_du_ciel() -> None:
    """Aucun relevé après le toucher : la vitesse est celle du dernier."""
    r = atterrissages.profil(_construit(apres=0, vitesses=lambda dt: 70.0 - dt / 10), "syria")
    assert r["faits"]["vitesse"] == round(70.1 * 3.6, 1)
    assert r["points"][-1][:2] == [0.0, 0.0]


def test_lent_trois_cas() -> None:
    # 20 km/h = 5,56 m/s. Posé vite : 0.
    assert atterrissages.profil(_construit(helico=True, v=10.0), "syria")["faits"]["lent"] == 0.0
    # La vitesse passe sous 20 km/h entre les relevés à −7 s (7 m/s) et −5 s (4 m/s).
    r = atterrissages.profil(_construit(helico=True, v=10.0, vitesses=lambda dt: 7.0 if dt <= -7 else 4.0), "syria")
    attendu = 7 - 2 * (7.0 * 3.6 - 20) / (7.0 * 3.6 - 4.0 * 3.6)
    assert r["faits"]["lent"] == round(attendu, 1)
    # Lent d'un bout à l'autre des relevés : le passage n'est pas connu.
    assert atterrissages.profil(_construit(helico=True, v=3.0), "syria")["faits"]["lent"] is None


def test_piste_en_pente() -> None:
    """La piste monte : après le dernier toucher, la hauteur reste 0."""
    r = atterrissages.profil(_construit(pente_du_sol=0.01), "syria")
    assert all(p[1] == 0 for p in r["points"] if p[0] >= 0)
    # Entre deux touchers d'un rebond, la hauteur se lit.
    rebond = _construit(pente_du_sol=0.01) | {"dernier": 1006}
    assert any(p[1] > 0 for p in atterrissages.profil(rebond, "syria")["points"] if p[0] > 0)


# --- La route -------------------------------------------------------------------------


def _appel(db, session_id, flight_id) -> dict:
    return asyncio.run(api.get_flight_atterrissages(session_id=session_id, flight_id=flight_id, user={}, db=db))


def _fiche(db, session_id, flight_id) -> dict:
    return asyncio.run(api.get_flight(session_id=session_id, flight_id=flight_id, user={"id": "1"}, db=db))


def _seance(banc):
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_pistes.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    session = next(s for s in db.lignes[DebriefSession] if s.id == recu.session_id)
    vols = {f.object_id: f for f in db.lignes[DebriefFlight] if f.session_id == recu.session_id}
    return db, session, vols


def test_route(banc) -> None:
    db, session, vols = _seance(banc)
    assert session.pistes["atterrissages_par_objet"] == {JOUEUR: 1}
    corps = _appel(db, session.id, vols[JOUEUR].id)
    assert list(corps) == ["atterrissages"]
    [a] = corps["atterrissages"]
    assert list(a) == ["t", "lieu", "helico", "navire", "piste", "portee", "apres", "points", "faits"]
    assert (a["piste"]["nom"], a["piste"]["seuil"], len(a["points"])) == ("03L", 181, 21)
    assert _appel(db, session.id, vols[AUTRE].id) == {"atterrissages": []}
    assert _fiche(db, session.id, vols[JOUEUR].id)["atterrissages"] == 1
    assert _fiche(db, session.id, vols[AUTRE].id)["atterrissages"] == 0


def test_route_404(banc) -> None:
    db, session, vols = _seance(banc)
    for session_id, flight_id in ((uuid.uuid4(), vols[JOUEUR].id), (session.id, uuid.uuid4())):
        with pytest.raises(HTTPException) as refus:
            _appel(db, session_id, flight_id)
        assert refus.value.status_code == 404
    vols[JOUEUR].session_id = uuid.uuid4()          # un vol d'une autre séance
    with pytest.raises(HTTPException) as refus:
        _appel(db, session.id, vols[JOUEUR].id)
    assert refus.value.status_code == 404


def test_route_liste_vide(banc, caplog) -> None:
    db, session, vols = _seance(banc)
    vol = vols[JOUEUR]
    chemin = banc / str(session.id) / "pistes.json.gz"
    objet, vol.object_id = vol.object_id, None
    assert _appel(db, session.id, vol.id) == {"atterrissages": []}
    assert _fiche(db, session.id, vol.id)["atterrissages"] == 0
    vol.object_id = objet
    resume, session.pistes = session.pistes, None
    assert _appel(db, session.id, vol.id) == {"atterrissages": []}
    assert _fiche(db, session.id, vol.id)["atterrissages"] == 0
    # Un résumé d'avant le lot, sans la clé.
    session.pistes = {k: v for k, v in resume.items() if k != "atterrissages_par_objet"}
    assert _fiche(db, session.id, vol.id)["atterrissages"] == 0
    session.pistes = resume
    chemin.write_bytes(b"pas du gzip")
    with caplog.at_level(logging.WARNING, logger=api.logger.name):
        assert _appel(db, session.id, vol.id) == {"atterrissages": []}
    assert any(str(session.id)[:8] in r.getMessage() for r in caplog.records)
    chemin.unlink()
    assert _appel(db, session.id, vol.id) == {"atterrissages": []}
