"""Lot « La route prévue » (`rr-v2.0.1+17`) -- les routes d'une séance côté base : la purge qui les garde, la fusion
qui emporte les choix. Hors ligne -- ni base, ni réseau : la base en mémoire de `test_rrlog_ingestion.py`, qui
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
from sqlalchemy.sql import operators
from sqlalchemy.sql.dml import Delete, Insert, Update
from sqlalchemy.sql.elements import BindParameter, BooleanClauseList, Grouping
from sqlalchemy.sql.functions import FunctionElement

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import depots
from app.config import settings
from app.debrief import api as dapi
from app.debrief import routes_seance
from app.debrief.schemas import FusionnerPayload
from app.debrief_models import DebriefFlight, DebriefSession, RouteChoix, RouteGardee
from app.models import Depot, Event, Profile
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


def _travail(vol="BISON", type_vol="Mi-24P", lats=(35.0, 35.1, 35.2), heure="20:00:00", route="SAMANDAG",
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
    assert gardee.routes == routes_seance.routes_prevues.lire_travail(_travail())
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


def test_fusion_les_choix_rejoignent_la_mission_gardee(admin):
    db = _base_lot()
    gardee = uuid.UUID(deposer(db, "debrief_v2.log.gz")["session_id"])
    source = uuid.UUID(deposer(db, "debrief_v4.log.gz")["session_id"])
    assert gardee != source
    _choix(db, gardee, "1", "a/v:gardee")
    _choix(db, source, "1", "a/v:source")   # l'objet a déjà le sien dans la gardée
    _choix(db, source, "2", None)
    _choix(db, source, "3", "a/v:trois")
    asyncio.run(dapi.fusionner_sessions(session_id=gardee, body=FusionnerPayload(source_id=source), user=ADMIN, db=db))
    par_session = {(c.session_id, c.object_id): c.cle for c in db.lignes[RouteChoix]}
    # La ligne restée sur la source tombe avec elle en base (`ON DELETE CASCADE`) ; la base en mémoire la garde.
    assert par_session == {(gardee, "1"): "a/v:gardee", (source, "1"): "a/v:source",
                           (gardee, "2"): None, (gardee, "3"): "a/v:trois"}
    assert all(s.id != source for s in db.lignes[DebriefSession])
    assert isinstance(db, _BaseLot) and DebriefFlight in db.lignes


def test_les_nouvelles_tables_tombent_avec_leur_parent():
    def regle(modele, colonne):
        (fk,) = modele.__table__.columns[colonne].foreign_keys
        return fk.target_fullname, fk.ondelete

    assert regle(RouteChoix, "session_id") == ("debrief_session.id", "CASCADE")
    assert regle(RouteGardee, "event_id") == ("events.id", "CASCADE")
    assert not RouteGardee.__table__.columns["depot_id"].foreign_keys
    assert [c.name for c in RouteChoix.__table__.primary_key.columns] == ["session_id", "object_id"]
