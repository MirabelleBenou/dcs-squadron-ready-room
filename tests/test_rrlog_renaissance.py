"""Lot « Un objet qui renaît est un autre vol » (`rr-v1.3.0+4`, R1309) -- DCS réutilise un identifiant
d'objet (R1307) : un autre joueur naît sous l'id d'un objet déjà détruit (`D`), sans ligne `O` ni `P`
neuves. Le lecteur (`app/debrief/rrlog.py`, `Renaissances`) coupe l'objet en vies : `<id>#<n>`.

Hors ligne, sur des journaux SYNTHÉTIQUES et anonymes (ids `100`, `200`…, joueurs « Pilote A » et
« Pilote B », ucid `'0' * 32` et `'1' * 32`) ; quatre tests :

1. `test_renaissance_coupe_les_vies` -- le lecteur : deux vies, les `E` et la `A` de la seconde sous
   `100#2`, sa `O` synthétique (slot de la `J`, type vide, joueur de la naissance), son altitude max par
   ses `E` ; la première vie ne change pas.
2. `test_sans_renaissance_rien_ne_change` -- une `D` sans naissance après, une naissance sans `D` avant,
   un `PLAYER_ENTER_AIRCRAFT` après une `D` : aucun alias.
3. `test_renaissance_avec_o_et_p_neuves` -- une `O` neuve et des `P` sous l'id brut après la naissance
   font foi ; `pistes.extraire` donne une piste `100#2`.
4. `test_deux_vols_bout_en_bout` -- par le banc de l'ingestion : deux vols, le premier sans décollage ni
   tir ni kill ni éjection, le second avec, de type « Inconnu », et le coup reçu.
"""
from __future__ import annotations

import asyncio
import gzip
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings
from app.debrief import engine, pistes, rrlog
from app.debrief_models import DebriefFlight, DebriefSession
import test_rrlog_ingestion as banc_ingestion

UCID_A, UCID_B = "0" * 32, "1" * 32
EN_TETE = "H\trrlog\t5\t1.1.0\tMission_Essai\tCaucasus\t2000-01-01\t25200\t2026-12-10T20:00:00Z"


@pytest.fixture
def banc(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DEBRIEF_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(engine, "_verrou_depot", asyncio.Lock())
    return tmp_path


def _ligne(*champs) -> str:
    return "\t".join("" if c is None else str(c) for c in champs)


def _e(t, nom, init, cible="", arme_id="", arme="", pos=("", "", ""), pos_cible=("", "", ""), pilote_i="",
       pilote_c="") -> str:
    """Une ligne `E` : t, code, nom, initiateur, cible, id de l'arme, arme, lieu, x y alt, xc yc altc, joueurs."""
    return _ligne("E", t, 1, nom, init, cible, arme_id, arme, "", *pos, *pos_cible, pilote_i, pilote_c, "", "", "")


def _o(t, oid, slot, categorie, type_, unite, coalition, pays, groupe, joueur="") -> str:
    return _ligne("O", t, oid, slot, categorie, type_, unite, coalition, pays, groupe, joueur)


def _j(t, action, nom, ucid, slot="") -> str:
    return _ligne("J", t, "2026-12-10T20:00:00Z", action, 2, nom, ucid, 2, slot)


def _journal(*lignes: str) -> str:
    return "\n".join([EN_TETE, *lignes]) + "\n"


def _ecrire(tmp_path: Path, texte: str) -> Path:
    chemin = tmp_path / "essai.rrlog.gz"
    chemin.write_bytes(gzip.compress(texte.encode("utf-8")))
    return chemin


def _texte_deux_vies() -> str:
    """L'objet `100` : la vie du Pilote A (`O`, `P`, naissance, sortie, `D`), puis, sous le MÊME id, la
    naissance du Pilote B -- sans `O` ni `P` neuves -- qui décolle, tire, détruit une cible, reçoit un coup,
    s'éjecte."""
    return _journal(
        _j(10.0, "connexion", "Pilote A", UCID_A),
        _j(20.0, "slot", "Pilote A", UCID_A, "SLOT-A"),
        _o(30.0, 100, "SLOT-A", "avion", "F-14B", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _o(30.0, 200, "", "sol", "Hawk sr", "Unite-S", 1, 1, "Groupe-S"),
        _o(30.0, 300, "", "avion", "F-4E-45MC", "Unite-F", 1, 1, "Groupe-F"),
        _o(30.0, 900, "", "arme", "AIM-9J", "", 1, 1, "", ""),
        _ligne("A", 31.0, 100, "debut", 1.0, "AIM_9=2"),
        _e(31.0, "S_EVENT_BIRTH", 100, pos=(1000, 2000, 20), pilote_i="Pilote A"),
        _ligne("P", 40.0, 100, 1000, 2000, 100, 90, 10.0),
        _ligne("P", 50.0, 100, 1100, 2100, 150, 90, 12.0),
        _e(100.0, "S_EVENT_PLAYER_LEAVE_UNIT", 100),
        _ligne("D", 101.0, 100),
        _j(190.0, "connexion", "Pilote B", UCID_B),
        _j(200.0, "slot", "Pilote B", UCID_B, "SLOT-B"),
        # La renaissance : le même id, ni `O` ni `P` neuves.
        _e(210.0, "S_EVENT_BIRTH", 100, pos=(3000, 4000, 30), pilote_i="Pilote B"),
        _e(220.0, "S_EVENT_TAKEOFF", 100, pos=(3100, 4100, 80), pilote_i="Pilote B"),
        _ligne("A", 220.0, 100, "decollage", 1.0, "AIM_9=2"),
        _e(300.0, "S_EVENT_SHOT", 100, 200, 910, "AGM_88", pos=(5000, 6000, 9000), pos_cible=(7000, 8000, 10),
           pilote_i="Pilote B"),
        _e(310.0, "S_EVENT_KILL", 100, 200, 910, "AGM_88", pos=(5500, 6500, 7000), pos_cible=(7000, 8000, 10),
           pilote_i="Pilote B"),
        _e(320.0, "S_EVENT_HIT", 300, 100, 900, "AIM-9J", pos=(5000, 6000, 5000), pos_cible=(5100, 6100, 4000),
           pilote_c="Pilote B"),
        _e(340.0, "S_EVENT_EJECTION", 100, pos=(5100, 6100, 3000), pilote_i="Pilote B"),
        _ligne("A", 350.0, 100, "fin", 0.5, "AIM_9=2"),
    )


def _ligne_e(lu, type_, **filtre):
    return next(e for e in lu.events if e.type == type_ and all(getattr(e, k) == v for k, v in filtre.items()))


def test_renaissance_coupe_les_vies(tmp_path) -> None:
    # Le journal des deux vies, plus un coup reçu d'un tireur inconnu : l'initiateur est vide (A1).
    texte = _texte_deux_vies() + _e(345.0, "S_EVENT_HIT", "", 100, pilote_c="Pilote B") + "\n"
    lu = rrlog.lire(_ecrire(tmp_path, texte))

    # Deux vies : l'objet `100` (Pilote A), l'alias `100#2` (Pilote B).
    assert [(v.object_id, v.nom) for v in lu.vies] == [("100", "Pilote A"), ("100#2", "Pilote B")]
    # Le slot de la vie du second est celui de sa dernière `J` `slot`, pas celui du premier.
    assert [v.slot for v in lu.vies] == ["SLOT-A", "SLOT-B"]

    # Les `E` du second portent l'alias en initiateur ; le coup reçu, en cible.
    for type_ in ("takeoff", "shot", "kill", "eject"):
        assert _ligne_e(lu, type_).initiator_object_id == "100#2"
    recu = _ligne_e(lu, "hit")
    assert (recu.initiator_object_id, recu.target_object_id) == ("300", "100#2")
    assert recu.initiator_unit_type == "F-4E-45MC" and recu.target_pilot_name == "Pilote B"
    # A1 : la cible d'une `E` sans initiateur est renommée (le coup reçu d'un tireur inconnu).
    inconnu = next(e for e in lu.events if e.type == "hit" and e.t == 345.0)
    assert (inconnu.initiator_object_id, inconnu.target_object_id) == (None, "100#2")
    assert _ligne_e(lu, "shot").target_object_id == "200" and _ligne_e(lu, "shot").weapon == "AGM_88"
    # La naissance du second est réécrite elle aussi : son `under control` est sous l'alias.
    controles = [(e.initiator_object_id, e.initiator_pilot_name) for e in lu.events if e.type == "under control"]
    assert controles == [("100", "Pilote A"), ("100#2", "Pilote B")]
    # Le type de la seconde vie est vide (jamais celui de la première) ; la première le garde.
    assert _ligne_e(lu, "takeoff").initiator_unit_type is None
    assert _ligne_e(lu, "takeoff").initiator_mission_id == "SLOT-B"
    assert _ligne_e(lu, "relinquished").initiator_unit_type == "F-14B"

    # L'objet de la seconde vie : la `O` synthétique, vue par la fonction qui la pose.
    ren = rrlog.Renaissances()
    objets: dict[str, list[str]] = {}
    for ligne in texte.split("\n")[1:]:
        c = ren.ligne(ligne.split("\t"))
        if c[0] == "O" and c[2] not in objets:
            objets[c[2]] = c
    rrlog.objets_des_renaissances(ren, objets, lu.joueurs)
    o = objets["100#2"]
    assert (o[2], o[3], o[4], o[5], o[6], o[7], o[8], o[9], o[10]) == (
        "100#2", "SLOT-B", "avion", "", "", "2", "2", "", "Pilote B")
    assert objets["100"][5] == "F-14B"

    # L'altitude max de la seconde vie : celle de ses `E` (9000 au tir, 4000 coup reçu, 3000 éjection).
    assert lu.maxima["100#2"] == (9000.0, None)
    # La première vie : ses `P`, ses `A`, inchangés.
    assert lu.maxima["100"] == (150.0, 12.0)
    assert lu.lignes_a["100"] == [(31.0, "debut", 1.0, "AIM_9=2")]
    # La `A` d'après la naissance est sous l'alias.
    assert [x[1] for x in lu.lignes_a["100#2"]] == ["decollage", "fin"]
    assert set(lu.maxima) == {"100", "100#2"}


def test_sans_renaissance_rien_ne_change(tmp_path) -> None:
    sans_naissance = _journal(
        _j(20.0, "slot", "Pilote A", UCID_A, "SLOT-A"),
        _o(30.0, 100, "SLOT-A", "avion", "F-14B", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _e(31.0, "S_EVENT_BIRTH", 100, pos=(1000, 2000, 20), pilote_i="Pilote A"),
        _ligne("P", 40.0, 100, 1000, 2000, 100, 90, 10.0),
        _e(100.0, "S_EVENT_PLAYER_LEAVE_UNIT", 100),
        _ligne("D", 101.0, 100),
        # Un `PLAYER_ENTER_AIRCRAFT` après la `D` ne coupe jamais ; une `E` quelconque non plus.
        _e(210.0, "S_EVENT_PLAYER_ENTER_AIRCRAFT", 100, pos=(3000, 4000, 30), pilote_i="Pilote A"),
        _e(220.0, "S_EVENT_TAKEOFF", 100, pos=(3100, 4100, 80), pilote_i="Pilote A"),
    )
    lu = rrlog.lire(_ecrire(tmp_path, sans_naissance))
    assert {e.initiator_object_id for e in lu.events if e.initiator_object_id} == {"100"}
    assert set(lu.maxima) == {"100"}
    assert all("#" not in v.object_id for v in lu.vies)
    ren = rrlog.Renaissances()
    for ligne in sans_naissance.split("\n")[1:-1]:
        c = ligne.split("\t")
        assert ren.ligne(c) is c            # aucune ligne réécrite
    assert ren.naissances == []

    # Une naissance sans `D` avant (deux naissances de suite) : pas de coupe non plus.
    sans_d = _journal(
        _o(30.0, 100, "SLOT-A", "avion", "F-14B", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _e(31.0, "S_EVENT_BIRTH", 100, pilote_i="Pilote A"),
        _e(210.0, "S_EVENT_BIRTH", 100, pilote_i="Pilote B"),
    )
    ren = rrlog.Renaissances()
    for ligne in sans_d.split("\n")[1:-1]:
        ren.ligne(ligne.split("\t"))
    assert ren.naissances == []
    lu = rrlog.lire(_ecrire(tmp_path, sans_d))
    assert {e.initiator_object_id for e in lu.events if e.initiator_object_id} == {"100"}

    # A2 : l'id `0` n'est jamais celui d'une vie réelle : sa `D` ne compte pas, sa naissance n'ouvre aucun alias.
    ren = rrlog.Renaissances()
    for ligne in (_ligne("D", 5.0, 0), _e(6.0, "S_EVENT_BIRTH", 0, pilote_i="Pilote B")):
        ren.ligne(ligne.split("\t"))
    assert ren.naissances == []

    # Une `D` d'un autre id ne coupe pas la naissance de `100` ; la `D` est oubliée après la coupe :
    # une troisième naissance sans nouvelle `D` ne coupe pas.
    ren = rrlog.Renaissances()
    for ligne in (_ligne("D", 5.0, 200), _e(6.0, "S_EVENT_BIRTH", 100)):
        ren.ligne(ligne.split("\t"))
    assert ren.naissances == []
    ren = rrlog.Renaissances()
    for ligne in (_ligne("D", 5.0, 100), _e(6.0, "S_EVENT_BIRTH", 100, pilote_i="Pilote B"),
                  _e(7.0, "S_EVENT_BIRTH", 100, pilote_i="Pilote B")):
        ren.ligne(ligne.split("\t"))
    assert [n.alias for n in ren.naissances] == ["100#2"]
    # Une seconde `D`, puis une naissance : la troisième vie, `100#3`, dont la précédente est `100#2`.
    for ligne in (_ligne("D", 8.0, 100), _e(9.0, "S_EVENT_BIRTH", 100, pilote_i="Pilote C")):
        ren.ligne(ligne.split("\t"))
    assert [(n.alias, n.precedent) for n in ren.naissances] == [("100#2", "100"), ("100#3", "100#2")]


def test_renaissance_avec_o_et_p_neuves(tmp_path) -> None:
    # Le journal de l'agent corrigé : après la naissance, une `O` neuve et des `P`, sous l'id brut.
    texte = _journal(
        _j(20.0, "slot", "Pilote A", UCID_A, "SLOT-A"),
        _j(200.0, "slot", "Pilote B", UCID_B, "SLOT-B"),
        _o(30.0, 100, "SLOT-A", "avion", "F-14B", "Unite-A", 2, 2, "Groupe-A", "Pilote A"),
        _e(31.0, "S_EVENT_BIRTH", 100, pos=(1000, 2000, 20), pilote_i="Pilote A"),
        _ligne("P", 40.0, 100, 1000, 2000, 100, 90, 10.0),
        _e(100.0, "S_EVENT_PLAYER_LEAVE_UNIT", 100),
        _ligne("D", 101.0, 100),
        _e(210.0, "S_EVENT_BIRTH", 100, pos=(3000, 4000, 30), pilote_i="Pilote B"),
        _o(210.0, 100, "SLOT-B", "avion", "F-16C_50", "Unite-B", 2, 2, "Groupe-B", "Pilote B"),
        _ligne("P", 215.0, 100, 3000, 4000, 500, 90, 50.0),
        _ligne("P", 225.0, 100, 3100, 4100, 800, 90, 60.0),
        _e(230.0, "S_EVENT_TAKEOFF", 100, pos=(3100, 4100, 800), pilote_i="Pilote B"),
    )
    chemin = _ecrire(tmp_path, texte)
    lu = rrlog.lire(chemin)
    # La `O` neuve fait foi : son type, son slot ; ni remplacée par une synthétique.
    decollage = _ligne_e(lu, "takeoff")
    assert decollage.initiator_object_id == "100#2"
    assert decollage.initiator_unit_type == "F-16C_50" and decollage.initiator_mission_id == "SLOT-B"
    # L'altitude max vient de ses `P` (800), non de ses `E` (30, 800) ni de ceux de la première vie (100).
    assert lu.maxima["100#2"] == (800.0, 60.0)
    assert lu.maxima["100"] == (100.0, 10.0)
    ren = rrlog.Renaissances()
    objets: dict[str, list[str]] = {}
    for ligne in texte.split("\n")[1:-1]:
        c = ren.ligne(ligne.split("\t"))
        if c[0] == "O" and c[2] not in objets:
            objets[c[2]] = c
    rrlog.objets_des_renaissances(ren, objets, lu.joueurs)
    assert objets["100#2"][5] == "F-16C_50" and objets["100#2"][10] == "Pilote B"
    # Les pistes : une piste par vie.
    p = pistes.extraire(chemin)
    assert [o["id"] for o in p.objets] == ["100", "100#2"]
    assert p.objets[0]["type"] == "F-14B" and p.objets[1]["type"] == "F-16C_50"
    assert p.objets[0]["morceaux"][0]["t"] == [40.0]
    assert p.objets[1]["morceaux"][0]["t"] == [215.0, 225.0]

    # Sans `P` après la naissance, la seconde vie n'a pas de piste.
    sans_p = _journal(*[ligne for ligne in texte.split("\n")[1:-1] if not ligne.startswith(("P\t215", "P\t225"))])
    p2 = pistes.extraire(_ecrire(tmp_path, sans_p))
    assert [o["id"] for o in p2.objets] == ["100"]


def test_deux_vols_bout_en_bout(banc) -> None:
    db = banc_ingestion._base()
    recu = banc_ingestion.lire_rrlog(db, banc, _texte_deux_vies().encode("utf-8"))
    assert recu.etat == "ingere"
    vols = {f.object_id: f for f in db.lignes[DebriefFlight] if f.session_id == recu.session_id}
    assert set(vols) == {"100", "100#2"}
    a, b = vols["100"], vols["100#2"]

    # Le Pilote A : un vol sans décollage, ni tir, ni kill, ni éjection.
    assert a.pilot_callsign == "Pilote A" and a.aircraft_type == "F-14B"
    assert (a.stats["takeoffs"], a.stats["kills"], a.stats["shots_by_weapon"], a.stats["ejected"]) == (
        0, [], {}, False)
    assert a.stats["threat_log"] == []
    assert a.stats["alt_max"] == 150.0

    # Le Pilote B : décollage, tir, kill, éjection, type « Inconnu », le coup reçu.
    assert b.pilot_callsign == "Pilote B" and b.aircraft_type == "Inconnu"
    assert b.stats["takeoffs"] == 1 and b.stats["ejected"] is True
    assert [k["target_object_id"] for k in b.stats["kills"]] == ["200"]
    assert len(b.stats["shots_by_weapon"]) == 1 and a.stats["shots_by_weapon"] == {}
    assert [(m["type"], m["initiator_object_id"]) for m in b.stats["threat_log"]] == [("hit", "300")]
    assert b.stats["alt_max"] == 9000.0
    assert (b.t_start, b.t_end) == (210.0, 340.0)
    assert (a.t_start, a.t_end) == (31.0, 100.0)
    session = next(s for s in db.lignes[DebriefSession] if s.id == recu.session_id)
    assert session is not None
