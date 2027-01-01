"""Lot « Plusieurs serveurs DCS » (migration 0069) -- un jeton, une version désignée et une file d'ordres par serveur, les
quatre routes des serveurs et du calque, et ce que le Centre lit de chacun.

Hors ligne : la base est une session simulée en mémoire qui rejoue les instructions SQLAlchemy des routes d'après leur clause
`WHERE`, leur tri et leur borne. Les contraintes de la base (un jeton actif par serveur, un nom par serveur, un seul
fournisseur du calque) sont celles de PostgreSQL et ne se rejouent pas ici.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import sys
import warnings
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import itsdangerous
import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import BooleanClauseList, Grouping, Null, TextClause, True_
from sqlalchemy.sql.selectable import Select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# À son import, `starlette.testclient` émet un DeprecationWarning d'anyio : on n'ignore que celui-là.
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from starlette.testclient import TestClient

from app import agent, agent_discord, agent_ordres, connexion_secours
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import (
    AgentCalque, AgentEtat, AgentJeton, AgentMissions, AgentOrdre, AgentRapport, AgentRrlog, AgentServeur,
    AgentVersionDesignee, CommandJournal, Profile, RoleCapability,
)
from test_agent_battleground import calque, corps_json
from test_agent_discord import corps as interaction

CENTRE = "/api/command/agent"
ADMIN = {"id": "111", "name": "Kestrel", "roles": []}
ROLE_PILOTE_AGENT = "800000000000000001"
PILOTE = {"id": "333", "name": "Hunter", "roles": [ROLE_PILOTE_AGENT]}
MEMBRE = {"id": "222", "name": "Odin", "roles": []}
T0 = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)
SHA = "3f9ac04e7d21b8e65a0f4c9d2e71b3a8c6d05f19e4a7b2c8d3e6f0a1b9c4e21e"
VERSIONS = ("RRA-V1.3.0", "RRA-V1.3.1")


def cookie_de_session(user: dict) -> str:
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


def _vrai(clause, ligne) -> bool:
    if clause is None:
        return True
    if isinstance(clause, Grouping):                 # un membre d'un « ou », entre parenthèses
        return _vrai(clause.element, ligne)
    if isinstance(clause, BooleanClauseList):
        # Lot « Piloter les missions » : les ordres posés ont un « ou » (le délai dépend du type).
        assert clause.operator in (operators.and_, operators.or_)
        reunir = all if clause.operator is operators.and_ else any
        return reunir(_vrai(c, ligne) for c in clause.clauses)
    gauche, op, droite = getattr(ligne, clause.left.name), clause.operator, clause.right
    if op in (operators.is_, operators.is_not):
        attendu = None if isinstance(droite, Null) else isinstance(droite, True_)
        return (gauche is attendu) == (op is operators.is_)
    valeur = droite.value
    if op is operators.eq:
        return gauche == valeur
    if op is operators.ne:
        return gauche != valeur
    if op is operators.gt:
        return gauche > valeur
    if op is operators.ge:          # lot « La pause automatique » : les ordres faits depuis le dernier état
        return gauche is not None and gauche >= valeur
    if op is operators.not_in_op:
        return gauche not in valeur
    assert op is operators.in_op, op
    return gauche in valeur


class FausseBase:
    TABLES = (AgentServeur, AgentJeton, AgentOrdre, AgentVersionDesignee, AgentCalque, AgentRrlog, AgentEtat,
              AgentRapport, CommandJournal, AgentMissions)

    def __init__(self):
        self.lignes: dict = {modele: [] for modele in self.TABLES}
        self.ajoutes: list = []
        self.capacites: set = {(ROLE_PILOTE_AGENT, "agent.pilot")}
        self.profils = {int(ADMIN["id"]): SimpleNamespace(global_name="Kestrel", username="kestrel")}
        self.commits = 0
        self.gestes: list = []           # dans l'ordre : "verrou", "lit:<table>", "rollback", "commit"
        self.sur_rollback = None         # un geste joué une fois, au prochain `rollback` (un changement « entre-temps »)
        self._id = 0

    def __getitem__(self, modele) -> list:
        self._vider()
        return self.lignes[modele]

    def add(self, objet):
        self.ajoutes.append(objet)

    def _vider(self):
        for objet in self.ajoutes:
            if objet.__class__ in (AgentServeur, AgentJeton) and objet.id is None:
                self._id += 1
                # Les serveurs comptent de 1 en 1, comme leur séquence ; les jetons ont les leurs.
                objet.id = len(self.lignes[AgentServeur]) + 1 if objet.__class__ is AgentServeur else 100 + self._id
            self.lignes[objet.__class__].append(objet)
        self.ajoutes = []

    async def get(self, modele, cle, **_):        # lot « rr-v2.0.1+47 » : `populate_existing`
        assert modele is Profile
        return self.profils.get(cle)

    async def delete(self, objet):
        self.lignes[objet.__class__].remove(objet)

    async def flush(self):
        self._vider()

    async def close(self):          # lot « rr-v2.0.1+47 » : la session rendue avant la réception d'un dépôt
        pass

    async def commit(self):
        self._vider()
        self.commits += 1
        self.gestes.append("commit")

    async def rollback(self):
        self.ajoutes = []
        self.gestes.append("rollback")
        geste, self.sur_rollback = self.sur_rollback, None
        if geste:
            geste()

    async def execute(self, instruction, parametres=None):
        if isinstance(instruction, TextClause):     # le verrou des émissions de jeton et des gestes sur les serveurs
            assert "pg_advisory_xact_lock" in str(instruction) and parametres == {"cle": agent.VERROU_JETON}
            self.gestes.append("verrou")
            return _Resultat([])
        self._vider()
        if isinstance(instruction, Select):
            entite = instruction.column_descriptions[0]["entity"]
            self.gestes.append("lit:" + entite.__tablename__)
            return self._lire(instruction)
        modele = next(m for m in (*self.TABLES,) if m.__tablename__ == instruction.table.name)
        lignes = self.lignes[modele]
        if instruction.is_insert:                   # l'état ou la liste d'un jeton (« insérer ou remplacer »)
            p = instruction.compile(dialect=postgresql.dialect()).params
            cles = [c.name for c in modele.__table__.primary_key]
            lignes[:] = [e for e in lignes if any(getattr(e, c) != p[c] for c in cles)]
            lignes.append(SimpleNamespace(**{c.name: p[c.name] for c in modele.__table__.columns}))
            return _Resultat([])
        if instruction.is_delete:
            # L'état et les listes des missions des jetons révoqués.
            if modele in (AgentEtat, AgentMissions) and "revoque_le" in str(instruction.compile(dialect=postgresql.dialect())):
                revoques = {j.id for j in self.lignes[AgentJeton] if j.revoque_le is not None}
                lignes[:] = [e for e in lignes if e.jeton_id not in revoques]
            elif modele is AgentRapport and isinstance(instruction.whereclause, BooleanClauseList):
                # La purge des rapports : ceux du serveur, hors de ses plus récents (la sous-requête, rejouée).
                du_serveur, hors = instruction.whereclause.clauses
                assert hors.operator is operators.not_in_op
                gardes = set(self._lire(hors.right.element).all())
                lignes[:] = [ligne for ligne in lignes if not (_vrai(du_serveur, ligne) and ligne.id not in gardes)]
            elif modele is not AgentOrdre:          # la purge des ordres : aucun test n'atteint sa borne
                lignes[:] = [ligne for ligne in lignes if not _vrai(instruction.whereclause, ligne)]
            return _Resultat([])
        p = instruction.compile(dialect=postgresql.dialect()).params
        touches = [ligne for ligne in lignes if _vrai(instruction.whereclause, ligne)]
        for ligne in touches:
            for colonne in modele.__table__.columns:
                if colonne.name in p:
                    setattr(ligne, colonne.name, p[colonne.name])
        return _Resultat([ligne.id for ligne in touches] if modele is AgentOrdre else [])

    def _lire(self, instruction):
        premier = instruction.column_descriptions[0]
        modele = premier["entity"]
        if modele is RoleCapability:
            p = instruction.compile().params
            roles = p.get("role_id_1")
            return _Resultat([r for r, c in sorted(self.capacites)
                              if c == p["capability_1"] and (roles is None or r in roles)])
        if modele not in self.lignes:               # les sessions de Débrief : aucune
            return _Resultat([])
        if modele is AgentServeur and len(instruction.column_descriptions) == 2:     # l'annuaire
            paires = []
            for s in sorted(self.lignes[AgentServeur], key=lambda s: s.id):
                siens = [j.id for j in self.lignes[AgentJeton] if j.serveur_id == s.id]
                paires += [(s, j) for j in siens or [None]]
            return _Resultat(paires)
        lignes = [ligne for ligne in self.lignes[modele] if _vrai(instruction.whereclause, ligne)]
        for critere in reversed(instruction._order_by_clauses):
            decroissant = getattr(critere, "modifier", None) is operators.desc_op
            nom = critere.element.name if decroissant else critere.name
            lignes.sort(key=lambda ligne: getattr(ligne, nom), reverse=decroissant)
        if instruction._limit_clause is not None:
            lignes = lignes[:instruction._limit_clause.value]
        if premier["expr"] is not modele and len(instruction.column_descriptions) == 1:     # une colonne seule
            lignes = [getattr(ligne, premier["name"]) for ligne in lignes]
        return _Resultat(lignes)


# --- Le banc ------------------------------------------------------------------------


@pytest.fixture
def banc(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", True)
    monkeypatch.setattr(settings, "DEBRIEF_STORAGE_DIR", str(tmp_path))
    horloge = {"t": T0}
    monkeypatch.setattr(agent_ordres, "_maintenant", lambda: horloge["t"])

    async def releases():
        return {"disponible": True, "releases": [{"version": v, "publiee_le": None, "sha256": SHA} for v in VERSIONS]}

    monkeypatch.setattr(agent, "lister_releases", releases)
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
            db=db, acteur=acteur, dossier=tmp_path, horloge=horloge,
            client=TestClient(app, follow_redirects=False),                 # l'agent : aucun cookie
            centre=TestClient(app, follow_redirects=False, headers={"cookie": cookie_de_session(ADMIN)}),
        )
    finally:
        app.dependency_overrides.clear()


def ajouter(banc, nom: str) -> SimpleNamespace:
    r = banc.centre.post(CENTRE + "/serveurs", json={"nom": nom})
    assert r.status_code == 201, r.text
    return SimpleNamespace(**r.json())


def deux(banc) -> tuple[SimpleNamespace, SimpleNamespace]:
    return ajouter(banc, "Alpha"), ajouter(banc, "Bravo")


def etat(banc) -> dict:
    r = banc.centre.get(CENTRE)
    assert r.status_code == 200, r.text
    return r.json()


def bearer(jeton: str, **en_tetes) -> dict:
    return {"Authorization": f"Bearer {jeton}", **en_tetes}


def lire_les_ordres(banc, jeton: str, **en_tetes):
    return banc.client.get("/api/agent/ordres?attente=0", headers=bearer(jeton, **en_tetes))


def types_remis(banc, jeton: str) -> list[str]:
    r = lire_les_ordres(banc, jeton)
    assert r.status_code in (200, 204)
    return [o["type"] for o in r.json()["ordres"]] if r.status_code == 200 else []


def actifs(banc) -> dict[int, AgentJeton]:
    return {j.serveur_id: j for j in banc.db[AgentJeton] if j.revoque_le is None}


def journal(banc) -> list[tuple[str, str | None]]:
    return [(j.action, j.objet) for j in banc.db[CommandJournal]]


# --- Les jetons ------------------------------------------------------------------------


def test_deux_serveurs_deux_jetons_acceptes(banc):
    a, b = deux(banc)
    assert (a.id, a.nom, b.id, b.nom) == (1, "Alpha", 2, "Bravo") and a.jeton != b.jeton and a.emis_le
    assert set(actifs(banc)) == {1, 2}
    for s in (a, b):
        assert lire_les_ordres(banc, s.jeton).status_code == 204
    assert [s.fournit_calque for s in banc.db[AgentServeur]] == [True, False]      # le premier créé fournit le calque


def test_sans_serveur_le_premier_jeton_cree_serveur_dcs(banc):
    assert etat(banc)["serveurs"] == []
    r = banc.centre.post(CENTRE + "/jeton")
    assert r.status_code == 201
    [s] = banc.db[AgentServeur]
    assert (s.nom, s.fournit_calque) == ("Serveur DCS", True)
    assert [x["nom"] for x in etat(banc)["serveurs"]] == ["Serveur DCS"]


def test_remplacer_un_jeton_laisse_l_autre_et_garde_le_mode(banc):
    a, b = deux(banc)
    assert banc.centre.put(CENTRE + "/mode?serveur=1", json={"mode": "automatique"}).status_code == 200
    ancien = actifs(banc)[1]
    ancien.pilotage_serveur, ancien.maintenant_le, ancien.annonce_le = True, T0, T0
    neuf = banc.centre.post(CENTRE + "/jeton?serveur=1").json()["jeton"]
    assert lire_les_ordres(banc, a.jeton).status_code == 401
    assert lire_les_ordres(banc, neuf).status_code == 204 and lire_les_ordres(banc, b.jeton).status_code == 204
    jeton = actifs(banc)[1]
    assert jeton.mode_impose == "automatique"
    assert jeton.maintenant_le is None and jeton.annonce_le is None and jeton.pilotage_serveur is None
    assert actifs(banc)[2].mode_impose is None


def test_revoquer_un_jeton_garde_le_serveur(banc):
    a, b = deux(banc)
    assert banc.centre.delete(CENTRE + "/jeton?serveur=1").status_code == 204
    assert lire_les_ordres(banc, a.jeton).status_code == 401 and lire_les_ordres(banc, b.jeton).status_code == 204
    premier, second = etat(banc)["serveurs"]
    assert premier["jeton"] is None and premier["nom"] == "Alpha" and second["jeton"] is not None
    assert banc.centre.delete(CENTRE + "/jeton?serveur=1").json() == {"detail": "Aucun jeton actif."}


# --- Les ordres --------------------------------------------------------------------------


def test_un_ordre_ne_part_qu_a_son_serveur(banc):
    a, b = deux(banc)
    assert banc.centre.post(CENTRE + "/ordres?serveur=1", json={"type": "rrlog"}).status_code == 201
    assert types_remis(banc, b.jeton) == []
    [remis] = lire_les_ordres(banc, a.jeton).json()["ordres"]
    corps = {"statut": "fait"}
    r = banc.client.post(f"/api/agent/ordres/{remis['id']}", json=corps, headers=bearer(b.jeton))
    assert r.status_code == 404 and banc.db[AgentOrdre][0].etat == "remis"
    assert banc.client.post(f"/api/agent/ordres/{remis['id']}", json=corps, headers=bearer(a.jeton)).status_code == 200
    # Dix ordres plus anciens pour l'autre serveur ne prennent pas la place du sien dans l'appel.
    for _ in range(agent_ordres.PAR_APPEL):
        banc.centre.post(CENTRE + "/ordres?serveur=1", json={"type": "rrlog"})
    banc.horloge["t"] = T0 + MIN
    banc.centre.post(CENTRE + "/ordres?serveur=2", json={"type": "agent-maj"})
    assert types_remis(banc, b.jeton) == ["agent-maj"]
    assert types_remis(banc, a.jeton) == ["rrlog"] * agent_ordres.PAR_APPEL


def test_l_ecoute_se_lit_par_serveur_apres_un_ordre(banc):
    a, b = deux(banc)
    lire_les_ordres(banc, b.jeton)
    r = banc.centre.post(CENTRE + "/ordres?serveur=2", json={"type": "agent-maj"})
    assert set(r.json()["ordres"]) == {"liste"}
    assert r.json()["ordres"]["liste"][0]["serveur"] == {"id": 2, "nom": "Bravo"}
    lu = etat(banc)
    assert [s["a_l_ecoute"] for s in lu["serveurs"]] == [False, True]


@pytest.mark.parametrize("en_tete, attendu", [("1", True), ("0", False), (None, None), ("oui", None)])
def test_en_tete_de_pilotage_du_serveur(banc, en_tete, attendu):
    a = ajouter(banc, "Alpha")
    jeton = actifs(banc)[1]
    jeton.pilotage_serveur = True if attendu is not True else None      # ce que disait l'appel précédent
    en_tetes = {} if en_tete is None else {"X-RR-Agent-Pilotage-Serveur": en_tete}
    assert lire_les_ordres(banc, a.jeton, **en_tetes).status_code == 204
    assert jeton.pilotage_serveur is attendu and etat(banc)["serveurs"][0]["pilotage_serveur"] is attendu


# --- La version, le mode, « maintenant » ------------------------------------------------


def test_version_mode_et_maintenant_par_serveur(banc):
    a, b = deux(banc)
    for serveur, version in ((1, VERSIONS[0]), (2, VERSIONS[1])):
        r = banc.centre.put(f"{CENTRE}/version?serveur={serveur}", json={"version": version})
        assert r.status_code == 200 and r.json()["designee"]["version"] == version
    assert banc.centre.put(CENTRE + "/mode?serveur=2", json={"mode": "automatique"}).status_code == 200
    vu_a = banc.client.get("/api/agent/version", headers=bearer(a.jeton, **{"X-RR-Agent-Pilotage": "1"})).json()
    vu_b = banc.client.get("/api/agent/version", headers=bearer(b.jeton, **{"X-RR-Agent-Pilotage": "1"})).json()
    assert (vu_a["version"], vu_a["mode"], vu_a["maintenant"]) == (VERSIONS[0], "prevenir", False)
    assert (vu_b["version"], vu_b["mode"], vu_b["maintenant"]) == (VERSIONS[1], "automatique", False)
    for jeton in actifs(banc).values():
        jeton.annonce_pilotage = True
    assert banc.centre.post(CENTRE + "/maintenant?serveur=2").status_code == 200
    assert actifs(banc)[1].maintenant_le is None and actifs(banc)[2].maintenant_le is not None
    # Un jeton neuf ne change pas la désignation ; la retirer d'un serveur laisse l'autre.
    banc.centre.post(CENTRE + "/jeton?serveur=1")
    assert banc.centre.put(CENTRE + "/version?serveur=2", json={"version": None}).status_code == 200
    premier, second = etat(banc)["serveurs"]
    assert premier["maj"]["designee"]["version"] == VERSIONS[0] and second["maj"]["designee"] is None
    lu = etat(banc)
    assert "maj" not in lu and "jeton" not in lu          # tout se lit par serveur


def test_designer_sans_aucun_serveur_cree_serveur_dcs(banc):
    """La désignation a besoin d'un serveur : avant tout jeton, désigner crée « Serveur DCS », sans jeton."""
    r = banc.centre.put(CENTRE + "/version", json={"version": VERSIONS[0]})
    assert r.status_code == 200 and r.json()["designee"]["version"] == VERSIONS[0] and r.json()["mode_impose"] is None
    [s] = banc.db[AgentServeur]
    assert (s.nom, s.fournit_calque) == ("Serveur DCS", True) and banc.db[AgentJeton] == []
    [lu] = etat(banc)["serveurs"]
    assert lu["jeton"] is None and lu["maj"]["designee"]["version"] == VERSIONS[0]
    # Le premier jeton est pour ce serveur, et la désignation reste.
    assert banc.centre.post(CENTRE + "/jeton").status_code == 201
    assert [x.id for x in banc.db[AgentServeur]] == [1] and etat(banc)["serveurs"][0]["maj"]["designee"]["version"] == VERSIONS[0]


# --- Le paramètre `serveur` ------------------------------------------------------------


ECRITURES = (
    ("POST", "/jeton", None), ("DELETE", "/jeton", None), ("PUT", "/version", {"version": None}),
    ("PUT", "/mode", {"mode": "prevenir"}), ("POST", "/maintenant", None), ("POST", "/ordres", {"type": "rrlog"}),
    ("PUT", "/calque", None),
)


def ecrire(banc, methode: str, chemin: str, corps, suite: str = ""):
    return banc.centre.request(methode, CENTRE + chemin + suite, json=corps)


def test_serveur_absent_avec_zero_un_ou_deux_serveurs(banc):
    # Aucun serveur : la réponse d'aujourd'hui.
    for methode, chemin, corps in (("DELETE", "/jeton", None), ("PUT", "/mode", {"mode": "prevenir"}),
                                   ("POST", "/maintenant", None), ("POST", "/ordres", {"type": "rrlog"})):
        r = ecrire(banc, methode, chemin, corps)
        assert r.status_code == 409 and r.json() == {"detail": "Aucun jeton actif."}, chemin
    assert ecrire(banc, "PUT", "/version", {"version": None}).status_code == 200
    assert banc.db[AgentServeur] == []
    # Un seul : c'est lui.
    ajouter(banc, "Alpha")
    assert ecrire(banc, "POST", "/ordres", {"type": "rrlog"}).status_code == 201
    assert ecrire(banc, "PUT", "/mode", {"mode": "prevenir"}).status_code == 200
    # Deux : il faut le dire, et rien ne s'écrit.
    ajouter(banc, "Bravo")
    commits, lignes = banc.db.commits, len(journal(banc))
    for methode, chemin, corps in ECRITURES:
        r = ecrire(banc, methode, chemin, corps)
        assert r.status_code == 422 and r.json() == {"detail": "Serveur à préciser."}, (methode, chemin)
    assert (banc.db.commits, len(journal(banc))) == (commits, lignes) and set(actifs(banc)) == {1, 2}


def test_serveur_inconnu_ou_retire(banc):
    deux(banc)
    assert banc.centre.delete(CENTRE + "/serveurs/2").status_code == 204
    for suite in ("?serveur=2", "?serveur=99"):
        for methode, chemin, corps in ECRITURES:
            r = ecrire(banc, methode, chemin, corps, suite)
            assert r.status_code == 404 and r.json() == {"detail": "Serveur inconnu."}, (methode, chemin, suite)
    for chemin in ("/serveurs/2", "/serveurs/99", "/serveurs/abc"):
        assert banc.centre.put(CENTRE + chemin, json={"nom": "Charlie"}).status_code == 404, chemin
        assert banc.centre.delete(CENTRE + chemin).json() == {"detail": "Serveur inconnu."}, chemin


def test_routes_des_serveurs_a_l_administrateur_seul(banc):
    deux(banc)
    commits = banc.db.commits
    banc.acteur["user"] = PILOTE
    banc.centre.headers["cookie"] = cookie_de_session(PILOTE)
    for methode, chemin in (("POST", "/serveurs"), ("PUT", "/serveurs/1"), ("PUT", "/serveurs/abc"),
                            ("DELETE", "/serveurs/1"), ("PUT", "/calque?serveur=2")):
        r = banc.centre.request(methode, CENTRE + chemin, content=b"pas du JSON")
        assert r.status_code == 403, (methode, chemin)
    assert banc.db.commits == commits


# --- Les noms ----------------------------------------------------------------------------


@pytest.mark.parametrize("corps", [
    {}, {"nom": None}, {"nom": 7}, {"nom": ""}, {"nom": "   "}, {"nom": "x" * 41}, {"nom": "a\nb"}, {"nom": "a\u2028b"},
    {"nom": "a\x00b"}, [], "Alpha",
])
def test_nom_refuse(banc, corps):
    ajouter(banc, "Alpha")
    for methode, chemin in (("POST", "/serveurs"), ("PUT", "/serveurs/1")):
        r = banc.centre.request(methode, CENTRE + chemin, json=corps)
        assert r.status_code == 422 and r.json() == {"detail": "Nom du serveur : 1 à 40 caractères."}, methode
    assert [s.nom for s in banc.db[AgentServeur]] == ["Alpha"]


def test_nom_borne_doublon_sans_casse_et_renommage(banc):
    a = ajouter(banc, "  " + "x" * 40 + "  ")
    assert a.nom == "x" * 40
    b = ajouter(banc, "Bravo")
    for methode, chemin, nom in (("POST", "/serveurs", "BRAVO"), ("PUT", "/serveurs/1", "bravo")):
        r = banc.centre.request(methode, CENTRE + chemin, json={"nom": nom})
        assert r.status_code == 409 and r.json() == {"detail": "Un serveur porte déjà ce nom."}, methode
    # Son propre nom, à la casse près, n'est pas un doublon.
    r = banc.centre.put(f"{CENTRE}/serveurs/{b.id}", json={"nom": "BRAVO"})
    assert r.status_code == 200 and r.json() == {"id": 2, "nom": "BRAVO"}
    assert ("agent.serveur.renomme", "Bravo → BRAVO") in journal(banc)
    # Un serveur retiré rend son nom.
    assert banc.centre.delete(f"{CENTRE}/serveurs/{b.id}").status_code == 204
    assert ajouter(banc, "bravo").id == 3


# --- Le retrait --------------------------------------------------------------------------


def test_retirer_un_serveur(banc):
    a, b = deux(banc)
    assert banc.centre.put(CENTRE + "/version?serveur=1", json={"version": VERSIONS[0]}).status_code == 200
    assert banc.centre.post(CENTRE + "/ordres?serveur=1", json={"type": "rrlog"}).status_code == 201
    assert banc.centre.post(CENTRE + "/ordres?serveur=2", json={"type": "rrlog"}).status_code == 201
    jeton_a = actifs(banc)[1]
    banc.db[AgentRrlog].append(AgentRrlog(
        id=1, sha256="0" * 64, fichier="a.rrlog", chemin="_agent/a", taille_gz=1, taille=1, recu_le=T0,
        jeton_id=jeton_a.id, etat="en_attente"))
    banc.db[AgentEtat].append(SimpleNamespace(
        jeton_id=jeton_a.id, vu_le=T0, recu_le=T0, releve_le=T0, instances=[], etat_id="e"))
    rendus = agent_ordres.generation_rendu()

    assert banc.centre.delete(CENTRE + "/serveurs/1").status_code == 204
    assert lire_les_ordres(banc, a.jeton).status_code == 401 and lire_les_ordres(banc, b.jeton).status_code == 200
    assert banc.db[AgentEtat] == [] and banc.db[AgentVersionDesignee] == []
    refuse, autre = banc.db[AgentOrdre]
    assert (refuse.etat, refuse.detail, refuse.rendu_le) == ("refuse", "Serveur retiré.", T0)
    assert autre.etat == "remis" and agent_ordres.generation_rendu() == rendus + 1
    alpha, bravo = banc.db[AgentServeur]
    assert alpha.retire_le is not None and (alpha.fournit_calque, bravo.fournit_calque) == (False, True)
    lu = etat(banc)
    assert [s["nom"] for s in lu["serveurs"]] == ["Bravo"] and lu["serveurs"][0]["fournit_calque"] is True
    assert lu["recus"][0]["serveur"] == {"id": 1, "nom": "Alpha"}
    assert [o["serveur"]["nom"] for o in lu["ordres"]["liste"] if o["etat"] == "refuse"] == ["Alpha"]
    # Le dernier serveur se retire aussi : plus aucun ne fournit le calque.
    assert banc.centre.delete(CENTRE + "/serveurs/2").status_code == 204
    assert etat(banc)["serveurs"] == [] and not any(s.fournit_calque for s in banc.db[AgentServeur])


# --- Le calque Battleground -----------------------------------------------------------


IMAGE = b"\x89PNG\r\n\x1a\n" + b"essai"
REFUS_SOURCE = {"detail": "Calque fourni par un autre serveur."}


def calque_citant_l_image(n: int = 3) -> dict:
    doc = calque(n)
    doc["layers"][0]["items"][0]["images"] = [{"sha256": hashlib.sha256(IMAGE).hexdigest(), "type": "image/png"}]
    return doc


def envoyer_le_calque(banc, jeton: str, doc: dict | None = None):
    octets = corps_json(doc or calque_citant_l_image())
    return banc.client.post("/api/agent/battleground", content=gzip.compress(octets), headers=bearer(
        jeton, **{"Content-Encoding": "gzip", "Content-Type": "application/json",
                  "X-RR-Sha256": hashlib.sha256(octets).hexdigest()}))


def envoyer_une_image(banc, jeton: str):
    return banc.client.post("/api/agent/battleground/images", content=IMAGE, headers=bearer(
        jeton, **{"X-RR-Sha256": hashlib.sha256(IMAGE).hexdigest()}))


def fichiers(banc) -> list[str]:
    return [chemin.name for chemin in banc.dossier.rglob("*") if chemin.is_file()]


def test_calque_d_un_autre_serveur_refuse(banc):
    a, b = deux(banc)
    r = envoyer_le_calque(banc, b.jeton)
    assert r.status_code == 403 and r.json() == REFUS_SOURCE and banc.db[AgentCalque] == []
    assert envoyer_le_calque(banc, a.jeton).status_code == 201
    r = envoyer_le_calque(banc, b.jeton, calque(6))
    assert r.status_code == 403 and r.json() == REFUS_SOURCE
    [ligne] = banc.db[AgentCalque]
    assert (ligne.jeton_id, ligne.objets) == (actifs(banc)[1].id, 3)
    # Les images aussi, même citées par le calque en place.
    r = envoyer_une_image(banc, b.jeton)
    assert r.status_code == 403 and r.json() == REFUS_SOURCE and fichiers(banc) == []
    assert envoyer_une_image(banc, a.jeton).status_code == 201 and len(fichiers(banc)) == 1


def test_la_source_change_et_le_dernier_calque_s_efface(banc):
    a, b = deux(banc)
    assert envoyer_le_calque(banc, a.jeton).status_code == 201
    # Redésigner le serveur qui le fournit déjà n'efface rien.
    assert banc.centre.put(CENTRE + "/calque?serveur=1").status_code == 200
    assert len(banc.db[AgentCalque]) == 1
    r = banc.centre.put(CENTRE + "/calque?serveur=2")
    assert r.status_code == 200 and r.json() == {"id": 2, "nom": "Bravo"}
    assert banc.db[AgentCalque] == [] and [s.fournit_calque for s in banc.db[AgentServeur]] == [False, True]
    lu = etat(banc)
    assert [s["fournit_calque"] for s in lu["serveurs"]] == [False, True] and lu["battleground"] == {"recu_le": None}
    assert envoyer_le_calque(banc, a.jeton).json() == REFUS_SOURCE
    assert envoyer_le_calque(banc, b.jeton).status_code == 201
    # Retirer un serveur qui ne le fournit pas le garde ; retirer celui qui le fournit l'efface.
    ajouter(banc, "Charlie")
    assert banc.centre.delete(CENTRE + "/serveurs/1").status_code == 204
    assert len(banc.db[AgentCalque]) == 1
    assert banc.centre.delete(CENTRE + "/serveurs/2").status_code == 204
    assert banc.db[AgentCalque] == []
    assert [s["fournit_calque"] for s in etat(banc)["serveurs"]] == [True]


@pytest.mark.parametrize("envoi", ["calque", "image"])
def test_source_changee_entre_le_controle_et_l_ecriture(banc, envoi):
    a, _ = deux(banc)
    if envoi == "image":
        assert envoyer_le_calque(banc, a.jeton).status_code == 201

    def changer_la_source():
        alpha, bravo = banc.db[AgentServeur]
        alpha.fournit_calque, bravo.fournit_calque = False, True

    banc.db.sur_rollback = changer_la_source       # après le premier contrôle, avant l'écriture
    r = (envoyer_le_calque if envoi == "calque" else envoyer_une_image)(banc, a.jeton)
    assert r.status_code == 403 and r.json() == REFUS_SOURCE
    assert fichiers(banc) == [] and len(banc.db[AgentCalque]) == (1 if envoi == "image" else 0)


def test_calque_eteint_le_reglage_se_dit_d_abord(banc, monkeypatch):
    a, b = deux(banc)
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    assert envoyer_le_calque(banc, b.jeton).json() == {"detail": "Calque non activé."}


# --- Le verrou des gestes sur les serveurs --------------------------------------------


def avant_toute_lecture_du_serveur(gestes: list[str]) -> bool:
    lectures = [i for i, g in enumerate(gestes) if g in ("lit:agent_serveur", "lit:agent_jeton")]
    return "verrou" in gestes and bool(lectures) and gestes.index("verrou") < min(lectures)


def test_les_deux_poses_prennent_le_verrou_avant_de_lire_le_serveur(banc):
    ajouter(banc, "Alpha")
    banc.db.gestes.clear()
    assert banc.centre.post(CENTRE + "/ordres", json={"type": "rrlog"}).status_code == 201
    assert avant_toute_lecture_du_serveur(banc.db.gestes), banc.db.gestes
    corps = interaction(user_id=ADMIN["id"], permissions="8")
    del corps["token"]              # sans jeton d'interaction, aucun suivi ne se lance
    banc.db.gestes.clear()
    asyncio.run(agent_discord.traiter(banc.db, corps))
    assert avant_toute_lecture_du_serveur(banc.db.gestes), banc.db.gestes
    assert [(o.source, o.serveur_id) for o in banc.db[AgentOrdre]] == [("centre", 1), ("discord", 1)]


def test_retirer_la_designation_prend_le_verrou_avant_de_lire_le_serveur(banc):
    ajouter(banc, "Alpha")
    banc.db.gestes.clear()
    assert banc.centre.put(CENTRE + "/version", json={"version": None}).status_code == 200
    assert avant_toute_lecture_du_serveur(banc.db.gestes), banc.db.gestes


def github(banc, monkeypatch, pendant):
    """Remplace la lecture des releases : `pendant()` se joue pendant l'appel."""
    async def releases():
        pendant()
        return {"disponible": True, "releases": [{"version": VERSIONS[0], "publiee_le": None, "sha256": SHA}]}

    monkeypatch.setattr(agent, "lister_releases", releases)


def test_designer_rien_n_est_tenu_pendant_l_appel_a_github(banc, monkeypatch):
    ajouter(banc, "Alpha")
    avant: list = []
    github(banc, monkeypatch, lambda: avant.extend(banc.db.gestes))
    banc.db.gestes.clear()
    assert banc.centre.put(CENTRE + "/version", json={"version": VERSIONS[0]}).status_code == 200
    assert avant[-1] == "rollback" and "verrou" not in avant           # la transaction close, sans verrou
    apres = banc.db.gestes[len(avant):]
    assert apres[0] == "verrou" and "lit:agent_serveur" in apres      # puis le verrou, et le serveur relu


def test_designer_un_serveur_retire_pendant_l_appel_a_github_404(banc, monkeypatch):
    deux(banc)

    def retirer():
        banc.db[AgentServeur][0].retire_le = T0

    github(banc, monkeypatch, retirer)
    commits, lignes = banc.db.commits, len(journal(banc))
    r = banc.centre.put(CENTRE + "/version?serveur=1", json={"version": VERSIONS[0]})
    assert r.status_code == 404 and r.json() == {"detail": "Serveur inconnu."}
    assert banc.db[AgentVersionDesignee] == [] and (banc.db.commits, len(journal(banc))) == (commits, lignes)


# --- Ce que lit un rôle qui pilote, et le journal --------------------------------------


def test_pilote_ni_jeton_ni_maj(banc):
    deux(banc)
    banc.acteur["user"] = PILOTE
    lu = etat(banc)
    assert set(lu) == {"ordres", "etat", "serveurs", "rapports",   # `rapports` : lot « Le diagnostic de l'agent »
                       "peut_piloter", "peut_gerer_missions"}      # lot « rr-v2.0.1+47 »
    assert [set(s) for s in lu["serveurs"]] == [{
        "id", "nom", "jeton_actif", "a_l_ecoute", "ecoute_le", "passage", "diagnostic",
        "pilotage_serveur", "ordres_missions"}] * 2                  # lot « Piloter les missions »
    assert [(s["id"], s["nom"]) for s in lu["etat"]["serveurs"]] == [(1, "Alpha"), (2, "Bravo")]
    banc.acteur["user"] = MEMBRE
    assert banc.centre.get(CENTRE).status_code == 403


def gestes(banc, suite: str):
    """Chaque geste d'un serveur, une fois."""
    assert banc.centre.put(CENTRE + "/version" + suite, json={"version": VERSIONS[0]}).status_code == 200
    assert banc.centre.put(CENTRE + "/mode" + suite, json={"mode": "automatique"}).status_code == 200
    next(j for j in banc.db[AgentJeton] if j.revoque_le is None and j.serveur_id == 1).annonce_pilotage = True
    assert banc.centre.post(CENTRE + "/maintenant" + suite).status_code == 200
    assert banc.centre.post(CENTRE + "/ordres" + suite, json={"type": "rrlog"}).status_code == 201
    assert banc.centre.put(CENTRE + "/version" + suite, json={"version": None}).status_code == 200
    assert banc.centre.post(CENTRE + "/jeton" + suite).status_code == 201
    assert banc.centre.delete(CENTRE + "/jeton" + suite).status_code == 204


def test_journal_a_un_serveur(banc):
    ajouter(banc, "Alpha")
    gestes(banc, "")
    assert journal(banc) == [
        ("agent.serveur.ajoute", "Alpha"), ("agent.version.designee", VERSIONS[0]), ("agent.mode.impose", "automatique"),
        ("agent.maj.demandee", VERSIONS[0]), ("agent.ordre.pose", "rrlog"), ("agent.version.retiree", None),
        ("agent.jeton.emis", None), ("agent.jeton.revoque", None),
    ]


def test_journal_a_deux_serveurs(banc):
    deux(banc)
    banc.db[CommandJournal].clear()
    gestes(banc, "?serveur=1")
    assert journal(banc) == [
        ("agent.version.designee", VERSIONS[0] + " · Alpha"), ("agent.mode.impose", "automatique · Alpha"),
        ("agent.maj.demandee", VERSIONS[0] + " · Alpha"), ("agent.ordre.pose", "rrlog · Alpha"),
        ("agent.version.retiree", "Alpha"), ("agent.jeton.emis", "Alpha"), ("agent.jeton.revoque", "Alpha"),
    ]
    banc.db[CommandJournal].clear()
    assert banc.centre.put(CENTRE + "/calque?serveur=2").status_code == 200
    assert banc.centre.delete(CENTRE + "/serveurs/2").status_code == 204
    assert journal(banc) == [("agent.calque.source", "Bravo"), ("agent.serveur.retire", "Bravo")]


# --- `/rr-agent` suit le nombre de serveurs (lot « Plusieurs serveurs DCS : Discord ») -------------------------------------


@pytest.fixture
def redeclarations(banc, monkeypatch):
    """Bot et clé publique renseignés ; la redéclaration est notée, pas jouée."""
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "faux-jeton-bot")
    monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", "00" * 32)
    vues = []

    async def fausse():
        vues.append(banc.db.commits)

    lancees = []

    def lancer(coroutine):      # la tâche de fond, jouée jusqu'au bout sur place : elle n'attend rien
        lancees.append(coroutine.__name__)
        with pytest.raises(StopIteration):
            coroutine.send(None)

    monkeypatch.setattr(connexion_secours, "redeclarer_commande_agent", fausse)
    monkeypatch.setattr(connexion_secours.taches, "lancer", lancer)
    return SimpleNamespace(lancees=lancees, vues=vues)


def test_redeclaration_au_passage_de_un_a_deux(banc, redeclarations):
    ajouter(banc, "Alpha")                                   # 0 → 1 : rien
    assert redeclarations.lancees == []
    ajouter(banc, "Bravo")                                   # 1 → 2
    assert redeclarations.lancees == ["fausse"]
    ajouter(banc, "Charlie")                                 # 2 → 3 : rien
    assert banc.centre.put(CENTRE + "/serveurs/1", json={"nom": "Delta"}).status_code == 200      # renommage : rien
    assert banc.centre.delete(CENTRE + "/serveurs/3").status_code == 204                          # 3 → 2 : rien
    assert redeclarations.lancees == ["fausse"]
    commits = banc.db.commits
    assert banc.centre.delete(CENTRE + "/serveurs/2").status_code == 204                          # 2 → 1
    assert redeclarations.lancees == ["fausse", "fausse"]
    assert redeclarations.vues[-1] == commits + 1            # après le commit du retrait
    assert banc.centre.delete(CENTRE + "/serveurs/1").status_code == 204                          # 1 → 0 : rien
    assert len(redeclarations.lancees) == 2


@pytest.mark.parametrize("reglage, valeur", [("DISCORD_BOT_TOKEN", ""), ("DISCORD_PUBLIC_KEY", ""), ("MODE_DEMO", True)])
def test_pas_de_redeclaration_sans_bot_ni_en_demo(monkeypatch, reglage, valeur):
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "faux-jeton-bot")
    monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", "00" * 32)
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    monkeypatch.setattr(settings, reglage, valeur)
    lancees = []
    monkeypatch.setattr(connexion_secours.taches, "lancer", lancees.append)
    connexion_secours.lancer_redeclaration_agent()
    assert lancees == []
