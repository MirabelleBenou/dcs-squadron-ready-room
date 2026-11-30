"""Lot « Supprimer une escadrille en sommeil » (R1007) : `delete_squadron` refuse dans l'ordre (non administrateur,
introuvable, pas en sommeil, membres encore rattachés), puis supprime dans UNE transaction -- le journal, les
appartenances, l'escadrille, le `commit` -- et n'efface l'écusson qu'APRÈS ce `commit`. Des invariants
déterministes, hors ligne : une fausse session asynchrone (ni PostgreSQL, ni réseau) et un dossier temporaire.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import crests
from app.command import api

ADMIN = {"id": "100000000000000001", "name": "Admin"}


class _FausseBase:
    """Note les appels, dans l'ordre ; ne touche à rien. `ecusson` : le fichier dont `commit` relève la présence."""

    def __init__(self, squadron, ouvertes: int = 0, ecusson: Path | None = None) -> None:
        self.squadron = squadron
        self.ouvertes = ouvertes
        self.ecusson = ecusson
        self.appels: list[str] = []
        self.requete = None  # la requête de `execute` (le delete des appartenances)
        self.requete_compte = None  # la requête de `scalar` (le compte des appartenances ouvertes)
        self.kwargs_get: dict = {}
        self.supprime = None  # l'objet reçu par `delete`
        self.ecusson_au_commit = None

    async def get(self, _modele, _ident, **kwargs):
        self.appels.append("get")
        self.kwargs_get = kwargs
        return self.squadron

    async def scalar(self, requete, *_args, **_kwargs):
        self.appels.append("scalar")
        self.requete_compte = requete
        return self.ouvertes

    async def execute(self, requete, *_args, **_kwargs):
        self.appels.append("execute")
        self.requete = requete

    async def delete(self, objet, *_args, **_kwargs):
        self.appels.append("delete")
        self.supprime = objet

    async def commit(self):
        self.appels.append("commit")
        if self.ecusson is not None:
            self.ecusson_au_commit = self.ecusson.exists()


def _sommeil(designation: str = "T-MEMB", statut: str = "sommeil"):
    return SimpleNamespace(id=7, designation=designation, status=statut)


def _journal_espion(monkeypatch, db: _FausseBase) -> None:
    def consigner(_db, _user, action, **kwargs):
        db.appels.append(f"journal:{action}:{kwargs.get('objet')}:{kwargs.get('toujours')}:{'lignes' in kwargs}")
        return True

    monkeypatch.setattr(api.journal, "consigner", consigner)


def _supprimer(db: _FausseBase, squadron_id: int = 7):
    return asyncio.run(api.delete_squadron(squadron_id, ADMIN, db))


def test_non_administrateur_403_rien_d_appele(monkeypatch):
    monkeypatch.setattr(api, "is_admin", lambda _user: False)
    db = _FausseBase(_sommeil())
    with pytest.raises(HTTPException) as e:
        _supprimer(db)
    assert e.value.status_code == 403
    assert e.value.detail == "Réservé à l'administrateur."
    assert db.appels == []


def test_introuvable_404(monkeypatch):
    monkeypatch.setattr(api, "is_admin", lambda _user: True)
    db = _FausseBase(None)
    with pytest.raises(HTTPException) as e:
        _supprimer(db)
    assert e.value.status_code == 404
    assert e.value.detail == "Escadrille introuvable."
    assert db.appels == ["get"]


def test_escadrille_active_409_ni_delete_ni_commit(monkeypatch):
    monkeypatch.setattr(api, "is_admin", lambda _user: True)
    db = _FausseBase(_sommeil(statut="actif"))
    with pytest.raises(HTTPException) as e:
        _supprimer(db)
    assert e.value.status_code == 409
    assert e.value.detail == "Seule une escadrille en sommeil se supprime : endormez-la d'abord."
    assert "delete" not in db.appels and "commit" not in db.appels and "execute" not in db.appels


def test_sommeil_avec_deux_appartenances_ouvertes_409(monkeypatch):
    monkeypatch.setattr(api, "is_admin", lambda _user: True)
    db = _FausseBase(_sommeil(), ouvertes=2)
    with pytest.raises(HTTPException) as e:
        _supprimer(db)
    assert e.value.status_code == 409
    assert e.value.detail == (
        "2 membres sont encore rattachés à T-MEMB : ils la quittent au prochain appel ou à leur prochaine connexion."
    )
    # le compte ne porte que sur les appartenances OUVERTES de CETTE escadrille
    compte = str(db.requete_compte)
    assert "squadron_membership.ended_at IS NULL" in compte
    assert "squadron_membership.squadron_id =" in compte
    assert "delete" not in db.appels and "commit" not in db.appels and "execute" not in db.appels


def test_sommeil_sans_appartenance_ouverte_supprime_puis_efface_l_ecusson(monkeypatch, tmp_path):
    monkeypatch.setattr(api, "is_admin", lambda _user: True)
    monkeypatch.setattr(crests, "_storage_dir", lambda: tmp_path)
    ecusson = tmp_path / "7.png"
    ecusson.write_bytes(b"png")
    squadron = _sommeil()
    db = _FausseBase(squadron, ouvertes=0, ecusson=ecusson)
    _journal_espion(monkeypatch, db)

    rendu = _supprimer(db)

    assert db.appels == [
        "get", "scalar", "journal:squadron.delete:T-MEMB:True:False", "execute", "delete", "commit",
    ]
    assert db.kwargs_get == {"with_for_update": True}  # la ligne est verrouillée : deux suppressions ne se croisent pas
    assert db.supprime is squadron  # c'est l'escadrille rendue par `get` qui est supprimée
    requete = str(db.requete)
    assert requete.startswith("DELETE FROM squadron_membership")
    assert "squadron_membership.squadron_id =" in requete  # jamais un delete sans where
    assert list(db.requete.compile().params.values()) == [7]  # et ce filtre vaut l'identifiant de l'escadrille
    assert db.ecusson_au_commit is True  # encore là au moment du commit
    assert not ecusson.exists()  # effacé après
    assert rendu == {"deleted": True}
