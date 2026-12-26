"""Lot « Le moteur des pistes et des positions » (`rr-v1.2.0+3`) -- les pistes d'un `.rrlog`
(`pistes.py`), leur fichier par session, les positions des évènements et la route `/pistes`.

Hors ligne, sur la fausse base de `test_rrlog_ingestion` et la fixture réduite et anonyme
`tests/fixtures/rrlog/rrlog_pistes.rrlog.gz` (un v4 : deux Mi-24P de joueurs, dont un coupé en
deux morceaux, un avion IA dont un `P` a l'altitude vide et un `P` au `t` illisible, deux unités
au sol, une arme, un statique ; un `S_EVENT_HIT` d'un joueur sur une unité au sol).
Réduite d'un journal réel (v4) ; trois retouches, acceptées (addendum 2, A3) : l'échantillon n'a
aucun appareil de joueur coupé -- le Mi-24P de `Joueur 21` y perd ses `P` de 2 000 à 2 200 s, ce qui
le coupe en deux morceaux ; la 10ᵉ ligne `P` de l'avion IA a son altitude vidée ; une ligne `P` au
`t` illisible est ajoutée après sa 20ᵉ.

1. `test_extraire_fixture` -- objets gardés et écartés, catégories, morceaux, arrondis, altitude
   `None`, `P` illisible écarté.
2. `test_extraire_regles` -- sans `O`, `decor`, non compressé, fichier illisible.
3. `test_fusionner` -- deux sources : morceaux dans l'ordre des sources, ordre stable.
4. `test_ecrire_lire` -- `ecrire` puis `lire_fichier` à l'identique ; aucun temporaire laissé.
5. `test_resume` -- le résumé de la fixture.
6. `test_recalcul_rrlog` -- le fichier et `session.pistes` ; vols, statistiques, évènements et
   cimetière ceux d'avant le lot (empreinte mesurée sur la base).
7. `test_recalcul_sans_rrlog` -- ni fichier ni résumé ; un fichier resté est supprimé ; aucun
   évènement d'un `debrief.log` n'a de position.
8. `test_positions_hit` -- le `S_EVENT_HIT` et un `under control` portent en base les six valeurs
   de leur ligne `E`, relues dans la fixture ; un kill reconstruit (`_kills_par_dernier_hit`,
   `_kills_probables`) n'en a aucune.
9. `test_fusion_positions` -- `_merge_events` : côté par côté, la première position non vide.
10. `test_route_pistes` -- `200`, gzip, `lon`/`lat` de `carte.dcs_vers_lonlat`, `vol` relié.
11. `test_route_sans_pistes` -- une session sans pistes : `objets` vide.
12. `test_route_fichier_illisible` -- addendum 3 (A3) : un fichier illisible, `objets` vide, journalisé.
13. `test_recalcul_echec_pistes` -- addendum 3 (A4) : un échec des pistes ne fait pas tomber le
    recalcul ; le reste de la session est celui d'avant le lot.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import stat
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import api, carte, engine, pistes, rrlog
from app.debrief.debriefer import DebriefEvent as Evenement
from app.debrief.debriefer import DebriefHeader, DebriefLogData
from app.debrief_models import DebriefEvent, DebriefFlight, DebriefSession
from test_destruction_probable import _charger
from test_rrlog_ingestion import FIXTURES, _base, banc, chiffres, deposer, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest

FIXTURE = FIXTURES / "rrlog_pistes.rrlog.gz"
# `chiffres()` de la session de la fixture, mesuré à `RR-V1.3.0+48` : celui de `RR-V1.3.0+17` (`6cc37d6e…`), moins la clé
# `pistes_touchees` de `stats` que le lot retire (la touche de piste par passe, remplacée par les impacts sur une piste).
EMPREINTE_AVANT = "86c9aae8e741c0f29de95e3fe1ba944c241019a56b231a9f01a08ba08538e8dc"
COUPE, JOUEUR, AVION, STATIQUE = "16779268", "16779266", "17036545", "8000294"


def _p_bruts(oid: str) -> list[list[str]]:
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as f:
        return [c for c in (l.rstrip("\n").split("\t") for l in f) if c[0] == "P" and c[2] == oid]


def _e_bruts() -> list[list[str]]:
    with gzip.open(FIXTURE, "rt", encoding="utf-8") as f:
        return [c for c in (l.rstrip("\n").split("\t") for l in f) if c[0] == "E"]


_POSITIONS = ("initiator_x", "initiator_y", "initiator_alt", "target_x", "target_y", "target_alt")


def _objet(p: pistes.Pistes, oid: str) -> dict:
    return next(o for o in p.objets if o["id"] == oid)


def test_extraire_fixture() -> None:
    p = pistes.extraire(FIXTURE)
    assert p.sources == []
    assert [(o["id"], o["categorie"], o["type"], o["coalition"]) for o in p.objets] == [
        ("17036545", "avion", "MiG-21Bis", "1"),
        ("16987649", "sol", "ZIL-131 KUNG", "1"),
        ("16987905", "sol", "UAZ-469", "1"),
        ("16779266", "helico", "Mi-24P", "2"),
        ("16779268", "helico", "Mi-24P", "2"),
        ("16783620", "arme", "AT_6", "2"),
    ]
    assert STATIQUE not in {o["id"] for o in p.objets}            # statique écarté
    # Deux morceaux : le Mi-24P coupé (Δt > 120 s), et l'unité au sol aux deux `P` éloignés.
    coupe = _objet(p, COUPE)["morceaux"]
    assert [len(m["t"]) for m in coupe] == [16, 893]
    assert coupe[1]["t"][0] - coupe[0]["t"][-1] > rrlog.SAUT_SEUIL_S
    assert len(_objet(p, "16987905")["morceaux"]) == 2
    assert len(_objet(p, JOUEUR)["morceaux"]) == 1
    # Arrondis : `t` au dixième, x, y et altitude au mètre, en entiers.
    brut = _p_bruts(JOUEUR)
    m = _objet(p, JOUEUR)["morceaux"][0]
    assert len(m["t"]) == len(brut) == 1662
    for i in (0, 1, 500, 1661):
        c = brut[i]
        assert m["t"][i] == round(float(c[1]), 1)
        assert (m["x"][i], m["y"][i], m["alt"][i]) == (
            int(round(float(c[3]))), int(round(float(c[4]))), int(round(float(c[5])))
        )
        assert all(type(m[k][i]) is int for k in ("x", "y", "alt"))
    assert m["t"] == sorted(m["t"])
    # L'avion IA : 93 lignes `P`, une au `t` illisible écartée ; la 10ᵉ a son altitude vide.
    avion = _objet(p, AVION)["morceaux"][0]
    assert len(_p_bruts(AVION)) == 93 and len(avion["t"]) == 92
    assert avion["alt"][9] is None
    assert sum(1 for a in avion["alt"] if a is None) == 1


def test_extraire_regles(tmp_path) -> None:
    texte = "\n".join([
        "H\trrlog\t5\t1.1.0\tMission_Essai\tSyria\t1994-03-29\t37500\t2026-11-16T19:32:45Z",
        "O\t1.0\t1\t11\tavion\tF-16C_50\tSolo-1\t2",
        "O\t1.0\t2\t\tdecor\tArbre\t\t0",
        "P\t1.0\t1\t10.44\t-20.5\t300.5\t90\t200",
        "P\t3.04\t1\tnan\t-20\t300\t90\t200",        # x illisible : écarté
        "P\t5.06\t1\t30\t-40\tbas\t90\t200",         # altitude illisible : None
        "P\t2.0\t2\t1\t1\t1\t0\t0",                  # objet `decor` : écarté
        "P\t2.0\t3\t1\t1\t1\t0\t0",                  # objet sans `O` : écarté
        "P\t130.0\t1\t50\t-60\t310\t90\t200",        # 124,94 s après : un nouveau morceau
        "",
    ])
    chemin = tmp_path / "essai.rrlog"
    chemin.write_text(texte, encoding="utf-8")
    p = pistes.extraire(chemin)
    assert [o["id"] for o in p.objets] == ["1"]
    assert p.objets[0]["morceaux"] == [
        {"t": [1.0, 5.1], "x": [10, 30], "y": [-20, -40], "alt": [300, None]},
        {"t": [130.0], "x": [50], "y": [-60], "alt": [310]},
    ]
    (tmp_path / "vide.rrlog").write_text("", encoding="utf-8")
    (tmp_path / "v9.rrlog").write_text("H\trrlog\t9\n", encoding="utf-8")
    (tmp_path / "faux.rrlog.gz").write_bytes(b"pas du gzip")
    for nom, code in (("vide.rrlog", rrlog.LECTURE), ("v9.rrlog", rrlog.VERSION),
                      ("faux.rrlog.gz", rrlog.LECTURE), ("absent.rrlog", rrlog.LECTURE)):
        with pytest.raises(rrlog.RrlogErreur) as erreur:
            pistes.extraire(tmp_path / nom)
        assert erreur.value.code == code


def test_fusionner() -> None:
    a = pistes.extraire(FIXTURE)
    a.sources = ["sha-a"]
    b = pistes.Pistes(sources=["sha-b"], objets=[
        {"id": "99", "categorie": "mer", "type": "Navire", "coalition": "1",
         "morceaux": [{"t": [1.0], "x": [1], "y": [2], "alt": [0]}]},
        {"id": JOUEUR, "categorie": "helico", "type": "Autre", "coalition": "1",
         "morceaux": [{"t": [9000.0], "x": [3], "y": [4], "alt": [5]}]},
    ])
    f = pistes.fusionner([a, b])
    assert f.sources == ["sha-a", "sha-b"]
    assert [o["id"] for o in f.objets] == [o["id"] for o in a.objets] + ["99"]
    joueur = _objet(f, JOUEUR)
    assert (joueur["type"], joueur["coalition"]) == ("Mi-24P", "2")     # la première source
    assert [len(m["t"]) for m in joueur["morceaux"]] == [1662, 1]
    assert joueur["morceaux"][1]["t"] == [9000.0]
    # Les sources ne sont pas modifiées.
    assert len(_objet(a, JOUEUR)["morceaux"]) == 1


def test_ecrire_lire(tmp_path) -> None:
    p = pistes.extraire(FIXTURE)
    p.sources = ["abc"]
    chemin = tmp_path / "pistes.json.gz"
    octets = pistes.ecrire(p, chemin)
    assert octets == chemin.stat().st_size
    assert stat.S_IMODE(chemin.stat().st_mode) == 0o644      # addendum 3 (A5)
    assert [x.name for x in tmp_path.iterdir()] == ["pistes.json.gz"]
    assert pistes.lire_fichier(chemin) == p
    donnees = json.loads(gzip.decompress(chemin.read_bytes()))
    assert list(donnees) == ["format", "sources", "objets", "impacts", "atterrissages"]      # lot « Le profil d'atterrissage »
    assert donnees["format"] == 4
    assert list(donnees["objets"][0]) == ["id", "categorie", "type", "coalition", "morceaux"]
    assert list(donnees["objets"][0]["morceaux"][0]) == ["t", "x", "y", "alt"]
    # Réécrire remplace le fichier.
    p.sources = ["def"]
    pistes.ecrire(p, chemin)
    assert pistes.lire_fichier(chemin).sources == ["def"]


def test_resume() -> None:
    p = pistes.extraire(FIXTURE)
    r = pistes.resume(p, 1234)
    assert r == {
        "format": 4, "objets": 6, "morceaux": 8, "points": 2676,
        "par_categorie": {"avion": 92, "sol": 3, "helico": 2571, "arme": 10},
        "t_min": 4.0, "t_max": 5467.0, "x_min": 200829, "x_max": 303527,
        "y_min": -439880, "y_max": -33551, "octets": 1234, "impacts_par_tireur": {COUPE: 1},
        "impacts_piste_par_tireur": {}, "atterrissages_par_objet": {JOUEUR: 1},      # lot « Le profil d'atterrissage »
    }
    vide = pistes.resume(pistes.Pistes(), 0)
    assert (vide["objets"], vide["points"], vide["t_min"], vide["x_max"]) == (0, 0, None, None)


def _session(db, session_id) -> DebriefSession:
    return next(s for s in db.lignes[DebriefSession] if s.id == session_id)


def test_recalcul_rrlog(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_pistes.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    chemin = banc / str(recu.session_id) / "pistes.json.gz"
    assert chemin.exists()
    lu = pistes.lire_fichier(chemin)
    assert lu.sources == [recu.sha256]
    attendu = pistes.extraire(FIXTURE)
    assert lu.objets == attendu.objets
    assert _session(db, recu.session_id).pistes == pistes.resume(lu, chemin.stat().st_size)
    # Rien d'autre ne change : vols, statistiques, évènements, cimetière, durée.
    c = chiffres(db, recu.session_id)
    assert (len(c["vols"]), len(c["evenements"]), len(c["cimetiere"]), c["duree"]) == (2, 76, 3, 5124)
    assert hashlib.sha256(repr(c).encode()).hexdigest() == EMPREINTE_AVANT


def test_recalcul_sans_rrlog(banc) -> None:
    db = _base()
    resume = deposer(db, "debrief_v4.log.gz")
    session_id = uuid.UUID(resume["session_id"])
    assert _session(db, session_id).pistes is None
    # Un fichier et un résumé restés d'un calcul précédent : supprimés au recalcul.
    reste = banc / str(session_id) / "pistes.json.gz"
    reste.parent.mkdir(parents=True, exist_ok=True)
    reste.write_bytes(b"ancien")
    _session(db, session_id).pistes = {"points": 1}
    asyncio.run(engine.recompute_session(db, session_id))
    assert not reste.exists()
    assert _session(db, session_id).pistes is None
    evenements = [e for e in db.lignes[DebriefEvent] if e.session_id == session_id]
    assert evenements
    for e in evenements:
        assert (e.initiator_x, e.initiator_y, e.initiator_alt, e.target_x, e.target_y, e.target_alt) == (None,) * 6


def test_positions_hit(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_pistes.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    evenements = [e for e in db.lignes[DebriefEvent] if e.session_id == recu.session_id]
    # Addendum 3 (A2) : les six valeurs relues dans la ligne `E` de la fixture, champ par champ.
    lignes = _e_bruts()
    (ligne_hit,) = [c for c in lignes if c[3] == "S_EVENT_HIT" and c[1] == "3659.964"
                    and c[4] == COUPE and c[5] == "16987649"]
    hit = next(
        e for e in evenements
        if e.type == "hit" and e.initiator_object_id == COUPE and e.target_object_id == "16987649"
        and abs(e.t - 3659.964) < 1e-6
    )
    for i, colonne in enumerate(_POSITIONS, start=9):
        assert getattr(hit, colonne) == float(ligne_hit[i]), colonne
    # Un `under control` : la ligne `E` de sa naissance (côté cible vide : `None`).
    ligne_naissance = next(c for c in lignes if c[3] == "S_EVENT_BIRTH" and c[4] == JOUEUR)
    naissance = next(
        e for e in evenements
        if e.type == "under control" and e.initiator_object_id == JOUEUR
        and abs(e.t - float(ligne_naissance[1])) < 1e-6
    )
    for i, colonne in enumerate(_POSITIONS, start=9):
        attendu = float(ligne_naissance[i]) if ligne_naissance[i] else None
        assert getattr(naissance, colonne) == attendu, colonne
    assert naissance.initiator_x is not None and naissance.target_x is None
    # Le `mission start` fabriqué n'a pas de ligne `E` : aucune position.
    debut = next(e for e in evenements if e.type == "mission start")
    assert all(getattr(debut, colonne) is None for colonne in _POSITIONS)
    # Addendum 3 (A1) : un kill reconstruit par le dernier `hit` n'a pas de position, quand les
    # `hit` en portent.
    lu = rrlog.lire(FIXTURE)
    fusion = engine._merge_events([(SimpleNamespace(id=uuid.uuid4(), sha256="a"), lu)])
    kills = engine._kills_par_dernier_hit(fusion)
    assert len(kills) >= 1
    for k in kills:
        assert all(getattr(k, colonne) is None for colonne in _POSITIONS)
    # ... ni un kill de la destruction probable (évènements et ACMI de ses tests), même quand
    # tous les évènements donnés en portent une.
    evenements_kp, acmi_data = _charger("783ba454")
    for e in evenements_kp:
        for colonne in _POSITIONS:
            setattr(e, colonne, 1.0)
    kills = engine._kills_probables(evenements_kp, acmi_data)
    assert len(kills) == 3
    for k in kills:
        assert all(getattr(k, colonne) is None for colonne in _POSITIONS)


def _journal(*evenements) -> DebriefLogData:
    return DebriefLogData(
        header=DebriefHeader(mission_file_path=None, callsign_header_unreliable=None),
        events=list(evenements), graveyard=[],
    )


def _hit(**positions) -> Evenement:
    return Evenement(
        index=1, t=10.0, type="hit", initiator_object_id="1", initiator_pilot_name=None,
        initiator_unit_type="Mi-24P", initiator_mission_id=None, initiator_coalition="2",
        target_object_id="2", target_pilot_name=None, target_unit_type="UAZ-469", weapon="AT_6",
        event_id="1", linked_event_id=None, target_slot=None, target_mission_id=None, **positions,
    )


def test_fusion_positions() -> None:
    # Ordre des sources : par sha256 (`_merge_events`) -- « a » avant « b » avant « c ».
    a = (SimpleNamespace(id=uuid.uuid4(), sha256="a"), _journal(_hit()))
    b = (SimpleNamespace(id=uuid.uuid4(), sha256="b"),
         _journal(_hit(initiator_x=1.0, initiator_y=2.0, initiator_alt=3.0)))
    c = (SimpleNamespace(id=uuid.uuid4(), sha256="c"),
         _journal(_hit(initiator_x=9.0, initiator_y=9.0, initiator_alt=9.0,
                       target_x=4.0, target_y=5.0, target_alt=None)))
    [fusion] = engine._merge_events([c, a, b])
    assert fusion.seen_in == sorted(str(x[0].id) for x in (a, b, c))
    assert (fusion.initiator_x, fusion.initiator_y, fusion.initiator_alt) == (1.0, 2.0, 3.0)
    assert (fusion.target_x, fusion.target_y, fusion.target_alt) == (4.0, 5.0, None)


def _route(db, session_id) -> tuple:
    reponse = asyncio.run(api.get_session_pistes(session_id=session_id, user={}, db=db))
    return reponse, json.loads(gzip.decompress(reponse.body))


def test_route_pistes(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_pistes.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    reponse, corps = _route(db, recu.session_id)
    assert reponse.status_code == 200
    assert reponse.headers["content-encoding"] == "gzip"
    assert reponse.media_type == "application/json"
    assert (corps["id"], corps["theatre"]) == (str(recu.session_id), "syria")
    assert list(corps) == ["id", "theatre", "objets"]
    assert [o["id"] for o in corps["objets"]] == [o["id"] for o in pistes.extraire(FIXTURE).objets]
    joueur = next(o for o in corps["objets"] if o["id"] == JOUEUR)
    assert list(joueur) == ["id", "categorie", "type", "coalition", "vol", "morceaux"]
    assert list(joueur["morceaux"][0]) == ["t", "lon", "lat", "alt"]
    # Un point : `lon`/`lat` de `carte.dcs_vers_lonlat`, à 1e-5 près.
    source = _objet(pistes.extraire(FIXTURE), JOUEUR)["morceaux"][0]
    for i in (0, 800, 1661):
        lon, lat = carte.dcs_vers_lonlat("syria", source["x"][i], source["y"][i])
        assert abs(joueur["morceaux"][0]["lon"][i] - lon) <= 1e-5
        assert abs(joueur["morceaux"][0]["lat"][i] - lat) <= 1e-5
        assert joueur["morceaux"][0]["t"][i] == source["t"][i]
        assert joueur["morceaux"][0]["alt"][i] == source["alt"][i]
    # `vol` : le vol de la session de même `object_id` ; sinon `null`.
    vols = {f.object_id: str(f.id) for f in db.lignes[DebriefFlight] if f.session_id == recu.session_id}
    assert joueur["vol"] == vols[JOUEUR]
    assert next(o for o in corps["objets"] if o["id"] == COUPE)["vol"] == vols[COUPE]
    assert next(o for o in corps["objets"] if o["id"] == "16783620")["vol"] is None
    assert sum(len(m["t"]) for o in corps["objets"] for m in o["morceaux"]) == 2676


def test_route_sans_pistes(banc) -> None:
    db = _base()
    resume = deposer(db, "debrief_v4.log.gz")
    session_id = uuid.UUID(resume["session_id"])
    reponse, corps = _route(db, session_id)
    assert reponse.status_code == 200 and reponse.headers["content-encoding"] == "gzip"
    assert corps["objets"] == []
    # Un théâtre sans projection : `objets` vide, même avec un fichier.
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_pistes.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    _session(db, recu.session_id).jeu = {"theatre": "Iraq", "date": None, "meteo": None}
    _, corps = _route(db, recu.session_id)
    assert (corps["theatre"], corps["objets"]) == (None, [])


def test_route_fichier_illisible(banc, caplog) -> None:
    """Addendum 3 (A3) : un fichier de pistes illisible -- pas du gzip, ou un gzip qui n'est pas du
    JSON -- donne `200` et `objets` vide, journalisé ; jamais une erreur 500."""
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_pistes.rrlog.gz")
    asyncio.run(engine.recompute_session(db, recu.session_id))
    chemin = banc / str(recu.session_id) / "pistes.json.gz"
    for contenu in (b"pas du gzip", gzip.compress(b"{pas du json"), gzip.compress(b"\xff\xfe")):
        chemin.write_bytes(contenu)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=api.logger.name):
            reponse, corps = _route(db, recu.session_id)
        assert reponse.status_code == 200
        assert (corps["theatre"], corps["objets"]) == ("syria", [])
        assert any(str(recu.session_id)[:8] in r.getMessage() for r in caplog.records)


def test_recalcul_echec_pistes(banc, monkeypatch, caplog) -> None:
    """Addendum 3 (A4) : `pistes.extraire` qui lève (`RrlogErreur`, `OSError`) ne fait pas tomber
    le recalcul -- `session.pistes` vaut `None`, journalisé, et vols, statistiques, évènements et
    cimetière sont ceux d'avant le lot."""
    for erreur in (rrlog.RrlogErreur(rrlog.LECTURE, "illisible"), OSError("disque")):
        db = _base()
        recu = lire_rrlog(db, banc, "rrlog_pistes.rrlog.gz")

        def leve(chemin, erreur=erreur):
            raise erreur

        monkeypatch.setattr(pistes, "extraire", leve)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger=engine.logger.name):
            asyncio.run(engine.recompute_session(db, recu.session_id))
        session = _session(db, recu.session_id)
        assert session.pistes is None
        assert session.stats_engine_rev is not None
        assert any(str(recu.session_id)[:8] in r.getMessage() for r in caplog.records)
        c = chiffres(db, recu.session_id)
        assert hashlib.sha256(repr(c).encode()).hexdigest() == EMPREINTE_AVANT
        hit = next(e for e in db.lignes[DebriefEvent]
                   if e.session_id == recu.session_id and e.type == "hit" and e.initiator_x is not None)
        assert hit.initiator_y is not None
