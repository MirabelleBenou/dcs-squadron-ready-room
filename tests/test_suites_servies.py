"""Lot « Les suites servies par la Ready Room » (`v1.0047`) -- Mission Plan, Mission Generator,
Mission Tools et Mission Map servis par l'application, derrière la règle d'accès de `/`.

Huit tests, un par règle du cadrage (§5), puis cinq pour le lot « Les suites servies tout
faites » (ETag et gzip calculés une fois par fichier). Le client est le `TestClient` de
FastAPI sur `app.main.app` : la garde se remplace par
`dependency_overrides[get_current_user_optional]` (vidé après chaque test),
`SUITES_DIR` pointe un `tmp_path` par `monkeypatch` sur `settings`. Ni base, ni
réseau : le lifespan ne tourne pas (le client n'est pas un gestionnaire de
contexte) et la garde remplacée ne touche pas la session de base.
"""
from __future__ import annotations

import gzip
import os
import sys
import threading
import time
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : il
# fausserait la ligne de `pytest` (« 1 warning »). On n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from app.auth import get_current_user_optional
from app.config import settings
import app.main as main_mod
from app.main import app

# La garde remplacée : un membre connecté, ou personne.
_MEMBRE = lambda: {"id": "1", "name": "Test", "roles": [], "lang": "fr"}  # noqa: E731
_PERSONNE = lambda: None  # noqa: E731

_PLAN = ("mission-plan", "dcs_mission_plan.html", "https://mirabellebenou.github.io/dcs-mission-plan/")
_GENERATOR = ("mission-generator", "dcs_mission_generator.html", "https://mirabellebenou.github.io/dcs-mission-generator/")
_TOOLS = ("mission-tools", "dcs_mission_tools.html", "https://mirabellebenou.github.io/dcs-mission-tools/")
_MAP = ("mission-map", "dcs_mission_map.html", "https://mirabellebenou.github.io/dcs-mission-map/")
_CONTENU = "<!doctype html><title>Suite é — ça marche</title>".encode("utf-8")


def test_sans_session_retour_accueil(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    for _, fichier, _ in (_PLAN, _GENERATOR, _TOOLS, _MAP):
        (tmp_path / fichier).write_bytes(_CONTENU)
    app.dependency_overrides[get_current_user_optional] = _PERSONNE
    try:
        client = TestClient(app, follow_redirects=False)
        for suite, _, _ in (_PLAN, _GENERATOR, _TOOLS, _MAP):
            r = client.get(f"/outils/{suite}/")
            assert r.status_code == 307
            assert r.headers["location"] == "/"
    finally:
        app.dependency_overrides.clear()


def test_fichier_servi(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        for suite, fichier, _ in (_PLAN, _GENERATOR, _TOOLS, _MAP):
            contenu = _CONTENU + suite.encode("ascii")
            (tmp_path / fichier).write_bytes(contenu)
            r = client.get(f"/outils/{suite}/")
            assert r.status_code == 200
            assert r.content == contenu
            assert r.headers["content-type"] == "text/html; charset=utf-8"
            assert r.headers["cache-control"] == "private, no-cache"
            etag = r.headers["etag"]
            assert etag.startswith('"') and etag.endswith('"') and len(etag) > 2
            assert "last-modified" not in r.headers
    finally:
        app.dependency_overrides.clear()


def test_etag_304(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    (tmp_path / _PLAN[1]).write_bytes(_CONTENU)
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        etag = client.get("/outils/mission-plan/").headers["etag"]
        # Seul, puis dans une liste séparée par des virgules.
        for valeur in (etag, f'"autre", {etag}'):
            r = client.get("/outils/mission-plan/", headers={"If-None-Match": valeur})
            assert r.status_code == 304
            assert r.content == b""
            assert r.headers["etag"] == etag
            assert r.headers["cache-control"] == "private, no-cache"
    finally:
        app.dependency_overrides.clear()


def test_retour_arriere_contenu_plus_ancien(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    fichier = tmp_path / _PLAN[1]
    fichier.write_bytes(_CONTENU)
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        ancien = client.get("/outils/mission-plan/").headers["etag"]
        # Le retour arrière : un autre contenu, à la date reculée.
        autre = "<!doctype html><title>Version précédente</title>".encode("utf-8")
        fichier.write_bytes(autre)
        os.utime(fichier, (1_000_000_000, 1_000_000_000))
        r = client.get(
            "/outils/mission-plan/",
            headers={
                "If-None-Match": ancien,
                "If-Modified-Since": "Fri, 16 Oct 2026 12:00:00 GMT",
            },
        )
        assert r.status_code == 200
        assert r.content == autre
        assert r.headers["etag"] != ancien
    finally:
        app.dependency_overrides.clear()


def test_absent_vers_github(tmp_path, monkeypatch):
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        # Dossier présent, mais vide, puis dossier inexistant.
        for dossier in (tmp_path, tmp_path / "inexistant"):
            monkeypatch.setattr(settings, "SUITES_DIR", str(dossier))
            for suite, _, github in (_PLAN, _GENERATOR, _TOOLS, _MAP):
                r = client.get(f"/outils/{suite}/")
                assert r.status_code == 307
                assert r.headers["location"] == github
    finally:
        app.dependency_overrides.clear()


def test_sans_barre_finale(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    # Sans session : la redirection ne lit pas la session.
    app.dependency_overrides[get_current_user_optional] = _PERSONNE
    try:
        client = TestClient(app, follow_redirects=False)
        for suite, _, _ in (_PLAN, _GENERATOR, _TOOLS, _MAP):
            r = client.get(f"/outils/{suite}")
            assert r.status_code == 307
            assert r.headers["location"] == f"/outils/{suite}/"
    finally:
        app.dependency_overrides.clear()


def test_aucun_autre_fichier(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    for nom in ("dcs_mission_plan.html", "dcs_mission_plan.prec.html", "autre.html"):
        (tmp_path / nom).write_bytes(_CONTENU)
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        for url in (
            "/outils/mission-plan/dcs_mission_plan.prec.html",
            "/outils/mission-plan/dcs_mission_plan.html",
            "/outils/mission-plan/autre.html",
            "/outils/",
            "/outils/dcs_mission_plan.prec.html",
            "/outils/mission-plan/..%2Fautre.html",
        ):
            assert client.get(url).status_code == 404, url
    finally:
        app.dependency_overrides.clear()


def test_tuiles():
    html = (Path(__file__).resolve().parent.parent / "app" / "static" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "github.io" not in html
    for suite in ("mission-plan", "mission-generator", "mission-tools", "mission-map"):
        assert (
            f'<a class="external-tile" href="/outils/{suite}/" target="_blank" rel="noopener noreferrer">'
            in html
        )


def _vider_cache():
    main_mod._SUITES_CACHE.clear()


def test_gzip_negocie(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    _vider_cache()
    (tmp_path / _PLAN[1]).write_bytes(_CONTENU)
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        r = client.get("/outils/mission-plan/", headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200
        assert r.headers["content-encoding"] == "gzip"
        assert "Accept-Encoding" in r.headers["vary"]
        # Le corps reçu est bien le gzip (le client le décompresse seul).
        assert r.content == _CONTENU
        brut = client.get("/outils/mission-plan/", headers={"Accept-Encoding": "identity"})
        assert r.headers["etag"] == brut.headers["etag"]
    finally:
        app.dependency_overrides.clear()


def test_identity_sans_encodage(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    _vider_cache()
    (tmp_path / _PLAN[1]).write_bytes(_CONTENU)
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        r = client.get("/outils/mission-plan/", headers={"Accept-Encoding": "identity"})
        assert r.status_code == 200
        assert "content-encoding" not in r.headers
        assert r.content == _CONTENU
    finally:
        app.dependency_overrides.clear()


def test_un_seul_calcul(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    _vider_cache()
    chemin = tmp_path / _PLAN[1]
    chemin.write_bytes(_CONTENU)
    calculs = []
    reel = main_mod._suite_calculer

    def compte(c, octets):
        calculs.append(c)
        return reel(c, octets)

    monkeypatch.setattr(main_mod, "_suite_calculer", compte)
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        etag = client.get("/outils/mission-plan/").headers["etag"]
        client.get("/outils/mission-plan/", headers={"Accept-Encoding": "gzip"})
        assert len(calculs) == 1

        # Le 304 ne lit plus le fichier.
        lectures = []
        reel_lire = Path.read_bytes
        monkeypatch.setattr(Path, "read_bytes", lambda self: (lectures.append(self), reel_lire(self))[1])
        r = client.get("/outils/mission-plan/", headers={"If-None-Match": etag})
        assert r.status_code == 304
        assert lectures == []
        assert len(calculs) == 1
    finally:
        app.dependency_overrides.clear()


def test_fichier_remplace(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    _vider_cache()
    chemin = tmp_path / _PLAN[1]
    chemin.write_bytes(_CONTENU)
    app.dependency_overrides[get_current_user_optional] = _MEMBRE
    try:
        client = TestClient(app, follow_redirects=False)
        ancien = client.get("/outils/mission-plan/").headers["etag"]
        # Un nouveau dépôt : os.replace d'un autre contenu.
        neuf = "<!doctype html><title>Version neuve</title>".encode("utf-8")
        temp = tmp_path / "depot.tmp"
        temp.write_bytes(neuf)
        os.replace(temp, chemin)
        r = client.get("/outils/mission-plan/", headers={"If-None-Match": ancien})
        assert r.status_code == 200 and r.content == neuf
        assert r.headers["etag"] != ancien
        # Le retour arrière : le renommage d'un .prec.html à la date ancienne.
        prec = tmp_path / "dcs_mission_plan.prec.html"
        prec.write_bytes(_CONTENU)
        os.utime(prec, (1_000_000_000, 1_000_000_000))
        os.replace(prec, chemin)
        r2 = client.get("/outils/mission-plan/", headers={"If-None-Match": r.headers["etag"]})
        assert r2.status_code == 200 and r2.content == _CONTENU
        assert r2.headers["etag"] == ancien
    finally:
        app.dependency_overrides.clear()


def test_simultaneite(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SUITES_DIR", str(tmp_path))
    _vider_cache()
    (tmp_path / _PLAN[1]).write_bytes(_CONTENU)
    calculs = []
    reel = main_mod._suite_calculer

    def lent(c, octets):
        calculs.append(c)
        time.sleep(0.2)
        return reel(c, octets)

    monkeypatch.setattr(main_mod, "_suite_calculer", lent)
    resultats = []

    def ouvrir():
        resultats.append(main_mod._suite_lire(main_mod._SUITE_PLAN))

    fils = [threading.Thread(target=ouvrir) for _ in range(8)]
    for f in fils:
        f.start()
    for f in fils:
        f.join()
    assert len(calculs) == 1
    assert len(resultats) == 8
    assert all(r == resultats[0] for r in resultats)
    assert gzip.decompress(resultats[0][2]) == _CONTENU
