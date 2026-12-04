"""Lot « Le journal du serveur DCS remplace l'ACMI » (`rr-v1.1.0+31`, R1 et R2) -- quand le
`.rrlog` fait foi, le moteur ne lit plus l'ACMI ; une mort sans tueur revient au dernier `hit`
reçu par l'unité.

Hors ligne, comme les autres fichiers `rrlog` : la base est la fausse session de
`test_rrlog_ingestion.py`, les évènements des deux premiers tests sont des `MergedEvent` écrits
par le test.

1. `test_dernier_hit_designe_l_auteur` -- `_kills_par_dernier_hit`, pure : le dernier `hit` reçu
   par la victime désigne le tireur, avec l'arme et la famille du `hit` ; la tolérance de
   0,05 s après la mort.
2. `test_dernier_hit_ecarte` -- sans `hit`, `hit` de la victime elle-même, initiateur irréel,
   victime déjà cible d'un `kill` : aucun kill.
3. `test_rrlog_qui_fait_foi_ne_lit_pas_l_acmi` -- un `.rrlog` qui fait foi et un ACMI déposé :
   `parse_acmi` n'est pas appelé, `acmi_present` est faux, l'ACMI reste gardé.
4. `test_rrlog_endormi_garde_l_acmi` -- un `.rrlog` à ligne `Z` ne fait pas foi : l'ACMI est lu,
   `acmi_present` est vrai.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import engine, rrlog
from app.debrief_models import DebriefSession, DebriefUpload
from test_rrlog_ingestion import _base, banc, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest

ACMI_TEXTE = "\n".join([
    "FileType=text/acmi/tacview",
    "FileVersion=2.2",
    "0,ReferenceTime=2026-11-23T12:00:00Z,Title=Titre_ACMI,RecordingTime=2026-11-24T08:15:00Z",
    "#0.00",
    "101,T=1|2|9999,Type=Air+FixedWing,Name=Mirage-F1EE,Pilot=Joueur 31,Color=Red",
    "#20000.00",
    "",
])


def _ev(type_, t, initiateur, cible=None, *, arme=None, famille=None, camp_cible=None, camp_init=None,
        type_unite=None):
    return engine.MergedEvent(
        type=type_, t=t, initiator_object_id=initiateur, target_object_id=cible,
        initiator_unit_type=type_unite, target_unit_type=None, weapon=arme,
        target_coalition=camp_cible, initiator_coalition=camp_init, weapon_family=famille,
    )


def test_dernier_hit_designe_l_auteur() -> None:
    victime = "100"
    evenements = [
        _ev("hit", 10.0, "200", victime, arme="AIM-9", famille=1, camp_cible="2", camp_init="1",
            type_unite="F-4E"),
        _ev("hit", 20.0, "201", victime, arme="Gsh-23", famille=2, camp_cible="2", camp_init="1",
            type_unite="MiG-21Bis"),
        _ev("dead", 25.0, victime, camp_init="2", type_unite="Su-25"),
    ]
    kills = engine._kills_par_dernier_hit(evenements)
    assert len(kills) == 1
    k = kills[0]
    assert k.type == "kill"
    assert k.t == 25.0
    assert k.initiator_object_id == "201"
    assert k.target_object_id == victime
    assert k.initiator_unit_type == "MiG-21Bis"
    assert k.target_unit_type == "Su-25"
    assert k.weapon == "Gsh-23"
    assert k.weapon_family == 2
    assert k.target_coalition == "2"
    assert k.initiator_coalition == "1"
    assert k.ammo is None
    assert k.seen_in == []
    assert k.event_id_by_upload == {} and k.linked_event_id_by_upload == {}

    # Un `hit` à 0,04 s après la mort compte ; à 0,1 s, non.
    tard = _ev("hit", 25.04, "202", victime, arme="Rocket", famille=3, camp_init="1", type_unite="Ka-50")
    assert engine._kills_par_dernier_hit(evenements + [tard])[0].initiator_object_id == "202"
    trop_tard = _ev("hit", 25.1, "202", victime, arme="Rocket", famille=3, camp_init="1", type_unite="Ka-50")
    assert engine._kills_par_dernier_hit(evenements + [trop_tard])[0].initiator_object_id == "201"

    # La coalition de la cible, faute de celle du `hit` : celle de la mort.
    sans_camp = [
        _ev("hit", 10.0, "200", victime, arme="AIM-9", famille=1),
        _ev("dead", 25.0, victime, camp_init="2", type_unite="Su-25"),
    ]
    assert engine._kills_par_dernier_hit(sans_camp)[0].target_coalition == "2"


def test_dernier_hit_ecarte() -> None:
    victime = "100"
    mort = _ev("dead", 25.0, victime, type_unite="Su-25")
    # Sans `hit`.
    assert engine._kills_par_dernier_hit([mort]) == []
    # Un `hit` de la victime elle-même.
    assert engine._kills_par_dernier_hit([_ev("hit", 10.0, victime, victime, arme="X"), mort]) == []
    # Un initiateur irréel (`"0"`, ou absent).
    assert engine._kills_par_dernier_hit([_ev("hit", 10.0, "0", victime, arme="X"), mort]) == []
    assert engine._kills_par_dernier_hit([_ev("hit", 10.0, None, victime, arme="X"), mort]) == []
    # Une victime déjà cible d'un `kill`.
    assert engine._kills_par_dernier_hit([
        _ev("hit", 10.0, "200", victime, arme="X"),
        _ev("kill", 24.0, "200", victime, arme="X"),
        mort,
    ]) == []


def _poser_acmi(db, banc, session_id) -> None:
    """Pose un ACMI en mémoire sur la session, puis la recalcule."""
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w") as zf:
        zf.writestr("essai.txt.acmi", ACMI_TEXTE)
    octets = tampon.getvalue()
    chemin = banc / "essai_acmi.zip.acmi"
    chemin.write_bytes(octets)
    db.add(DebriefUpload(
        session_id=session_id, kind="acmi", filename="essai.zip.acmi",
        sha256=hashlib.sha256(octets).hexdigest(), raw_stored_path=str(chemin),
    ))
    asyncio.run(engine.recompute_session(db, session_id))


def _session(db, session_id) -> DebriefSession:
    return next(s for s in db.lignes[DebriefSession] if s.id == session_id)


def test_rrlog_qui_fait_foi_ne_lit_pas_l_acmi(banc, monkeypatch) -> None:
    def _leve(*_args, **_kwargs):
        raise AssertionError("l'ACMI ne doit pas être lu quand le .rrlog fait foi")

    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    sid = recu.session_id
    assert _session(db, sid).serveur_fait_foi is True
    monkeypatch.setattr(engine.acmi_mod, "parse_acmi", _leve)
    _poser_acmi(db, banc, sid)

    assert _session(db, sid).acmi_present is False
    # L'ACMI est gardé, sans effet.
    assert sorted(u.kind for u in db.lignes[DebriefUpload] if u.session_id == sid) == ["acmi", "rrlog"]


def test_rrlog_endormi_garde_l_acmi(banc) -> None:
    entete = "H\trrlog\t4\t0.2.0\tMission_Essai\tCaucasus\t2026-11-23\t68000\t2026-11-23T19:00:00Z"
    lignes = [entete]
    for oid in (500, 501, 502):
        lignes += [
            f"O\t1.000\t{oid}\t1\tavion\tF-4E-45MC\tNom {oid}\t1\t47",
            f"P\t2.000\t{oid}\t1000\t2000\t100\t0\t50.0",
            f"P\t4.000\t{oid}\t1100\t2100\t200\t0\t60.0",
        ]
    lignes += [
        "E\t10.000\t1\tS_EVENT_DEAD\t500" + "\t" * 16,
        "Z\t2026-11-23T19:20:00Z\t1200.000\tcollecteur:pont muet",
    ]
    octets = ("\n".join(lignes) + "\n").encode("utf-8")
    chemin = banc / "endormi.rrlog"
    chemin.write_bytes(octets)
    assert rrlog.fait_foi(rrlog.lire(chemin)) is False

    db = _base()
    recu = lire_rrlog(db, banc, octets)
    assert recu.etat == "ingere"
    sid = recu.session_id
    assert _session(db, sid).serveur_fait_foi is False
    _poser_acmi(db, banc, sid)

    assert _session(db, sid).acmi_present is True
