"""Lot « Les ordres à l'agent » (`rr-v1.3.0+60`, `rr-ordres-agent`) -- la file d'ordres de l'agent du serveur DCS : l'état
affiché d'un ordre, le canal que l'agent appelle (`GET /api/agent/ordres`, `POST /api/agent/ordres/{id}`) et les deux routes
du Centre (`POST` et `GET /api/command/agent`).

Dix-neuf tests (quatre de plus au lot `rr-v1.3.0+61` : `poser`, le Centre pose et lit pour un rôle qui pilote l'agent, le
réveil des résultats, `peut_piloter_agent` et `/api/me`), hors ligne : la base est une session simulée en mémoire (`FausseBase`) que les dépendances de FastAPI remplacent ;
l'heure est celle de `agent_ordres._maintenant`, que le banc remplace par une horloge à la main.
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import threading
import time
import warnings
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import itsdangerous
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete, Update
from sqlalchemy.sql.elements import TextClause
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
from app.models import (
    AgentEtat, AgentJeton, AgentMissions, AgentOrdre, AgentRapport, AgentRrlog, AgentServeur, AgentVersionDesignee,
    CommandJournal, Profile, RoleCapability, SquadronMembership,
)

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


def serveur_dcs(ident: int = 1, **plus) -> AgentServeur:
    """Un serveur DCS au registre ; le premier fournit le calque, comme en base."""
    champs = {"id": ident, "nom": "Serveur DCS", "cree_le": T0, "fournit_calque": ident == 1, "retire_le": None} | plus
    return AgentServeur(**champs)


def lire_les_serveurs(instruction, serveurs, jetons) -> list:
    """Les deux lectures d'`agent_serveur` : l'annuaire (chaque serveur et ses jetons, retirés compris), ou les non retirés."""
    tries = sorted(serveurs, key=lambda s: s.id)
    if len(instruction.column_descriptions) == 2:
        return [(s, j) for s in tries for j in [x.id for x in jetons if x.serveur_id == s.id] or [None]]
    return [s for s in tries if s.retire_le is None]


class FausseBase:
    """Une session SQLAlchemy asynchrone qui tient en mémoire. `add` attend le `commit` (ou le vidage qu'un `execute` fait
    avant de s'exécuter, comme l'autovidage) ; `execute` lit le jeton actif, les reçus (aucun) et la version désignée (aucune),
    et rejoue les requêtes de la file d'ordres (les ordres posés, la liste du Centre, les ordres de mission actifs, un ordre
    d'un serveur, la remise, le résultat, l'étape, l'annulation et la purge) d'après leurs paramètres liés ; lot « Piloter les
    missions : le socle » : les listes des missions (`agent_missions`) se lisent et s'effacent aussi."""

    def __init__(self):
        self.serveurs: list = []        # lot « Plusieurs serveurs DCS » : les lignes d'`agent_serveur`
        self.jetons: list = []
        self.capacites: set = set()      # rr-v1.3.0+61 : `role_capabilities`, `(role_id, capacité)`
        self.appartenances: list = []    # lot « rr-v2.0.1+47 » : `(profil, rang, close, statut de l'escadrille)`
        self.ordres: list = []
        self.etats: list = []            # lot « L'état du serveur DCS » : les lignes d'`agent_etat`
        self.missions: list = []         # lot « Piloter les missions : le socle » : les lignes d'`agent_missions`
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
            elif isinstance(objet, AgentServeur):
                objet.id = max((s.id for s in self.serveurs), default=0) + 1
                self.serveurs.append(objet)
            else:
                raise AssertionError(type(objet))
        self.ajoutes = []

    async def get(self, modele, cle, **_):      # lot « rr-v2.0.1+47 » : un profil se relit (`populate_existing`)
        assert modele is Profile
        return self.profils.get(cle)

    async def flush(self):
        self._vider()

    async def commit(self):
        self._vider()
        self.commits += 1

    async def rollback(self):
        self.ajoutes = []
        self.rollbacks += 1

    async def close(self):       # lot « rr-v2.0.1+47 » : la session rendue avant qu'un fichier parte ou arrive
        self.ajoutes = []

    async def execute(self, instruction, parametres=None):
        if isinstance(instruction, TextClause):     # le verrou des gestes sur les serveurs
            return _Resultat([])
        self._vider()
        if isinstance(instruction, Select):
            return self._lire(instruction)
        p = instruction.compile().params
        if isinstance(instruction, Delete) and instruction.table.name == "agent_missions":
            return self._effacer_des_missions(instruction, p)
        if isinstance(instruction, Delete):
            # La purge : seuls les `GARDER` plus récents restent.
            recents = sorted(self.ordres, key=lambda o: (o.emis_le, o.id), reverse=True)[:agent_ordres.GARDER]
            self.ordres = [o for o in self.ordres if o in recents]
            return _Resultat([])
        assert isinstance(instruction, Update)
        if instruction.table.name == "agent_jeton":
            for j in self.jetons:
                if j.id == p["id_1"]:
                    j.ordres_appel_le, j.pilotage_serveur = p["ordres_appel_le"], p["pilotage_serveur"]
                    j.ordres_annonces = p["ordres_annonces"]
            return _Resultat([])
        assert instruction.table.name == "agent_ordre"
        sql = str(instruction.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        if " SET etape=" in sql:        # `en-cours` : l'étape d'un ordre de mission `remis`
            # Les types admis : la liste liée (le `CASE` du téléchargement lie lui aussi un type, en texte).
            types = next(v for c, v in p.items() if c.startswith("type_") and isinstance(v, list))
            touches = [o for o in self.ordres
                       if o.id == p["id_1"] and o.serveur_id == p["serveur_id_1"] and o.etat == p["etat_1"]
                       and o.type in types]
            for o in touches:
                arret = o.type == "machine-arreter"      # lot « rr-v2.0.1+48 »
                if "'telechargement'" in sql:      # lot « rr-v2.0.1+47 » : sur un dépôt seul
                    o.etape = "telechargement" if o.type == "mission-deposer" else o.etape
                elif "ELSE 'preavis'" in sql:
                    o.etape = o.etape if o.etape in ("chargement", "fermeture", "envoi") else "preavis"
                elif "ELSE 'chargement'" in sql:
                    o.etape = o.etape if arret else "chargement"
                elif "THEN 'fermeture'" in sql:
                    o.etape = "fermeture" if arret and o.etape != "envoi" else o.etape
                elif "THEN 'envoi'" in sql:
                    o.etape = "envoi" if arret else o.etape
                else:
                    assert "SET etape=agent_ordre.etape" in sql, sql
        elif "rendu_le" in p and "id_1" not in p:     # les `pose` du serveur, en bloc : tous (retrait) ou les missions (jeton)
            # Lot « La pause automatique » : aussi le choix remplacé, d'une seule instance.
            touches = [o for o in self.ordres if o.serveur_id == p["serveur_id_1"] and o.etat == p["etat_1"]
                       and ("type_1" not in p or o.type in p["type_1"])
                       and ("instance_1" not in p or o.instance == p["instance_1"])]
            for o in touches:
                o.etat, o.rendu_le, o.detail = p["etat"], p["rendu_le"], p["detail"]
        elif "rendu_le" in p and "version" not in p:     # l'annulation d'un ordre encore `pose`
            touches = [o for o in self.ordres
                       if o.id == p["id_1"] and o.serveur_id == p["serveur_id_1"] and o.etat == p["etat_1"]]
            for o in touches:
                o.etat, o.rendu_le, o.detail = p["etat"], p["rendu_le"], p["detail"]
        elif "remis_le" in p:     # la remise : les `pose` de la liste passent à `remis`
            touches = [o for o in self.ordres
                       if o.id in p["id_1"] and o.serveur_id == p["serveur_id_1"] and o.etat == p["etat_1"]]
            for o in touches:
                o.etat, o.remis_le = p["etat"], p["remis_le"]
        else:                   # le résultat : l'ordre `remis` de cet identifiant
            touches = [o for o in self.ordres
                       if o.id == p["id_1"] and o.serveur_id == p["serveur_id_1"] and o.etat == p["etat_1"]]
            for o in touches:
                o.etat, o.rendu_le, o.detail, o.version = p["etat"], p["rendu_le"], p["detail"], p["version"]
        return _Resultat([o.id for o in touches])

    def _effacer_des_missions(self, instruction, p):
        """Les trois effacements des listes : d'un jeton, des instances que l'état ne porte plus, des jetons révoqués."""
        if "instance_1" in p:
            self.missions = [m for m in self.missions if m.jeton_id != p["jeton_id_1"] or m.instance in p["instance_1"]]
        elif "jeton_id_1" in p:
            self.missions = [m for m in self.missions if m.jeton_id != p["jeton_id_1"]]
        else:
            assert "revoque_le IS NOT NULL" in str(instruction.compile(dialect=postgresql.dialect()))
            actifs = {j.id for j in self.jetons if j.revoque_le is None}
            self.missions = [m for m in self.missions if m.jeton_id in actifs]
        return _Resultat([])

    def _lire(self, instruction):
        entite = instruction.column_descriptions[0]["entity"]
        if entite is AgentServeur:
            return _Resultat(lire_les_serveurs(instruction, self.serveurs, self.jetons))
        if entite is AgentJeton:
            return _Resultat([j for j in self.jetons if j.revoque_le is None])
        if entite in (AgentRrlog, AgentVersionDesignee, AgentRapport):
            return _Resultat([])
        if entite is AgentEtat:          # lot « L'état du serveur DCS » : `GET /agent` et `/rr-agent statut`
            p = instruction.compile().params
            jeton_id = p.get("jeton_id_1")
            if isinstance(jeton_id, int):        # la pose d'un ordre de mission : l'état de ce jeton
                return _Resultat([e for e in self.etats if e.jeton_id == jeton_id])
            return _Resultat(self.etats)
        if entite is AgentMissions:
            p = instruction.compile().params
            if "instance_1" in p:
                return _Resultat([m for m in self.missions
                                  if (m.jeton_id, m.instance) == (p["jeton_id_1"], p["instance_1"])])
            return _Resultat([m for m in self.missions if m.jeton_id in p["jeton_id_1"]])
        if entite is RoleCapability:     # rr-v1.3.0+61 : `has_capability(db, roles, capacité)`
            p = instruction.compile().params
            if "role_id_1" not in p:     # la porte de l'application (`_app_access_role_ids`) : tous les rôles d'une capacité
                return _Resultat([r for r, c in sorted(self.capacites) if c == p["capability_1"]])
            return _Resultat([(r,) for r, c in sorted(self.capacites) if c == p["capability_1"] and r in p["role_id_1"]])
        if entite is SquadronMembership:     # lot « rr-v2.0.1+47 » : le chef ou l'adjoint d'une escadrille active
            p = instruction.compile().params
            if "role_1" not in p:            # les autres lectures des appartenances : aucune
                return _Resultat([])
            rangs = p["role_1"] if isinstance(p["role_1"], list) else [p["role_1"]]
            return _Resultat([1 for profil, rang, close, statut in self.appartenances
                              if profil == p["profile_id_1"] and rang in rangs and not close and statut == p["status_1"]])
        assert entite is AgentOrdre
        p = instruction.compile().params
        if "rendu_le_1" in p:   # lot « La pause automatique » : les ordres faits de ces serveurs, depuis le dernier état
            return _Resultat([o for o in self.ordres
                              if o.serveur_id in p["serveur_id_1"] and o.etat == p["etat_1"] and o.type in p["type_1"]
                              and o.rendu_le is not None and o.rendu_le >= p["rendu_le_1"]])
        if "id_1" in p:         # un ordre d'un serveur
            return _Resultat([o for o in self.ordres
                              if o.id == p["id_1"] and o.serveur_id == p["serveur_id_1"]])
        if "emis_le_1" in p:    # les ordres posés, non expirés (le délai dépend du type), dans l'ordre d'émission
            posees = [o for o in self.ordres
                      if o.serveur_id == p["serveur_id_1"] and o.etat == p["etat_1"]
                      and o.emis_le > p["emis_le_1" if o.type in p["type_1"] else "emis_le_2"]]
            return _Resultat(sorted(posees, key=lambda o: (o.emis_le, o.id))[:p["param_1"]])
        if "etat_1" in p:       # les ordres de mission actifs, d'un serveur ou de tous
            vifs = [o for o in self.ordres
                    if o.type in p["type_1"] and o.etat in p["etat_1"]
                    and p.get("serveur_id_1", o.serveur_id) == o.serveur_id]
            return _Resultat(sorted(vifs, key=lambda o: (o.emis_le, o.id)))
        # la liste du Centre : les plus récents d'abord (lot « rr-v2.0.1+47 » : des seuls types demandés)
        vus = [o for o in self.ordres if "type_1" not in p or o.type in p["type_1"]]
        return _Resultat(sorted(vus, key=lambda o: (o.emis_le, o.id), reverse=True)[:p["param_1"]])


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
    """Pose un jeton au registre, au serveur 1 (créé au besoin) sauf `serveur_id`, et rend le clair."""
    clair, empreinte = agent.nouveau_jeton()
    serveur_id = plus.pop("serveur_id", 1)
    if not any(s.id == serveur_id for s in db.serveurs):
        db.serveurs.append(serveur_dcs(serveur_id))
    db.jetons.append(AgentJeton(
        id=db.prochain(), serveur_id=serveur_id, empreinte=empreinte, emis_le=T0, emis_par=ADMIN["id"],
        revoque_le=T0 if revoque else None, **plus))
    return clair


def poser(db: FausseBase, ordre_id: str, il_y_a: timedelta = timedelta(0), etat: str = "pose", type: str = "rrlog",
          **plus) -> AgentOrdre:
    """Un ordre au registre, émis `il_y_a` avant T0."""
    o = AgentOrdre(id=ordre_id, type=type, etat=etat, emis_le=T0 - il_y_a, par_id=ADMIN["id"], par_nom="Kestrel",
                   source="centre", **({"serveur_id": 1} | plus))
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
                               remis_le=T0 - remis_il_y_a if remis_il_y_a is not None else None,
                               type="rrlog", preavis_s=None)      # lot « Piloter les missions » : le délai les lit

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

    async def remise_perdue(db, ids, maintenant, **serveur):
        await vraie_remise(db, ids, maintenant, **serveur)     # l'autre attente a gagné, entre la lecture et ce `UPDATE`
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


def test_canal_jeton_revoque_pendant_l_attente(banc, monkeypatch):
    """Le jeton est revérifié avant la remise : révoqué (ou remplacé) pendant l'attente, il reçoit 401 et l'ordre reste `pose`."""
    jeton = donner_un_jeton(banc.db)
    revoques: list[float] = []

    async def attente_ou_le_jeton_tombe(secondes, depuis=None):
        revoques.append(secondes)
        banc.db.jetons[0].revoque_le = T0         # révoqué ou remplacé pendant l'attente...
        poser(banc.db, "tard", 1 * MIN)            # ... et un ordre est posé
        return True

    monkeypatch.setattr(agent_ordres, "attendre", attente_ou_le_jeton_tombe)
    r = lire(banc, jeton, 12)
    assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}
    assert revoques == [12]
    assert [(o.id, o.etat, o.remis_le) for o in banc.db.ordres] == [("tard", "pose", None)]
    assert banc.db.rollbacks >= 1


def test_plafond_du_corps_d_un_resultat(banc):
    """`POST /api/agent/ordres/{id}` a son plafond, 64 Kio : au-delà, 413 comme les autres plafonds (avant la lecture)."""
    from app import defense

    jeton = donner_un_jeton(banc.db)
    assert defense.PLAFOND_ORDRE == 65_536 == defense.plafond_du_corps(CANAL + "/x") == defense.plafond_du_corps(CANAL + "/a-b-1")
    assert defense.plafond_du_corps("/api/agent/rrlog") == 33_554_432 and defense.plafond_du_corps(CANAL) == 8_388_608
    entetes = {"Authorization": f"Bearer {jeton}", "Content-Type": "application/json"}
    r = banc.client.post(f"{CANAL}/x1", content=b"{}", headers={**entetes, "content-length": str(65_537)})
    assert r.status_code == 413 and r.json() == {"detail": "Requête trop volumineuse."}
    # Sans `Content-Length` (par morceaux) : les octets se comptent à la lecture.
    r = banc.client.post(f"{CANAL}/x1", content=iter([b" " * 40_000, b" " * 30_000]), headers=entetes)
    assert r.status_code == 413
    # À 64 Kio pile, le corps passe la garde (ici : 404, l'ordre n'existe pas).
    debut, fin = b'{"statut": "fait", "detail": "', b'"}'
    corps = debut + b"x" * (65_536 - len(debut) - len(fin)) + fin
    assert len(corps) == 65_536
    r = banc.client.post(f"{CANAL}/x1", content=corps, headers=entetes)
    assert r.status_code == 404


def test_canal_resultat_nettoye(banc):
    """`detail` et `version` : sans `NUL`, un demi-substitut remplacé, puis tronqués ; jamais refusés pour cela."""
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "n1", etat="remis", remis_le=T0)
    corps = b'{"statut": "fait", "detail": "a\\u0000b\\ud800c", "version": "RRA\\u0000-V1\\udfff"}'
    r = banc.client.post(f"{CANAL}/n1", content=corps, headers={"Authorization": f"Bearer {jeton}", "Content-Type": "application/json"})
    assert r.status_code == 200 and r.json() == {"ok": True}
    o = banc.db.ordres[0]
    assert (o.detail, o.version) == ("ab?c", "RRA-V1?")
    o.detail.encode("utf-8")                         # rangeable : rien d'inencodable
    # Le nettoyage précède la troncature : les NUL ne mangent pas la place du texte.
    poser(banc.db, "n2", etat="remis", remis_le=T0)
    r = rendre(banc, jeton, "n2", {"statut": "echec", "detail": "\u0000" * 300 + "y" * 250})
    assert r.status_code == 200
    assert next(o for o in banc.db.ordres if o.id == "n2").detail == "y" * 200


# --- Le SQL de la file, figé : les requêtes compilées (PostgreSQL, valeurs en clair) ----------------------------------------


class _Enregistreur:
    """Une session qui ne garde que les requêtes qu'on lui passe."""

    def __init__(self):
        self.requetes: list = []

    async def execute(self, instruction, parametres=None):
        self.requetes.append(instruction)
        return _Resultat([])


def _sql(instruction) -> str:
    texte = str(instruction.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    return re.sub(r"\s+", " ", texte).strip()


def test_sql_ordres_poses():
    base = _Enregistreur()
    asyncio.run(agent_ordres.ordres_poses(base, T0, 7))
    sql = _sql(base.requetes[0])
    seuil = (T0 - agent_ordres.EXPIRE_APRES).isoformat(sep=" ")[:19]
    assert "FROM agent_ordre" in sql and "agent_ordre.etat = 'pose'" in sql
    assert "agent_ordre.serveur_id = 7" in sql                                          # ceux de ce serveur seulement
    assert re.search(r"agent_ordre\.emis_le > '%s" % re.escape(seuil), sql), sql        # la borne stricte, 15 min avant
    assert "agent_ordre.emis_le >=" not in sql
    assert "ORDER BY agent_ordre.emis_le, agent_ordre.id" in sql and "DESC" not in sql
    assert sql.endswith("LIMIT %d" % agent_ordres.PAR_APPEL)


def test_sql_remise_et_resultat():
    base = _Enregistreur()
    asyncio.run(agent_ordres.remettre(base, ["a", "b"], T0, serveur_id=7))
    asyncio.run(agent_ordres.rendre(base, "a", "fait", "ok", "RRA-V1.7.0", T0, serveur_id=7))
    remise, rendu = (_sql(r) for r in base.requetes)
    assert remise.startswith("UPDATE agent_ordre SET etat='remis', remis_le=")
    assert "agent_ordre.id IN ('a', 'b')" in remise and "agent_ordre.etat = 'pose'" in remise
    assert "agent_ordre.serveur_id = 7" in remise and "agent_ordre.serveur_id = 7" in rendu
    assert remise.endswith("RETURNING agent_ordre.id")
    assert rendu.startswith("UPDATE agent_ordre SET etat='fait', rendu_le=")
    assert "detail='ok'" in rendu and "version='RRA-V1.7.0'" in rendu
    assert "agent_ordre.id = 'a'" in rendu and "agent_ordre.etat = 'remis'" in rendu
    assert rendu.endswith("RETURNING agent_ordre.id")


def test_sql_purge_et_liste_du_centre():
    base = _Enregistreur()
    asyncio.run(agent_ordres.purger(base))
    purge = _sql(base.requetes[0])
    assert purge.startswith("DELETE FROM agent_ordre WHERE (agent_ordre.id NOT IN (SELECT agent_ordre.id FROM agent_ordre ")
    assert "ORDER BY agent_ordre.emis_le DESC, agent_ordre.id DESC" in purge       # les plus récents sont gardés
    assert purge.endswith("LIMIT %d))" % agent_ordres.GARDER)
    asyncio.run(agent_ordres.vue_centre(base, T0, []))
    liste = _sql(base.requetes[1])
    assert "ORDER BY agent_ordre.emis_le DESC, agent_ordre.id DESC" in liste and liste.endswith("LIMIT %d" % agent_ordres.LISTE)
    assert "WHERE" not in liste


# --- Le réveil de bout en bout ---------------------------------------------------------------------------------


def _attendre_qu_une_attente_commence(delai: float = 5.0) -> bool:
    fin = time.monotonic() + delai
    while time.monotonic() < fin:
        if agent_ordres._attentes:
            return True
        time.sleep(0.01)
    return False


def test_canal_reveil_de_bout_en_bout(banc):
    """Avec le vrai `attendre` : l'attente de la route est débloquée par la pose d'un ordre (`200`, bien avant son délai) ;
    rien venu, elle rend `204` à la fin du délai ; `_attentes` est vide dans les deux cas."""
    jeton = donner_un_jeton(banc.db)
    assert agent_ordres._attentes == set()
    reponse = {}

    def appel():
        t = time.monotonic()
        reponse["r"] = lire(banc, jeton, 15)
        reponse["duree"] = time.monotonic() - t

    fil = threading.Thread(target=appel)
    fil.start()
    assert _attendre_qu_une_attente_commence(), "l'attente de la route n'a pas commencé"
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 201     # pose, puis `signaler()`
    fil.join(10)
    assert not fil.is_alive()
    assert reponse["r"].status_code == 200 and [o["type"] for o in reponse["r"].json()["ordres"]] == ["rrlog"]
    assert reponse["duree"] < 5                                  # le délai demandé était de 15 s (tenu à 18 au plus)
    assert agent_ordres._attentes == set()
    # Rien venu : `204` à la fin du délai, `_attentes` vide.
    debut = time.monotonic()
    r = lire(banc, jeton, 1)
    assert r.status_code == 204 and 0.9 < time.monotonic() - debut < 5
    assert agent_ordres._attentes == set()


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
    assert set(ordres) == {"liste"}          # l'écoute et le jeton se lisent par serveur
    [s] = banc.centre.get(CENTRE).json()["serveurs"]
    assert s["jeton"] is not None and (s["a_l_ecoute"], s["ecoute_le"]) == (False, None)
    assert len(ordres["liste"]) == 1
    x = ordres["liste"][0]
    assert x == {"id": x["id"], "type": "agent-version", "etat": "pose", "emis_le": T0.isoformat(),
                 "par": {"nom": "Kestrel", "source": "centre"}, "remis_le": None, "rendu_le": None,
                 "detail": None, "version": None, "serveur": {"id": 1, "nom": "Serveur DCS"},
                 # lot « Piloter les missions » : nuls pour un ordre d'aujourd'hui
                 # lot « La pause automatique » : la règle aussi
                 "instance": None, "mission": None, "etape": None, "preavis_s": None, "regle": None}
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
    assert [x["id"] for x in r.json()["ordres"]["liste"]] == ["p1"]
    assert r.json()["serveurs"] == []

    def ecoute():
        return banc.centre.get(CENTRE).json()["serveurs"][0]
    # Avec un jeton actif : sans appel, puis à 60 s (à l'écoute), à 61 s (plus).
    jeton = donner_un_jeton(banc.db)
    j = banc.db.jetons[0]
    o = ecoute()
    assert o["a_l_ecoute"] is False and o["ecoute_le"] is None
    j.ordres_appel_le = T0 - timedelta(seconds=60)
    o = ecoute()
    assert o["a_l_ecoute"] is True and o["ecoute_le"] == (T0 - timedelta(seconds=60)).isoformat()
    j.ordres_appel_le = T0 - timedelta(seconds=61)
    assert ecoute()["a_l_ecoute"] is False
    # Un appel du canal rend la pastille vraie.
    assert lire(banc, jeton).status_code == 204
    assert ecoute()["a_l_ecoute"] is True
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


# --- rr-v1.3.0+61 : `poser`, le droit « Piloter l'agent » au Centre, le réveil des résultats -------------------------------

PILOTE = {"id": "333", "name": "Hunter", "roles": ["800000000000000001", "800000000000000009"]}
ROLE_PILOTE_AGENT = "800000000000000001"


def test_poser(banc):
    """`poser` : la forme de l'ordre, sans commit ni journal ni signal ; la file garde ses 200 plus récents."""
    avant = agent_ordres.generation()
    o = asyncio.run(agent_ordres.poser(banc.db, "agent-maj", serveur_id=1, par_id="42", par_nom="n" * 150, source="discord"))
    assert (o.type, o.etat, o.emis_le, o.par_id, o.par_nom, o.source) == ("agent-maj", "pose", T0, "42", "n" * 100, "discord")
    assert len(o.id) == 36 and o.remis_le is None and o.rendu_le is None
    assert banc.db.commits == 0 and banc.db.journal == [] and agent_ordres.generation() == avant
    assert banc.db.ordres == [o]           # ajouté à la session, vidé par la purge (l'autovidage), jamais validé
    banc.db.ordres.clear()
    for i in range(200):
        poser(banc.db, f"vieux{i:03d}", timedelta(hours=2) + timedelta(seconds=200 - i))
    asyncio.run(agent_ordres.poser(banc.db, "rrlog", serveur_id=1, par_id="42", par_nom="x", source="centre"))
    assert len(banc.db.ordres) == 200 and "vieux000" not in {x.id for x in banc.db.ordres} and banc.db.commits == 0


def test_centre_pilote_pose_et_lit(banc):
    """Un non-administrateur qui a `agent.pilot` : `POST` 201, `GET` réduit aux clés `ordres`, `etat` et `serveurs` ; sans le
    droit : 403."""
    banc.db.capacites = {(ROLE_PILOTE_AGENT, "agent.pilot")}
    donner_un_jeton(banc.db)
    # Sans le droit (un autre rôle) : 403 aux deux routes, rien d'écrit.
    banc.acteur["user"] = {"id": "444", "name": "Odin", "roles": ["800000000000000009"]}
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 403
    r = banc.centre.get(CENTRE)
    assert r.status_code == 403 and r.json() == {"detail": "Réservé à l'administrateur."}
    assert banc.db.ordres == [] and banc.db.journal == []
    # Avec le droit : 201, ordre posé au nom du Centre, une ligne au journal.
    banc.acteur["user"] = PILOTE
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "agent-version"})
    assert r.status_code == 201 and set(r.json()["ordres"]) == {"liste"}
    assert [(o.type, o.source, o.par_id) for o in banc.db.ordres] == [("agent-version", "centre", "333")]
    assert [(j.action, j.par_id) for j in banc.db.journal] == [("agent.ordre.pose", 333)]
    # `GET` : les clés `ordres` (la liste), `etat` (lot « L'état du serveur DCS ») et
    # `serveurs` (lot « Plusieurs serveurs DCS » : sans jeton ni mise à jour).
    r = banc.centre.get(CENTRE)
    assert r.status_code == 200 and set(r.json()) == {
        "ordres", "etat", "serveurs", "rapports", "peut_piloter", "peut_gerer_missions"}      # lot « rr-v2.0.1+47 »
    assert r.json()["serveurs"] == [{"id": 1, "nom": "Serveur DCS", "jeton_actif": True, "a_l_ecoute": False, "ecoute_le": None,
                                     "passage": None, "diagnostic": False,
                                     "pilotage_serveur": None, "ordres_missions": []}]   # lot « Piloter les missions »
    assert [x["type"] for x in r.json()["ordres"]["liste"]] == ["agent-version"]
    banc.db.jetons[0].revoque_le = T0
    assert banc.centre.get(CENTRE).json()["serveurs"][0]["jeton_actif"] is False
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 409
    # Un administrateur : la lecture complète, le jeton et la version par serveur.
    banc.acteur["user"] = ADMIN
    r = banc.centre.get(CENTRE)
    assert set(r.json()) == {"serveurs", "ordres", "etat", "recus", "battleground", "rapports",   # « Le diagnostic »
                             "peut_piloter", "peut_gerer_missions"}      # lot « rr-v2.0.1+47 »
    [s] = r.json()["serveurs"]
    assert s["jeton"] is None and "maj" in s


def test_canal_le_resultat_reveille_le_suivi(banc):
    """`POST /api/agent/ordres/{id}` signale le résultat après son commit, et seulement alors."""
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "x1", etat="remis", remis_le=T0)
    g = agent_ordres.generation_rendu()
    assert rendre(banc, jeton, "x1", {"statut": "boum"}).status_code == 422 and agent_ordres.generation_rendu() == g
    assert rendre(banc, jeton, "inconnu", {"statut": "fait"}).status_code == 404 and agent_ordres.generation_rendu() == g
    assert rendre(banc, jeton, "x1", {"statut": "fait"}).status_code == 200 and agent_ordres.generation_rendu() == g + 1
    assert rendre(banc, jeton, "x1", {"statut": "fait"}).status_code == 404 and agent_ordres.generation_rendu() == g + 1
    # La pose d'un ordre ne signale pas un résultat.
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 201
    assert agent_ordres.generation_rendu() == g + 1


def test_peut_piloter_agent_et_api_me(banc, monkeypatch):
    """`peut_piloter_agent` : administrateur, ou un rôle qui a `agent.pilot` (sans lecture en base quand il n'y a aucun rôle) ;
    `GET /api/me` expose `agent.pilot`, toujours aux administrateurs, jamais à l'invité."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from app import api as api_module
    from app.capabilities import AGENT_PILOT, peut_piloter_agent

    assert AGENT_PILOT == "agent.pilot" and "agent.pilot" in api_module._EXPOSED_CAPABILITIES
    banc.db.capacites = {(ROLE_PILOTE_AGENT, "agent.pilot")}
    assert asyncio.run(peut_piloter_agent(banc.db, ADMIN)) is True
    assert asyncio.run(peut_piloter_agent(banc.db, PILOTE)) is True
    assert asyncio.run(peut_piloter_agent(banc.db, {"id": "444", "roles": ["800000000000000009"]})) is False
    assert asyncio.run(peut_piloter_agent(banc.db, {"id": "444", "roles": []})) is False
    assert asyncio.run(peut_piloter_agent(banc.db, {"id": "444", "invite": True, "roles": []})) is False

    base = MagicMock()
    base.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))

    async def cap(db, roles, capacite):
        return capacite == "agent.pilot" and ROLE_PILOTE_AGENT in roles

    def moi(user):
        with patch.object(api_module, "has_capability", cap), \
                patch.object(api_module, "can_create_event", AsyncMock(return_value=False)), \
                patch.object(api_module, "has_command_access", AsyncMock(return_value=False)), \
                patch.object(api_module, "get_name_strip_tokens", AsyncMock(return_value=[])), \
                patch.object(api_module, "_read_wing_dict", AsyncMock(return_value=None)):
            return asyncio.run(api_module.read_me(user=user, db=base))["capabilities"]

    assert "agent.pilot" in moi(ADMIN)                                   # un administrateur l'a toujours
    assert "agent.pilot" in moi(PILOTE)                                  # un rôle qui le porte
    assert "agent.pilot" not in moi({"id": "444", "name": "Odin", "roles": ["800000000000000009"]})
    assert "agent.pilot" not in moi({"id": "555", "name": "Invité", "roles": [], "invite": True, "invite_jusqua": "2999-01-01T00:00:00+00:00"})
