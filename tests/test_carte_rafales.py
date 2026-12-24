"""Lot « La carte d'opérations : les rafales de canon », hors ligne -- ni base, ni réseau, ni navigateur : la clé
`rafales` de `GET /sessions/{id}/carte` sur des entrées synthétiques (doubles de `test_debrief_carte.py`), puis
l'accord de `carte.pressions_canon` avec la règle de référence du moteur (`engine._pressions_canon`) sur les journaux de
`tests/fixtures/rrlog/`."""
from __future__ import annotations

import asyncio
import dataclasses
import gzip
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.debrief import api, carte, debriefer, engine, rrlog
from app.debrief_models import DebriefUpload
from test_debrief_carte import ENTETE, XY, _FauxDb, _e, _monde, _session, _vol

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rrlog"


def _ev(t, type_, ioid="900", *, toid=None, ttype=None, weapon=None, ici="a", la=None, lie=None,
        itype="ZSU-23-4 Shilka", icoal="1"):
    """Un évènement : `ici` / `la` nomment les positions du tireur et de la cible (`XY`), `lie` un `hit` chaîné."""
    e = _e(t, type_, ioid, itype=itype, icoal=icoal, ttype=ttype, weapon=weapon, toid=toid)
    if ici:
        e.initiator_x, e.initiator_y = XY[ici]
    if la:
        e.target_x, e.target_y = XY[la]
    e.linked_event_id_by_upload = {} if lie is None else {"u": lie}
    return e


def _rafale(t, fin, ioid="900", *, weapon="2A7", **cible):
    return [_ev(t, "start shooting", ioid, weapon=weapon, **cible),
            _ev(fin, "end shooting", ioid, weapon=weapon, ici=cible.get("ici", "a"))]


def _carte(evenements, vols=()):
    """La carte d'un monde de Germany : un décollage de Francfort donne le théâtre."""
    depart = _e(1.0, "takeoff", "1", itype="Mi-24P", place="Frankfurt")
    return carte.construire_carte(ENTETE, list(vols), [depart, *evenements], [], {})


def _lonlat(nom):
    lon, lat = carte.dcs_vers_lonlat("germanycw", *XY[nom])
    return round(lon, 6), round(lat, 6)


CIBLE = {"toid": "100", "ttype": "Mi-24P", "la": "b"}


def test_ia_manquee() -> None:
    vols = [_vol(1, "100", nom="CHARLIE-33 | Wren")]
    r = _carte(_rafale(100.4, 102.6, **CIBLE), vols)
    assert len(r["rafales"]) == 1
    g = r["rafales"][0]
    assert set(g) == {"vol", "tireur_type", "tireur_cle", "tireur_camp", "tirs"}
    assert g["vol"] is None and g["tireur_cle"] == "ZSU-23-4 Shilka" and g["tireur_camp"] == "red"
    (lon, lat), (c_lon, c_lat) = _lonlat("a"), _lonlat("b")
    assert g["tirs"] == [{"t": 100, "fin": 103, "lon": lon, "lat": lat, "cible": "Mi-24P", "cible_vol": "F1",
                          "cible_lon": c_lon, "cible_lat": c_lat, "touche": False}]
    assert set(r["vols"]) == {"F1"}                       # le vol de la cible entre dans les vols cités
    # Le vol du tireur aussi : un pilote qui tire et manque n'a ni cible ni trait.
    pilote = _carte(_rafale(100.0, 101.0, "100", itype="Mi-24P", icoal="2"), vols)
    assert pilote["rafales"][0]["vol"] == "F1" and set(pilote["vols"]) == {"F1"}


def test_ia_au_but_et_le_missile_ne_compte_pas() -> None:
    tir = _rafale(100.0, 102.0, **CIBLE)
    missile = [_ev(99.0, "shot", weapon="9M311", **CIBLE), _ev(103.0, "hit", weapon="9M311", **CIBLE)]
    assert _carte([*tir, *missile])["rafales"][0]["tirs"][0]["touche"] is False
    obus = _ev(104.0, "hit", weapon="2A7_23_HE", **CIBLE)
    assert _carte([*tir, *missile, obus])["rafales"][0]["tirs"][0]["touche"] is True
    # Un coup sans arme (le debrief.log) compte aussi ; un coup sur un autre objet, ou hors fenêtre, ne compte pas.
    assert _carte([*tir, _ev(101.0, "hit", **CIBLE)])["rafales"][0]["tirs"][0]["touche"] is True
    autre = _ev(101.0, "hit", toid="555", ttype="T-72B", weapon="2A7_23_HE", la="c")
    tard = _ev(106.5, "hit", weapon="2A7_23_HE", **CIBLE)
    assert _carte([*tir, autre, tard])["rafales"][0]["tirs"][0]["touche"] is False


def test_pilote_au_but_et_pilote_manque() -> None:
    vols = [_vol(1, "100", nom="CHARLIE-33 | Wren")]
    tir = _rafale(100.0, 101.0, "100", weapon="GSh", itype="Mi-24P", icoal="2")
    coup = {"toid": "700", "ttype": "T-72B", "la": "c", "itype": "Mi-24P", "icoal": "2"}
    manque = _carte([*tir, _ev(102.0, "hit", "100", weapon="S-8", **coup),       # une roquette : elle porte une arme
                     _ev(102.5, "hit", "100", lie="7", **coup)], vols)             # un coup lié à un tir
    t = manque["rafales"][0]["tirs"][0]
    assert t["touche"] is False and t["cible"] is None and t["cible_vol"] is None
    assert t["cible_lon"] is None and t["cible_lat"] is None
    au_but = _carte([*tir, _ev(102.0, "hit", "100", **coup)], vols)["rafales"][0]["tirs"][0]
    c_lon, c_lat = _lonlat("c")
    assert au_but["touche"] is True and au_but["cible"] == "T-72B" and au_but["cible_vol"] is None
    assert (au_but["cible_lon"], au_but["cible_lat"]) == (c_lon, c_lat)
    # La cible est celle du premier coup qui a une position.
    sans = _ev(101.5, "hit", "100", toid="701", ttype="BMP-2", itype="Mi-24P")
    t = _carte([*tir, sans, _ev(102.0, "hit", "100", **coup)], vols)["rafales"][0]["tirs"][0]
    assert t["touche"] is True and t["cible"] == "T-72B"


def test_canon_double_debut_sans_fin_et_deux_fenetres() -> None:
    double = [_ev(100.0, "start shooting", weapon="2A14", **CIBLE), _ev(100.05, "start shooting", weapon="2A14", **CIBLE),
              _ev(101.0, "end shooting", weapon="2A14"), _ev(102.0, "end shooting", weapon="2A14")]
    tirs = _carte(double)["rafales"][0]["tirs"]
    assert [(x["t"], x["fin"]) for x in tirs] == [(100, 102)]
    # Un début que ne suit aucune fin finit à son début ; une fin sans début ne compte pas.
    seul = _carte([_ev(50.0, "end shooting"), _ev(100.0, "start shooting", weapon="2A14")])["rafales"][0]["tirs"]
    assert [(x["t"], x["fin"]) for x in seul] == [(100, 100)]
    assert _carte([_ev(50.0, "end shooting")])["rafales"] == []
    # Un coup dans deux fenêtres va à la rafale commencée le plus tard.
    deux = [*_rafale(100.0, 101.0, **CIBLE), *_rafale(103.0, 104.0, **CIBLE), _ev(104.0, "hit", **CIBLE)]
    assert [x["touche"] for x in _carte(deux)["rafales"][0]["tirs"]] == [False, True]


def test_un_tireur_une_entree_objet_sans_type_et_sans_theatre() -> None:
    sol = {"toid": "800", "ttype": None, "la": "c"}
    evenements = [*_rafale(200.0, 201.0, "902", itype=None, **sol), *_rafale(100.0, 101.0, "901", **CIBLE),
                  *_rafale(300.0, 301.0, "901", **CIBLE)]
    r = _carte(evenements)["rafales"]
    assert [len(g["tirs"]) for g in r] == [2, 1]                       # dans l'ordre de la première rafale
    assert r[1]["tireur_cle"] is None and r[1]["tireur_type"] == "Inconnu"
    t = r[1]["tirs"][0]
    assert t["cible"] is None and t["cible_vol"] is None and (t["cible_lon"], t["cible_lat"]) == _lonlat("c")
    # Sans théâtre : la clé est là, vide.
    assert carte.construire_carte(ENTETE, [], evenements, [], {})["rafales"] == []


def test_route_sans_requete_de_plus() -> None:
    class Db(_FauxDb):
        async def execute(self, requete):
            if "FROM debrief_event" in str(requete):
                self.types.append([v for k, v in requete.compile().params.items() if k.startswith("type")])
            return await super().execute(requete)

    vols, evenements, cimetiere = _monde()
    session = _session()

    def lire(evs):
        db = Db(session, vols, evs, cimetiere)
        db.types = []
        return db, asyncio.run(api.get_session_carte(session_id=session.id, user={}, db=db))

    sans = [e for e in evenements if e.type != "start shooting"]
    db_sans, r_sans = lire(sans)
    tir = [*_rafale(20.0, 21.0, "100", itype="Mi-24P", icoal="2"), *_rafale(30.0, 31.0, **CIBLE)]
    db_avec, r_avec = lire([*sans, *tir])
    assert db_avec.requetes == db_sans.requetes
    assert len(db_avec.types) == 1                                     # une seule requête d'évènements
    assert {"start shooting", "end shooting"} <= set(db_avec.types[0][0])
    assert r_sans["rafales"] == [] and len(r_avec["rafales"]) == 2
    # Aucune autre clé ne change, hors les vols cités.
    for cle in set(r_sans) - {"rafales", "vols"}:
        assert r_avec[cle] == r_sans[cle], cle


def _journal(chemin: Path, tmp_path: Path) -> list:
    """Les évènements fusionnés d'un journal de `fixtures/rrlog/` (`.rrlog` ou `debrief.log`, compressés)."""
    if ".rrlog" in chemin.name:
        lu = rrlog.lire(chemin)
    else:
        clair = tmp_path / chemin.stem
        clair.write_bytes(gzip.decompress(chemin.read_bytes()))
        lu = debriefer.parse_debrief_log(clair)
    depot = DebriefUpload(id=chemin.name, sha256=chemin.name, kind="debrief", filename=chemin.name)
    return engine._merge_events([(depot, lu)])


def _resume(pressions, sans_cible_seulement=False):
    return [(r["debut"], r["fin"],
             None if sans_cible_seulement and r.get("vise") is not None else sorted(id(h) for h in r["impacts"]))
            for r in pressions]


def test_accord_avec_le_moteur(tmp_path) -> None:
    assert carte._RAFALE_FENETRE_S == engine._CANON_FENETRE_S and carte._RAFALE_DOUBLE_S == engine._CANON_DOUBLE_S
    tireurs = rafales = coups_de_pilote = coups = 0
    for chemin in sorted(FIXTURES.glob("*.gz")):
        par_tireur = defaultdict(list)
        for e in _journal(chemin, tmp_path):
            par_tireur[e.initiator_object_id].append(e)
        for oid, siens in par_tireur.items():
            reference = engine._pressions_canon(siens)
            if not reference:
                continue
            nos = carte.pressions_canon(siens)
            tireurs += 1
            rafales += len(nos)
            # Débuts et fins, et les coups au but des rafales sans cible.
            assert [(r["debut"], r["fin"]) for r in nos] == [(r["debut"], r["fin"]) for r in reference], (chemin.name, oid)
            for mien, sien in zip(nos, reference):
                if mien["vise"] is None:
                    assert sorted(id(h) for h in mien["impacts"]) == sorted(id(h) for h in sien["impacts"]), (chemin.name, oid)
                    coups_de_pilote += len(mien["impacts"])
            # Les mêmes tireurs, cibles ôtées des débuts : la règle « sans cible » est celle du moteur sur chacun d'eux.
            nus = [dataclasses.replace(e, target_object_id=None) if e.type == "start shooting" else e for e in siens]
            assert _resume(carte.pressions_canon(nus)) == _resume(engine._pressions_canon(nus)), (chemin.name, oid)
            coups += sum(len(r["impacts"]) for r in engine._pressions_canon(nus))
    # La comparaison porte sur quelque chose.
    assert tireurs >= 20 and rafales >= 150 and coups_de_pilote >= 1 and coups >= 10
