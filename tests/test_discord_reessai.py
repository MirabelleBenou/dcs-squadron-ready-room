"""Lot « L'état chez Discord » : ce que Discord refuse se note, se réessaie et se dit (`app/discord_etat.py`).

Hors ligne -- ni base, ni réseau : Discord se simule par `httpx.MockTransport`, la base est la doublure en mémoire de
`test_planif_prive`. Aucun test n'attend dix minutes : `passage` s'appelle directement, et la boucle se joue avec une
période de quelques millisecondes. Jeton et identifiants fictifs.

1. `test_commande_refusee_puis_acceptee` -- le refus de `/readyroom` est noté, celui de `/rr-agent` ne l'est pas ; un
   passage la redéclare, et le succès après un refus joue la réconciliation une fois ;
2. `test_une_seule_seance_par_passage_la_plus_proche` -- deux séances refusées autant de fois : un seul envoi ;
3. `test_le_succes_d_une_seance_joue_la_reconciliation_une_fois` -- et `messages` reste refusé tant qu'une autre attend ;
4. `test_aucun_appel_sans_refus_en_demo_ou_sans_jeton` -- et un sujet qui cesse d'être essayable revient à `inconnu` ;
5. `test_une_seance_annulee_sort_de_l_attente` -- sans appel à Discord ;
6. `test_deplacement_de_salon_note_les_autres_envois_non` -- le second envoi de `reproject_occurrence` ;
7. `test_les_routes` -- l'état servi, 409 sans rien à essayer, l'administrateur seul, ni jeton ni salon ni texte ;
8. `test_la_boucle_survit_aux_erreurs` -- le verrou commun au bouton, `prochain`, l'annulation ;
9. `test_la_moins_essayee_passe_d_abord` -- une séance refusée durablement ne bloque pas les autres ;
10. `test_l_essai_tient_le_verrou_de_la_reconciliation` -- il l'attend, l'envoie, et le rend avant la réconciliation.
"""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import app.command.api as command_api
from app import connexion_secours, discord_etat, discord_rsvp
from app.config import settings
from test_planif_prive import PRIVE, REPONSES, _Base, _evenement, _message, _occurrences

_CLIENT_REEL = httpx.AsyncClient
JETON = "jeton-factice-tres-secret"
ADMIN = {"id": "700000000000000900", "roles": []}
TEXTE_DISCORD = "Missing Access"


class _Discord:
    """Le faux Discord : `appels` note `(méthode, cible)`, la cible étant le salon d'un message ou le nom d'une
    commande ; `refus` donne `(statut, code)` par cible."""

    def __init__(self):
        self.appels: list[tuple[str, str]] = []
        self.refus: dict[str, tuple[int, int]] = {}
        self.suivant = 720000000000000000

    def repondre(self, requete: httpx.Request) -> httpx.Response:
        morceaux = requete.url.path.split("/")
        if "channels" in morceaux:
            cible = morceaux[morceaux.index("channels") + 1]
        else:
            cible = json.loads(requete.content)["name"] if requete.method == "POST" else "liste"
        self.appels.append((requete.method, cible))
        if cible in self.refus:
            statut, code = self.refus[cible]
            return httpx.Response(statut, json={"code": code, "message": TEXTE_DISCORD})
        if requete.method == "POST":
            self.suivant += 1
            return httpx.Response(200, json={"id": str(self.suivant)})
        if requete.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json=[])

    def envois(self) -> list[str]:
        return [cible for methode, cible in self.appels if methode == "POST"]


class _Session:
    def __init__(self, base):
        self.base = base

    async def __aenter__(self):
        return self.base

    async def __aexit__(self, *_):
        return False


@pytest.fixture
def banc(monkeypatch):
    """Un état neuf, le bot prêt (commande et messages essayables), le faux Discord, la base en mémoire ;
    `reconciliations` compte les réconciliations, qui ne se jouent pas ici."""
    monkeypatch.setattr(discord_etat, "_etats", {s: discord_etat._vierge() for s in discord_etat.SUJETS})
    monkeypatch.setattr(discord_etat, "_attente", set())
    monkeypatch.setattr(discord_etat, "_essais", {})
    monkeypatch.setattr(discord_etat, "_prochain", None)
    monkeypatch.setattr(discord_etat, "_VERROU", asyncio.Lock())
    monkeypatch.setattr(discord_rsvp, "_VERROU_RECONCILIATION", asyncio.Lock())
    for cle, valeur in (
        ("MODE_DEMO", False), ("DISCORD_BOT_TOKEN", JETON), ("DISCORD_PUBLIC_KEY", "00" * 32),
        ("DISCORD_RSVP_ENABLED", True), ("DISCORD_NOTIFY_CHANNEL_ID", REPONSES),
        ("DISCORD_PRIVATE_CHANNEL_ID", PRIVE), ("DISCORD_CLIENT_ID", "700000000000000100"),
        ("DISCORD_GUILD_ID", "700000000000000200"), ("ADMIN_IDS", ADMIN["id"]), ("ADMINS_NOMMES", frozenset()),
    ):
        monkeypatch.setattr(settings, cle, valeur)
    discord = _Discord()
    discord_rsvp._attente_route.clear()
    discord_rsvp._attente_globale = 0.0
    transport = httpx.MockTransport(discord.repondre)
    monkeypatch.setattr(discord_rsvp.httpx, "AsyncClient", lambda **kw: _CLIENT_REEL(transport=transport, **kw))
    _occurrences(monkeypatch)

    async def un_seul():
        return False

    monkeypatch.setattr(connexion_secours, "_plusieurs_serveurs", un_seul)
    base = _Base()
    monkeypatch.setattr(discord_etat, "AsyncSessionLocal", lambda: _Session(base))
    reconciliations: list = []

    async def reconcilier(db):
        reconciliations.append(db)

    monkeypatch.setattr(discord_rsvp, "reconcile_discord_surface", reconcilier)
    discord.base, discord.reconciliations = base, reconciliations
    return discord


def _seance(banc, **kw):
    ev = _evenement(**kw)
    banc.base.events[ev.id] = ev
    return ev.id, ev.start_at.date()


def _projeter(banc, cle):
    asyncio.run(discord_rsvp.reproject_occurrence(banc.base, *cle))


def _passage():
    asyncio.run(discord_etat.passage())


def test_commande_refusee_puis_acceptee(banc):
    banc.refus = {"readyroom": (403, 50001)}
    asyncio.run(connexion_secours.enregistrer_commande())
    etat = discord_etat.instantane()["commande"]
    assert (etat["etat"], etat["statut"], etat["code"]) == ("refuse", 403, 50001) and etat["le"]
    # `/rr-agent` refusée ne touche pas à l'état de `/readyroom`.
    banc.refus = {"rr-agent": (403, 50001)}
    _passage()
    etat = discord_etat.instantane()["commande"]
    assert (etat["etat"], etat["statut"], etat["code"], etat["prochain"]) == ("accepte", 200, None, None)
    assert banc.envois() == ["readyroom", "rr-agent", "readyroom", "rr-agent"]
    assert len(banc.reconciliations) == 1      # la commande passe après un refus, `messages` est essayable


def test_une_seule_seance_par_passage_la_plus_proche(banc):
    banc.refus = {REPONSES: (403, 50013), PRIVE: (403, 50001)}
    loin = _seance(banc, jour=3)
    proche = _seance(banc, jour=1, prive=True)
    _projeter(banc, loin)
    _projeter(banc, proche)
    assert discord_etat.instantane()["messages"]["en_attente"] == 2
    banc.appels.clear()
    _passage()
    assert banc.appels == [("POST", PRIVE)]
    etat = discord_etat.instantane()["messages"]
    assert (etat["etat"], etat["statut"], etat["code"], etat["en_attente"]) == ("refuse", 403, 50001, 2)
    assert banc.reconciliations == []


def test_le_succes_d_une_seance_joue_la_reconciliation_une_fois(banc):
    banc.refus = {REPONSES: (403, 50013), PRIVE: (403, 50001)}
    proche = _seance(banc, jour=1, prive=True)
    loin = _seance(banc, jour=3)
    _projeter(banc, proche)
    _projeter(banc, loin)
    banc.refus = {}
    banc.appels.clear()
    _passage()
    assert banc.appels == [("POST", PRIVE)] and len(banc.reconciliations) == 1
    etat = discord_etat.instantane()["messages"]
    assert (etat["etat"], etat["en_attente"]) == ("refuse", 1)      # tant qu'une séance attend
    _passage()
    etat = discord_etat.instantane()["messages"]
    assert (etat["etat"], etat["statut"], etat["code"], etat["en_attente"]) == ("accepte", 200, None, 0)
    assert len(banc.reconciliations) == 2


def test_aucun_appel_sans_refus_en_demo_ou_sans_jeton(banc, monkeypatch):
    _passage()                                        # rien n'a été essayé
    assert banc.appels == []
    banc.refus = {"readyroom": (401, 0), REPONSES: (401, 0)}
    cle = _seance(banc)
    for nom, valeur in (("MODE_DEMO", True), ("DISCORD_BOT_TOKEN", None)):
        asyncio.run(connexion_secours.enregistrer_commande())
        _projeter(banc, cle)
        assert discord_etat.instantane()["messages"]["en_attente"] == 1
        monkeypatch.setattr(settings, nom, valeur)
        banc.appels.clear()
        _passage()
        assert banc.appels == [], nom
        etat = discord_etat.instantane()
        for sujet in discord_etat.SUJETS:
            assert (etat[sujet]["essayable"], etat[sujet]["etat"], etat[sujet]["le"]) == (False, "inconnu", None), nom
        assert etat["messages"]["en_attente"] == 0
        monkeypatch.setattr(settings, nom, False if nom == "MODE_DEMO" else JETON)
    assert banc.reconciliations == []


def test_une_seance_annulee_sort_de_l_attente(banc, monkeypatch):
    banc.refus = {REPONSES: (404, 10003)}
    cle = _seance(banc)
    _projeter(banc, cle)
    assert discord_etat.instantane()["messages"]["code"] == 10003

    async def annulee(db, event, occ_date):
        return None, None

    monkeypatch.setattr(discord_rsvp, "_effective_occurrence", annulee)
    banc.appels.clear()
    _passage()
    etat = discord_etat.instantane()["messages"]
    assert banc.appels == [] and banc.reconciliations == []
    assert (etat["etat"], etat["en_attente"]) == ("inconnu", 0)


def test_deplacement_de_salon_note_les_autres_envois_non(banc):
    banc.refus = {PRIVE: (403, 50001)}
    # Un envoi hors d'une séance (`post_message`) ne note rien.
    assert asyncio.run(discord_rsvp.post_message(PRIVE, {"content": "x"})) is None
    assert discord_etat.instantane()["messages"]["etat"] == "inconnu"
    cle = _seance(banc, prive=True)
    banc.base.messages[cle] = _message(banc.base.events[cle[0]], REPONSES, "710000000000000100",
                                       datetime(2026, 12, 1, tzinfo=timezone.utc))
    _projeter(banc, cle)
    etat = discord_etat.instantane()["messages"]
    assert (etat["etat"], etat["code"], etat["en_attente"]) == ("refuse", 50001, 1)
    banc.refus = {}
    _projeter(banc, cle)
    etat = discord_etat.instantane()["messages"]
    assert (etat["etat"], etat["en_attente"]) == ("accepte", 0)
    assert banc.base.messages[cle].channel_id == PRIVE


def test_les_routes(banc, monkeypatch):
    class _BaseReglages:
        async def get(self, *a, **kw):
            return None

    banc.refus = {"readyroom": (403, 50001), REPONSES: (403, 50001)}
    asyncio.run(connexion_secours.enregistrer_commande())
    _projeter(banc, _seance(banc))
    monkeypatch.setattr(discord_etat, "_prochain", datetime(2026, 12, 30, 20, 53, 0, 5, tzinfo=timezone.utc))
    lu = asyncio.run(command_api.lire_reglages(user=ADMIN, db=_BaseReglages()))["discord"]
    assert set(lu["commande"]) == {"essayable", "etat", "statut", "code", "le", "prochain"}
    assert set(lu["messages"]) == set(lu["commande"]) | {"en_attente"}
    assert lu["commande"]["prochain"] == "2026-12-30T20:53:00+00:00" and lu["messages"]["en_attente"] == 1

    banc.refus = {}
    rendu = asyncio.run(command_api.essayer_discord(user=ADMIN))
    assert set(rendu) == {"discord"} and rendu["discord"]["commande"]["etat"] == "accepte"
    assert rendu["discord"]["messages"]["etat"] == "accepte"
    for corps in (json.dumps(lu), json.dumps(rendu)):
        for interdit in (JETON, REPONSES, PRIVE, TEXTE_DISCORD):
            assert interdit not in corps

    with pytest.raises(HTTPException) as refus:
        asyncio.run(command_api.essayer_discord(user={"id": "700000000000000901", "roles": []}))
    assert refus.value.status_code == 403
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", None)
    with pytest.raises(HTTPException) as refus:
        asyncio.run(command_api.essayer_discord(user=ADMIN))
    assert (refus.value.status_code, refus.value.detail) == (409, {"code": "rien_a_essayer"})


def test_la_boucle_survit_aux_erreurs(banc, monkeypatch):
    monkeypatch.setattr(discord_etat, "PERIODE", timedelta(milliseconds=5))
    vus = []

    async def passage():
        async with discord_etat._VERROU:
            vus.append(discord_etat._prochain)
            if len(vus) == 1:
                raise RuntimeError("boum")

    monkeypatch.setattr(discord_etat, "passage", passage)

    async def jouer():
        async with discord_etat._VERROU:      # le bouton tient le verrou : la boucle attend
            tache = asyncio.create_task(discord_etat.boucle())
            await asyncio.sleep(0.05)
            assert vus == []
        for _ in range(200):
            if len(vus) >= 2:
                break
            await asyncio.sleep(0.005)
        tache.cancel()
        with pytest.raises(asyncio.CancelledError):
            await tache

    asyncio.run(jouer())
    assert len(vus) >= 2 and all(vus)
    assert discord_etat._prochain is None


def test_la_moins_essayee_passe_d_abord(banc):
    banc.refus = {PRIVE: (403, 50001), REPONSES: (403, 50013)}
    proche = _seance(banc, jour=1, prive=True)
    loin = _seance(banc, jour=3)
    _projeter(banc, proche)
    _projeter(banc, loin)
    banc.refus = {PRIVE: (403, 50001)}               # le salon privé reste sans droit, l'autre s'est ouvert
    banc.appels.clear()
    _passage()                                       # à égalité, la plus proche : refusée une fois de plus
    assert banc.appels == [("POST", PRIVE)] and banc.reconciliations == []
    _passage()
    assert banc.appels == [("POST", PRIVE), ("POST", REPONSES)] and len(banc.reconciliations) == 1
    assert discord_etat._essais == {proche: 2} and discord_etat._attente == {proche}
    banc.refus = {}
    _passage()
    assert discord_etat._essais == {} and discord_etat.instantane()["messages"]["etat"] == "accepte"


def test_l_essai_tient_le_verrou_de_la_reconciliation(banc, monkeypatch):
    banc.refus = {REPONSES: (403, 50001)}
    _projeter(banc, _seance(banc))
    banc.refus = {}
    tenu = []

    def envoi(requete):
        tenu.append(("envoi", discord_rsvp._VERROU_RECONCILIATION.locked()))
        return banc.repondre(requete)

    transport = httpx.MockTransport(envoi)
    monkeypatch.setattr(discord_rsvp.httpx, "AsyncClient", lambda **kw: _CLIENT_REEL(transport=transport, **kw))

    async def reconcilier(db):
        tenu.append(("reconciliation", discord_rsvp._VERROU_RECONCILIATION.locked()))

    monkeypatch.setattr(discord_rsvp, "reconcile_discord_surface", reconcilier)

    async def jouer():
        async with discord_rsvp._VERROU_RECONCILIATION:      # une réconciliation court : l'essai attend
            tache = asyncio.create_task(discord_etat.passage())
            await asyncio.sleep(0.02)
            assert tenu == []
        await tache

    asyncio.run(jouer())
    assert tenu == [("envoi", True), ("reconciliation", False)]
