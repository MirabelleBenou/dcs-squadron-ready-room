"""Lot « /dcs et « Piloter l'agent » » (`rr-v1.3.0+61`) -- la commande Discord `/rr-agent` (lot `rr-v1.3.0+62` : ex-`/dcs`), qui pose à l'agent du serveur DCS les
ordres des boutons du Centre (`app/agent_discord.py`), et le masque du jeton d'interaction dans `_bot_request`.

1. `test_commande_dcs_et_enregistrement` -- la définition de `/rr-agent` ; `/readyroom` puis `/rr-agent`, un `POST` chacun, puis
   le retrait de l'ancienne `dcs` (le `GET` de la liste, un `DELETE` de la seule entrée `dcs`) ;
2. `test_routage` -- `rr-agent` va à `agent_discord.traiter`, `readyroom` et `dcs` à `traiter_commande` ;
3. `test_le_droit` -- refus sans droit ; accepté : administrateur, bit 8 de `permissions`, rôle `agent.pilot` ; message privé ;
4. `test_sans_jeton_actif` -- `dcs_sans_jeton`, aucun ordre ;
5. `test_pose_reussie` -- l'ordre, la réponse, `agent-version`, l'anglais ; `test_journal_seulement_avec_un_profil` ;
6. `test_suivi_*` -- le résultat, le refus, « sans réponse », « non récupéré », le PATCH qui échoue, le jeton absent des logs ;
7. `test_exception_imprevue` -- l'éphémère `dcs_erreur`, rollback ;
8. `test_masque_*` -- le vrai `_bot_request` : le jeton d'interaction n'est dans aucun log ni dans la clé de limite ;
9. `test_statut_*` (lot « L'état du serveur DCS ») -- `/rr-agent statut` : la porte de l'application, aucun ordre posé ;
   injoignable, non transmis, sans jeton ; les noms échappés, sans mention ; 2 000 caractères au plus.

Hors ligne : la base est la `FausseBase` de `test_agent_ordres` (étendue), Discord se simule par `httpx.MockTransport`.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent_discord, agent_etat, agent_ordres, connexion_secours, discord_rsvp, langue
from app.auth import invalidate_app_access_cache
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentOrdre, Profile
from test_agent_ordres import ADMIN, T0, FausseBase, TestClient, donner_un_jeton

SUIVRE = agent_discord.suivre      # le vrai suivi : la fixture `banc` le remplace par un double qui note ses arguments
JETON_INTERACTION = "aW50ZXJhY3Rpb24tc2VjcmV0LXRva2Vu.Zm9v-bar_baz"
ROLE_PILOTE_AGENT = "800000000000000001"
ROLE_AUTRE = "800000000000000002"
MEMBRE_ID = "800000000000000900"
CLIENT_ID = "800000000000000100"
MIN = timedelta(minutes=1)


class Base(FausseBase):
    """La `FausseBase` des ordres, étendue : la lecture d'un ordre ou d'un profil par clé (les capacités par rôle sont dans la base mère)."""

    def __init__(self):
        super().__init__()
        self.capacites = {(ROLE_PILOTE_AGENT, "agent.pilot")}
        self.profils = {}

    async def get(self, modele, cle):
        if modele is Profile:
            return self.profils.get(cle)
        assert modele is AgentOrdre
        return next((o for o in self.ordres if o.id == cle), None)


@pytest.fixture
def banc(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", CLIENT_ID)
    horloge = {"t": T0}
    monkeypatch.setattr(agent_ordres, "_maintenant", lambda: horloge["t"])
    db = Base()
    suivis = []

    async def faux_suivi(*args):
        suivis.append(args)

    monkeypatch.setattr(agent_discord, "suivre", faux_suivi)
    invalidate_app_access_cache()      # la porte de l'application garde les rôles en mémoire
    yield SimpleNamespace(db=db, horloge=horloge, suivis=suivis)
    invalidate_app_access_cache()


def corps(sous="rrlog", *, user_id=MEMBRE_ID, roles=(), permissions="0", nick=None, global_name="Hunter", username="hunter42",
          locale="fr", member=True, nom="rr-agent"):
    """Une interaction `/rr-agent` telle que Discord l'envoie (type 2), à peu de champs près."""
    user = {"id": user_id, "username": username, "global_name": global_name}
    b = {"type": 2, "locale": locale, "token": JETON_INTERACTION,
         "data": {"name": nom, "type": 1, "options": [{"name": sous, "type": 1}]}}
    if member:
        b["member"] = {"user": user, "nick": nick, "roles": list(roles), "permissions": permissions}
    else:
        b["user"] = user
    return b


def traiter(db, body):
    return asyncio.run(agent_discord.traiter(db, body))


def texte(rep):
    assert rep["type"] == 4 and rep["data"]["flags"] == 64
    return rep["data"]["content"]


FR, EN = langue.TEXTES["fr"], langue.TEXTES["en"]


def logs_app(caplog) -> str:
    """Ce que les loggers de l'application (`app.*`) ont écrit -- le logger `httpx` de la bibliothèque, qui note l'adresse
    complète à son niveau INFO, n'est pas de l'application : la production ne l'émet pas (racine au niveau WARNING, sans
    handler)."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name == "app" or r.name.startswith("app."))


# --- 1 · la commande et son enregistrement ------------------------------------------------------------------------------------


def test_commande_dcs_et_enregistrement(monkeypatch):
    c = agent_discord.commande_dcs()
    assert (c["name"], c["type"]) == ("rr-agent", 1)
    assert c["description"] == "DCS server: status, agent orders" and c["description_localizations"] == {"fr": "Serveur DCS : état, ordres à l'agent"}
    assert [(o["type"], o["name"]) for o in c["options"]] == [(1, "statut"), (1, "rrlog"), (1, "maj"), (1, "version")]
    assert agent_discord.SOUS_COMMANDES == {"rrlog": "rrlog", "maj": "agent-maj", "version": "agent-version"}
    assert set(agent_discord.SOUS_COMMANDES.values()) == set(agent_ordres.TYPES)      # le contrat avec l'agent ne change pas
    assert [o["description"] for o in c["options"]] == [
        "DCS server status", "Send .rrlog files", "Check for updates", "Read the agent version"]
    assert [o["description_localizations"]["fr"] for o in c["options"]] == [
        "État du serveur DCS", "Envoyer les .rrlog", "Vérifier les mises à jour", "Lire la version de l'agent"]
    assert all(set(o) == {"type", "name", "description", "description_localizations"} for o in c["options"])
    assert set(c) == {"name", "type", "description", "description_localizations", "options"}   # ni permissions, ni autre option

    appels = []
    liste = [{"id": "11", "name": "readyroom"}, {"id": "12", "name": "dcs"}, {"id": "13", "name": "autre"}]

    async def faux(methode, chemin, *, json_body=None):
        appels.append((methode, chemin, json_body))
        if methode == "GET":
            return SimpleNamespace(status_code=200, text="", json=lambda: liste)
        return SimpleNamespace(status_code=204 if methode == "DELETE" else 200, text="")

    monkeypatch.setattr(discord_rsvp, "_bot_request", faux)
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "DISCORD_GUILD_ID", "800000000000000200")
    asyncio.run(connexion_secours.enregistrer_commande())
    chemin = f"/applications/{CLIENT_ID}/guilds/800000000000000200/commands"
    assert [(m, p) for m, p, _ in appels] == [("POST", chemin), ("POST", chemin), ("GET", chemin), ("DELETE", f"{chemin}/12")]
    assert [b["name"] for _, _, b in appels[:2]] == ["readyroom", "rr-agent"]
    assert appels[0][2] == connexion_secours.commande_readyroom() and appels[1][2] == c
    assert appels[2][2] is None and appels[3][2] is None


def _enregistrer(monkeypatch, liste, *, get=200, delete=204, caplog=None):
    """Joue `enregistrer_commande` contre un Discord factice ; rend la suite des appels `(méthode, chemin)`."""
    appels = []

    async def faux(methode, chemin, *, json_body=None):
        appels.append((methode, chemin))
        if methode == "GET":
            if get is None:
                raise RuntimeError("boum")
            return SimpleNamespace(status_code=get, text="", json=lambda: liste)
        return SimpleNamespace(status_code=delete if methode == "DELETE" else 200, text="")

    monkeypatch.setattr(discord_rsvp, "_bot_request", faux)
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "DISCORD_GUILD_ID", "800000000000000200")
    asyncio.run(connexion_secours.enregistrer_commande())
    return appels


def test_retrait_aucun_delete_sans_dcs(monkeypatch):
    appels = _enregistrer(monkeypatch, [{"id": "11", "name": "readyroom"}, {"id": "13", "name": "rr-agent"}])
    assert [m for m, _ in appels] == ["POST", "POST", "GET"]


def test_retrait_un_get_qui_echoue_ne_leve_pas(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    appels = _enregistrer(monkeypatch, [], get=None)
    assert [m for m, _ in appels] == ["POST", "POST", "GET"]
    assert "lecture des commandes impossible" in logs_app(caplog)
    caplog.clear()
    appels = _enregistrer(monkeypatch, [{"id": "12", "name": "dcs"}], get=403)
    assert [m for m, _ in appels] == ["POST", "POST", "GET"]            # un statut autre que 200 : aucun DELETE
    assert "lecture des commandes refusée (403)" in logs_app(caplog)


def test_retrait_journaux_du_delete(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    _enregistrer(monkeypatch, [{"id": "12", "name": "dcs"}])
    assert "Ancienne commande /dcs retirée du serveur." in logs_app(caplog)
    caplog.clear()
    _enregistrer(monkeypatch, [{"id": "12", "name": "dcs"}], delete=403)       # un DELETE refusé : un warning, rien ne lève
    assert "retrait refusé (403)" in logs_app(caplog) and "retirée" not in logs_app(caplog)


def test_enregistrement_un_echec_ne_bloque_pas_l_autre(monkeypatch):
    appels = []

    async def faux(methode, chemin, *, json_body=None):
        appels.append(methode + (" " + json_body["name"] if json_body else ""))
        if json_body and json_body["name"] == "readyroom":
            raise RuntimeError("boum")
        return None

    monkeypatch.setattr(discord_rsvp, "_bot_request", faux)
    asyncio.run(connexion_secours.enregistrer_commande())    # ne lève pas
    assert appels == ["POST readyroom", "POST rr-agent", "GET"]


# --- 2 · le routage -----------------------------------------------------------------------------------------------------


def test_routage(monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", "00" * 32)
    monkeypatch.setattr(discord_rsvp, "verify_signature", lambda *a: True)
    vus = []

    async def faux_dcs(db, body):
        vus.append(("rr-agent", body["data"]["name"]))
        return {"type": 4, "data": {"content": "rr-agent"}}

    async def faux_secours(db, body):
        vus.append(("readyroom", body["data"]["name"]))
        return {"type": 4, "data": {"content": "readyroom"}}

    monkeypatch.setattr(agent_discord, "traiter", faux_dcs)
    monkeypatch.setattr(connexion_secours, "traiter_commande", faux_secours)

    async def _db():
        return None

    app.dependency_overrides[get_db] = _db
    try:
        client = TestClient(app, follow_redirects=False)
        entetes = {"X-Signature-Ed25519": "00", "X-Signature-Timestamp": "1"}
        r1 = client.post("/discord/interactions", json=corps(nom="rr-agent"), headers=entetes)
        r2 = client.post("/discord/interactions", json=corps(nom="readyroom"), headers=entetes)
        r3 = client.post("/discord/interactions", json=corps(nom="dcs"), headers=entetes)
    finally:
        app.dependency_overrides.clear()
    assert r1.json()["data"]["content"] == "rr-agent" and r2.json()["data"]["content"] == "readyroom"
    assert r3.json()["data"]["content"] == "readyroom"          # l'ancien nom `dcs` va à `traiter_commande`, comme tout autre nom
    assert vus == [("rr-agent", "rr-agent"), ("readyroom", "readyroom"), ("readyroom", "dcs")]


# --- 3 · le droit -------------------------------------------------------------------------------------------------------------


def test_le_droit(banc):
    donner_un_jeton(banc.db)
    # Aucun droit : refus, rien de posé.
    assert texte(traiter(banc.db, corps(roles=[ROLE_AUTRE]))) == FR["dcs_refus_droit"]
    assert texte(traiter(banc.db, corps(roles=[ROLE_AUTRE], locale="en-GB"))) == EN["dcs_refus_droit"]
    assert banc.db.ordres == [] and banc.db.commits == 0
    # Un message privé (pas de `member`) : refus.
    assert texte(traiter(banc.db, corps(member=False, user_id=ADMIN["id"]))) == FR["dcs_refus_droit"]
    # Une sous-commande inconnue : refus -- l'ancien nom `agent-maj` comme les types d'ordres, hors de la table, aussi.
    for inconnue in ("reboot", "agent-maj", "agent-version"):
        assert texte(traiter(banc.db, corps(inconnue, user_id=ADMIN["id"]))) == FR["dcs_refus_droit"], inconnue
    assert banc.db.ordres == []
    # Un administrateur de la Ready Room ; le bit 8 de `permissions` (avec d'autres bits) ; un rôle qui a `agent.pilot`.
    for b in (corps(user_id=ADMIN["id"]), corps(permissions=str((1 << 3) | (1 << 5))), corps(roles=[ROLE_AUTRE, ROLE_PILOTE_AGENT])):
        assert texte(traiter(banc.db, b)) == FR["dcs_pose"].replace("{ordre}", FR["dcs_rrlog"])
    assert len(banc.db.ordres) == 3
    # Des permissions sans le bit 8, vides ou illisibles : pas administrateur.
    for permissions in ("0", str(1 << 5), "", None, "pas un entier"):
        assert texte(traiter(banc.db, corps(permissions=permissions))) == FR["dcs_refus_droit"], permissions
    assert len(banc.db.ordres) == 3
    # Strict : seule une chaîne de chiffres ASCII seuls se lit. « -1 » (tous les bits), « 8 » avec une espace, « 1_0 »
    # (que `int()` lirait 10, bit 8 compris), un chiffre non ASCII, un entier JSON : refus.
    for permissions in ("-1", " 8", "8 ", "1_0", "+8", "\u0668", 8):
        assert texte(traiter(banc.db, corps(permissions=permissions))) == FR["dcs_refus_droit"], permissions
    assert len(banc.db.ordres) == 3
    assert texte(traiter(banc.db, corps(permissions="8"))) == FR["dcs_pose"].replace("{ordre}", FR["dcs_rrlog"])
    assert len(banc.db.ordres) == 4


# --- 4 · sans jeton -----------------------------------------------------------------------------------------------------------


def test_sans_jeton_actif(banc):
    donner_un_jeton(banc.db, revoque=True)
    assert texte(traiter(banc.db, corps(user_id=ADMIN["id"]))) == FR["dcs_sans_jeton"]
    assert texte(traiter(banc.db, corps(user_id=ADMIN["id"], locale="en-US"))) == EN["dcs_sans_jeton"]
    assert banc.db.ordres == [] and banc.suivis == []


# --- 5 · la pose --------------------------------------------------------------------------------------------------------------


def test_pose_reussie(banc):
    donner_un_jeton(banc.db)
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    avant = agent_ordres.generation()
    rep = traiter(banc.db, corps("maj", permissions="8", nick="Hunter [KHR]", global_name="Hunter"))
    assert rep == {"type": 4, "data": {"flags": 64, "content": "Vérifier les mises à jour : ordre posé, en attente de l'agent."}}
    [o] = banc.db.ordres
    assert (o.type, o.etat, o.source, o.par_id, o.par_nom, o.emis_le) == ("agent-maj", "pose", "discord", MEMBRE_ID, "Hunter [KHR]", T0)
    assert len(o.id) == 36 and agent_ordres.generation() == avant + 1       # l'agent est réveillé
    assert [(j.action, j.objet, j.par_id, j.lignes) for j in banc.db.journal] == [("agent.ordre.pose", "agent-maj", int(MEMBRE_ID), [])]
    assert banc.db.commits == 1
    # Le pseudo du serveur d'abord, puis le nom affiché, puis le nom d'utilisateur.
    traiter(banc.db, corps(permissions="8", nick=None, global_name="Hunter"))
    traiter(banc.db, corps(permissions="8", nick=None, global_name=None, username="hunter42"))
    assert [x.par_nom for x in banc.db.ordres] == ["Hunter [KHR]", "Hunter", "hunter42"]
    # Le suivi est lancé avec l'identifiant de l'ordre, son type, le jeton d'interaction et la langue.
    assert banc.suivis[0] == (o.id, "agent-maj", JETON_INTERACTION, "fr")


def test_pose_version_et_anglais(banc):
    donner_un_jeton(banc.db, annonce_version="RRA-V1.7.0", annonce_le=T0 - timedelta(hours=3))
    unix = int((T0 - timedelta(hours=3)).timestamp())
    rep = traiter(banc.db, corps("version", permissions="8", locale="en-US"))
    assert texte(rep) == ("Read the agent version: order posted, waiting for the agent.\n"
                          f"Last version announced: RRA-V1.7.0, <t:{unix}:f>.")
    assert banc.suivis[0][1:] == ("agent-version", JETON_INTERACTION, "en")
    # Sans annonce : une seule ligne ; les deux autres ordres n'ajoutent jamais la ligne de version.
    banc.db.jetons.clear()
    donner_un_jeton(banc.db)
    assert "\n" not in texte(traiter(banc.db, corps("version", permissions="8")))
    banc.db.jetons.clear()
    donner_un_jeton(banc.db, annonce_version="RRA-V1.7.0", annonce_le=T0)
    assert "\n" not in texte(traiter(banc.db, corps("rrlog", permissions="8")))


def test_journal_seulement_avec_un_profil(banc):
    donner_un_jeton(banc.db)
    # Sans profil (jamais connecté) : l'ordre se pose, la réponse est `dcs_pose`, aucune ligne au journal ; aucun profil créé.
    rep = traiter(banc.db, corps(permissions="8"))
    assert texte(rep).startswith("Envoyer les .rrlog : ordre posé")
    assert len(banc.db.ordres) == 1 and banc.db.journal == [] and banc.db.profils == {}
    assert (banc.db.ordres[0].par_id, banc.db.ordres[0].source) == (MEMBRE_ID, "discord")
    # Avec un profil : une ligne.
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    traiter(banc.db, corps(permissions="8"))
    assert len(banc.db.ordres) == 2 and [j.action for j in banc.db.journal] == ["agent.ordre.pose"]


# --- 6 · le suivi -------------------------------------------------------------------------------------------------------------


class Session:
    """Une session neuve par lecture, fermée aussitôt ; on compte celles qui sont ouvertes."""

    ouvertes = 0

    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        Session.ouvertes += 1
        return self.db

    async def __aexit__(self, *exc):
        Session.ouvertes -= 1


@pytest.fixture
def suivi(monkeypatch, banc):
    """Le suivi sans attente réelle : l'attente avance l'horloge (30 s au plus) et laisse `evolue` changer l'ordre ; les PATCH
    et les sessions s'enregistrent."""
    Session.ouvertes = 0
    appels, attentes = [], []
    etat = SimpleNamespace(evolue=lambda: None, patch=None)

    async def faux_bot(methode, chemin, *, json_body=None):
        appels.append((methode, chemin, json_body))
        if isinstance(etat.patch, Exception):
            raise etat.patch
        return etat.patch if etat.patch is not None or etat.patch is False else SimpleNamespace(status_code=200, text="")

    async def faux_attendre(secondes, depuis=None):
        assert Session.ouvertes == 0            # aucune connexion tenue pendant l'attente
        assert secondes <= agent_discord.SUIVI_ATTENTE
        attentes.append(secondes)
        banc.horloge["t"] += timedelta(seconds=secondes)
        etat.evolue()
        return False

    monkeypatch.setattr(discord_rsvp, "_bot_request", faux_bot)
    monkeypatch.setattr(agent_ordres, "attendre_rendu", faux_attendre)
    monkeypatch.setattr(agent_discord, "AsyncSessionLocal", lambda: Session(banc.db))
    return SimpleNamespace(appels=appels, attentes=attentes, etat=etat, banc=banc)


def ordre_en_base(banc, type="rrlog", etat="pose", **plus):
    o = AgentOrdre(id="3f1c0b1e-0000-4000-8000-000000000001", type=type, etat=etat, emis_le=T0, par_id=MEMBRE_ID,
                   par_nom="Hunter", source="discord", **plus)
    banc.db.ordres.append(o)
    return o


def suivre(o, langue_="fr"):
    asyncio.run(SUIVRE(o.id, o.type, JETON_INTERACTION, langue_))


def rendre(o, statut, detail=None, version=None, quand=None):
    o.etat, o.detail, o.version, o.rendu_le = statut, detail, version, quand or T0


def test_suivi_fait(suivi):
    o = ordre_en_base(suivi.banc, "rrlog", etat="remis", remis_le=T0)
    suivi.etat.evolue = lambda: rendre(o, "fait", "3 fichiers envoyés")
    suivre(o)
    assert suivi.appels == [("PATCH", f"/webhooks/{CLIENT_ID}/{JETON_INTERACTION}/messages/@original",
                             {"content": "Envoyer les .rrlog : fait. 3 fichiers envoyés"})]
    assert suivi.attentes == [30]


def test_suivi_fait_version_et_maj(suivi):
    o = ordre_en_base(suivi.banc, "agent-version", etat="fait", remis_le=T0, detail="a-jour", version="RRA-V1.7.0")
    suivre(o)
    o.type, o.detail = "agent-maj", "installee"
    suivre(o, "en")
    o.type, o.detail = "agent-maj", "un texte de l'agent"
    suivre(o)
    o.type, o.detail, o.version = "agent-version", None, "RRA-V1.7.0"
    suivre(o)
    assert [c[2]["content"] for c in suivi.appels] == [
        "Lire la version de l'agent : fait. RRA-V1.7.0 · À jour",
        "Check for updates: done. Update installed",
        "Vérifier les mises à jour : fait. un texte de l'agent",
        "Lire la version de l'agent : fait. RRA-V1.7.0",
    ]


def test_suivi_fait_sans_resultat_pas_d_espace_final(suivi):
    o = ordre_en_base(suivi.banc, "rrlog", etat="fait", detail=None)
    suivre(o)
    assert suivi.appels[0][2]["content"] == "Envoyer les .rrlog : fait."


def test_suivi_refus_et_echec(suivi):
    o = ordre_en_base(suivi.banc, "rrlog", etat="refuse", detail="serveur occupé")
    suivre(o)
    o.etat, o.detail = "echec", "disque plein"
    suivre(o, "en")
    assert [c[2]["content"] for c in suivi.appels] == ["Envoyer les .rrlog : refusé. serveur occupé", "Send .rrlog files: failed. disque plein"]


def test_suivi_sans_reponse_apres_dix_minutes(suivi):
    o = ordre_en_base(suivi.banc, "rrlog", etat="remis", remis_le=T0 + MIN)       # récupéré à 1 min, jamais rendu
    suivre(o)
    assert [c[2]["content"] for c in suivi.appels] == ["Envoyer les .rrlog : sans réponse. Récupéré, aucun résultat sous 10 min."]
    assert suivi.banc.horloge["t"] - T0 == 11 * MIN                                # 10 min après la remise, pas plus
    assert max(suivi.attentes) <= 30 and len(suivi.appels) == 1


def test_suivi_non_recupere_a_quatorze_minutes(suivi):
    o = ordre_en_base(suivi.banc, "agent-maj", etat="pose")
    suivre(o)
    assert [c[2]["content"] for c in suivi.appels] == ["Vérifier les mises à jour : non récupéré sous 14 min. L'agent n'a pas appelé."]
    assert suivi.banc.horloge["t"] - T0 == 14 * MIN and len(suivi.attentes) == 28  # jamais au-delà de 14 min


def test_suivi_recupere_tard_s_arrete_a_quatorze_minutes(suivi):
    o = ordre_en_base(suivi.banc, "agent-maj", etat="remis", remis_le=T0 + 8 * MIN)    # sans résultat à 14 min, avant les 10 min de la remise
    suivre(o)
    assert [c[2]["content"] for c in suivi.appels] == ["Vérifier les mises à jour : récupéré, aucun résultat au bout de 14 min."]
    assert suivi.banc.horloge["t"] - T0 == 14 * MIN


def test_suivi_texte_sans_resultat_en_anglais():
    assert langue.textes("en")["dcs_sans_resultat"] == "{ordre}: fetched, no result after 14 min."
    assert set(langue.textes("fr")) >= {"dcs_sans_resultat"}


def test_suivi_ordre_purge(suivi):
    o = SimpleNamespace(id="3f1c0b1e-0000-4000-8000-0000000000ff", type="rrlog")
    suivre(o)
    assert suivi.appels == []


def test_suivi_un_patch_en_echec_ne_leve_pas(suivi, caplog):
    caplog.set_level(logging.DEBUG)
    o = ordre_en_base(suivi.banc, "rrlog", etat="fait", detail="ok")
    for patch in (None, SimpleNamespace(status_code=404, text="Unknown Webhook"), RuntimeError("boum " + JETON_INTERACTION)):
        suivi.etat.patch = patch if patch is not None else False
        suivre(o)
    assert len(suivi.appels) == 3                          # aucun nouvel essai
    assert JETON_INTERACTION not in logs_app(caplog)            # ni le jeton, ni son chemin
    assert sum(1 for r in caplog.records if r.name == "app.agent_discord") == 3     # une ligne par échec


def test_le_jeton_d_interaction_n_est_nulle_part_ailleurs(banc, caplog):
    """Il passe à la tâche de suivi ; la base, le journal et les logs ne le voient pas."""
    caplog.set_level(logging.DEBUG)
    donner_un_jeton(banc.db)
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    traiter(banc.db, corps(permissions="8"))
    assert banc.suivis[0][2] == JETON_INTERACTION
    for objet in banc.db.ordres + banc.db.journal:
        assert JETON_INTERACTION not in repr(vars(objet))
    assert JETON_INTERACTION not in logs_app(caplog)


def test_suivi_est_une_tache_gardee(banc, monkeypatch):
    """`taches.lancer`, jamais un `create_task` nu : la tâche vit dans l'ensemble du module jusqu'à sa fin."""
    from app import taches

    donner_un_jeton(banc.db)
    vus = []

    async def suivi_lent(*args):
        vus.append(len(taches._TACHES))

    monkeypatch.setattr(agent_discord, "suivre", suivi_lent)

    async def scenario():
        await agent_discord.traiter(banc.db, corps(permissions="8"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert vus == [1]


# --- 7 · une exception imprévue -----------------------------------------------------------------------------------------------


def test_exception_imprevue(banc, monkeypatch, caplog):
    donner_un_jeton(banc.db)

    async def casse(*a, **k):
        raise RuntimeError("base cassée")

    monkeypatch.setattr(agent_ordres, "poser", casse)
    rep = traiter(banc.db, corps(permissions="8"))
    assert texte(rep) == FR["dcs_erreur"] == "Ordre impossible. Réessaie dans un instant."
    assert banc.db.rollbacks == 1 and banc.db.ordres == [] and banc.suivis == []
    assert texte(traiter(banc.db, corps(permissions="8", locale="en-US"))) == "Order failed to post. Try again in a moment."
    assert JETON_INTERACTION not in logs_app(caplog)


# --- 8 · le masque du jeton dans `_bot_request` -----------------------------------------------------------------------------


@pytest.fixture
def vrai_bot(monkeypatch):
    """Le vrai `_bot_request`, le client httpx doublé : `reponses` est la suite que le faux Discord rend (ou lève)."""
    reel = httpx.AsyncClient
    suite, vus = [], []

    def handler(request):
        vus.append(request.url.path)
        element = suite.pop(0)
        if isinstance(element, Exception):
            raise element
        return element

    monkeypatch.setattr(discord_rsvp.httpx, "AsyncClient", lambda **kw: reel(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "faux-jeton-bot")
    monkeypatch.setattr(discord_rsvp, "_attente_route", {})
    return SimpleNamespace(suite=suite, vus=vus)


CHEMIN = f"/webhooks/{CLIENT_ID}/{JETON_INTERACTION}/messages/@original"
CHEMIN_MASQUE = f"/webhooks/{CLIENT_ID}/***/messages/@original"


def test_journaux_httpx_et_httpcore_a_warning():
    """L'URL d'un PATCH de /rr-agent porte le jeton d'interaction : httpx et httpcore ne l'écrivent pas à INFO."""
    from app.main import _configure_app_logging
    for nom in ("httpx", "httpcore"):
        logging.getLogger(nom).setLevel(logging.NOTSET)
    _configure_app_logging()
    for nom in ("httpx", "httpcore"):
        assert logging.getLogger(nom).getEffectiveLevel() == logging.WARNING, nom


def test_masque_erreur_reseau(vrai_bot, caplog):
    caplog.set_level(logging.DEBUG)
    vrai_bot.suite.append(httpx.ConnectError("boom"))
    assert asyncio.run(discord_rsvp._bot_request("PATCH", CHEMIN, json_body={"content": "x"})) is None
    assert JETON_INTERACTION not in logs_app(caplog)
    assert f"Bot Discord : erreur réseau sur PATCH {CHEMIN_MASQUE} (boom)" in logs_app(caplog)
    assert vrai_bot.vus == [f"/api/v10{CHEMIN}"] or vrai_bot.vus == [CHEMIN]      # la requête, elle, porte bien le jeton


def test_masque_erreur_reseau_dont_le_message_cite_l_adresse(vrai_bot, caplog):
    caplog.set_level(logging.DEBUG)
    vrai_bot.suite.append(httpx.ConnectError(f"échec sur https://discord.com/api/v10{CHEMIN}"))
    asyncio.run(discord_rsvp._bot_request("PATCH", CHEMIN))
    assert JETON_INTERACTION not in logs_app(caplog) and "/webhooks/%s/***/messages/@original" % CLIENT_ID in logs_app(caplog)


def test_masque_429(vrai_bot, caplog):
    caplog.set_level(logging.DEBUG)
    vrai_bot.suite.extend([httpx.Response(429, headers={"Retry-After": "0"}, json={"retry_after": 0}), httpx.Response(200, json={})])
    rep = asyncio.run(discord_rsvp._bot_request("PATCH", CHEMIN, json_body={"content": "x"}))
    assert rep.status_code == 200
    assert JETON_INTERACTION not in logs_app(caplog)
    assert f"Bot Discord : 429 sur PATCH {CHEMIN_MASQUE}, retry après 0.0s" in logs_app(caplog)
    # La clé de limite ne contient pas le jeton (et un chemin de message garde son identifiant remplacé).
    assert not any(JETON_INTERACTION in cle for cle in discord_rsvp._attente_route)
    assert discord_rsvp._cle_route("PATCH", CHEMIN) == f"PATCH /webhooks/{CLIENT_ID}/***/messages/{{m}}"


def test_masque_jeton_du_bot_absent(vrai_bot, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "")
    assert asyncio.run(discord_rsvp._bot_request("PATCH", CHEMIN)) is None
    assert JETON_INTERACTION not in logs_app(caplog)
    assert f"Bot Discord : jeton absent, PATCH {CHEMIN_MASQUE} non envoyé" in logs_app(caplog)


def test_masque_ne_touche_pas_les_autres_chemins(vrai_bot, caplog):
    caplog.set_level(logging.DEBUG)
    vrai_bot.suite.append(httpx.ConnectError("boom"))
    asyncio.run(discord_rsvp._bot_request("PATCH", "/channels/123/messages/456"))
    assert "Bot Discord : erreur réseau sur PATCH /channels/123/messages/456 (boom)" in logs_app(caplog)
    assert discord_rsvp._cle_route("PATCH", "/channels/123/messages/456") == "PATCH /channels/123/messages/{m}"
    assert discord_rsvp._masquer("/channels/1/messages/2") == "/channels/1/messages/2"
    assert discord_rsvp._masquer("/webhooks/1") == "/webhooks/1"
    assert discord_rsvp._masquer("/applications/9/guilds/8/commands") == "/applications/9/guilds/8/commands"


# --- Le réveil des résultats --------------------------------------------------------------------------------------------------


def test_reveil_des_resultats():
    """`signaler_rendu` réveille `attendre_rendu` ; `signaler` (la pose d'un ordre) ne le réveille pas, et inversement."""

    async def plus_tard(f):
        await asyncio.sleep(0.05)
        f()

    async def scenario():
        rendu_, _ = await asyncio.gather(agent_ordres.attendre_rendu(5), plus_tard(agent_ordres.signaler_rendu))
        assert rendu_ is True
        rendu_, _ = await asyncio.gather(agent_ordres.attendre_rendu(0.2), plus_tard(agent_ordres.signaler))
        assert rendu_ is False
        pose, _ = await asyncio.gather(agent_ordres.attendre(0.2), plus_tard(agent_ordres.signaler_rendu))
        assert pose is False
        # Un signal arrivé entre la lecture et l'attente n'est pas perdu.
        g = agent_ordres.generation_rendu()
        agent_ordres.signaler_rendu()
        assert await agent_ordres.attendre_rendu(5, g) is True
        assert await agent_ordres.attendre_rendu(0.05, agent_ordres.generation_rendu()) is False
        assert agent_ordres._attentes_rendu == set() and agent_ordres._attentes == set()

    asyncio.run(scenario())


# --- 9 · `statut` ------------------------------------------------------------------------------------------------------------

ROLE_APPLI = "800000000000000003"


def donner_un_etat(banc, instances, vu_il_y_a=timedelta(seconds=12)):
    """Un jeton et sa ligne d'état, reçue `vu_il_y_a` avant T0."""
    donner_un_jeton(banc.db)
    vu = T0 - vu_il_y_a
    banc.db.etats = [SimpleNamespace(jeton_id=banc.db.jetons[-1].id, vu_le=vu, recu_le=vu, releve_le=vu,
                                     instances=instances)]


def une(cle, etat="en-cours", nom=None, mission=None, joueurs=None, minutes=None, avant=timedelta(seconds=12)):
    depuis = None if minutes is None else (T0 - avant - minutes * MIN).isoformat()
    return {"cle": cle, "nom": nom, "etat": etat, "depuis": depuis, "mission": mission, "joueurs": joueurs}


def statut(db, **plus):
    plus.setdefault("roles", [ROLE_APPLI])
    rep = traiter(db, corps("statut", **plus))
    return texte(rep), rep


def test_statut_le_membre_de_l_application(banc):
    banc.db.capacites |= {(ROLE_APPLI, "app.access")}
    donner_un_etat(banc, [
        une("b", "dcs-arrete", nom="Essais de missions", minutes=3 * 24 * 60),
        une("a", nom="Campagne Caucase", mission="Foothold Caucasus", joueurs=7, minutes=134),
    ])
    contenu, rep = statut(banc.db)
    assert contenu.split("\n") == [
        "État serveur : OK · relevé il y a 12 s",
        "Instances démarrées : 1 / 2 · Missions démarrées : 1 / 1 · Missions en pause : 0 / 1 · Joueurs : 7",
        "- **Campagne Caucase** : En cours · Foothold Caucasus · 2 h 14 · 7 joueurs",
        "- **Essais de missions** : DCS arrêté · 3 j",
    ]
    assert rep["data"]["allowed_mentions"] == {"parse": []}
    # Aucun ordre, aucun suivi, rien au journal, aucune écriture.
    assert banc.db.ordres == [] and banc.suivis == [] and banc.db.journal == [] and banc.db.commits == 0
    contenu, _ = statut(banc.db, locale="en-US")
    assert contenu.split("\n")[0] == "Server status: OK · read 12 s ago"
    assert contenu.split("\n")[2] == "- **Campagne Caucase**: Running · Foothold Caucasus · 2 h 14 · 7 players"
    assert contenu.endswith("DCS stopped · 3 d")
    # Sans accès (ni à l'application, ni au pilotage) : refus ; en message privé : le refus d'aujourd'hui.
    assert statut(banc.db, roles=[ROLE_AUTRE])[0] == FR["dcs_statut_refus"]
    assert statut(banc.db, roles=[ROLE_AUTRE], locale="en-GB")[0] == EN["dcs_statut_refus"]
    assert statut(banc.db, member=False, user_id=ADMIN["id"])[0] == FR["dcs_refus_droit"]
    # Ce membre sur `rrlog` : le refus d'avant.
    assert texte(traiter(banc.db, corps("rrlog", roles=[ROLE_APPLI]))) == FR["dcs_refus_droit"]
    # Qui pilote l'agent lit aussi : l'administrateur, le bit 8, le rôle `agent.pilot`.
    for plus in ({"user_id": ADMIN["id"], "roles": []}, {"permissions": "8", "roles": []}, {"roles": [ROLE_PILOTE_AGENT]}):
        assert statut(banc.db, **plus)[0].startswith("État serveur : OK"), plus
    assert banc.db.ordres == []


def test_statut_injoignable_non_transmis_sans_jeton(banc):
    banc.db.capacites |= {(ROLE_APPLI, "app.access")}
    assert statut(banc.db)[0] == FR["dcs_statut_sans_jeton"]
    donner_un_jeton(banc.db)
    assert statut(banc.db)[0] == FR["dcs_statut_non_transmis"]
    assert statut(banc.db, locale="en-US")[0] == EN["dcs_statut_non_transmis"]
    banc.db.jetons.clear()
    donner_un_etat(banc, [une("a", nom="Principal", joueurs=1, avant=10 * MIN)], vu_il_y_a=10 * MIN)
    unix = int((T0 - 10 * MIN).timestamp())
    assert statut(banc.db)[0].split("\n") == [
        f"État serveur : injoignable · dernier état reçu <t:{unix}:f>",
        "- **Principal** : En cours · 1 joueur",
    ]
    # Aucune instance : le texte, après les comptes ; un « / y » nul ne s'écrit pas.
    banc.db.jetons.clear()
    donner_un_etat(banc, [])
    assert statut(banc.db)[0].split("\n")[1:] == [
        "Instances démarrées : 0 · Missions démarrées : 0 · Missions en pause : 0 · Joueurs : 0", FR["dcs_statut_aucune"]]


def test_statut_noms_echappes_et_message_borne(banc):
    banc.db.capacites |= {(ROLE_APPLI, "app.access")}
    donner_un_etat(banc, [une("a", nom="*a*_b_@everyone", mission="x|y~z>`w\\\nligne")])
    contenu, rep = statut(banc.db)
    assert contenu.split("\n")[2] == "- **\\*a\\*\\_b\\_@everyone** : En cours · x\\|y\\~z\\>\\`w\\\\ ligne"
    assert rep["data"]["allowed_mentions"] == {"parse": []}
    banc.db.jetons.clear()
    donner_un_etat(banc, [une(f"s{i:02d}", nom="n" * 100, mission="m" * 100, joueurs=2) for i in range(32)])
    contenu, _ = statut(banc.db)
    lignes = contenu.split("\n")
    assert len(contenu) <= 2000
    gardees = len(lignes) - 3
    assert gardees >= 1 and lignes[-1] == FR["dcs_statut_reste"].replace("{n}", str(32 - gardees))
    assert all(ligne.endswith("2 joueurs") for ligne in lignes[2:-1])          # jamais une ligne coupée
    assert len(contenu) + len(lignes[2]) + 1 > 2000                            # aucune ligne de trop n'est retirée


def test_statut_lien_masque_echappe_et_texte_du_reste(banc):
    banc.db.capacites |= {(ROLE_APPLI, "app.access")}
    donner_un_etat(banc, [une("a", nom="Principal", mission="[Rejoindre](https://exemple.invalid)")])
    contenu, _ = statut(banc.db)
    assert contenu.split("\n")[2] == "- **Principal** : En cours · \\[Rejoindre\\](https://exemple.invalid)"
    assert (FR["dcs_statut_reste"], EN["dcs_statut_reste"]) == ("… et {n} de plus", "… and {n} more")


def test_statut_erreur_imprevue(banc, monkeypatch, caplog):
    banc.db.capacites |= {(ROLE_APPLI, "app.access")}
    donner_un_jeton(banc.db)

    async def casse(*a, **k):
        raise RuntimeError("base cassée")

    monkeypatch.setattr(agent_etat, "vue", casse)
    assert statut(banc.db)[0] == FR["dcs_statut_erreur"] == "État indisponible. Réessaie dans un instant."
    assert statut(banc.db, locale="en-US")[0] == "Status unavailable. Try again in a moment."
    assert banc.db.rollbacks == 2 and banc.db.ordres == [] and banc.suivis == []
    assert JETON_INTERACTION not in logs_app(caplog)

