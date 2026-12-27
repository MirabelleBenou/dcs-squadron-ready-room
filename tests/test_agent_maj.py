"""Lot « La Ready Room pilote la mise à jour de l'agent du serveur DCS » (`rr-v1.3.0+12`, `rr-agent-maj`) -- l'appel
de l'agent (`GET /api/agent/version`), la liste des releases officielles lue sur GitHub, et les quatre routes du Centre
qui désignent la version, imposent le mode et demandent « maintenant ».

Quinze tests, hors ligne : la base est une session simulée en mémoire (`FausseBase`) que les dépendances de FastAPI
remplacent, et la liste des releases passe par un `httpx.MockTransport` posé sur `agent._TRANSPORT_RELEASES` (aucun
appel à GitHub).
"""
from __future__ import annotations

import json
import logging
import sys
import warnings
from base64 import b64encode
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import itsdangerous
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : on n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from sqlalchemy.sql.elements import TextClause

from app import agent
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import (
    AgentEtat, AgentJeton, AgentMissions, AgentOrdre, AgentRapport, AgentRrlog, AgentServeur, AgentVersionDesignee, CommandJournal, Profile,
)
from test_agent_ordres import lire_les_serveurs, serveur_dcs

CHEMIN = "/api/agent/version"
ADMIN = {"id": "111", "name": "Kestrel", "roles": []}
MEMBRE = {"id": "222", "name": "Odin", "roles": []}

SHA_130 = "b71e0d9c3a5f82e4d6c1a07b9e3f5d28a4c6e0b1f7d9a3c5e8b2d4f6a0c3e7d9"
SHA_131 = "3f9ac04e7d21b8e65a0f4c9d2e71b3a8c6d05f19e4a7b2c8d3e6f0a1b9c4e21e"
SHA_110 = "0123456789abcdef" * 4
SHA_19 = "fedcba9876543210" * 4


def cookie_de_session(user: dict) -> str:
    """Le cookie de session d'un membre, signé comme `SessionMiddleware` le signe (la garde du corps exige une session
    aux routes d'écriture du Centre ; les dépendances, elles, sont remplacées)."""
    session = {"id": user["id"], "roles": [], "exp": "2999-01-01T00:00:00+00:00"}
    donnees = b64encode(json.dumps(session).encode("utf-8"))
    return "session=" + itsdangerous.TimestampSigner(str(settings.SESSION_SECRET)).sign(donnees).decode("utf-8")


# --- La fausse base ---------------------------------------------------------------


class _Resultat:
    def __init__(self, lignes):
        self._lignes = lignes

    def scalars(self):
        return self

    def all(self):
        return list(self._lignes)

    def first(self):
        return self._lignes[0] if self._lignes else None


class FausseBase:
    """Une session SQLAlchemy asynchrone qui tient en mémoire : `add` et `delete` attendent le `commit`, `get` lit les
    profils, `execute` lit les `select` du jeton actif et de la version désignée (et, sans reçu, celui des reçus)."""

    def __init__(self):
        self.serveurs: list = []     # lot « Plusieurs serveurs DCS » : les lignes d'`agent_serveur`
        self.lectures_serveurs = 0   # parmi les lectures, celles d'`agent_serveur`
        self.jetons: list = []
        self.designee: list = []
        self.journal: list = []
        self.profils = {int(ADMIN["id"]): SimpleNamespace(global_name="Kestrel", username="kestrel")}
        self.ajoutes: list = []
        self.retires: list = []
        self.commits = 0
        self.lectures = 0            # les `execute` (select) reçus : la base lue
        self._id = 0

    def prochain(self) -> int:
        self._id += 1
        return self._id

    def add(self, objet):
        self.ajoutes.append(objet)

    async def delete(self, objet):
        self.retires.append(objet)

    async def get(self, modele, cle):
        assert modele is Profile
        return self.profils.get(cle)

    async def commit(self):
        for objet in self.ajoutes:
            if isinstance(objet, AgentVersionDesignee):
                self.designee = [objet]
            elif isinstance(objet, CommandJournal):
                self.journal.append(objet)
            else:
                raise AssertionError(type(objet))
        for objet in self.retires:
            assert isinstance(objet, AgentVersionDesignee)
            self.designee = []
        self.ajoutes, self.retires = [], []
        self.commits += 1

    async def rollback(self):
        self.ajoutes, self.retires = [], []

    async def execute(self, instruction, parametres=None):
        if isinstance(instruction, TextClause):     # le verrou des gestes sur les serveurs : rien n'est lu
            return _Resultat([])
        self.lectures += 1
        entite = instruction.column_descriptions[0]["entity"]
        if entite is AgentServeur:
            self.lectures_serveurs += 1
            return _Resultat(lire_les_serveurs(instruction, self.serveurs, self.jetons))
        if entite is AgentJeton:
            return _Resultat([j for j in self.jetons if j.revoque_le is None])
        if entite is AgentRrlog:
            return _Resultat([])         # les reçus du Centre : aucun (`GET /api/command/agent`)
        if entite is AgentMissions:
            return _Resultat([])         # lot « Piloter les missions » : aucune liste de missions
        if entite is AgentOrdre:
            return _Resultat([])         # les ordres du Centre : aucun
        if entite is AgentEtat:
            return _Resultat([])         # lot « L'état du serveur DCS » : aucun état reçu
        if entite is AgentRapport:
            return _Resultat([])         # lot « Le diagnostic de l'agent » : aucun rapport reçu
        assert entite is AgentVersionDesignee
        return _Resultat(list(self.designee))


@pytest.fixture
def banc(monkeypatch):
    """La fausse base, un client d'agent (sans cookie) et un client du Centre ; les dépendances remplacées."""
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    monkeypatch.setattr(agent, "_TRANSPORT_RELEASES", None)
    db = FausseBase()
    acteur = {"user": ADMIN}

    async def _db():
        return db

    async def _acces():
        return acteur["user"]

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _acces
    app.dependency_overrides[require_command_access] = _acces
    try:
        yield SimpleNamespace(
            db=db, acteur=acteur,
            client=TestClient(app, follow_redirects=False),
            centre=TestClient(app, follow_redirects=False, headers={"cookie": cookie_de_session(ADMIN)}),
        )
    finally:
        app.dependency_overrides.clear()


def donner_un_jeton(db: FausseBase, revoque: bool = False, **plus) -> str:
    """Pose un jeton au registre, au serveur 1 (créé au besoin), et rend le clair."""
    clair, empreinte = agent.nouveau_jeton()
    if not db.serveurs:
        db.serveurs.append(serveur_dcs())
    db.jetons.append(AgentJeton(
        id=db.prochain(), serveur_id=1, empreinte=empreinte, emis_le=datetime.now(timezone.utc), emis_par=ADMIN["id"],
        revoque_le=datetime.now(timezone.utc) if revoque else None, **plus))
    return clair


def designer(db: FausseBase, version: str = "RRA-V1.3.1", sha: str = SHA_131) -> None:
    db.designee = [AgentVersionDesignee(
        id=1, version=version, sha256=sha, designee_le=datetime(2026, 12, 14, 7, 30, tzinfo=timezone.utc),
        designee_par=ADMIN["id"])]


def appeler(banc, jeton: str, **en_tetes):
    """L'appel de l'agent : le jeton, et les en-têtes `X-RR-Agent-*` donnés (noms sans préfixe)."""
    entetes = {"Authorization": f"Bearer {jeton}"}
    for nom, valeur in en_tetes.items():
        entetes["X-RR-Agent-" + nom.capitalize()] = valeur
    return banc.client.get(CHEMIN, headers=entetes)


ANNONCE = {"version": "RRA-V1.3.0", "mode": "prevenir", "pilotage": "1", "etat": "disponible"}


# --- La liste des releases ---------------------------------------------------------


def release(etiquette: str, publiee: str = "2026-12-14T12:40:00Z", sha: str | None = SHA_131, **plus) -> dict:
    """Une release de l'API de GitHub : l'asset attendu et son `digest`, sauf indication contraire."""
    asset = {"name": f"ReadyRoom-Agent-{etiquette}.zip", "size": 1234}
    if sha is not None:
        asset["digest"] = "sha256:" + sha
    r = {"tag_name": etiquette, "draft": False, "prerelease": False, "published_at": publiee, "assets": [asset]}
    r.update(plus)
    return r


def poser_releases(monkeypatch, corps, statut: int = 200, vues: list | None = None):
    def gestionnaire(requete: httpx.Request) -> httpx.Response:
        if vues is not None:
            vues.append(requete)
        if isinstance(corps, Exception):
            raise corps
        return httpx.Response(statut, json=corps)

    monkeypatch.setattr(agent, "_TRANSPORT_RELEASES", httpx.MockTransport(gestionnaire))


RELEASES = [
    release("RRA-V1.3.0", "2026-12-12T18:05:00Z", SHA_130),
    release("RRA-V1.3.1", "2026-12-14T12:40:00Z", SHA_131),
]


# --- L'appel de l'agent ----------------------------------------------------------------


def test_version_sans_jeton_401(banc):
    donner_un_jeton(banc.db)
    revoque = donner_un_jeton(banc.db, revoque=True)
    for entetes in ({}, {"Authorization": "Bearer rra_inconnu"}, {"Authorization": "Basic abc"},
                    {"Authorization": f"Bearer {revoque}"}):
        r = banc.client.get(CHEMIN, headers=entetes)
        assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}, entetes
    assert banc.db.commits == 0 and banc.db.journal == []


def test_version_rien_designe(banc):
    jeton = donner_un_jeton(banc.db)
    r = appeler(banc, jeton)
    assert r.status_code == 200
    assert r.json() == {"version": None, "sha256": None, "mode": "prevenir", "maintenant": False}
    # Sans annonce bonne, rien ne s'écrit.
    assert banc.db.commits == 0 and banc.db.jetons[0].annonce_le is None


def test_version_garde_l_annonce(banc, caplog):
    jeton = donner_un_jeton(banc.db, mode_impose="automatique")
    designer(banc.db)
    avant = datetime.now(timezone.utc)
    with caplog.at_level(logging.DEBUG):
        r = appeler(banc, jeton, **ANNONCE)
    assert r.status_code == 200
    # Rien dans les logs de l'App : ni en-tête, ni jeton, ni la version annoncée.
    assert [x for x in caplog.records if x.name == "app.agent"] == []
    assert r.json() == {"version": "RRA-V1.3.1", "sha256": SHA_131, "mode": "automatique", "maintenant": False}
    j = banc.db.jetons[0]
    assert (j.annonce_version, j.annonce_mode, j.annonce_pilotage, j.annonce_etat, j.annonce_detail) == (
        "RRA-V1.3.0", "prevenir", True, "disponible", None)
    assert j.annonce_le is not None and avant <= j.annonce_le <= datetime.now(timezone.utc)
    assert banc.db.commits == 1
    # Une seconde annonce remplace la première, case décochée comprise ; rien au journal du Centre.
    r = appeler(banc, jeton, version="RRA-V1.3.1", mode="automatique", pilotage="0", etat="a-jour")
    assert r.status_code == 200
    assert (j.annonce_version, j.annonce_mode, j.annonce_pilotage, j.annonce_etat) == ("RRA-V1.3.1", "automatique", False, "a-jour")
    assert banc.db.journal == []


def test_version_annonce_hors_forme_ignoree(banc):
    jeton = donner_un_jeton(banc.db)
    appeler(banc, jeton, **ANNONCE)
    j = banc.db.jetons[0]
    vue = (j.annonce_version, j.annonce_mode, j.annonce_pilotage, j.annonce_etat, j.annonce_detail, j.annonce_le)
    commits = banc.db.commits
    mauvaises = [
        {"version": "1.3.0"}, {"version": "RRA-V1.3"}, {"version": "RRA-V12345.0.0"}, {"version": "rra-v1.3.0"},
        {"mode": "auto"}, {"mode": ""}, {"pilotage": "oui"}, {"pilotage": "2"}, {"etat": "inconnu"}, {"etat": "A-JOUR"},
    ]
    for mauvaise in mauvaises:
        r = appeler(banc, jeton, **{**{"version": "RRA-V9.9.9", "mode": "automatique", "pilotage": "0", "etat": "echec"}, **mauvaise})
        assert r.status_code == 200, mauvaise    # la réponse part quand même
        assert (j.annonce_version, j.annonce_mode, j.annonce_pilotage, j.annonce_etat, j.annonce_detail, j.annonce_le) == vue, mauvaise
    # Un des quatre absent.
    for absent in ("version", "mode", "pilotage", "etat"):
        quatre = {k: v for k, v in ANNONCE.items() if k != absent}
        r = appeler(banc, jeton, **quatre)
        assert r.status_code == 200
        assert (j.annonce_version, j.annonce_etat, j.annonce_le) == (vue[0], vue[3], vue[5]), absent
    assert banc.db.commits == commits


def test_version_detail_nettoye_et_tronque(banc):
    jeton = donner_un_jeton(banc.db)
    j = banc.db.jetons[0]

    def avec_detail(detail: str | None, etat: str = "echec"):
        entetes = {"Authorization": f"Bearer {jeton}", "X-RR-Agent-Version": "RRA-V1.3.0", "X-RR-Agent-Mode": "prevenir",
                   "X-RR-Agent-Pilotage": "1", "X-RR-Agent-Etat": etat}
        if detail is not None:
            entetes["X-RR-Agent-Detail"] = detail
        assert banc.client.get(CHEMIN, headers=entetes).status_code == 200
        return j.annonce_detail

    # Les caractères de contrôle (Cc) sont retirés, les espaces de bord aussi.
    assert avec_detail("  le SHA\x01-256\t est\x7f faux  ") == "le SHA-256 est faux"
    # 200 caractères au plus.
    assert avec_detail("x" * 300) == "x" * 200
    # `manuelle` garde son détail ; `NULL` pour les autres états, et quand il ne reste rien.
    assert avec_detail("a faire a la main", "manuelle") == "a faire a la main"
    assert avec_detail("\t\x01 \x7f ") is None
    assert avec_detail(None) is None
    assert avec_detail("un detail", "echec") == "un detail"
    for etat in ("a-jour", "disponible", "installee"):
        assert avec_detail("un detail", etat) is None, etat
    # Toute la catégorie `C*` : contrôle (Cc), format (Cf, U+00AD, U+200B), hors plage privée (Co) ; l'accent reste.
    assert agent._detail_nettoye("  le SHA\x85-256\xad est\u200b\x9f faux \ue000é  ") == "le SHA-256 est faux é"
    assert agent._detail_nettoye("\u200b \x85") is None and agent._detail_nettoye(None) is None


def test_version_maintenant_retombe_apres_installation(banc):
    jeton = donner_un_jeton(banc.db, maintenant_le=datetime(2026, 12, 14, 7, 55, tzinfo=timezone.utc))
    j = banc.db.jetons[0]
    designer(banc.db, "RRA-V1.3.1", SHA_131)

    def appel(**plus):
        return appeler(banc, jeton, **{**ANNONCE, **plus}).json()

    # L'agent le voit, tant que l'installation n'est pas annoncée pour la version désignée.
    assert appel()["maintenant"] is True
    assert appel(etat="echec")["maintenant"] is True
    assert appel(version="RRA-V1.3.1", etat="disponible")["maintenant"] is True
    assert appel(version="RRA-V1.3.0", etat="installee")["maintenant"] is True          # une autre version
    assert appel(version="RRA-V1.3.0", etat="a-jour")["maintenant"] is True
    assert appel(version="RRA-V1.3.1", etat="installee", mode="inconnu")["maintenant"] is True   # annonce hors forme
    assert j.maintenant_le is not None
    # L'annonce `installee` de la version désignée la fait retomber, à cet appel même.
    assert appel(version="RRA-V1.3.1", etat="installee")["maintenant"] is False
    assert j.maintenant_le is None
    # `a-jour` aussi.
    j.maintenant_le = datetime.now(timezone.utc)
    assert appel(version="RRA-V1.3.1", etat="a-jour")["maintenant"] is False and j.maintenant_le is None
    # Sans version désignée, « maintenant » n'est jamais vrai, même posé.
    banc.db.designee = []
    j.maintenant_le = datetime.now(timezone.utc)
    assert appel()["maintenant"] is False and j.maintenant_le is not None


def test_releases_filtre_et_trie(banc, monkeypatch):
    import asyncio

    vues: list = []
    bonnes = [release("RRA-V1.9.0", "2026-11-01T10:00:00Z", SHA_19), release("RRA-V1.10.0", "2026-10-01T10:00:00Z", SHA_110),
              release("RRA-V1.3.1", "2026-12-14T12:40:00Z", SHA_131), release("RRA-V0.9.9", "2026-12-20T12:40:00Z", SHA_130)]
    ecartees = [
        release("RRA-V2.0.0", draft=True),
        release("RRA-V2.0.1", prerelease=True),
        release("v2.0.2"),                                  # étiquette hors forme
        release("RRA-V2.0"), release("RRA-V1.2.3-rc1"), release("RRA-V12345.0.0"),
        release("RRA-V\u0661.\u0663.\u0660"),             # chiffres arabo-indiens : les chiffres ASCII seulement
        release("RRA-V2.0.3", sha=None),                    # `digest` absent
        release("RRA-V2.0.4", sha=SHA_131.upper()),         # majuscules : hors forme
        {**release("RRA-V2.0.5"), "assets": []},            # asset absent
        {**release("RRA-V2.0.6"), "assets": [{"name": "autre.zip", "digest": "sha256:" + SHA_131}]},
        {**release("RRA-V2.0.7"), "assets": [{"name": "ReadyRoom-Agent-RRA-V2.0.7.zip", "digest": "sha1:" + SHA_131[:40]}]},
        {**release("RRA-V2.0.8"), "assets": [{"name": "ReadyRoom-Agent-RRA-V2.0.8.zip", "digest": "sha256:abc"}]},
        "pas une release", None,
    ]
    poser_releases(monkeypatch, ecartees[:3] + bonnes + ecartees[3:], vues=vues)
    rendu = asyncio.run(agent.lister_releases())
    assert rendu["disponible"] is True
    # La plus récente d'abord, par le triplet de version (1.10.0 avant 1.9.0), pas par la date.
    assert [r["version"] for r in rendu["releases"]] == ["RRA-V1.10.0", "RRA-V1.9.0", "RRA-V1.3.1", "RRA-V0.9.9"]
    assert rendu["releases"][0] == {"version": "RRA-V1.10.0", "publiee_le": "2026-10-01T10:00:00Z", "sha256": SHA_110}
    # Un seul appel, l'adresse et les en-têtes du cadrage, aucun jeton.
    assert len(vues) == 1
    requete = vues[0]
    assert requete.method == "GET" and str(requete.url).split("?")[0] == agent.RELEASES_AGENT
    assert dict(requete.url.params) == {"per_page": "30"}
    assert requete.headers["accept"] == "application/vnd.github+json"
    assert requete.headers["x-github-api-version"] == "2022-11-28"
    assert requete.headers["user-agent"] == "dcs-squadron-ready-room"
    assert "authorization" not in requete.headers
    # La route du Centre rend la liste telle quelle.
    r = banc.centre.get("/api/command/agent/releases")
    assert r.status_code == 200 and r.json() == rendu
    # Une liste vide est une liste : `disponible` vrai.
    poser_releases(monkeypatch, [])
    assert asyncio.run(agent.lister_releases()) == {"disponible": True, "releases": []}


def test_releases_github_indisponible(banc, monkeypatch, caplog):
    import asyncio
    import logging

    cas = [
        (500, {"message": "oups"}, "HTTP 500"),
        (403, {"message": "rate limit"}, "HTTP 403"),
        (200, {"pas": "une liste"}, "réponse sans liste"),
        (200, Exception("secret"), None),
    ]
    for statut, corps, detail in cas:
        caplog.clear()
        poser_releases(monkeypatch, corps, statut)
        with caplog.at_level(logging.WARNING, logger="app.agent"):
            assert asyncio.run(agent.lister_releases()) == {"disponible": False, "releases": []}
        lignes = [r.getMessage() for r in caplog.records if r.name == "app.agent"]
        assert lignes == ["Liste des releases de l'agent : " + (detail or "Exception")]
    # Une exception du transport : le nom de son type, jamais son message.
    caplog.clear()
    poser_releases(monkeypatch, httpx.ConnectError("injoignable"))
    with caplog.at_level(logging.WARNING, logger="app.agent"):
        assert asyncio.run(agent.lister_releases()) == {"disponible": False, "releases": []}
    assert [r.getMessage() for r in caplog.records if r.name == "app.agent"] == ["Liste des releases de l'agent : ConnectError"]
    # Le corps de la route : la même réponse.
    assert banc.centre.get("/api/command/agent/releases").json() == {"disponible": False, "releases": []}


def test_releases_mode_demo_sans_appel(banc, monkeypatch):
    import asyncio

    def interdit(requete):
        raise AssertionError("aucun appel en mode démo")

    monkeypatch.setattr(agent, "_TRANSPORT_RELEASES", httpx.MockTransport(interdit))
    monkeypatch.setattr(settings, "MODE_DEMO", True)
    assert asyncio.run(agent.lister_releases()) == {"disponible": False, "releases": []}


# --- Les routes du Centre ---------------------------------------------------------------


def test_designer_prend_le_sha_de_github(banc, monkeypatch):
    donner_un_jeton(banc.db, maintenant_le=datetime(2026, 12, 14, 7, 55, tzinfo=timezone.utc))
    poser_releases(monkeypatch, RELEASES)
    # Un `sha256` envoyé dans le corps est ignoré : celui de la liste fait foi.
    r = banc.centre.put("/api/command/agent/version", json={"version": "RRA-V1.3.1", "sha256": "e" * 64})
    assert r.status_code == 200
    ligne = banc.db.designee[0]
    assert (ligne.id, ligne.version, ligne.sha256, ligne.designee_par) == (1, "RRA-V1.3.1", SHA_131, ADMIN["id"])
    assert ligne.designee_le is not None
    maj = r.json()
    assert maj["designee"]["version"] == "RRA-V1.3.1" and maj["designee"]["sha256"] == SHA_131
    assert maj["designee"]["designee_par"] == {"id": ADMIN["id"], "nom": "Kestrel"}
    assert maj["serveur"] is None and maj["mode_impose"] == "prevenir" and maj["maintenant"] is None
    # La version désignée change : la demande « maintenant » retombe.
    assert banc.db.jetons[0].maintenant_le is None
    assert [(j.action, j.objet, j.par_id) for j in banc.db.journal] == [("agent.version.designee", "RRA-V1.3.1", 111)]
    # Désigner de nouveau une autre version remplace la ligne (une seule), et fait retomber une demande reposée.
    banc.db.jetons[0].maintenant_le = datetime.now(timezone.utc)
    assert banc.centre.put("/api/command/agent/version", json={"version": "RRA-V1.3.0"}).status_code == 200
    assert len(banc.db.designee) == 1 and banc.db.designee[0].sha256 == SHA_130
    assert banc.db.jetons[0].maintenant_le is None
    # La même version : la demande posée reste.
    banc.db.jetons[0].maintenant_le = datetime.now(timezone.utc)
    assert banc.centre.put("/api/command/agent/version", json={"version": "RRA-V1.3.0"}).status_code == 200
    assert banc.db.jetons[0].maintenant_le is not None
    # Même version, mais GitHub porte un autre sha256 : la ligne le suit, et la demande retombe.
    poser_releases(monkeypatch, [release("RRA-V1.3.0", "2026-12-12T18:05:00Z", SHA_110), RELEASES[1]])
    assert banc.centre.put("/api/command/agent/version", json={"version": "RRA-V1.3.0"}).status_code == 200
    assert banc.db.designee[0].sha256 == SHA_110 and banc.db.jetons[0].maintenant_le is None
    assert [j.action for j in banc.db.journal] == ["agent.version.designee"] * 4


def test_designer_refus(banc, monkeypatch):
    donner_un_jeton(banc.db)
    designer(banc.db, "RRA-V1.3.0", SHA_130)
    poser_releases(monkeypatch, RELEASES)
    # 422 : pas une release officielle (ni brouillon, ni inconnue, ni forme libre).
    for version in ("RRA-V9.9.9", "latest", "", "RRA-V1.3.1 "):
        r = banc.centre.put("/api/command/agent/version", json={"version": version})
        assert r.status_code == 422 and r.json() == {"detail": "Cette version n'est pas une release officielle de l'agent."}, version
    assert banc.centre.put("/api/command/agent/version", json={}).status_code == 422       # le corps est requis
    # 502 : GitHub ne répond pas.
    poser_releases(monkeypatch, {}, 500)
    r = banc.centre.put("/api/command/agent/version", json={"version": "RRA-V1.3.1"})
    assert r.status_code == 502 and r.json() == {"detail": "La liste des releases n'a pas pu être lue sur GitHub."}
    # Les refus 422 et 502 sont partis sans avoir lu autre chose que le serveur visé (lot « Plusieurs serveurs DCS » : il se
    # valide avant l'appel à GitHub) : ni jeton, ni version désignée.
    assert banc.db.lectures == banc.db.lectures_serveurs == 5
    # Rien n'a bougé, rien n'est consigné.
    assert [d.version for d in banc.db.designee] == ["RRA-V1.3.0"] and banc.db.journal == [] and banc.db.commits == 0
    # Un membre, même du Centre, n'écrit pas : 403 avant toute lecture.
    banc.acteur["user"] = MEMBRE
    banc.centre.headers["cookie"] = cookie_de_session(MEMBRE)
    for methode, chemin, corps in (("PUT", "/api/command/agent/version", {"version": None}),
                                   ("PUT", "/api/command/agent/mode", {"mode": None}),
                                   ("POST", "/api/command/agent/maintenant", None),
                                   ("GET", "/api/command/agent/releases", None)):
        r = banc.centre.request(methode, chemin, json=corps)
        assert r.status_code == 403, (methode, chemin)
    assert banc.db.commits == 0


def test_retirer_la_designation(banc):
    jeton = donner_un_jeton(banc.db, maintenant_le=datetime(2026, 12, 14, 7, 55, tzinfo=timezone.utc))
    designer(banc.db)
    r = banc.centre.put("/api/command/agent/version", json={"version": None})
    assert r.status_code == 200 and r.json()["designee"] is None and r.json()["maintenant"] is None
    assert banc.db.designee == [] and banc.db.jetons[0].maintenant_le is None
    assert [(j.action, j.objet) for j in banc.db.journal] == [("agent.version.retiree", None)]
    # Rien à retirer : pareil (aucun appel à GitHub, que le banc n'atteint pas).
    r = banc.centre.put("/api/command/agent/version", json={"version": None})
    assert r.status_code == 200 and r.json()["designee"] is None
    # Et l'agent ne voit plus rien de désigné.
    assert appeler(banc, jeton).json() == {"version": None, "sha256": None, "mode": "prevenir", "maintenant": False}


def test_mode_impose(banc):
    # 409 : aucun jeton actif (un jeton révoqué ne compte pas).
    donner_un_jeton(banc.db, revoque=True)
    r = banc.centre.put("/api/command/agent/mode", json={"mode": "automatique"})
    assert r.status_code == 409 and r.json() == {"detail": "Aucun jeton actif."}
    jeton = donner_un_jeton(banc.db)
    actif = banc.db.jetons[1]
    # 422 : une autre valeur.
    for corps in ({"mode": "manuel"}, {"mode": ""}, {"mode": 1}, {"mode": None}, {}):
        assert banc.centre.put("/api/command/agent/mode", json=corps).status_code == 422, corps
    assert actif.mode_impose is None and banc.db.journal == []
    # 200 : le mode, puis l'autre ; la réponse est `maj`.
    r = banc.centre.put("/api/command/agent/mode", json={"mode": "automatique"})
    assert r.status_code == 200 and r.json()["mode_impose"] == "automatique" and actif.mode_impose == "automatique"
    assert appeler(banc, jeton).json()["mode"] == "automatique"
    r = banc.centre.put("/api/command/agent/mode", json={"mode": "prevenir"})
    assert r.status_code == 200 and actif.mode_impose == "prevenir"
    assert appeler(banc, jeton).json()["mode"] == "prevenir"
    assert [(j.action, j.objet) for j in banc.db.journal] == [
        ("agent.mode.impose", "automatique"), ("agent.mode.impose", "prevenir")]


def test_mode_par_defaut_manuel(banc):
    """Un jeton sans mode imposé (`mode_impose` nul en base) se lit Manuel (`prevenir`) partout : l'App ne répond
    jamais `mode: null` à un agent, avec ou sans pilotage, et le Centre dit `prevenir` ; rien ne s'écrit."""
    jeton = donner_un_jeton(banc.db)
    designer(banc.db)
    actif = banc.db.jetons[0]
    for pilotage in ("1", "0"):
        r = appeler(banc, jeton, **dict(ANNONCE, pilotage=pilotage))
        assert r.status_code == 200 and r.json()["mode"] == "prevenir", pilotage
    r = banc.centre.get("/api/command/agent")
    assert r.status_code == 200 and r.json()["serveurs"][0]["maj"]["mode_impose"] == "prevenir"
    assert banc.db.journal == [] and actif.mode_impose is None


def test_maintenant_refus_et_succes(banc):
    # 409 : aucun jeton actif.
    r = banc.centre.post("/api/command/agent/maintenant")
    assert r.status_code == 409 and r.json() == {"detail": "Aucun jeton actif."}
    jeton = donner_un_jeton(banc.db)
    j = banc.db.jetons[0]
    # 409 : aucune version désignée.
    r = banc.centre.post("/api/command/agent/maintenant")
    assert r.status_code == 409 and r.json() == {"detail": "Aucune version désignée."}
    designer(banc.db)
    # 409 : le serveur n'a pas autorisé le pilotage (jamais annoncé, ou case décochée).
    for pilotage in (None, False):
        j.annonce_pilotage = pilotage
        r = banc.centre.post("/api/command/agent/maintenant")
        assert r.status_code == 409 and r.json() == {"detail": "Le serveur n'a pas autorisé le pilotage par la Ready Room."}
    assert j.maintenant_le is None and banc.db.journal == [] and banc.db.commits == 0
    # 200 : la demande est posée, l'agent la voit.
    j.annonce_pilotage = True
    r = banc.centre.post("/api/command/agent/maintenant")
    assert r.status_code == 200
    pose = j.maintenant_le
    assert pose is not None and r.json()["maintenant"] == pose.astimezone(timezone.utc).isoformat()
    assert appeler(banc, jeton, **ANNONCE).json()["maintenant"] is True
    # 200 encore : une nouvelle demande renouvelle son heure (avant : « déjà posée, elle reste telle quelle »,
    # `j.maintenant_le == pose`), et le geste se consigne.
    r = banc.centre.post("/api/command/agent/maintenant")
    assert r.status_code == 200 and j.maintenant_le > pose
    assert [(x.action, x.objet) for x in banc.db.journal] == [("agent.maj.demandee", "RRA-V1.3.1")] * 2
