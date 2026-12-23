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
   `.rrlog` seul (l'attribution au déposant mise à part, A3).
3. `test_v2_fait_foi` -- lot « Un vol tiré du journal du serveur DCS est complet » (R1030) :
   une session qui a un `debrief.log` et un `.rrlog` v2 sans ligne `Z` a les chiffres du
   `.rrlog` v2 seul (l'attribution au déposant mise à part, A3) ; le `debrief.log` reste
   attaché et listé ; `serveur_fait_foi` vrai.
4. `test_debrief_apres_v4_sans_effet` -- un `debrief.log` après un v4 : gardé, sans
   effet sur les chiffres, `serveur_fait_foi`.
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
10. `test_v4_garde_deposant` -- addendum 1 (A3) : sur une session v4, le vol que pilotait
    le déposant d'un `debrief.log` (par son `object_id`) garde son déposant.
11. `test_v4_sommeil_ne_fait_pas_foi` -- addendum 1 (A4) : un v4 qui porte une ligne `Z` ne
    remplace pas ; `serveur_fait_foi` faux.
12. `test_api_agent_etat` -- R8 et addendum 1 (A6) : `GET /api/command/agent` rend
    `session_id` (`null` quand la session n'existe plus) et `raison`.
Addendum 3 -- quatre gardes, chacune vue par un test qui tombe quand on la retire :
13. `test_ingestion_jamais_deux_fois_etat` -- un reçu déjà `ingere` ou `refuse` ne se relit pas.
14. `test_ingestion_jamais_deux_fois_sha` -- un reçu dont le sha256 a déjà sa ligne
    `debrief_upload` passe `ingere` sur sa session, sans ligne neuve.
15. `test_lecture_apres_reception` -- un `201` planifie la lecture ; un refus ou un doublon, non.
16. `test_erreur_non_fatale` -- une erreur imprévue n'arrête pas la passe ; le démarrage ne lève
    jamais.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import shutil
import sys
import uuid
from collections import defaultdict, namedtuple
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
        ligne = namedtuple("Ligne", [d["name"] for d in descr], rename=True)  # comme une `Row` : rang et attribut
        return _Resultat([ligne(*(getattr(o, d["name"]) for d in descr)) for o in rangs], False)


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


_ATTRIBUTION = ("pilot_deposited", "precision_reliability")


def chiffres(db: FausseBase, session_id, attribution: bool = True) -> dict:
    """Ce que la session donne à lire -- vols, évènements, cimetière, durée --, sans les
    identifiants propres à une base (ids, `seen_in`). `attribution=False` : sans ce qui
    dit le déposant d'un vol (addendum 1, A3)."""
    def vol(f):
        stats = f.stats if attribution else {k: v for k, v in f.stats.items() if k not in _ATTRIBUTION}
        qui = (f.pilote_profile_id, f.identity_state, f.identity_source) if attribution else ()
        return (f.object_id or "", f.acmi_track_id or "", f.aircraft_type, f.coalition, f.pilot_callsign,
                qui, f.t_start, f.t_end, repr(stats))
    vols = sorted(vol(f) for f in db.lignes[DebriefFlight] if f.session_id == session_id)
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
    # Les chiffres sont ceux du `.rrlog` seul ; seule l'attribution au déposant (A3) diffère.
    apres = chiffres(db, session_id, attribution=False)
    assert apres == chiffres(seul, recu.session_id, attribution=False)
    assert apres["evenements"] == attendu["evenements"]
    assert apres["cimetiere"] == attendu["cimetiere"] and apres["duree"] == attendu["duree"]
    assert avant["evenements"] != apres["evenements"]
    # Le `debrief.log` reste attaché et listé.
    assert sorted(u.kind for u in _uploads(db, session_id)) == ["debrief", "rrlog"]


def test_v2_fait_foi(banc) -> None:
    seul = _base()
    recu_seul = lire_rrlog(seul, banc, "rrlog_v2.rrlog.gz")
    attendu = chiffres(seul, recu_seul.session_id, attribution=False)

    db = _base()
    resume = deposer(db, "debrief_v2.log.gz")
    session_id = uuid.UUID(resume["session_id"])
    recu = lire_rrlog(db, banc, "rrlog_v2.rrlog.gz")
    # Le `.rrlog` v2 rejoint la session (M1) et fait foi seul (R1030) : les chiffres sont
    # ceux du `.rrlog` v2 seul ; le `debrief.log` reste attaché et listé.
    assert recu.etat == "ingere" and recu.session_id == session_id
    assert sorted(u.kind for u in _uploads(db, session_id)) == ["debrief", "rrlog"]
    assert chiffres(db, session_id, attribution=False) == attendu
    assert all(len(e.seen_in) == 1 for e in db.lignes[DebriefEvent] if e.session_id == session_id)
    assert asyncio.run(engine._serveur_fait_foi(db, session_id)) is True


def test_debrief_apres_v4_sans_effet(banc) -> None:
    db = _base()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    chiffres_sans = chiffres(db, recu.session_id, attribution=False)
    resume = deposer(db, "debrief_v4.log.gz")
    assert resume["serveur_fait_foi"] is True
    assert resume["session_created"] is False
    assert uuid.UUID(resume["session_id"]) == recu.session_id
    assert len(db.lignes[DebriefSession]) == 1
    # Les chiffres ne bougent pas ; seule l'attribution au déposant s'ajoute (A3).
    assert chiffres(db, recu.session_id, attribution=False) == chiffres_sans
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


def _vies_du_journal(nom: str) -> set[str]:
    import tempfile
    from app.debrief.debriefer import parse_debrief_log
    chemin = Path(tempfile.mkdtemp()) / "debrief.log"
    chemin.write_bytes(_octets(nom))
    return {oid for oid in parse_debrief_log(chemin).under_control_object_ids() if oid not in ("", "0")}


def test_v4_garde_deposant(banc) -> None:
    db = _base()
    resume = deposer(db, "debrief_v4.log.gz")
    session_id = uuid.UUID(resume["session_id"])
    lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    vies = _vies_du_journal("debrief_v4.log.gz")
    vols = [f for f in db.lignes[DebriefFlight] if f.session_id == session_id]
    du_deposant = [f for f in vols if f.object_id in vies]
    assert vies and len(du_deposant) == len(vies)          # chaque unité du journal a son vol
    for f in du_deposant:
        assert (f.pilote_profile_id, f.identity_state, f.identity_source) == (DEPOSANT, "nomme", "under_control")
        assert f.stats["pilot_deposited"] is True and f.stats["precision_reliability"] == "fiable"
    autres = [f for f in vols if f.object_id not in vies]
    assert autres and all(f.pilote_profile_id is None and f.stats["pilot_deposited"] is False for f in autres)
    # Le `.rrlog` seul : personne.
    seul = _base()
    recu = lire_rrlog(seul, banc, "rrlog_v4.rrlog.gz")
    assert all(f.pilote_profile_id is None for f in seul.lignes[DebriefFlight] if f.session_id == recu.session_id)


def test_v4_sommeil_ne_fait_pas_foi(banc) -> None:
    lignes = _octets("rrlog_v4.rrlog.gz").rstrip(b"\n").split(b"\n")
    endormi = b"\n".join(lignes + [b"Z\t2026-11-23T21:20:00Z\t3300.000\tcollecteur:pont muet"]) + b"\n"
    assert rrlog.fait_foi(rrlog.lire(FIXTURES / "rrlog_v4.rrlog.gz")) is True

    seul = _base()
    attendu = chiffres(seul, uuid.UUID(deposer(seul, "debrief_v4.log.gz")["session_id"]))

    db = _base()
    recu = lire_rrlog(db, banc, endormi)
    assert recu.etat == "ingere"
    resume = deposer(db, "debrief_v4.log.gz")
    assert uuid.UUID(resume["session_id"]) == recu.session_id
    assert resume["serveur_fait_foi"] is False
    # Le v4 interrompu reste listé, sans effet : les chiffres sont ceux du `debrief.log`.
    assert sorted(u.kind for u in _uploads(db, recu.session_id)) == ["debrief", "rrlog"]
    assert chiffres(db, recu.session_id) == attendu


def test_api_agent_etat(banc, monkeypatch) -> None:
    from app.command import api as command_api

    monkeypatch.setattr(settings, "ADMIN_IDS", "111")
    db = _base()
    lu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    disparu = lire_rrlog(db, banc, "rrlog_v2.rrlog.gz")
    lignes = _octets("rrlog_v2.rrlog.gz").split(b"\n")
    champs = lignes[0].split(b"\t")
    champs[2] = b"1"
    refuse = lire_rrlog(db, banc, b"\n".join([b"\t".join(champs)] + lignes[1:]))
    attente = recevoir(db, banc, _octets("rrlog_v3.rrlog.gz"))
    # La session du second reçu a été supprimée depuis.
    db.lignes[DebriefSession] = [x for x in db.lignes[DebriefSession] if x.id != disparu.session_id]
    for i, recu in enumerate((lu, disparu, refuse, attente)):
        recu.recu_le = datetime(2026, 11, 30, 20, i, tzinfo=timezone.utc)

    rendu = asyncio.run(command_api.get_agent(user={"id": "111", "name": "Admin", "roles": []}, db=db))
    par_fichier = {r["recu_le"]: r for r in rendu["recus"]}
    etats = [(r["etat"], r["session_id"], r["raison"]) for r in rendu["recus"]]
    assert etats == [
        ("en_attente", None, None),
        ("refuse", None, "version"),
        ("ingere", None, None),                   # A6 : la session n'existe plus
        ("ingere", str(lu.session_id), None),
    ]
    assert len(par_fichier) == 4
    with pytest.raises(Exception):
        asyncio.run(command_api.get_agent(user={"id": "222", "name": "Membre", "roles": []}, db=db))


# --- Addendum 3 : les gardes ----------------------------------------------------------


def test_ingestion_jamais_deux_fois_etat(banc, monkeypatch) -> None:
    db = _base()
    recalculs: list = []

    async def recalcul(db_, sid):
        recalculs.append(sid)
        return {}

    monkeypatch.setattr(engine, "recompute_session", recalcul)
    lu = recevoir(db, banc, _octets("rrlog_v4.rrlog.gz"))
    session_id = uuid.uuid4()
    lu.etat, lu.session_id = "ingere", session_id
    refuse = recevoir(db, banc, _octets("rrlog_v2.rrlog.gz"))
    refuse.etat, refuse.raison = "refuse", "lecture"
    assert asyncio.run(engine.ingest_rrlog(db, lu.id)) == "ingere"
    assert asyncio.run(engine.ingest_rrlog(db, refuse.id)) == "refuse"
    assert db.lignes[DebriefUpload] == [] and db.lignes[DebriefSession] == []
    assert recalculs == []
    assert (lu.etat, lu.session_id) == ("ingere", session_id)
    assert (refuse.etat, refuse.raison, refuse.session_id) == ("refuse", "lecture", None)


def test_ingestion_jamais_deux_fois_sha(banc) -> None:
    db = _base()
    premier = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    # Un second reçu du même fichier (même sha256), encore en attente.
    second = AgentRrlog(
        sha256=premier.sha256, fichier="rr_bis.rrlog", chemin=premier.chemin, taille_gz=premier.taille_gz,
        taille=premier.taille, jeton_id=1, etat="en_attente", format=4,
    )
    db.add(second)
    n_uploads, n_sessions = len(db.lignes[DebriefUpload]), len(db.lignes[DebriefSession])
    assert asyncio.run(engine.ingest_rrlog(db, second.id)) == "ingere"
    assert second.session_id == premier.session_id
    assert (len(db.lignes[DebriefUpload]), len(db.lignes[DebriefSession])) == (n_uploads, n_sessions)


def test_lecture_apres_reception(banc, monkeypatch) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import test_agent_reception as reception
    from starlette.testclient import TestClient

    from app.db import get_db
    from app.main import app

    db = reception.FausseBase()
    planifiees: list[int] = []
    monkeypatch.setattr(agent, "_lancer_la_lecture", lambda: planifiees.append(len(db.recus)))

    async def _db():
        return db

    app.dependency_overrides[get_db] = _db
    try:
        client = TestClient(app, follow_redirects=False)
        jeton = reception.donner_un_jeton(db)
        brut = reception.rrlog()
        corps = gzip.compress(brut)

        def envoyer(cle: str):
            return client.post(reception.CHEMIN, content=corps, headers={
                "Authorization": f"Bearer {cle}", "Content-Type": "application/gzip",
                "X-RR-Fichier": "rr_essai.rrlog", "X-RR-Sha256": reception.sha(brut),
            })

        refus = envoyer("rra_inconnu")
        assert refus.status_code == 401 and planifiees == []
        recu = envoyer(jeton)
        # La réponse à l'agent ne change pas ; la lecture est planifiée, une fois, le reçu créé.
        assert (recu.status_code, recu.json()) == (201, {"statut": "recu"})
        assert planifiees == [1]
        double = envoyer(jeton)
        assert (double.status_code, double.json()) == (200, {"statut": "deja_recu"})
        assert planifiees == [1]
    finally:
        app.dependency_overrides.clear()


def test_erreur_non_fatale(banc, monkeypatch) -> None:
    from app import main

    db = _base()
    recus = [recevoir(db, banc, _octets(nom)) for nom in ("rrlog_v2.rrlog.gz", "rrlog_v3.rrlog.gz", "rrlog_v4.rrlog.gz")]
    vus: list[int] = []

    async def lecture(db_, recu_id):
        vus.append(recu_id)
        if recu_id == recus[1].id:
            raise RuntimeError("erreur imprévue")
        return "ingere"

    monkeypatch.setattr(engine, "ingest_rrlog", lecture)
    fabrique = Fabrique(db)
    assert asyncio.run(agent.lire_les_recus(fabrique)) == (2, 0, 1)
    assert vus == [r.id for r in recus]

    # La passe du démarrage ne lève jamais, et le recalcul des périmées suit.
    async def panne(*args, **kwargs):
        raise RuntimeError("base injoignable")

    recalculs: list = []

    async def recalcul(db_):
        recalculs.append(db_)
        return 0, 0

    monkeypatch.setattr(agent, "lire_les_recus", panne)
    monkeypatch.setattr(main, "AsyncSessionLocal", fabrique)
    monkeypatch.setattr(engine, "recompute_stale_sessions", recalcul)
    asyncio.run(main._startup_recompute_stale_sessions())
    assert recalculs == [db]
