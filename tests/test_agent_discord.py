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

from app import agent, agent_discord, agent_etat, agent_ordres, connexion_secours, discord_rsvp, langue
from app.auth import invalidate_app_access_cache
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentOrdre, Profile
from test_agent_ordres import ADMIN, T0, FausseBase, TestClient, donner_un_jeton, serveur_dcs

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


async def _un_seul_serveur():
    return False


# --- 1 · la commande et son enregistrement ------------------------------------------------------------------------------------


def test_commande_dcs_et_enregistrement(monkeypatch):
    c = agent_discord.commande_dcs()
    assert (c["name"], c["type"]) == ("rr-agent", 1)
    assert c["description"] == "DCS server: status, missions, agent orders" and c["description_localizations"] == {"fr": "Serveur DCS : état, missions, ordres à l'agent"}
    assert [(o["type"], o["name"]) for o in c["options"]] == [(1, "statut"), (1, "missions"), (1, "rrlog"), (1, "maj"), (1, "version")]
    # Avant : la table portait aussi `"version": "agent-version"` ; `version` ne pose plus d'ordre.
    assert agent_discord.SOUS_COMMANDES == {"rrlog": "rrlog", "maj": "agent-maj"}
    assert agent_discord.SOUS_VERSION == "version"
    # Discord ne pose ni le diagnostic, ni les ordres de mission, ni (avant : il le posait) `agent-version`.
    # Lot « La pause automatique » : ni le réglage de la pause, qui se règle au Centre.
    # Lot « rr-v2.0.1+48 » : Discord n'arrête pas la machine (avant : `TYPES` n'avait pas les deux ordres de machine).
    assert set(agent_discord.SOUS_COMMANDES.values()) == (
        set(agent_ordres.TYPES) - {"diagnostic", "agent-version", "pause-auto"} - set(agent_ordres.TYPES_MISSION)
        - {agent_ordres.TYPE_DEPOSER} - set(agent_ordres.TYPES_MACHINE))      # lot « rr-v2.0.1+47 » : Discord ne dépose pas
    assert [o["description"] for o in c["options"]] == [
        "DCS server status", "Control the server's missions", "Send .rrlog files", "Check for updates",
        "Agent version, by instance"]      # avant : "Read the agent version"
    assert [o["description_localizations"]["fr"] for o in c["options"]] == [
        "État du serveur DCS", "Piloter les missions du serveur", "Envoyer les .rrlog", "Vérifier les mises à jour",
        "Version de l'agent, instance par instance"]      # avant : "Lire la version de l'agent"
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
    monkeypatch.setattr(connexion_secours, "_plusieurs_serveurs", _un_seul_serveur)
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
    monkeypatch.setattr(connexion_secours, "_plusieurs_serveurs", _un_seul_serveur)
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
    monkeypatch.setattr(connexion_secours, "_plusieurs_serveurs", _un_seul_serveur)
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
    assert banc.suivis[0] == (o.id, "agent-maj", JETON_INTERACTION, "fr", None)


def test_version_repond_sans_poser_et_en_anglais(banc, monkeypatch):
    """Avant (`test_pose_version_et_anglais`) : un ordre `agent-version` posé, « {ordre}: order posted… », la dernière version
    annoncée et un suivi. Désormais : la réponse immédiate, sans ordre ni suivi (le détail est dans `test_agent_versions`)."""
    donner_un_jeton(banc.db, annonce_version="RRA-V1.7.0", annonce_le=T0 - timedelta(hours=3))

    async def lire(db, jeton, designee, maintenant):
        return {"situation": "sans-designee", "delai": None, "instances": None, "instances_vu_le": None, "passage": None}

    async def designee(db, serveur_id):
        return None

    monkeypatch.setattr(agent_discord.agent_versions, "lire", lire)
    monkeypatch.setattr(agent_discord.agent_mod, "version_designee", designee)
    rep = traiter(banc.db, corps("version", permissions="8", locale="en-US"))
    assert texte(rep) == ("On the server: RRA-V1.7.0 · no designated version\n"
                          "Versions by instance: agent RRA-V1.11.0 or later required.\nAgent never listening")
    assert rep["data"]["allowed_mentions"] == {"parse": []}
    assert banc.db.ordres == [] and banc.suivis == [] and banc.db.commits == 0 and banc.db.journal == []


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


def test_suivi_fait_maj(suivi):
    """Avant (`test_suivi_fait_version_et_maj`) : aussi « Lire la version de l'agent : fait. RRA-V1.7.0 · À jour » ; Discord ne
    pose plus `agent-version`, son résultat n'a plus de forme."""
    o = ordre_en_base(suivi.banc, "agent-maj", etat="fait", remis_le=T0, detail="installee")
    suivre(o, "en")
    o.detail = "un texte de l'agent"
    suivre(o)
    assert [c[2]["content"] for c in suivi.appels] == [
        "Check for updates: done. Update installed",
        "Vérifier les mises à jour : fait. un texte de l'agent",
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


# --- 10 · plusieurs serveurs (lot « Plusieurs serveurs DCS : Discord ») -----------------------------------------------------

SANS_MENTION = {"parse": []}


def serveur(db, nom, ident=None, *, jeton=True, retire=False, **plus):
    """Un serveur au registre, avec son jeton actif sauf `jeton=False`."""
    ident = ident or len(db.serveurs) + 1
    db.serveurs.append(serveur_dcs(ident, nom=nom, retire_le=T0 if retire else None))
    if jeton:
        donner_un_jeton(db, serveur_id=ident, **plus)


def ordre(sous="rrlog", nom=None, **k):
    """Une interaction d'ordre d'un administrateur, avec l'option `serveur` quand `nom` est donné."""
    b = corps(sous, permissions="8", **k)
    if nom is not None:
        b["data"]["options"][0]["options"] = [{"type": 3, "name": "serveur", "value": nom}]
    return b


def frappe(tape="", sous="rrlog", **k):
    """La frappe de l'option `serveur` (type 4)."""
    b = corps(sous, **k)
    b["type"] = 4
    b["data"]["options"][0]["options"] = [{"type": 3, "name": "serveur", "value": tape, "focused": True}]
    return b


def completer(db, body):
    rep = asyncio.run(agent_discord.completer(db, body))
    assert rep["type"] == 8 and set(rep["data"]) == {"choices"}
    assert all(c["name"] == c["value"] for c in rep["data"]["choices"])
    return [c["value"] for c in rep["data"]["choices"]]


def test_la_commande_a_un_et_a_deux_serveurs():
    un, deux_ = agent_discord.commande_dcs(), agent_discord.commande_dcs(True)
    assert un == agent_discord.commande_dcs(False) and not any("options" in o for o in un["options"])
    option = {"type": 3, "name": "serveur", "description": "Target DCS server",
              "description_localizations": {"fr": "Serveur DCS visé"}, "required": True, "autocomplete": True}
    assert [o.get("options") for o in deux_["options"]] == [None, None, [option], [option], [option]]
    assert deux_["options"][:2] == un["options"][:2]          # ni `statut` ni `missions` n'ont d'option
    assert [{k: v for k, v in o.items() if k != "options"} for o in deux_["options"]] == un["options"]
    assert {k: v for k, v in deux_.items() if k != "options"} == {k: v for k, v in un.items() if k != "options"}


def _declarations(monkeypatch, db):
    """Un Discord factice et la base `db` derrière `AsyncSessionLocal` ; rend les appels `(méthode, corps)`."""
    appels = []

    async def faux(methode, chemin, *, json_body=None):
        assert Session.ouvertes == 0             # la session est fermée avant l'appel à Discord
        appels.append((methode, json_body))
        return SimpleNamespace(status_code=200, text="", json=lambda: [])

    Session.ouvertes = 0
    monkeypatch.setattr(discord_rsvp, "_bot_request", faux)
    monkeypatch.setattr(connexion_secours, "AsyncSessionLocal", lambda: Session(db))
    return appels


@pytest.mark.parametrize("noms, plusieurs", [([], False), (["Alpha"], False), (["Alpha", "Bravo"], True)])
def test_la_declaration_suit_le_nombre_de_serveurs(banc, monkeypatch, noms, plusieurs):
    for nom in noms:
        serveur(banc.db, nom)
    serveur(banc.db, "Retiré", ident=9, jeton=False, retire=True)     # un serveur retiré ne compte pas
    appels = _declarations(monkeypatch, banc.db)
    asyncio.run(connexion_secours.enregistrer_commande())
    assert [m for m, _ in appels] == ["POST", "POST", "GET"]
    assert appels[1][1] == agent_discord.commande_dcs(plusieurs)
    appels.clear()
    asyncio.run(connexion_secours.redeclarer_commande_agent())        # `/rr-agent` seule, sans toucher à `dcs`
    assert appels == [("POST", agent_discord.commande_dcs(plusieurs))]


def test_la_declaration_base_illisible(banc, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    appels = _declarations(monkeypatch, banc.db)

    def casse():
        raise RuntimeError("base injoignable")

    monkeypatch.setattr(connexion_secours, "AsyncSessionLocal", casse)
    asyncio.run(connexion_secours.enregistrer_commande())
    assert [(m, b and b["name"]) for m, b in appels] == [("POST", "readyroom"), ("GET", None)]
    assert logs_app(caplog).count("nombre de serveurs illisible") == 1
    appels.clear()
    asyncio.run(connexion_secours.redeclarer_commande_agent())        # ne lève pas, ne déclare rien
    assert appels == []


def test_la_frappe_droit_et_filtre(banc):
    for nom in ("Essai Alpha", "Essai B", "Straße"):
        serveur(banc.db, nom)
    serveur(banc.db, "Essai retiré", jeton=False, retire=True)
    admin = {"permissions": "8"}
    assert completer(banc.db, frappe("", **admin)) == ["Essai Alpha", "Essai B", "Straße"]
    assert completer(banc.db, frappe("  ESSAI ", **admin)) == ["Essai Alpha", "Essai B"]
    assert completer(banc.db, frappe("STRASSE", **admin)) == ["Straße"]
    assert completer(banc.db, frappe("zulu", **admin)) == []
    assert completer(banc.db, frappe(roles=[ROLE_PILOTE_AGENT])) == ["Essai Alpha", "Essai B", "Straße"]
    assert completer(banc.db, frappe(user_id=ADMIN["id"])) == ["Essai Alpha", "Essai B", "Straße"]
    assert completer(banc.db, frappe(roles=[ROLE_AUTRE])) == []
    assert completer(banc.db, frappe(member=False, user_id=ADMIN["id"])) == []
    assert banc.db.commits == 0 and banc.db.ordres == []


def test_la_frappe_vingt_cinq_au_plus(banc):
    for n in range(1, 27):
        serveur(banc.db, f"Essai {n:02d}", jeton=False)
    assert completer(banc.db, frappe(permissions="8")) == [f"Essai {n:02d}" for n in range(1, 26)]


def test_la_frappe_ne_leve_jamais(banc, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)

    async def casse(*a, **k):
        raise RuntimeError("base cassée")

    monkeypatch.setattr(agent, "serveurs", casse)
    assert completer(banc.db, frappe(permissions="8")) == []
    assert banc.db.rollbacks == 1 and "complétion impossible" in logs_app(caplog)
    assert JETON_INTERACTION not in logs_app(caplog)


def test_la_frappe_au_routage(monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", "00" * 32)
    monkeypatch.setattr(discord_rsvp, "verify_signature", lambda *a: True)

    async def faux(db, body):
        return {"type": 8, "data": {"choices": [{"name": "Essai B", "value": "Essai B"}]}}

    monkeypatch.setattr(agent_discord, "completer", faux)

    async def _db():
        return None

    app.dependency_overrides[get_db] = _db
    try:
        client = TestClient(app, follow_redirects=False)
        entetes = {"X-Signature-Ed25519": "00", "X-Signature-Timestamp": "1"}
        r1 = client.post("/discord/interactions", json=frappe(), headers=entetes)
        r2 = client.post("/discord/interactions", json=frappe(nom="readyroom"), headers=entetes)
    finally:
        app.dependency_overrides.clear()
    assert r1.json()["data"]["choices"] == [{"name": "Essai B", "value": "Essai B"}]
    assert r2.json() == {"type": 8, "data": {"choices": []}}


@pytest.mark.parametrize("noms, recu, cle", [
    ([], None, "dcs_sans_jeton"), ([], "Alpha", "dcs_sans_jeton"),
    (["Alpha"], "Zulu", "dcs_serveur_inconnu"),
    (["Alpha", "Bravo"], None, "dcs_serveur_a_preciser"), (["Alpha", "Bravo"], "   ", "dcs_serveur_a_preciser"),
    (["Alpha", "Bravo"], "Zulu", "dcs_serveur_inconnu"), (["Alpha", "Bravo"], "Alph", "dcs_serveur_inconnu"),
])
def test_ordre_refuse_selon_l_option(banc, noms, recu, cle):
    for nom in noms:
        serveur(banc.db, nom)
    assert traiter(banc.db, ordre(nom=recu)) == {"type": 4, "data": {"flags": 64, "content": FR[cle]}}
    assert texte(traiter(banc.db, ordre(nom=recu, locale="en-US"))) == EN[cle]
    assert banc.db.ordres == [] and banc.suivis == [] and banc.db.commits == 0


@pytest.mark.parametrize("recu", [None, "", "Alpha", "  aLPHA "])
def test_ordre_a_un_serveur_inchange(banc, recu):
    serveur(banc.db, "Alpha")
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    rep = traiter(banc.db, ordre(nom=recu))
    assert rep == {"type": 4, "data": {"flags": 64, "content": "Envoyer les .rrlog : ordre posé, en attente de l'agent."}}
    [o] = banc.db.ordres
    assert o.serveur_id == 1 and [j.objet for j in banc.db.journal] == ["rrlog"]
    assert banc.suivis == [(o.id, "rrlog", JETON_INTERACTION, "fr", None)]


def test_le_nom_d_un_serveur_retire_ne_va_pas_au_restant(banc):
    serveur(banc.db, "Alpha")
    serveur(banc.db, "Essai B", jeton=False, retire=True)
    assert texte(traiter(banc.db, ordre(nom="Essai B"))) == FR["dcs_serveur_inconnu"]
    assert banc.db.ordres == []


def test_ordre_au_bon_serveur(banc):
    serveur(banc.db, "Alpha", annonce_version="RRA-V1.0.0", annonce_le=T0 - MIN)
    serveur(banc.db, "Essai B", annonce_version="RRA-V2.0.0", annonce_le=T0)
    serveur(banc.db, "Sans jeton", jeton=False)
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    # Avant : `version` posait l'ordre `agent-version` (« Lire la version de l'agent · Essai B : ordre posé… ») ; l'option
    # `serveur` se vérifie ici sur `maj`.
    rep = traiter(banc.db, ordre("maj", " essai b "))
    assert rep == {"type": 4, "data": {
        "flags": 64, "allowed_mentions": SANS_MENTION,
        "content": "Vérifier les mises à jour · Essai B : ordre posé, en attente de l'agent.",
    }}
    [o] = banc.db.ordres
    assert o.serveur_id == 2 and banc.db.commits == 1
    assert [j.objet for j in banc.db.journal] == ["agent-maj · Essai B"]
    assert banc.suivis == [(o.id, "agent-maj", JETON_INTERACTION, "fr", "Essai B")]
    assert texte(traiter(banc.db, ordre(nom="Alpha", locale="en-US"))) == (
        "Send .rrlog files · Alpha: order posted, waiting for the agent.")
    assert banc.db.ordres[1].serveur_id == 1
    # Le serveur visé n'a pas de jeton actif : rien, même quand les autres en ont.
    assert texte(traiter(banc.db, ordre(nom="Sans jeton"))) == FR["dcs_sans_jeton"]
    assert len(banc.db.ordres) == 2


def test_le_nom_est_echappe(banc):
    serveur(banc.db, "Essai_*B*")
    serveur(banc.db, "Alpha")
    assert texte(traiter(banc.db, ordre(nom="essai_*b*"))).startswith("Envoyer les .rrlog · Essai\\_\\*B\\* : ")


@pytest.mark.parametrize("langue_, statut, detail, attendu", [
    ("fr", "fait", "3 fichiers", "Envoyer les .rrlog · Essai B : fait. 3 fichiers"),
    ("en", "echec", "disk full", "Send .rrlog files · Essai B: failed. disk full"),
    ("fr", "refuse", "Serveur retiré.", "Envoyer les .rrlog · Essai B : refusé. Serveur retiré."),
])
def test_suivi_nomme_le_serveur(suivi, langue_, statut, detail, attendu):
    o = ordre_en_base(suivi.banc, "rrlog", etat=statut, detail=detail)
    asyncio.run(SUIVRE(o.id, o.type, JETON_INTERACTION, langue_, "Essai B"))
    assert [c[2] for c in suivi.appels] == [{"content": attendu, "allowed_mentions": SANS_MENTION}]


@pytest.mark.parametrize("etat_, plus, attendu", [
    ("remis", {"remis_le": T0}, "Envoyer les .rrlog · Essai B : sans réponse. Récupéré, aucun résultat sous 10 min."),
    ("remis", {"remis_le": T0 + 8 * MIN}, "Envoyer les .rrlog · Essai B : récupéré, aucun résultat au bout de 14 min."),
    ("pose", {}, "Envoyer les .rrlog · Essai B : non récupéré sous 14 min. L'agent n'a pas appelé."),
])
def test_suivi_sans_resultat_nomme_le_serveur(suivi, etat_, plus, attendu):
    o = ordre_en_base(suivi.banc, "rrlog", etat=etat_, **plus)
    asyncio.run(SUIVRE(o.id, o.type, JETON_INTERACTION, "fr", "Essai B"))
    assert [c[2]["content"] for c in suivi.appels] == [attendu]


def statut_complet(db, **k):
    rep = traiter(db, corps("statut", permissions="8", **k))
    assert rep["data"]["allowed_mentions"] == SANS_MENTION
    return texte(rep)


def etat_de(db, serveur_id, instances):
    jeton = next(j for j in db.jetons if j.serveur_id == serveur_id)
    db.etats.append(SimpleNamespace(
        jeton_id=jeton.id, vu_le=T0, recu_le=T0, releve_le=T0, etat_id=f"e{serveur_id}",
        instances=[{"cle": f"i{n:03d}", "nom": f"Instance {serveur_id}-{n:03d}", "etat": "dcs-arrete", "mission": None,
                    "depuis": None, "joueurs": None} for n in range(instances)]))


def test_statut_a_deux_serveurs(banc):
    serveur(banc.db, "Essai_A")
    serveur(banc.db, "Essai B", jeton=False)
    serveur(banc.db, "Retiré", jeton=False, retire=True)
    etat_de(banc.db, 1, 1)
    blocs = statut_complet(banc.db).split("\n\n")
    assert len(blocs) == 2
    assert blocs[0].split("\n")[0] == "**Essai\\_A**" and blocs[0].split("\n")[-1] == "- **Instance 1-000** : DCS arrêté"
    assert blocs[1] == "**Essai B**\n" + FR["dcs_statut_sans_jeton"]
    assert statut_complet(banc.db, locale="en-US").endswith("**Essai B**\n" + EN["dcs_statut_sans_jeton"])
    # Aucun jeton nulle part : chaque serveur garde son bloc.
    for j in banc.db.jetons:
        j.revoque_le = T0
    assert statut_complet(banc.db) == "\n\n".join(
        f"**{nom}**\n{FR['dcs_statut_sans_jeton']}" for nom in ("Essai\\_A", "Essai B"))


def test_statut_borne_sans_perdre_un_serveur(banc):
    for nom in ("Alpha", "Bravo", "Charlie"):
        serveur(banc.db, nom)
    etat_de(banc.db, 1, 60)
    etat_de(banc.db, 2, 3)
    etat_de(banc.db, 3, 60)
    message = statut_complet(banc.db)
    assert len(message) <= agent_discord.MESSAGE_MAX
    blocs = message.split("\n\n")
    assert [b.split("\n")[0] for b in blocs] == ["**Alpha**", "**Bravo**", "**Charlie**"]
    montrees = [b.count("- **Instance") for b in blocs]
    assert montrees[1] == 3 and "de plus" not in blocs[1]             # le serveur qui en montre peu les garde
    assert montrees[0] - montrees[2] in (0, 1)                        # à égalité, le dernier perd d'abord
    for bloc, total in ((blocs[0], 60), (blocs[2], 60)):
        lignes = bloc.split("\n")
        assert lignes[-1] == f"… et {total - bloc.count('- **Instance')} de plus"       # son propre compte
        assert all(x.endswith(" : DCS arrêté") for x in lignes if x.startswith("- "))    # aucune ligne coupée


def test_statut_trop_de_serveurs(banc):
    """Plus d'instance à retirer et le message dépasse encore : les derniers blocs partent, leur nombre est dit."""
    for n in range(1, 61):
        serveur(banc.db, f"Essai {n:02d}", jeton=False)
    message = statut_complet(banc.db)
    assert len(message) <= agent_discord.MESSAGE_MAX
    *blocs, reste = message.split("\n\n")
    assert reste == f"… et {60 - len(blocs)} de plus" and blocs
    assert all(b == f"**Essai {n:02d}**\n{FR['dcs_statut_sans_jeton']}" for n, b in enumerate(blocs, 1))
    assert len(message) + len(blocs[0]) + 2 > agent_discord.MESSAGE_MAX          # pas un bloc retiré de trop


# --- 11 · la déclaration de `/rr-agent` n'est jamais périmée (lot « Plusieurs serveurs DCS : Discord ») --------------------


def test_un_serveur_ajoute_pendant_le_post_de_readyroom(banc, monkeypatch):
    serveur(banc.db, "Alpha")
    _declarations(monkeypatch, banc.db)
    recues = []

    async def faux(methode, chemin, *, json_body=None):
        if json_body and json_body["name"] == "readyroom":
            serveur(banc.db, "Bravo")
        elif json_body:
            recues.append(json_body)
        return SimpleNamespace(status_code=200, text="", json=lambda: [])

    monkeypatch.setattr(discord_rsvp, "_bot_request", faux)
    asyncio.run(connexion_secours.enregistrer_commande())
    assert recues == [agent_discord.commande_dcs(True)]


def test_deux_redeclarations_ensemble(banc, monkeypatch):
    """La première est retenue pendant son `POST` tandis qu'un serveur s'ajoute : la dernière déclaration reçue suit le
    nombre final. Joué dans deux boucles de suite : le verrou, qui a fait attendre dans la première, sert dans la seconde."""
    serveur(banc.db, "Alpha")
    _declarations(monkeypatch, banc.db)

    async def scenario():
        del banc.db.serveurs[1:]
        recues, parties = [], []
        en_cours, liberer = asyncio.Event(), asyncio.Event()

        async def faux(methode, chemin, *, json_body=None):
            parties.append(json_body)
            if len(parties) == 1:
                en_cours.set()
                await liberer.wait()
            recues.append(json_body)      # ce que Discord garde : la dernière arrivée
            return SimpleNamespace(status_code=200, text="")

        monkeypatch.setattr(discord_rsvp, "_bot_request", faux)
        premiere = asyncio.create_task(connexion_secours.redeclarer_commande_agent())
        await en_cours.wait()
        serveur(banc.db, "Bravo")
        seconde = asyncio.create_task(connexion_secours.redeclarer_commande_agent())
        for _ in range(10):
            await asyncio.sleep(0)
        assert len(parties) == 1          # la seconde attend le verrou
        liberer.set()
        await asyncio.gather(premiere, seconde)
        return recues

    for _ in range(2):
        assert asyncio.run(scenario()) == [agent_discord.commande_dcs(False), agent_discord.commande_dcs(True)]


# --- 11 · la commande déclarée périmée se redéclare (lot « Plusieurs serveurs DCS : l'écran ») -------------------------------


@pytest.mark.parametrize("noms, voulu, attendu", [
    (["Alpha", "Bravo"], None, 1),       # sans l'option à deux serveurs : Discord avait refusé la forme à option
    (["Alpha", "Bravo"], "Bravo", 0),    # le cas normal à deux
    (["Alpha"], "Alpha", 1),             # avec l'option à un seul serveur : la forme à option est restée
    (["Alpha"], None, 0),                # le cas normal à un
    ([], None, 0),
])
def test_un_ordre_redeclare_une_commande_perimee(banc, monkeypatch, noms, voulu, attendu):
    for nom in noms:
        serveur(banc.db, nom)
    lancees = []
    monkeypatch.setattr(connexion_secours, "lancer_redeclaration_agent", lambda: lancees.append(1))
    reponse = traiter(banc.db, ordre(nom=voulu))
    assert len(lancees) == attendu
    # La réponse ne change pas : l'ordre se pose dès que la cible est claire, sinon la demande de préciser.
    if not noms:
        assert texte(reponse) == FR["dcs_sans_jeton"] and banc.db.ordres == []
    elif voulu is None and len(noms) > 1:
        assert texte(reponse) == FR["dcs_serveur_a_preciser"] and banc.db.ordres == []
    else:
        assert len(banc.db.ordres) == 1 and banc.db.ordres[0].serveur_id == (2 if voulu == "Bravo" else 1)


def test_statut_et_refus_de_droit_ne_redeclarent_rien(banc, monkeypatch):
    serveur(banc.db, "Alpha")
    serveur(banc.db, "Bravo")
    lancees = []
    monkeypatch.setattr(connexion_secours, "lancer_redeclaration_agent", lambda: lancees.append(1))
    statut(banc.db)
    assert texte(traiter(banc.db, corps("rrlog"))) == FR["dcs_refus_droit"]
    assert lancees == []
