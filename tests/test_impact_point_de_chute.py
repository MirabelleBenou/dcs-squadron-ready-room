"""Lot « L'impact reste où l'arme est tombée » (`rr-v2.0.0+1`) -- le point d'impact est toujours celui de l'arme ; ce qu'elle a
touché va à part, dans `coups`.

Hors ligne, sur des `.rrlog` v6 SYNTHÉTIQUES construits ici (noms inventés, aucune donnée de production) ; six tests :

1. `test_balise_ne_deplace_pas` -- (a) un `hit` sur une balise de piste ne déplace pas l'impact : la piste vient du point de
   l'arme ; plusieurs bombes qui cassent la même balise ne s'empilent plus sur elle.
2. `test_vehicule_ne_deplace_pas` -- (b) un `hit` sur un véhicule non plus.
3. `test_coups` -- (c) `coups` : un par objet (le premier coup), `d` juste, `detruit` par `S_EVENT_DEAD` et par
   `S_EVENT_UNIT_LOST`, faux sinon ; le genre de chaque cas du tableau du cadrage ; le tri.
4. `test_format_3` -- (d) le format 3 relu à l'identique ; un format 2 relu avec `coups` vide ; `fusionner` : un objet mort dans
   une autre partie est détruit.
5. `test_route_carte_coups` -- (e) `/carte` : `coups` avec `lon` / `lat`, le camp (le décor : neutre), plus de `cible`.
6. `test_empreinte_change` -- (f) l'empreinte du moteur n'est plus celle de la base du lot : `pistes.py` en fait partie.
"""
from __future__ import annotations

import asyncio
import gzip
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api, carte, engine, pistes, revision
from test_debrief_carte import _FauxDb, _monde, _session
from test_impacts import _e, _ecrire, _journal, _l, _o_arme, _p
from test_piste_impacts import CENTRE, PISTE_ABU, _entete

# Un impact à 40 m du centre de la piste d'Abu al-Duhur (27-09, 2 660 m sur 60 m, cap est-ouest) : sur la piste.
SUR_PISTE = (76049, 111384)


def _arme_au_sol(oid, xy, t0=20.0):
    """Deux `P` d'une bombe qui finit au sol (agl 3 m) en `xy` : l'impact est `mesure`, à ce point."""
    return [_p(t0, oid, xy[0] - 5, xy[1], 50, 40), _p(t0 + 1, oid, xy[0], xy[1], 3, 3)]


def _texte() -> str:
    """Le tireur 100 lâche 401 et 402 sur la piste, chacune à 40 m de la balise 500 qu'elles cassent ensemble (402 détruit aussi
    le véhicule 600) ; 403 tombe hors piste et touche, à son bord, un hangar (510), une clôture (520, `decor`), un T-72 (600) et un
    objet sans `O` (999) ; le hangar 510 est détruit (`S_EVENT_UNIT_LOST`), le véhicule 600 (`S_EVENT_DEAD`)."""
    objets = [
        _l("O", 1.0, 100, "SLOT-A", "avion", "F-4E-45MC", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _l("O", 1.0, 500, "", "decor", "RUNWAY_OMNI_WHITE", "", 1, 1, "", ""),     # une balise de piste (au centre de la piste)
        _l("O", 1.0, 510, "", "decor", "HANGAR_A", "", 1, 1, "", ""),              # une installation aéroportuaire
        _l("O", 1.0, 511, "", "decor", "BUILDING_HOUSE_2", "", 1, 1, "", ""),     # un bâtiment
        _l("O", 1.0, 520, "", "decor", "Fence", "", 1, 1, "", ""),                 # un autre décor : seulement compté
        _l("O", 1.0, 600, "", "sol", "T-72B", "Unite-C", 1, 1, "Groupe-C", ""),   # une unité
        _o_arme(401, "Mk-82", "3"), _o_arme(402, "Mk-82", "3"), _o_arme(403, "Mk-82", "3"), _o_arme(404, "Mk-82", "3"),
    ]
    hors_piste = (SUR_PISTE[0] + 500, SUR_PISTE[1])
    trajets = (_arme_au_sol(401, SUR_PISTE, 20.0) + _arme_au_sol(402, SUR_PISTE, 30.0) + _arme_au_sol(403, hors_piste, 40.0)
               + _arme_au_sol(404, hors_piste, 50.0)
               + [_p(10.0, 100, 0, 0, 3000, 2900), _p(400.0, 100, 9000, 9000, 3000, 2900), _p(10.0, 600, 76100, 111400, 10, 0)])
    evenements = [_e(19.0 + 10 * k, "S_EVENT_SHOT", 100, arme_id=oid, arme="Mk-82") for k, oid in enumerate((401, 402, 403, 404))]
    c = (int(CENTRE[0]), int(CENTRE[1]), 5)
    evenements += [
        # 401 : la balise, deux fois (un seul coup compte, le premier).
        _e(21.5, "S_EVENT_HIT", 100, 500, 401, "Mk-82", pos_cible=c),
        _e(21.2, "S_EVENT_HIT", 100, 500, 401, "Mk-82", pos_cible=c),
        # 402 : la balise, et le véhicule (à 60 m, 80 m de son point).
        _e(31.1, "S_EVENT_HIT", 100, 500, 402, "Mk-82", pos_cible=c),
        _e(31.3, "S_EVENT_HIT", 100, 600, 402, "Mk-82", pos_cible=(76100, 111400, 10)),
        # 403 : un hangar, une maison, une clôture, un T-72 déjà nommé ailleurs, un objet sans `O` ; l'ordre du fichier n'est pas celui du temps.
        _e(42.0, "S_EVENT_HIT", 100, 520, 403, "Mk-82", pos_cible=(hors_piste[0] + 3, hors_piste[1], 0)),
        _e(41.2, "S_EVENT_HIT", 100, 510, 403, "Mk-82", pos_cible=(hors_piste[0] + 30, hors_piste[1], 0)),
        _e(41.4, "S_EVENT_HIT", 100, 511, 403, "Mk-82", pos_cible=(hors_piste[0], hors_piste[1] + 10, 0)),
        _e(41.6, "S_EVENT_HIT", 100, 999, 403, "Mk-82", pos_cible=(hors_piste[0], hors_piste[1] - 10, 0)),
        # 404 : un coup sans position (ignoré), puis le véhicule.
        _e(51.0, "S_EVENT_HIT", 100, 600, 404, "Mk-82"),
        _e(51.5, "S_EVENT_HIT", 100, 600, 404, "Mk-82", pos_cible=(76100, 111400, 10)),
        # Les morts : le véhicule (`S_EVENT_DEAD`, bien après), le hangar (`S_EVENT_UNIT_LOST`) ; la maison seulement touchée.
        _e(300.0, "S_EVENT_DEAD", 600),
        _e(43.0, "S_EVENT_UNIT_LOST", 510),
    ]
    return _journal(*objets, *trajets, *evenements, entete=_entete("Syria"))


def _par_arme(impacts):
    return {i["arme_id"]: i for i in impacts}


# =============================================================================
# 1 et 2. Le point reste celui de l'arme
# =============================================================================


def test_balise_ne_deplace_pas(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    vus = _par_arme(p.impacts)
    # (a) 401 et 402 cassent la même balise, posée au centre de la piste : ni l'une ni l'autre n'y est posée.
    for oid in ("401", "402"):
        i = vus[oid]
        assert (i["x"], i["y"], i["etat"]) == (SUR_PISTE[0], SUR_PISTE[1], "mesure")
        assert i["piste"] == PISTE_ABU
        assert [k["objet"] for k in i["coups"]][0] == "500"
    assert (vus["401"]["x"], vus["401"]["y"]) != (int(CENTRE[0]), int(CENTRE[1]))
    # 403 tombe hors piste ; son hit sur une installation à 30 m n'y change rien.
    assert vus["403"]["piste"] is None and (vus["403"]["x"], vus["403"]["y"]) == (SUR_PISTE[0] + 500, SUR_PISTE[1])
    # L'impact porte l'heure de l'arme, pas celle d'un coup au but ; plus d'état `touche`, plus de `cible`.
    assert vus["401"]["t"] == 21.0
    assert {i["etat"] for i in p.impacts} <= set(pistes.ETATS_IMPACT) and "touche" not in pistes.ETATS_IMPACT
    assert all("cible" not in i and "cible_coalition" not in i for i in p.impacts)
    # La piste se compte depuis le point de l'arme : deux impacts sur la piste du tireur 100.
    assert pistes.resume(p, 1)["impacts_piste_par_tireur"] == {"100": [{**PISTE_ABU, "n": 2, "t": 21.0}]}
    assert pistes.resume(p, 1)["impacts_par_tireur"] == {"100": 4}


def test_vehicule_ne_deplace_pas(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    i = _par_arme(p.impacts)["404"]
    # (b) 404 touche le véhicule en (76100, 111400) ; son impact reste à sa chute.
    assert (i["x"], i["y"], i["etat"]) == (SUR_PISTE[0] + 500, SUR_PISTE[1], "mesure")
    assert [(k["objet"], k["genre"], k["x"], k["y"], k["t"]) for k in i["coups"]] == [("600", "unite", 76100, 111400, 51.5)]


# =============================================================================
# 3. Les coups
# =============================================================================


def test_coups(tmp_path) -> None:
    vus = _par_arme(pistes.extraire(_ecrire(tmp_path, _texte())).impacts)
    # (c) 401 : un seul coup, le premier (t = 21,2), la balise, à 40 m de l'impact ; pas détruite.
    assert vus["401"]["coups"] == [{"objet": "500", "genre": "balise", "type": "RUNWAY_OMNI_WHITE", "coalition": "1",
                                    "x": int(CENTRE[0]), "y": int(CENTRE[1]), "t": 21.2,
                                    "d": round(math.hypot(SUR_PISTE[0] - int(CENTRE[0]), SUR_PISTE[1] - int(CENTRE[1]))), "detruit": False}]
    # 402 : la balise (t 31,1) puis le véhicule (t 31,3), détruit par un `S_EVENT_DEAD` tardif ; l'unité garde son type et son camp.
    c402 = vus["402"]["coups"]
    assert [(k["objet"], k["genre"], k["type"], k["coalition"], k["detruit"]) for k in c402] == [
        ("500", "balise", "RUNWAY_OMNI_WHITE", "1", False), ("600", "unite", "T-72B", "1", True)]
    assert c402[1]["d"] == round(math.hypot(76100 - SUR_PISTE[0], 111400 - SUR_PISTE[1]))
    # 403 : trié par `t` (l'ordre du fichier est autre) ; les cinq genres du tableau, sauf `unite` ; le hangar est détruit
    # (`S_EVENT_UNIT_LOST`), la maison seulement touchée, la clôture et l'objet sans `O` sont du `decor`.
    c403 = vus["403"]["coups"]
    assert [(k["objet"], k["genre"], k["detruit"], k["d"]) for k in c403] == [
        ("510", "installation", True, 30), ("511", "batiment", False, 10), ("999", "decor", False, 10), ("520", "decor", False, 3)]
    assert [k["t"] for k in c403] == [41.2, 41.4, 41.6, 42.0]
    assert c403[2]["type"] is None and c403[2]["coalition"] is None            # un objet sans `O`
    # 404 : le coup sans position est ignoré ; un objet touché par deux armes est détruit pour chacune (la mort est de la séance).
    assert vus["404"]["coups"][0]["detruit"] is True
    assert {k["genre"] for i in vus.values() for k in i["coups"]} == set(pistes.GENRES_COUP)
    # Un genre : la fonction pure.
    assert pistes.genre_de(None) == "decor"
    assert pistes.genre_de(["O", "1", "9", "", "avion", "F-4E"]) == "unite"
    assert pistes.genre_de(["O", "1", "9", "", "statique", "T-72B"]) == "unite"
    assert pistes.genre_de(["O", "1", "9", "", "decor", "RUNWAY_OMNI_RED"]) == "balise"
    assert pistes.genre_de(["O", "1", "9", "", "decor", "AIRFIELD_TOWER"]) == "installation"
    assert pistes.genre_de(["O", "1", "9", "", "decor", "WAREHOUSE_BUILDING"]) == "batiment"
    assert pistes.genre_de(["O", "1", "9", "", "decor", "Arbre"]) == "decor" and pistes.genre_de(["O", "1", "9", "", "decor"]) == "decor"


# =============================================================================
# 4. Le fichier, format 3
# =============================================================================


def test_format_3(tmp_path) -> None:
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    assert pistes.FORMAT == 4 and "coups" in p.impacts[0]      # lot « Le profil d'atterrissage »
    chemin = tmp_path / "pistes.json.gz"
    pistes.ecrire(p, chemin)
    brut = json.loads(gzip.decompress(chemin.read_bytes()))
    assert brut["format"] == 4 and brut["impacts"] == p.impacts
    # (d) relu à l'identique, `coups` compris.
    assert pistes.lire_fichier(chemin).impacts == p.impacts
    # Un format 2 (sans `coups`, un ancien `cible`) se relit avec `coups` vide.
    brut["format"] = 2
    for i in brut["impacts"]:
        del i["coups"]
    ancien = tmp_path / "ancien.json.gz"
    ancien.write_bytes(gzip.compress(json.dumps(brut).encode("utf-8")))
    lu = pistes.lire_fichier(ancien)
    assert len(lu.impacts) == len(p.impacts) and all(i["coups"] == [] for i in lu.impacts)
    assert [(i["arme_id"], i["x"], i["y"], i["piste"]) for i in lu.impacts] == [(i["arme_id"], i["x"], i["y"], i["piste"]) for i in p.impacts]
    # `resume` : sa forme est celle d'avant (le journal du vol et le bilan le lisent), le format en plus à 4.
    r = pistes.resume(p, 5)
    assert set(r) == {"format", "objets", "morceaux", "points", "par_categorie", "t_min", "t_max", "x_min", "x_max", "y_min", "y_max",
                      "octets", "impacts_par_tireur", "impacts_piste_par_tireur", "atterrissages_par_objet"} and r["format"] == 4
    # `fusionner` : un objet mort dans une AUTRE partie de la séance est détruit.
    a = pistes.Pistes(impacts=[{"t": 5.0, "arme_id": "1", "arme": "X", "tireur_id": "1", "x": 1, "y": 2, "etat": "mesure", "piste": None,
                                "coups": [{"objet": "7", "genre": "unite", "type": "T", "coalition": "1", "x": 1, "y": 2, "t": 5.0, "d": 0, "detruit": False}]}])
    b = pistes.Pistes(morts={"7"})
    f = pistes.fusionner([a, b])
    assert f.impacts[0]["coups"][0]["detruit"] is True and a.impacts[0]["coups"][0]["detruit"] is False and f.morts == {"7"}


# =============================================================================
# 4 bis. Le coup au but (addendum 1) : `but`
# =============================================================================


def _coup_d(genre, d):
    return {"objet": "9", "genre": genre, "type": None, "coalition": None, "x": 0, "y": 0, "t": 1.0, "d": d, "detruit": False}


def test_but(tmp_path) -> None:
    assert pistes.IMPACT_DIRECT_M == 15.0
    # Sur une piste : vrai, sans aucun coup ; hors piste et sans coup : faux.
    assert pistes.a_but({"piste": PISTE_ABU, "coups": []}) is True and pistes.a_but({"piste": None, "coups": []}) is False
    # Un bâtiment à 15 m : vrai ; à 16 m : faux ; une unité et une installation à 15 m : vrai.
    assert pistes.a_but({"piste": None, "coups": [_coup_d("batiment", 15)]}) is True
    assert pistes.a_but({"piste": None, "coups": [_coup_d("batiment", 16)]}) is False
    assert pistes.a_but({"piste": None, "coups": [_coup_d("unite", 3)]}) is True
    assert pistes.a_but({"piste": None, "coups": [_coup_d("installation", 15)]}) is True
    # Le décor à 2 m : faux ; une balise à 2 m, hors piste : faux (une loupiote).
    assert pistes.a_but({"piste": None, "coups": [_coup_d("decor", 2)]}) is False
    assert pistes.a_but({"piste": None, "coups": [_coup_d("balise", 2)]}) is False
    # De bout en bout : 401 et 402 sur la piste ; 403 (une maison à 10 m) ; 404 (véhicule à 500 m) : non.
    vus = _par_arme(pistes.extraire(_ecrire(tmp_path, _texte())).impacts)
    assert [vus[k]["but"] for k in ("401", "402", "403", "404")] == [True, True, True, False]
    # Le fichier : un format 3 sans `but` se relit à `False`.
    p = pistes.extraire(_ecrire(tmp_path, _texte()))
    chemin = tmp_path / "b.json.gz"
    pistes.ecrire(p, chemin)
    assert pistes.lire_fichier(chemin).impacts == p.impacts
    brut = json.loads(gzip.decompress(chemin.read_bytes()))
    for i in brut["impacts"]:
        del i["but"]
    chemin.write_bytes(gzip.compress(json.dumps(brut).encode("utf-8")))
    assert [i["but"] for i in pistes.lire_fichier(chemin).impacts] == [False] * len(p.impacts)


# =============================================================================
# 5. La route /carte
# =============================================================================


def test_route_carte_coups(monkeypatch, tmp_path) -> None:
    # (e) un impact du fichier, deux coups : une balise (décor, neutre) et un T-72 (une unité, son camp).
    morceau = {"t": [1.0], "x": [1], "y": [2], "alt": [3]}
    objets = [{"id": "100", "categorie": "avion", "type": "Mi-24P", "coalition": "2", "morceaux": [morceau]}]
    xy = (-444000, -853500)
    coups = [
        {"objet": "5", "genre": "balise", "type": "RUNWAY_OMNI_WHITE", "coalition": "2", "x": -444030, "y": -853500, "t": 99.6, "d": 30, "detruit": True},
        {"objet": "6", "genre": "unite", "type": "T-72B", "coalition": "1", "x": -444000, "y": -853560, "t": 100.2, "d": 60, "detruit": False},
        {"objet": "7", "genre": "decor", "type": None, "coalition": None, "x": -444000, "y": -853500, "t": 100.2, "d": 0, "detruit": False},
    ]
    impact = {"t": 100.4, "arme_id": "5", "arme": "Mk-82", "tireur_id": "100", "x": xy[0], "y": xy[1], "etat": "mesure", "piste": None, "coups": coups}
    chemin = tmp_path / "pistes.json.gz"
    pistes.ecrire(pistes.Pistes(sources=["s"], objets=objets, impacts=[impact]), chemin)
    monkeypatch.setattr(engine, "_chemin_pistes", lambda session_id: chemin)
    vols, evenements, cimetiere = _monde()
    session = _session()
    session.jeu = {"theatre": "GermanyCW"}
    session.pistes = {"impacts_par_tireur": {"100": 1}}
    db = _FauxDb(session, vols, evenements, cimetiere, [(7, "Wren-nom", "wren")])
    r = asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=db))
    (i,) = r["impacts"]
    assert "cible" not in i and "cible_camp" not in i and "coups" in i and i["etat"] == "mesure"
    assert i["but"] is False                                  # (impact sans `but` au fichier : faux ; la route le porte tel quel)
    assert all(set(k) == {"objet", "genre", "cle", "nom", "camp", "lon", "lat", "t", "d", "detruit"} for k in i["coups"])
    balise, unite, decor = i["coups"]
    lon, lat = carte.dcs_vers_lonlat("germanycw", -444030, -853500)
    assert (balise["lon"], balise["lat"]) == (round(lon, 6), round(lat, 6))
    assert (balise["genre"], balise["cle"], balise["camp"], balise["t"], balise["d"], balise["detruit"]) == ("balise", "RUNWAY_OMNI_WHITE", "neutral", 100, 30, True)
    assert (unite["genre"], unite["cle"], unite["nom"], unite["camp"], unite["t"], unite["d"], unite["detruit"]) == (
        "unite", "T-72B", carte._nom_affichage("T-72B"), "red", 100, 60, False)
    assert (decor["genre"], decor["cle"], decor["nom"], decor["camp"]) == ("decor", None, None, "neutral")
    # La construction pure : un impact sans `coups` (ancien fichier) rend `[]`.
    assert carte.construire_impacts("germanycw", [{k: v for k, v in impact.items() if k != "coups"}], {}, {})[0]["coups"] == []
    assert carte.construire_impacts("germanycw", [{**impact, "but": True}], {}, {})[0]["but"] is True


# =============================================================================
# 6. L'empreinte du moteur
# =============================================================================


def test_empreinte_change() -> None:
    # (f) `pistes.py` est dans l'empreinte (les séances se recalculent) ; la valeur de la base du lot (`RR-V2.0.0`) n'est plus celle-ci.
    assert "pistes.py" in revision._MODULES
    assert revision.ENGINE_REVISION != "281963aa5110"          # l'empreinte de `RR-V2.0.0`
