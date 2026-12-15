"""Lot « L'altitude et la vitesse max tirées du journal du serveur DCS » (`rr-v1.1.0+25`) --
le lecteur du `.rrlog` garde, par objet, le max de l'altitude et de la vitesse ; le moteur
les prend là, ainsi que le titre, l'heure et la durée de la session, avant l'ACMI ; l'ACMI n'est pas lu.

1. `test_lecteur_maxima` -- un `.rrlog` v4 écrit par le test : `maxima` sur tous les `P` d'un
   objet ; `dernier_p` (le cimetière) inchangé.
2. `test_maxima_fixture_v4` -- les huit vies de la fixture v4 : les valeurs mesurées.
3. `test_rrlog_passe_avant_l_acmi` -- un `.rrlog` qui fait foi et un ACMI qui diffère : titre,
   heure, date, durée, altitude et vitesse viennent du `.rrlog`.
4. `test_debrief_log_garde_l_acmi` -- un `debrief.log` seul : l'ACMI reste la source du titre,
   de l'heure et de l'altitude ; pas de vitesse.
5. `test_rrlog_v6_donne_l_agl` -- le même `.rrlog` en v6 (lot `rr-v1.3.0+16`) : `stats["agl_max"]`.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import sys
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.debrief import engine, rrlog
from app.debrief_models import DebriefFlight, DebriefSession, DebriefUpload
from test_rrlog_ingestion import FIXTURES, _base, banc, deposer, lire_rrlog  # noqa: F401 -- `banc` est une fixture pytest
from test_rrlog_v5 import _en_v5, _v4
from test_rrlog_v6 import _en_v6

ACMI_TITRE = "Titre_ACMI"
ACMI_HEURE = datetime(2026, 11, 24, 8, 15, 0, tzinfo=timezone.utc)
ACMI_ALT_F1 = 9999.0
ACMI_ALT_F16 = 8888.0
ACMI_TEXTE = "\n".join([
    "FileType=text/acmi/tacview",
    "FileVersion=2.2",
    "0,ReferenceTime=2026-11-23T12:00:00Z,Title=" + ACMI_TITRE + ",RecordingTime=2026-11-24T08:15:00Z",
    "#0.00",
    f"101,T=1|2|{ACMI_ALT_F1},Type=Air+FixedWing,Name=Mirage-F1EE,Pilot=Joueur 31,Color=Red",
    f"102,T=1|2|{ACMI_ALT_F16},Type=Air+FixedWing,Name=F-16C_50,Pilot=Joueur 4,Color=Blue",
    "#20000.00",
    "",
])
MAXIMA_V4 = {
    "16777732": (1869.0, 176.0), "16777730": (25.0, 0.0), "16777736": (60.0, 0.0),
    "16777731": (61.0, 19.8), "16777992": (1552.0, 301.2), "16777735": (25.0, 0.0),
    "16777734": (61.0, 21.9), "16777733": (506.0, 142.4),
}


def _p(t, oid, alt, vit) -> str:
    return f"P\t{t}\t{oid}\t1000\t2000\t{alt}\t0\t{vit}"


def _o(oid) -> str:
    return f"O\t1.000\t{oid}\t1\tavion\tF-4E-45MC\tNom {oid}\t1\t47"


def test_lecteur_maxima(tmp_path) -> None:
    entete = "H\trrlog\t4\t0.2.0\tMission_Essai\tCaucasus\t2026-11-23\t68000\t2026-11-23T19:00:00Z"
    lignes = [
        entete, _o(500),
        _p("2.000", 500, 100, "50.0"), _p("4.000", 500, 2500, "210.5"), _p("6.000", 500, 900, "120.0"),
        _o(501), _p("2.000", 501, 40, "7.5"),
        # Le premier objet meurt sans position dans son `E` : le cimetière lit son dernier `P`.
        "E\t10.000\t1\tS_EVENT_DEAD\t500" + "\t" * 16,
    ]
    chemin = tmp_path / "essai.rrlog"
    chemin.write_text("\n".join(lignes) + "\n", encoding="utf-8")
    lu = rrlog.lire(chemin)
    assert set(lu.maxima) == {"500", "501"}
    assert lu.maxima["500"] == (2500.0, 210.5)
    assert lu.maxima["501"] == (40.0, 7.5)
    # `dernier_p` ne change pas : l'objet mort est au cimetière à la position de son dernier `P`.
    assert [(g.x, g.y, g.alt) for g in lu.graveyard] == [(1000.0, 2000.0, 900.0)]

    # Un champ illisible n'entre pas dans le max ; tous illisibles : `(None, None)`.
    lignes[-1:-1] = [_p("8.000", 500, "x", "300.0"), _o(502), _p("2.000", 502, "?", "")]
    chemin.write_text("\n".join(lignes) + "\n", encoding="utf-8")
    lu = rrlog.lire(chemin)
    assert lu.maxima["500"] == (2500.0, 300.0)
    assert lu.maxima["502"] == (None, None)
    assert [(g.x, g.y) for g in lu.graveyard] == [(1000.0, 2000.0)]


def test_maxima_fixture_v4() -> None:
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    for oid, attendu in MAXIMA_V4.items():
        assert lu.maxima[oid] == attendu, oid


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


def _vols(db, session_id) -> dict:
    return {f.object_id: f for f in db.lignes[DebriefFlight] if f.session_id == session_id}


def test_rrlog_passe_avant_l_acmi(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    sid = recu.session_id
    duree_sans_acmi = _session(db, sid).duration_s
    assert duree_sans_acmi is not None and duree_sans_acmi < 20000
    _poser_acmi(db, banc, sid)

    session = _session(db, sid)
    assert session.acmi_present is False
    assert session.title == "Mission_Raid"
    assert session.reference_time == datetime(2026, 11, 23, 19, 32, 13, tzinfo=timezone.utc)
    assert session.mission_date.isoformat() == "2026-11-23"
    assert session.duration_s == duree_sans_acmi
    vols = _vols(db, sid)
    assert set(MAXIMA_V4) <= set(vols)
    for oid, (alt, vit) in MAXIMA_V4.items():
        assert vols[oid].stats["alt_max"] == alt
        assert vols[oid].stats["vitesse_max"] == vit
        # Lot `rr-v1.3.0+16` : le fichier est une v4 -- pas d'`agl`.
        assert vols[oid].stats["agl_max"] is None
    # Lot « Le journal du serveur DCS remplace l'ACMI » : l'ACMI n'est plus lu -- aucun vol ne
    # le rejoint, et aucun ne porte son altitude.
    assert not any(f.acmi_track_id for f in vols.values())
    assert all(f.stats["alt_max"] not in (ACMI_ALT_F1, ACMI_ALT_F16) for f in vols.values())


def test_rrlog_v6_donne_l_agl(banc) -> None:
    # Lot `rr-v1.3.0+16` : la même fixture en v6 (`agl` = `int(alt) - 100` des avions et hélicoptères) ;
    # le vol porte `agl_max`, l'altitude max tronquée moins 100 ; l'`alt_max` ne bouge pas.
    db = _base()
    recu = lire_rrlog(db, banc, _en_v6(_en_v5(_v4())[0]).encode("utf-8"))
    vols = _vols(db, recu.session_id)
    connus = 0
    for oid, (alt, _vit) in MAXIMA_V4.items():
        stats = vols[oid].stats
        assert stats["alt_max"] == alt
        if stats["alt_max"] is not None:
            connus += 1
            assert stats["agl_max"] == int(stats["alt_max"]) - 100, oid
    assert connus == len(MAXIMA_V4)


def test_debrief_log_garde_l_acmi(banc) -> None:
    db = _base()
    resume = deposer(db, "debrief_v4.log.gz")
    sid = uuid.UUID(resume["session_id"])
    _poser_acmi(db, banc, sid)

    session = _session(db, sid)
    assert session.title == ACMI_TITRE
    assert session.reference_time == ACMI_HEURE
    vols = _vols(db, sid).values()
    assert any(f.stats["alt_max"] in (ACMI_ALT_F1, ACMI_ALT_F16) for f in vols)
    assert all(f.stats["vitesse_max"] is None for f in vols)
