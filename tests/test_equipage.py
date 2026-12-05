"""Lot « Le vol multiplace » (rr-v1.2.0+2, R2 à R6, R10) : un vol, chaque membre de
l'équipage à son siège -- hors ligne, ni base ni réseau.

La fixture `tests/fixtures/equipage/` est tirée de trois `debrief.log` réels d'une même
session, réduits aux évènements des trois F-14 (16780291, 16780297, 16780547) et anonymisés
(Alpha, Bravo, Charlie ; chemins `C:\\Users\\pilote\\…`) ; `equipage_v5.rrlog` est construite
sur le format v5 et rejoue le même cas. Alpha pilote 16780291 puis 16780547 ; Bravo pilote
16780297, puis monte en RIO dans 16780547 en vol (t = 5122,6) jusqu'à la fin (t = 5651,1).

1. `test_le_cas_reel` -- le tableau « voulu » : 16780291 et 16780297 sans équipier,
   16780297 sans l'indicatif d'Alpha, 16780547 piloté par Alpha avec Bravo au siège 2 de
   5122,6 à 5651,1 (528,5 s, aucun kill), l'AIM-9M à Alpha seul.
2. `test_les_deux_ordres_de_depot` -- les mêmes résultats quand Charlie dépose d'abord.
3. `test_le_dossier_de_bravo` -- ses deux vols, 16780297 entier et 16780547 sa fenêtre (F, A).
4. `test_le_bilan_de_la_session` -- trois vols F-14, quatre kills ; 16780547 compté une fois
   pour l'escadrille (de son pilote), Bravo parmi les pilotes.
5. `test_un_equipage_complet` -- un équipier à bord du début à la fin : les stats du vol.
6. `test_la_fixture_rrlog` -- le `.rrlog` donne le même équipage ; réunies, les deux
   sources ne donnent qu'une ligne.
7. `test_un_seul_depot` -- le seul journal de Bravo : 16780547 sans pilote, Bravo au siège 2.
8. `test_le_vol_a_l_ecran` -- `equipage` et `multiplace` dans la charge d'un vol, sans `ucid`.
9. `test_la_ligne_j_reprise` -- addendum 1 (A3) : une `J` `reprise` au slot `S_2` vaut présence
   au siège et ne ferme rien ; une `reprise` au slot du pilote ne change pas l'équipage.
10. `test_un_vehicule_pris_en_cours_de_mission` -- addendum 1 (A4) : la prise `PLAYER` d'un
    véhicule terrestre né plus tôt reste au déposant, sans équipage.
11. `test_un_equipier_une_ligne` -- addendum 2 (B1) : l'équipier du `.rrlog` sans profil lié et
    celui du `debrief.log` ne font qu'une ligne, au profil du déposant.
12. `test_le_siege_du_rrlog` -- addendum 2 (B2) : trois membres, un `.rrlog` qui ne fait pas foi,
    fenêtres égales -- le siège du `.rrlog`, un siège par membre ; les lectures triées par siège.
13. `test_le_saut_en_solo_dans_un_avion_ia` -- addendum 2 (B3) : la prise `PLAYER` d'un
    `FA-18C_hornet` IA né à t = 0 reste au déposant.
14. `test_la_naissance_dans_le_journal_du_deposant` -- addendum 2 (B4) : un tiers journal qui
    date l'appareil 1,5 s avant la prise du pilote n'en fait pas un équipier.
15. `test_identify_retire_le_siege` -- addendum 2 (B5) : désigner pilote un équipier du vol lui
    retire sa ligne d'équipage, au même geste.
16. `test_le_mi8_est_un_multiplace` -- addendum 3 (D1) : la prise `PLAYER` tardive d'un `Mi-8MT`
    est un siège.
17. `test_l_equipier_connecte_tard` -- addendum 3 (D2) : le seul journal de Bravo ne voit 16780547
    qu'à sa prise ; celui de Charlie le voit au décollage -- Bravo au siège 2, pas pilote.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.debrief import api, engine, rrlog
from app.debrief.debriefer import DebriefEvent, DebriefHeader, DebriefLogData, parse_debrief_log
from app.debrief_models import (
    DebriefFlight,
    DebriefFlightEquipage,
    DebriefSession,
    DebriefUpload,
    ProfileDcsUcid,
)
from app.models import Profile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_rrlog_ucid import B as PROFIL_B, _base, banc, client  # noqa: E402,F401 -- fixtures pytest

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "equipage"
ALPHA, BRAVO, CHARLIE = 101, 102, 103
JOURNAUX = {"alpha": ALPHA, "bravo": BRAVO, "charlie": CHARLIE}
SESSION = uuid.UUID("00000000-0000-0000-0000-00000000e001")
F14 = ("16780291", "16780297", "16780547")


def _paires(ordre=("alpha", "bravo", "charlie"), retouche=None):
    """Les journaux de la fixture, déposés dans `ordre` (une seconde d'écart chacun)."""
    debut = datetime(2026, 12, 3, 21, 25, tzinfo=timezone.utc)
    paires = []
    for i, nom in enumerate(ordre):
        upload = DebriefUpload(
            id=nom, sha256=nom, kind="debrief", filename=f"{nom}.log",
            depositor_profile_id=JOURNAUX[nom], uploaded_at=debut + timedelta(seconds=i),
        )
        journal = parse_debrief_log(FIXTURES / f"{nom}_debrief.log")
        if retouche is not None:
            journal = retouche(nom, journal)
        paires.append((upload, journal))
    return paires


def _calculer(monkeypatch, paires, equipiers_rrlog=None, rrlog_d_abord=False):
    """Le chemin de `recompute_session`, sans base : ordre des dépôts, prises à bord,
    identités, vols, équipage, statistiques. Rend les vols par `object_id`."""
    async def _aucun_profil(db, callsign):
        return None

    monkeypatch.setattr(engine, "_match_profile_by_callsign", _aucun_profil)
    paires = engine._ordre_des_depots(paires)
    types = engine._collect_object_types(paires)
    prises = engine._prises_a_bord(paires, types)
    identites = asyncio.run(engine._resolve_identities(None, paires, types, prises))
    vols = engine._build_flights(
        acmi_data=None, debrief_pairs=paires, object_types=types, identities=identites
    )
    engine._poser_equipages(vols, prises.equipiers, equipiers_rrlog or {}, rrlog_d_abord)
    fusion = engine._merge_events(paires)
    fusion = fusion + engine._kills_probables(fusion, None)
    engine._compute_flight_stats(vols, fusion, None, paires)
    return {v.object_id: v for v in vols}


def _equipage(vol) -> list[tuple]:
    return [(e.siege, e.profile_id, round(e.t_debut, 1), round(e.t_fin, 1)) for e in vol.equipage]


def _resume(vols) -> dict:
    return {
        oid: (
            vols[oid].pilote_profile_id,
            vols[oid].pilot_callsign,
            _equipage(vols[oid]),
            [(k["weapon"], round(k["t"])) for k in vols[oid].stats["kills"]],
        )
        for oid in F14
    }


def _vers_orm(vol) -> DebriefFlight:
    """Le vol calculé tel que `_persist_flights` l'écrit (sans base)."""
    flight_id = engine._deterministic_uuid("flight", str(SESSION), vol.natural_key())
    return DebriefFlight(
        id=flight_id, session_id=SESSION, object_id=vol.object_id, acmi_track_id=None,
        aircraft_type=vol.aircraft_type, coalition=vol.coalition,
        pilote_profile_id=vol.pilote_profile_id, pilot_callsign=vol.pilot_callsign,
        identity_state=vol.identity_state, identity_source=vol.identity_source,
        t_start=vol.t_start, t_end=vol.t_end, slot_mission=None, mission_id_dcs=None,
        stats=vol.stats, periode=None, periode_corrigee=None, ucid=vol.ucid,
        equipage=engine._lignes_d_equipage(flight_id, vol, []),
    )


def test_le_cas_reel(monkeypatch) -> None:
    vols = _calculer(monkeypatch, _paires())
    assert _resume(vols) == {
        "16780291": (ALPHA, "[XX] Alpha", [], []),
        # R5 : l'indicatif d'Alpha ne vient plus de 16780547, que Bravo occupait en RIO.
        "16780297": (BRAVO, None, [], [
            ("AIM-54C-Mk60", 3517), ("AIM-54C-Mk60", 3793), ("AIM-54C-Mk60", 3807),
        ]),
        "16780547": (ALPHA, "[XX] Alpha", [(2, BRAVO, 5122.6, 5651.1)], [("AIM-9M", 3708)]),
    }
    bravo = vols["16780547"].equipage[0]
    assert bravo.source == "debrief"
    assert bravo.t_fin - bravo.t_debut == pytest.approx(528.5, abs=0.1)
    assert bravo.stats["flight_time_s"] == round(bravo.t_fin - bravo.t_debut, 1)
    assert bravo.stats["kills"] == []
    assert not engine._couvre_le_vol(bravo, vols["16780547"])
    # Une prise d'équipier n'est jamais une vie du déposant.
    assert engine._vies_des_deposants(_paires())["16780547"] == ALPHA


def test_les_deux_ordres_de_depot(monkeypatch) -> None:
    un = _resume(_calculer(monkeypatch, _paires(("alpha", "bravo", "charlie"))))
    autre = _resume(_calculer(monkeypatch, _paires(("charlie", "bravo", "alpha"))))
    assert un == autre


def _dossier(vols, profil):
    """Les couples (vol, session) du membre, comme `_fiche_publique` les assemble."""
    session = NS(id=SESSION, mission_date=date(2026, 12, 3), campaign_id=None, title="Mission_Equipage",
                 display_name=None, nature="mission")
    orm = [_vers_orm(v) for v in vols.values()]
    couples = [(f, session) for f in orm if f.pilote_profile_id == profil]
    couples += [(api._VolAuSiege(f, ligne), session) for f in orm for ligne in f.equipage
                if ligne.profile_id == profil]
    return couples


def test_le_dossier_de_bravo(monkeypatch) -> None:
    vols = _calculer(monkeypatch, _paires())
    couples = _dossier(vols, BRAVO)
    assert sorted(f.object_id for f, _s in couples) == ["16780297", "16780547"]
    synthese = api._synthese_membre(couples, {})
    entier = vols["16780297"].t_end - vols["16780297"].t_start
    assert synthese["participation"]["missions"] == 1
    assert synthese["participation"]["heures"] == round((entier + 528.428) / 3600, 1)
    assert synthese["appareils"] == [{"type": "F-14BU", "missions": 1, "heures": round((entier + 528.428) / 3600, 1)}]
    dossier = api._dossier_prive(couples, {SESSION: {}}, {})
    assert dossier["vols"] == 2
    assert dossier["victoires"] == {"air": 3, "sol": 0}
    carnet = {ligne["flight_id"]: ligne for ligne in dossier["carnet"]}
    rio = carnet[str(engine._deterministic_uuid("flight", str(SESSION), "do:16780547"))]
    assert rio["siege"] == 2 and rio["victoires"] == 0 and rio["duree_s"] == pytest.approx(528.4, abs=0.1)
    pilote = carnet[str(engine._deterministic_uuid("flight", str(SESSION), "do:16780297"))]
    assert "siege" not in pilote and pilote["victoires"] == 3
    # Le dossier d'Alpha garde ses deux vols, l'AIM-9M compris.
    assert api._dossier_prive(_dossier(vols, ALPHA), {SESSION: {}}, {})["victoires"] == {"air": 1, "sol": 0}


def test_le_bilan_de_la_session(monkeypatch) -> None:
    vols = _calculer(monkeypatch, _paires())
    orm = [_vers_orm(vols[oid]) for oid in F14]
    assert api._bilan_des_vols(orm, {})["n_kills_validated"] == 4
    assert api._pilotes_des_vols(orm) == {ALPHA, BRAVO}
    jour = date(2026, 12, 3)
    appartenances = {
        pid: [NS(profile_id=pid, squadron_id=7, started_at=datetime(2026, 1, 1, tzinfo=timezone.utc), ended_at=None)]
        for pid in (ALPHA, BRAVO)
    }
    unite = api._unites_au_jour_du_vol([(f, jour) for f in orm], appartenances, {})[7]
    assert unite["activite"]["sorties"] == 3 and unite["activite"]["pilotes"] == 2
    assert unite["bilan"]["n_kills_validated"] == 4
    # Sans pilote rattaché, le vol compte pour l'escadrille de son premier équipier rattaché.
    sans_pilote = _vers_orm(replace(vols["16780547"], pilote_profile_id=None))
    assert api._membre_de_l_unite(sans_pilote) == BRAVO
    assert api._est_vol_escadre(sans_pilote, None)


def test_un_equipage_complet(monkeypatch) -> None:
    # Variante : Bravo prend 16780547 à sa naissance, comme Alpha, qui a déposé avant lui.
    def a_la_naissance(nom, journal):
        if nom != "bravo":
            return journal
        journal.events = [
            replace(e, t=2141.753) if e.type == "under control" and e.initiator_object_id == "16780547" else e
            for e in journal.events
        ]
        return journal

    vols = _calculer(monkeypatch, _paires(retouche=a_la_naissance))
    vol = vols["16780547"]
    assert (vol.pilote_profile_id, _equipage(vol)) == (ALPHA, [(2, BRAVO, 2141.8, 5651.1)])
    assert engine._couvre_le_vol(vol.equipage[0], vol)
    assert vol.equipage[0].stats == vol.stats


class _Resultat:
    def __init__(self, lignes):
        self._lignes = lignes

    def scalars(self):
        return self

    def all(self):
        return self._lignes


class _FausseBase:
    """Ce que `_rattacher_equipiers` lit : les comptes DCS liés, les profils, les noms retenus."""

    def __init__(self, ucids, profils):
        self._par_entite = {ProfileDcsUcid: ucids, Profile: profils}

    async def execute(self, requete):
        return _Resultat(self._par_entite.get(requete.column_descriptions[0]["entity"], []))


def test_la_fixture_rrlog(monkeypatch) -> None:
    lu = rrlog.lire(FIXTURES / "equipage_v5.rrlog")
    assert rrlog.fait_foi(lu)
    equipiers = engine._equipages_rrlog([(None, lu)])
    assert [(e.siege, e.nom, e.t_debut, e.t_fin, e.source) for e in equipiers["16780547"]] == [
        (2, "[XX] Bravo", 5122.622, 5651.05, "rrlog")
    ]
    assert set(equipiers) == {"16780547"}
    # Le profil par le compte DCS lié.
    base = _FausseBase(
        [ProfileDcsUcid(ucid=equipiers["16780547"][0].ucid, profile_id=BRAVO, origine="debrief")],
        [Profile(id=BRAVO, username="bravo", global_name="Bravo")],
    )
    asyncio.run(engine._rattacher_equipiers(base, equipiers["16780547"]))
    debrief = _calculer(monkeypatch, _paires())
    rrlog_seul = _calculer(monkeypatch, _paires(), {
        "16780547": [replace(e) for e in equipiers["16780547"]]
    }, rrlog_d_abord=True)
    assert _equipage(rrlog_seul["16780547"]) == _equipage(debrief["16780547"]) == [(2, BRAVO, 5122.6, 5651.1)]
    # Les deux sources réunies : une ligne, celle du `.rrlog` quand il fait foi.
    assert [e.source for e in rrlog_seul["16780547"].equipage] == ["rrlog"]
    assert rrlog_seul["16780547"].equipage[0].stats == debrief["16780547"].equipage[0].stats
    # Le pilote d'après le `.rrlog` ne change pas : un siège n'est jamais le pilote.
    assert [v.nom for v in lu.vies if v.object_id == "16780547"] == ["[XX] Alpha"]


def test_un_seul_depot(monkeypatch) -> None:
    vols = _calculer(monkeypatch, _paires(("bravo",)))
    vol = vols["16780547"]
    assert vol.pilote_profile_id is None
    assert _equipage(vol) == [(2, BRAVO, 5122.6, 5651.1)]
    assert vols["16780297"].pilote_profile_id == BRAVO and vols["16780297"].equipage == []


def test_le_vol_a_l_ecran(monkeypatch) -> None:
    vols = _calculer(monkeypatch, _paires())
    vol = _vers_orm(vols["16780547"])
    vol.equipage[0].ucid = "ne-sort-jamais"
    charge = api._flight_to_dict(vol, nom="Alpha", noms={BRAVO: "Bravo"})
    assert charge["multiplace"] is True
    assert charge["equipage"] == [{
        "siege": 2, "profil": {"id": str(BRAVO), "nom": "Bravo"}, "nom": None,
        "t_debut": 5122.622, "t_fin": 5651.05, "complet": False,
    }]
    assert "ne-sort-jamais" not in repr(api._flight_to_dict(vol, stats_equipage=True))
    assert api._flight_to_dict(_vers_orm(vols["16780297"]))["multiplace"] is False


def _equipage_rrlog(chemin) -> list[tuple]:
    lu = rrlog.lire(chemin)
    return [(e.siege, e.nom, e.t_debut, e.t_fin) for e in engine._equipages_rrlog([(None, lu)]).get("16780547", [])]


def test_la_ligne_j_reprise(tmp_path) -> None:
    lignes = (FIXTURES / "equipage_v5.rrlog").read_text(encoding="utf-8").rstrip("\n").split("\n")
    ub, ua = "b2" * 16, "a1" * 16

    def reprise(t, jid, nom, ucid, slot):
        return "\t".join(["J", f"{t:.3f}", "2026-12-03T21:22:00Z", "reprise", jid, nom, ucid, "2", slot])

    def ecrire(nom, texte):
        chemin = tmp_path / nom
        chemin.write_text("\n".join(texte) + "\n", encoding="utf-8")
        return chemin

    attendu = [(2, "[XX] Bravo", 5122.622, 5651.05)]
    assert _equipage_rrlog(FIXTURES / "equipage_v5.rrlog") == attendu
    # Une `reprise` au siège pendant la fenêtre ne la ferme pas ; une `reprise` du pilote à son slot ne change rien.
    fin = lignes.index(next(l for l in lignes if l.startswith("E\t5531.982")))
    avec = lignes[:fin] + [reprise(5300.0, "3", "[XX] Bravo", ub, "1000295_2"),
                           reprise(5300.0, "2", "[XX] Alpha", ua, "1000295")] + lignes[fin:]
    assert _equipage_rrlog(ecrire("avec_reprise.rrlog", avec)) == attendu
    # Une `reprise` ne ferme aucune fenêtre, même sans siège : la fenêtre court jusqu'à la déconnexion.
    sans_siege = lignes[:fin] + [reprise(5300.0, "3", "[XX] Bravo", ub, "")] + lignes[fin:]
    assert _equipage_rrlog(ecrire("reprise_sans_siege.rrlog", sans_siege)) == attendu
    # La `reprise` seule (sans la ligne `slot`) ouvre la fenêtre de l'équipier à son `t`.
    seule = [reprise(5122.622, "3", "[XX] Bravo", ub, "1000295_2") if l.startswith("J\t5122.622") else l
             for l in lignes]
    assert _equipage_rrlog(ecrire("reprise_seule.rrlog", seule)) == attendu
    lu = rrlog.lire(tmp_path / "reprise_seule.rrlog")
    assert [v.nom for v in lu.vies if v.object_id == "16780547"] == ["[XX] Alpha"]


def test_un_vehicule_pris_en_cours_de_mission(monkeypatch) -> None:
    def ev(i, t, type_, oid, nom):
        return DebriefEvent(
            index=i, t=t, type=type_, initiator_object_id=oid, initiator_pilot_name=nom,
            initiator_unit_type="M-1 Abrams", initiator_mission_id=None, initiator_coalition="2",
            target_object_id=None, target_pilot_name=None, target_unit_type=None, weapon=None,
            event_id=str(i), linked_event_id=None, target_slot=None, target_mission_id=None, raw={},
        )

    journal = DebriefLogData(header=DebriefHeader(), graveyard=[], events=[
        ev(1, 12.0, "engine startup", "16777300", "M-1 Abrams"),
        ev(2, 1500.0, "under control", "16777300", "PLAYER"),
        ev(3, 1900.0, "relinquished", "16777300", "PLAYER"),
    ])
    upload = DebriefUpload(id="v", sha256="v", kind="debrief", filename="v.log", depositor_profile_id=CHARLIE)
    vols = _calculer(monkeypatch, [(upload, journal)])
    assert (vols["16777300"].pilote_profile_id, vols["16777300"].identity_source) == (CHARLIE, "under_control")
    assert vols["16777300"].equipage == []


def test_un_equipier_une_ligne(monkeypatch) -> None:
    lu = rrlog.lire(FIXTURES / "equipage_v5.rrlog")
    sans_profil = engine._equipages_rrlog([(None, lu)])   # aucun compte lié : profil inconnu
    assert [e.profile_id for e in sans_profil["16780547"]] == [None]
    for fait_foi in (True, False):
        vols = _calculer(monkeypatch, _paires(), {
            "16780547": [replace(e) for e in sans_profil["16780547"]]
        }, rrlog_d_abord=fait_foi)
        assert _equipage(vols["16780547"]) == [(2, BRAVO, 5122.6, 5651.1)]
        assert vols["16780547"].equipage[0].nom == "[XX] Bravo"


def _eq(siege, profil, source, debut=100.0, fin=900.0):
    return engine.EquipierCalcule(siege=siege, profile_id=profil, nom=None, ucid=None,
                                  t_debut=debut, t_fin=fin, source=source)


def test_le_siege_du_rrlog() -> None:
    # Le Mi-8MTV2 (type DCS `Mi-8MT`) : le pilote et trois membres, aux mêmes fenêtres.
    vol = engine.ComputedFlight(
        object_id="9001", acmi_track_id=None, aircraft_type="Mi-8MT", coalition="2",
        pilote_profile_id=200, pilot_callsign=None, identity_state="nomme",
        identity_source="under_control", t_start=50.0, t_end=1000.0, slot_mission=None,
        mission_id_dcs=None,
    )
    debrief = {"9001": [_eq(2, 201, "debrief"), _eq(3, 202, "debrief"), _eq(4, 203, "debrief")]}
    rrlog_eq = {"9001": [_eq(2, 202, "rrlog"), _eq(3, 203, "rrlog")]}   # ne fait pas foi
    engine._poser_equipages([vol], debrief, rrlog_eq, False)
    assert [(e.siege, e.profile_id) for e in vol.equipage] == [(2, 202), (3, 203), (4, 201)]
    assert len({e.siege for e in vol.equipage}) == 3
    # Les lectures se trient par (siège, t_debut, id), quel que soit l'ordre de la liste.
    orm = DebriefFlight(id=uuid.uuid4(), session_id=SESSION, object_id="9001", aircraft_type="Mi-8MT",
                        coalition="2", pilote_profile_id=None, identity_state="anonyme", t_start=50.0,
                        t_end=1000.0, stats={}, equipage=[
                            DebriefFlightEquipage(id=uuid.uuid4(), siege=s_, profile_id=p_, t_debut=100.0,
                                                  t_fin=900.0, source="rrlog", stats={})
                            for s_, p_ in ((4, 201), (2, 202), (3, 203))
                        ])
    assert api._membre_de_l_unite(orm) == 202
    assert [e["siege"] for e in api._flight_to_dict(orm)["equipage"]] == [2, 3, 4]


def _ev(i, t, type_, oid, nom, ut):
    return DebriefEvent(
        index=i, t=t, type=type_, initiator_object_id=oid, initiator_pilot_name=nom,
        initiator_unit_type=ut, initiator_mission_id=None, initiator_coalition="2",
        target_object_id=None, target_pilot_name=None, target_unit_type=None, weapon=None,
        event_id=str(i), linked_event_id=None, target_slot=None, target_mission_id=None, raw={},
    )


def _journal_de(profil, sha, *events):
    upload = DebriefUpload(id=sha, sha256=sha, kind="debrief", filename=f"{sha}.log",
                           depositor_profile_id=profil)
    return upload, DebriefLogData(header=DebriefHeader(), graveyard=[], events=list(events))


def test_le_saut_en_solo_dans_un_avion_ia(monkeypatch) -> None:
    # RCtrl+J : le joueur saute dans l'avion IA de son ailier, né au début de la mission.
    paire = _journal_de(
        ALPHA, "a",
        _ev(1, 0.0, "takeoff", "16777500", "FA-18C_hornet", "FA-18C_hornet"),
        _ev(2, 500.0, "under control", "16777500", "PLAYER", "FA-18C_hornet"),
        _ev(3, 900.0, "land", "16777500", "FA-18C_hornet", "FA-18C_hornet"),
    )
    vol = _calculer(monkeypatch, [paire])["16777500"]
    assert (vol.pilote_profile_id, vol.identity_source, vol.equipage) == (ALPHA, "under_control", [])


def test_la_naissance_dans_le_journal_du_deposant(monkeypatch) -> None:
    pilote = _journal_de(
        ALPHA, "a",
        _ev(1, 100.0, "under control", "16777600", "PLAYER", "F-14BU"),
        _ev(2, 200.0, "takeoff", "16777600", "F-14BU", "F-14BU"),
    )
    # Un tiers journal date le même appareil 1,5 s plus tôt (l'écart d'horloge entre journaux).
    tiers = _journal_de(CHARLIE, "c", _ev(1, 98.5, "engine startup", "16777600", "F-14BU", "F-14BU"))
    vol = _calculer(monkeypatch, [pilote, tiers])["16777600"]
    assert (vol.pilote_profile_id, vol.equipage) == (ALPHA, [])


def test_identify_retire_le_siege(client) -> None:
    db = client.db = _base()
    session = DebriefSession(title="Mission", sim="dcs")
    db.add(session)
    vol = DebriefFlight(
        session_id=session.id, object_id="16777700", aircraft_type="F-14BU", coalition="2",
        identity_state="anonyme", stats={}, t_start=0.0, t_end=1000.0,
        equipage=[DebriefFlightEquipage(siege=2, profile_id=PROFIL_B, t_debut=400.0, t_fin=1000.0,
                                        source="debrief", stats={})],
    )
    db.add(vol)
    r = client.requete("POST", f"/api/debrief/sessions/{session.id}/flights/{vol.id}/identify",
                       json={"pilote_profile_id": PROFIL_B})
    assert r.status_code == 200
    assert r.json()["pilote_profile_id"] == str(PROFIL_B)
    assert r.json()["equipage"] == [] and r.json()["multiplace"] is False
    assert vol.equipage == []


def test_le_mi8_est_un_multiplace(monkeypatch) -> None:
    paire = _journal_de(
        BRAVO, "b",
        _ev(1, 0.0, "takeoff", "16777800", "Mi-8MT", "Mi-8MT"),
        _ev(2, 500.0, "under control", "16777800", "PLAYER", "Mi-8MT"),
        _ev(3, 900.0, "land", "16777800", "Mi-8MT", "Mi-8MT"),
    )
    vol = _calculer(monkeypatch, [paire])["16777800"]
    assert vol.pilote_profile_id is None
    assert _equipage(vol) == [(2, BRAVO, 500.0, 900.0)]


def test_l_equipier_connecte_tard(monkeypatch) -> None:
    # Bravo connecté tard : son journal ne voit 16780547 qu'à partir de sa prise (t = 5122,6).
    def connecte_tard(nom, journal):
        if nom == "bravo":
            journal.events = [
                e for e in journal.events
                if "16780547" not in (e.initiator_object_id, e.target_object_id) or (e.t or 0) >= 5122.0
            ]
        return journal

    paires = _paires(("bravo", "charlie"), retouche=connecte_tard)
    vols = _calculer(monkeypatch, paires)
    vol = vols["16780547"]
    assert vol.pilote_profile_id is None
    assert _equipage(vol) == [(2, BRAVO, 5122.6, 5651.1)]
