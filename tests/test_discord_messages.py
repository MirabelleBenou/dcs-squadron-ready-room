"""Lot « rr-planif-discord » : l'heure des messages Discord (code d'heure), la raison d'un refus de Discord,
et l'absence d'appel réseau sans jeton du bot. Trois tests, sans base ni réseau."""
from __future__ import annotations

import asyncio
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

RACINE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RACINE))

from app import discord_notify, discord_rsvp
from app.config import settings
from app.recurrence import Occurrence


def test_heure_en_code_discord():
    occ = Occurrence(
        event_id="e1", occ_date=date(2026, 12, 3), start_at_utc=datetime(2026, 12, 3, 19, 30, tzinfo=timezone.utc),
        type="mission", game_label="DCS", map_name="Caucase", title="Mission", description="", duration_min=120,
        recurring=False, is_override=False, created_by="1",
    )
    attendu = "<t:1796326200:F> · <t:1796326200:R>"
    presence = discord_rsvp.build_occurrence_payload(occ, {})["embeds"][0]["description"]
    digest = discord_notify.build_webhook_payload([(occ, 0, {})], [], "https://rr.example.org", "fr", "Ready Room")[
        "embeds"
    ][0]["description"]
    for description in (presence, digest):
        assert attendu in description
        assert "`<t:" not in description


def test_raison_discord():
    refus = httpx.Response(403, json={"code": 50013, "message": "Missing Permissions"})
    assert discord_rsvp._raison_discord(refus) == ", code 50013 : Missing Permissions"
    assert discord_rsvp._raison_discord(httpx.Response(500, text="oops")) == ""


def test_sans_jeton_aucun_appel(monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", None)

    async def interdit(*args, **kwargs):
        raise AssertionError("aucun appel réseau sans jeton")

    monkeypatch.setattr(httpx.AsyncClient, "send", interdit)
    assert asyncio.run(discord_rsvp._bot_request("GET", "/x")) is None
