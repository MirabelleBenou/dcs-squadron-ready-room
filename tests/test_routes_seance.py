"""Lot « La route prévue » (`rr-v2.0.1+17`) -- les routes d'une séance côté base : la purge qui les garde, la fusion
qui emporte les choix, la lecture des routes d'une séance (évènement privé compris) et le choix à la main. Hors ligne -- ni base, ni réseau : la base en mémoire de `test_rrlog_ingestion.py`, qui
apprend ici les `insert … on conflict`, les `and` / `or` et les lectures d'une ligne ; les routes s'appellent
directement ; les fichiers vont dans `tmp_path`. Les données sont fictives.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.sql import operators
from sqlalchemy.sql.dml import Delete, Insert, Update
from sqlalchemy.sql.elements import BindParameter, BooleanClauseList, Grouping
from sqlalchemy.sql.functions import FunctionElement

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import depots
from app.config import settings
from app.debrief import api as dapi
from app.debrief import carte, engine, routes_prevues, routes_seance
from app.debrief import pistes as pistes_mod
from app.debrief.schemas import DeplacerPayload, FusionnerPayload
from app.debrief_models import (
    DebriefEvent, DebriefFlight, DebriefSession, DebriefUpload, RouteChoix, RouteGardee,
)
from app.models import Depot, Event, OccurrenceOverride, Presence, Profile, RoleCapability
from test_rrlog_ingestion import FausseBase, _valeur, banc, deposer  # noqa: F401 -- `banc` est une fixture pytest
from test_rrlog_sources import ADMIN, _BaseLot, _base_lot, _modele, admin  # noqa: F401 -- `admin` est une fixture

# Un jour de soirée, et la purge 31 jours après.
JOUR = date(2026, 11, 23)
ECHEANCE = JOUR + timedelta(days=31)


@pytest.fixture(autouse=True)
def stockage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DEPOT_STORAGE_DIR", str(tmp_path / "depots"))
    monkeypatch.setattr(settings, "DEBRIEF_STORAGE_DIR", str(tmp_path / "debrief"))
    routes_seance._memoire_routes.clear()
    routes_seance._memoire_groupes.clear()
    return tmp_path


# --- La base en mémoire ------------------------------------------------------------------------


def _vrai(objet, clause) -> bool:
    if isinstance(clause, Grouping):
        return _vrai(objet, clause.element)
    if isinstance(clause, BooleanClauseList):
        reunir = all if clause.operator is operators.and_ else any
        return reunir(_vrai(objet, c) for c in clause.clauses)
    valeur = getattr(objet, clause.left.key)
    attendue = _valeur(clause.right)
    if clause.operator is operators.in_op:
        return valeur in attendue
    if clause.operator is operators.is_:
        return valeur is attendue
    if valeur is None:
        return False
    return {operators.eq: valeur.__eq__, operators.ge: valeur.__ge__, operators.gt: valeur.__gt__,
            operators.le: valeur.__le__, operators.lt: valeur.__lt__}[clause.operator](attendue) is True


class _Lignes:
    def __init__(self, lignes, objets: bool):
        self._lignes, self._objets = lignes, objets

    def all(self):
        return list(self._lignes)

    def first(self):
        return self._lignes[0] if self._lignes else None

    def scalar_one_or_none(self):
        assert len(self._lignes) <= 1
        return self._lignes[0][0] if self._lignes else None

    def scalars(self):
        lignes = self._lignes
        return type("S", (), {"all": lambda _s: [ligne[0] for ligne in lignes]})()


class _Base(FausseBase):
    """La base en mémoire du banc des journaux, pour les requêtes des routes prévues ; `journal` note les
    écritures et les validations dans l'ordre."""

    def __init__(self):
        super().__init__()
        self.journal: list[tuple] = []
        self.requetes: list = []

    async def commit(self):
        self.journal.append(("commit",))
        await super().commit()

    async def execute(self, stmt, *args):
        if isinstance(stmt, Insert):
            self.journal.append(("insert", stmt.table.name))
            self._upsert(stmt)
            return _Lignes([], False)
        if isinstance(stmt, (Delete, Update)):
            modele = _modele(stmt.table)
            touches = [o for o in self.lignes[modele] if all(_vrai(o, c) for c in stmt._where_criteria)]
            self.journal.append(("delete" if isinstance(stmt, Delete) else "update", stmt.table.name))
            if isinstance(stmt, Delete):
                self.lignes[modele] = [o for o in self.lignes[modele] if o not in touches]
            return _Lignes([], False)
        self.requetes.append(stmt)
        descr = stmt.column_descriptions
        modele = descr[0]["entity"]
        rangs = [o for o in self.lignes[modele] if all(_vrai(o, c) for c in stmt._where_criteria)]
        for clause in reversed(stmt._order_by_clauses):
            colonne = getattr(clause, "element", clause)
            rangs.sort(key=lambda o, k=colonne.key: (getattr(o, k) is None, getattr(o, k)))
        if len(descr) == 1 and descr[0]["expr"] is modele:
            return _Lignes([(o,) for o in rangs], True)
        return _Lignes([tuple(getattr(o, d["name"]) for d in descr) for o in rangs], False)

    def _upsert(self, stmt):
        modele = _modele(stmt.table)
        valeurs = {c.key: (v.effective_value if isinstance(v, BindParameter) else datetime.now(timezone.utc))
                   for c, v in stmt._values.items()}
        conflit = stmt._post_values_clause
        cles = [c.key for c in stmt.table.primary_key.columns]
        deja = [o for o in self.lignes[modele] if all(getattr(o, k) == valeurs[k] for k in cles)]
        if not deja:
            self.add(modele(**valeurs))
            return
        assert conflit is not None, "clé primaire en double"
        for cle, valeur in conflit.update_values_to_set:   # valeurs brutes, paramètres liés ou `now()`
            if isinstance(valeur, BindParameter):
                valeur = valeur.effective_value
            elif isinstance(valeur, FunctionElement):
                valeur = datetime.now(timezone.utc)
            setattr(deja[0], getattr(cle, "key", cle), valeur)


# --- Les données -------------------------------------------------------------------------------

PILOTE, AUTRE, ADM = 800000000000000001, 800000000000000002, 800000000000000900


def _evenement(prive=False, jour=JOUR) -> Event:
    debut = datetime(jour.year, jour.month, jour.day, 19, 0, tzinfo=timezone.utc)
    return Event(id=uuid.uuid4(), type="mission", game_label="DCS", map_name=None, title="Sortie", description="",
                 start_at=debut, duration_min=None, recurrence=None, prive=prive, created_by=PILOTE,
                 created_at=debut, updated_at=debut)


def _point(nom, lat, lon, **plus):
    return {"name": nom, "lat": lat, "lon": lon, "alt": 50, "altRef": "AGL", **plus}


def _travail(vol="ALPHA", type_vol="Mi-24P", lats=(35.0, 35.1, 35.2), heure="20:00:00", route="TRAJET",
             theatre="syria", fc="f1", lon=36.0) -> bytes:
    points = [_point(f"P{i}", lat, lon) for i, lat in enumerate(lats)]
    if heure is not None:
        points[0]["t"] = heure
    return json.dumps({
        "format": depots.FORMAT_TRAVAIL, "theatre": theatre,
        "keys": {
            "route_set_v1": json.dumps({"routes": [{"rid": "r1", "name": route, "points": points}]}),
            "flight_set_v1": json.dumps({"flights": [
                {"fcId": fc, "name": vol, "routeLink": {"rid": "r1"}, "units": [{"type": type_vol}]}]}),
        },
    }).encode("utf-8")


def _depot(db, evenement, octets, *, profil=PILOTE, jour=JOUR, kind="travail", depose_le=None) -> Depot:
    depot = Depot(id=uuid.uuid4(), event_id=evenement.id, occ_date=jour, profile_id=profil, kind=kind, nom="x",
                  format=depots.FORMAT_TRAVAIL, taille=len(octets), sha256=hashlib.sha256(octets).hexdigest(),
                  updated_at=depose_le or datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc))
    db.add(depot)
    depots._chemin(depot.id).write_bytes(gzip.compress(octets))
    return depot


def _seance(db, *, jour=JOUR, **plus) -> DebriefSession:
    valeurs = {"title": "Mission", "reference_time": datetime(jour.year, jour.month, jour.day, 19, 0, tzinfo=timezone.utc),
               "mission_date": jour, "jeu": {"theatre": "Syria"}, "pistes": {"format": 3},
               "horloge_mission_s": None} | plus
    session = DebriefSession(id=uuid.uuid4(), **valeurs)
    db.add(session)
    return session


def _monde(*evenements) -> _Base:
    db = _Base()
    for ident, nom in ((PILOTE, "Kestrel"), (AUTRE, "Ghost"), (ADM, "Chef")):
        db.add(Profile(id=ident, username=nom.lower(), global_name=nom))
    for e in evenements:
        db.add(e)
    return db


def _purger(db, aujourd_hui=ECHEANCE):
    return asyncio.run(depots.purger_depots(db, aujourd_hui))


# --- La purge ----------------------------------------------------------------------------------


def test_purge_garde_les_routes_d_un_jour_avec_seance(caplog):
    caplog.set_level(logging.INFO, logger="app.depots")
    ev = _evenement()
    db = _monde(ev)
    _seance(db)
    depot = _depot(db, ev, _travail())
    briefing = _depot(db, ev, b"%PDF-1", kind="briefing", profil=AUTRE)
    veille = _evenement(jour=JOUR - timedelta(days=1))
    db.add(veille)
    sans_seance = _depot(db, veille, _travail(), jour=JOUR - timedelta(days=1))
    assert _purger(db) == (3, 0)   # la valeur rendue ne change pas
    assert db.lignes[Depot] == []
    (gardee,) = db.lignes[RouteGardee]
    assert (gardee.depot_id, gardee.event_id, gardee.occ_date, gardee.profile_id) == (depot.id, ev.id, JOUR, PILOTE)
    assert gardee.depose_le == depot.updated_at
    assert gardee.routes == routes_prevues.lire_travail(_travail())
    assert gardee.routes[0]["cle"] == "v:f1" and briefing.id != gardee.depot_id and sans_seance.id != gardee.depot_id
    # La même transaction : la route s'écrit avant que le dépôt ne s'efface, puis une seule validation.
    assert db.journal == [("insert", "route_gardee"), ("delete", "depot"), ("commit",)]
    assert "0 route(s) gardée(s) effacée(s) faute de séance" in caplog.messages[-1]


@pytest.mark.parametrize("reference, mission, gardee", [
    (datetime(2026, 11, 22, 23, 30, tzinfo=timezone.utc), None, True),    # 0 h 30 à Paris : le 23
    (datetime(2026, 11, 23, 23, 30, tzinfo=timezone.utc), JOUR, False),   # 0 h 30 à Paris : le 24
    (None, JOUR, True),
    (None, None, False),
])
def test_purge_le_jour_d_une_seance(reference, mission, gardee):
    ev = _evenement()
    db = _monde(ev)
    _seance(db, reference_time=reference, mission_date=mission)
    _depot(db, ev, _travail())
    _purger(db)
    assert bool(db.lignes[RouteGardee]) is gardee


def test_purge_travail_illisible(caplog):
    caplog.set_level(logging.WARNING)
    ev = _evenement()
    db = _monde(ev)
    _seance(db)
    abime = _depot(db, ev, _travail())
    depots._chemin(abime.id).write_bytes(b"pas du gzip")
    absent = _depot(db, ev, _travail(vol="AIGLE"), profil=AUTRE)
    depots._chemin(absent.id).unlink()
    texte = _depot(db, ev, b"pas du JSON", profil=ADM)
    vide = _depot(db, ev, b'{"keys": {}}', profil=AUTRE)
    assert _purger(db) == (4, 0)
    assert db.lignes[Depot] == [] and db.lignes[RouteGardee] == []
    assert not depots._chemin(texte.id).exists() and not depots._chemin(vide.id).exists()
    assert "illisible" in caplog.text and "ne se décode pas" in caplog.text
    assert "Kestrel" not in caplog.text and "Sortie" not in caplog.text


def test_purge_un_travail_dont_la_lecture_leve(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    ev = _evenement()
    db = _monde(ev)
    _seance(db)
    lus = [_depot(db, ev, _travail(vol="ALPHA")), _depot(db, ev, _travail(vol="CORBEAU"), profil=ADM)]
    casse = _depot(db, ev, _travail(vol="AIGLE"), profil=AUTRE)
    vraie = routes_seance._lire_et_extraire

    def lire(depot_id, kind):
        if depot_id == casse.id:
            raise KeyError("AIGLE Ghost Sortie")   # ce que dit l'erreur ne va pas au journal
        return vraie(depot_id, kind)

    monkeypatch.setattr(routes_seance, "_lire_et_extraire", lire)
    assert _purger(db) == (3, 0)
    assert db.lignes[Depot] == [] and not any(depots._chemin(d.id).exists() for d in (*lus, casse))
    assert sorted(g.routes[0]["vol"] for g in db.lignes[RouteGardee]) == ["ALPHA", "CORBEAU"]
    assert "un travail échu ne se lit pas (KeyError)" in caplog.text
    for nom in ("AIGLE", "ALPHA", "CORBEAU", "Ghost", "Kestrel", "Sortie", "TRAJET"):
        assert nom not in caplog.text


def test_purge_remplace_la_ligne_deja_la():
    ev = _evenement()
    db = _monde(ev)
    _seance(db)
    depot = _depot(db, ev, _travail(vol="NEUF"))
    db.add(RouteGardee(depot_id=depot.id, event_id=ev.id, occ_date=JOUR, profile_id=PILOTE,
                       depose_le=depot.updated_at - timedelta(days=1), routes=[]))
    _purger(db)
    (gardee,) = db.lignes[RouteGardee]
    assert gardee.routes[0]["vol"] == "NEUF" and gardee.depose_le == depot.updated_at


def test_purge_efface_les_routes_d_un_jour_vide(caplog):
    caplog.set_level(logging.INFO, logger="app.depots")
    ev = _evenement()
    db = _monde(ev)
    session = _seance(db)
    for jour in (JOUR, JOUR - timedelta(days=200)):
        db.add(RouteGardee(depot_id=uuid.uuid4(), event_id=ev.id, occ_date=jour, profile_id=PILOTE,
                           depose_le=datetime(2026, 5, 1, tzinfo=timezone.utc), routes=[]))
    # Aucun dépôt échu : la purge efface quand même, et valide.
    assert _purger(db) == (0, 0)
    assert [g.occ_date for g in db.lignes[RouteGardee]] == [JOUR]
    assert db.journal == [("delete", "route_gardee"), ("commit",)]
    assert "1 route(s) gardée(s) effacée(s) faute de séance" in caplog.messages[-1]
    # La séance du jour disparaît : la route suit à la purge suivante.
    db.lignes[DebriefSession].remove(session)
    _purger(db)
    assert db.lignes[RouteGardee] == []


# --- La fusion ---------------------------------------------------------------------------------


def _choix(db, session_id, objet, cle):
    db.add(RouteChoix(session_id=session_id, object_id=objet, cle=cle, profile_id=PILOTE,
                      updated_at=datetime(2026, 11, 24, tzinfo=timezone.utc)))


def _jouer_la_cascade(db, monkeypatch) -> None:
    """La séance supprimée emporte ses choix, comme en base (`ON DELETE CASCADE`) : un choix qui ne l'a pas
    quittée avant sa suppression est perdu."""
    supprimer = db.delete

    async def delete(objet):
        await supprimer(objet)
        if isinstance(objet, DebriefSession):
            db.lignes[RouteChoix] = [c for c in db.lignes[RouteChoix] if c.session_id != objet.id]

    monkeypatch.setattr(db, "delete", delete)


def test_fusion_les_choix_rejoignent_la_mission_gardee(admin, monkeypatch):
    db = _base_lot()
    _jouer_la_cascade(db, monkeypatch)
    gardee = uuid.UUID(deposer(db, "debrief_v2.log.gz")["session_id"])
    source = uuid.UUID(deposer(db, "debrief_v4.log.gz")["session_id"])
    assert gardee != source
    _choix(db, gardee, "1", "a/v:gardee")
    _choix(db, source, "1", "a/v:source")   # l'objet a déjà le sien dans la gardée
    _choix(db, source, "2", None)
    _choix(db, source, "3", "a/v:trois")
    asyncio.run(dapi.fusionner_sessions(session_id=gardee, body=FusionnerPayload(source_id=source), user=ADMIN, db=db))
    par_session = {(c.session_id, c.object_id): c.cle for c in db.lignes[RouteChoix]}
    assert par_session == {(gardee, "1"): "a/v:gardee", (gardee, "2"): None, (gardee, "3"): "a/v:trois"}
    assert all(s.id != source for s in db.lignes[DebriefSession])
    assert isinstance(db, _BaseLot) and DebriefFlight in db.lignes


@pytest.mark.parametrize("vers", ["une_mission", "une_mission_neuve"])
def test_deplacer_le_dernier_fichier_emporte_les_choix(vers, admin, monkeypatch):
    db = _base_lot()
    _jouer_la_cascade(db, monkeypatch)
    cible = uuid.UUID(deposer(db, "debrief_v2.log.gz")["session_id"])
    source = uuid.UUID(deposer(db, "debrief_v4.log.gz")["session_id"])
    (fichier,) = [u for u in db.lignes[DebriefUpload] if u.session_id == source]
    _choix(db, cible, "1", "a/v:cible")
    _choix(db, source, "1", "a/v:source")
    _choix(db, source, "2", "a/v:deux")
    corps = DeplacerPayload(session_id=cible if vers == "une_mission" else None)
    resume = asyncio.run(dapi.deplacer_fichier(upload_id=fichier.id, body=corps, user=ADMIN, db=db))
    arrivee = uuid.UUID(resume["session_id"])
    assert resume["source_supprimee"] and arrivee != source
    par_objet = {(c.session_id, c.object_id): c.cle for c in db.lignes[RouteChoix]}
    if vers == "une_mission":
        assert par_objet == {(cible, "1"): "a/v:cible", (cible, "2"): "a/v:deux"}
    else:
        assert par_objet == {(cible, "1"): "a/v:cible", (arrivee, "1"): "a/v:source", (arrivee, "2"): "a/v:deux"}


def test_les_nouvelles_tables_tombent_avec_leur_parent():
    def regle(modele, colonne):
        (fk,) = modele.__table__.columns[colonne].foreign_keys
        return fk.target_fullname, fk.ondelete

    assert regle(RouteChoix, "session_id") == ("debrief_session.id", "CASCADE")
    assert regle(RouteGardee, "event_id") == ("events.id", "CASCADE")
    assert not RouteGardee.__table__.columns["depot_id"].foreign_keys
    assert [c.name for c in RouteChoix.__table__.primary_key.columns] == ["session_id", "object_id"]


# --- Une séance à lire -------------------------------------------------------------------------
#
# Une trajectoire en repère DCS (x nord, y est, mètres) sur la Syrie : un relevé toutes les 10 s, 1 km plus au nord à
# chaque fois, de t = 100 à t = 300. La route a ses points à x = 0, 10 et 20 km.

X_POINTS = (0, 10000, 20000)
T_ROUTES = "20:00:00"


def _lonlat(x, y=0.0):
    lon, lat = carte.dcs_vers_lonlat("syria", float(x), float(y))
    return lat, lon


def _route_volee(vol="ALPHA", type_vol="Mi-24P", xs=X_POINTS, y=0.0, heure=T_ROUTES, route="TRAJET", fc="f1",
                 theatre="syria") -> bytes:
    points = [_point(f"P{i}", *_lonlat(x, y)) for i, x in enumerate(xs)]
    if heure is not None:
        points[0]["t"] = heure
    return json.dumps({
        "format": depots.FORMAT_TRAVAIL, "theatre": theatre,
        "keys": {
            "route_set_v1": json.dumps({"routes": [{"rid": "r1", "name": route, "points": points}]}),
            "flight_set_v1": json.dumps({"flights": [
                {"fcId": fc, "name": vol, "routeLink": {"rid": "r1"}, "units": [{"type": type_vol}]}]}),
        },
    }).encode("utf-8")


def _releves(y=0.0, depart=100):
    return {"t": [depart + 10 * i for i in range(21)], "x": [1000 * i for i in range(21)],
            "y": [int(y)] * 21, "alt": [100] * 21}


def _ecrire_pistes(session, objets: dict[str, tuple[str, list[dict]]]) -> Path:
    chemin = engine._chemin_pistes(session.id)
    chemin.parent.mkdir(parents=True, exist_ok=True)
    pistes_mod.ecrire(pistes_mod.Pistes(objets=[
        {"id": oid, "categorie": categorie, "type": "Mi-24P", "coalition": "2", "morceaux": morceaux}
        for oid, (categorie, morceaux) in objets.items()]), chemin)
    return chemin


def _vol(db, session, objet="101", *, type_vol="Mi-24P", pilote=PILOTE) -> DebriefFlight:
    vol = DebriefFlight(id=uuid.uuid4(), session_id=session.id, object_id=objet, aircraft_type=type_vol,
                        pilote_profile_id=pilote, identity_state="identifie", stats={})
    db.add(vol)
    return vol


def _evt(db, session, genre, t, objet="101"):
    db.add(DebriefEvent(id=uuid.uuid4(), session_id=session.id, type=genre, t=t, initiator_object_id=objet))


def _scene(*, prive=False, horloge=72000.0, octets=None):
    """Un évènement du jour, un travail déposé, une séance, un vol `101` qui suit la route, décollage et posé."""
    ev = _evenement(prive)
    db = _monde(ev)
    session = _seance(db, horloge_mission_s=horloge)
    depot = _depot(db, ev, octets or _route_volee())
    vol = _vol(db, session)
    _ecrire_pistes(session, {"101": ("helico", [_releves()])})
    _evt(db, session, "takeoff", 102.0)
    _evt(db, session, "land", 298.0)
    return db, ev, session, depot, vol


def _moi(profil=PILOTE, **plus):
    return {"id": str(profil), "roles": [], **plus}


INVITE = _moi(AUTRE, invite=True)


def _lire(db, session, user=None) -> dict:
    return asyncio.run(dapi.get_session_routes(session_id=session.id, user=user or _moi(), db=db))


def _inscrire(db, ev, profil, etat="present", jour=JOUR):
    db.add(Presence(id=uuid.uuid4(), event_id=ev.id, occ_date=jour, profile_id=profil, state=etat))


@pytest.fixture(autouse=True)
def administrateur(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", str(ADM))


# --- La lecture --------------------------------------------------------------------------------


def test_lire_la_reponse_entiere():
    db, ev, session, depot, vol = _scene()
    r = _lire(db, session)
    cle = f"{depot.id}/v:f1"
    assert list(r) == ["id", "jour", "peut_choisir", "routes", "vols"]
    assert (r["id"], r["jour"], r["peut_choisir"]) == (str(session.id), "2026-11-23", False)
    (route,) = r["routes"]
    assert list(route) == ["cle", "vol", "route", "types", "par", "points", "source"]
    assert route["source"] == "travail"
    assert (route["cle"], route["vol"], route["route"], route["types"], route["par"]) == (
        cle, "ALPHA", "TRAJET", ["Mi-24P"], "Kestrel")
    assert list(route["points"][0]) == ["nom", "lat", "lon", "alt", "ref", "t", "ecoule"]
    assert [p["t"] for p in route["points"]] == [72000, 72164, 72328]
    assert [p["ecoule"] for p in route["points"]] == [0, 164, 328]
    entree = r["vols"][str(vol.id)]
    assert list(entree) == ["cle", "origine", "peut_choisir", "mode", "depuis", "passages"]
    assert (entree["cle"], entree["origine"], entree["peut_choisir"], entree["mode"], entree["depuis"]) == (
        cle, "trace", True, "heure", None)
    assert entree["passages"] == [
        {"t": 102.0, "km": 0.0, "ecart": 102}, {"t": 200.0, "km": pytest.approx(0, abs=0.02), "ecart": 36},
        {"t": 298.0, "km": 0.0, "ecart": -30},
    ]
    json.dumps(r, allow_nan=False)


def test_lire_en_temps_ecoule_sans_horloge():
    db, ev, session, depot, vol = _scene(horloge=None)
    entree = _lire(db, session)["vols"][str(vol.id)]
    assert (entree["mode"], entree["depuis"]) == ("ecoule", 0)
    assert [p["ecart"] for p in entree["passages"]] == [0, -66, -132]


def test_heure_prevue_ramenee_sur_24_h():
    db, ev, session, depot, vol = _scene(octets=_route_volee(heure="23:59:00"))
    assert [p["t"] for p in _lire(db, session)["routes"][0]["points"]] == [86340, 104, 268]


def test_sans_decollage_ni_pose_les_passages_sont_au_plus_pres():
    db, ev, session, depot, vol = _scene()
    db.lignes[DebriefEvent].clear()
    assert [p["t"] for p in _lire(db, session)["vols"][str(vol.id)]["passages"]] == [100.0, 200.0, 300.0]


@pytest.mark.parametrize("categorie, passe", [("helico", False), ("avion", True)])
def test_le_rayon_suit_la_categorie(categorie, passe):
    db, ev, session, depot, vol = _scene()
    _ecrire_pistes(session, {"101": (categorie, [_releves(y=3000)])})   # à 3 km à l'est de la route
    entree = _lire(db, session)["vols"][str(vol.id)]
    assert (entree["cle"] is not None) is passe


def test_un_vol_sans_objet_ou_sans_trace_est_absent():
    db, ev, session, depot, vol = _scene()
    sans_objet = _vol(db, session, objet=None)
    sans_trace = _vol(db, session, objet="999")
    r = _lire(db, session)
    assert list(r["vols"]) == [str(vol.id)] and str(sans_objet.id) not in r["vols"] and str(sans_trace.id) not in r["vols"]


def test_un_vol_sans_route():
    db, ev, session, depot, vol = _scene(octets=_route_volee(type_vol="F-16C"))
    assert _lire(db, session)["vols"][str(vol.id)] == {
        "cle": None, "origine": None, "peut_choisir": True, "mode": None, "depuis": None, "passages": []}


def test_seules_les_routes_du_theatre_de_la_seance():
    db, ev, session, depot, vol = _scene()
    _depot(db, ev, _route_volee(theatre="Caucasus", vol="AIGLE"), profil=AUTRE)
    _depot(db, ev, _route_volee(theatre="Iraq", vol="CORBEAU"), profil=ADM)
    assert [r["vol"] for r in _lire(db, session)["routes"]] == ["ALPHA"]
    session.jeu = {"theatre": "Caucasus"}
    assert [r["vol"] for r in _lire(db, session)["routes"]] == ["AIGLE"]


def test_routes_triees_et_copies_retirees():
    db, ev, session, depot, vol = _scene()
    recent = _depot(db, ev, _route_volee(vol="al pha", route="COPIE"), profil=AUTRE,
                    depose_le=depot.updated_at + timedelta(hours=1))
    _depot(db, ev, _route_volee(vol="AIGLE", y=500), profil=ADM)
    r = _lire(db, session)
    assert [(x["vol"], x["par"]) for x in r["routes"]] == [("AIGLE", "Chef"), ("al pha", "Ghost")]
    # La clé d'un choix sur la copie retirée désigne celle qui reste.
    _choix(db, session.id, "101", f"{depot.id}/v:f1")
    entree = _lire(db, session)["vols"][str(vol.id)]
    assert (entree["cle"], entree["origine"]) == (f"{recent.id}/v:f1", "main")


@pytest.mark.parametrize("plus", [
    {"jeu": None}, {"jeu": {}}, {"jeu": {"theatre": "Iraq"}}, {"pistes": None},
    {"reference_time": None, "mission_date": None},
])
def test_rien_a_dire(plus):
    db, ev, session, depot, vol = _scene()
    for nom, valeur in plus.items():
        setattr(session, nom, valeur)
    r = _lire(db, session)
    assert r["routes"] == [] and r["vols"] == {} and r["id"] == str(session.id)
    assert r["jour"] == (None if "reference_time" in plus else "2026-11-23")


@pytest.mark.parametrize("abimer", ["absent", "illisible", "texte"])
def test_fichier_de_pistes_absent_ou_illisible(abimer, caplog):
    db, ev, session, depot, vol = _scene()
    chemin = engine._chemin_pistes(session.id)
    if abimer == "absent":
        chemin.unlink()
    else:
        chemin.write_bytes(b"rien" if abimer == "illisible" else gzip.compress(b"pas du JSON"))
    r = _lire(db, session)
    assert r["routes"] == [] and r["vols"] == {}


def test_sans_travail_ni_route_gardee_rien_ne_se_lit(monkeypatch):
    db, ev, session, depot, vol = _scene()
    db.lignes[Depot].clear()
    _depot_rrlog(db, session, [])

    def jamais(*_a, **_k):
        raise AssertionError("fichier lu sans aucune route")

    monkeypatch.setattr(pistes_mod, "lire_fichier", jamais)
    monkeypatch.setattr(routes_prevues, "groupes_du_rrlog", jamais)
    r = _lire(db, session)
    assert r["routes"] == [] and r["vols"] == {}


@pytest.mark.parametrize("cas", ["annulee", "autre_jour", "sans_evenement"])
def test_sans_occurrence_ce_jour_la_pas_de_route(cas):
    db, ev, session, depot, vol = _scene()
    if cas == "annulee":
        db.add(OccurrenceOverride(id=uuid.uuid4(), event_id=ev.id, occ_date=JOUR, status="cancelled"))
    elif cas == "autre_jour":
        ev.start_at += timedelta(days=1)
    else:
        db.lignes[Event].clear()
    assert _lire(db, session)["routes"] == []
    # Une route gardée suit la même règle.
    db.lignes[Depot].clear()
    db.add(RouteGardee(depot_id=depot.id, event_id=ev.id, occ_date=JOUR, profile_id=PILOTE,
                       depose_le=depot.updated_at, routes=routes_prevues.lire_travail(_route_volee())))
    r = _lire(db, session)
    assert r["routes"] == [] and r["vols"] == {}


def test_la_reponse_est_la_meme_apres_la_purge():
    db, ev, session, depot, vol = _scene()
    _depot(db, ev, _route_volee(vol="AIGLE", y=400, heure=None), profil=AUTRE)
    avant = json.dumps(_lire(db, session))
    assert _purger(db) == (2, 0) and db.lignes[Depot] == [] and len(db.lignes[RouteGardee]) == 2
    routes_seance._memoire_routes.clear()
    assert json.dumps(_lire(db, session)) == avant


def test_le_depot_l_emporte_sur_la_route_gardee():
    db, ev, session, depot, vol = _scene()
    db.add(RouteGardee(depot_id=depot.id, event_id=ev.id, occ_date=JOUR, profile_id=PILOTE,
                       depose_le=depot.updated_at, routes=routes_prevues.lire_travail(_route_volee(vol="ANCIEN"))))
    assert [r["vol"] for r in _lire(db, session)["routes"]] == ["ALPHA"]


def test_un_travail_remplace_se_relit():
    db, ev, session, depot, vol = _scene()
    assert _lire(db, session)["routes"][0]["vol"] == "ALPHA"
    neuf = _route_volee(vol="AIGLE")
    depots._chemin(depot.id).write_bytes(gzip.compress(neuf))
    depot.sha256 = hashlib.sha256(neuf).hexdigest()
    assert _lire(db, session)["routes"][0]["vol"] == "AIGLE"


# --- L'évènement privé --------------------------------------------------------------------------


@pytest.mark.parametrize("user, etat", [
    (_moi(AUTRE), None), (_moi(AUTRE), "absent"), (_moi(ADM), None), (INVITE, None), (INVITE, "present"),
])
def test_prive_la_reponse_ne_dit_rien(user, etat):
    db, ev, session, depot, vol = _scene(prive=True)
    if etat:
        _inscrire(db, ev, AUTRE, etat)
    masque = _lire(db, session, user)
    db.lignes[Depot].clear()
    sans_route = _lire(db, session, user)
    assert masque == sans_route and masque["routes"] == [] and masque["vols"] == {}


@pytest.mark.parametrize("etat", ["present", "maybe"])
def test_prive_les_inscrits_voient(etat):
    db, ev, session, depot, vol = _scene(prive=True)
    _inscrire(db, ev, AUTRE, etat)
    _inscrire(db, ev, ADM, etat)
    for user in (_moi(AUTRE), _moi(ADM)):
        r = _lire(db, session, user)
        assert len(r["routes"]) == 1 and r["vols"][str(vol.id)]["origine"] == "trace"


def test_prive_a_cote_d_une_route_publique():
    """La route du vol se choisit sur toutes, puis se masque : le vol se lit sans route, et rien ne le dit."""
    db, ev, session, depot, vol = _scene(prive=True)
    public = _evenement()
    db.add(public)
    autre = _depot(db, public, _route_volee(vol="AIGLE", y=500), profil=AUTRE)
    r = _lire(db, session, _moi(AUTRE))
    assert [x["cle"] for x in r["routes"]] == [f"{autre.id}/v:f1"]
    assert r["vols"][str(vol.id)] == {
        "cle": None, "origine": None, "peut_choisir": False, "mode": None, "depuis": None, "passages": []}
    assert str(depot.id) not in json.dumps(r)
    # Le choix à la main d'une route cachée se masque de même.
    _choix(db, session.id, "101", f"{depot.id}/v:f1")
    assert _lire(db, session, _moi(AUTRE))["vols"][str(vol.id)]["origine"] is None
    _inscrire(db, ev, AUTRE)
    assert _lire(db, session, _moi(AUTRE))["vols"][str(vol.id)]["origine"] == "main"


# --- Les copies d'une route ---------------------------------------------------------------------


def _sans_vol(nom="ALPHA") -> bytes:
    """La même route que `_route_volee`, sans aucun vol : son nom tient lieu de nom de vol."""
    travail = json.loads(_route_volee(route=nom))
    del travail["keys"]["flight_set_v1"]
    return json.dumps(travail).encode("utf-8")


def _copie(db, octets, depot, *, prive=False, profil=AUTRE, heures_apres=1):
    """Une copie déposée à un autre évènement du même jour."""
    ev = _evenement(prive)
    db.add(ev)
    copie = _depot(db, ev, octets, profil=profil, depose_le=depot.updated_at + timedelta(hours=heures_apres))
    return ev, copie


def test_copie_privee_plus_recente_que_la_publique():
    db, _ev, session, public, vol = _scene()
    ev_prive, prive = _copie(db, _route_volee(heure="20:10:00"), public, prive=True)
    cle_publique, cle_privee = f"{public.id}/v:f1", f"{prive.id}/v:f1"
    _inscrire(db, ev_prive, ADM)

    def lu(user):
        r = _lire(db, session, user)
        (route,) = r["routes"]   # une seule fois
        entree = r["vols"][str(vol.id)]
        assert entree["cle"] == route["cle"]
        return route["cle"], route["par"], route["points"][0]["t"], entree["origine"], entree["passages"][0]["ecart"]

    # Le non-inscrit garde la publique : sa clé, son déposant, ses heures. L'inscrit voit la privée.
    assert lu(_moi()) == (cle_publique, "Kestrel", 72000, "trace", 102)
    assert lu(_moi(ADM)) == (cle_privee, "Ghost", 72600, "trace", -498)
    assert str(prive.id) not in json.dumps(_lire(db, session))
    # Le choix avec la clé publique : permis au non-inscrit, et l'inscrit le lit sur la sienne.
    r = _mettre(db, session, vol, cle_publique)
    assert (r["vols"][str(vol.id)]["cle"], r["vols"][str(vol.id)]["origine"]) == (cle_publique, "main")
    assert lu(_moi(ADM))[::3] == (cle_privee, "main")
    # La clé privée reste introuvable pour qui ne la voit pas.
    _refus(lambda: _mettre(db, session, vol, cle_privee), 404, "Route introuvable")
    # Un choix posé sur la copie privée, lu par le non-inscrit : sa copie, choisie à la main.
    _mettre(db, session, vol, cle_privee, _moi(ADM))
    assert lu(_moi())[::3] == (cle_publique, "main")
    # L'inscrit peut nommer la copie publique : elle vaut pour le groupe.
    r = _mettre(db, session, vol, cle_publique, _moi(ADM))
    assert r["vols"][str(vol.id)]["cle"] == cle_privee


def test_copies_de_deux_evenements_prives():
    db, ev, session, premiere, vol = _scene(prive=True)
    _ev2, seconde = _copie(db, _route_volee(), premiere, prive=True)
    _inscrire(db, ev, PILOTE)
    r = _lire(db, session)
    assert [x["cle"] for x in r["routes"]] == [f"{premiere.id}/v:f1"]
    assert (r["vols"][str(vol.id)]["cle"], r["vols"][str(vol.id)]["origine"]) == (f"{premiere.id}/v:f1", "trace")
    assert str(seconde.id) not in json.dumps(r)


def test_une_route_sans_vol_plus_recente_ne_prend_pas_la_place():
    db, _ev, session, depot, vol = _scene()
    _ev2, sans_vol = _copie(db, _sans_vol(), depot)
    r = _lire(db, session)
    assert [x["cle"] for x in r["routes"]] == [f"{depot.id}/v:f1"]
    assert (r["vols"][str(vol.id)]["cle"], r["vols"][str(vol.id)]["origine"]) == (f"{depot.id}/v:f1", "trace")


def test_la_copie_sans_vol_quand_la_route_de_vol_est_privee():
    db, ev, session, depot, vol = _scene(prive=True)
    _ev2, sans_vol = _copie(db, _sans_vol(), depot)
    r = _lire(db, session)
    assert [(x["cle"], x["types"]) for x in r["routes"]] == [(f"{sans_vol.id}/r:r1", [])]
    assert (r["vols"][str(vol.id)]["cle"], r["vols"][str(vol.id)]["origine"]) == (f"{sans_vol.id}/r:r1", "trace")


# --- Le groupe DCS ------------------------------------------------------------------------------


def _depot_rrlog(db, session, lignes, *, chemin=None, sha=None) -> DebriefUpload:
    texte = "".join("\t".join(c) + "\n" for c in lignes).encode()
    if chemin is None:
        chemin = Path(settings.DEBRIEF_STORAGE_DIR) / f"{uuid.uuid4().hex}.rrlog.gz"
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_bytes(gzip.compress(texte))
    upload = DebriefUpload(id=uuid.uuid4(), session_id=session.id, kind="rrlog", filename="a.rrlog",
                           sha256=sha or hashlib.sha256(texte + str(session.id).encode()).hexdigest(),
                           raw_stored_path=str(chemin))
    db.add(upload)
    return upload


def _ligne_o(objet, groupe):
    return ["O", "1.0", objet, "1000", "helico", "Mi-24P", "unité", "2", "2", groupe, "Joueur", "", "", ""]


def test_le_groupe_du_journal_choisit():
    db, ev, session, depot, vol = _scene()
    autre = _depot(db, ev, _route_volee(vol="AIGLE", type_vol="F-16C", y=8000), profil=AUTRE)
    _depot_rrlog(db, session, [_ligne_o("101", "ai gle")])
    entree = _lire(db, session)["vols"][str(vol.id)]
    assert (entree["cle"], entree["origine"]) == (f"{autre.id}/v:f1", "groupe")
    assert [p["t"] for p in entree["passages"]] == [None, None, None]
    assert [p["km"] for p in entree["passages"]] == [pytest.approx(8, abs=0.1)] * 3


@pytest.mark.parametrize("chemin", ["/nulle/part.rrlog.gz", ""])
def test_journal_absent_pas_de_groupe(chemin, caplog):
    caplog.set_level(logging.WARNING, logger="app.debrief.routes_seance")
    db, ev, session, depot, vol = _scene()
    _depot_rrlog(db, session, [], chemin=chemin)
    assert _lire(db, session)["vols"][str(vol.id)]["origine"] == "trace"
    assert "ne se lit pas" in caplog.text


def test_journal_illisible_pas_de_groupe(tmp_path):
    db, ev, session, depot, vol = _scene()
    abime = tmp_path / "abime.rrlog.gz"
    abime.write_bytes(b"pas du gzip")
    _depot_rrlog(db, session, [], chemin=abime)
    assert _lire(db, session)["vols"][str(vol.id)]["origine"] == "trace"


# --- Les mémoires et les requêtes ---------------------------------------------------------------


def test_memoires_bornees():
    memoire: dict = {}
    for i in range(70):
        routes_seance._retenir(memoire, str(i), i)
    assert len(memoire) == 64 and "5" not in memoire and "6" in memoire and "69" in memoire


def test_le_travail_ne_se_lit_qu_une_fois(monkeypatch):
    db, ev, session, depot, vol = _scene()
    _lire(db, session)
    monkeypatch.setattr(depots, "_lire_fichier", lambda _i: pytest.fail("relu"))
    assert len(_lire(db, session)["routes"]) == 1


def test_un_nombre_fixe_de_requetes():
    db, ev, session, depot, vol = _scene()
    _lire(db, session)
    un = len(db.requetes)
    for i in range(20):
        _vol(db, session, objet=str(200 + i), pilote=AUTRE)
    _ecrire_pistes(session, {str(o): ("helico", [_releves()]) for o in ("101", *range(200, 220))})
    db.requetes.clear()
    assert len(_lire(db, session)["vols"]) == 21
    assert len(db.requetes) == un


# --- Qui choisit --------------------------------------------------------------------------------


def test_peut_choisir():
    db, ev, session, depot, vol = _scene()
    db.add(RoleCapability(role_id="42", capability="session.edit"))
    for user, racine, vol_ok in (
        (_moi(PILOTE), False, True), (_moi(AUTRE), False, False), (_moi(ADM), True, True),
        (_moi(AUTRE, roles=["42"]), True, True), (_moi(PILOTE, invite=True), False, False),
    ):
        r = _lire(db, session, user)
        assert (r["peut_choisir"], r["vols"][str(vol.id)]["peut_choisir"]) == (racine, vol_ok), user


def _mettre(db, session, vol, cle, user=None):
    return asyncio.run(dapi.choisir_route_vol(
        session_id=session.id, flight_id=vol.id, body=dapi._ChoixDeRoute(cle=cle), user=user or _moi(), db=db))


def _retirer(db, session, vol, user=None):
    return asyncio.run(dapi.retirer_route_vol(
        session_id=session.id, flight_id=vol.id, user=user or _moi(), db=db))


def test_choisir_puis_revenir_a_l_automatique():
    db, ev, session, depot, vol = _scene()
    autre = _depot(db, ev, _route_volee(vol="AIGLE", y=500, route="AUTRE"), profil=AUTRE)
    cle = f"{autre.id}/v:f1"
    r = _mettre(db, session, vol, cle)
    assert (r["vols"][str(vol.id)]["cle"], r["vols"][str(vol.id)]["origine"]) == (cle, "main")
    r = _mettre(db, session, vol, None, _moi(ADM))
    assert r["vols"][str(vol.id)] == {
        "cle": None, "origine": "main", "peut_choisir": True, "mode": None, "depuis": None, "passages": []}
    (choix,) = db.lignes[RouteChoix]   # deux choix, une ligne
    assert (choix.cle, choix.profile_id, choix.object_id) == (None, ADM, "101")
    assert r == _lire(db, session, _moi(ADM))
    for _ in range(2):   # sans choix, sans effet
        r = _retirer(db, session, vol)
        assert r["vols"][str(vol.id)]["origine"] == "trace" and db.lignes[RouteChoix] == []
    assert db.commits == 4


def test_une_cle_disparue_vaut_l_automatique():
    db, ev, session, depot, vol = _scene()
    _choix(db, session.id, "101", f"{uuid.uuid4()}/v:parti")
    assert _lire(db, session)["vols"][str(vol.id)]["origine"] == "trace"


def _refus(appel, statut, detail):
    with pytest.raises(HTTPException) as e:
        appel()
    assert (e.value.status_code, e.value.detail) == (statut, detail)


def test_les_refus_dans_l_ordre():
    db, ev, session, depot, vol = _scene(prive=True)
    ailleurs = _seance(db, jour=JOUR - timedelta(days=3))
    etranger = _vol(db, ailleurs)
    sans_objet = _vol(db, session, objet=None)
    absente = DebriefSession(id=uuid.uuid4())
    avant = list(db.journal)
    mettre = lambda s, v, u: _mettre(db, s, v, "x/v:y", u)   # noqa: E731
    retirer = lambda s, v, u: _retirer(db, s, v, u)          # noqa: E731
    for jouer in (mettre, retirer):
        _refus(lambda: jouer(absente, DebriefFlight(id=uuid.uuid4()), _moi(AUTRE)), 404, "Session introuvable")
        _refus(lambda: jouer(session, DebriefFlight(id=uuid.uuid4()), _moi(AUTRE)), 404, "Vol introuvable")
        _refus(lambda: jouer(session, etranger, _moi(AUTRE)), 404, "Vol introuvable")
        for user in (_moi(AUTRE), _moi(PILOTE, invite=True)):
            _refus(lambda: jouer(session, vol, user), 403, "Choix réservé au pilote du vol, aux chefs et aux admins")
        _refus(lambda: jouer(session, sans_objet, _moi()), 422, "Ce vol n'a pas de trajectoire")
    # La clé : absente des routes que CETTE personne voit (le pilote n'est pas inscrit à l'évènement privé).
    for cle in (f"{depot.id}/v:f1", f"{depot.id}/v:inconnu"):
        _refus(lambda: _mettre(db, session, vol, cle), 404, "Route introuvable")
    assert db.journal == avant and db.lignes[RouteChoix] == []
    # Aucune route : permis sans être inscrit ; et la réponse reste muette.
    r = _mettre(db, session, vol, None)
    assert r["routes"] == [] and r["vols"] == {}
    _inscrire(db, ev, PILOTE)
    assert _mettre(db, session, vol, f"{depot.id}/v:f1")["vols"][str(vol.id)]["origine"] == "main"


def test_le_corps_du_choix():
    assert dapi._ChoixDeRoute(cle=None).cle is None and dapi._ChoixDeRoute(cle="x" * 200).cle
    for corps in ({}, {"cle": "x" * 201}, {"cle": 3}):
        with pytest.raises(ValidationError):
            dapi._ChoixDeRoute(**corps)


# --- Le vol remis (`rr-v2.0.1+38`) --------------------------------------------------------------


def _paquet_vole(vol="ALPHA", xs=X_POINTS, y=0.0) -> bytes:
    points = {str(i + 1): {"x": x, "y": y, "alt": 50, "alt_type": "RADIO", "speed": 61.0, "name": f"P{i}"}
              for i, x in enumerate(xs)}
    return json.dumps({
        "format": depots.FORMAT_PAQUET_V2, "theatre": "Syria",
        "flights": [{"groupName": vol, "units": [{"type": "Mi-24P"}], "route": {"points": points}}],
    }).encode("utf-8")


def test_un_vol_remis_seul():
    db, ev, session, depot, vol = _scene()
    db.lignes[Depot].clear()
    paquet = _depot(db, ev, _paquet_vole(), kind="paquet")
    r = _lire(db, session)
    (route,) = r["routes"]
    assert (route["cle"], route["vol"], route["route"], route["par"], route["source"]) == (
        f"{paquet.id}/v:ALPHA", "ALPHA", "", "Kestrel", "paquet")
    assert list(route) == ["cle", "vol", "route", "types", "par", "points", "source"]
    assert r["vols"][str(vol.id)]["cle"] == route["cle"]


@pytest.mark.parametrize("recent", ["travail", "paquet"])
def test_le_meme_vol_depose_deux_fois(recent):
    db, ev, session, depot, vol = _scene()
    paquet = _depot(db, ev, _paquet_vole(y=300.0), kind="paquet")
    neuf, vieux = (paquet, depot) if recent == "paquet" else (depot, paquet)
    neuf.updated_at = vieux.updated_at + timedelta(hours=1)
    ancienne = f"{vieux.id}/v:{'f1' if vieux is depot else 'ALPHA'}"
    r = _lire(db, session)
    assert [(x["cle"].partition("/")[0], x["source"]) for x in r["routes"]] == [(str(neuf.id), recent)]
    # Un choix à la main posé sur la route remplacée désigne la récente ; elle ne se choisit plus.
    _choix(db, session.id, "101", ancienne)
    entree = _lire(db, session)["vols"][str(vol.id)]
    assert (entree["cle"], entree["origine"]) == (r["routes"][0]["cle"], "main")
    assert asyncio.run(routes_seance.cles_nommables(db, session, _moi())) == {r["routes"][0]["cle"]}


def test_deux_pilotes_les_deux_routes_restent():
    db, ev, session, depot, vol = _scene()
    _depot(db, ev, _paquet_vole(y=300.0), kind="paquet", profil=AUTRE)
    assert sorted((x["par"], x["source"]) for x in _lire(db, session)["routes"]) == [
        ("Ghost", "paquet"), ("Kestrel", "travail")]


def test_un_vol_remis_d_un_evenement_prive():
    db, ev, session, depot, vol = _scene(prive=True)
    db.lignes[Depot].clear()
    _depot(db, ev, _paquet_vole(), kind="paquet")
    r = _lire(db, session, _moi(AUTRE))
    assert r["routes"] == [] and r["vols"] == {}
    _inscrire(db, ev, AUTRE)
    assert [x["source"] for x in _lire(db, session, _moi(AUTRE))["routes"]] == ["paquet"]


def test_un_vol_remis_echu_se_garde():
    db, ev, session, depot, vol = _scene()
    _depot(db, ev, _paquet_vole(vol="AIGLE", y=400.0), kind="paquet", profil=AUTRE)
    avant = json.dumps(_lire(db, session))
    assert _purger(db) == (2, 0) and db.lignes[Depot] == [] and len(db.lignes[RouteGardee]) == 2
    routes_seance._memoire_routes.clear()
    assert json.dumps(_lire(db, session)) == avant
    # Une route gardée avant ce lot n'a pas de `source` : un travail.
    assert sorted("source" in g.routes[0] for g in db.lignes[RouteGardee]) == [False, True]
    assert sorted(x["source"] for x in json.loads(avant)["routes"]) == ["paquet", "travail"]
