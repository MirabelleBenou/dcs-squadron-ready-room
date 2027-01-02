"""Lot « L'état du serveur DCS » (`rr-v2.0.1+1`) -- `POST /api/agent/etat`, l'en-tête `X-RR-Agent-Etat` du canal des
ordres, la vue d'`app/agent_etat.py` et la clé `etat` de `GET /api/command/agent`.

Hors ligne : la base est la `FausseBase` de `test_agent_ordres`, étendue à la table `agent_etat` (lecture, écriture par
`INSERT … ON CONFLICT`, en-tête, effacement) ; l'heure est celle de `agent_ordres._maintenant`, à la main. La base réelle
(verrou, cascade, migration) se joue au rapport.
"""
from __future__ import annotations

import logging
import re
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent_etat, agent_ordres, defense
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentEtat, AgentJeton
from test_agent_ordres import (
    ADMIN, CANAL, CENTRE, T0, FausseBase, TestClient, _Resultat, cookie_de_session, donner_un_jeton,
)

ROUTE = "/api/agent/etat"
ROLE_PILOTE_AGENT = "800000000000000001"
MIN = timedelta(minutes=1)
SEC = timedelta(seconds=1)
FORME_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


class Base(FausseBase):
    """La `FausseBase`, plus `agent_etat` : les instructions se reconnaissent à leur table et à leurs paramètres liés."""

    def __init__(self):
        super().__init__()
        self.sur_rollback = None     # un geste joué une fois, au prochain `rollback` (une révocation « entre-temps »)
        self.sql: list = []

    async def rollback(self):
        await super().rollback()
        geste, self.sur_rollback = self.sur_rollback, None
        if geste:
            geste()

    async def execute(self, instruction, parametres=None):
        compile_ = instruction.compile(dialect=postgresql.dialect())
        self.sql.append(str(compile_))
        p = compile_.params
        if instruction.is_insert and instruction.table.name == "agent_etat":
            self.etats = [e for e in self.etats if e.jeton_id != p["jeton_id"]]
            self.etats.append(SimpleNamespace(**{c.name: p[c.name] for c in AgentEtat.__table__.columns}))
            return _Resultat([])
        if instruction.is_update and instruction.table.name == "agent_etat":
            for e in self.etats:
                if e.jeton_id == p["jeton_id_1"] and e.etat_id == p["etat_id_1"]:
                    e.vu_le = p["vu_le"]
            return _Resultat([])
        if instruction.is_delete and instruction.table.name == "agent_etat":
            assert "revoque_le IS NOT NULL" in str(compile_)
            actifs = {j.id for j in self.jetons if j.revoque_le is None}
            self.etats = [e for e in self.etats if e.jeton_id in actifs]
            return _Resultat([])
        if instruction.is_update and "revoque_le" in p:      # le Centre remplace ou révoque le jeton
            for j in self.jetons:
                if j.serveur_id == p["serveur_id_1"] and j.revoque_le is None:
                    j.revoque_le = p["revoque_le"]
            return _Resultat([])
        if instruction.is_select and instruction._for_update_arg is not None:      # le jeton relu, verrouillé
            assert str(compile_).rstrip().endswith("FOR SHARE")
            return _Resultat([j.id for j in self.jetons if j.id == p["id_1"] and j.revoque_le is None])
        if instruction.__class__.__name__ == "TextClause":   # le verrou des émissions de jeton
            return _Resultat([])
        return await super().execute(instruction, parametres)

    def _vider(self):
        for objet in [o for o in self.ajoutes if isinstance(o, AgentJeton)]:
            self.ajoutes.remove(objet)
            objet.id = self.prochain()
            self.jetons.append(objet)
        super()._vider()


@pytest.fixture
def banc(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    horloge = {"t": T0}
    monkeypatch.setattr(agent_ordres, "_maintenant", lambda: horloge["t"])
    db = Base()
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


def instance(cle="DCS.server1", etat="en-cours", **plus) -> dict:
    return {"cle": cle, "nom": "Campagne Caucase", "etat": etat, "depuis": (T0 - 134 * MIN).isoformat(),
            "mission": "Foothold Caucasus", "joueurs": 7, **plus}


def corps(instances=None, releve_le=T0, **plus) -> dict:
    return {"format": 1, "version": "RRA-V1.8.0", "releve_le": releve_le.isoformat(),
            "instances": [instance()] if instances is None else instances, **plus}


def envoyer(banc, jeton, contenu):
    entetes = {"Authorization": f"Bearer {jeton}"} if jeton else {}
    if isinstance(contenu, bytes):
        return banc.client.post(ROUTE, content=contenu, headers=entetes)
    return banc.client.post(ROUTE, json=contenu, headers=entetes)


def vue(banc) -> dict:
    return banc.centre.get(CENTRE).json()["etat"]


# --- 1 · le corps du contrat ----------------------------------------------------------------


def test_envoi_du_contrat_puis_remplacement(banc):
    jeton = donner_un_jeton(banc.db)
    r = envoyer(banc, jeton, corps())
    assert r.status_code == 200 and set(r.json()) == {"id"} and FORME_ID.fullmatch(r.json()["id"])
    [e] = banc.db.etats
    assert (e.jeton_id, e.etat_id, e.recu_le, e.vu_le, e.releve_le, e.version) == (
        banc.db.jetons[0].id, r.json()["id"], T0, T0, T0, "RRA-V1.8.0")
    # lot « Le diagnostic de l'agent » : `cause` ; lot « Piloter les missions » : `pilotable`, faux sans la clé
    assert e.instances == [instance(depuis=(T0 - 134 * MIN).isoformat(), cause=None, pilotable=False)]
    assert banc.db.commits == 1 and banc.db.journal == []
    # Un second envoi remplace la ligne : une instance absente n'est plus là.
    banc.horloge["t"] = T0 + MIN
    r2 = envoyer(banc, jeton, corps([instance("DCS.server2", "dcs-arrete")]))
    assert r2.status_code == 200 and r2.json()["id"] != r.json()["id"]
    [e] = banc.db.etats
    assert e.etat_id == r2.json()["id"] and e.recu_le == T0 + MIN and [i["cle"] for i in e.instances] == ["DCS.server2"]
    # L'écriture est un `INSERT … ON CONFLICT DO UPDATE`, sur un jeton relu verrouillé.
    assert any("ON CONFLICT (jeton_id) DO UPDATE" in s for s in banc.db.sql)


# --- 2 · les refus ----------------------------------------------------------------------------


REFUS = {
    "illisible": b"{pas du json",
    "pas-utf8": b"\xff\xfe\x00",
    "trop-profond": b"[" * 30_000,
    "liste": [1, 2],
    "format-2": corps(format=2),
    "format-texte": corps(format="1"),
    "format-booleen": corps(format=True),
    "format-flottant": corps(format=1.0),
    "releve-absent": {k: v for k, v in corps().items() if k != "releve_le"},
    "releve-illisible": {**corps(), "releve_le": "hier"},
    "releve-sans-fuseau": {**corps(), "releve_le": "2026-12-19T12:00:00"},
    "releve-hors-bornes": {**corps(), "releve_le": "0001-01-01T00:00:00+01:00"},
    "instances-pas-liste": {**corps(), "instances": {}},
    "instances-33": corps([instance(f"s{i}") for i in range(33)]),
    "instance-pas-objet": corps(["DCS.server1"]),
    "cle-absente": corps([{k: v for k, v in instance().items() if k != "cle"}]),
    "cle-vide": corps([instance("")]),
    "cle-65": corps([instance("a" * 65)]),
    "cle-barre": corps([instance("a/b")]),
    "cle-contre-barre": corps([instance("a\\b")]),
    "cle-nul": corps([instance("a\x00b")]),
    "cle-nombre": corps([instance(3)]),
    "cle-repetee": corps([instance("a"), instance("a")]),
    "etat-inconnu": corps([instance(etat="en-vol")]),
    "etat-liste": corps([instance(etat=["en-cours"])]),
    "nom-nombre": corps([instance(nom=3)]),
    "mission-liste": corps([instance(mission=[])]),
    "depuis-sans-fuseau": corps([instance(depuis="2026-12-19T12:00:00")]),
    "depuis-nombre": corps([instance(depuis=3)]),
    "joueurs-booleen": corps([instance(joueurs=True)]),
    "joueurs-negatif": corps([instance(joueurs=-1)]),
    "joueurs-10000": corps([instance(joueurs=10_000)]),
    "joueurs-flottant": corps([instance(joueurs=1.0)]),
}


@pytest.mark.parametrize("cas", REFUS)
def test_corps_refuse_422(banc, cas):
    r = envoyer(banc, donner_un_jeton(banc.db), REFUS[cas])
    assert r.status_code == 422 and set(r.json()) == {"detail"}, (cas, r.text)
    assert banc.db.etats == [] and banc.db.commits == 0


def test_jeton_et_plafond(banc):
    revoque = donner_un_jeton(banc.db, revoque=True)
    for jeton in (None, "rra_inconnu", revoque):
        r = envoyer(banc, jeton, corps())
        assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}, jeton
    # Révoqué pendant la lecture du corps (après la première vérification) : 401, rien ne s'écrit.
    jeton = donner_un_jeton(banc.db)
    banc.db.sur_rollback = lambda: setattr(banc.db.jetons[-1], "revoque_le", T0)
    r = envoyer(banc, jeton, corps())
    assert r.status_code == 401 and banc.db.etats == [] and banc.db.commits == 0
    # Le plafond : 64 Kio, le chemin exact seul ; 413 avant la route, chemin machine (sans session).
    assert defense.plafond_du_corps(ROUTE) == 65_536 and defense.chemin_machine(ROUTE) is True
    for voisin in (ROUTE + "/", ROUTE + "/autre", ROUTE + "s"):
        assert defense.plafond_du_corps(voisin) == defense.PLAFOND_DEFAUT and defense.chemin_machine(voisin) is False
    r = envoyer(banc, jeton, b"x" * 65_537)
    assert r.status_code == 413
    assert envoyer(banc, donner_un_jeton(banc.db), b"x" * 65_536).status_code == 422


# --- 3 · ce qui se garde ------------------------------------------------------------------------


def test_cles_etrangeres_troncature_et_normalisation(banc, caplog):
    caplog.set_level(logging.DEBUG)
    long = "é" * 150
    contenu = corps([
        instance("a", nom=long, mission=long, noms_des_joueurs=["Zebulon-42"], ucid="Zebulon-42"),
        instance("b", "mission-arretee", nom="  ", mission="Reste", joueurs=3),
        instance("c", "en-pause", nom="Nom\x00 \ud800", mission="", joueurs=0, depuis=None),
    ], joueurs=["Zebulon-42"], version="v" * 40)
    import json

    r = envoyer(banc, donner_un_jeton(banc.db), json.dumps(contenu).encode("ascii"))
    assert r.status_code == 200
    [e] = banc.db.etats
    a, b, c = e.instances
    # `cause` : lot « Le diagnostic de l'agent » ; `pilotable` : lot « Piloter les missions »
    assert set(a) == {"cle", "nom", "etat", "depuis", "mission", "joueurs", "cause", "pilotable"}
    assert a["nom"] == a["mission"] == "é" * 100 and e.version == "v" * 32
    assert (b["nom"], b["mission"], b["joueurs"]) == (None, None, None)     # hors en cours / en pause
    assert (c["nom"], c["mission"], c["joueurs"], c["depuis"]) == ("Nom ?", None, 0, None)
    assert "Zebulon-42" not in repr(vars(e)) and "Zebulon-42" not in caplog.text
    # `version` qui n'est pas une chaîne : nulle, sans refus.
    assert envoyer(banc, donner_un_jeton(banc.db), corps(version=18)).status_code == 200
    assert banc.db.etats[-1].version is None


# --- 4 · l'en-tête « rien n'a changé » -------------------------------------------------------------


def test_en_tete_du_canal(banc):
    jeton = donner_un_jeton(banc.db)
    autre = donner_un_jeton(banc.db)
    etat_id = envoyer(banc, jeton, corps()).json()["id"]
    autre_id = envoyer(banc, autre, corps()).json()["id"]
    mien = banc.db.etats[0]

    def appeler(en_tete, avec=jeton):
        entetes = {"Authorization": f"Bearer {avec}"}
        if en_tete is not None:
            entetes["X-RR-Agent-Etat"] = en_tete
        return banc.client.get(CANAL + "?attente=0", headers=entetes)

    banc.horloge["t"] = T0 + 3 * MIN
    for en_tete in (None, "", autre_id, "inconnu", "a b", "x" * 65, etat_id + "!"):
        r = appeler(en_tete)
        assert r.status_code == 204 and r.content == b"", en_tete
        assert (mien.vu_le, mien.recu_le) == (T0, T0), en_tete
    r = appeler(etat_id)
    assert r.status_code == 204
    assert (mien.vu_le, mien.recu_le, mien.releve_le, mien.etat_id) == (T0 + 3 * MIN, T0, T0, etat_id)
    assert banc.db.etats[1].vu_le == T0
    # Un jeton refusé n'écrit rien.
    banc.horloge["t"] = T0 + 5 * MIN
    assert appeler(etat_id, avec="rra_inconnu").status_code == 401 and mien.vu_le == T0 + 3 * MIN


# --- 5 · la vue ----------------------------------------------------------------------------------


def test_vue_comptes_durees_et_ordre(banc):
    assert vue(banc) == {"serveurs": []}                     # sans jeton actif
    jeton = donner_un_jeton(banc.db)
    # Lot « rr-v2.0.1+48 » : le Centre ajoute `machine_ordre` et `eteint` à chaque serveur (avant : ces deux clés n'y
    # étaient pas).
    assert vue(banc) == {"serveurs": [{"id": 1, "nom": "Serveur DCS", "etat": "non-transmis", "age_s": None, "vu_le": None,
                                       "comptes": None, "instances": [], "machine_ordre": None, "eteint": None}]}
    # L'horloge de l'agent avance d'une heure : aucune durée ne change. Six instances, les comptes de la maquette.
    agent_t = T0 + timedelta(hours=1)

    def i(cle, etat, minutes, joueurs=None, nom=None):
        return instance(cle, etat, nom=nom, joueurs=joueurs, depuis=(agent_t - minutes * MIN).isoformat(),
                        mission="M" if etat in ("en-cours", "en-pause") else None)

    liste = [
        i("server6", "en-cours", 26, 4), i("Server1", "en-cours", 134, 7, nom="Campagne Caucase"),
        i("server2", "en-pause", 41, 0), i("server3", "en-cours", 302, 2), i("server4", "mission-arretee", 80),
        i("server5", "dcs-arrete", 4320),
    ]
    liste[0]["depuis"] = None
    assert envoyer(banc, jeton, corps(liste, releve_le=agent_t)).status_code == 200
    banc.horloge["t"] = T0 + 12 * SEC
    [s] = vue(banc)["serveurs"]
    assert (s["nom"], s["etat"], s["age_s"], s["vu_le"]) == ("Serveur DCS", "ok", 12, T0.isoformat())
    assert s["comptes"] == {"instances": 6, "demarrees": 5, "missions": 4, "pauses": 1, "joueurs": 13}
    assert [x["nom"] for x in s["instances"]] == ["Campagne Caucase", "server2", "server3", "server4", "server5", "server6"]
    assert [x["duree_s"] for x in s["instances"]] == [
        134 * 60 + 12, 41 * 60 + 12, 302 * 60 + 12, 80 * 60 + 12, 4320 * 60 + 12, None]
    # `cause` : « Le diagnostic » ; `cle`, `depuis`, `pilotable`, `missions`, `ordre` : « Piloter les missions »
    # `pause_auto`, `pause_auto_ordre`, `deduit` : « La pause automatique »
    assert set(s["instances"][0]) == {
        "nom", "etat", "mission", "joueurs", "duree_s", "cause", "cle", "depuis", "pilotable", "missions", "ordre",
        "depot_ordre",      # lot « rr-v2.0.1+47 »
        "pause_auto", "pause_auto_ordre", "deduit", "mission_chargee"}
    # 9 min 59 s : OK ; 10 min : injoignable, les durées s'arrêtent au dernier signe.
    banc.horloge["t"] = T0 + 10 * MIN - SEC
    assert vue(banc)["serveurs"][0]["etat"] == "ok"
    banc.horloge["t"] = T0 + 10 * MIN
    [s] = vue(banc)["serveurs"]
    assert (s["etat"], s["age_s"], s["instances"][0]["duree_s"]) == ("injoignable", 600, 134 * 60)
    # `inconnu` compte démarré ; une durée n'est jamais négative.
    banc.horloge["t"] = T0
    futur = instance("x", "inconnu", depuis=(T0 + MIN).isoformat())
    assert envoyer(banc, jeton, corps([futur, instance("y", "dcs-arrete")])).status_code == 200
    [s] = vue(banc)["serveurs"]
    assert s["comptes"] == {"instances": 2, "demarrees": 1, "missions": 0, "pauses": 0, "joueurs": 0}
    assert s["instances"][0]["duree_s"] == 0
    assert set(agent_etat.ETATS) == {"en-cours", "en-pause", "mission-arretee", "dcs-arrete", "inconnu"}


def test_vue_quand_le_dernier_signe_suit_l_envoi(banc):
    # Le corps à T0, puis l'en-tête seul à T0 + 9 min : `vu_le` avance, `recu_le` reste.
    jeton = donner_un_jeton(banc.db)
    etat_id = envoyer(banc, jeton, corps()).json()["id"]
    banc.horloge["t"] = T0 + 9 * MIN
    entetes = {"Authorization": f"Bearer {jeton}", "X-RR-Agent-Etat": etat_id}
    assert banc.client.get(CANAL + "?attente=0", headers=entetes).status_code == 204
    banc.horloge["t"] = T0 + 12 * MIN
    [s] = vue(banc)["serveurs"]
    assert (s["etat"], s["age_s"], s["instances"][0]["duree_s"]) == ("ok", 180, (134 + 12) * 60)
    banc.horloge["t"] = T0 + 19 * MIN
    [s] = vue(banc)["serveurs"]
    assert (s["etat"], s["age_s"], s["instances"][0]["duree_s"]) == ("injoignable", 600, (134 + 9) * 60)


# --- 6 · le jeton remplacé ou révoqué --------------------------------------------------------------


def test_jeton_remplace_puis_revoque_efface_l_etat(banc):
    jeton = donner_un_jeton(banc.db)
    assert envoyer(banc, jeton, corps()).status_code == 200 and len(banc.db.etats) == 1
    r = banc.centre.post(CENTRE + "/jeton")
    assert r.status_code == 201 and banc.db.etats == []
    neuf = r.json()["jeton"]
    assert envoyer(banc, neuf, corps()).status_code == 200 and len(banc.db.etats) == 1
    assert banc.centre.delete(CENTRE + "/jeton").status_code == 204
    assert banc.db.etats == [] and vue(banc) == {"serveurs": []}


# --- 7 · le Centre ----------------------------------------------------------------------------------


def test_le_centre_rend_la_cle_etat(banc):
    assert envoyer(banc, donner_un_jeton(banc.db), corps()).status_code == 200
    r = banc.centre.get(CENTRE)
    assert r.status_code == 200 and r.json()["etat"]["serveurs"][0]["instances"][0]["nom"] == "Campagne Caucase"
    # La vue réduite (`agent.pilot`) : les ordres, l'état et les serveurs.
    banc.db.capacites = {(ROLE_PILOTE_AGENT, "agent.pilot")}
    banc.acteur["user"] = {"id": "333", "name": "Hunter", "roles": [ROLE_PILOTE_AGENT]}
    r = banc.centre.get(CENTRE)
    assert r.status_code == 200 and set(r.json()) == {
        "ordres", "etat", "serveurs", "rapports", "peut_piloter", "peut_gerer_missions"}      # lot « rr-v2.0.1+47 »
    assert r.json()["etat"]["serveurs"][0]["comptes"]["joueurs"] == 7
    # Sans le droit : 403, comme avant.
    banc.acteur["user"] = {"id": "444", "name": "Odin", "roles": ["800000000000000009"]}
    r = banc.centre.get(CENTRE)
    assert r.status_code == 403 and r.json() == {"detail": "Réservé à l'administrateur."}


# --- lot « La pause automatique » : la règle reçue, et ce qui se lit après « Fait » ------------


def test_la_regle_recue_se_garde_ou_devient_nulle(banc):
    jeton = donner_un_jeton(banc.db)
    valeurs = ["dcs", "jamais", "sans-joueur", "chargement", "Jamais", "", None, 3, ["dcs"], {"a": 1}]
    instances = [instance(f"s{n}", pause_auto=v) for n, v in enumerate(valeurs)] + [instance("absente")]
    assert envoyer(banc, jeton, corps(instances)).status_code == 200
    [e] = banc.db.etats
    assert [i["pause_auto"] for i in e.instances[:-1]] == valeurs[:4] + [None] * 6
    assert "pause_auto" not in e.instances[-1]


def _fait(type_="mission-pause", rendu_le=T0 + MIN, etat="fait", cle="DCS.server1", **plus):
    return SimpleNamespace(**{"id": type_, "type": type_, "etat": etat, "instance": cle, "emis_le": T0,
                              "rendu_le": rendu_le, "regle": None, "mission": "m-2", "mission_nom": "Syrie",
                              "attendue": "Foothold Caucasus", "attendue_depuis": T0 - 134 * MIN, **plus})


def _relue(ordres, recu_le=T0, vu_le=T0, etat="en-cours", **plus):
    gardee = instance(etat=etat, **plus)
    copie = dict(gardee)
    lue, deduit = agent_etat.apres_les_ordres(gardee, ordres, recu_le, vu_le)
    assert gardee == copie                                              # pure : l'instance gardée ne change pas
    return lue, deduit


@pytest.mark.parametrize("type_,avant,apres", [
    ("mission-pause", "en-cours", "en-pause"), ("mission-pause", "en-pause", None),
    ("mission-pause", "mission-arretee", None),
    ("mission-reprendre", "en-pause", "en-cours"), ("mission-reprendre", "en-cours", None),
    ("mission-reprendre", "dcs-arrete", None),
])
def test_apres_pause_et_reprendre(type_, avant, apres):
    lue, deduit = _relue([_fait(type_)], etat=avant)
    assert (lue["etat"], deduit) == (apres or avant, apres is not None)
    assert (lue["mission"], lue["joueurs"]) == ("Foothold Caucasus", 7)


def test_apres_arreter_charger_et_relancer():
    vide = (None, None, None)
    lue, deduit = _relue([_fait("mission-arreter")], cause="x")
    assert (lue["etat"], lue["mission"], lue["joueurs"], lue["depuis"], lue["cause"], deduit) == (
        "mission-arretee", *vide, None, True)
    for regle, joueurs, etat in (
        (None, 7, "en-cours"), ("dcs", 0, "en-cours"), ("jamais", None, "en-cours"), ("chargement", 7, "en-pause"),
        ("sans-joueur", 7, "en-cours"), ("sans-joueur", 0, "en-pause"), ("sans-joueur", None, "en-pause"),
    ):
        for type_, nom in (("mission-charger", "Syrie"), ("mission-relancer", "Foothold Caucasus")):
            lue, deduit = _relue([_fait(type_)], pause_auto=regle, joueurs=joueurs)
            assert (lue["etat"], lue["mission"], lue["joueurs"], lue["depuis"], deduit) == (
                etat, nom, None, None, True), (type_, regle, joueurs)


def test_apres_un_reglage_et_deux_ordres_de_suite():
    regle = _fait("pause-auto", rendu_le=T0 + SEC, regle="chargement")
    lue, deduit = _relue([regle], pause_auto="dcs")
    assert (lue["pause_auto"], lue["etat"], deduit) == ("chargement", "en-cours", False)
    # Donnés dans le désordre : ils s'appliquent dans l'ordre de leur résultat, avec la règle alors en place.
    lue, deduit = _relue([_fait("mission-charger"), regle], pause_auto="dcs")
    assert (lue["etat"], lue["mission"], deduit) == ("en-pause", "Syrie", True)
    lue, _ = _relue([_fait("mission-arreter", rendu_le=T0 + 2 * MIN), _fait("mission-pause")])
    assert lue["etat"] == "mission-arretee"


@pytest.mark.parametrize("ordre,recu_le,vu_le", [
    (_fait(rendu_le=T0 - SEC), T0, T0),                         # un état reçu après l'ordre l'emporte
    (_fait(), T0, T0 + MIN + 30 * SEC),                         # « rien n'a changé », 30 s après
    (_fait(etat="refuse"), T0, T0), (_fait(etat="echec"), T0, T0),
    (_fait(cle="DCS.server2"), T0, T0), (_fait("rrlog"), T0, T0),
])
def test_apres_rien_ne_se_deduit(ordre, recu_le, vu_le):
    lue, deduit = _relue([ordre], recu_le, vu_le)
    assert (lue["etat"], deduit) == ("en-cours", False)


def test_apres_un_en_tete_trop_tot_ne_defait_rien():
    lue, deduit = _relue([_fait()], T0, T0 + MIN + 5 * SEC)
    assert (lue["etat"], deduit) == ("en-pause", True)


@pytest.mark.parametrize("etat", ["mission-arretee", "dcs-arrete"])
def test_un_arret_que_l_etat_dit_deja_ne_retouche_rien(etat):
    lue, deduit = _relue([_fait("mission-arreter")], etat=etat, joueurs=None, cause="x")
    assert (lue["etat"], lue["mission"], lue["cause"], deduit) == (etat, "Foothold Caucasus", "x", False)


@pytest.mark.parametrize("type_,mission", [("mission-charger", "Syrie"), ("mission-relancer", "Foothold Caucasus")])
def test_un_chargement_que_l_etat_dit_deja_ne_retouche_rien(type_, mission):
    """La mission visée tourne, depuis une autre date que celle que la pose avait vue : la durée et les joueurs restent."""
    depuis = T0.isoformat()
    for attendue_depuis in (T0 - 134 * MIN, None):
        for etat in ("en-cours", "en-pause"):
            lue, deduit = _relue([_fait(type_, attendue_depuis=attendue_depuis)], etat=etat, mission=mission, depuis=depuis)
            assert (lue["etat"], lue["depuis"], lue["joueurs"], deduit) == (etat, depuis, 7, False)
            assert lue["mission_chargee"] == ("m-2" if type_ == "mission-charger" else None)
    # La même mission rechargée, vue avec la date d'avant (à 2 s près) : toujours déduite. Sans date : de même.
    for gardee in ((T0 - 134 * MIN + 2 * SEC).isoformat(), None):
        lue, deduit = _relue([_fait(type_)], mission=mission, depuis=gardee)
        assert (lue["depuis"], lue["joueurs"], deduit) == (None, None, True)


def test_deux_chargements_de_suite():
    premier = _fait("mission-charger", rendu_le=T0 + SEC)
    second = _fait("mission-charger", mission="m-3", mission_nom="Kobuleti", attendue="Syrie", attendue_depuis=None)
    lue, deduit = _relue([second, premier])
    assert (lue["mission"], lue["mission_chargee"], lue["depuis"], deduit) == ("Kobuleti", "m-3", None, True)
    lue, deduit = _relue([_fait("mission-pause")])
    assert (lue["mission_chargee"], deduit) == (None, True)
