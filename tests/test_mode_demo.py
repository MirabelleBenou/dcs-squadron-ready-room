"""Lot « Le mode démo » (`v1.2.0+18`) -- une visite sans connexion, en invité, où rien n'écrit ni ne sort.

Huit tests, sans base ni réseau, au patron de `tests/test_acces_invite.py` : le mur se rejoue avec le `TestClient` de
FastAPI sur `app.main.app` (le lifespan ne tourne pas ; le mur de la démo répond avant le routage et ne lit pas la
session), `settings.MODE_DEMO` est basculé par `monkeypatch` ; le reste, ce sont des fonctions appelées à la main
avec une base qui lève à tout appel.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import warnings
from base64 import b64encode
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : il
# fausserait la ligne de `pytest`. On n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

import itsdangerous
from fastapi import HTTPException

from app import discord_notify, llm
from app.auth import get_current_user
from app.config import _AMORCAGE, Settings, settings
from app.main import app, demo_refuse

MUR_DEMO = {"detail": "Démonstration : lecture seule."}
LECTURE = ("GET", "HEAD", "OPTIONS")

# La session synthétique, telle que la règle 2 la décrit.
DEMO = {
    "id": "0", "name": "Démo", "roles": [], "lang": "fr", "avatar": None, "squadron": None,
    "invite": True, "invite_jusqua": None, "demo": True,
}


def _cookie(session: dict) -> str:
    """Le cookie de session, signé comme `SessionMiddleware` le signe."""
    donnees = b64encode(json.dumps(session).encode("utf-8"))
    return itsdangerous.TimestampSigner(str(settings.SESSION_SECRET)).sign(donnees).decode("utf-8")


def _routes_ecriture():
    """Les couples (méthode, chemin) de `app.routes` dont la méthode n'est ni GET, ni HEAD, ni OPTIONS --
    les paramètres de chemin remplis."""
    couples = []
    for route in app.routes:
        for methode in sorted(set(getattr(route, "methods", None) or ()) - set(LECTURE)):
            couples.append((methode, re.sub(r"\{[^}]+\}", "1", route.path)))
    return couples


class _BaseQuiLeve:
    """Une session de base qui lève à tout appel : la session synthétique ne lit pas la base."""

    def __getattr__(self, nom):
        raise AssertionError(f"la base a été touchée : {nom}")


def test_demo_refuse_pure():
    for methode, chemin in (
        ("POST", "/api/seen"), ("DELETE", "/api/events/1"), ("PUT", "/api/command/wing"),
        ("PATCH", "/api/events/1"), ("POST", "/auth/logout"), ("POST", "/auth/lien"),
        ("POST", "/api/agent/rrlog"), ("GET", "/auth/login"), ("GET", "/auth/callback"),
        ("HEAD", "/auth/login"), ("HEAD", "/auth/callback"),
    ):
        assert demo_refuse(methode, chemin, True) is True, (methode, chemin)
    for methode, chemin in (
        ("GET", "/api/me"), ("HEAD", "/"), ("OPTIONS", "/api/events"), ("GET", "/"),
        ("GET", "/auth/lien"), ("OPTIONS", "/auth/login"),
    ):
        assert demo_refuse(methode, chemin, True) is False, (methode, chemin)
    # Hors démo, rien n'est refusé : ni une écriture, ni la connexion.
    for methode, chemin in (
        ("POST", "/api/seen"), ("DELETE", "/api/events/1"), ("GET", "/auth/login"),
        ("GET", "/auth/callback"), ("HEAD", "/auth/login"), ("HEAD", "/auth/callback"),
        ("GET", "/api/me"), ("HEAD", "/"), ("OPTIONS", "/api/events"),
    ):
        assert demo_refuse(methode, chemin, False) is False, (methode, chemin)


def test_demo_mur_route_par_route(monkeypatch):
    monkeypatch.setattr(settings, "MODE_DEMO", True)
    client = TestClient(app, follow_redirects=False)
    eprouvees = 0
    for methode, chemin in _routes_ecriture():
        reponse = client.request(methode, chemin)  # sans cookie
        assert reponse.status_code == 403, (methode, chemin)
        assert reponse.json() == MUR_DEMO, (methode, chemin)
        eprouvees += 1
    # Toutes : les chemins machine, `/auth/logout` et `/auth/lien` compris (le mur invité, lui, en laisse 66).
    assert eprouvees == 67


def test_demo_mur_avec_cookie_membre(monkeypatch):
    monkeypatch.setattr(settings, "MODE_DEMO", True)
    session = {"id": "198347261540937728", "name": "Kestrel", "roles": [], "exp": "2999-01-01T00:00:00+00:00"}
    client = TestClient(app, follow_redirects=False)
    reponse = client.post("/api/seen", headers={"cookie": f"session={_cookie(session)}"})
    assert reponse.status_code == 403
    assert reponse.json() == MUR_DEMO


def test_demo_connexion_fermee(monkeypatch):
    monkeypatch.setattr(settings, "MODE_DEMO", True)
    client = TestClient(app, follow_redirects=False)
    for chemin in ("/auth/login", "/auth/callback"):
        reponse = client.get(chemin)
        assert reponse.status_code == 403, chemin
        assert reponse.json() == MUR_DEMO, chemin
        # `HEAD` aussi : il n'atteint pas la route (le callback écrit un profil ou une invitation).
        reponse = client.head(chemin)
        assert reponse.status_code == 403, ("HEAD", chemin)


def test_demo_session_synthetique(monkeypatch):
    monkeypatch.setattr(settings, "MODE_DEMO", True)
    base = _BaseQuiLeve()
    # Sans cookie : la session synthétique, la langue par défaut.
    sans_cookie = SimpleNamespace(session={})
    assert asyncio.run(get_current_user(sans_cookie, base)) == DEMO
    # Avec un cookie d'invité (ou de membre) : ignoré, hors la langue choisie ; ni son id, ni son nom, ni son échéance.
    invite = SimpleNamespace(session={
        "id": "402871516337258497", "name": "Tobias", "roles": ["1"], "lang": "en", "avatar": "abc123",
        "invite": True, "exp": "2999-01-01T00:00:00+00:00",
    })
    assert asyncio.run(get_current_user(invite, base)) == {**DEMO, "lang": "en"}
    # Même un cookie expiré : la démo ne le lit pas.
    perime = SimpleNamespace(session={"id": "1", "exp": "2000-01-01T00:00:00+00:00"})
    assert asyncio.run(get_current_user(perime, base)) == DEMO
    # `id` est numérique (`/api/me` fait `int(user["id"])`) et n'est jamais celui d'un profil.
    assert int(DEMO["id"]) == 0


def test_hors_demo_rien_ne_change(monkeypatch):
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    client = TestClient(app, follow_redirects=False)
    # Sans session, une écriture reste refusée en 401 par la garde du corps, comme aujourd'hui.
    reponse = client.post("/api/seen")
    assert reponse.status_code == 401
    assert reponse.json() != MUR_DEMO
    # La connexion Discord redirige toujours vers Discord.
    reponse = client.get("/auth/login")
    assert reponse.status_code in (302, 303, 307)
    assert "discord.com" in reponse.headers["location"]
    # Sans cookie, la dépendance refuse en 401.
    with pytest.raises(HTTPException) as erreur:
        asyncio.run(get_current_user(SimpleNamespace(session={}), _BaseQuiLeve()))
    assert erreur.value.status_code == 401


def test_demo_rien_ne_sort(monkeypatch):
    def appel_interdit(*args, **kwargs):
        raise AssertionError("appel HTTP en mode démo")

    faux_httpx = MagicMock()
    faux_httpx.AsyncClient = appel_interdit
    monkeypatch.setattr(discord_notify, "httpx", faux_httpx)
    monkeypatch.setattr(llm, "httpx", faux_httpx)
    monkeypatch.setattr(llm, "_log_attempt", AsyncMock())  # le journal de l'appel écrit en base : doublé
    for nom, valeur in (
        ("DISCORD_BOT_TOKEN", "jeton-factice"), ("DISCORD_NOTIFY_CHANNEL_ID", "123456789012345678"),
        ("DISCORD_RSVP_ENABLED", True), ("DISCORD_WEBHOOK_URL", "https://discord.example.org/api/webhooks/1/x"),
        ("ANTHROPIC_API_KEY", "cle-factice"), ("ANTHROPIC_MODEL", "modele-factice"),
    ):
        monkeypatch.setattr(settings, nom, valeur)

    # Hors démo, le jeton et le salon ouvrent bien les deux gardes : la preuve que la démo, elle, les ferme.
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    assert settings.bot_token_present is True and settings.rsvp_bot_ready is True

    monkeypatch.setattr(settings, "MODE_DEMO", True)
    assert settings.bot_token_present is False
    assert settings.rsvp_bot_ready is False
    # `post_digest` revient avant toute lecture de base et tout appel HTTP (la base lève à tout appel).
    assert asyncio.run(discord_notify.post_digest(_BaseQuiLeve())) is None
    # `_appeler_modele` refuse par la porte fermée, sans appel réseau.
    texte, journal = asyncio.run(llm._appeler_modele(prompt="x", langue="fr", etape="redaction", session_id=None))
    assert texte is None and journal["verdict"] == "porte_fermee"
    assert journal["http_status"] is None and journal["tokens_in"] is None


def test_demo_amorcage(monkeypatch):
    assert "MODE_DEMO" in _AMORCAGE
    # L'environnement seul, sans `.env` : `_env_file=None`.
    monkeypatch.setenv("MODE_DEMO", "1")
    assert Settings(_env_file=None).MODE_DEMO is True
    monkeypatch.setenv("MODE_DEMO", "true")
    assert Settings(_env_file=None).MODE_DEMO is True
    monkeypatch.delenv("MODE_DEMO")
    assert Settings(_env_file=None).MODE_DEMO is False
