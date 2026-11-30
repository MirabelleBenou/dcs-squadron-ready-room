"""Lot « Le moteur du Débrief lit le journal du serveur DCS » (`rr-v1.1.0+13`, R2 à R8) --
l'ingestion du `.rrlog` par le moteur du Débrief.

Hors ligne : la base est une fausse session (`FausseBase`) qui tient en mémoire les
quelques instructions SQLAlchemy que le moteur émet (`select` filtré, `delete`, `add`,
`get`) ; le moteur, lui, tourne tel quel sur les fixtures réduites de
`tests/fixtures/rrlog/` (journaux réels anonymisés). Les reçus de l'agent sont des lignes
`agent_rrlog` dont le gzip est rangé sous `<stockage>/_agent/`, comme la réception le fait.

1. `test_m1_meme_session` -- un `debrief.log` et le `.rrlog` de la même soirée vont à la
   même session (v4 et v2).
2. `test_v4_remplace` -- les chiffres d'une session qui a un `.rrlog` v4 égalent ceux du
   `.rrlog` seul.
3. `test_v2_fusion` -- un `.rrlog` v2 entre dans la fusion : un fait du seul `debrief.log`
   reste.
4. `test_debrief_apres_v4_sans_effet` -- un `debrief.log` après un v4 : gardé, sans
   effet, `serveur_fait_foi`.
5. `test_ordre_arrivee_sans_effet` -- `.rrlog` puis `debrief.log`, et l'inverse : mêmes
   vols, mêmes évènements.
6. `test_passe_demarrage` -- la passe du démarrage lit les reçus en attente, avant le
   recalcul des sessions périmées ; jamais deux fois.
7. `test_second_rrlog_autre_session` -- un second `.rrlog` de la même mission : une autre
   session.
8. `test_duree_vols` -- la durée d'une session à `.rrlog` : du premier début de vol d'un
   joueur à la dernière fin (R5).
9. `test_empreinte_base_types` -- un octet changé dans la base des types change
   `ENGINE_REVISION` (R7).
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import shutil
import sys
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.sql import operators
from sqlalchemy.sql.dml import Delete, Insert
from sqlalchemy.sql.elements import BindParameter, Null, UnaryExpression

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent
from app.config import settings
from app.db import Base
from app.debrief import engine, revision, rrlog
from app.debrief_models import DebriefEvent, DebriefFlight, DebriefGraveyard, DebriefSession, DebriefUpload
from app.models import AgentRrlog, Profile

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "rrlog"
DEPOSANT = 7


# --- La fausse base -----------------------------------------------------------------


def _modele_de_table(table):
    for mapper in Base.registry.mappers:
        if mapper.local_table is table:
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


class _Resultat:
    def __init__(self, lignes, objets: bool):
        self._lignes = lignes
        self._objets = objets

    def scalars(self):
        return SimpleNamespace(
            all=lambda: [ligne[0] for ligne in self._lignes],
            first=lambda: self._lignes[0][0] if self._lignes else None,
        )

    def all(self):
        return list(self._lignes)


class FausseBase:
    """Une session asynchrone en mémoire : `add` pose les valeurs par défaut des colonnes,
    `execute` lit les `select` (filtres `==`, `>=`, `in_`, `is_`, tri, limite), applique les
    `delete` et ignore les `insert` (les catégories d'unités)."""

    def __init__(self):
        self.lignes: dict[type, list] = defaultdict(list)
        self.commits = 0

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
        self.commits += 1

    async def rollback(self):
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
            return _Resultat([], False)
        if isinstance(stmt, Delete):
            modele = _modele_de_table(stmt.table)
            self.lignes[modele] = [o for o in self.lignes[modele] if not _garde(o, stmt._where_criteria)]
            return _Resultat([], False)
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
            return _Resultat([(o,) for o in rangs], True)
        return _Resultat([tuple(getattr(o, d["name"]) for d in descr) for o in rangs], False)


class Fabrique:
    """`AsyncSessionLocal` doublée : chaque session ouverte est la même fausse base."""

    def __init__(self, db: FausseBase):
        self.db = db

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *exc):
        return False


@pytest.fixture
def banc(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DEBRIEF_STORAGE_DIR", str(tmp_path))
    monkeypatch.setattr(engine, "_verrou_depot", asyncio.Lock())
    return tmp_path


def _base() -> FausseBase:
    db = FausseBase()
    db.add(Profile(id=DEPOSANT, username="deposant", global_name="Deposant"))
    return db


def _octets(nom: str) -> bytes:
    return gzip.decompress((FIXTURES / nom).read_bytes())


def recevoir(db: FausseBase, stockage: Path, octets: bytes, fichier: str = "rr_essai.rrlog") -> AgentRrlog:
    """Ce que la réception laisse : le gzip rangé sous `_agent/<sha256>.rrlog.gz`, une ligne
    `agent_rrlog` `en_attente`."""
    sha = hashlib.sha256(octets).hexdigest()
    dossier = stockage / "_agent"
    dossier.mkdir(exist_ok=True)
    gz = gzip.compress(octets)
    (dossier / f"{sha}.rrlog.gz").write_bytes(gz)
    h = agent.champs_de_la_ligne_h(octets.split(b"\n", 1)[0]) or {}
    recu = AgentRrlog(
        sha256=sha, fichier=fichier, chemin=f"_agent/{sha}.rrlog.gz", taille_gz=len(gz),
        taille=len(octets), jeton_id=1, etat="en_attente", **h,
    )
    db.add(recu)
    return recu


def lire_rrlog(db, stockage, nom_ou_octets) -> AgentRrlog:
    octets = _octets(nom_ou_octets) if isinstance(nom_ou_octets, str) else nom_ou_octets
    recu = recevoir(db, stockage, octets)
    asyncio.run(engine.ingest_rrlog(db, recu.id))
    return recu


def deposer(db, nom: str) -> dict:
    return asyncio.run(
        engine.ingest_file(
            db, kind="debrief", depositor_profile_id=DEPOSANT, filename="debrief.log",
            raw_bytes=_octets(nom),
        )
    )


def chiffres(db: FausseBase, session_id) -> dict:
    """Ce que la session donne à lire -- vols, évènements, cimetière, durée --, sans les
    identifiants propres à une base (ids, `seen_in`)."""
    vols = sorted(
        (f.object_id or "", f.acmi_track_id or "", f.aircraft_type, f.coalition, f.pilot_callsign,
         f.identity_state, f.identity_source, f.t_start, f.t_end, repr(f.stats))
        for f in db.lignes[DebriefFlight] if f.session_id == session_id
    )
    evenements = sorted(
        (e.type, e.t, e.initiator_object_id or "", e.target_object_id or "", e.weapon or "",
         e.initiator_unit_type or "", e.target_unit_type or "", e.place or "")
        for e in db.lignes[DebriefEvent] if e.session_id == session_id
    )
    cimetiere = sorted(
        (g.unit_type, g.x, g.y) for g in db.lignes[DebriefGraveyard] if g.session_id == session_id
    )
    session = next(s for s in db.lignes[DebriefSession] if s.id == session_id)
    return {"vols": vols, "evenements": evenements, "cimetiere": cimetiere, "duree": session.duration_s}


def _uploads(db, session_id) -> list:
    return [u for u in db.lignes[DebriefUpload] if u.session_id == session_id]


# --- Les tests -----------------------------------------------------------------------


def test_m1_meme_session(banc) -> None:
    for v in ("v4", "v2"):
        db = _base()
        recu = lire_rrlog(db, banc, f"rrlog_{v}.rrlog.gz")
        assert recu.etat == "ingere" and recu.session_id is not None
        resume = deposer(db, f"debrief_{v}.log.gz")
        assert resume["session_created"] is False
        assert uuid.UUID(resume["session_id"]) == recu.session_id
        assert len(db.lignes[DebriefSession]) == 1
        assert sorted(u.kind for u in _uploads(db, recu.session_id)) == ["debrief", "rrlog"]


def test_v4_remplace(banc) -> None:
    seul = _base()
    recu = lire_rrlog(seul, banc, "rrlog_v4.rrlog.gz")
    attendu = chiffres(seul, recu.session_id)
    assert attendu["vols"] and attendu["evenements"] and attendu["cimetiere"]

    # Une session née des journaux des pilotes reçoit le `.rrlog` v4 : il fait foi seul.
    db = _base()
    resume = deposer(db, "debrief_v4.log.gz")
    session_id = uuid.UUID(resume["session_id"])
    avant = chiffres(db, session_id)
    recu2 = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    assert recu2.session_id == session_id
    apres = chiffres(db, session_id)
    assert apres == attendu
    assert apres != avant
    # Le `debrief.log` reste attaché et listé.
    assert sorted(u.kind for u in _uploads(db, session_id)) == ["debrief", "rrlog"]


def test_v2_fusion(banc) -> None:
    db = _base()
    resume = deposer(db, "debrief_v2.log.gz")
    session_id = uuid.UUID(resume["session_id"])
    recu = lire_rrlog(db, banc, "rrlog_v2.rrlog.gz")
    assert recu.session_id == session_id
    ids = {u.kind: str(u.id) for u in _uploads(db, session_id)}
    vus = [e.seen_in for e in db.lignes[DebriefEvent] if e.session_id == session_id]
    # Ce que le `debrief.log` porte de plus reste ; ce que le `.rrlog` apporte s'ajoute ; ce
    # qu'ils voient tous deux ne compte qu'une fois.
    assert [ids["debrief"]] in vus
    assert [ids["rrlog"]] in vus
    assert sorted(ids.values()) in vus
    # Un fait présent dans le seul `debrief.log` : un tir nommé comme le journal du pilote.
    seul = _base()
    recu_seul = lire_rrlog(seul, banc, "rrlog_v2.rrlog.gz")
    faits_seul = {(e.type, e.initiator_object_id, e.weapon) for e in seul.lignes[DebriefEvent]
                  if e.session_id == recu_seul.session_id}
    du_journal = [e for e in db.lignes[DebriefEvent]
                  if e.session_id == session_id and e.seen_in == [ids["debrief"]] and e.type == "shot"]
    assert any((e.type, e.initiator_object_id, e.weapon) not in faits_seul for e in du_journal)


def test_debrief_apres_v4_sans_effet(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    avant = chiffres(db, recu.session_id)
    resume = deposer(db, "debrief_v4.log.gz")
    assert resume["serveur_fait_foi"] is True
    assert resume["session_created"] is False
    assert uuid.UUID(resume["session_id"]) == recu.session_id
    assert len(db.lignes[DebriefSession]) == 1
    assert chiffres(db, recu.session_id) == avant
    assert resume["n_uploads"] == 2
    # Sans `.rrlog` v4, la réponse ne le dit pas.
    autre = _base()
    assert deposer(autre, "debrief_v4.log.gz")["serveur_fait_foi"] is False


def test_ordre_arrivee_sans_effet(banc) -> None:
    for v in ("v4", "v2"):
        a = _base()
        recu = lire_rrlog(a, banc, f"rrlog_{v}.rrlog.gz")
        deposer(a, f"debrief_{v}.log.gz")
        b = _base()
        resume = deposer(b, f"debrief_{v}.log.gz")
        lire_rrlog(b, banc, f"rrlog_{v}.rrlog.gz")
        ca, cb = chiffres(a, recu.session_id), chiffres(b, uuid.UUID(resume["session_id"]))
        assert ca["vols"] == cb["vols"]
        assert ca["evenements"] == cb["evenements"]
        assert ca["cimetiere"] == cb["cimetiere"]


def test_passe_demarrage(banc, monkeypatch) -> None:
    from app import main

    db = _base()
    bon = recevoir(db, banc, _octets("rrlog_v4.rrlog.gz"), "rr_bon.rrlog")
    lignes = _octets("rrlog_v2.rrlog.gz").split(b"\n")
    champs = lignes[0].split(b"\t")
    champs[2] = b"1"
    v1 = recevoir(db, banc, b"\n".join([b"\t".join(champs)] + lignes[1:]), "rr_v1.rrlog")
    illisible = recevoir(db, banc, b"H\trrlog\t4\t0.2.0\tMission\n", "rr_illisible.rrlog")
    (banc / illisible.chemin).write_bytes(b"pas un gzip")

    fabrique = Fabrique(db)
    ordre: list[str] = []

    async def recalcul(db_):
        ordre.append("recalcul:" + ",".join(r.etat for r in (bon, v1, illisible)))
        return 0, 0

    monkeypatch.setattr(agent, "AsyncSessionLocal", fabrique)
    monkeypatch.setattr(main, "AsyncSessionLocal", fabrique)
    monkeypatch.setattr(engine, "recompute_stale_sessions", recalcul)
    asyncio.run(main._startup_recompute_stale_sessions())

    # Les reçus sont lus avant le recalcul des sessions périmées.
    assert ordre == ["recalcul:ingere,refuse,refuse"]
    assert bon.session_id is not None and bon.raison is None
    assert (v1.raison, v1.session_id) == ("version", None)
    assert (illisible.raison, illisible.session_id) == ("lecture", None)
    # Un reçu lu ne se relit jamais.
    n_uploads = len(db.lignes[DebriefUpload])
    assert asyncio.run(agent.lire_les_recus(fabrique)) == (0, 0, 0)
    assert len(db.lignes[DebriefUpload]) == n_uploads == 1


def test_second_rrlog_autre_session(banc) -> None:
    db = _base()
    premier = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    # Le même journal, envoyé une seconde fois sous un autre nom : un autre sha256.
    second_octets = _octets("rrlog_v4.rrlog.gz") + b"S\t2026-11-23T21:50:16Z\t3900.000\t58.0\t31\t5.0\t1.0\t114\t1\t1\n"
    second = lire_rrlog(db, banc, second_octets)
    assert second.etat == "ingere"
    assert second.session_id != premier.session_id
    assert len(db.lignes[DebriefSession]) == 2
    for recu in (premier, second):
        assert [u.kind for u in _uploads(db, recu.session_id)] == ["rrlog"]


def test_duree_vols(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    lu = rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")
    debut = min(v.debut for v in lu.vies)
    fin = max(v.fin for v in lu.vies)
    session = next(s for s in db.lignes[DebriefSession] if s.id == recu.session_id)
    assert session.duration_s == int(round(fin - debut))
    etendue = max(e.t for e in lu.events) - min(e.t for e in lu.events)
    assert session.duration_s < int(round(etendue))


def test_empreinte_base_types(tmp_path, monkeypatch) -> None:
    racine = Path(revision.__file__).resolve().parent.parent
    (tmp_path / "debrief").mkdir()
    (tmp_path / "data").mkdir()
    for nom in revision._MODULES:
        shutil.copy(racine / "debrief" / nom, tmp_path / "debrief" / nom)
    for nom in revision._DONNEES:
        shutil.copy(racine / "data" / nom, tmp_path / "data" / nom)
    monkeypatch.setattr(revision, "_DEBRIEF_DIR", tmp_path / "debrief")
    assert revision._compute_engine_revision() == revision.ENGINE_REVISION

    base = tmp_path / "data" / "object_db_v2_index.json"
    octets = bytearray(base.read_bytes())
    i = octets.index(b"displayName") + 2
    octets[i] = ord("X") if octets[i] != ord("X") else ord("Y")
    base.write_bytes(bytes(octets))
    assert revision._compute_engine_revision() != revision.ENGINE_REVISION
