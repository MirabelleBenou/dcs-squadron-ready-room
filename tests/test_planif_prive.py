"""Lot « L'évènement privé » (v1.1.0+21) : la case privée d'un évènement, cachée aux rôles amis
et à l'invité, son salon des réponses privées, les réponses d'amis retirées quand elle se coche.
Hors ligne -- ni base, ni réseau : Discord se simule par `httpx.MockTransport` (l'infrastructure
reprise du lot « Les salons de planning »), qui note chaque appel (méthode, chemin, salon) ; les
MP par `relances._bot_request` ; la base est une doublure en mémoire qui lit les requêtes de
l'application. Aucun identifiant Discord réel : des identifiants fictifs de 18 chiffres.

1. `test_salon_voulu` -- non privé : le Salon des réponses ; privé, réglage posé : lui ; privé,
   réglage vide : le Salon des réponses ;
2. `test_reproject_deplace_le_message` -- `POST` au salon privé puis `DELETE` de l'ancien ; le
   `POST` en échec ne touche à rien, le `DELETE` en échec retire le nouveau message ;
3. `test_reproject_meme_salon_edite` -- un seul `PATCH`, au salon de la ligne ;
4. `test_ordre_par_salon` -- deux salons entrelacés : rien ; un salon hors d'ordre : son
   suffixe seul se republie ;
5. `test_lectures_cachees` -- l'ami et l'invité ne lisent pas le privé ; un membre et un
   administrateur porteur d'un rôle ami le lisent ;
6. `test_reponse_refusee_aux_amis` -- `PUT /api/presences` : 404 pour l'ami, rien d'écrit ;
7. `test_clic_discord_ami` -- l'éphémère pour l'ami, la réponse pour l'administrateur ;
8. `test_prive_retire_les_amis` -- 409 qui compte, puis le retrait, le MP, le journal ;
9. `test_prive_serie_seulement` -- la création privée, 400 en portée occurrence, décocher ;
10. `test_put_amis` -- la route de l'écran Droits ; `test_put_agent_pilot` (rr-v1.3.0+61) -- celle de « Piloter l'agent » ;
11. `test_digest_sans_prive` -- le digest écarte le privé ;
12. `test_case_deplace_les_messages` -- cocher puis décocher la case déplace les messages.
"""
from __future__ import annotations

import asyncio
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
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete, Insert

import app.command.api as command_api
import app.discord_notify as discord_notify
import app.discord_rsvp as discord_rsvp
import app.depots as depots
import app.events as events
from app import relances
from app.config import settings
from app.models import (
    CommandJournal,
    Depot,
    DepotMessage,
    Event,
    OccurrenceMessage,
    OccurrenceOverride,
    Presence,
    Profile,
    RoleCapability,
)
from app.recurrence import expand, fuseau_reference
from app.schemas import EventCreate, EventPatchBody, PresenceUpsert
from test_acces_invite import INVITE

_CLIENT_REEL = httpx.AsyncClient

# Des identifiants fictifs de 18 chiffres.
REPONSES = "700000000000000001"   # le Salon des réponses
PRIVE = "700000000000000002"      # le Salon des réponses privées
ROLE_PILOTE = "700000000000000501"
ROLE_AMI = "700000000000000502"
ADMIN = {"id": "700000000000000900", "roles": [ROLE_AMI]}   # un administrateur porteur d'un rôle ami
MEMBRE = {"id": "700000000000000901", "roles": [ROLE_PILOTE]}
AMI = {"id": "700000000000000902", "roles": [ROLE_AMI]}

MP_FR = ("**Planification** — L'évènement « Soirée » est désormais réservé à l'escadre : vos réponses "
         "aux dates à venir ont été retirées.")


# --- Le faux Discord ---------------------------------------------------------------------------


class _Discord:
    """Le faux Discord : chaque appel est noté `(méthode, chemin, salon)` ; un `POST` de message
    rend un identifiant neuf, croissant ; `refus` donne un statut d'échec par (méthode, salon)."""

    def __init__(self, monkeypatch, *, pret=True, prive=PRIVE):
        self.appels: list[tuple[str, str, str | None]] = []
        self.suivant = 710000000000000000
        self.refus: dict[tuple[str, str], int] = {}
        monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-factice")
        monkeypatch.setattr(settings, "DISCORD_RSVP_ENABLED", pret)
        monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", REPONSES)
        monkeypatch.setattr(settings, "DISCORD_PRIVATE_CHANNEL_ID", prive)
        discord_rsvp._attente_route.clear()
        discord_rsvp._attente_globale = 0.0
        transport = httpx.MockTransport(self._repondre)
        monkeypatch.setattr(
            discord_rsvp.httpx, "AsyncClient", lambda **kw: _CLIENT_REEL(transport=transport, **kw)
        )

    def _repondre(self, requete: httpx.Request) -> httpx.Response:
        morceaux = requete.url.path.split("/")
        salon = morceaux[morceaux.index("channels") + 1] if "channels" in morceaux else None
        self.appels.append((requete.method, requete.url.path, salon))
        if (requete.method, salon) in self.refus:
            return httpx.Response(self.refus[(requete.method, salon)], json={})
        if requete.method == "POST":
            self.suivant += 1
            return httpx.Response(200, json={"id": str(self.suivant)})
        if requete.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={})


class _Reponse:
    def __init__(self, statut, corps):
        self.status_code, self._corps = statut, corps

    def json(self):
        return self._corps


def _mp(monkeypatch, refuses=(), etat=None, vus=None):
    """Les MP par `relances._bot_request` (patron de `test_relances.py`) : rend la liste des MP
    déposés `(destinataire, texte)` ; un destinataire de `refuses` refuse ses MP (403, 50007).
    Addendum 3 : `etat()`, s'il est donné, est relevé dans `vus` à l'ouverture de chaque MP --
    l'état de la base au moment où le MP part."""
    deposes: list[tuple[str, str]] = []

    async def _requete(methode, chemin, json_body=None):
        if chemin == "/users/@me/channels":
            if etat is not None:
                vus.append(etat())
            return _Reponse(200, {"id": "9" + json_body["recipient_id"]})
        destinataire = chemin.split("/")[2][1:]
        if destinataire in refuses:
            return _Reponse(403, {"code": 50007})
        deposes.append((destinataire, json_body["content"]))
        return _Reponse(200, {"id": "5"})

    monkeypatch.setattr(relances, "_bot_request", _requete)
    return deposes


# --- La base en mémoire ------------------------------------------------------------------------


class _Resultat:
    def __init__(self, valeurs):
        self._valeurs = list(valeurs)

    def scalars(self):
        return self

    def all(self):
        return self._valeurs

    def first(self):
        return self._valeurs[0] if self._valeurs else None

    def one(self):
        assert len(self._valeurs) == 1
        return self._valeurs[0]

    def scalar_one_or_none(self):
        return self._valeurs[0] if self._valeurs else None


def _params(stmt) -> dict:
    return stmt.compile(dialect=postgresql.dialect()).params


class _Base:
    """Une base en mémoire : évènements, réponses `(event_id, occ_date, profile_id)`, profils
    `id -> (rôles, langue)`, capacités `(role_id, capacité)`, lignes de messages, journal. Elle
    lit les requêtes que l'application lui passe ; `ajouts` garde ce qu'un `add` attend du
    `commit`, et `rollback` rend aux évènements leur case d'avant."""

    def __init__(self, events_=(), messages=(), presences=(), profils=None, capacites=()):
        self.events = {e.id: e for e in events_}
        self.messages = {(m.event_id, m.occ_date): m for m in messages}
        self.presences = set(presences)
        self.profils = dict(profils or {})
        self.capacites = set(capacites)
        self.ajouts: list = []
        self.journal: list[CommandJournal] = []
        self.horloge = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        self._instantane()

    def _instantane(self):
        # Ce qui est « en base » : un `rollback` y revient (addendum 3, les deux 409 enchaînés).
        self._cases = {i: (e.prive, e.start_at, e.recurrence) for i, e in self.events.items()}
        self._reponses = set(self.presences)

    def _poste_le(self):
        self.horloge += timedelta(minutes=1)
        return self.horloge

    async def get(self, modele, cle, **_kw):
        if modele is Event:
            return self.events.get(cle)
        if modele is OccurrenceMessage:
            return self.messages.get(tuple(cle))
        raise AssertionError(f"lecture inattendue : {modele}")

    async def execute(self, stmt):
        if isinstance(stmt, Insert):
            if stmt.table.name == "profiles":
                return None
            assert stmt.table.name == "occurrence_messages", stmt.table.name
            p = _params(stmt)
            self.messages[(p["event_id"], p["occ_date"])] = OccurrenceMessage(
                event_id=p["event_id"], occ_date=p["occ_date"], channel_id=p["channel_id"],
                message_id=p["message_id"], posted_at=self._poste_le(),
            )
            return None
        params = _params(stmt)
        valeurs = list(params.values())
        if isinstance(stmt, Delete):
            if stmt.table.name == "occurrence_messages":
                cle = (next(v for v in valeurs if isinstance(v, uuid.UUID)),
                       next(v for v in valeurs if isinstance(v, date)))
                self.messages.pop(cle, None)
            elif stmt.table.name == "presences":
                ev = next(v for v in valeurs if isinstance(v, uuid.UUID))
                liste = next(v for v in valeurs if isinstance(v, list))
                if liste and isinstance(liste[0], date):   # ARC-15 : les dates effacées
                    self.presences = {r for r in self.presences if not (r[0] == ev and r[1] in liste)}
                else:                                      # E7 : les réponses à venir des amis
                    depuis = next(v for v in valeurs if isinstance(v, date))
                    self.presences = {r for r in self.presences
                                      if not (r[0] == ev and r[1] >= depuis and r[2] in set(liste))}
            elif stmt.table.name == "role_capabilities":
                cap = next(v for v in valeurs if isinstance(v, str))
                self.capacites = {c for c in self.capacites if c[1] != cap}
            else:
                raise AssertionError(f"effacement inattendu : {stmt.table.name}")
            return None
        desc = stmt.column_descriptions
        entite = desc[0]["entity"]
        if entite is RoleCapability:
            caps, roles = [], None
            for cle, v in params.items():
                if cle.startswith("capability"):
                    caps.extend(v if isinstance(v, list) else [v])
                elif cle.startswith("role_id"):
                    roles = v if isinstance(v, list) else [v]
            porteurs = sorted(r for r, c in self.capacites if c in caps)
            if roles is not None:
                return _Resultat([(r,) for r in porteurs if r in roles])
            return _Resultat(porteurs)
        if entite is Presence:
            ev = next((v for v in valeurs if isinstance(v, uuid.UUID)), None)
            if len(desc) == 3:   # E7 : (profil, rôles, langue) des réponses à venir
                depuis = next(v for v in valeurs if isinstance(v, date))
                return _Resultat(
                    (pid, *self.profils[pid]) for e, d, pid in sorted(self.presences)
                    if e == ev and d >= depuis
                )
            if len(desc) == 2 and desc[0]["name"] == "occ_date":   # ARC-15 : réponses à venir par date
                depuis = next(v for v in valeurs if isinstance(v, date))
                compte: dict = {}
                for e, d, _pid in self.presences:
                    if e == ev and d >= depuis:
                        compte[d] = compte.get(d, 0) + 1
                return _Resultat(sorted(compte.items()))
            if len(desc) == 2:   # la relecture de `PUT /api/presences`
                return _Resultat([SimpleNamespace(aircraft=None, mission_types=None)])
            return _Resultat([])
        if entite is OccurrenceMessage:
            if desc[0]["name"] == "OccurrenceMessage":
                return _Resultat(self.messages.values())
            ev = next(v for v in valeurs if isinstance(v, uuid.UUID))
            return _Resultat((m.occ_date,) for m in self.messages.values() if m.event_id == ev)
        if entite is Event:
            return _Resultat(self.events.values())
        return _Resultat([])

    def add(self, objet):
        self.ajouts.append(objet)

    async def flush(self):
        return None

    async def commit(self):
        for objet in self.ajouts:
            if isinstance(objet, CommandJournal):
                self.journal.append(objet)
            elif isinstance(objet, RoleCapability):
                self.capacites.add((objet.role_id, objet.capability))
            elif isinstance(objet, Event):
                objet.id = objet.id or uuid.uuid4()
                objet.created_at = objet.updated_at = datetime.now(timezone.utc)
                self.events[objet.id] = objet
        self.ajouts.clear()
        self._instantane()

    async def refresh(self, objet):
        return None

    async def rollback(self):
        self.ajouts.clear()
        for i, (case, debut, recurrence) in self._cases.items():
            self.events[i].prive, self.events[i].start_at, self.events[i].recurrence = case, debut, recurrence
        self.presences = set(self._reponses)


def _jour(n):
    return datetime.now(fuseau_reference()).date() + timedelta(days=n)


def _evenement(prive=False, jour=1, recurrence=None, titre="Soirée"):
    debut = datetime.combine(_jour(jour), datetime.min.time()).replace(hour=20, tzinfo=fuseau_reference())
    return Event(id=uuid.uuid4(), type="jeulibre", game_label=None, map_name=None, title=titre,
                 description="", start_at=debut, duration_min=None, recurrence=recurrence, prive=prive,
                 created_by=int(ADMIN["id"]), created_at=debut, updated_at=debut)


def _occurrences(monkeypatch):
    """L'occurrence effective : le jour demandé, à l'heure de l'évènement ; le message est fixe."""
    async def effective(db, event, occ_date):
        debut = datetime.combine(occ_date, event.start_at.astimezone(fuseau_reference()).timetz())
        return SimpleNamespace(start_at_utc=debut.astimezone(timezone.utc)), None

    async def noms(db, ids, de, a):
        return {}

    monkeypatch.setattr(discord_rsvp, "_effective_occurrence", effective)
    monkeypatch.setattr(discord_rsvp, "_presence_names", noms)
    monkeypatch.setattr(discord_rsvp, "build_occurrence_payload", lambda occ, n: {"content": "soirée"})


def _message(event, salon, message_id, posted_at, occ_date=None):
    return OccurrenceMessage(event_id=event.id, occ_date=occ_date or event.start_at.date(), channel_id=salon,
                             message_id=message_id, posted_at=posted_at)


def _admins(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "ADMINS_NOMMES", frozenset())


def _routes_evenements(monkeypatch):
    """Les routes des évènements sans leurs effets de bord ; rend les identifiants dont l'horizon
    est à refaire (`_schedule_reproject_event_horizon_safe`)."""
    _admins(monkeypatch)
    horizons: list = []

    async def oui(*a, **k):
        return True

    async def rien(*a, **k):
        return {}

    async def personne(db):
        return set()

    async def effective(db, event, occ_date):
        occs = expand(event, {}, occ_date, occ_date)
        return (occs[0] if occs else None), None

    monkeypatch.setattr(events, "can_create_event", oui)
    monkeypatch.setattr(events, "can_edit_event", oui)
    monkeypatch.setattr(events, "publish_invalidate", lambda *a, **k: None)
    monkeypatch.setattr(events, "_schedule_digest_refresh_full_safe", lambda: None)
    monkeypatch.setattr(events, "_schedule_reproject_event_horizon_safe", horizons.append)
    monkeypatch.setattr(events, "_schedule_reproject_occurrence_safe", lambda i, d: None)
    monkeypatch.setattr(events, "_presence_counts", rien)
    monkeypatch.setattr(events, "_mes_reponses", rien)
    monkeypatch.setattr(events, "_effective_occurrence", effective)
    monkeypatch.setattr(events.effectif, "hors_effectif", personne)
    return horizons


def _capacites_amis():
    return {(ROLE_AMI, "planif.ami")}


def _patch(base, ev, corps, user=ADMIN, scope="series", occ_date=None, retirer_amis=False, effacer=False):
    return asyncio.run(events.patch_event(ev.id, EventPatchBody(**corps), scope=scope, occ_date=occ_date,
                                          version=None, effacer=effacer, retirer_amis=retirer_amis,
                                          user=user, db=base))


# --- 1 à 4 : le bot ----------------------------------------------------------------------------


def test_salon_voulu(monkeypatch):
    _Discord(monkeypatch)
    assert discord_rsvp.salon_voulu(_evenement()) == REPONSES
    assert discord_rsvp.salon_voulu(_evenement(prive=True)) == PRIVE
    monkeypatch.setattr(settings, "DISCORD_PRIVATE_CHANNEL_ID", None)
    assert discord_rsvp.salon_voulu(_evenement(prive=True)) == REPONSES
    monkeypatch.setattr(settings, "DISCORD_PRIVATE_CHANNEL_ID", "")
    assert discord_rsvp.salon_voulu(_evenement(prive=True)) == REPONSES


def test_reproject_deplace_le_message(monkeypatch):
    discord = _Discord(monkeypatch)
    _occurrences(monkeypatch)
    ev = _evenement(prive=True)  # l'évènement vient de devenir privé
    cle = (ev.id, ev.start_at.date())

    def nouvelle_base():
        ligne = _message(ev, REPONSES, "710000000000000100", datetime(2026, 12, 1, tzinfo=timezone.utc))
        return _Base(events_=[ev], messages=[ligne])

    # Poster d'abord dans le salon voulu, puis supprimer l'ancien.
    base = nouvelle_base()
    asyncio.run(discord_rsvp.reproject_occurrence(base, *cle))
    assert [(m, s) for m, _, s in discord.appels] == [("POST", PRIVE), ("DELETE", REPONSES)]
    assert discord.appels[1][1].endswith("/messages/710000000000000100")
    nouvelle = base.messages[cle]
    assert nouvelle.channel_id == PRIVE and nouvelle.message_id == str(discord.suivant)

    # Le `POST` en échec (bot sans ses droits sur le salon privé) : rien ne bouge, aucun `DELETE`.
    discord.appels.clear()
    discord.refus = {("POST", PRIVE): 403}
    base = nouvelle_base()
    asyncio.run(discord_rsvp.reproject_occurrence(base, *cle))
    assert [(m, s) for m, _, s in discord.appels] == [("POST", PRIVE)]
    assert (base.messages[cle].channel_id, base.messages[cle].message_id) == (REPONSES, "710000000000000100")

    # Le `DELETE` de l'ancien en échec : le nouveau message est supprimé, l'ancienne ligne reste.
    discord.appels.clear()
    discord.refus = {("DELETE", REPONSES): 500}
    base = nouvelle_base()
    asyncio.run(discord_rsvp.reproject_occurrence(base, *cle))
    assert [(m, s) for m, _, s in discord.appels] == [("POST", PRIVE), ("DELETE", REPONSES), ("DELETE", PRIVE)]
    assert discord.appels[2][1].endswith(f"/messages/{discord.suivant}")
    assert (base.messages[cle].channel_id, base.messages[cle].message_id) == (REPONSES, "710000000000000100")


def test_reproject_meme_salon_edite(monkeypatch):
    discord = _Discord(monkeypatch)
    _occurrences(monkeypatch)
    ev = _evenement(prive=True)
    ligne = _message(ev, PRIVE, "710000000000000100", datetime(2026, 12, 1, tzinfo=timezone.utc))
    base = _Base(events_=[ev], messages=[ligne])
    asyncio.run(discord_rsvp.reproject_occurrence(base, ev.id, ev.start_at.date()))
    assert discord.appels == [("PATCH", f"/api/v10/channels/{PRIVE}/messages/710000000000000100", PRIVE)]
    assert base.messages[(ev.id, ev.start_at.date())].message_id == "710000000000000100"


def test_ordre_par_salon(monkeypatch, caplog):
    discord = _Discord(monkeypatch)
    _occurrences(monkeypatch)
    # Quatre jours : privés le 1er et le 3e (Salon des réponses privées), publics le 2e et le 4e
    # (Salon des réponses). Publiés privé, privé, puis public, public : chaque salon est dans
    # l'ordre, l'ensemble ne l'est pas.
    e1, e2, e3, e4 = (_evenement(prive=p, jour=j) for p, j in ((True, 1), (False, 2), (True, 3), (False, 4)))
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    lignes = [_message(e1, PRIVE, "710000000000000011", t0),
              _message(e3, PRIVE, "710000000000000012", t0 + timedelta(seconds=1)),
              _message(e2, REPONSES, "710000000000000013", t0 + timedelta(seconds=2)),
              _message(e4, REPONSES, "710000000000000014", t0 + timedelta(seconds=3))]
    base = _Base(events_=[e1, e2, e3, e4], messages=lignes)
    caplog.set_level(logging.INFO, logger=discord_rsvp.logger.name)
    asyncio.run(discord_rsvp.ensure_channel_order(base))
    assert discord.appels == []
    assert "order: ok" in caplog.text

    # Le salon privé hors d'ordre (le 3e publié avant le 1er) : son suffixe se republie, le Salon
    # des réponses ne reçoit rien.
    caplog.clear()
    base.messages[(e3.id, e3.start_at.date())].posted_at = t0 - timedelta(seconds=1)
    asyncio.run(discord_rsvp.ensure_channel_order(base))
    assert discord.appels and {s for _, _, s in discord.appels} == {PRIVE}
    assert [m for m, _, _ in discord.appels] == ["DELETE", "POST", "DELETE", "POST"]
    assert "order: resorted 2/4 messages" in caplog.text
    a = sorted((m for m in base.messages.values() if m.channel_id == PRIVE), key=lambda m: m.posted_at)
    assert [m.event_id for m in a] == [e1.id, e3.id]


# --- 5 à 7 : les lectures et les réponses ------------------------------------------------------


def test_lectures_cachees(monkeypatch):
    _routes_evenements(monkeypatch)
    prive, public = _evenement(prive=True, titre="Privée"), _evenement(titre="Publique")
    base = _Base(events_=[prive, public], capacites=_capacites_amis())

    async def charge(db, de, a):
        return list(base.events.values()), {}

    monkeypatch.setattr(events, "_load_events_and_overrides", charge)
    d = prive.start_at.date()

    def titres_liste(user):
        return {o["title"]: o["prive"] for o in asyncio.run(events.list_events(d, d, user, base))}

    def titres_hebdo(user):
        rendu = asyncio.run(events.hebdo(d, user, base))
        occs = rendu["current_week"]["occurrences"] + rendu["next_week"]["occurrences"]
        return {o["title"]: o["prive"] for o in occs}

    for cache in (AMI, INVITE):
        assert titres_liste(cache) == {"Publique": False}
        assert titres_hebdo(cache) == {"Publique": False}
        for lecture in (lambda: events.get_event(prive.id, cache, base),
                        lambda: events.get_occurrence_detail(prive.id, d, cache, base)):
            with pytest.raises(HTTPException) as e:
                asyncio.run(lecture())
            assert e.value.status_code == 404 and e.value.detail == "Événement introuvable"
        assert asyncio.run(events.get_event(public.id, cache, base))["prive"] is False

    for voit in (MEMBRE, ADMIN):
        assert titres_liste(voit) == {"Privée": True, "Publique": False}
        assert titres_hebdo(voit) == {"Privée": True, "Publique": False}
        assert asyncio.run(events.get_event(prive.id, voit, base))["prive"] is True
        assert asyncio.run(events.get_occurrence_detail(prive.id, d, voit, base))["prive"] is True


def test_reponse_refusee_aux_amis(monkeypatch):
    _routes_evenements(monkeypatch)
    ecrites = []

    async def ecrire(db, **kw):
        ecrites.append(kw["profile_id"])

    monkeypatch.setattr(events, "set_presence_state", ecrire)
    prive = _evenement(prive=True)
    base = _Base(events_=[prive], capacites=_capacites_amis())
    corps = PresenceUpsert(event_id=prive.id, occ_date=prive.start_at.date(), state="present")

    with pytest.raises(HTTPException) as e:
        asyncio.run(events.upsert_presence(corps, AMI, base))
    assert e.value.status_code == 404 and e.value.detail == "Événement introuvable"
    assert ecrites == []

    rendu = asyncio.run(events.upsert_presence(corps, MEMBRE, base))
    assert rendu["state"] == "present" and ecrites == [int(MEMBRE["id"])]

    # Addendum 3 : un ami qui pourrait modifier (il l'a créé) ne modifie ni ne supprime un privé : le même 404.
    prive.created_by = int(AMI["id"])
    for geste in (lambda: _patch(base, prive, {"title": "Renommé", "prive": False}, user=AMI),
                  lambda: asyncio.run(events.delete_event(prive.id, scope="series", occ_date=None, user=AMI, db=base))):
        with pytest.raises(HTTPException) as e:
            geste()
        assert e.value.status_code == 404 and e.value.detail == "Événement introuvable"
    assert prive.id in base.events and prive.title == "Soirée" and prive.prive is True


def test_clic_discord_ami(monkeypatch):
    _Discord(monkeypatch)
    _occurrences(monkeypatch)
    _admins(monkeypatch)
    ecrites = []

    async def portes(db):
        return {ROLE_PILOTE, ROLE_AMI}

    async def roles(*a, **k):
        return None

    async def ecrire(db, **kw):
        ecrites.append(kw["profile_id"])

    monkeypatch.setattr(discord_rsvp, "_app_access_role_ids", portes)
    monkeypatch.setattr(discord_rsvp.squadron_module, "appliquer_roles", roles)
    monkeypatch.setattr(discord_rsvp, "set_presence_state", ecrire)
    prive = _evenement(prive=True)
    base = _Base(events_=[prive], capacites=_capacites_amis())

    def clic(user):
        return asyncio.run(discord_rsvp._handle_rsvp_click(base, {
            "data": {"custom_id": f"rsvp:v1:{prive.id}:{prive.start_at.date().isoformat()}:present"},
            "member": {"user": {"id": user["id"], "username": "pilote"}, "roles": user["roles"]},
        }))

    rendu = clic(AMI)
    assert rendu == {"type": 4, "data": {"flags": 64, "content": "Cet évènement est réservé à l'escadre."}}
    assert ecrites == []

    rendu = clic(ADMIN)
    assert rendu["type"] == 7 and ecrites == [int(ADMIN["id"])]


def _clic_ami(monkeypatch, prive, porte=(ROLE_PILOTE,)):
    """Un clic de bouton sans rôle d'accès pour l'ami : la porte ne rend que `porte`. Rend
    `(clic, base, ecrites, roles, profils)` : ce que le clic a écrit."""
    _Discord(monkeypatch)
    _occurrences(monkeypatch)
    _admins(monkeypatch)
    ecrites, roles, profils = [], [], []

    async def portes(db):
        return set(porte)

    async def appliquer(db, user_id, role_ids, peut_entrer):
        roles.append((user_id, set(role_ids), peut_entrer))

    async def ecrire(db, **kw):
        ecrites.append(kw["profile_id"])

    monkeypatch.setattr(discord_rsvp, "_app_access_role_ids", portes)
    monkeypatch.setattr(discord_rsvp.squadron_module, "appliquer_roles", appliquer)
    monkeypatch.setattr(discord_rsvp, "set_presence_state", ecrire)
    evenement = _evenement(prive=prive)
    base = _Base(events_=[evenement], capacites=_capacites_amis())
    execute = base.execute

    async def note(stmt):
        if isinstance(stmt, Insert) and stmt.table.name == "profiles":
            profils.append(_params(stmt)["id"])
        return await execute(stmt)

    base.execute = note

    def clic(user):
        return asyncio.run(discord_rsvp._handle_rsvp_click(base, {
            "data": {"custom_id": f"rsvp:v1:{evenement.id}:{evenement.start_at.date().isoformat()}:present"},
            "member": {"user": {"id": user["id"], "username": "pilote"}, "roles": user["roles"]},
        }))

    return clic, ecrites, roles, profils


def test_clic_discord_ami_entre_sans_porte(monkeypatch):
    clic, ecrites, roles, profils = _clic_ami(monkeypatch, prive=False)
    rendu = clic(AMI)
    assert rendu["type"] == 7
    assert roles == [(int(AMI["id"]), {ROLE_AMI}, True)]
    assert profils == [int(AMI["id"])] and ecrites == [int(AMI["id"])]

    sans_role = {"id": "700000000000000903", "roles": []}
    rendu = clic(sans_role)
    assert rendu["type"] == 4 and rendu["data"]["flags"] == 64
    assert rendu["data"]["content"].startswith("Accès non autorisé")
    assert ecrites == [int(AMI["id"])] and len(roles) == 1 and len(profils) == 1


def test_clic_discord_ami_prive_sans_fiche(monkeypatch):
    clic, ecrites, roles, profils = _clic_ami(monkeypatch, prive=True)
    rendu = clic(AMI)
    assert rendu == {"type": 4, "data": {"flags": 64, "content": "Cet évènement est réservé à l'escadre."}}
    assert profils == [] and roles == [] and ecrites == []


def test_reference_porte_les_amis(monkeypatch):
    _admins(monkeypatch)

    async def portes(db):
        return set()

    monkeypatch.setattr(command_api, "_app_access_role_ids", portes)
    base = _Base(capacites=_capacites_amis())   # aucun profil ne porte ROLE_AMI
    droits = asyncio.run(command_api.get_rights(ADMIN, base))
    assert {"role_id": ROLE_AMI, "count": 0} in droits["role_reference"]


# --- 8 et 9 : la case ----------------------------------------------------------------------------


def test_prive_retire_les_amis(monkeypatch):
    horizons = _routes_evenements(monkeypatch)
    vus: list = []
    # Addendum 3 : chaque MP relève l'état de la base -- le journal commité, rien en attente d'écriture.
    deposes = _mp(monkeypatch, etat=lambda: ([j.action for j in base.journal], len(base.ajouts)), vus=vus)
    ev = _evenement(jour=1)
    ami, membre, admin = int(AMI["id"]), int(MEMBRE["id"]), int(ADMIN["id"])
    passee, demain, apres = _jour(-3), _jour(1), _jour(8)
    reponses = {(ev.id, passee, ami), (ev.id, demain, ami), (ev.id, apres, ami),
                (ev.id, demain, membre), (ev.id, demain, admin)}
    profils = {ami: ([ROLE_AMI], "fr"), membre: ([ROLE_PILOTE], "fr"), admin: ([ROLE_AMI], "fr")}

    def nouvelle_base():
        ev.prive = False
        return _Base(events_=[ev], presences=reponses, profils=profils, capacites=_capacites_amis())

    # Sans `retirer_amis` : 409 qui compte, rien d'écrit.
    base = nouvelle_base()
    with pytest.raises(HTTPException) as e:
        _patch(base, ev, {"prive": True})
    assert e.value.status_code == 409
    assert e.value.detail == {"code": "amis_a_retirer", "reponses": 2, "personnes": 1}
    assert ev.prive is False and base.presences == reponses and base.journal == [] and deposes == []

    # Confirmé : les deux réponses à venir de l'ami retirées, le reste intact, un MP après le commit.
    rendu = _patch(base, ev, {"prive": True}, retirer_amis=True)
    assert ev.prive is True and rendu["prive"] is True
    assert base.presences == reponses - {(ev.id, demain, ami), (ev.id, apres, ami)}
    assert rendu["amis_retires"] == {"reponses": 2, "personnes": 1, "mp_refuses": 0, "mp_echecs": 0}
    assert deposes == [(AMI["id"], MP_FR)]
    assert vus == [(["planif.prive"], 0)]   # le MP est parti APRÈS le commit
    assert [(j.action, j.objet, j.lignes) for j in base.journal] == [
        ("planif.prive", "Soirée", [{"champ": "profile_ids", "ajoutes": [], "retires": [AMI["id"]]}])
    ]
    assert horizons == [ev.id]

    # Le MP refusé : compté, et la ligne `planif.prive_mp`.
    vus.clear()
    deposes = _mp(monkeypatch, refuses={AMI["id"]}, etat=lambda: ([j.action for j in base.journal], len(base.ajouts)),
                  vus=vus)
    base = nouvelle_base()
    rendu = _patch(base, ev, {"prive": True}, retirer_amis=True)
    assert rendu["amis_retires"]["mp_refuses"] == 1 and rendu["amis_retires"]["mp_echecs"] == 0
    assert deposes == []
    assert [j.action for j in base.journal] == ["planif.prive", "planif.prive_mp"]
    assert base.journal[1].lignes == [{"champ": "mp_refuses", "avant": None, "apres": 1},
                                      {"champ": "mp_echecs", "avant": None, "apres": 0}]
    assert vus == [(["planif.prive"], 0)]

    # Addendum 3, les deux 409 enchaînés : une série dont la fin avancée retire une date à venir, et la case
    # cochée. D'abord `reponses_a_effacer` ; avec `effacer`, `amis_a_retirer`, et le rollback rend ce que
    # l'effacement avait retiré ; avec les deux, 200.
    deposes = _mp(monkeypatch)
    serie = _evenement(jour=1, recurrence={"freq": "weekly", "interval": 1, "weekdays": [demain.weekday()], "end": None})
    loin = demain + timedelta(days=14)
    reponses_serie = {(serie.id, demain, ami), (serie.id, loin, ami), (serie.id, loin, membre)}
    base = _Base(events_=[serie], presences=reponses_serie, profils=profils, capacites=_capacites_amis())
    fin = {"freq": "weekly", "interval": 1, "weekdays": [demain.weekday()],
           "end": {"type": "until", "until": (demain + timedelta(days=7)).isoformat()}}
    with pytest.raises(HTTPException) as e:
        _patch(base, serie, {"recurrence": fin, "prive": True})
    assert e.value.status_code == 409 and e.value.detail["code"] == "reponses_a_effacer"
    assert e.value.detail["reponses"] == 2
    with pytest.raises(HTTPException) as e:
        _patch(base, serie, {"recurrence": fin, "prive": True}, effacer=True)
    assert e.value.detail == {"code": "amis_a_retirer", "reponses": 1, "personnes": 1}
    assert base.presences == reponses_serie and serie.prive is False and serie.recurrence["end"] is None
    assert base.journal == [] and deposes == []
    rendu = _patch(base, serie, {"recurrence": fin, "prive": True}, effacer=True, retirer_amis=True)
    assert rendu["prive"] is True and rendu["amis_retires"]["reponses"] == 1
    assert base.presences == set() and deposes == [(AMI["id"], MP_FR)]


def test_prive_serie_seulement(monkeypatch):
    _routes_evenements(monkeypatch)
    deposes = _mp(monkeypatch)
    base = _Base(capacites=_capacites_amis())
    corps = EventCreate(type="jeulibre", title="Soirée", start_at="2026-12-20T20:30:00+01:00", prive=True)
    cree = asyncio.run(events.create_event(corps, ADMIN, base))
    assert cree["prive"] is True
    ev = base.events[uuid.UUID(cree["id"])]
    assert asyncio.run(events.get_event(ev.id, ADMIN, base))["prive"] is True
    assert EventCreate(type="jeulibre", title="Soirée", start_at="2026-12-20T20:30:00+01:00").prive is None

    # En portée occurrence : 400, la case ne s'écrit pas.
    with pytest.raises(HTTPException) as e:
        _patch(base, ev, {"prive": False}, scope="occurrence", occ_date=ev.start_at.date())
    assert e.value.status_code == 400
    assert ev.prive is True

    # Décocher : 200, aucun retrait, aucun MP, rien au journal.
    base.presences = {(ev.id, ev.start_at.date(), int(AMI["id"]))}
    base.profils = {int(AMI["id"]): ([ROLE_AMI], "fr")}
    rendu = _patch(base, ev, {"prive": False})
    assert rendu["prive"] is False and "amis_retires" not in rendu
    assert len(base.presences) == 1 and deposes == [] and base.journal == []


# --- 10 et 11 : l'écran Droits, le digest --------------------------------------------------------


def test_put_amis(monkeypatch):
    _admins(monkeypatch)

    async def portes(db):
        return set()

    monkeypatch.setattr(command_api, "_app_access_role_ids", portes)
    base = _Base()
    rendu = asyncio.run(command_api.put_amis(command_api.AmisPayload(role_ids=[ROLE_AMI]), ADMIN, base))
    assert rendu == {"amis": {"role_ids": [ROLE_AMI]}}
    assert base.capacites == {(ROLE_AMI, "planif.ami")}
    assert [(j.action, j.lignes) for j in base.journal] == [
        ("rights.amis", [{"champ": "role_ids", "ajoutes": [ROLE_AMI], "retires": []}])
    ]
    droits = asyncio.run(command_api.get_rights(ADMIN, base))
    assert droits["amis"] == {"role_ids": [ROLE_AMI]}

    with pytest.raises(HTTPException) as e:
        asyncio.run(command_api.put_amis(command_api.AmisPayload(role_ids=[]), MEMBRE, base))
    assert e.value.status_code == 403 and e.value.detail == "Réservé à l'administrateur."
    assert base.capacites == {(ROLE_AMI, "planif.ami")} and len(base.journal) == 1


def test_put_agent_pilot(monkeypatch):
    """Lot `rr-v1.3.0+61` : `PUT /rights/agent-pilot` (copie de `debrief-access`) et la clé `agent_pilot` de `GET /rights`."""
    _admins(monkeypatch)

    async def portes(db):
        return set()

    monkeypatch.setattr(command_api, "_app_access_role_ids", portes)
    base = _Base(capacites={(ROLE_PILOTE, "debrief.access")})
    rendu = asyncio.run(command_api.put_agent_pilot(command_api.AgentPilotPayload(role_ids=[ROLE_AMI, ROLE_PILOTE]), ADMIN, base))
    assert rendu == {"agent_pilot": {"role_ids": [ROLE_AMI, ROLE_PILOTE]}}
    assert base.capacites == {(ROLE_AMI, "agent.pilot"), (ROLE_PILOTE, "agent.pilot"), (ROLE_PILOTE, "debrief.access")}
    assert [(j.action, j.lignes) for j in base.journal] == [
        ("rights.agent_pilot", [{"champ": "role_ids", "ajoutes": [ROLE_AMI, ROLE_PILOTE], "retires": []}])
    ]
    droits = asyncio.run(command_api.get_rights(ADMIN, base))
    assert droits["agent_pilot"] == {"role_ids": [ROLE_PILOTE, ROLE_AMI]} and droits["debrief_access"] == {"role_ids": [ROLE_PILOTE]}
    # Le tableau des rôles : un rôle qui n'a que `agent.pilot` y figure, une fois.
    assert {"role_id": ROLE_AMI, "count": 0} in droits["role_reference"]
    assert [r["role_id"] for r in droits["role_reference"]].count(ROLE_PILOTE) == 1

    # Le remplacement : la liste est remplacée, l'ancienne s'efface ; la liste vide est permise.
    rendu = asyncio.run(command_api.put_agent_pilot(command_api.AgentPilotPayload(role_ids=[ROLE_AMI]), ADMIN, base))
    assert rendu == {"agent_pilot": {"role_ids": [ROLE_AMI]}}
    assert base.capacites == {(ROLE_AMI, "agent.pilot"), (ROLE_PILOTE, "debrief.access")}
    assert base.journal[-1].lignes == [{"champ": "role_ids", "ajoutes": [], "retires": [ROLE_PILOTE]}]
    rendu = asyncio.run(command_api.put_agent_pilot(command_api.AgentPilotPayload(role_ids=[]), ADMIN, base))
    assert rendu == {"agent_pilot": {"role_ids": []}} and base.capacites == {(ROLE_PILOTE, "debrief.access")}
    assert asyncio.run(command_api.get_rights(ADMIN, base))["agent_pilot"] == {"role_ids": []}

    # Un non-administrateur : 403, rien d'écrit (même sans rôle qui pilote).
    avant = (set(base.capacites), len(base.journal))
    with pytest.raises(HTTPException) as e:
        asyncio.run(command_api.put_agent_pilot(command_api.AgentPilotPayload(role_ids=[ROLE_AMI]), MEMBRE, base))
    assert e.value.status_code == 403 and e.value.detail == "Réservé à l'administrateur."
    assert (set(base.capacites), len(base.journal)) == avant


def test_digest_sans_prive(monkeypatch):
    prive, public = _evenement(prive=True, titre="Privée"), _evenement(titre="Publique")

    async def charge(db, de, a):
        return [prive, public], {}

    async def rien(*a, **k):
        return {}

    monkeypatch.setattr(discord_notify, "_load_events_and_overrides", charge)
    monkeypatch.setattr(discord_notify, "_presence_counts", rien)
    monkeypatch.setattr(discord_notify, "_presence_names", rien)
    semaine, suivante = asyncio.run(discord_notify.build_two_weeks(_Base(), _jour(0)))
    assert [o.title for o, _, _ in semaine + suivante] == ["Publique"]


# --- 12 : la case déplace les messages -----------------------------------------------------------


def test_case_deplace_les_messages(monkeypatch):
    discord = _Discord(monkeypatch)
    _occurrences(monkeypatch)
    horizons = _routes_evenements(monkeypatch)
    jour = _jour(1)
    ev = _evenement(jour=1, recurrence={"freq": "weekly", "interval": 1, "weekdays": [jour.weekday()], "end": None})
    dates = [jour, jour + timedelta(days=7)]
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
    lignes = [_message(ev, REPONSES, str(710000000000000100 + i), t0 + timedelta(seconds=i), occ_date=d)
              for i, d in enumerate(dates)]
    base = _Base(events_=[ev], messages=lignes)

    class _Session:
        async def __aenter__(self):
            return base

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(discord_rsvp, "AsyncSessionLocal", _Session)

    def basculer(case):
        horizons.clear()
        discord.appels.clear()
        _patch(base, ev, {"prive": case})
        assert horizons == [ev.id]   # E8 : la portée série refait l'horizon, même la case seule changée
        asyncio.run(discord_rsvp._reproject_event_horizon(ev.id))
        return [(m, s) for m, _, s in discord.appels]

    # Cocher : chaque message posté au salon privé, puis supprimé du Salon des réponses.
    assert basculer(True) == [("POST", PRIVE), ("DELETE", REPONSES)] * 2
    assert {m.channel_id for m in base.messages.values()} == {PRIVE}
    assert sorted(m.occ_date for m in base.messages.values()) == dates

    # Décocher : retour au Salon des réponses, de même.
    assert basculer(False) == [("POST", REPONSES), ("DELETE", PRIVE)] * 2
    assert {m.channel_id for m in base.messages.values()} == {REPONSES}

    # Réglage privé vide : les deux salons sont le même, le message s'édite sur place.
    monkeypatch.setattr(settings, "DISCORD_PRIVATE_CHANNEL_ID", None)
    assert basculer(True) == [("PATCH", REPONSES)] * 2
    assert {m.channel_id for m in base.messages.values()} == {REPONSES}


# --- Lot « Les messages d'une série modifiée » : les dépôts d'une série modifiée, le nom du créateur --------


class _BaseDepots(_Base):
    """`_Base` plus les travaux `depot_id -> (event_id, occ_date)`, leurs messages `DepotMessage` et les noms des profils
    `id -> (global_name, username)` : elle lit les requêtes de dépôt de `patch_event` et le nom du créateur."""

    def __init__(self, *args, travaux=(), messages_depot=(), noms=None, **kw):
        super().__init__(*args, **kw)
        self.travaux = dict(travaux)
        self.messages_depot = list(messages_depot)
        self.noms = dict(noms or {})
        self.journal_depots: list = []

    async def execute(self, stmt):
        entite = None if isinstance(stmt, (Delete, Insert)) else stmt.column_descriptions[0]["entity"]
        valeurs = list(_params(stmt).values())
        listes = [v for v in valeurs if isinstance(v, list)]
        if isinstance(stmt, Delete) and stmt.table.name == "depot_message":
            dates = set(listes[0])
            self.journal_depots.append(("delete", sorted(dates)))
            ids = {i for i, (_e, d) in self.travaux.items() if d in dates}
            self.messages_depot = [m for m in self.messages_depot if m.depot_id not in ids]
            return None
        if entite is Depot:
            ev = next(v for v in valeurs if isinstance(v, uuid.UUID))
            if stmt.column_descriptions[0]["name"] == "occ_date":   # les dates à venir qui portent un travail
                depuis = next(v for v in valeurs if isinstance(v, date))
                return _Resultat(sorted({d for e, d in self.travaux.values() if e == ev and d >= depuis}))
            return _Resultat(i for i, (e, d) in self.travaux.items() if e == ev and d in listes[0])
        if entite is DepotMessage:
            return _Resultat((m.salon_id, m.message_id) for m in self.messages_depot if m.depot_id in listes[0])
        if entite is Profile:
            pid = next(v for v in valeurs if isinstance(v, int))
            return _Resultat([self.noms[pid]] if pid in self.noms else [])
        return await super().execute(stmt)


def _monde_depots(monkeypatch, *, ev, dates):
    """Un travail et un message par date de `dates` ; rend (base, paires soumises à l'effacement, `depot_id` par date)."""
    horizons = _routes_evenements(monkeypatch)
    soumises: list = []
    monkeypatch.setattr(depots, "_planifier_effacement", lambda paires: soumises.append(list(paires)))
    travaux = {d: uuid.uuid4() for d in dates}
    messages = [DepotMessage(id=uuid.uuid4(), depot_id=i, salon_id=REPONSES, message_id=f"94000000000000000{n}")
                for n, i in enumerate(travaux.values())]
    base = _BaseDepots(events_=[ev], travaux={i: (ev.id, d) for d, i in travaux.items()}, messages_depot=messages,
                       capacites=_capacites_amis())
    return base, soumises, travaux, horizons


def test_serie_modifiee_oublie_les_messages_des_dates_retirees(monkeypatch):
    serie = _evenement(jour=1, recurrence={"freq": "weekly", "interval": 1, "weekdays": [_jour(1).weekday()], "end": None})
    gardee, retiree = _jour(1), _jour(15)
    base, soumises, travaux, _ = _monde_depots(monkeypatch, ev=serie, dates=(gardee, retiree))
    fin = {"freq": "weekly", "interval": 1, "weekdays": [_jour(1).weekday()],
           "end": {"type": "until", "until": _jour(8).isoformat()}}
    # Fin avancée : une date qui n'a que des dépôts n'entre pas dans le 409, sans `effacer` non plus.
    _patch(base, serie, {"recurrence": fin})
    # Les messages de la date retirée partent (une requête d'oubli, la date retirée seule) et sa paire est soumise ;
    # ceux de la date gardée restent ; les travaux restent tous deux.
    assert soumises == [[(REPONSES, "940000000000000001")]]
    assert base.journal_depots == [("delete", [retiree])]
    assert [m.message_id for m in base.messages_depot] == ["940000000000000000"]
    assert set(base.travaux) == set(travaux.values())


def test_serie_modifiee_tout_garde_les_dates_restantes(monkeypatch):
    serie = _evenement(jour=1, recurrence={"freq": "weekly", "interval": 1, "weekdays": [_jour(1).weekday()], "end": None})
    d1, d2, d3 = _jour(1), _jour(8), _jour(15)
    base, soumises, travaux, _ = _monde_depots(monkeypatch, ev=serie, dates=(d1, d2, d3))
    # Un changement sans effet sur la série (le titre) ne soumet rien et n'oublie rien.
    _patch(base, serie, {"title": "Autre titre"})
    assert soumises == [] and base.journal_depots == [] and len(base.messages_depot) == 3
    # « tout » (une semaine sur deux) : la date du milieu n'est plus une occurrence, les deux autres le restent.
    une_sur_deux = {"freq": "weekly", "interval": 2, "weekdays": [d1.weekday()], "end": None}
    _patch(base, serie, {"recurrence": une_sur_deux}, effacer=True)
    assert soumises == [[(REPONSES, "940000000000000001")]]
    assert base.journal_depots == [("delete", [d2])]
    assert sorted(m.message_id for m in base.messages_depot) == ["940000000000000000", "940000000000000002"]
    assert set(base.travaux) == set(travaux.values())


def test_detail_porte_le_nom_du_createur(monkeypatch):
    ev = _evenement(jour=1)
    _routes_evenements(monkeypatch)
    base = _BaseDepots(events_=[ev], noms={int(ADMIN["id"]): ("Chef Global", "chef")})
    jour = ev.start_at.date()
    detail = asyncio.run(events.get_occurrence_detail(ev.id, jour, user=ADMIN, db=base))
    assert str(detail["created_by"]) == ADMIN["id"] and detail["created_by_nom"] == "Chef Global"
    # Sans nom global, le nom d'utilisateur ; un créateur dont le profil n'existe plus : `null`.
    base.noms[int(ADMIN["id"])] = (None, "chef")
    assert asyncio.run(events.get_occurrence_detail(ev.id, jour, user=ADMIN, db=base))["created_by_nom"] == "chef"
    base.noms.clear()
    assert asyncio.run(events.get_occurrence_detail(ev.id, jour, user=ADMIN, db=base))["created_by_nom"] is None
