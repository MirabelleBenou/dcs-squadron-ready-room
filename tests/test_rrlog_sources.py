"""Lot « Le bloc Sources quand le journal du serveur DCS fait foi » (`rr-v1.1.0+18`) -- les
sept preuves du cadrage.

Hors ligne : le banc de `tests/test_rrlog_ingestion.py` (sa fausse base, la réception qui range
le gzip sous `<stockage>/_agent/`, ses fixtures anonymisées) s'importe ; sa fausse base apprend
ici les `update` (`agent_rrlog`, `llm_call_log`). Les routes se jouent par leurs fonctions, comme
`test_api_agent_etat` ; pour `GET /sessions/{id}`, les lectures groupées qui ne sont pas l'objet
de ces preuves (vols significatifs, écussons, noms, marque « À vérifier », droit d'édition) sont
remplacées, et `rrlog.fait_foi` lève : la lecture d'une session ne lit que la colonne.

1. `test_serveur_fait_foi_servi` -- `.rrlog` sans `Z` : vrai ; `debrief.log` seuls : faux ;
   `.rrlog` avec une ligne `Z` à côté d'un `debrief.log` : faux.
2. `test_deplacer_rrlog_refuse` -- `deplacer` sur le dépôt `rrlog`, vers une autre session puis
   vers une mission neuve : 409, rien ne bouge, aucune session créée, rien au journal du Centre.
3. `test_fusion_emporte_le_rrlog` -- le `.rrlog` de la source passe à la gardée sans bouger sur
   disque ; `agent_rrlog` suit ; la gardée sert `serveur_fait_foi` vrai.
4. `test_fusion_deux_rrlog_refusee` -- deux sessions qui ont chacune un `.rrlog` : 409, rien ne bouge.
5. `test_suppression_session_rrlog` -- le gzip reste sous `_agent/`, `agent_rrlog.session_id` nul,
   le bloc « Serveur DCS » du Centre sert `session_id` nul.
6. `test_suppression_apres_fusion` -- fusion, puis suppression de la gardée : idem.
7. `test_libelle_rrlog` -- « Journal du serveur DCS », les deux autres libellés inchangés.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.sql.dml import Delete, Update

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.command import api as command_api
from app.config import settings
from app.db import Base
from app.debrief import api as dapi
from app.debrief import rattachement, rrlog
from app.debrief.schemas import DeplacerPayload, FusionnerPayload
from app.debrief_models import DebriefSession, DebriefUpload
from app.models import AgentRrlog, CommandJournal
from test_rrlog_ingestion import (  # noqa: F401 -- `banc` est une fixture pytest
    FausseBase,
    _base,
    _octets,
    _garde,
    _Resultat,
    _valeur,
    banc,
    deposer,
    lire_rrlog,
)

ADMIN = {"id": "900", "name": "Admin", "roles": []}


# --- La fausse base, les `update` en plus ---------------------------------------------


def _modele(table):
    """Le modèle d'une table, par son nom (`delete(Modele)` porte une table annotée)."""
    return next(m.class_ for m in Base.registry.mappers if m.local_table.name == table.name)


class _BaseLot(FausseBase):
    """La fausse base du banc, plus les `update … where … values(…)` et les `delete(Modele)` des
    routes (`_supprimer_session`)."""

    async def execute(self, stmt, *args):
        if isinstance(stmt, Update):
            modele = _modele(stmt.table)
            valeurs = {getattr(k, "key", k): _valeur(v) for k, v in stmt._values.items()}
            for objet in self.lignes[modele]:
                if _garde(objet, stmt._where_criteria):
                    for cle, valeur in valeurs.items():
                        setattr(objet, cle, valeur)
            return _Resultat([], False)
        if isinstance(stmt, Delete):
            modele = _modele(stmt.table)
            self.lignes[modele] = [o for o in self.lignes[modele] if not _garde(o, stmt._where_criteria)]
            return _Resultat([], False)
        return await super().execute(stmt, *args)


def _base_lot() -> _BaseLot:
    db = _BaseLot()
    for lignes in _base().lignes.values():
        for objet in lignes:
            db.add(objet)
    return db


@pytest.fixture
def admin(banc, monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    return banc


def _endormi() -> bytes:
    """Le `.rrlog` v4 avec une ligne `Z` : il ne fait pas foi."""
    lignes = _octets("rrlog_v4.rrlog.gz").rstrip(b"\n").split(b"\n")
    return b"\n".join(lignes + [b"Z\t2026-11-23T21:20:00Z\t3300.000\tcollecteur:pont muet"]) + b"\n"


def _lire_session(db, session_id, monkeypatch) -> dict:
    """`GET /sessions/{id}` ; `rrlog.fait_foi` lève pendant la lecture."""
    async def _vide(*args, **kwargs):
        return set()

    async def _dict(*args, **kwargs):
        return {}

    async def _non(*args, **kwargs):
        return False

    def _jamais(*args, **kwargs):
        raise AssertionError("rrlog.fait_foi appelé à la lecture d'une session")

    with monkeypatch.context() as m:
        m.setattr(dapi, "_significant_object_ids", _vide)
        m.setattr(dapi, "_sessions_a_verifier", _vide)
        m.setattr(dapi, "_crest_refs_bulk", _dict)
        m.setattr(dapi, "_noms_membres_bulk", _dict)
        m.setattr(dapi, "can_edit_session", _non)
        m.setattr(rrlog, "fait_foi", _jamais)
        return asyncio.run(dapi.get_session(session_id=session_id, user=ADMIN, db=db))


def _depot_rrlog(db, session_id) -> DebriefUpload:
    return next(u for u in db.lignes[DebriefUpload] if u.session_id == session_id and u.kind == "rrlog")


def _etat(db) -> tuple:
    """Sessions, dépôts, reçus et journal du Centre, tels quels."""
    return (
        sorted(str(s.id) for s in db.lignes[DebriefSession]),
        sorted((str(u.id), str(u.session_id), u.raw_stored_path, u.rattachement) for u in db.lignes[DebriefUpload]),
        sorted((r.id, str(r.session_id)) for r in db.lignes[AgentRrlog]),
        len(db.lignes[CommandJournal]),
    )


def _refus(coro) -> HTTPException:
    with pytest.raises(HTTPException) as err:
        asyncio.run(coro)
    return err.value


def _fusion_rrlog_vers_gardee(db, stockage):
    """Une gardée sans `.rrlog` (un `debrief.log` d'une autre soirée), une source tirée du `.rrlog`
    v4 ; la fusion. Rend `(gardee, source, reçu, dépôt, chemin du gzip)`."""
    gardee = uuid.UUID(deposer(db, "debrief_v2.log.gz")["session_id"])
    recu = lire_rrlog(db, stockage, "rrlog_v4.rrlog.gz")
    source = recu.session_id
    assert source != gardee
    depot = _depot_rrlog(db, source)
    chemin = depot.raw_stored_path
    asyncio.run(dapi.fusionner_sessions(
        session_id=gardee, body=FusionnerPayload(source_id=source), user=ADMIN, db=db,
    ))
    return gardee, source, recu, depot, chemin


# --- Les preuves ------------------------------------------------------------------------


def test_serveur_fait_foi_servi(banc, monkeypatch) -> None:
    db = _base_lot()
    recu = lire_rrlog(db, banc, "rrlog_v4.rrlog.gz")
    assert _lire_session(db, recu.session_id, monkeypatch)["serveur_fait_foi"] is True

    seuls = _base_lot()
    sid = uuid.UUID(deposer(seuls, "debrief_v4.log.gz")["session_id"])
    assert _lire_session(seuls, sid, monkeypatch)["serveur_fait_foi"] is False

    endormi = _base_lot()
    recu_z = lire_rrlog(endormi, banc, _endormi())
    assert uuid.UUID(deposer(endormi, "debrief_v4.log.gz")["session_id"]) == recu_z.session_id
    assert sorted(u.kind for u in endormi.lignes[DebriefUpload]) == ["debrief", "rrlog"]
    assert _lire_session(endormi, recu_z.session_id, monkeypatch)["serveur_fait_foi"] is False


def test_deplacer_rrlog_refuse(admin) -> None:
    db = _base_lot()
    autre = uuid.UUID(deposer(db, "debrief_v2.log.gz")["session_id"])
    recu = lire_rrlog(db, admin, "rrlog_v4.rrlog.gz")
    depot = _depot_rrlog(db, recu.session_id)
    chemin = depot.raw_stored_path
    avant = _etat(db)
    for cible in (autre, None):
        err = _refus(dapi.deplacer_fichier(
            upload_id=depot.id, body=DeplacerPayload(session_id=cible), user=ADMIN, db=db,
        ))
        assert (err.status_code, err.detail) == (409, "Le journal du serveur DCS ne se déplace pas.")
        assert _etat(db) == avant
    assert (depot.session_id, depot.raw_stored_path) == (recu.session_id, chemin)
    assert recu.session_id == depot.session_id
    assert Path(chemin).is_file() and Path(chemin).parent == admin / "_agent"
    assert db.lignes[CommandJournal] == []


def test_fusion_emporte_le_rrlog(admin, monkeypatch) -> None:
    db = _base_lot()
    gardee, source, recu, depot, chemin = _fusion_rrlog_vers_gardee(db, admin)
    assert depot.session_id == gardee
    assert depot.raw_stored_path == chemin
    assert Path(chemin).is_file() and Path(chemin).parent == admin / "_agent"
    assert recu.session_id == gardee
    assert all(s.id != source for s in db.lignes[DebriefSession])
    assert sorted(u.kind for u in db.lignes[DebriefUpload] if u.session_id == gardee) == ["debrief", "rrlog"]
    assert _lire_session(db, gardee, monkeypatch)["serveur_fait_foi"] is True


def test_fusion_deux_rrlog_refusee(admin) -> None:
    db = _base_lot()
    un = lire_rrlog(db, admin, "rrlog_v4.rrlog.gz")
    deux = lire_rrlog(db, admin, "rrlog_v2.rrlog.gz")
    assert un.session_id != deux.session_id
    avant = _etat(db)
    err = _refus(dapi.fusionner_sessions(
        session_id=un.session_id, body=FusionnerPayload(source_id=deux.session_id), user=ADMIN, db=db,
    ))
    assert (err.status_code, err.detail) == (
        409, "Ces deux missions ont chacune un journal du serveur DCS : elles ne se fusionnent pas.",
    )
    assert _etat(db) == avant
    for recu in (un, deux):
        depot = _depot_rrlog(db, recu.session_id)
        assert Path(depot.raw_stored_path).is_file()


def test_suppression_session_rrlog(admin) -> None:
    db = _base_lot()
    recu = lire_rrlog(db, admin, "rrlog_v4.rrlog.gz")
    sid = recu.session_id
    gz = admin / recu.chemin
    assert asyncio.run(dapi.delete_session(session_id=sid, user=ADMIN, db=db))["deleted"] is True
    assert gz.is_file()
    assert recu.session_id is None
    assert all(s.id != sid for s in db.lignes[DebriefSession])
    rendu = asyncio.run(command_api.get_agent(user=ADMIN, db=db))
    assert [(r["fichier"], r["etat"], r["session_id"]) for r in rendu["recus"]] == [(recu.fichier, "ingere", None)]


def test_suppression_apres_fusion(admin) -> None:
    db = _base_lot()
    gardee, _source, recu, _depot, chemin = _fusion_rrlog_vers_gardee(db, admin)
    assert asyncio.run(dapi.delete_session(session_id=gardee, user=ADMIN, db=db))["deleted"] is True
    assert Path(chemin).is_file() and (admin / recu.chemin).is_file()
    assert recu.session_id is None
    assert db.lignes[DebriefSession] == []


def test_libelle_rrlog() -> None:
    assert rattachement.libelle_fichier("rrlog", None) == "Journal du serveur DCS"
    assert rattachement.libelle_fichier("debrief", None) == "Débrief — —"
    assert rattachement.libelle_fichier("acmi", "X") == "ACMI — X"
