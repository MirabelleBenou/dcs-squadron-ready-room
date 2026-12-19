"""Lot « Les ordres à l'agent » (`rr-v1.3.0+60`, `rr-ordres-agent`) -- la file d'ordres de l'agent du serveur DCS : l'état
affiché d'un ordre, le canal que l'agent appelle (`GET /api/agent/ordres`, `POST /api/agent/ordres/{id}`) et les deux routes
du Centre (`POST` et `GET /api/command/agent`).

Huit tests, hors ligne : la base est une session simulée en mémoire (`FausseBase`) que les dépendances de FastAPI remplacent ;
l'heure est celle de `agent_ordres._maintenant`, que le banc remplace par une horloge à la main.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import warnings
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import itsdangerous
import pytest
from sqlalchemy.sql.dml import Delete, Update
from sqlalchemy.sql.selectable import Select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : on n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from app import agent, agent_ordres
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentJeton, AgentOrdre, AgentRrlog, AgentVersionDesignee, CommandJournal, Profile

CANAL = "/api/agent/ordres"
CENTRE = "/api/command/agent"
ADMIN = {"id": "111", "name": "Kestrel", "roles": []}
MEMBRE = {"id": "222", "name": "Odin", "roles": []}
T0 = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)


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
    """Une session SQLAlchemy asynchrone qui tient en mémoire. `add` attend le `commit` (ou le vidage qu'un `execute` fait
    avant de s'exécuter, comme l'autovidage) ; `execute` lit le jeton actif, les reçus (aucun) et la version désignée (aucune),
    et rejoue les quatre requêtes de la file d'ordres (les ordres posés, la liste du Centre, la remise, le résultat et la
    purge) d'après leurs paramètres liés."""

    def __init__(self):
        self.jetons: list = []
        self.ordres: list = []
        self.journal: list = []
        self.profils = {int(ADMIN["id"]): SimpleNamespace(global_name="Kestrel", username="kestrel")}
        self.ajoutes: list = []
        self.commits = 0
        self.rollbacks = 0
        self._id = 0

    def prochain(self) -> int:
        self._id += 1
        return self._id

    def add(self, objet):
        self.ajoutes.append(objet)

    def _vider(self):
        for objet in self.ajoutes:
            if isinstance(objet, AgentOrdre):
                self.ordres.append(objet)
            elif isinstance(objet, CommandJournal):
                self.journal.append(objet)
            else:
                raise AssertionError(type(objet))
        self.ajoutes = []

    async def get(self, modele, cle):
        assert modele is Profile
        return self.profils.get(cle)

    async def commit(self):
        self._vider()
        self.commits += 1

    async def rollback(self):
        self.ajoutes = []
        self.rollbacks += 1

    async def execute(self, instruction, parametres=None):
        self._vider()
        if isinstance(instruction, Select):
            return self._lire(instruction)
        p = instruction.compile().params
        if isinstance(instruction, Delete):
            # La purge : seuls les `GARDER` plus récents restent.
            recents = sorted(self.ordres, key=lambda o: (o.emis_le, o.id), reverse=True)[:agent_ordres.GARDER]
            self.ordres = [o for o in self.ordres if o in recents]
            return _Resultat([])
        assert isinstance(instruction, Update)
        if instruction.table.name == "agent_jeton":
            for j in self.jetons:
                if j.id == p["id_1"]:
                    j.ordres_appel_le = p["ordres_appel_le"]
            return _Resultat([])
        assert instruction.table.name == "agent_ordre"
        if "remis_le" in p:     # la remise : les `pose` de la liste passent à `remis`
            touches = [o for o in self.ordres if o.id in p["id_1"] and o.etat == p["etat_1"]]
            for o in touches:
                o.etat, o.remis_le = p["etat"], p["remis_le"]
        else:                   # le résultat : l'ordre `remis` de cet identifiant
            touches = [o for o in self.ordres if o.id == p["id_1"] and o.etat == p["etat_1"]]
            for o in touches:
                o.etat, o.rendu_le, o.detail, o.version = p["etat"], p["rendu_le"], p["detail"], p["version"]
        return _Resultat([o.id for o in touches])

    def _lire(self, instruction):
        entite = instruction.column_descriptions[0]["entity"]
        if entite is AgentJeton:
            return _Resultat([j for j in self.jetons if j.revoque_le is None])
        if entite in (AgentRrlog, AgentVersionDesignee):
            return _Resultat([])
        assert entite is AgentOrdre
        p = instruction.compile().params
        if "etat_1" in p:       # les ordres posés, non expirés, dans l'ordre d'émission
            posees = [o for o in self.ordres if o.etat == p["etat_1"] and o.emis_le > p["emis_le_1"]]
            return _Resultat(sorted(posees, key=lambda o: (o.emis_le, o.id))[:p["param_1"]])
        # la liste du Centre : les plus récents d'abord
        return _Resultat(sorted(self.ordres, key=lambda o: (o.emis_le, o.id), reverse=True)[:p["param_1"]])


@pytest.fixture
def banc(monkeypatch):
    """La fausse base, l'horloge à la main, un client d'agent (sans cookie) et un client du Centre ; les dépendances
    remplacées."""
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    horloge = {"t": T0}
    monkeypatch.setattr(agent_ordres, "_maintenant", lambda: horloge["t"])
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
            db=db, acteur=acteur, horloge=horloge,
            client=TestClient(app, follow_redirects=False),
            centre=TestClient(app, follow_redirects=False, headers={"cookie": cookie_de_session(ADMIN)}),
        )
    finally:
        app.dependency_overrides.clear()


def donner_un_jeton(db: FausseBase, revoque: bool = False, **plus) -> str:
    """Pose un jeton au registre et rend le clair."""
    clair, empreinte = agent.nouveau_jeton()
    db.jetons.append(AgentJeton(
        id=db.prochain(), empreinte=empreinte, emis_le=T0, emis_par=ADMIN["id"],
        revoque_le=T0 if revoque else None, **plus))
    return clair


def poser(db: FausseBase, ordre_id: str, il_y_a: timedelta = timedelta(0), etat: str = "pose", type: str = "rrlog",
          **plus) -> AgentOrdre:
    """Un ordre au registre, émis `il_y_a` avant T0."""
    o = AgentOrdre(id=ordre_id, type=type, etat=etat, emis_le=T0 - il_y_a, par_id=ADMIN["id"], par_nom="Kestrel",
                   source="centre", **plus)
    db.ordres.append(o)
    return o


def lire(banc, jeton: str, attente: int | None = 0):
    suite = "" if attente is None else f"?attente={attente}"
    return banc.client.get(CANAL + suite, headers={"Authorization": f"Bearer {jeton}"})


def rendre(banc, jeton: str, ordre_id: str, corps):
    return banc.client.post(f"{CANAL}/{ordre_id}", json=corps, headers={"Authorization": f"Bearer {jeton}"})


# --- L'état affiché -------------------------------------------------------------------


def test_etat_affiche():
    def ligne(etat, emis_il_y_a=timedelta(0), remis_il_y_a=None, rendu=False):
        return SimpleNamespace(etat=etat, emis_le=T0 - emis_il_y_a, rendu_le=T0 if rendu else None,
                               remis_le=T0 - remis_il_y_a if remis_il_y_a is not None else None)

    assert agent_ordres.etat_affiche(ligne("pose", 14 * MIN + timedelta(seconds=59)), T0) == "pose"
    assert agent_ordres.etat_affiche(ligne("pose", 15 * MIN), T0) == "expire"
    assert agent_ordres.etat_affiche(ligne("remis", 20 * MIN, 9 * MIN + timedelta(seconds=59)), T0) == "remis"
    assert agent_ordres.etat_affiche(ligne("remis", 20 * MIN, 10 * MIN), T0) == "sans_reponse"
    for etat in ("fait", "refuse", "echec"):
        assert agent_ordres.etat_affiche(ligne(etat, 60 * MIN, 59 * MIN, rendu=True), T0) == etat


# --- Le canal : l'appel de l'agent ----------------------------------------------------------


def test_canal_jeton_et_attente(banc, monkeypatch):
    jeton = donner_un_jeton(banc.db)
    revoque = donner_un_jeton(banc.db, revoque=True)
    for entetes in ({}, {"Authorization": "Bearer rra_inconnu"}, {"Authorization": f"Bearer {revoque}"}):
        r = banc.client.get(CANAL, headers=entetes)
        assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}, entetes
    assert banc.db.commits == 0 and banc.db.jetons[0].ordres_appel_le is None

    delais: list[float] = []

    async def faux_attendre(secondes, depuis=None):
        delais.append(secondes)
        return False        # le délai est écoulé

    monkeypatch.setattr(agent_ordres, "attendre", faux_attendre)
    # Sans ordre : `attente=0` ne tient rien.
    r = lire(banc, jeton, 0)
    assert r.status_code == 204 and r.content == b"" and delais == []
    # Le délai tenu : 25 sans demande, ramené à 18 au plus ; au-dessous du plafond, celui qu'on demande ; hors forme, 25.
    for demande, tenu in ((None, 18), (99, 18), (30, 18), (18, 18), (5, 5), (-4, None), ("abc", 18)):
        delais.clear()
        r = lire(banc, jeton, demande)
        assert r.status_code == 204, demande
        assert (delais[0] if delais else None) == tenu, demande
        assert all(d <= agent_ordres.ATTENTE_PLAFOND for d in delais)


def test_canal_remet_les_ordres(banc, monkeypatch):
    jeton = donner_un_jeton(banc.db)
    # Trois ordres posés, hors d'ordre dans le registre.
    poser(banc.db, "c", 1 * MIN)
    poser(banc.db, "a", 3 * MIN)
    poser(banc.db, "b", 2 * MIN, type="agent-maj")
    r = lire(banc, jeton)
    assert r.status_code == 200
    assert r.json() == {"ordres": [
        {"id": "a", "type": "rrlog", "emis": (T0 - 3 * MIN).isoformat()},
        {"id": "b", "type": "agent-maj", "emis": (T0 - 2 * MIN).isoformat()},
        {"id": "c", "type": "rrlog", "emis": (T0 - 1 * MIN).isoformat()}]}
    assert {o.id: (o.etat, o.remis_le) for o in banc.db.ordres} == {k: ("remis", T0) for k in "abc"}
    assert banc.db.jetons[0].ordres_appel_le == T0
    # Un second appel ne les rend pas.
    assert lire(banc, jeton).status_code == 204

    # Douze ordres posés : dix, puis deux.
    banc.db.ordres.clear()
    for i in range(12):
        poser(banc.db, f"o{i:02d}", (20 - i) * timedelta(seconds=10))
    premiers = lire(banc, jeton).json()["ordres"]
    seconds = lire(banc, jeton).json()["ordres"]
    assert [o["id"] for o in premiers] == [f"o{i:02d}" for i in range(10)]
    assert [o["id"] for o in seconds] == ["o10", "o11"]
    assert lire(banc, jeton).status_code == 204

    # Un ordre expiré (15 min et plus) ne se rend jamais, et reste `pose` en base.
    banc.db.ordres.clear()
    poser(banc.db, "vieux", 15 * MIN)
    poser(banc.db, "tres-vieux", 16 * MIN)
    poser(banc.db, "frais", 14 * MIN + timedelta(seconds=59))
    assert [o["id"] for o in lire(banc, jeton).json()["ordres"]] == ["frais"]
    assert {o.id: o.etat for o in banc.db.ordres} == {"vieux": "pose", "tres-vieux": "pose", "frais": "remis"}
    # Un appelant parti pendant l'attente ne reçoit rien : rien n'est remis.
    poser(banc.db, "reste", 1 * MIN)

    async def parti(self):
        return True

    monkeypatch.setattr("starlette.requests.Request.is_disconnected", parti)
    assert lire(banc, jeton).status_code == 204
    assert next(o for o in banc.db.ordres if o.id == "reste").etat == "pose"


def test_canal_perdant_reprend_son_attente(banc, monkeypatch):
    """Deux attentes du même jeton, un ordre posé : l'une le remet (`200`), l'autre perd le `UPDATE … AND etat='pose'`, annule
    et reprend son attente pour le temps qui lui reste -- jamais un `200` sans ordre ; rien venu, `204`."""
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "course", 1 * MIN)
    vraie_remise = agent_ordres.remettre
    delais: list[float] = []

    async def remise_perdue(db, ids, maintenant):
        await vraie_remise(db, ids, maintenant)     # l'autre attente a gagné, entre la lecture et ce `UPDATE`
        return set()                                # celui-ci n'a rien remis

    async def faux_attendre(secondes, depuis=None):
        delais.append(secondes)
        monkeypatch.setattr(agent_ordres, "remettre", vraie_remise)
        return False

    monkeypatch.setattr(agent_ordres, "remettre", remise_perdue)
    monkeypatch.setattr(agent_ordres, "attendre", faux_attendre)
    r = lire(banc, jeton, 12)
    assert r.status_code == 204 and r.content == b""
    assert delais == [12]                            # l'attente a repris, pour tout le temps qui lui restait
    assert [(o.id, o.etat) for o in banc.db.ordres] == [("course", "remis")]
    assert banc.db.rollbacks >= 1
    # La gagnante, elle, a reçu l'ordre : un appel sur un ordre posé rend `200` (ici, un second ordre) et jamais une liste vide.
    poser(banc.db, "suivant", 1 * MIN)
    r = lire(banc, jeton, 12)
    assert r.status_code == 200 and [o["id"] for o in r.json()["ordres"]] == ["suivant"]


# --- Le réveil -------------------------------------------------------------------------------


def test_reveil():
    async def scenario():
        async def plus_tard():
            await asyncio.sleep(0.05)
            agent_ordres.signaler()

        debut = time.monotonic()
        signale, _ = await asyncio.gather(agent_ordres.attendre(5), plus_tard())
        reveil = (signale, time.monotonic() - debut)
        # Un signal arrivé depuis la lecture de la génération rend aussitôt ; sans signal, le délai s'écoule.
        g = agent_ordres.generation()
        agent_ordres.signaler()
        avant = (await agent_ordres.attendre(5, g), await agent_ordres.attendre(0.05, agent_ordres.generation()))
        return reveil, avant

    (signale, ecoule), (avant, expire) = asyncio.run(scenario())
    assert signale is True and ecoule < 2
    assert avant is True and expire is False


# --- Le canal : le résultat de l'agent ------------------------------------------------------------


def test_canal_rendu_du_resultat(banc):
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "x1", etat="remis", remis_le=T0)
    # Le détail de 250 caractères est gardé à 200 ; la version à 32.
    r = rendre(banc, jeton, "x1", {"statut": "fait", "detail": "d" * 250, "version": "RRA-V" + "9" * 40})
    assert r.status_code == 200 and r.json() == {"ok": True}
    o = banc.db.ordres[0]
    assert (o.etat, o.rendu_le, o.detail, o.version) == ("fait", T0, "d" * 200, ("RRA-V" + "9" * 40)[:32])
    assert banc.db.journal == []           # rien au journal du Centre
    # Un deuxième rendu, un ordre jamais remis, un identifiant inconnu : 404.
    poser(banc.db, "x2", etat="pose")
    for ordre_id in ("x1", "x2", "inconnu"):
        r = rendre(banc, jeton, ordre_id, {"statut": "fait"})
        assert r.status_code == 404 and r.json() == {"detail": "Ordre inconnu ou déjà rendu."}, ordre_id
    # Un statut inconnu : 422 (et l'ordre reste remis) ; un résultat tardif (après « sans réponse ») s'accepte.
    poser(banc.db, "x3", etat="remis", remis_le=T0 - 12 * MIN)
    for corps in ({"statut": "remis"}, {"statut": "pose"}, {"statut": 3}, {"detail": "x"}, {"statut": "fait", "detail": 5}, [], "fait"):
        assert rendre(banc, jeton, "x3", corps).status_code == 422, corps
    assert next(o for o in banc.db.ordres if o.id == "x3").etat == "remis"
    r = rendre(banc, jeton, "x3", {"statut": "echec", "detail": None})
    assert r.status_code == 200
    x3 = next(o for o in banc.db.ordres if o.id == "x3")
    assert (x3.etat, x3.detail, x3.version) == ("echec", None, None)
    # Le jeton d'abord (401), puis la garde du corps : sans session, avec le jeton, la route est atteinte (404, pas 401 de la garde).
    r = banc.client.post(f"{CANAL}/x1", json={"statut": "fait"})
    assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}
    r = banc.client.post(f"{CANAL}/inexistant", json={"statut": "refuse"}, headers={"Authorization": f"Bearer {jeton}"})
    assert r.status_code == 404 and r.json() != {"detail": "Non authentifié"}


# --- Le Centre : poser un ordre ----------------------------------------------------------------


def test_centre_pose_un_ordre(banc):
    # Un non-administrateur : 403, avant toute lecture.
    banc.acteur["user"] = MEMBRE
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 403
    banc.acteur["user"] = ADMIN
    # Un type inconnu : 422 ; sans jeton actif : 409.
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "reboot"})
    assert r.status_code == 422 and r.json() == {"detail": "Ordre inconnu."}
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"})
    assert r.status_code == 409 and r.json() == {"detail": "Aucun jeton actif."}
    assert banc.db.ordres == [] and banc.db.journal == []
    # Réussi : 201, la clé `ordres` de la règle 5, une ligne `agent.ordre.pose` au journal.
    donner_un_jeton(banc.db)
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "agent-version"})
    assert r.status_code == 201
    ordres = r.json()["ordres"]
    assert set(ordres) == {"a_l_ecoute", "ecoute_le", "liste"} and ordres["a_l_ecoute"] is False and ordres["ecoute_le"] is None
    assert len(ordres["liste"]) == 1
    x = ordres["liste"][0]
    assert x == {"id": x["id"], "type": "agent-version", "etat": "pose", "emis_le": T0.isoformat(),
                 "par": {"nom": "Kestrel", "source": "centre"}, "remis_le": None, "rendu_le": None,
                 "detail": None, "version": None}
    assert len(x["id"]) == 36 and banc.db.ordres[0].par_id == ADMIN["id"] and banc.db.ordres[0].etat == "pose"
    assert [(j.action, j.objet, j.par_id) for j in banc.db.journal] == [("agent.ordre.pose", "agent-version", 111)]
    # Aucun blocage des doublons : le même ordre, deux fois.
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "agent-version"}).status_code == 201
    assert len(banc.db.ordres) == 2
    # La file garde les 200 plus récents : le 201e efface le plus ancien.
    banc.db.ordres.clear()
    for i in range(200):
        poser(banc.db, f"vieux{i:03d}", timedelta(hours=2) + timedelta(seconds=200 - i))
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 201
    assert len(banc.db.ordres) == 200
    assert "vieux000" not in {o.id for o in banc.db.ordres} and "vieux001" in {o.id for o in banc.db.ordres}
    assert banc.db.ordres[-1].emis_le == T0


# --- Le Centre : lire ----------------------------------------------------------------------------


def test_centre_lit_les_ordres(banc):
    # Sans jeton actif : la clé est là, jamais à l'écoute, la liste reste.
    poser(banc.db, "p1", 20 * MIN)
    r = banc.centre.get(CENTRE)
    assert r.status_code == 200
    o = r.json()["ordres"]
    assert o["a_l_ecoute"] is False and o["ecoute_le"] is None and [x["id"] for x in o["liste"]] == ["p1"]
    assert r.json()["jeton"] is None
    # Avec un jeton actif : sans appel, puis à 60 s (à l'écoute), à 61 s (plus).
    jeton = donner_un_jeton(banc.db)
    j = banc.db.jetons[0]
    o = banc.centre.get(CENTRE).json()["ordres"]
    assert o["a_l_ecoute"] is False and o["ecoute_le"] is None
    j.ordres_appel_le = T0 - timedelta(seconds=60)
    o = banc.centre.get(CENTRE).json()["ordres"]
    assert o["a_l_ecoute"] is True and o["ecoute_le"] == (T0 - timedelta(seconds=60)).isoformat()
    j.ordres_appel_le = T0 - timedelta(seconds=61)
    assert banc.centre.get(CENTRE).json()["ordres"]["a_l_ecoute"] is False
    # Un appel du canal rend la pastille vraie.
    assert lire(banc, jeton).status_code == 204
    assert banc.centre.get(CENTRE).json()["ordres"]["a_l_ecoute"] is True
    # Les états affichés se calculent dans la liste, du plus récent au plus ancien, 20 au plus.
    banc.db.ordres.clear()
    poser(banc.db, "e1", 15 * MIN)                                    # posé depuis 15 min : expiré
    poser(banc.db, "e2", 30 * MIN, etat="remis", remis_le=T0 - 10 * MIN)       # remis depuis 10 min : sans réponse
    poser(banc.db, "e3", 31 * MIN, etat="fait", remis_le=T0 - 25 * MIN, rendu_le=T0 - 24 * MIN, detail="ok", version="RRA-V1.7.0")
    poser(banc.db, "e4", 1 * MIN)                                     # posé : posé
    for i in range(30):
        poser(banc.db, f"z{i:02d}", 2 * timedelta(hours=1) + i * MIN, etat="refuse", remis_le=T0, rendu_le=T0)
    liste = banc.centre.get(CENTRE).json()["ordres"]["liste"]
    assert len(liste) == 20
    assert [(x["id"], x["etat"]) for x in liste[:4]] == [("e4", "pose"), ("e1", "expire"), ("e2", "sans_reponse"), ("e3", "fait")]
    e3 = liste[3]
    assert (e3["detail"], e3["version"], e3["rendu_le"]) == ("ok", "RRA-V1.7.0", (T0 - 24 * MIN).isoformat())
