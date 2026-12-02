"""Lot « Le joueur du serveur DCS lié à son pilote par son ucid » (`rr-v1.1.0+15`) -- les
dix preuves du cadrage, avec son addendum 1 (la liaison oubliée se marque `oublie`).

Hors ligne : la base est une fausse session (`_Base`) qui tient en mémoire les quelques
instructions SQLAlchemy que le moteur et les routes émettent (le patron de
`tests/test_rrlog_ingestion.py`) ; le moteur tourne tel quel sur les fixtures anonymisées de
`tests/fixtures/rrlog/` (`Joueur N`, `ucid` hachés). Les routes se jouent avec le
`TestClient` de FastAPI, dépendances remplacées ; le recalcul de fond est noté, puis joué à
la main par `engine.recompute_stale_sessions`.

1. `test_ucid_du_vol` -- un vol d'un `.rrlog` reçoit l'`ucid` de son joueur ; un siège `_2`
   jamais ; un nom à deux `ucid` : aucun. L'appareil d'un pilote rejoint par un équipier
   (le journal du siège déposé) garde l'`ucid` du pilote (addendum 2, A2).
2. `test_ucid_passe_avant_le_nom` -- `ucid` lié à A, indicatif qui correspond à B : A ; un
   vol détaché par un administrateur le reste (addendum 2, C1).
3. `test_deposant_passe_avant_le_ucid` -- `.rrlog` v4 qui fait foi, `debrief.log` de B (A3),
   `ucid` lié à A : B (lot « La première identification d'un pilote », R1034).
4. `test_pose_par_nom_retenu` -- un vol rattaché par alias pose `(ucid, A, "alias")`.
5. `test_pas_de_pose_par_deduction` -- `nom_acmi`, `nom_prefixe` : rien ; `under_control`
   pose une ligne `debrief` quand l'`ucid` est libre (R1034).
6. `test_identifier_retient_ucid` -- `identify` pose la ligne ; une autre session de cet
   `ucid`, sous un autre indicatif, passe périmée puis, recalculée, va au même pilote.
7. `test_identifier_deplace_ucid` -- `ucid` lié à A, `identify` vers B : la ligne est à B.
8. `test_oublier_compte` -- « Oublier » un nom retenu oublie aussi le compte qu'il a fait
   lier (addendum 2, B3) ; `DELETE .../alias` sur un vol `ucid` : la ligne passe à
   `oublie`, l'alias reste, le vol retombe au nom, aucun recalcul ne repose la liaison ;
   puis `identify` la rouvre.
9. `test_delier_profil` -- la route neuve : administrateur, deux fois, membre, autre profil.
10. `test_membre_comptes_dcs_visibilite` -- le membre et un administrateur voient
    `comptes_dcs`, un autre membre et un invité `null` ; une ligne `oublie` n'y est pas ;
    aucune réponse ne contient un `ucid` entier.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import sys
import uuid
import warnings
from base64 import b64encode
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import itsdangerous
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql.dml import OnConflictDoUpdate
from sqlalchemy.sql import operators
from sqlalchemy.sql.dml import Delete, Insert
from sqlalchemy.sql.elements import BindParameter, Null, UnaryExpression

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from app import agent
from app.auth import get_current_user
from app.capabilities import require_debrief_access
from app.config import settings
from app.db import Base, get_db
from app.debrief import api as dapi
from app.debrief import engine, rrlog
from app.debrief.debriefer import DebriefEvent, DebriefHeader, DebriefLogData
from app.debrief_models import (
    DebriefFlight,
    DebriefSession,
    DebriefUpload,
    ProfileDcsAlias,
    ProfileDcsUcid,
)
from app.main import app
from app.models import AgentRrlog, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rrlog"
A, B, DEPOSANT = 101, 102, 7
ADMIN = {"id": "900", "name": "Admin", "roles": []}


# --- La fausse base ------------------------------------------------------------------


def _modele_de_table(table):
    for mapper in Base.registry.mappers:
        if mapper.local_table.name == table.name:
            return mapper.class_
    raise AssertionError(f"table inconnue : {table}")


def _valeur(expr):
    if isinstance(expr, Null):
        return None
    if isinstance(expr, BindParameter):
        return expr.effective_value
    raise AssertionError(f"expression non prise en charge : {expr!r}")


_OPS = {
    operators.eq: lambda a, b: a == b,
    operators.ne: lambda a, b: a != b,
    operators.ge: lambda a, b: a is not None and a >= b,
    operators.gt: lambda a, b: a is not None and a > b,
    operators.le: lambda a, b: a is not None and a <= b,
    operators.lt: lambda a, b: a is not None and a < b,
    operators.in_op: lambda a, b: a in b,
    operators.is_: lambda a, b: a is b,
    operators.is_not: lambda a, b: a is not b,
}


def _garde(objet, criteres) -> bool:
    for c in criteres:
        if not _OPS[c.operator](getattr(objet, c.left.key), _valeur(c.right)):
            return False
    return True


class _Rangee(tuple):
    """Une ligne d'un `select` de colonnes : un tuple, lisible aussi par le nom des colonnes."""

    def __new__(cls, valeurs, noms):
        rangee = super().__new__(cls, valeurs)
        rangee._noms = noms
        return rangee

    def __getattr__(self, nom):
        try:
            return self[self._noms.index(nom)]
        except ValueError:
            raise AttributeError(nom) from None


class _Resultat:
    def __init__(self, lignes):
        self._lignes = lignes

    def scalars(self):
        return SimpleNamespace(
            all=lambda: [ligne[0] for ligne in self._lignes],
            first=lambda: self._lignes[0][0] if self._lignes else None,
        )

    def all(self):
        return list(self._lignes)

    def first(self):
        return self._lignes[0] if self._lignes else None

    def scalar_one_or_none(self):
        return self._lignes[0][0] if self._lignes else None


class _Base:
    """Une session asynchrone en mémoire. `execute` lit les `select` (filtres `==`, `in_`,
    `is_`, tri, limite), applique les `delete`, et ne garde des `insert` que ceux de
    `profile_dcs_ucid` (la pose du moteur, `ON CONFLICT DO NOTHING`)."""

    def __init__(self):
        self.lignes: dict[type, list] = defaultdict(list)

    def add(self, objet):
        for col in objet.__table__.columns:
            if getattr(objet, col.key, None) is not None:
                continue
            if col.primary_key:
                setattr(objet, col.key, uuid.uuid4() if col.type.python_type is uuid.UUID
                        else len(self.lignes[type(objet)]) + 1)
            elif col.default is not None and col.default.is_scalar:
                setattr(objet, col.key, col.default.arg)
            elif col.server_default is not None and col.type.python_type is datetime:
                setattr(objet, col.key, datetime.now(timezone.utc))
        if objet not in self.lignes[type(objet)]:
            self.lignes[type(objet)].append(objet)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def close(self):
        pass

    async def delete(self, objet):
        self.lignes[type(objet)].remove(objet)

    async def get(self, modele, cle):
        pk = modele.__table__.primary_key.columns.values()[0].key
        return next((o for o in self.lignes[modele] if getattr(o, pk) == cle), None)

    async def scalar(self, stmt):
        lignes = (await self.execute(stmt)).all()
        return lignes[0][0] if lignes else None

    async def execute(self, stmt, *args):
        if isinstance(stmt, Insert):
            if stmt.table.name == ProfileDcsUcid.__tablename__:
                valeurs = stmt.compile(dialect=postgresql.dialect()).params
                deja = next((o for o in self.lignes[ProfileDcsUcid] if o.ucid == valeurs["ucid"]), None)
                if deja is None:
                    self.add(ProfileDcsUcid(
                        ucid=valeurs["ucid"], profile_id=valeurs["profile_id"],
                        origine=valeurs["origine"],
                    ))
                elif isinstance(stmt._post_values_clause, OnConflictDoUpdate):
                    # `DO UPDATE` : le profil et l'origine de la ligne proposée (`excluded`).
                    deja.profile_id, deja.origine = valeurs["profile_id"], valeurs["origine"]
            return _Resultat([])
        if isinstance(stmt, Delete):
            modele = _modele_de_table(stmt.table)
            self.lignes[modele] = [o for o in self.lignes[modele] if not _garde(o, stmt._where_criteria)]
            return _Resultat([])
        descr = stmt.column_descriptions
        modele = descr[0]["entity"]
        rangs = [o for o in self.lignes[modele] if _garde(o, stmt._where_criteria)]
        for clause in reversed(stmt._order_by_clauses):
            inverse = isinstance(clause, UnaryExpression) and clause.modifier is operators.desc_op
            col = clause.element if isinstance(clause, UnaryExpression) else clause
            rangs.sort(key=lambda o, k=col.key: getattr(o, k), reverse=inverse)
        if stmt._limit_clause is not None:
            rangs = rangs[: _valeur(stmt._limit_clause)]
        if descr[0]["expr"] is modele:
            return _Resultat([(o,) for o in rangs])
        noms = [d["name"] for d in descr]
        return _Resultat([_Rangee([getattr(o, n) for n in noms], noms) for o in rangs])


class _Fabrique:
    """`AsyncSessionLocal` doublée : chaque session ouverte est la même fausse base."""

    def __init__(self, db):
        self.db = db

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *exc):
        return False


# --- Le banc -------------------------------------------------------------------------


@pytest.fixture
def banc(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DEBRIEF_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(engine, "_verrou_depot", asyncio.Lock())
    return tmp_path


def _base(**noms) -> _Base:
    db = _Base()
    db.add(Profile(id=DEPOSANT, username="deposant", global_name="Deposant"))
    db.add(Profile(id=A, username="pilote-a", global_name=noms.get("a", "Pilote A")))
    db.add(Profile(id=B, username="pilote-b", global_name=noms.get("b", "Pilote B")))
    return db


def _octets(nom: str) -> bytes:
    return gzip.decompress((FIXTURES / nom).read_bytes())


def _v4() -> bytes:
    return _octets("rrlog_v4.rrlog.gz")


def _rrlog(db, stockage: Path, octets: bytes) -> uuid.UUID:
    """Ce que la réception laisse (le gzip sous `_agent/`, une ligne `agent_rrlog`), puis la
    lecture du moteur. Rend la session."""
    sha = hashlib.sha256(octets).hexdigest()
    dossier = stockage / "_agent"
    dossier.mkdir(exist_ok=True)
    gz = gzip.compress(octets)
    (dossier / f"{sha}.rrlog.gz").write_bytes(gz)
    h = agent.champs_de_la_ligne_h(octets.split(b"\n", 1)[0]) or {}
    recu = AgentRrlog(
        sha256=sha, fichier="rr_essai.rrlog", chemin=f"_agent/{sha}.rrlog.gz", taille_gz=len(gz),
        taille=len(octets), jeton_id=1, etat="en_attente", **h,
    )
    db.add(recu)
    asyncio.run(engine.ingest_rrlog(db, recu.id))
    assert recu.etat == "ingere"
    return recu.session_id


def _deposer(db, nom: str) -> uuid.UUID:
    resume = asyncio.run(engine.ingest_file(
        db, kind="debrief", depositor_profile_id=DEPOSANT, filename="debrief.log",
        raw_bytes=_octets(nom),
    ))
    return uuid.UUID(resume["session_id"])


def _ucid(nom: str) -> str:
    """L'`ucid` (anonymisé) d'un joueur de la fixture v4."""
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    return next(j.ucid for j in lu.joueurs if j.nom == nom)


def _vol(db, session_id, indicatif: str):
    vols = [f for f in db.lignes[DebriefFlight] if f.session_id == session_id and f.pilot_callsign == indicatif]
    assert len(vols) == 1, (indicatif, len(vols))
    return vols[0]


def _qui(vol) -> tuple:
    return (vol.pilote_profile_id, vol.identity_state, vol.identity_source)


def _liaisons(db) -> list[tuple]:
    return sorted((o.ucid, o.profile_id, o.origine) for o in db.lignes[ProfileDcsUcid])


def _recalculer(db, session_id) -> None:
    asyncio.run(engine.recompute_session(db, session_id))


def _cookie(user: dict) -> str:
    session = {"id": user["id"], "roles": [], "exp": "2999-01-01T00:00:00+00:00"}
    donnees = b64encode(json.dumps(session).encode("utf-8"))
    return "session=" + itsdangerous.TimestampSigner(str(settings.SESSION_SECRET)).sign(donnees).decode("utf-8")


@pytest.fixture
def client(banc, monkeypatch):
    """Le `TestClient` sur l'application : la fausse base (`client.db`), le lecteur du moment
    (`client.user`), le recalcul de fond noté et non lancé, et la fiche publique d'un membre
    réduite à son identifiant (elle n'est pas l'objet de ces preuves)."""
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])

    async def _fiche(db, profile_id):
        return ({"id": str(profile_id), "name": "x"}, [], {}) if profile_id in (A, B) else None

    monkeypatch.setattr(dapi, "_fiche_publique", _fiche)
    etat = SimpleNamespace(db=None, user=ADMIN, recalculs=0)

    async def _db():
        return etat.db

    async def _lecteur():
        return etat.user

    def _note():
        etat.recalculs += 1

    monkeypatch.setattr(dapi, "_lancer_le_recalcul", _note)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _lecteur
    app.dependency_overrides[require_debrief_access] = _lecteur

    def requete(methode, chemin, **kw):
        tc = TestClient(app, follow_redirects=False, headers={"cookie": _cookie(etat.user)})
        return tc.request(methode, chemin, **kw)

    etat.requete = requete
    try:
        yield etat
    finally:
        app.dependency_overrides.clear()


# Le cas du siège d'équipage (patron de `tests/test_siege_equipage.py`, noms anonymes) :
# l'équipier (le déposant) vole d'abord son appareil, puis rejoint en siège celui du pilote.
VOL_DE_L_EQUIPIER, VOL_DU_PILOTE = "16777986", "16777987"
PILOTE_DU_SIEGE, EQUIPIER = "Dragoon 2-1 | Joueur 61", "Joueur 62"
UCID_PILOTE, UCID_EQUIPIER = "d" * 32, "e" * 32


def _ev(index, t, type_, oid, pilote, mission_id=None) -> DebriefEvent:
    return DebriefEvent(
        index=index, t=t, type=type_,
        initiator_object_id=oid, initiator_pilot_name=pilote, initiator_unit_type="Mi-24P",
        initiator_mission_id=None, initiator_coalition="2",
        target_object_id=None, target_pilot_name=None, target_unit_type=None,
        weapon=None, event_id=str(index), linked_event_id=None,
        target_slot=None, target_mission_id=mission_id, raw={},
    )


def _session_siege(db, stockage: Path, monkeypatch) -> uuid.UUID:
    """Une session : le `debrief.log` de l'équipier (déposé par `DEPOSANT`, lu tel que le
    lecteur le rendrait) et un `.rrlog` v3 endormi (une ligne `Z`), qui ne fait pas foi, aux
    seules lignes `H`, `J` et `Z`.
    Puis `recompute_session`."""
    evenements = [
        _ev(1, 176.574, "under control", VOL_DE_L_EQUIPIER, "PLAYER", "1"),
        _ev(2, 1494.074, "engine startup", VOL_DE_L_EQUIPIER, "Mi-24P"),
        _ev(3, 1497.82, "engine startup", VOL_DU_PILOTE, PILOTE_DU_SIEGE),
        _ev(4, 2149.389, "takeoff", VOL_DU_PILOTE, PILOTE_DU_SIEGE),
        _ev(5, 4682.514, "land", VOL_DE_L_EQUIPIER, "Mi-24P"),
        _ev(6, 4731.395, "relinquished", VOL_DE_L_EQUIPIER, "PLAYER", "1"),
        _ev(7, 4738.791, "under control", VOL_DU_PILOTE, EQUIPIER, "2"),
        _ev(8, 4738.791, "under control", VOL_DU_PILOTE, EQUIPIER, "2"),
        _ev(9, 4937.955, "takeoff", VOL_DU_PILOTE, PILOTE_DU_SIEGE),
        _ev(10, 5596.072, "land", VOL_DU_PILOTE, PILOTE_DU_SIEGE),
    ]
    journal = DebriefLogData(header=DebriefHeader(), events=evenements, graveyard=[])
    monkeypatch.setattr(engine.debriefer_mod, "parse_debrief_log", lambda chemin: journal)
    serveur = stockage / "serveur.rrlog"
    serveur.write_text(
        "H\trrlog\t3\t0.1.2\tMission_Entrainement\tCaucasus\t1990-01-01\t36000\t2026-11-02T20:00:00Z\n"
        f"J\t10.000\t2026-11-02T20:00:10Z\tconnexion\t2\t{PILOTE_DU_SIEGE}\t{UCID_PILOTE}\t0\t\n"
        f"J\t20.000\t2026-11-02T20:00:20Z\tslot\t2\t{PILOTE_DU_SIEGE}\t{UCID_PILOTE}\t2\t7757\n"
        f"J\t30.000\t2026-11-02T20:00:30Z\tconnexion\t3\t{EQUIPIER}\t{UCID_EQUIPIER}\t0\t\n"
        f"J\t40.000\t2026-11-02T20:00:40Z\tslot\t3\t{EQUIPIER}\t{UCID_EQUIPIER}\t2\t7756\n"
        f"J\t4700.000\t2026-11-02T21:18:20Z\tslot\t3\t{EQUIPIER}\t{UCID_EQUIPIER}\t2\t7757_2\n"
        "Z\t2026-11-02T21:20:00Z\t4800.000\tcollecteur:pont muet\n",
        encoding="utf-8",
    )
    assert rrlog.fait_foi(rrlog.lire(serveur)) is False
    session = DebriefSession(id=uuid.uuid4(), title="Siège d'équipage")
    db.add(session)
    maintenant = datetime.now(timezone.utc)
    db.add(DebriefUpload(id=uuid.uuid4(), session_id=session.id, kind="debrief", filename="debrief.log",
                         sha256="a" * 64, raw_stored_path=str(stockage / "siege.log"),
                         depositor_profile_id=DEPOSANT, uploaded_at=maintenant))
    db.add(DebriefUpload(id=uuid.uuid4(), session_id=session.id, kind="rrlog", filename="serveur.rrlog",
                         sha256="b" * 64, raw_stored_path=str(serveur), uploaded_at=maintenant))
    _recalculer(db, session.id)
    return session.id


# --- Les preuves ---------------------------------------------------------------------


def test_ucid_du_vol(banc, monkeypatch) -> None:
    # Un vol d'un `.rrlog` reçoit l'`ucid` de son joueur.
    db = _base()
    sid = _rrlog(db, banc, _v4())
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    table = {j.nom: j.ucid for j in lu.joueurs if j.nom}
    vols = [f for f in db.lignes[DebriefFlight] if f.session_id == sid]
    assert vols and all(f.ucid == table[f.pilot_callsign] for f in vols)

    # Un siège `_2` jamais : une ligne de siège ne donne rien (Joueur 90), ni ne bloque rien
    # (Joueur 14, un autre `ucid` en siège) ; un nom à deux `ucid` (Joueur 19) : aucun.
    u90, autre14, autre19 = "a" * 32, "b" * 32, "c" * 32
    ajout = (
        f"J\t3900.000\t2026-11-23T21:17:00Z\tconnexion\t9\tJoueur 19\t{autre19}\t0\t\n"
        f"J\t3901.000\t2026-11-23T21:17:01Z\tslot\t10\tJoueur 90\t{u90}\t2\t1000022_2\n"
        f"J\t3902.000\t2026-11-23T21:17:02Z\tslot\t11\tJoueur 14\t{autre14}\t2\t1000026_2\n"
    ).encode()
    db2 = _base()
    sid2 = _rrlog(db2, banc, _v4() + ajout)
    assert _vol(db2, sid2, "Joueur 19").ucid is None
    assert _vol(db2, sid2, "Joueur 14").ucid == _ucid("Joueur 14")
    table2 = engine._ucid_par_nom([(None, rrlog.lire(banc / "_agent" / f"{hashlib.sha256(_v4() + ajout).hexdigest()}.rrlog.gz"))])
    assert "Joueur 90" not in table2 and "Joueur 19" not in table2

    # Addendum 2 (A2) : le journal d'un équipier déposé (le cas Mi-24P de
    # `tests/test_siege_equipage.py`), un `.rrlog` v3 endormi, qui ne fait pas foi, dont les `J`
    # nomment le pilote et, en siège, l'équipier. Le vol du pilote garde son `ucid` ;
    # aucun vol ne reçoit celui de l'équipier.
    db3 = _base()
    sid3 = _session_siege(db3, banc, monkeypatch)
    vols3 = {f.object_id: f for f in db3.lignes[DebriefFlight] if f.session_id == sid3}
    assert vols3[VOL_DU_PILOTE].pilot_callsign == PILOTE_DU_SIEGE
    assert vols3[VOL_DU_PILOTE].ucid == UCID_PILOTE
    assert vols3[VOL_DE_L_EQUIPIER].pilote_profile_id == DEPOSANT
    assert all(f.ucid != UCID_EQUIPIER for f in vols3.values())


def test_ucid_passe_avant_le_nom(banc) -> None:
    # B porte le nom du joueur (correspondance exacte et segment) ; l'`ucid` est lié à A.
    db = _base(b="Joueur 19")
    sid = _rrlog(db, banc, _v4())
    assert _qui(_vol(db, sid, "Joueur 19"))[0] == B
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 19"), profile_id=A, origine="identifier"))
    # Addendum 2 (C1) : un vol détaché par un administrateur, dont l'`ucid` est lié, le reste --
    # le geste manuel passe après la passe `ucid`.
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 14"), profile_id=A, origine="identifier"))
    detache = _vol(db, sid, "Joueur 14")
    detache.pilote_profile_id, detache.identity_state, detache.identity_source = None, "anonyme", "detache"
    _recalculer(db, sid)
    assert _qui(_vol(db, sid, "Joueur 19")) == (A, "nomme", "ucid")
    assert _qui(_vol(db, sid, "Joueur 14")) == (None, "anonyme", "detache")


def test_deposant_passe_avant_le_ucid(banc) -> None:
    db = _base()
    sid = _deposer(db, "debrief_v4.log.gz")
    assert _rrlog(db, banc, _v4()) == sid
    vol = _vol(db, sid, "Joueur 21")
    assert _qui(vol) == (DEPOSANT, "nomme", "under_control")     # A3 : le déposant (B)
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 21"), profile_id=A, origine="identifier"))
    _recalculer(db, sid)
    assert _qui(_vol(db, sid, "Joueur 21")) == (DEPOSANT, "nomme", "under_control")


def test_pose_par_nom_retenu(banc) -> None:
    db = _base()
    db.add(ProfileDcsAlias(profile_id=A, alias_segment="joueur 19"))
    sid = _rrlog(db, banc, _v4())
    assert _qui(_vol(db, sid, "Joueur 19")) == (A, "nomme", "alias")
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "alias")]
    # Au recalcul suivant, la liaison rattache le vol ; elle ne se repose pas.
    _recalculer(db, sid)
    assert _qui(_vol(db, sid, "Joueur 19")) == (A, "nomme", "ucid")
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "alias")]


def test_pas_de_pose_par_deduction(banc) -> None:
    # A : segment exact (`nom_acmi`) ; B : préfixe (`nom_prefixe`) ; le déposant : `under_control`.
    db = _base(a="Escadre | Joueur 19", b="Joueur 3")
    sid = _deposer(db, "debrief_v4.log.gz")
    _rrlog(db, banc, _v4())
    assert _qui(_vol(db, sid, "Joueur 19")) == (A, "nomme", "nom_acmi")
    assert _qui(_vol(db, sid, "Joueur 31")) == (B, "nomme", "nom_prefixe")
    assert _qui(_vol(db, sid, "Joueur 21")) == (DEPOSANT, "nomme", "under_control")
    _recalculer(db, sid)
    # Lot « La première identification d'un pilote » (R1034) : `under_control` pose une
    # ligne `debrief` quand l'`ucid` est libre ; les comparaisons de noms, aucune.
    assert _liaisons(db) == [(_ucid("Joueur 21"), DEPOSANT, "debrief")]


def test_identifier_retient_ucid(client, banc) -> None:
    db = client.db = _base()
    s1 = _rrlog(db, banc, _v4())
    # La même soirée, le joueur sous un autre indicatif : une autre session.
    s2 = _rrlog(db, banc, _v4().replace(b"Joueur 19", b"Autre Indicatif"))
    assert s1 != s2
    assert _vol(db, s2, "Autre Indicatif").pilote_profile_id is None
    vol = _vol(db, s1, "Joueur 19")
    r = client.requete("POST", f"/api/debrief/sessions/{s1}/flights/{vol.id}/identify",
                       json={"pilote_profile_id": A})
    assert r.status_code == 200 and r.json()["pilote_profile_id"] == str(A)
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "identifier")]
    sessions = {s.id: s for s in db.lignes[DebriefSession]}
    assert sessions[s2].stats_engine_rev is None                 # l'autre session : périmée
    assert sessions[s1].stats_engine_rev is not None             # la courante : réglée dans la requête
    assert client.recalculs == 1                                 # le recalcul de fond est lancé
    assert asyncio.run(engine.recompute_stale_sessions(db)) == (1, 0)
    assert _qui(_vol(db, s2, "Autre Indicatif")) == (A, "nomme", "ucid")


def test_identifier_deplace_ucid(client, banc) -> None:
    db = client.db = _base()
    sid = _rrlog(db, banc, _v4())
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 19"), profile_id=A, origine="alias"))
    _recalculer(db, sid)
    vol = _vol(db, sid, "Joueur 19")
    assert _qui(vol) == (A, "nomme", "ucid")
    r = client.requete("POST", f"/api/debrief/sessions/{sid}/flights/{vol.id}/identify",
                       json={"pilote_profile_id": B})
    assert r.status_code == 200
    assert _liaisons(db) == [(_ucid("Joueur 19"), B, "identifier")]
    _recalculer(db, sid)
    assert _qui(_vol(db, sid, "Joueur 19"))[:2] == (B, "nomme")


def test_oublier_compte(client, banc) -> None:
    db = client.db = _base()
    # Addendum 2 (B3) : un vol rattaché par un nom retenu fait lier son compte (`alias`) ;
    # « Oublier » ce nom oublie aussi le compte, et le vol ne revient plus à A.
    db.add(ProfileDcsAlias(profile_id=A, alias_segment="joueur 19"))
    s1 = _rrlog(db, banc, _v4())
    s2 = _rrlog(db, banc, _v4() + b"S\t2026-11-23T21:50:16Z\t3900.000\t58.0\t31\t5.0\t1.0\t114\t1\t1\n")
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "alias")]
    vol = _vol(db, s1, "Joueur 19")
    assert _qui(vol) == (A, "nomme", "alias")
    r = client.requete("DELETE", f"/api/debrief/sessions/{s1}/flights/{vol.id}/alias")
    assert r.status_code == 200
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "oublie")]
    assert db.lignes[ProfileDcsAlias] == []
    assert next(s for s in db.lignes[DebriefSession] if s.id == s2).stats_engine_rev is None
    assert client.recalculs == 1
    assert asyncio.run(engine.recompute_stale_sessions(db)) == (1, 0)
    _recalculer(db, s1)
    assert _vol(db, s1, "Joueur 19").pilote_profile_id != A
    assert _vol(db, s2, "Joueur 19").pilote_profile_id != A
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "oublie")]
    client.recalculs = 0

    # « Identifier » retient le nom et lie le compte ; au recalcul, le vol va au compte.
    vol = _vol(db, s1, "Joueur 19")
    assert client.requete("POST", f"/api/debrief/sessions/{s1}/flights/{vol.id}/identify",
                          json={"pilote_profile_id": A}).status_code == 200
    assert asyncio.run(engine.recompute_stale_sessions(db)) == (1, 0)
    _recalculer(db, s1)
    vol = _vol(db, s1, "Joueur 19")
    assert _qui(vol) == (A, "nomme", "ucid")
    assert _qui(_vol(db, s2, "Joueur 19")) == (A, "nomme", "ucid")

    # « Oublier » : la ligne passe à `oublie`, l'alias reste, le vol retombe au nom.
    r = client.requete("DELETE", f"/api/debrief/sessions/{s1}/flights/{vol.id}/alias")
    assert r.status_code == 200
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "oublie")]
    assert [(o.alias_segment, o.profile_id) for o in db.lignes[ProfileDcsAlias]] == [("joueur 19", A)]
    assert _qui(_vol(db, s1, "Joueur 19")) == (A, "nomme", "alias")
    assert next(s for s in db.lignes[DebriefSession] if s.id == s2).stats_engine_rev is None
    assert client.recalculs == 2
    # Aucun recalcul -- la session courante, l'autre session -- ne repose la liaison.
    assert asyncio.run(engine.recompute_stale_sessions(db)) == (1, 0)
    _recalculer(db, s1)
    assert _qui(_vol(db, s2, "Joueur 19")) == (A, "nomme", "alias")
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "oublie")]

    # « Identifier » rouvre le compte.
    vol = _vol(db, s1, "Joueur 19")
    assert client.requete("POST", f"/api/debrief/sessions/{s1}/flights/{vol.id}/identify",
                          json={"pilote_profile_id": A}).status_code == 200
    assert _liaisons(db) == [(_ucid("Joueur 19"), A, "identifier")]


def test_delier_profil(client, banc) -> None:
    db = client.db = _base()
    sid = _rrlog(db, banc, _v4())
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 19"), profile_id=A, origine="identifier"))
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 14"), profile_id=B, origine="identifier"))
    lien_a, lien_b = (o.id for o in db.lignes[ProfileDcsUcid])
    chemin = f"/api/debrief/membres/{A}/comptes-dcs/{lien_a}"

    # Un membre : 403, rien ne change.
    client.user = {"id": str(A), "name": "Pilote A", "roles": []}
    assert client.requete("DELETE", chemin).status_code == 403
    client.user = ADMIN
    # La ligne d'un autre profil : 404.
    assert client.requete("DELETE", f"/api/debrief/membres/{A}/comptes-dcs/{lien_b}").status_code == 404
    assert [o.origine for o in db.lignes[ProfileDcsUcid]] == ["identifier", "identifier"]

    # L'administrateur : `{"ok": true}`, la ligne passe à `oublie`, les sessions de l'ucid périmées.
    r = client.requete("DELETE", chemin)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert _liaisons(db) == sorted([(_ucid("Joueur 19"), A, "oublie"), (_ucid("Joueur 14"), B, "identifier")])
    assert next(s for s in db.lignes[DebriefSession] if s.id == sid).stats_engine_rev is None
    assert client.recalculs == 1
    r = client.requete("GET", f"/api/debrief/membres/{A}")
    assert r.status_code == 200 and r.json()["comptes_dcs"] == []
    # Une seconde fois : 404.
    assert client.requete("DELETE", chemin).status_code == 404


def test_membre_comptes_dcs_visibilite(client, banc) -> None:
    db = client.db = _base()
    sid = _rrlog(db, banc, _v4())
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 19"), profile_id=A, origine="identifier"))
    db.add(ProfileDcsUcid(ucid=_ucid("Joueur 14"), profile_id=A, origine="oublie"))
    _recalculer(db, sid)
    lien = next(o.id for o in db.lignes[ProfileDcsUcid] if o.origine == "identifier")
    attendu = [{"id": lien, "ucid_court": _ucid("Joueur 19")[:6], "noms": ["Joueur 19"]}]
    textes = []
    # Un invité dont l'`id` (celui de son invitation) égale celui du membre : `null` (D1).
    invite = {"id": str(A), "name": "Invité", "roles": [], "invite": True}
    for lecteur, voit in ((ADMIN, True), ({"id": str(A), "name": "A", "roles": []}, True),
                          ({"id": str(B), "name": "B", "roles": []}, False), (invite, False)):
        client.user = lecteur
        r = client.requete("GET", f"/api/debrief/membres/{A}")
        assert r.status_code == 200
        assert r.json()["comptes_dcs"] == (attendu if voit else None)
        textes.append(r.text)
    client.user = ADMIN
    vol = _vol(db, sid, "Joueur 19")
    assert vol.ucid == _ucid("Joueur 19")
    r = client.requete("GET", f"/api/debrief/sessions/{sid}/flights/{vol.id}")
    assert r.status_code == 200 and r.json()["identity_source"] == "ucid"
    textes.append(r.text)
    # Aucune réponse ne contient un `ucid` entier, ni lié, ni oublié.
    for texte in textes:
        for ucid in (_ucid("Joueur 19"), _ucid("Joueur 14")):
            assert ucid not in texte
