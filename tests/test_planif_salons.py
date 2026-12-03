"""Lot « Les salons de planning » (v1.1.0+20) : le salon d'un évènement, le message déplacé
quand il change, l'ordre tenu salon par salon, le champ de l'évènement, et les routes de la
Configuration. Hors ligne -- ni base, ni réseau : Discord se simule par `httpx.MockTransport`
(patron : `test_discord_cadence.py`), qui note chaque appel (méthode, chemin, salon) ; la base
est une doublure en mémoire qui lit les requêtes de l'application. Aucun identifiant Discord
réel : des identifiants fictifs de 18 chiffres.

1. `test_salon_de` -- sans salon, le Salon des réponses ; déclaré, lui ; retiré, le Salon
   des réponses ;
2. `test_reproject_deplace_le_message` -- un `POST` au neuf, puis un `DELETE` à l'ancien ; le
   `POST` en échec ne touche à rien, le `DELETE` en échec retire le nouveau message ;
3. `test_reproject_meme_salon_edite` -- un seul `PATCH`, au salon de la ligne ;
4. `test_ordre_par_salon` -- deux salons entrelacés : rien ; un salon hors d'ordre : son
   suffixe seul se republie ;
5. `test_evenement_salon_non_declare` -- 422 à la création et en portée série, 200 en
   portée série, 400 en portée occurrence ;
6. `test_put_salons` -- 200, 422, 422, 409, 403 ; un déclaré devenu le Salon des réponses ne
   bloque pas ; la réconciliation seulement sur changement ; le corps validé ; 409 sur conflit ;
7. `test_get_salons_planif` -- triés par nom, sans le Salon des réponses, aucun appel à
   Discord ; `[]` quand le bot n'est pas prêt ;
8. `test_get_command_salons` -- `absent` ; Discord injoignable sans cache : `disponible`
   faux ; sans serveur configuré, aucun appel.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.dml import Delete, Insert

import app.command.api as command_api
import app.discord_rsvp as discord_rsvp
import app.events as events
from app.config import settings
from app.models import CommandJournal, Event, OccurrenceMessage, SalonPlanning
from app.recurrence import fuseau_reference
from app.schemas import EventCreate, EventPatchBody

_CLIENT_REEL = httpx.AsyncClient

# Des identifiants fictifs de 18 chiffres.
REPONSES = "700000000000000001"   # le Salon des réponses
SALON_A = "700000000000000002"
SALON_B = "700000000000000003"
SALON_C = "700000000000000004"
VOCAL = "700000000000000005"
ADMIN = {"id": "700000000000000900"}
MEMBRE = {"id": "700000000000000901"}

SERVEUR = [  # la liste du serveur que rend le faux Discord
    {"id": SALON_A, "name": "planning-alpha", "type": 0},
    {"id": SALON_B, "name": "annonces-escadre", "type": 5},
    {"id": VOCAL, "name": "vocal", "type": 2},
    {"id": REPONSES, "name": "reponses", "type": 0},
]


# --- Le faux Discord ---------------------------------------------------------------------------


class _Discord:
    """Le faux Discord : chaque appel est noté `(méthode, chemin, salon)` ; un `POST` de message
    rend un identifiant neuf, croissant ; la liste du serveur suit `self.serveur` (`None` : 500 ;
    `"injoignable"` : erreur réseau)."""

    def __init__(self, monkeypatch, *, pret=True):
        self.appels: list[tuple[str, str, str | None]] = []
        self.suivant = 710000000000000000
        self.serveur = SERVEUR
        self.refus: dict[tuple[str, str], int] = {}   # (méthode, salon) -> statut d'échec
        monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-factice")
        monkeypatch.setattr(settings, "DISCORD_RSVP_ENABLED", pret)
        monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", REPONSES)
        discord_rsvp._attente_route.clear()
        discord_rsvp._attente_globale = 0.0
        command_api._SALONS_CACHE.update({"salons": None, "fetched_at": 0.0})
        transport = httpx.MockTransport(self._repondre)
        monkeypatch.setattr(
            discord_rsvp.httpx, "AsyncClient", lambda **kw: _CLIENT_REEL(transport=transport, **kw)
        )

    def _repondre(self, requete: httpx.Request) -> httpx.Response:
        morceaux = requete.url.path.split("/")
        salon = None if "guilds" in morceaux else morceaux[morceaux.index("channels") + 1]
        self.appels.append((requete.method, requete.url.path, salon))
        if "guilds" in morceaux:
            if self.serveur == "injoignable":
                raise httpx.ConnectError("injoignable", request=requete)
            if self.serveur is None:
                return httpx.Response(500, json={})
            return httpx.Response(200, json=self.serveur)
        if (requete.method, salon) in self.refus:
            return httpx.Response(self.refus[(requete.method, salon)], json={})
        if requete.method == "POST":
            self.suivant += 1
            return httpx.Response(200, json={"id": str(self.suivant)})
        if requete.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={})


# --- La base en mémoire ------------------------------------------------------------------------


class _Resultat:
    def __init__(self, valeurs):
        self._valeurs = list(valeurs)

    def scalars(self):
        return self

    def all(self):
        return self._valeurs


class _Base:
    """Une base en mémoire : les évènements, les lignes de messages, les salons déclarés. Elle
    lit les requêtes que l'application lui passe (lecture d'une table, insertion d'une ligne de
    message, effacement par clé) ; `ajouts` garde ce qu'un `add` attend du `commit`."""

    def __init__(self, salons=(), events_=(), messages=()):
        self.salons = {s.channel_id: s for s in salons}
        self.events = {e.id: e for e in events_}
        self.messages = {(m.event_id, m.occ_date): m for m in messages}
        self.ajouts: list = []
        self.journal: list[CommandJournal] = []
        self.horloge = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self.conflit = False   # le prochain `commit` lève une `IntegrityError`

    def _poste_le(self):
        self.horloge += timedelta(minutes=1)
        return self.horloge

    async def get(self, modele, cle, **_kw):
        if modele is SalonPlanning:
            return self.salons.get(cle)
        if modele is Event:
            return self.events.get(cle)
        if modele is OccurrenceMessage:
            return self.messages.get(tuple(cle))
        raise AssertionError(f"lecture inattendue : {modele}")

    async def execute(self, stmt):
        if isinstance(stmt, Insert):
            assert stmt.table.name == "occurrence_messages", stmt.table.name
            p = stmt.compile(dialect=postgresql.dialect()).params
            cle = (p["event_id"], p["occ_date"])
            self.messages[cle] = OccurrenceMessage(
                event_id=p["event_id"], occ_date=p["occ_date"], channel_id=p["channel_id"],
                message_id=p["message_id"], posted_at=self._poste_le(),
            )
            return None
        if isinstance(stmt, Delete):
            valeurs = list(stmt.compile().params.values())
            if stmt.table.name == "occurrence_messages":
                cle = (next(v for v in valeurs if isinstance(v, uuid.UUID)),
                       next(v for v in valeurs if isinstance(v, date)))
                self.messages.pop(cle, None)
            elif stmt.table.name == "salon_planning":
                for cid in next(v for v in valeurs if isinstance(v, list)):
                    self.salons.pop(cid, None)
            else:
                raise AssertionError(f"effacement inattendu : {stmt.table.name}")
            return None
        entite = stmt.column_descriptions[0]["entity"]
        if entite is OccurrenceMessage:
            return _Resultat(self.messages.values())
        if entite is Event:
            return _Resultat(self.events.values())
        if entite is SalonPlanning:
            return _Resultat(sorted(self.salons.values(), key=lambda s: (s.nom, s.channel_id)))
        raise AssertionError(f"requête inattendue : {stmt}")

    def add(self, objet):
        self.ajouts.append(objet)

    async def commit(self):
        if self.conflit:
            self.conflit = False
            raise IntegrityError("INSERT INTO salon_planning", {}, Exception("clé primaire"))
        for objet in self.ajouts:
            if isinstance(objet, SalonPlanning):
                self.salons[objet.channel_id] = objet
            elif isinstance(objet, CommandJournal):
                self.journal.append(objet)
            elif isinstance(objet, Event):
                objet.id = objet.id or uuid.uuid4()
                self.events[objet.id] = objet
        self.ajouts.clear()

    async def refresh(self, objet):
        return None

    async def rollback(self):
        self.ajouts.clear()


def _salon(cid, nom):
    return SalonPlanning(channel_id=cid, nom=nom, ajoute_par=None)


def _jour(n):
    return datetime.now(fuseau_reference()).date() + timedelta(days=n)


def _evenement(salon_id=None, jour=1):
    debut = datetime.combine(_jour(jour), datetime.min.time()).replace(hour=20, tzinfo=fuseau_reference())
    return Event(id=uuid.uuid4(), type="jeulibre", game_label=None, map_name=None, title="Soirée",
                 description="", start_at=debut, duration_min=None, recurrence=None, salon_id=salon_id,
                 created_by=int(ADMIN["id"]), created_at=debut, updated_at=debut)


def _occurrences(monkeypatch):
    """L'occurrence effective est la date de l'évènement ; le message est fixe."""
    async def effective(db, event, occ_date):
        return SimpleNamespace(start_at_utc=event.start_at.astimezone(timezone.utc)), None

    async def noms(db, ids, de, a):
        return {}

    monkeypatch.setattr(discord_rsvp, "_effective_occurrence", effective)
    monkeypatch.setattr(discord_rsvp, "_presence_names", noms)
    monkeypatch.setattr(discord_rsvp, "build_occurrence_payload", lambda occ, n: {"content": "soirée"})


def _message(event, salon, message_id, posted_at):
    return OccurrenceMessage(event_id=event.id, occ_date=event.start_at.date(), channel_id=salon,
                             message_id=message_id, posted_at=posted_at)


# --- 1 à 4 : le bot ----------------------------------------------------------------------------


def test_salon_de(monkeypatch):
    _Discord(monkeypatch)
    base = _Base(salons=[_salon(SALON_A, "planning-alpha")])
    assert asyncio.run(discord_rsvp.salon_de(base, _evenement())) == REPONSES
    assert asyncio.run(discord_rsvp.salon_de(base, _evenement(SALON_A))) == SALON_A
    base.salons.pop(SALON_A)  # retiré de la liste : la colonne de l'évènement n'est pas réécrite
    ev = _evenement(SALON_A)
    assert asyncio.run(discord_rsvp.salon_de(base, ev)) == REPONSES
    assert ev.salon_id == SALON_A


def test_reproject_deplace_le_message(monkeypatch):
    discord = _Discord(monkeypatch)
    _occurrences(monkeypatch)
    ev = _evenement(SALON_B)  # l'évènement vient de passer au salon B
    cle = (ev.id, ev.start_at.date())

    def nouvelle_base():
        ligne = _message(ev, REPONSES, "710000000000000100", datetime(2026, 12, 1, tzinfo=timezone.utc))
        return _Base(salons=[_salon(SALON_B, "annonces-escadre")], events_=[ev], messages=[ligne])

    # Poster d'abord dans le salon voulu, puis supprimer l'ancien.
    base = nouvelle_base()
    asyncio.run(discord_rsvp.reproject_occurrence(base, *cle))
    assert [(m, s) for m, _, s in discord.appels] == [("POST", SALON_B), ("DELETE", REPONSES)]
    assert discord.appels[1][1].endswith("/messages/710000000000000100")
    nouvelle = base.messages[cle]
    assert nouvelle.channel_id == SALON_B and nouvelle.message_id == str(discord.suivant)

    # Le `POST` en échec (bot sans ses droits sur B) : rien ne bouge, aucun `DELETE`.
    discord.appels.clear()
    discord.refus = {("POST", SALON_B): 403}
    base = nouvelle_base()
    asyncio.run(discord_rsvp.reproject_occurrence(base, *cle))
    assert [(m, s) for m, _, s in discord.appels] == [("POST", SALON_B)]
    assert (base.messages[cle].channel_id, base.messages[cle].message_id) == (REPONSES, "710000000000000100")

    # Le `DELETE` de l'ancien en échec : le nouveau message est supprimé, l'ancienne ligne reste.
    discord.appels.clear()
    discord.refus = {("DELETE", REPONSES): 500}
    base = nouvelle_base()
    asyncio.run(discord_rsvp.reproject_occurrence(base, *cle))
    assert [(m, s) for m, _, s in discord.appels] == [("POST", SALON_B), ("DELETE", REPONSES), ("DELETE", SALON_B)]
    assert discord.appels[2][1].endswith(f"/messages/{discord.suivant}")
    assert (base.messages[cle].channel_id, base.messages[cle].message_id) == (REPONSES, "710000000000000100")


def test_reproject_meme_salon_edite(monkeypatch):
    discord = _Discord(monkeypatch)
    _occurrences(monkeypatch)
    ev = _evenement(SALON_A)
    ligne = _message(ev, SALON_A, "710000000000000100", datetime(2026, 12, 1, tzinfo=timezone.utc))
    base = _Base(salons=[_salon(SALON_A, "planning-alpha")], events_=[ev], messages=[ligne])
    asyncio.run(discord_rsvp.reproject_occurrence(base, ev.id, ev.start_at.date()))
    assert discord.appels == [("PATCH", f"/api/v10/channels/{SALON_A}/messages/710000000000000100", SALON_A)]
    assert base.messages[(ev.id, ev.start_at.date())].message_id == "710000000000000100"


def test_ordre_par_salon(monkeypatch, caplog):
    discord = _Discord(monkeypatch)
    _occurrences(monkeypatch)
    # Quatre jours : A le 1er et le 3e, B le 2e et le 4e. Publiés A, A, puis B, B : chaque salon est
    # dans l'ordre, l'ensemble ne l'est pas.
    e1, e2, e3, e4 = (_evenement(s, j) for s, j in ((SALON_A, 1), (SALON_B, 2), (SALON_A, 3), (SALON_B, 4)))
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    lignes = [_message(e1, SALON_A, "710000000000000011", t0),
              _message(e3, SALON_A, "710000000000000012", t0 + timedelta(seconds=1)),
              _message(e2, SALON_B, "710000000000000013", t0 + timedelta(seconds=2)),
              _message(e4, SALON_B, "710000000000000014", t0 + timedelta(seconds=3))]
    salons = [_salon(SALON_A, "planning-alpha"), _salon(SALON_B, "annonces-escadre")]
    base = _Base(salons=salons, events_=[e1, e2, e3, e4], messages=lignes)
    caplog.set_level(logging.INFO, logger=discord_rsvp.logger.name)
    asyncio.run(discord_rsvp.ensure_channel_order(base))
    assert discord.appels == []
    assert "order: ok" in caplog.text

    # Le salon A hors d'ordre (le 3e publié avant le 1er) : son suffixe se republie, B ne reçoit rien.
    caplog.clear()
    base.messages[(e3.id, e3.start_at.date())].posted_at = t0 - timedelta(seconds=1)
    asyncio.run(discord_rsvp.ensure_channel_order(base))
    assert discord.appels and {s for _, _, s in discord.appels} == {SALON_A}
    assert [m for m, _, _ in discord.appels] == ["DELETE", "POST", "DELETE", "POST"]
    assert "order: resorted 2/4 messages" in caplog.text
    a = sorted((m for m in base.messages.values() if m.channel_id == SALON_A), key=lambda m: m.posted_at)
    assert [m.event_id for m in a] == [e1.id, e3.id]


# --- 5 : l'évènement ---------------------------------------------------------------------------


def _routes_evenements(monkeypatch):
    async def oui(*a, **k):
        return True
    monkeypatch.setattr(events, "can_create_event", oui)
    monkeypatch.setattr(events, "can_edit_event", oui)
    monkeypatch.setattr(events, "publish_invalidate", lambda *a, **k: None)
    monkeypatch.setattr(events, "_schedule_digest_refresh_full_safe", lambda: None)
    monkeypatch.setattr(events, "_schedule_reproject_event_horizon_safe", lambda i: None)
    monkeypatch.setattr(events, "_schedule_reproject_occurrence_safe", lambda i, d: None)


def test_evenement_salon_non_declare(monkeypatch):
    _routes_evenements(monkeypatch)
    base = _Base(salons=[_salon(SALON_A, "planning-alpha")])
    corps = EventCreate(type="jeulibre", title="Soirée", start_at="2026-12-20T20:30:00+01:00", salon_id=SALON_C)
    with pytest.raises(HTTPException) as e:
        asyncio.run(events.create_event(corps, ADMIN, base))
    assert e.value.status_code == 422 and e.value.detail == "Salon non déclaré."
    assert base.events == {} and base.ajouts == []

    ev = _evenement()
    base.events[ev.id] = ev
    rendu = asyncio.run(events.patch_event(ev.id, EventPatchBody(salon_id=SALON_A), scope="series",
                                           occ_date=None, version=None, effacer=False, user=ADMIN, db=base))
    assert rendu["salon_id"] == SALON_A
    assert asyncio.run(events.get_event(ev.id, ADMIN, base))["salon_id"] == SALON_A

    # Portée série vers un salon non déclaré : 422, rien d'écrit.
    with pytest.raises(HTTPException) as e:
        asyncio.run(events.patch_event(ev.id, EventPatchBody(salon_id=SALON_C), scope="series",
                                       occ_date=None, version=None, effacer=False, user=ADMIN, db=base))
    assert e.value.status_code == 422 and e.value.detail == "Salon non déclaré."
    assert ev.salon_id == SALON_A

    with pytest.raises(HTTPException) as e:
        asyncio.run(events.patch_event(ev.id, EventPatchBody(salon_id=None), scope="occurrence",
                                       occ_date=ev.start_at.date(), version=None, effacer=False, user=ADMIN, db=base))
    assert e.value.status_code == 400
    assert ev.salon_id == SALON_A


# --- 6 à 8 : les routes ------------------------------------------------------------------------


def _admin(monkeypatch):
    lances = []

    def lancer(coroutine):
        lances.append(coroutine.__qualname__)
        coroutine.close()
    monkeypatch.setattr(command_api, "is_admin", lambda user: user["id"] == ADMIN["id"])
    monkeypatch.setattr(command_api.taches, "lancer", lancer)
    return lances


def _put(base, ids, user=ADMIN):
    return asyncio.run(command_api.ecrire_salons(command_api.SalonsPayload(channel_ids=ids), user, base))


def test_put_salons(monkeypatch):
    discord = _Discord(monkeypatch)
    lances = _admin(monkeypatch)
    base = _Base()

    rendu = _put(base, [SALON_B, SALON_B])
    assert rendu["declares"] == [{"id": SALON_B, "nom": "annonces-escadre", "absent": False}]
    assert base.salons[SALON_B].nom == "annonces-escadre"
    assert base.salons[SALON_B].ajoute_par == int(ADMIN["id"])
    assert len(base.journal) == 1 and base.journal[0].action == "reglage.salons"
    assert base.journal[0].lignes == [{"champ": "channel_ids", "ajoutes": [SALON_B], "retires": []}]
    assert lances == ["_reconcilier_surface"]

    for ids, statut in (([SALON_B, "700000000000000099"], 422), ([REPONSES], 422)):
        with pytest.raises(HTTPException) as e:
            _put(base, ids)
        assert e.value.status_code == statut
    assert list(base.salons) == [SALON_B] and len(base.journal) == 1 and base.ajouts == []

    command_api._SALONS_CACHE.update({"salons": None, "fetched_at": 0.0})
    discord.serveur = None
    with pytest.raises(HTTPException) as e:
        _put(base, [SALON_B, SALON_A])
    assert e.value.status_code == 409
    assert list(base.salons) == [SALON_B]

    with pytest.raises(HTTPException) as e:
        _put(base, [], user=MEMBRE)
    assert e.value.status_code == 403
    assert list(base.salons) == [SALON_B] and len(lances) == 1

    # La même liste : rien ne change, aucune réconciliation, rien au journal.
    discord.serveur = SERVEUR
    _put(base, [SALON_B])
    assert len(lances) == 1 and len(base.journal) == 1

    # B déclaré, devenu depuis le Salon des réponses : il ne bloque pas l'ajout de A.
    monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", SALON_B)
    rendu = _put(base, [SALON_B, SALON_A])
    assert [s["id"] for s in rendu["declares"]] == [SALON_B, SALON_A] and len(lances) == 2
    monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", REPONSES)

    # Le corps validé : un identifiant hors motif, ou plus de 50.
    for ids in (["salon-1"], [str(700000000000000100 + i) for i in range(51)]):
        with pytest.raises(ValidationError):
            command_api.SalonsPayload(channel_ids=ids)
    assert command_api.SalonsPayload().channel_ids == []

    # Deux écritures qui ajoutent le même salon : la clé primaire refuse la seconde -> 409, jamais 500.
    _put(base, [SALON_B])                       # A retiré
    assert list(base.salons) == [SALON_B] and len(lances) == 3
    base.conflit = True                         # un autre administrateur vient d'ajouter A
    with pytest.raises(HTTPException) as e:
        _put(base, [SALON_B, SALON_A])
    assert e.value.status_code == 409 and e.value.detail == {"code": "modifie_entre_temps"}
    assert list(base.salons) == [SALON_B] and base.ajouts == [] and len(lances) == 3


def test_get_salons_planif(monkeypatch):
    discord = _Discord(monkeypatch)
    # Le Salon des réponses peut se trouver dans la table (déclaré avant de devenir le Salon des
    # réponses) : la liste du formulaire ne l'offre pas.
    base = _Base(salons=[_salon(SALON_B, "zulu"), _salon(SALON_A, "alpha"), _salon(REPONSES, "bravo")])
    rendu = asyncio.run(events.planif_salons(MEMBRE, base))
    assert rendu == {"salons": [{"id": SALON_A, "nom": "alpha"}, {"id": SALON_B, "nom": "zulu"}]}
    assert discord.appels == []

    monkeypatch.setattr(settings, "DISCORD_RSVP_ENABLED", False)
    assert asyncio.run(events.planif_salons(MEMBRE, base)) == {"salons": []}
    assert discord.appels == []


def test_get_command_salons(monkeypatch):
    discord = _Discord(monkeypatch)
    _admin(monkeypatch)
    base = _Base(salons=[_salon(SALON_A, "planning-alpha"), _salon(SALON_C, "ancien-salon")])
    rendu = asyncio.run(command_api.lire_salons(ADMIN, base))
    assert rendu["disponible"] is True and rendu["en_service"] is True and rendu["defaut"] == REPONSES
    assert rendu["declares"] == [{"id": SALON_C, "nom": "ancien-salon", "absent": True},
                                 {"id": SALON_A, "nom": "planning-alpha", "absent": False}]
    assert [s["id"] for s in rendu["serveur"]] == [SALON_B, SALON_A, REPONSES]   # par nom, sans le vocal
    json.dumps(rendu)

    command_api._SALONS_CACHE.update({"salons": None, "fetched_at": 0.0})
    discord.serveur = "injoignable"
    rendu = asyncio.run(command_api.lire_salons(ADMIN, base))
    assert rendu["disponible"] is False and rendu["serveur"] == []
    assert [s["absent"] for s in rendu["declares"]] == [False, False]

    with pytest.raises(HTTPException) as e:
        asyncio.run(command_api.lire_salons(MEMBRE, base))
    assert e.value.status_code == 403

    # Sans serveur configuré : aucun appel à Discord.
    command_api._SALONS_CACHE.update({"salons": None, "fetched_at": 0.0})
    discord.serveur, discord.appels = SERVEUR, []
    monkeypatch.setattr(settings, "DISCORD_GUILD_ID", "")
    rendu = asyncio.run(command_api.lire_salons(ADMIN, base))
    assert rendu["disponible"] is False and discord.appels == []
