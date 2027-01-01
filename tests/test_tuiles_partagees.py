"""Lot « rr-tuiles-adresse-publique » -- le service de tuiles partagé (`TILES_SHARED`) est lu en
premier par le miroir `/outils/tuiles/dcs/{cle}/{z}/{x}/{y}.png`, et son adresse est un réglage.

Neuf tests, un par règle du cadrage (plus celui de l'imagerie réelle, lot « rr-carte-deux-satellites »). Même patron que `tests/test_tuiles_dcs.py` : le `TestClient`
de FastAPI sur `app.main.app`, la garde remplacée par `dependency_overrides` (vidé après chaque
test), `TILES_DIR` et `TILES_CACHE_DIR` sur des `tmp_path`. Le service partagé et Olympus sont
deux services simulés derrière un seul `httpx.MockTransport` (aiguillé par l'hôte) qui comptent
leurs appels : aucun accès réseau, ni base. L'horloge du recul (`tuiles_dcs._horloge`) est
remplacée par un instant que le test avance.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import stat
import sys
import time
import warnings
from email.utils import formatdate
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import itsdangerous
import pytest

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : il
# fausserait la ligne de `pytest`. On n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from app import api, defense, main, reglages, tuiles_dcs
from app.auth import get_current_user, get_current_user_optional
from app.config import Settings, settings
from app.db import get_db
from app.main import app

_MEMBRE = lambda: {"id": "1", "name": "Test", "roles": [], "lang": "fr"}  # noqa: E731
_ADMIN = lambda: {"id": "1", "name": "Admin", "roles": [], "lang": "fr"}  # noqa: E731

_PNG = b"\x89PNG\r\n\x1a\n"
_CHEMIN = "alt-GermanyCW/10/526/335.png"
_URL = f"/outils/tuiles/dcs/{_CHEMIN}"
_URL_2 = "/outils/tuiles/dcs/alt-GermanyCW/10/526/336.png"
_URL_3 = "/outils/tuiles/dcs/alt-GermanyCW/10/526/337.png"
_PARTAGE = "https://tuiles.example.org/tuiles"
_HOTE_PARTAGE = "tuiles.example.org"
_DIX_GIO = 10 * 1024**3
_JOUR_S = 24 * 3600
# L'adresse du service de l'auteur, la chaîne exacte que `tests/test_sans_escadre.py` permet.
_ADRESSE_AUTEUR = "https://dcs-tools-4thveaw.tail777510.ts.net/tuiles"


class _Service:
    """Un service simulé : compte ses appels et répond ce qu'on lui a posé (`reponse` : une
    `httpx.Response`, une exception à lever, ou une fonction de la requête)."""

    def __init__(self, nom: str):
        self.nom = nom
        self.reponse = AssertionError(f"appel imprévu à {nom}")
        self.appels: list[httpx.Request] = []

    def __call__(self, requete: httpx.Request) -> httpx.Response:
        self.appels.append(requete)
        reponse = self.reponse
        if isinstance(reponse, Exception):
            raise reponse
        if callable(reponse):
            return reponse(requete)
        return reponse


class _Monde:
    """Le service partagé, Olympus et l'horloge du recul."""

    def __init__(self):
        self.partage = _Service("le service partagé")
        self.olympus = _Service("Olympus")
        self.instant = 1000.0

    def aiguiller(self, requete: httpx.Request) -> httpx.Response:
        service = self.partage if requete.url.host == _HOTE_PARTAGE else self.olympus
        return service(requete)

    def avancer(self, secondes: float) -> None:
        self.instant += secondes


@pytest.fixture(autouse=True)
def monde(tmp_path, monkeypatch):
    """Le service partagé réglé sur une adresse d'essai, `TILES_DIR` et `TILES_CACHE_DIR` sur des
    dossiers temporaires, les tables vidées, le recul éteint, l'horloge à la main, 10 Gio libres,
    les deux services hors réseau (tout appel imprévu fait échouer, et se compte)."""
    disque = tmp_path / "tiles"
    gardees = tmp_path / "tiles-cache"
    disque.mkdir()
    gardees.mkdir()
    monkeypatch.setattr(settings, "TILES_DIR", str(disque))
    monkeypatch.setattr(settings, "TILES_CACHE_DIR", str(gardees))
    monkeypatch.setattr(settings, "TILES_SHARED", _PARTAGE)
    monkeypatch.setattr(settings, "TILES_UPSTREAM", "https://maps.example.org/maps")
    for table in (tuiles_dcs.ABSENTES, tuiles_dcs.ESSAIS, tuiles_dcs.ABSENTES_PARTAGEES, tuiles_dcs.ESSAIS_PARTAGEES):
        table.clear()
    monkeypatch.setattr(tuiles_dcs, "_AVERTI", False)
    monkeypatch.setattr(tuiles_dcs, "_ECHECS_OLYMPUS", 0)
    monkeypatch.setattr(tuiles_dcs, "_RECUL_OLYMPUS_JUSQUA", 0.0)
    monkeypatch.setattr(tuiles_dcs, "_RECUL_JUSQUA", 0.0)
    monkeypatch.setattr(tuiles_dcs, "_octets_libres", lambda _d: _DIX_GIO)
    m = _Monde()
    monkeypatch.setattr(tuiles_dcs, "_horloge", lambda: m.instant)
    for nom in ("_CLIENT", "_CLIENT_PARTAGE"):
        monkeypatch.setattr(
            tuiles_dcs, nom, httpx.AsyncClient(transport=httpx.MockTransport(m.aiguiller))
        )
    yield m
    app.dependency_overrides.clear()
    for table in (tuiles_dcs.ABSENTES, tuiles_dcs.ESSAIS, tuiles_dcs.ABSENTES_PARTAGEES, tuiles_dcs.ESSAIS_PARTAGEES):
        table.clear()


def _client() -> TestClient:
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    return TestClient(app, follow_redirects=False)


def _poser(racine: str, octets: bytes, jours: float = 0, chemin: str = _CHEMIN) -> tuple[Path, float]:
    """Pose une tuile sous `racine`, datée d'il y a `jours` jours. Rend le fichier et sa date."""
    fichier = Path(racine) / chemin
    fichier.parent.mkdir(parents=True, exist_ok=True)
    fichier.write_bytes(octets)
    date = time.time() - jours * _JOUR_S
    os.utime(fichier, (date, date))
    return fichier, date


def _gardee_partagee(chemin: str = _CHEMIN) -> Path:
    return Path(settings.TILES_CACHE_DIR) / "partagees" / chemin


def _png(texte: str) -> bytes:
    return _PNG + texte.encode()


def test_partagee_d_abord(monde):
    # La même tuile est sur le disque : le service partagé passe avant.
    _poser(settings.TILES_DIR, _png("disque"))
    monde.partage.reponse = httpx.Response(200, content=_png("partagee"))
    client = _client()
    r = client.get(_URL)
    assert r.status_code == 200
    assert r.content == _png("partagee")
    assert r.headers["x-tuile"] == "partagee"
    assert len(monde.partage.appels) == 1
    assert str(monde.partage.appels[0].url) == f"{_PARTAGE}/{_CHEMIN}"
    assert monde.olympus.appels == []
    gardee = _gardee_partagee()
    assert gardee.read_bytes() == _png("partagee")
    assert stat.S_IMODE(gardee.stat().st_mode) == 0o644
    assert not (Path(settings.TILES_CACHE_DIR) / "alt-GermanyCW").exists()  # ni sous l'arbre d'Olympus
    assert [p.name for p in gardee.parent.iterdir()] == ["335.png"]  # aucun temporaire ne reste
    # Un second appel : la tuile gardée, aucune requête.
    r = client.get(_URL)
    assert r.headers["x-tuile"] == "cache-partagee"
    assert r.content == _png("partagee")
    assert len(monde.partage.appels) == 1
    assert monde.olympus.appels == []


def test_partagee_absente(monde):
    monde.partage.reponse = httpx.Response(404)
    client = _client()
    # La tuile est sur le disque : le `404` du service partagé mène à `TILES_DIR`.
    _poser(settings.TILES_DIR, _png("disque"))
    r = client.get(_URL)
    assert r.headers["x-tuile"] == "disque"
    assert r.content == _png("disque")
    assert monde.olympus.appels == []
    assert len(monde.partage.appels) == 1
    # Elle n'y est pas : Olympus.
    monde.olympus.reponse = httpx.Response(200, content=_png("olympus"))
    r = client.get(_URL_2)
    assert r.headers["x-tuile"] == "olympus"
    assert len(monde.partage.appels) == 2 and len(monde.olympus.appels) == 1
    # Dans les 24 h, le service partagé n'est plus demandé pour ces deux tuiles.
    monde.avancer(_JOUR_S - 1)
    client.get(_URL)
    client.get(_URL_2)
    assert len(monde.partage.appels) == 2
    # Passé le délai, il est redemandé.
    monde.avancer(2)
    client.get(_URL)
    assert len(monde.partage.appels) == 3
    # Aucune tuile partagée n'a été gardée.
    assert not (Path(settings.TILES_CACHE_DIR) / "partagees").exists()


def test_partagee_limite(monde):
    monde.olympus.reponse = lambda requete: httpx.Response(200, content=_png("olympus"))
    client = _client()
    cas = (({"Retry-After": "30"}, 30), ({}, 60), ({"Retry-After": "9999"}, 600), ({"Retry-After": "demain"}, 60))
    tuiles = [f"/outils/tuiles/dcs/alt-GermanyCW/10/526/{n}.png" for n in range(400, 400 + 4 * 3)]
    for rang, (entetes, duree) in enumerate(cas):
        premiere, deuxieme, troisieme = tuiles[3 * rang: 3 * rang + 3]
        avant = len(monde.partage.appels)
        monde.partage.reponse = httpx.Response(429, headers=entetes)
        r = client.get(premiere)
        assert r.status_code == 200 and r.headers["x-tuile"] == "olympus", entetes
        assert len(monde.partage.appels) == avant + 1, entetes
        # Pendant le recul : aucune requête au service partagé, Olympus sert.
        monde.avancer(duree - 1)
        r = client.get(deuxieme)
        assert r.headers["x-tuile"] == "olympus", entetes
        assert len(monde.partage.appels) == avant + 1, entetes
        # Après : il est redemandé.
        monde.avancer(2)
        monde.partage.reponse = httpx.Response(200, content=_png("partagee"))
        r = client.get(troisieme)
        assert r.headers["x-tuile"] == "partagee", entetes
        assert len(monde.partage.appels) == avant + 2, entetes
    # Le recul ne raccourcit jamais : un `429` à 600 s, puis un échec réseau pendant le recul
    # (un recul de 60 s demandé) ne le ramène pas à 60 s.
    monde.avancer(1000)
    avant = len(monde.partage.appels)
    monde.partage.reponse = httpx.Response(429, headers={"Retry-After": "600"})
    assert client.get("/outils/tuiles/dcs/alt-GermanyCW/10/526/450.png").headers["x-tuile"] == "olympus"
    assert len(monde.partage.appels) == avant + 1
    monde.avancer(10)
    tuiles_dcs._reculer(60)
    monde.avancer(589)  # 599 s après le 429
    assert client.get("/outils/tuiles/dcs/alt-GermanyCW/10/526/451.png").headers["x-tuile"] == "olympus"
    assert len(monde.partage.appels) == avant + 1
    monde.avancer(2)  # 601 s : le recul est fini
    monde.partage.reponse = httpx.Response(200, content=_png("partagee"))
    assert client.get("/outils/tuiles/dcs/alt-GermanyCW/10/526/452.png").headers["x-tuile"] == "partagee"
    assert len(monde.partage.appels) == avant + 2


def test_partagee_en_panne(monde):
    monde.olympus.reponse = lambda requete: httpx.Response(200, content=_png("olympus"))
    client = _client()
    pannes = (
        httpx.ConnectError("réseau fermé"),
        httpx.Response(500),
        httpx.Response(200, content=b"ce n'est pas un PNG"),
        httpx.Response(302, headers={"Location": "https://ailleurs.example.org/x.png"}),
    )
    for rang, panne in enumerate(pannes):
        premiere, deuxieme, troisieme = (
            f"/outils/tuiles/dcs/alt-GermanyCW/10/526/{500 + 3 * rang + n}.png" for n in range(3)
        )
        avant = len(monde.partage.appels)
        monde.partage.reponse = panne
        r = client.get(premiere)
        assert r.status_code == 200, rang  # jamais un `502` quand Olympus a la tuile
        assert r.headers["x-tuile"] == "olympus", rang
        assert len(monde.partage.appels) == avant + 1, rang
        # Le recul est de 60 s : rien au service partagé pendant ce temps.
        monde.avancer(59)
        assert client.get(deuxieme).headers["x-tuile"] == "olympus", rang
        assert len(monde.partage.appels) == avant + 1, rang
        monde.avancer(2)
        monde.partage.reponse = httpx.Response(200, content=_png("partagee"))
        assert client.get(troisieme).headers["x-tuile"] == "partagee", rang
        assert len(monde.partage.appels) == avant + 2, rang
    # Aucune tuile corrompue n'a été gardée.
    assert all(f.read_bytes() == _png("partagee") for f in (Path(settings.TILES_CACHE_DIR) / "partagees").rglob("*.png"))
    # Et quand Olympus échoue aussi, c'est lui, et lui seul, qui fait répondre `502`.
    monde.partage.reponse = httpx.Response(500)
    monde.olympus.reponse = httpx.Response(500)
    monde.avancer(61)
    r = client.get("/outils/tuiles/dcs/alt-GermanyCW/10/526/900.png")
    assert r.status_code == 502


def test_partagee_revalidation(monde):
    client = _client()
    ancienne = _png("ancienne")
    # 1. `304` : la tuile reste, sa date est remise au jour, une seule demande conditionnelle.
    fichier, date = _poser(str(Path(settings.TILES_CACHE_DIR) / "partagees"), ancienne, 31)
    monde.partage.reponse = httpx.Response(304)
    r = client.get(_URL)
    assert r.status_code == 200 and r.content == ancienne
    assert r.headers["x-tuile"] == "cache-partagee"
    assert len(monde.partage.appels) == 1
    assert monde.partage.appels[0].headers["if-modified-since"] == formatdate(date, usegmt=True)
    assert time.time() - fichier.stat().st_mtime < 60
    client.get(_URL)
    assert len(monde.partage.appels) == 1
    # 2. `200` PNG : la nouvelle remplace l'ancienne.
    fichier, date = _poser(str(Path(settings.TILES_CACHE_DIR) / "partagees"), ancienne, 31)
    monde.partage.reponse = httpx.Response(200, content=_png("neuve"))
    r = client.get(_URL)  # l'ancienne d'abord, la revalidation passe derrière
    assert r.headers["x-tuile"] == "cache-partagee" and r.content == ancienne
    assert fichier.read_bytes() == _png("neuve")
    assert len(monde.partage.appels) == 2
    assert monde.partage.appels[1].headers["if-modified-since"] == formatdate(date, usegmt=True)
    r = client.get(_URL)
    assert r.headers["x-tuile"] == "cache-partagee" and r.content == _png("neuve")
    assert len(monde.partage.appels) == 2
    # 3. Une erreur : l'ancienne est servie, rien ne change, l'essai est noté 24 h.
    fichier, date = _poser(str(Path(settings.TILES_CACHE_DIR) / "partagees"), ancienne, 31)
    monde.partage.reponse = httpx.Response(500)
    r = client.get(_URL)
    assert r.headers["x-tuile"] == "cache-partagee" and r.content == ancienne
    assert fichier.read_bytes() == ancienne
    assert abs(fichier.stat().st_mtime - date) < 2
    assert len(monde.partage.appels) == 3
    assert ("alt-GermanyCW", 10, 526, 335) in tuiles_dcs.ESSAIS_PARTAGEES
    client.get(_URL)
    assert len(monde.partage.appels) == 3
    monde.avancer(_JOUR_S + 1)
    monde.partage.reponse = httpx.Response(304)
    client.get(_URL)
    assert len(monde.partage.appels) == 4
    # 4. En recul, la tuile partagée gardée est servie sans revalidation.
    _poser(str(Path(settings.TILES_CACHE_DIR) / "partagees"), ancienne, 31, chemin="alt-GermanyCW/10/526/336.png")
    tuiles_dcs._reculer(100)
    r = client.get(_URL_2)
    assert r.headers["x-tuile"] == "cache-partagee" and r.content == ancienne
    assert len(monde.partage.appels) == 4
    assert monde.olympus.appels == []


def test_partagee_vide(monde, monkeypatch):
    monkeypatch.setattr(settings, "TILES_SHARED", "")
    client = _client()
    # Une tuile partagée gardée existe : sans service partagé, elle n'est pas lue.
    _poser(str(Path(settings.TILES_CACHE_DIR) / "partagees"), _png("partagee"))
    _poser(settings.TILES_DIR, _png("disque"))
    r = client.get(_URL)
    assert r.headers["x-tuile"] == "disque" and r.content == _png("disque")
    # Ni disque ni cache : Olympus, qui garde, puis sert du cache ; son 404 est retenu.
    monde.olympus.reponse = httpx.Response(200, content=_png("olympus"))
    r = client.get(_URL_2)
    assert r.headers["x-tuile"] == "olympus"
    assert client.get(_URL_2).headers["x-tuile"] == "cache"
    assert (Path(settings.TILES_CACHE_DIR) / "alt-GermanyCW" / "10" / "526" / "336.png").read_bytes() == _png("olympus")
    monde.olympus.reponse = httpx.Response(404)
    r = client.get(_URL_3)
    assert r.status_code == 404 and r.headers["x-tuile"] == "absente"
    assert client.get(_URL_3).status_code == 404
    assert len(monde.olympus.appels) == 2
    # Le `429` d'Olympus reste un `502`.
    monde.olympus.reponse = httpx.Response(429, headers={"Retry-After": "30"})
    assert client.get("/outils/tuiles/dcs/alt-GermanyCW/10/526/338.png").status_code == 502
    # Une adresse que la CSP refuse (`http://`) éteint aussi le miroir : l'ordre d'aujourd'hui.
    for adresse in ("http://exemple.test/tuiles", "https://a.example.org;script-src *"):
        monkeypatch.setattr(settings, "TILES_SHARED", adresse)
        monde.olympus.reponse = httpx.Response(200, content=_png("olympus"))
        assert client.get("/outils/tuiles/dcs/alt-GermanyCW/10/526/339.png").headers["x-tuile"] in ("olympus", "cache"), adresse
        assert client.get(_URL).headers["x-tuile"] == "disque", adresse
    assert not any(c.url.host in ("exemple.test", "a.example.org") for c in monde.partage.appels + monde.olympus.appels)
    # Jamais une requête au service partagé, ni de recul.
    assert monde.partage.appels == []
    assert tuiles_dcs._en_recul() is False
    assert tuiles_dcs.ABSENTES_PARTAGEES == {} and tuiles_dcs.ESSAIS_PARTAGEES == {}


def test_reglage_tiles_shared(monkeypatch):
    # La définition : groupe, type, défaut égal à `settings`, place juste après `TILES_UPSTREAM`.
    d = reglages.PAR_CLE["TILES_SHARED"]
    assert (d.groupe, d.type, d.secret) == ("tuiles", "url", False)
    assert d.defaut == Settings.model_fields["TILES_SHARED"].default == _ADRESSE_AUTEUR
    cles = [x.cle for x in reglages.DEFINITIONS]
    assert cles.index("TILES_SHARED") == cles.index("TILES_UPSTREAM") + 1 and len(cles) == 17      # lot « Le calque Battleground » : un réglage de plus
    # La route : `https://` accepté, `http://` refusé (`422`). Une base factice, sans réseau.

    class _Resultat:
        def all(self):
            return []

    class _FauxDb:
        def __init__(self):
            self.lignes = []

        async def get(self, *args, **kw):
            return None

        async def execute(self, *args, **kw):
            return _Resultat()

        def add(self, ligne):
            self.lignes.append(ligne)

        def expire(self, ligne):
            pass

        async def commit(self):
            pass

    async def _db():
        yield _FauxDb()

    monkeypatch.setattr(settings, "ADMIN_IDS", "1")
    monkeypatch.setattr(settings, "TILES_SHARED", d.defaut)
    app.dependency_overrides[get_current_user] = _ADMIN
    app.dependency_overrides[get_db] = _db
    try:
        # La garde du corps exige une session aux routes du Centre ; les dépendances, elles, sont remplacées.
        donnees = base64.b64encode(json.dumps({"id": "1", "roles": [], "exp": "2999-01-01T00:00:00+00:00"}).encode())
        cookie = "session=" + itsdangerous.TimestampSigner(str(settings.SESSION_SECRET)).sign(donnees).decode()
        client = TestClient(app, follow_redirects=False, headers={"cookie": cookie})
        r = client.put("/api/command/reglages/TILES_SHARED", json={"valeur": "https://autre.example.org/tuiles"})
        assert r.status_code == 200, r.text
        assert r.json()["valeur"] == "https://autre.example.org/tuiles"
        assert settings.TILES_SHARED == "https://autre.example.org/tuiles"
        for refusee in ("http://autre.example.org/tuiles", "ftp://x.example.org", "https://a b.example.org"):
            r = client.put("/api/command/reglages/TILES_SHARED", json={"valeur": refusee})
            assert r.status_code == 422, refusee
            assert r.json()["detail"] == {"code": "valeur_invalide", "cle": "TILES_SHARED"}
        assert settings.TILES_SHARED == "https://autre.example.org/tuiles"
    finally:
        app.dependency_overrides.clear()


def _csp(client: TestClient) -> str:
    r = client.get("/")
    assert r.status_code == 200
    return r.headers["content-security-policy"]


def _connect(csp: str) -> str:
    return next(d for d in csp.split("; ") if d.startswith("connect-src"))


_ESRI = "https://server.arcgisonline.com"


def test_l_adresse_de_l_imagerie_et_la_politique_de_contenu_tiennent_ensemble() -> None:
    source = (Path(main.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    adresses = re.findall(r'const CARTE_IMAGERIE = "([^"]+)";', source)
    assert adresses == [_ESRI + "/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"]
    assert defense.ORIGINE_IMAGERIE == _ESRI == "https://" + urlsplit(adresses[0]).netloc


def test_csp_shell_partagee(monkeypatch):
    async def _identite():
        return ("Example Air Wing", "/static/assets/img/emblem-default.png", "Example Air Wing")

    monkeypatch.setattr(main, "_wing_login_identity", _identite)
    monkeypatch.setattr(settings, "TILES_SHARED", "https://tuiles.example.org/tuiles")
    client = TestClient(app, follow_redirects=False)
    try:
        app.dependency_overrides[get_current_user_optional] = _MEMBRE
        csp = _csp(client)
        # Lot « rr-carte-deux-satellites » : l'origine de l'imagerie réelle suit celle du service partagé, et reste seule sans lui.
        assert _connect(csp) == f"connect-src 'self' https://tuiles.example.org {_ESRI}"
        # Le réglage changé : la requête suivante suit (port gardé, chemin et barre ôtés).
        monkeypatch.setattr(settings, "TILES_SHARED", "https://autre.example.org:8443/a/b/")
        assert _connect(_csp(client)) == f"connect-src 'self' https://autre.example.org:8443 {_ESRI}"
        # Une valeur illisible : rien n'est ajouté.
        monkeypatch.setattr(settings, "TILES_SHARED", "https://x.example.org;script-src *")
        assert _connect(_csp(client)) == f"connect-src 'self' {_ESRI}"
        # Vide : `'self'` et l'imagerie seuls, et le reste de la chaîne ne bouge pas.
        monkeypatch.setattr(settings, "TILES_SHARED", "")
        vide = _csp(client)
        assert _connect(vide) == f"connect-src 'self' {_ESRI}"
        monkeypatch.setattr(settings, "TILES_SHARED", "https://tuiles.example.org/tuiles")
        avec = _csp(client)
        assert avec.replace("connect-src 'self' https://tuiles.example.org", "connect-src 'self'") == vide
        # Le reste de la chaîne : à l'octet celle d'une page sans aucune origine ajoutée ; aucun joker.
        assert vide == defense.politique_contenu(main._EMPREINTES_INDEX, False).replace("connect-src 'self'", f"connect-src 'self' {_ESRI}")
        # La page de connexion : inchangée, `connect-src 'self'` seul même avec le réglage ; `/auth/lien` de même.
        app.dependency_overrides[get_current_user_optional] = lambda: None
        assert _csp(client) == defense.politique_contenu(main._EMPREINTES_LOGIN, False)
        lien = client.get("/auth/lien").headers["content-security-policy"]
        assert lien == defense.politique_contenu(main._EMPREINTES_LIEN, False)
    finally:
        app.dependency_overrides.clear()
    # `origine_partagee` : ôte le chemin et la barre, garde le port, refuse le reste.
    f = tuiles_dcs.origine_partagee
    assert f("https://tuiles.example.org/tuiles") == "https://tuiles.example.org"
    assert f("  https://Tuiles.Example.org/tuiles/  ") == "https://tuiles.example.org"
    assert f("https://tuiles.example.org:8443/a/b/?x=1#y") == "https://tuiles.example.org:8443"
    assert f(_ADRESSE_AUTEUR) == _ADRESSE_AUTEUR.removesuffix("/tuiles")
    for refusee in (
        None, "", "   ", "http://tuiles.example.org", "tuiles.example.org", "https://", "https://:443/x",
        "https://tuiles.example.org:99999", "https://tuiles.example.org:abc", "https://*.example.org",
        "https://a.example.org b.example.org", "https://a.example.org;script-src *", "https://a.example.org,b.org",
        "https://a.example.org'", "https://a.example.org\\@b.org", "https://u:p@b.org", "https://exempleé.org",
        "https://[::1]/x", "https://a_b.example.org",
    ):
        assert f(refusee) is None, refusee
    # La politique : sans `connect`, celle d'avant à l'octet ; plusieurs origines, séparées par une espace.
    assert defense.politique_contenu([], False) == defense.politique_contenu([], False, ())
    assert "connect-src 'self'; " in defense.politique_contenu([], False)
    assert "connect-src 'self' https://a.example.org https://b.example.org; " in defense.politique_contenu(
        [], False, ("https://a.example.org", "https://b.example.org")
    )


def test_me_tuiles_partagees(monkeypatch):
    class _Resultat:
        def all(self):
            return []

        def first(self):
            return None

    class _FauxDb:
        async def execute(self, *args, **kw):
            return _Resultat()

    async def _non(*args, **kw):
        return False

    async def _rien(*args, **kw):
        return []

    async def _aucune(*args, **kw):
        return None

    monkeypatch.setattr(api, "has_capability", _non)
    monkeypatch.setattr(api, "can_create_event", _non)
    monkeypatch.setattr(api, "acces_serveur_ouvert", _non)
    monkeypatch.setattr(api, "entrant_sans_role", _non)
    monkeypatch.setattr(api, "has_command_access", _non)
    monkeypatch.setattr(api, "get_name_strip_tokens", _rien)
    monkeypatch.setattr(api, "_read_wing_dict", _aucune)
    utilisateur = {"id": "7", "name": "Test", "roles": [], "lang": "fr"}

    def me() -> dict:
        return asyncio.run(api.read_me(user=utilisateur, db=_FauxDb()))

    monkeypatch.setattr(settings, "TILES_SHARED", "https://tuiles.example.org/tuiles")
    corps = me()
    assert corps["tuiles_partagees"] == "https://tuiles.example.org/tuiles"
    assert list(corps).index("tuiles_partagees") == list(corps).index("fuseau") + 1
    monkeypatch.setattr(settings, "TILES_SHARED", "")
    assert me()["tuiles_partagees"] == ""
