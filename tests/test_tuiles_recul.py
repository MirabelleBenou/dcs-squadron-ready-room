"""Lot « rr-tuiles-olympus-recul » -- un serveur de tuiles en panne ne se fait
plus attendre : recul d'Olympus après trois échecs de suite, une seule
éclaireuse, un client par source, revalidation derrière la réponse, session de
base rendue avant la tuile.

Dix tests, un par règle du cadrage. Aucun accès réseau, ni base : Olympus et le
service partagé sont deux `httpx.MockTransport`, chacun sur son client, qui
comptent leurs appels ; l'horloge des reculs (`tuiles_dcs._horloge`) est un
instant que le test avance.
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest
from fastapi import Response

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : il
# fausserait la ligne de `pytest`. On n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from app import tuiles_dcs
from app.auth import get_current_user_optional
from app.config import settings
from app.db import get_db
from app.main import app

_MEMBRE = lambda: {"id": "1", "name": "Test", "roles": [], "lang": "fr"}  # noqa: E731
_PERSONNE = lambda: None  # noqa: E731

_PNG = b"\x89PNG\r\n\x1a\n"
_ANCIENNE = _PNG + b"ancienne"
_NEUVE = _PNG + b"neuve"
_CLE = "alt-GermanyCW"
_PARTAGE = "https://tuiles.example.org/tuiles"
_JOUR_S = 24 * 3600


class _Service:
    """Un service simulé : compte ses appels et répond ce qu'on lui a posé
    (`reponse` : une `httpx.Response`, une exception à lever, ou une fonction de
    la requête). Il n'accepte que les requêtes de son hôte."""

    def __init__(self, hote: str):
        self.hote = hote
        self.reponse = AssertionError(f"appel imprévu à {hote}")
        self.appels: list[httpx.Request] = []

    def __call__(self, requete: httpx.Request):
        assert requete.url.host == self.hote, "requête passée par le mauvais client"
        self.appels.append(requete)
        if isinstance(self.reponse, Exception):
            raise self.reponse
        if callable(self.reponse):
            return self.reponse(requete)
        return self.reponse


class _Monde:
    def __init__(self):
        self.olympus = _Service("maps.example.org")
        self.partage = _Service("tuiles.example.org")
        self.instant = 1000.0

    def avancer(self, secondes: float) -> None:
        self.instant += secondes


def _vider() -> None:
    for table in (
        tuiles_dcs.ABSENTES,
        tuiles_dcs.ESSAIS,
        tuiles_dcs.ABSENTES_PARTAGEES,
        tuiles_dcs.ESSAIS_PARTAGEES,
    ):
        table.clear()


@pytest.fixture(autouse=True)
def monde(tmp_path, monkeypatch):
    """Dossiers temporaires, tables vidées, reculs éteints, horloge à la main, le
    service partagé éteint (un test l'allume)."""
    disque = tmp_path / "tiles"
    gardees = tmp_path / "tiles-cache"
    disque.mkdir()
    gardees.mkdir()
    monkeypatch.setattr(settings, "TILES_DIR", str(disque))
    monkeypatch.setattr(settings, "TILES_CACHE_DIR", str(gardees))
    monkeypatch.setattr(settings, "TILES_SHARED", "")
    monkeypatch.setattr(settings, "TILES_UPSTREAM", "https://maps.example.org/maps")
    _vider()
    monkeypatch.setattr(tuiles_dcs, "_AVERTI", False)
    monkeypatch.setattr(tuiles_dcs, "_ECHECS_OLYMPUS", 0)
    monkeypatch.setattr(tuiles_dcs, "_RECUL_OLYMPUS_JUSQUA", 0.0)
    monkeypatch.setattr(tuiles_dcs, "_RECUL_JUSQUA", 0.0)
    monkeypatch.setattr(tuiles_dcs, "_octets_libres", lambda _d: 10 * 1024**3)
    m = _Monde()
    monkeypatch.setattr(tuiles_dcs, "_horloge", lambda: m.instant)
    for nom, service in (("_CLIENT", m.olympus), ("_CLIENT_PARTAGE", m.partage)):
        monkeypatch.setattr(
            tuiles_dcs, nom, httpx.AsyncClient(transport=httpx.MockTransport(service))
        )
    yield m
    app.dependency_overrides.clear()
    _vider()


def _client(membre=True) -> TestClient:
    app.dependency_overrides[get_current_user_optional] = _MEMBRE if membre else _PERSONNE
    return TestClient(app, follow_redirects=False)


def _url(y: int) -> str:
    return f"/outils/tuiles/dcs/{_CLE}/10/526/{y}.png"


async def _servir(y: int) -> Response:
    return await tuiles_dcs.servir(_CLE, "10", "526", str(y))


def _clef(y: int) -> tuple[str, int, int, int]:
    return (_CLE, 10, 526, y)


def _poser_ancienne(y: int, partagee: bool = False) -> Path:
    """Une tuile gardée, vieille de 31 jours."""
    racine = Path(settings.TILES_CACHE_DIR)
    if partagee:
        racine = racine / "partagees"
    fichier = racine / _CLE / "10" / "526" / f"{y}.png"
    fichier.parent.mkdir(parents=True, exist_ok=True)
    fichier.write_bytes(_ANCIENNE)
    date = time.time() - 31 * _JOUR_S
    os.utime(fichier, (date, date))
    return fichier


def _trois_echecs(monde: _Monde, client: TestClient) -> None:
    monde.olympus.reponse = httpx.Response(500)
    for y in (1, 2, 3):
        assert client.get(_url(y)).status_code == 502
    assert len(monde.olympus.appels) == 3


def test_trois_echecs_puis_plus_aucune_demande(monde):
    client = _client()
    _trois_echecs(monde, client)
    for y in (3, 4, 5):
        r = client.get(_url(y))
        assert r.status_code == 502
        assert r.headers["cache-control"] == "no-store"
        assert "x-tuile" not in r.headers
    assert len(monde.olympus.appels) == 3
    assert tuiles_dcs.ABSENTES == {}
    assert tuiles_dcs._olympus_en_recul()


def test_une_reponse_entre_deux_echecs_remet_a_zero(monde):
    client = _client()
    reponses = (
        httpx.Response(200, content=_NEUVE),
        httpx.Response(404),
        httpx.Response(304),
    )
    for rang, reponse in enumerate(reponses):
        base = 10 * (rang + 1)
        monde.olympus.reponse = httpx.Response(500)
        client.get(_url(base))
        client.get(_url(base + 1))
        assert tuiles_dcs._ECHECS_OLYMPUS == 2
        monde.olympus.reponse = reponse
        if reponse.status_code == 304:  # seule une tuile gardée ancienne la demande
            _poser_ancienne(base + 2)
        client.get(_url(base + 2))
        assert tuiles_dcs._ECHECS_OLYMPUS == 0, reponse.status_code
        monde.olympus.reponse = httpx.Response(500)
        avant = len(monde.olympus.appels)
        client.get(_url(base + 3))
        client.get(_url(base + 4))
        assert len(monde.olympus.appels) == avant + 2, reponse.status_code
        assert not tuiles_dcs._olympus_en_recul(), reponse.status_code
        monde.olympus.reponse = httpx.Response(404)
        client.get(_url(base + 5))  # remet le compte à zéro pour le cas suivant


def test_apres_300_s_une_seule_eclaireuse(monde):
    client = _client()
    _trois_echecs(monde, client)
    monde.avancer(299)
    assert client.get(_url(4)).status_code == 502
    assert len(monde.olympus.appels) == 3
    monde.avancer(2)

    async def lente(requete):
        await asyncio.sleep(0.05)
        return httpx.Response(500)

    monde.olympus.reponse = lente

    async def deux():
        return await asyncio.gather(_servir(5), _servir(6))

    assert [r.status_code for r in asyncio.run(deux())] == [502, 502]
    assert len(monde.olympus.appels) == 4
    # Son échec laisse le recul.
    monde.avancer(299)
    assert client.get(_url(7)).status_code == 502
    assert len(monde.olympus.appels) == 4


def test_l_eclaireuse_qui_reussit_rouvre(monde):
    client = _client()
    _trois_echecs(monde, client)
    monde.avancer(301)
    monde.olympus.reponse = httpx.Response(200, content=_NEUVE)
    assert client.get(_url(4)).headers["x-tuile"] == "olympus"
    assert client.get(_url(5)).headers["x-tuile"] == "olympus"
    assert len(monde.olympus.appels) == 5
    assert tuiles_dcs._ECHECS_OLYMPUS == 0
    assert not tuiles_dcs._olympus_en_recul()


def test_tuile_ancienne_en_recul_ni_demande_ni_essai(monde, monkeypatch):
    _trois_echecs(monde, _client())
    _poser_ancienne(20)
    r = asyncio.run(_servir(20))
    assert r.body == _ANCIENNE and r.headers["x-tuile"] == "cache"
    assert r.background is None
    assert tuiles_dcs.ESSAIS == {}
    assert len(monde.olympus.appels) == 3
    # Le recul arrive entre la réponse et la tâche : rien n'est demandé, l'essai s'efface.
    monde.avancer(301)
    monkeypatch.setattr(tuiles_dcs, "_ECHECS_OLYMPUS", 0)
    r = asyncio.run(_servir(20))
    assert _clef(20) in tuiles_dcs.ESSAIS
    tuiles_dcs._RECUL_OLYMPUS_JUSQUA = monde.instant + 300
    asyncio.run(r.background())
    assert tuiles_dcs.ESSAIS == {}
    assert len(monde.olympus.appels) == 3
    # De même pour le service partagé.
    monkeypatch.setattr(settings, "TILES_SHARED", _PARTAGE)
    _poser_ancienne(21, partagee=True)
    tache = asyncio.run(_servir(21)).background
    tuiles_dcs._reculer(100)
    asyncio.run(tache())
    assert tuiles_dcs.ESSAIS_PARTAGEES == {}
    r = asyncio.run(_servir(21))
    assert r.body == _ANCIENNE and r.headers["x-tuile"] == "cache-partagee"
    assert r.background is None
    assert tuiles_dcs.ESSAIS_PARTAGEES == {}
    assert monde.partage.appels == []


def test_l_ancienne_est_rendue_avant_toute_demande(monde, monkeypatch):
    async def jouer(y, service, origine, essais, fichier):
        r = await _servir(y)
        assert r.body == _ANCIENNE and r.headers["x-tuile"] == origine
        assert service.appels == []
        assert _clef(y) in essais
        await r.background()
        assert len(service.appels) == 1
        assert fichier.read_bytes() == _NEUVE
        assert essais == {}

    monde.olympus.reponse = httpx.Response(200, content=_NEUVE)
    asyncio.run(jouer(30, monde.olympus, "cache", tuiles_dcs.ESSAIS, _poser_ancienne(30)))
    monkeypatch.setattr(settings, "TILES_SHARED", _PARTAGE)
    monde.partage.reponse = httpx.Response(200, content=_NEUVE)
    asyncio.run(
        jouer(31, monde.partage, "cache-partagee", tuiles_dcs.ESSAIS_PARTAGEES,
              _poser_ancienne(31, partagee=True))
    )


def test_deux_demandes_une_seule_revalidation(monde, monkeypatch):
    async def jouer(y, service):
        reponses = await asyncio.gather(_servir(y), _servir(y))
        assert [r.body for r in reponses] == [_ANCIENNE, _ANCIENNE]
        taches = [r.background for r in reponses if r.background is not None]
        assert len(taches) == 1
        await taches[0]()
        assert len(service.appels) == 1

    # Une erreur : l'essai reste noté.
    monde.olympus.reponse = httpx.Response(500)
    _poser_ancienne(40)
    asyncio.run(jouer(40, monde.olympus))
    assert _clef(40) in tuiles_dcs.ESSAIS
    monkeypatch.setattr(settings, "TILES_SHARED", _PARTAGE)
    monde.partage.reponse = httpx.Response(500)
    _poser_ancienne(41, partagee=True)
    asyncio.run(jouer(41, monde.partage))
    assert _clef(41) in tuiles_dcs.ESSAIS_PARTAGEES


def test_client_occupe_ni_recul_ni_echec(monde, monkeypatch):
    client = _client()
    # Le service partagé occupé : la suite de l'ordre répond, sans recul.
    monkeypatch.setattr(settings, "TILES_SHARED", _PARTAGE)
    monde.partage.reponse = httpx.PoolTimeout("aucune connexion libre")
    monde.olympus.reponse = httpx.Response(200, content=_NEUVE)
    for y in (50, 51):
        assert client.get(_url(y)).headers["x-tuile"] == "olympus"
    assert len(monde.partage.appels) == 2
    assert not tuiles_dcs._en_recul()
    _poser_ancienne(52, partagee=True)
    assert client.get(_url(52)).headers["x-tuile"] == "cache-partagee"
    assert len(monde.partage.appels) == 3
    assert tuiles_dcs.ESSAIS_PARTAGEES == {}
    assert not tuiles_dcs._en_recul()
    # Olympus occupé : `502`, aucun échec compté.
    monkeypatch.setattr(settings, "TILES_SHARED", "")
    monde.olympus.reponse = httpx.PoolTimeout("aucune connexion libre")
    for y in (53, 54, 55, 56):
        assert client.get(_url(y)).status_code == 502
    assert len(monde.olympus.appels) == 6
    assert tuiles_dcs._ECHECS_OLYMPUS == 0
    assert not tuiles_dcs._olympus_en_recul()
    _poser_ancienne(57)
    assert client.get(_url(57)).headers["x-tuile"] == "cache"
    assert len(monde.olympus.appels) == 7
    assert tuiles_dcs.ESSAIS == {}


def test_un_client_par_source(monkeypatch):
    monkeypatch.setattr(tuiles_dcs, "_CLIENT", None)
    monkeypatch.setattr(tuiles_dcs, "_CLIENT_PARTAGE", None)
    olympus, partage = tuiles_dcs._client(), tuiles_dcs._client_partage()
    assert olympus is not partage
    assert tuiles_dcs._client() is olympus
    assert tuiles_dcs._client_partage() is partage
    for client in (olympus, partage):
        assert client.timeout == httpx.Timeout(8.0, connect=3.0, pool=3.0)
        assert client.follow_redirects is False
        asyncio.run(client.aclose())


def test_la_route_ferme_la_session_avant_de_servir(monkeypatch):
    journal: list[str] = []

    class _Session:
        async def close(self):
            journal.append("close")

    async def _db():
        yield _Session()

    async def _faux_servir(cle, z, x, y):
        journal.append("servir")
        return Response(status_code=204)

    monkeypatch.setattr(tuiles_dcs, "servir", _faux_servir)
    app.dependency_overrides[get_db] = _db
    assert _client().get(_url(1)).status_code == 204
    assert journal == ["close", "servir"]
    assert _client(membre=False).get(_url(1)).status_code == 401
    assert journal == ["close", "servir"]
