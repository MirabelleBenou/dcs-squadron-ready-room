"""Lot « Piloter les missions : le socle » -- les ordres de mission, la liste des missions (`POST /api/agent/missions`,
`app/agent_missions.py`) et ce que le canal des ordres en fait.

Hors ligne : la base est celle de `test_agent_etat` (la `FausseBase` des ordres, avec `agent_etat`), étendue à
`agent_missions` ; l'heure est celle de `agent_ordres._maintenant`, à la main. La base réelle (verrous, courses, cascade,
migration) se joue au rapport.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from datetime import timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent, agent_etat, agent_ordres, defense
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentMissions
from test_agent_etat import Base, corps as corps_etat, envoyer as envoyer_etat, instance
from test_agent_ordres import (
    ADMIN, CANAL, CENTRE, T0, TestClient, _Enregistreur, _Resultat, _sql, cookie_de_session, donner_un_jeton, poser, rendre,
    serveur_dcs,
)

ROUTE = "/api/agent/missions"
MIN = timedelta(minutes=1)
SEC = timedelta(seconds=1)
CLE = "DCS.server1"
TOUS = ",".join(agent_ordres.TYPES)
AGIR = ("mission-charger", "mission-relancer", "mission-pause", "mission-reprendre", "mission-arreter")


class BaseMissions(Base):
    """La base de l'état, plus `agent_missions` : l'écriture par `INSERT … ON CONFLICT` sur un jeton relu `FOR UPDATE`."""

    async def execute(self, instruction, parametres=None):
        compile_ = instruction.compile(dialect=postgresql.dialect())
        p = compile_.params
        if instruction.is_insert and instruction.table.name == "agent_missions":
            self.sql.append(str(compile_))
            self.missions = [m for m in self.missions if (m.jeton_id, m.instance) != (p["jeton_id"], p["instance"])]
            self.missions.append(SimpleNamespace(**{c.name: p[c.name] for c in AgentMissions.__table__.columns}))
            return _Resultat([])
        verrou = instruction.is_select and instruction._for_update_arg is not None
        if verrou and not instruction._for_update_arg.read:
            self.sql.append(str(compile_))
            return _Resultat([j.id for j in self.jetons if j.id == p["id_1"] and j.revoque_le is None])
        return await super().execute(instruction, parametres)


@pytest.fixture
def banc(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    monkeypatch.setattr(settings, "BATTLEGROUND_LAYER_ENABLED", False)
    horloge = {"t": T0}
    monkeypatch.setattr(agent_ordres, "_maintenant", lambda: horloge["t"])
    db = BaseMissions()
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


def mission(ident="m-1", nom="Foothold Caucasus") -> dict:
    return {"id": ident, "nom": nom}


def corps(missions=None, cle=CLE, en_cours=None, tronquee=False, **plus) -> dict:
    return {"format": 1, "instance": cle, "en_cours": en_cours, "tronquee": tronquee,
            "missions": [mission()] if missions is None else missions, **plus}


def envoyer(banc, jeton, contenu):
    entetes = {"Authorization": f"Bearer {jeton}"} if jeton else {}
    if isinstance(contenu, bytes):
        return banc.client.post(ROUTE, content=contenu, headers=entetes)
    return banc.client.post(ROUTE, json=contenu, headers=entetes)


def appeler(banc, jeton, pilotage="1", annonces=TOUS):
    """Un appel du canal, sans attente, avec les en-têtes du pilotage et des ordres que l'agent sait faire."""
    entetes = {"Authorization": f"Bearer {jeton}"}
    if pilotage is not None:
        entetes["X-RR-Agent-Pilotage-Serveur"] = pilotage
    if annonces is not None:
        entetes["X-RR-Agent-Ordres"] = annonces
    return banc.client.get(CANAL + "?attente=0", headers=entetes)


# --- 1 · la réception de la liste -----------------------------------------------------------


def test_liste_recue_puis_remplacee(banc, caplog):
    caplog.set_level(logging.DEBUG)
    jeton = donner_un_jeton(banc.db)
    long = "é" * 150
    contenu = corps([
        {"id": "a-1", "nom": "Zebulon {mission}\r\n}{ 42\x00\u200b", "chemin": "ignoré"},
        {"id": "B" * 64, "nom": long},
    ], en_cours="a-1", cle_inconnue={"x": 1})
    r = envoyer(banc, jeton, contenu)
    assert r.status_code == 200 and r.json() == {"ok": True}
    [m] = banc.db.missions
    assert (m.jeton_id, m.instance, m.recu_le, m.change_le, m.en_cours, m.tronquee) == (
        banc.db.jetons[0].id, CLE, T0, T0, "a-1", False)
    assert m.missions == [{"id": "a-1", "nom": "Zebulon {mission}}{ 42"}, {"id": "B" * 64, "nom": "é" * 100}]
    assert banc.db.journal == [] and "Zebulon" not in caplog.text       # rien au journal, aucun nom dans les logs
    assert any("FOR UPDATE" in s for s in banc.db.sql) and any("ON CONFLICT" in s for s in banc.db.sql)
    # Un envoi identique : `recu_le` avance, `change_le` ne bouge pas.
    banc.horloge["t"] = T0 + MIN
    assert envoyer(banc, jeton, contenu).status_code == 200
    [m] = banc.db.missions
    assert (m.recu_le, m.change_le) == (T0 + MIN, T0)
    # La mission en cours, `tronquee` ou la liste changent : `change_le` suit.
    for rang, changement in enumerate((
        {"en_cours": "B" * 64}, {"tronquee": True}, {"missions": [mission("a-1", "Autre")]},
    ), start=2):
        contenu = {**contenu, **changement}
        banc.horloge["t"] = T0 + rang * MIN
        assert envoyer(banc, jeton, contenu).status_code == 200
        [m] = banc.db.missions
        assert (m.recu_le, m.change_le) == (T0 + rang * MIN, T0 + rang * MIN), changement
    # La mission en cours absente de la liste envoyée devient nulle ; la clé `en_cours` peut manquer.
    assert envoyer(banc, jeton, corps([mission()], en_cours="disparue")).status_code == 200
    assert banc.db.missions[0].en_cours is None
    sans = {k: v for k, v in corps([]).items() if k != "en_cours"}
    assert envoyer(banc, jeton, sans).status_code == 200 and banc.db.missions[0].missions == []
    # Une autre instance : une autre ligne ; cent missions passent.
    assert envoyer(banc, jeton, corps([mission(f"m{i}") for i in range(100)], cle="DCS.server2")).status_code == 200
    assert sorted((x.instance, len(x.missions)) for x in banc.db.missions) == [(CLE, 0), ("DCS.server2", 100)]


REFUS = {
    "illisible": b"{pas du json",
    "pas-utf8": b"\xff\xfe\x00",
    "trop-profond": b"[" * 30_000,
    "liste": [1, 2],
    "format-2": corps(format=2),
    "format-texte": corps(format="1"),
    "format-booleen": corps(format=True),
    "format-absent": {k: v for k, v in corps().items() if k != "format"},
    "instance-absente": {k: v for k, v in corps().items() if k != "instance"},
    "instance-vide": corps(cle=""),
    "instance-65": corps(cle="a" * 65),
    "instance-barre": corps(cle="a/b"),
    "instance-contre-barre": corps(cle="a\\b"),
    "instance-nul": corps(cle="a\x00b"),
    "instance-nombre": corps(cle=3),
    "tronquee-absente": {k: v for k, v in corps().items() if k != "tronquee"},
    "tronquee-entier": corps(tronquee=0),
    "tronquee-texte": corps(tronquee="false"),
    "missions-absentes": {k: v for k, v in corps().items() if k != "missions"},
    "missions-objet": {**corps(), "missions": {}},
    "missions-101": corps([mission(f"m{i}") for i in range(101)]),
    "mission-pas-objet": corps(["m-1"]),
    "id-absent": corps([{"nom": "A"}]),
    "id-vide": corps([mission("")]),
    "id-65": corps([mission("a" * 65)]),
    "id-espace": corps([mission("a b")]),
    "id-souligne": corps([mission("a_b")]),
    "id-chemin": corps([mission("a/b")]),
    "id-nombre": corps([mission(3)]),
    "id-double": corps([mission("a"), mission("a")]),
    "nom-absent": corps([{"id": "a"}]),
    "nom-vide": corps([mission(nom="")]),
    "nom-blancs": corps([mission(nom="   ")]),
    "nom-de-controle": corps([mission(nom="\x00\n\t")]),
    "nom-nombre": corps([mission(nom=3)]),
    "en-cours-vide": corps(en_cours=""),
    "en-cours-chemin": corps(en_cours="a/b"),
    "en-cours-nombre": corps(en_cours=1),
}


@pytest.mark.parametrize("cas", REFUS)
def test_liste_refusee_422(banc, cas):
    r = envoyer(banc, donner_un_jeton(banc.db), REFUS[cas])
    assert r.status_code == 422 and set(r.json()) == {"detail"}, (cas, r.text)
    assert banc.db.missions == [] and banc.db.commits == 0


def test_liste_jeton_et_plafond(banc):
    revoque = donner_un_jeton(banc.db, revoque=True)
    for jeton in (None, "rra_inconnu", revoque):
        r = envoyer(banc, jeton, corps())
        assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}, jeton
    assert envoyer(banc, "rra_inconnu", b"{").status_code == 401           # le jeton d'abord
    # Révoqué pendant la lecture du corps : 401, rien ne s'écrit.
    jeton = donner_un_jeton(banc.db)
    banc.db.sur_rollback = lambda: setattr(banc.db.jetons[-1], "revoque_le", T0)
    r = envoyer(banc, jeton, corps())
    assert r.status_code == 401 and banc.db.missions == [] and banc.db.commits == 0
    # Le plafond : 64 Kio, le chemin exact seul ; chemin machine (sans session).
    assert defense.PLAFOND_MISSIONS == 65_536 == defense.plafond_du_corps(ROUTE) and defense.chemin_machine(ROUTE)
    for voisin in (ROUTE + "/", ROUTE + "/autre", ROUTE + "-x"):
        assert defense.plafond_du_corps(voisin) == defense.PLAFOND_DEFAUT and not defense.chemin_machine(voisin)
    jeton = donner_un_jeton(banc.db)
    octets = json.dumps(corps()).encode("ascii")
    assert envoyer(banc, jeton, octets + b" " * (65_536 - len(octets))).status_code == 200
    assert envoyer(banc, jeton, octets + b" " * (65_537 - len(octets))).status_code == 413


def test_la_liste_peut_preceder_l_etat_et_le_canal(banc):
    """Ni l'état ni le pilotage du serveur ne se lisent à la réception."""
    jeton = donner_un_jeton(banc.db, pilotage_serveur=False)
    assert envoyer(banc, jeton, corps(cle="jamais-vue")).status_code == 200
    assert [m.instance for m in banc.db.missions] == ["jamais-vue"]


# --- 2 · les effacements --------------------------------------------------------------------


def deux_jetons_avec_listes(banc):
    a = donner_un_jeton(banc.db)
    b = donner_un_jeton(banc.db, serveur_id=2)
    for jeton, cles in ((a, (CLE, "DCS.server2")), (b, (CLE,))):
        for cle in cles:
            assert envoyer(banc, jeton, corps(cle=cle)).status_code == 200
    return a, b


def listes(banc) -> list:
    rang = {j.id: j.serveur_id for j in banc.db.jetons}
    return sorted((rang[m.jeton_id], m.instance) for m in banc.db.missions)


@pytest.mark.parametrize("geste", ["remplace", "revoque", "serveur-retire"])
def test_un_jeton_qui_part_emporte_ses_listes(banc, geste):
    deux_jetons_avec_listes(banc)
    if geste == "remplace":
        assert banc.centre.post(CENTRE + "/jeton?serveur=1").status_code == 201
    elif geste == "revoque":
        assert banc.centre.delete(CENTRE + "/jeton?serveur=1").status_code == 204
    else:
        assert banc.centre.delete(CENTRE + "/serveurs/1").status_code == 204
    assert listes(banc) == [(2, CLE)]


@pytest.mark.parametrize("pilotage", ["0", None, "oui", ""])
def test_un_canal_sans_pilotage_efface_les_listes_de_son_jeton(banc, pilotage):
    a, _ = deux_jetons_avec_listes(banc)
    assert appeler(banc, a, pilotage="1").status_code == 204
    assert listes(banc) == [(1, CLE), (1, "DCS.server2"), (2, CLE)]
    assert appeler(banc, a, pilotage=pilotage).status_code == 204
    assert listes(banc) == [(2, CLE)]
    assert appeler(banc, "rra_inconnu", pilotage="0").status_code == 401 and listes(banc) == [(2, CLE)]


def test_un_etat_qui_ne_porte_plus_l_instance_efface_sa_liste(banc):
    a, b = deux_jetons_avec_listes(banc)
    assert envoyer_etat(banc, a, corps_etat([instance(CLE), instance("autre")])).status_code == 200
    assert listes(banc) == [(1, CLE), (2, CLE)]
    assert envoyer_etat(banc, a, corps_etat([])).status_code == 200
    assert listes(banc) == [(2, CLE)]
    assert envoyer_etat(banc, b, corps_etat([instance("autre")])).status_code == 200
    assert listes(banc) == []


def test_un_etat_refuse_n_efface_rien(banc):
    a, _ = deux_jetons_avec_listes(banc)
    assert envoyer_etat(banc, a, corps_etat(format=2)).status_code == 422
    assert len(banc.db.missions) == 3


# --- 3 · `pilotable` --------------------------------------------------------------------------


def test_pilotable_ne_vaut_vrai_que_pour_true(banc):
    jeton = donner_un_jeton(banc.db)
    valeurs = {"vrai": True, "faux": False, "nul": None, "un": 1, "texte": "true", "liste": [True]}
    instances = [instance(cle, pilotable=v) for cle, v in valeurs.items()] + [instance("absent")]
    assert envoyer_etat(banc, jeton, corps_etat(instances)).status_code == 200
    [e] = banc.db.etats
    assert {i["cle"]: i["pilotable"] for i in e.instances} == {
        "vrai": True, "faux": False, "nul": False, "un": False, "texte": False, "liste": False, "absent": False}


# --- 4 · les délais ---------------------------------------------------------------------------


def test_delais_aux_bornes(banc):
    def ligne(type_, etat, il_y_a, preavis_s=None):
        return SimpleNamespace(type=type_, etat=etat, emis_le=T0 - il_y_a, rendu_le=None, remis_le=T0 - il_y_a,
                               preavis_s=preavis_s)

    etat = agent_ordres.etat_affiche
    for type_ in agent_ordres.TYPES_MISSION:        # 2 min, annulation comprise
        assert etat(ligne(type_, "pose", 2 * MIN - SEC), T0) == "pose", type_
        assert etat(ligne(type_, "pose", 2 * MIN), T0) == "expire", type_
    for type_ in ("rrlog", "agent-maj", "agent-version", "diagnostic"):
        assert etat(ligne(type_, "pose", 15 * MIN - SEC), T0) == "pose", type_
        assert etat(ligne(type_, "pose", 15 * MIN), T0) == "expire", type_
    for preavis_s in (None, 0, 60, 300):            # « sans réponse » : 10 min après la remise, plus le préavis
        borne = 10 * MIN + timedelta(seconds=preavis_s or 0)
        assert etat(ligne("mission-relancer", "remis", borne - SEC, preavis_s), T0) == "remis", preavis_s
        assert etat(ligne("mission-relancer", "remis", borne, preavis_s), T0) == "sans_reponse", preavis_s


def test_un_ordre_de_mission_expire_n_est_pas_remis_et_ne_prend_pas_de_place(banc):
    jeton = donner_un_jeton(banc.db)
    for i in range(agent_ordres.PAR_APPEL):
        poser(banc.db, f"vieux{i}", 2 * MIN + i * SEC, type="mission-pause", instance=CLE)
    poser(banc.db, "rrlog-a-temps", 14 * MIN)
    poser(banc.db, "mission-a-temps", 2 * MIN - SEC, type="mission-pause", instance=CLE)
    poser(banc.db, "rrlog-expire", 15 * MIN)
    r = appeler(banc, jeton)
    assert [o["id"] for o in r.json()["ordres"]] == ["rrlog-a-temps", "mission-a-temps"]
    assert {o.etat for o in banc.db.ordres if o.id.startswith("vieux")} == {"pose"}


def test_un_ordre_de_mission_se_remet_sous_le_verrou_de_la_pose(banc, monkeypatch):
    """Lu avant son expiration, mais le verrou ne vient qu'après : il n'est plus remis. Un ordre d'aujourd'hui se remet sans
    ce verrou."""
    jeton = donner_un_jeton(banc.db)
    pris = []

    async def verrou(db):
        pris.append(banc.horloge["t"])
        banc.horloge["t"] = T0 + 2 * MIN        # une pose a tenu le verrou jusqu'ici

    monkeypatch.setattr(agent, "verrouiller_emission", verrou)
    poser(banc.db, "o-1")
    assert [o["id"] for o in appeler(banc, jeton).json()["ordres"]] == ["o-1"] and pris == []
    poser(banc.db, "m-1", type="mission-relancer", instance=CLE)
    assert appeler(banc, jeton).status_code == 204 and pris == [T0]
    assert [(o.id, o.etat) for o in banc.db.ordres] == [("o-1", "remis"), ("m-1", "pose")]


def test_la_requete_des_ordres_poses_dit_les_deux_delais():
    base = BaseMissions()
    requetes = []

    async def garder(instruction, parametres=None):
        requetes.append(str(instruction.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})))
        return _Resultat([])

    base.execute = garder
    import asyncio

    asyncio.run(agent_ordres.ordres_poses(base, T0, 7))
    [sql] = requetes
    for delai, dans in ((2 * MIN, "IN"), (15 * MIN, "NOT IN")):
        seuil = (T0 - delai).isoformat(sep=" ")[:19]
        morceau = sql[sql.index(f"agent_ordre.type {dans} ("):]
        assert f"agent_ordre.emis_le > '{seuil}" in morceau.split(" OR ")[0], sql


# --- 5 · l'ordre remis ------------------------------------------------------------------------

DEPUIS = T0 - 40 * MIN
CHAMPS = dict(instance=CLE, instance_nom="Campagne", attendue="Foothold", attendue_depuis=DEPUIS, preavis_s=60,
              preavis_texte="La mission va redémarrer.")
COMMUN = {"instance": CLE, "attendue": "Foothold", "attendue_depuis": DEPUIS.isoformat(), "preavis_s": 60,
          "preavis_texte": "La mission va redémarrer."}


@pytest.mark.parametrize("type_", AGIR)
def test_l_ordre_remis_porte_les_cles_du_contrat(banc, type_):
    jeton = donner_un_jeton(banc.db)
    charger = type_ == "mission-charger"
    poser(banc.db, "o-1", type=type_, mission="m-2" if charger else None, mission_nom="N" if charger else None, **CHAMPS)
    [o] = appeler(banc, jeton).json()["ordres"]
    assert o == {"id": "o-1", "type": type_, "emis": T0.isoformat(), **COMMUN, **({"mission": "m-2"} if charger else {})}


def test_l_ordre_remis_sans_mission_vue_ni_preavis(banc):
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "o-1", type="mission-pause", instance=CLE)
    [o] = appeler(banc, jeton).json()["ordres"]
    assert o == {"id": "o-1", "type": "mission-pause", "emis": T0.isoformat(), "instance": CLE, "attendue": None,
                 "attendue_depuis": None, "preavis_s": 0, "preavis_texte": None}


def test_l_annulation_remise_ne_porte_que_l_instance_et_l_ordre_vise(banc):
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "o-2", type="mission-annuler", instance=CLE, instance_nom="Campagne", annule="o-1")
    [o] = appeler(banc, jeton).json()["ordres"]
    assert o == {"id": "o-2", "type": "mission-annuler", "emis": T0.isoformat(), "instance": CLE, "annule": "o-1"}


@pytest.mark.parametrize("type_", ["rrlog", "agent-maj", "agent-version", "diagnostic"])
def test_un_ordre_d_aujourd_hui_ne_change_pas_d_un_octet(banc, type_):
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "o-1", type=type_)
    r = appeler(banc, jeton)
    assert r.content == (
        '{"ordres":[{"id":"o-1","type":"%s","emis":"2026-12-19T12:00:00+00:00"}]}' % type_).encode("ascii")


# --- 6 · `en-cours` ----------------------------------------------------------------------------


def etape(banc, ordre_id="o-1"):
    o = next(o for o in banc.db.ordres if o.id == ordre_id)
    return o.etat, o.etape, o.rendu_le, o.detail


def en_cours(banc, jeton, detail, ordre_id="o-1"):
    return rendre(banc, jeton, ordre_id, {"statut": "en-cours", "detail": detail, "version": "RRA-V1.11.0"})


@pytest.mark.parametrize("type_", agent_ordres.TYPES_MISSION)
def test_en_cours_note_l_etape(banc, type_):
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "o-1", etat="remis", type=type_, remis_le=T0, instance=CLE)
    for detail, attendue in (
        ("autre chose", None), (None, None), ("préavis", "preavis"), ("préavis", "preavis"), ("", "preavis"),
        ("chargement", "chargement"), ("préavis", "chargement"), ("Chargement", "chargement"), ("?", "chargement"),
    ):
        r = en_cours(banc, jeton, detail)
        assert r.status_code == 200 and r.json() == {"ok": True}, detail
        assert etape(banc) == ("remis", attendue, None, None), detail
    r = rendre(banc, jeton, "o-1", {"statut": "fait", "detail": "mission relancée"})
    assert r.status_code == 200
    assert etape(banc) == ("fait", "chargement", T0, "mission relancée")
    r = en_cours(banc, jeton, "préavis")                     # jamais sur un résultat rendu
    assert r.status_code == 404 and etape(banc)[0] == "fait"


@pytest.mark.parametrize("detail,attendue", [
    ("préavis", "preavis"), ("PRÉAVIS", "preavis"), ("Preavis", "preavis"), ("pre\u0301avis", "preavis"),
    ("CHARGEMENT", "chargement"), ("chargement…", None), ("le préavis", None),
    ("  préavis ", "preavis"), ("\tChargement\r\n", "chargement"), ("\u00a0préavis\u00a0", "preavis"), ("pré avis", None),
])
def test_en_cours_accents_et_casse(banc, detail, attendue):
    assert agent_ordres.etape_dite(detail) == attendue


def test_sql_de_l_etape_chargement_ne_revient_jamais_a_preavis():
    base = _Enregistreur()
    for dite in ("preavis", "chargement", None):
        asyncio.run(agent_ordres.avancer(base, "a", dite, serveur_id=7))
    preavis, chargement, muet = (_sql(r) for r in base.requetes)
    # Lot « rr-v2.0.1+48 » : `fermeture` et `envoi` ne reculent pas non plus, et `chargement` ne se note jamais sur un
    # `machine-arreter`. Avant : « CASE WHEN (agent_ordre.etape = 'chargement') THEN 'chargement' ELSE 'preavis' END » et
    # « SET etape='chargement' ».
    assert preavis.startswith("UPDATE agent_ordre SET etape=CASE WHEN (agent_ordre.etape IN "
                              "('chargement', 'fermeture', 'envoi')) THEN agent_ordre.etape ELSE 'preavis' END WHERE ")
    assert chargement.startswith("UPDATE agent_ordre SET etape=CASE WHEN (agent_ordre.type = 'machine-arreter') "
                                 "THEN agent_ordre.etape ELSE 'chargement' END WHERE ")
    assert muet.startswith("UPDATE agent_ordre SET etape=agent_ordre.etape WHERE ")
    for sql in (preavis, chargement, muet):
        assert "agent_ordre.id = 'a'" in sql and "agent_ordre.serveur_id = 7" in sql and "agent_ordre.etat = 'remis'" in sql


def test_en_cours_en_retard(banc):
    jeton = donner_un_jeton(banc.db)
    poser(banc.db, "o-1", etat="remis", type="mission-relancer", remis_le=T0, instance=CLE)
    banc.horloge["t"] = T0 + 30 * MIN                       # « sans réponse » : l'agent peut encore parler
    assert en_cours(banc, jeton, "préavis").status_code == 200 and etape(banc)[1] == "preavis"
    assert rendre(banc, jeton, "o-1", {"statut": "echec", "detail": "chargement trop long"}).status_code == 200


def test_en_cours_refuse(banc):
    jeton = donner_un_jeton(banc.db)
    autre = donner_un_jeton(banc.db, serveur_id=2)
    poser(banc.db, "o-1", etat="remis", type="mission-relancer", remis_le=T0, instance=CLE)
    poser(banc.db, "pose", type="mission-relancer", instance=CLE)
    for type_ in ("rrlog", "agent-maj", "agent-version", "diagnostic"):     # un ordre d'aujourd'hui
        poser(banc.db, type_, etat="remis", type=type_, remis_le=T0)
    for avec, ordre_id in ((jeton, "pose"), (jeton, "inconnu"), (autre, "o-1"), (jeton, "rrlog"),
                           (jeton, "agent-maj"), (jeton, "agent-version"), (jeton, "diagnostic")):
        r = en_cours(banc, avec, "préavis", ordre_id)
        assert r.status_code == 404 and r.json() == {"detail": "Ordre inconnu ou déjà rendu."}, ordre_id
    assert all(o.etape is None and o.etat in ("remis", "pose") for o in banc.db.ordres)
    assert en_cours(banc, "rra_inconnu", "préavis").status_code == 401
    r = rendre(banc, jeton, "o-1", {"statut": "en-cours", "detail": 3})
    assert r.status_code == 422
    assert rendre(banc, jeton, "o-1", {"statut": "encours"}).status_code == 422


# =============================================================================================
# La pose d'un ordre de mission, l'annulation, ce que lit le Centre
# =============================================================================================

VUE = "Foothold Caucasus"                 # la mission du dernier état (`instance` de `test_agent_etat`)
VUE_DEPUIS = T0 - 134 * MIN
NOM = "Campagne Caucase"
ROLE_PILOTE_AGENT = "800000000000000001"
PILOTE = {"id": "333", "name": "Hunter", "roles": [ROLE_PILOTE_AGENT]}
MEMBRE = {"id": "222", "name": "Odin", "roles": []}
LISTE = [mission("m-1", VUE), mission("m-2", "Syrie {mission} {x}")]


def geste_sur_le_jeton(banc, geste):
    if geste == "remplace":
        r = banc.centre.post(CENTRE + "/jeton?serveur=1")
        assert r.status_code == 201
        return r.json()["jeton"]
    assert banc.centre.delete(CENTRE + "/jeton?serveur=1").status_code == 204
    return donner_un_jeton(banc.db)


@pytest.mark.parametrize("geste,detail", [("remplace", "jeton remplacé"), ("revoque", "jeton révoqué")])
def test_un_jeton_qui_part_refuse_les_ordres_de_mission_poses(banc, geste, detail):
    donner_un_jeton(banc.db)
    banc.db.serveurs.append(serveur_dcs(2))
    missions = [poser(banc.db, f"m-{i}", type=t, instance=f"i-{i}") for i, t in enumerate(agent_ordres.TYPES_MISSION)]
    remis = poser(banc.db, "remis", etat="remis", type="mission-arreter", remis_le=T0, instance=CLE)
    autres = [poser(banc.db, f"a-{t}", type=t) for t in ("rrlog", "agent-maj", "agent-version", "diagnostic")]
    ailleurs = poser(banc.db, "ailleurs", type="mission-arreter", serveur_id=2, instance=CLE)
    banc.horloge["t"] = T0 + SEC
    avant = agent_ordres.generation_rendu()
    nouveau = geste_sur_le_jeton(banc, geste)
    assert [(o.etat, o.rendu_le, o.detail) for o in missions] == [
        ("refuse", T0 + SEC, detail)] * len(agent_ordres.TYPES_MISSION)
    assert agent_ordres.generation_rendu() == avant + 1
    assert (remis.etat, remis.rendu_le, remis.detail) == ("remis", None, None)
    assert [o.etat for o in autres] == ["pose"] * 4 and ailleurs.etat == "pose"
    # Le nouveau jeton reçoit les ordres d'aujourd'hui, aucun ordre de mission.
    assert [o["id"] for o in appeler(banc, nouveau).json()["ordres"]] == sorted(o.id for o in autres)
    # Le résultat d'un ordre déjà remis s'accepte toujours.
    assert rendre(banc, nouveau, "remis", {"statut": "fait"}).status_code == 200 and remis.etat == "fait"


@pytest.mark.parametrize("geste", ["remplace", "revoque"])
def test_un_jeton_qui_part_sans_ordre_de_mission_pose_ne_signale_rien(banc, geste):
    donner_un_jeton(banc.db)
    o = poser(banc.db, "o-1")
    avant = agent_ordres.generation_rendu()
    geste_sur_le_jeton(banc, geste)
    assert o.etat == "pose" and agent_ordres.generation_rendu() == avant


def test_une_emission_refuse_aussi_un_ordre_reste_pose_sans_jeton_actif(banc):
    """Un ordre de mission resté `pose` sur un serveur sans jeton actif ne part pas au jeton émis ensuite."""
    donner_un_jeton(banc.db, revoque=True)
    o = poser(banc.db, "m", type="mission-arreter", instance=CLE)
    nouveau = geste_sur_le_jeton(banc, "remplace")
    assert (o.etat, o.detail) == ("refuse", "jeton remplacé")
    assert appeler(banc, nouveau).status_code == 204


def test_un_serveur_retire_dit_toujours_serveur_retire(banc):
    donner_un_jeton(banc.db)
    donner_un_jeton(banc.db, serveur_id=2)
    ordres = [poser(banc.db, "m", type="mission-arreter", instance=CLE), poser(banc.db, "r")]
    assert banc.centre.delete(CENTRE + "/serveurs/1").status_code == 204
    assert [(o.etat, o.detail) for o in ordres] == [("refuse", "Serveur retiré.")] * 2


def etat_avec(banc, jeton, etat="en-cours", **plus):
    """L'état d'une instance pilotable (et d'une seconde), puis sa liste des missions."""
    instances = [instance(CLE, etat, **{"pilotable": True, **plus}), instance("DCS.server2", pilotable=True)]
    assert envoyer_etat(banc, jeton, corps_etat(instances, releve_le=banc.horloge["t"])).status_code == 200
    assert envoyer(banc, jeton, corps(LISTE, en_cours="m-1")).status_code == 200


def pret(banc, etat="en-cours", **plus) -> str:
    """Un serveur qui se pilote : le canal a appelé, l'état et la liste sont là."""
    jeton = donner_un_jeton(banc.db)
    assert appeler(banc, jeton).status_code == 204
    etat_avec(banc, jeton, etat, **plus)
    return jeton


def demande(type_="mission-relancer", **plus) -> dict:
    """Le corps que l'écran envoie : l'instance et la mission vue."""
    return {"type": type_, "instance": CLE, "attendue": VUE, "attendue_depuis": VUE_DEPUIS.isoformat(), **plus}


def poser_au_centre(banc, contenu, suite=""):
    return banc.centre.post(CENTRE + "/ordres" + suite, json=contenu)


def reussi(banc, type_="mission-relancer", **plus):
    r = poser_au_centre(banc, demande(type_, **plus))
    assert r.status_code == 201 and set(r.json()) == {"ordres"}, r.text
    return banc.db.ordres[-1]


def refus(r) -> tuple:
    return r.status_code, r.json()["detail"]


# --- 7 · ce qui s'écrit -----------------------------------------------------------------------


def test_la_pose_ecrit_ce_que_l_app_sait(banc):
    jeton = pret(banc)
    r = poser_au_centre(banc, demande(
        "mission-charger", mission="m-2", preavis_s=60, langue="fr",
        attendue_depuis=(VUE_DEPUIS + 1.5 * SEC).isoformat(),        # la date écrite est celle du dernier état
        instance_nom="Faux", mission_nom="Faux", preavis_texte="Faux", serveur_id=9, etat="fait"))
    assert r.status_code == 201
    [o] = banc.db.ordres
    assert (o.type, o.etat, o.serveur_id, o.source, o.par_nom) == ("mission-charger", "pose", 1, "centre", "Kestrel")
    assert (o.instance, o.instance_nom, o.mission, o.mission_nom) == (CLE, NOM, "m-2", "Syrie {mission} {x}")
    assert (o.attendue, o.attendue_depuis, o.preavis_s) == (VUE, VUE_DEPUIS, 60)
    assert o.preavis_texte == "Changement de mission : Syrie {mission} {x}."
    assert o.annule is None and o.etape is None
    [ligne] = r.json()["ordres"]["liste"]
    assert (ligne["instance"], ligne["mission"], ligne["etape"], ligne["preavis_s"], ligne["etat"]) == (
        {"cle": CLE, "nom": NOM}, "Syrie {mission} {x}", None, 60, "pose")
    assert [(j.action, j.objet) for j in banc.db.journal] == [
        ("agent.ordre.pose", f"mission-charger · {NOM} · Syrie {{mission}} {{x}}")]
    [remis] = appeler(banc, jeton).json()["ordres"]
    assert remis == {
        "id": o.id, "type": "mission-charger", "emis": T0.isoformat(), "instance": CLE, "mission": "m-2",
        "attendue": VUE, "attendue_depuis": VUE_DEPUIS.isoformat(), "preavis_s": 60,
        "preavis_texte": "Changement de mission : Syrie {mission} {x}."}


@pytest.mark.parametrize("type_", AGIR)
def test_chaque_ordre_qui_agit_se_pose(banc, type_):
    pret(banc, "en-pause" if type_ == "mission-reprendre" else "en-cours")
    o = reussi(banc, type_, mission="m-2")
    charger = type_ == "mission-charger"
    assert (o.type, o.preavis_s, o.preavis_texte) == (type_, 0, None)
    assert (o.mission, o.mission_nom) == (("m-2", "Syrie {mission} {x}") if charger else (None, None))
    attendu = f"{type_} · {NOM}" + (" · Syrie {mission} {x}" if charger else "")
    assert banc.db.journal[-1].objet == attendu


def test_sans_mission_vue_les_deux_attendus_sont_nuls(banc):
    pret(banc, "mission-arretee")
    o = reussi(banc, "mission-charger", mission="m-1", attendue=None, attendue_depuis=None)
    assert (o.attendue, o.attendue_depuis, o.mission) == (None, None, "m-1")


@pytest.mark.parametrize("langue,attendu", [
    ("fr", ("Changement de mission : Syrie {mission} {x}.", "La mission va redémarrer.", "La mission va s'arrêter.")),
    ("en", ("Mission change: Syrie {mission} {x}.", "The mission is about to restart.", "The mission is about to stop.")),
    ("de", ("Mission change: Syrie {mission} {x}.", "The mission is about to restart.", "The mission is about to stop.")),
    (None, ("Mission change: Syrie {mission} {x}.", "The mission is about to restart.", "The mission is about to stop.")),
    (["fr"], ("Mission change: Syrie {mission} {x}.", "The mission is about to restart.", "The mission is about to stop.")),
])
def test_les_textes_du_preavis(banc, langue, attendu):
    pret(banc)
    textes = []
    for type_ in ("mission-charger", "mission-relancer", "mission-arreter"):
        o = reussi(banc, type_, mission="m-2", preavis_s=300, langue=langue)
        textes.append(o.preavis_texte)
        o.etat = "fait"
    assert tuple(textes) == attendu


def test_un_nom_de_mission_a_accolades_et_saut_de_ligne(banc):
    jeton = pret(banc)
    nom = "{0} {mission}\r\n{}\tfin }" + "é" * 120
    assert envoyer(banc, jeton, corps([mission("m-9", nom)])).status_code == 200
    o = reussi(banc, "mission-charger", mission="m-9", preavis_s=60, langue="fr")
    propre = ("{0} {mission}{}fin }" + "é" * 120)[:100]
    assert o.mission_nom == propre and o.preavis_texte == f"Changement de mission : {propre}."
    assert len(o.preavis_texte) <= 200 and "\n" not in o.preavis_texte


def test_les_ordres_d_aujourd_hui_ignorent_les_cles_neuves(banc):
    donner_un_jeton(banc.db)
    r = poser_au_centre(banc, {
        "type": "rrlog", "instance": 5, "mission": [], "attendue": {}, "attendue_depuis": "hier", "preavis_s": "60",
        "annule": 3, "langue": 1})
    assert r.status_code == 201
    [o] = banc.db.ordres
    assert [getattr(o, c) for c in (
        "instance", "instance_nom", "mission", "mission_nom", "attendue", "attendue_depuis", "preavis_s",
        "preavis_texte", "annule", "etape")] == [None] * 10
    assert banc.db.journal[-1].objet == "rrlog"


# --- 8 · les refus, dans leur ordre -----------------------------------------------------------


def test_les_refus_dans_leur_ordre(banc):
    """Tout est faux au départ ; chaque correction laisse voir le refus suivant."""
    contenu = {"type": "mission-charger", "instance": CLE, "mission": "inconnue", "attendue": "Autre",
               "preavis_s": True, "attendue_depuis": "hier"}
    donner_un_jeton(banc.db, revoque=True)

    def voir():
        return refus(poser_au_centre(banc, contenu))

    assert voir() == (422, "Préavis refusé.")
    contenu["preavis_s"] = 60
    assert voir() == (422, "Date illisible.")
    contenu["attendue_depuis"] = VUE_DEPUIS.isoformat()
    assert voir() == (409, "Aucun jeton actif.")
    jeton = donner_un_jeton(banc.db)
    assert voir() == (409, "Pilotage non autorisé par ce serveur.")
    assert appeler(banc, jeton, annonces="rrlog,mission-relancer").status_code == 204
    assert voir() == (409, "L'agent de ce serveur ne sait pas faire cet ordre.")
    assert appeler(banc, jeton).status_code == 204
    assert voir() == (409, "Serveur injoignable.")                       # aucun état reçu
    assert envoyer_etat(banc, jeton, corps_etat([instance("autre")])).status_code == 200
    banc.horloge["t"] = T0 + 10 * MIN
    assert voir() == (409, "Serveur injoignable.")                       # la règle de la vue
    banc.horloge["t"] = T0
    assert voir() == (404, "Instance inconnue.")

    def etat(**champs):
        assert envoyer_etat(banc, jeton, corps_etat([instance(CLE, **champs)])).status_code == 200

    etat(etat="inconnu", pilotable=False)
    occupe = poser(banc.db, "occupe", type="mission-pause", instance=CLE)
    assert voir() == (409, "Instance pas prête : attend la prochaine mission.")
    etat(etat="inconnu", pilotable=True)
    assert voir() == (409, "Un ordre est déjà en cours sur cette instance.")
    occupe.etat = "fait"
    assert voir() == (409, "Impossible dans l'état actuel de l'instance.")
    etat(etat="en-cours", pilotable=True)
    assert voir() == (409, "La mission a changé.")
    contenu["attendue"] = VUE
    assert voir() == (409, "Mission introuvable.")                       # aucune liste
    assert envoyer(banc, jeton, corps(LISTE)).status_code == 200
    assert voir() == (409, "Mission introuvable.")                       # pas dans la liste
    assert banc.db.ordres == [occupe] and banc.db.journal == []
    contenu["mission"] = "m-2"
    assert poser_au_centre(banc, contenu).status_code == 201


@pytest.mark.parametrize("valeur", [True, False, "60", 60.0, 0.0, 30, -60, 301, [60], {}])
def test_preavis_refuse(banc, valeur):
    pret(banc)
    assert refus(poser_au_centre(banc, demande(preavis_s=valeur))) == (422, "Préavis refusé.")
    assert banc.db.ordres == []


@pytest.mark.parametrize("type_,etat", [("mission-pause", "en-cours"), ("mission-reprendre", "en-pause")])
def test_pause_et_reprendre_sans_preavis(banc, type_, etat):
    pret(banc, etat)
    for preavis_s in (60, 300):
        assert refus(poser_au_centre(banc, demande(type_, preavis_s=preavis_s))) == (422, "Préavis refusé.")
    assert reussi(banc, type_, preavis_s=0).preavis_s == 0


@pytest.mark.parametrize("valeur", ["2026-12-19T09:46:00", "hier", "", 3, ["x"], "0001-01-01T00:00:00+01:00"])
def test_date_illisible(banc, valeur):
    pret(banc)
    assert refus(poser_au_centre(banc, demande(attendue_depuis=valeur))) == (422, "Date illisible.")


ETATS_PERMIS = {
    "mission-charger": {"en-cours", "en-pause", "mission-arretee"},
    "mission-relancer": {"en-cours", "en-pause"},
    "mission-arreter": {"en-cours", "en-pause"},
    "mission-pause": {"en-cours"},
    "mission-reprendre": {"en-pause"},
}


@pytest.mark.parametrize("type_", AGIR)
def test_les_etats_qui_se_pretent_a_chaque_ordre(banc, type_):
    jeton = pret(banc)
    for etat in ("en-cours", "en-pause", "mission-arretee", "dcs-arrete", "inconnu"):
        etat_avec(banc, jeton, etat)
        vue = etat in ("en-cours", "en-pause")
        r = poser_au_centre(banc, demande(type_, mission="m-1", **({} if vue else {"attendue": None})))
        if etat in ETATS_PERMIS[type_]:
            assert r.status_code == 201, (etat, r.text)
            banc.db.ordres[-1].etat = "fait"
        else:
            assert refus(r) == (409, "Impossible dans l'état actuel de l'instance."), etat


def test_la_mission_a_change(banc):
    jeton = pret(banc)
    change = (409, "La mission a changé.")
    for plus in ({"attendue": "Autre"}, {"attendue": None}, {"attendue": 3}, {"attendue": ""},
                 {"attendue_depuis": (VUE_DEPUIS + 2 * SEC + timedelta(milliseconds=1)).isoformat()},
                 {"attendue_depuis": (VUE_DEPUIS - 3 * SEC).isoformat()}):
        assert refus(poser_au_centre(banc, demande(**plus))) == change, plus
    # À 2 s près ; la même heure sous un autre fuseau ; sans date ; `attendue` absente vaut nulle.
    autre_fuseau = VUE_DEPUIS.astimezone(timezone(timedelta(hours=5))).isoformat()
    for depuis in ((VUE_DEPUIS + 2 * SEC).isoformat(), (VUE_DEPUIS - 2 * SEC).isoformat(), autre_fuseau, None):
        reussi(banc, attendue_depuis=depuis).etat = "fait"
    sans = {k: v for k, v in demande().items() if k != "attendue"}
    assert refus(poser_au_centre(banc, sans)) == change
    # `depuis` nul au dernier état : pas de comparaison de date.
    etat_avec(banc, jeton, depuis=None)
    o = reussi(banc, attendue_depuis=(T0 - 999 * MIN).isoformat())
    assert (o.attendue, o.attendue_depuis) == (VUE, None)
    # Mission arrêtée : une mission « vue » n'est plus là ; sans mission, la date ne se compare pas.
    o.etat = "fait"
    etat_avec(banc, jeton, "mission-arretee")
    assert refus(poser_au_centre(banc, demande("mission-charger", mission="m-1"))) == change
    reussi(banc, "mission-charger", mission="m-1", attendue=None, attendue_depuis=(T0 - MIN).isoformat())


@pytest.mark.parametrize("premier", AGIR)
def test_un_seul_ordre_actif_par_instance(banc, premier):
    jeton = pret(banc, "en-pause" if premier == "mission-reprendre" else "en-cours")
    occupe = (409, "Un ordre est déjà en cours sur cette instance.")
    o = reussi(banc, premier, mission="m-1")
    for suivant in AGIR:
        assert refus(poser_au_centre(banc, demande(suivant, mission="m-1"))) == occupe, suivant
    # Remis : toujours actif ; les autres instances restent libres.
    assert len(appeler(banc, jeton).json()["ordres"]) == 1
    assert refus(poser_au_centre(banc, demande())) == occupe
    assert poser_au_centre(banc, demande(instance="DCS.server2")).status_code == 201
    # Un résultat libère l'instance.
    assert rendre(banc, jeton, o.id, {"statut": "refuse", "detail": "trop tard : redemander"}).status_code == 200
    reussi(banc).etat = "fait"


def test_l_expiration_et_sans_reponse_liberent_l_instance(banc):
    jeton = pret(banc)
    reussi(banc, preavis_s=300)
    banc.horloge["t"] = T0 + 2 * MIN - SEC
    assert poser_au_centre(banc, demande()).status_code == 409
    banc.horloge["t"] = T0 + 2 * MIN                                     # expiré
    etat_avec(banc, jeton)
    second = reussi(banc, preavis_s=300)
    assert len(appeler(banc, jeton).json()["ordres"]) == 1 and second.etat == "remis"
    banc.horloge["t"] = second.remis_le + 15 * MIN - SEC                 # 10 min, plus 5 de préavis
    etat_avec(banc, jeton)
    assert poser_au_centre(banc, demande()).status_code == 409
    banc.horloge["t"] = second.remis_le + 15 * MIN
    reussi(banc)


def test_un_serveur_injoignable_a_dix_minutes(banc):
    pret(banc)
    banc.horloge["t"] = T0 + 10 * MIN - SEC
    reussi(banc).etat = "fait"
    banc.horloge["t"] = T0 + 10 * MIN
    assert refus(poser_au_centre(banc, demande())) == (409, "Serveur injoignable.")


def test_deux_serveurs(banc):
    """Un ordre actif sur un serveur ne bloque pas la même clé sur l'autre ; le journal nomme le serveur."""
    pret(banc)
    autre = donner_un_jeton(banc.db, serveur_id=2)
    banc.db.serveurs[1].nom = "Second"
    assert appeler(banc, autre).status_code == 204
    etat_avec(banc, autre)
    assert poser_au_centre(banc, demande(), "?serveur=1").status_code == 201
    assert poser_au_centre(banc, demande(), "?serveur=2").status_code == 201
    assert [j.objet for j in banc.db.journal] == [
        f"mission-relancer · {NOM} · Serveur DCS", f"mission-relancer · {NOM} · Second"]
    assert refus(poser_au_centre(banc, demande())) == (422, "Serveur à préciser.")


def test_les_droits(banc):
    pret(banc)
    banc.db.capacites = {(ROLE_PILOTE_AGENT, "agent.pilot")}
    banc.acteur["user"] = MEMBRE
    reserve = (403, "Réservé à l'administrateur.")
    for contenu in (demande(), {"type": "mission-annuler", "annule": "x"}, demande(preavis_s="x")):
        assert refus(poser_au_centre(banc, contenu)) == reserve
    assert refus(banc.centre.get(f"{CENTRE}/missions?instance={CLE}")) == reserve
    assert banc.db.ordres == [] and banc.db.journal == []
    banc.acteur["user"] = PILOTE
    assert banc.centre.get(f"{CENTRE}/missions?instance={CLE}").status_code == 200
    assert poser_au_centre(banc, demande()).status_code == 201


# --- 9 · l'annulation -------------------------------------------------------------------------


def annuler(banc, ordre_id, **plus):
    return poser_au_centre(banc, {"type": "mission-annuler", "annule": ordre_id, **plus})


def remis_en_preavis(banc, preavis_s=60):
    jeton = pret(banc)
    o = reussi(banc, preavis_s=preavis_s)
    assert len(appeler(banc, jeton).json()["ordres"]) == 1 and o.etat == "remis"
    return jeton, o


@pytest.mark.parametrize("sans", ["rien", "jeton", "pilotage", "annonce"])
def test_un_ordre_encore_pose_l_app_l_annule_seule(banc, sans, monkeypatch):
    jeton = pret(banc)
    o = reussi(banc, preavis_s=60)
    signaux = []
    monkeypatch.setattr(agent_ordres, "signaler_rendu", lambda: signaux.append(banc.db.commits))
    if sans == "jeton":
        banc.db.jetons[0].revoque_le = T0
    elif sans == "pilotage":
        banc.db.jetons[0].pilotage_serveur = False
    elif sans == "annonce":
        banc.db.jetons[0].ordres_annonces = None
    commits = banc.db.commits
    banc.horloge["t"] = T0 + MIN
    r = annuler(banc, o.id)
    assert r.status_code == 201 and set(r.json()) == {"ordres"}
    assert banc.db.ordres == [o]                                         # rien de posé
    assert (o.etat, o.detail, o.rendu_le, o.remis_le) == ("refuse", "annulé", T0 + MIN, None)
    assert signaux == [commits + 1]                                      # après le commit
    assert banc.db.journal[-1].objet == f"mission-annuler · {NOM}"
    assert r.json()["ordres"]["liste"][0]["etat"] == "refuse"
    if sans != "jeton":
        assert appeler(banc, jeton, pilotage="1").status_code == 204      # jamais remis
    assert refus(annuler(banc, o.id)) == (409, "Rien à annuler.")


@pytest.mark.parametrize("preavis_s,etape_", [(60, None), (300, "preavis")])
def test_un_ordre_en_preavis_recoit_une_annulation(banc, preavis_s, etape_):
    jeton, o = remis_en_preavis(banc, preavis_s)
    o.etape = etape_
    r = annuler(banc, o.id, instance="DCS.server2")                      # `instance` du corps n'est pas lue
    assert r.status_code == 201
    a = banc.db.ordres[-1]
    assert (a.type, a.etat, a.annule, a.instance, a.instance_nom, a.preavis_s) == (
        "mission-annuler", "pose", o.id, CLE, NOM, None)
    assert (o.etat, o.etape, o.detail) == ("remis", etape_, None)       # l'ordre visé ne change pas
    assert banc.db.journal[-1].objet == f"mission-annuler · {NOM}"
    assert refus(annuler(banc, o.id)) == (409, "Annulation déjà demandée.")
    [remis] = appeler(banc, jeton).json()["ordres"]
    assert remis == {"id": a.id, "type": "mission-annuler", "emis": T0.isoformat(), "instance": CLE, "annule": o.id}
    assert refus(annuler(banc, o.id)) == (409, "Annulation déjà demandée.")     # remise : toujours active
    # Les deux se rendent ; l'annulation rendue n'en bloque pas une autre.
    assert rendre(banc, jeton, a.id, {"statut": "refuse", "detail": "rien à annuler"}).status_code == 200
    assert annuler(banc, o.id).status_code == 201


def test_annuler_404(banc):
    jeton = pret(banc)
    autre = donner_un_jeton(banc.db, serveur_id=2)
    ailleurs = poser(banc.db, "ailleurs", type="mission-relancer", instance=CLE, serveur_id=2)
    poser(banc.db, "rrlog")
    poser(banc.db, "annulation", type="mission-annuler", instance=CLE, annule="x")
    for annule in (None, 3, ["a"], "", "a b", "a\x00", "x" * 65, "inconnu", "ailleurs", "rrlog", "annulation"):
        r = poser_au_centre(banc, {"type": "mission-annuler", "annule": annule}, "?serveur=1")
        assert refus(r) == (404, "Ordre inconnu."), annule
    assert ailleurs.etat == "pose" and banc.db.journal == [] and len(banc.db.ordres) == 3
    assert jeton != autre


def test_annuler_404_sans_aucun_serveur(banc):
    assert refus(annuler(banc, "x")) == (404, "Ordre inconnu.")


@pytest.mark.parametrize("cas", ["sans-preavis", "chargement", "rendu", "sans-reponse", "expire"])
def test_rien_a_annuler(banc, cas):
    jeton = pret(banc)
    o = reussi(banc, preavis_s=0 if cas == "sans-preavis" else 60)
    if cas == "expire":
        banc.horloge["t"] = T0 + 2 * MIN
    else:
        assert len(appeler(banc, jeton).json()["ordres"]) == 1
    if cas == "chargement":
        assert en_cours(banc, jeton, "chargement", o.id).status_code == 200
    elif cas == "rendu":
        assert rendre(banc, jeton, o.id, {"statut": "fait"}).status_code == 200
    elif cas == "sans-reponse":
        banc.horloge["t"] = T0 + 11 * MIN
    avant = (o.etat, o.detail)
    assert refus(annuler(banc, o.id)) == (409, "Rien à annuler.")
    assert (o.etat, o.detail) == avant and len(banc.db.ordres) == 1


@pytest.mark.parametrize("cas,detail", [
    ("jeton", "Aucun jeton actif."),
    ("pilotage", "Pilotage non autorisé par ce serveur."),
    ("annonce", "L'agent de ce serveur ne sait pas faire cet ordre."),
])
def test_annuler_en_preavis_demande_l_agent(banc, cas, detail):
    _, o = remis_en_preavis(banc)
    jeton = banc.db.jetons[0]
    if cas == "jeton":
        jeton.revoque_le = T0
    elif cas == "pilotage":
        jeton.pilotage_serveur = None
    else:
        jeton.ordres_annonces = ",".join(AGIR)
    assert refus(annuler(banc, o.id)) == (409, detail)
    assert len(banc.db.ordres) == 1


@pytest.mark.parametrize("preavis_s", [0, 60])
def test_annulation_contre_remise(banc, preavis_s, monkeypatch):
    """L'agent prend l'ordre entre la lecture et l'écriture de l'annulation : l'App ne l'annule pas elle-même."""
    pret(banc)
    o = reussi(banc, preavis_s=preavis_s)

    async def pris(db, ordre_id, maintenant, *, serveur_id):
        o.etat, o.remis_le = "remis", maintenant
        return False

    monkeypatch.setattr(agent_ordres, "annuler_le_pose", pris)
    r = annuler(banc, o.id)
    assert (o.etat, o.detail) == ("remis", None)
    if preavis_s:
        assert r.status_code == 201 and banc.db.ordres[-1].type == "mission-annuler"
    else:
        assert refus(r) == (409, "Rien à annuler.") and len(banc.db.ordres) == 1


# --- 10 · ce que lit le Centre ------------------------------------------------------------------


def instances_vues(banc) -> dict:
    return {i["cle"]: i for i in banc.centre.get(CENTRE).json()["etat"]["serveurs"][0]["instances"]}


@pytest.mark.parametrize("user", [ADMIN, PILOTE], ids=["admin", "agent-pilot"])
def test_le_centre_voit_le_pilotage(banc, user):
    banc.db.capacites = {(ROLE_PILOTE_AGENT, "agent.pilot")}
    banc.acteur["user"] = user
    jeton = pret(banc)

    def serveur():
        [s] = banc.centre.get(CENTRE).json()["serveurs"]
        return s

    # Lot « La pause automatique » : son type est dit aussi, quand l'agent l'annonce.
    assert (serveur()["pilotage_serveur"], serveur()["ordres_missions"]) == (True, list(agent_ordres.TYPES_BREFS))
    i = instances_vues(banc)[CLE]
    assert (i["cle"], i["depuis"], i["pilotable"], i["missions"], i["ordre"]) == (
        CLE, VUE_DEPUIS.isoformat(), True, {"n": 2, "change_le": T0.isoformat(), "gestionnaire": None}, None)
    assert instances_vues(banc)["DCS.server2"]["missions"] is None          # aucune liste
    o = reussi(banc, "mission-charger", mission="m-2", preavis_s=300)
    attendu = {"id": o.id, "type": "mission-charger", "etape": None, "mission": "Syrie {mission} {x}", "preavis_s": 300,
               "emis_le": T0.isoformat(), "remis_le": None, "annulation": False}
    assert instances_vues(banc)[CLE]["ordre"] == attendu
    assert instances_vues(banc)["DCS.server2"]["ordre"] is None
    banc.horloge["t"] = T0 + MIN
    assert len(appeler(banc, jeton).json()["ordres"]) == 1
    assert en_cours(banc, jeton, "préavis", o.id).status_code == 200
    assert annuler(banc, o.id).status_code == 201
    attendu.update(etape="preavis", remis_le=(T0 + MIN).isoformat(), annulation=True)
    assert instances_vues(banc)[CLE]["ordre"] == attendu
    liste = banc.centre.get(CENTRE).json()["ordres"]["liste"]
    assert {x["type"]: (x["instance"], x["etape"]) for x in liste} == {
        "mission-annuler": ({"cle": CLE, "nom": NOM}, None), "mission-charger": ({"cle": CLE, "nom": NOM}, "preavis")}
    assert rendre(banc, jeton, o.id, {"statut": "refuse", "detail": "annulé"}).status_code == 200
    assert instances_vues(banc)[CLE]["ordre"] is None
    # Un serveur qui ne se pilote pas (et un agent qui n'annonce rien) : ni liste, ni types.
    banc.db.jetons[0].pilotage_serveur, banc.db.jetons[0].ordres_annonces = False, None
    assert (serveur()["pilotage_serveur"], serveur()["ordres_missions"]) == (False, [])
    assert instances_vues(banc)[CLE]["missions"] is None
    # Sans jeton actif : rien à dire.
    banc.db.jetons[0].revoque_le = T0
    assert (serveur()["pilotage_serveur"], serveur()["ordres_missions"]) == (None, [])


def test_aucune_lecture_de_plus_par_instance(banc):
    jeton = pret(banc)

    original = banc.db.execute
    requetes: list = []

    async def noter(instruction, parametres=None):
        requetes.append(str(instruction))
        return await original(instruction, parametres)

    def lire_le_centre() -> list:
        requetes.clear()
        banc.db.execute = noter
        assert banc.centre.get(CENTRE).status_code == 200
        banc.db.execute = original
        return list(requetes)

    peu = lire_le_centre()
    assert envoyer_etat(banc, jeton, corps_etat([instance(f"s{i}", pilotable=True) for i in range(20)])).status_code == 200
    for i in range(20):
        assert envoyer(banc, jeton, corps(cle=f"s{i}")).status_code == 200
    beaucoup = lire_le_centre()
    assert len(beaucoup) == len(peu)
    assert sum("FROM agent_missions" in s for s in beaucoup) == 1


def test_le_statut_discord_ne_lit_ni_listes_ni_ordres_actifs(banc):
    pret(banc)
    reussi(banc)
    banc.db.sql.clear()
    import asyncio

    vue = asyncio.run(agent_etat.vue(banc.db, T0))
    assert len(vue["serveurs"][0]["instances"]) == 2
    assert not [s for s in banc.db.sql if "agent_missions" in s]
    # Lot « La pause automatique » : une seule requête d'ordres, celle des ordres faits depuis l'état reçu.
    [requete] = [s for s in banc.db.sql if "agent_ordre" in s]
    assert "agent_ordre.rendu_le >=" in requete


def test_la_liste_des_missions_au_centre(banc):
    jeton = pret(banc)

    def lire_la_liste(suite=f"?instance={CLE}"):
        return banc.centre.get(f"{CENTRE}/missions{suite}")

    r = lire_la_liste()
    assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
    assert r.json() == {"instance": CLE, "change_le": T0.isoformat(), "en_cours": "m-1", "tronquee": False,
                        "missions": LISTE}
    assert lire_la_liste(f"?serveur=1&instance={CLE}").status_code == 200
    assert refus(lire_la_liste("?serveur=9&instance=x")) == (404, "Serveur inconnu.")
    inconnue = (404, "Liste inconnue.")
    for suite in ("", "?instance=", "?instance=autre", "?instance=DCS.server2", "?instance=a%00b", "?instance=a%2Fb"):
        assert refus(lire_la_liste(suite)) == inconnue, suite
    for valeur in (False, None):
        banc.db.jetons[0].pilotage_serveur = valeur
        assert refus(lire_la_liste()) == inconnue, valeur
    banc.db.jetons[0].pilotage_serveur, banc.db.jetons[0].revoque_le = True, T0
    assert refus(lire_la_liste()) == inconnue
    assert jeton and "Foothold" not in "".join(j.objet or "" for j in banc.db.journal)


def test_la_liste_des_missions_sans_aucun_serveur(banc):
    assert refus(banc.centre.get(f"{CENTRE}/missions?instance=x")) == (404, "Liste inconnue.")


# --- 12 · lot « La pause automatique » --------------------------------------------------------


def regler(banc, regle="jamais", instance_=CLE, **plus):
    return poser_au_centre(banc, {"type": "pause-auto", "instance": instance_, "regle": regle, **plus})


def pret_a_regler(banc, pause_auto="dcs", etat="en-cours", **plus) -> str:
    return pret(banc, etat, pause_auto=pause_auto, **plus)


def test_la_pause_auto_se_pose_et_se_remet_au_corps_pres(banc):
    jeton = pret_a_regler(banc)
    banc.db.capacites = {(ROLE_PILOTE_AGENT, "agent.pilot")}
    banc.acteur["user"] = MEMBRE
    assert refus(regler(banc)) == (403, "Réservé à l'administrateur.")
    banc.acteur["user"] = PILOTE                                        # les mêmes droits qu'un ordre de mission
    assert regler(banc, "sans-joueur", mission="m-2", preavis_s="x", attendue=3).status_code == 201
    [o] = banc.db.ordres
    assert (o.type, o.etat, o.instance, o.instance_nom, o.regle) == ("pause-auto", "pose", CLE, NOM, "sans-joueur")
    assert [o.mission, o.mission_nom, o.attendue, o.attendue_depuis, o.preavis_s, o.preavis_texte, o.annule] == [None] * 7
    assert [(j.action, j.objet) for j in banc.db.journal] == [("agent.ordre.pose", f"pause-auto · {NOM} · sans-joueur")]
    assert appeler(banc, jeton).content.decode("utf-8") == (
        '{"ordres":[{"id":"%s","type":"pause-auto","emis":"%s","instance":"%s","regle":"sans-joueur"}]}'
        % (o.id, T0.isoformat(), CLE))
    assert rendre(banc, jeton, o.id, {"statut": "en-cours", "detail": "préavis"}).status_code == 404   # sans étape
    assert refus(annuler(banc, o.id)) == (404, "Ordre inconnu.")                                       # ne s'annule pas
    assert rendre(banc, jeton, o.id, {"statut": "fait", "detail": "réglage pris"}).status_code == 200
    [ligne] = banc.centre.get(CENTRE).json()["ordres"]["liste"]
    assert (ligne["type"], ligne["regle"], ligne["instance"], ligne["etat"]) == (
        "pause-auto", "sans-joueur", {"cle": CLE, "nom": NOM}, "fait")


def test_les_refus_de_la_pause_auto_dans_leur_ordre(banc):
    donner_un_jeton(banc.db, revoque=True)
    banc.db.sql.clear()
    for valeur in (None, "", "DCS", "Jamais", "jamais ", 3, ["dcs"], {}):
        assert refus(regler(banc, valeur, "autre")) == (422, "Règle inconnue."), valeur
    # Avant toute lecture : rien d'autre que le verrou de la pose.
    assert all("pg_advisory_xact_lock" in s for s in banc.db.sql) and banc.db.ordres == []
    assert refus(regler(banc, "jamais", "autre")) == (409, "Aucun jeton actif.")
    jeton = donner_un_jeton(banc.db)
    assert refus(regler(banc, "jamais", "autre")) == (409, "Pilotage non autorisé par ce serveur.")
    assert appeler(banc, jeton, annonces=",".join(agent_ordres.TYPES_MISSION)).status_code == 204
    assert refus(regler(banc, "jamais", "autre")) == (409, "L'agent de ce serveur ne sait pas faire cet ordre.")
    assert "pause-auto" not in banc.centre.get(CENTRE).json()["serveurs"][0]["ordres_missions"]
    assert appeler(banc, jeton).status_code == 204
    assert refus(regler(banc, "jamais", "autre")) == (409, "Serveur injoignable.")      # aucun état
    etat_avec(banc, jeton, pause_auto=None)
    banc.horloge["t"] = T0 + 10 * MIN
    assert refus(regler(banc, "jamais", "autre")) == (409, "Serveur injoignable.")
    banc.horloge["t"] = T0
    assert refus(regler(banc, "jamais", "autre")) == (404, "Instance inconnue.")
    pas_prete = (409, "Instance pas prête : attend la prochaine mission.")
    assert refus(regler(banc)) == pas_prete                             # `pause_auto` nul
    etat_avec(banc, jeton)
    assert refus(regler(banc)) == pas_prete                             # `pause_auto` absent
    assert banc.db.ordres == [] and banc.db.journal == []
    # DCS arrêté, rien de pilotable : le réglage se pose.
    etat_avec(banc, jeton, "dcs-arrete", pause_auto="dcs", pilotable=False)
    assert regler(banc).status_code == 201


def test_la_pause_auto_n_occupe_pas_l_instance(banc):
    pret_a_regler(banc)
    reussi(banc, "mission-pause")
    assert regler(banc).status_code == 201                              # pendant un ordre de mission
    banc.db.ordres[0].etat = "refuse"
    reussi(banc, "mission-pause")                                       # et un ordre de mission pendant un réglage
    assert [(o.type, o.etat) for o in banc.db.ordres] == [
        ("mission-pause", "refuse"), ("pause-auto", "pose"), ("mission-pause", "pose")]
    assert instances_vues(banc)[CLE]["ordre"]["type"] == "mission-pause"


def test_le_dernier_reglage_gagne(banc):
    jeton = pret_a_regler(banc)
    assert envoyer_etat(banc, jeton, corps_etat([
        instance(CLE, pause_auto="dcs"), instance("DCS.server2", pause_auto="dcs")])).status_code == 200
    assert regler(banc, "jamais", "DCS.server2").status_code == 201
    assert regler(banc, "jamais").status_code == 201
    assert regler(banc, "chargement").status_code == 201
    ailleurs, premier, second = banc.db.ordres
    assert (premier.etat, premier.detail, premier.rendu_le) == ("refuse", "remplacé", T0)
    assert (ailleurs.etat, second.etat) == ("pose", "pose")
    assert {(o["id"], o["regle"]) for o in appeler(banc, jeton).json()["ordres"]} == {
        (ailleurs.id, "jamais"), (second.id, "chargement")}
    assert regler(banc, "dcs").status_code == 201                       # un réglage déjà remis ne change pas
    assert (second.etat, second.detail) == ("remis", None)


def test_les_delais_de_la_pause_auto(banc):
    jeton = pret_a_regler(banc)
    assert regler(banc).status_code == 201
    [o] = banc.db.ordres
    assert agent_ordres.etat_affiche(o, T0 + 2 * MIN - SEC) == "pose"
    assert agent_ordres.etat_affiche(o, T0 + 2 * MIN) == "expire"
    banc.horloge["t"] = T0 + 2 * MIN
    assert appeler(banc, jeton).status_code == 204 and o.etat == "pose"
    o.etat, o.remis_le = "remis", T0
    assert agent_ordres.etat_affiche(o, T0 + 10 * MIN - SEC) == "remis"
    assert agent_ordres.etat_affiche(o, T0 + 10 * MIN) == "sans_reponse"


def test_la_remise_de_la_pause_auto_prend_le_verrou_de_la_pose(banc, monkeypatch):
    jeton = donner_un_jeton(banc.db)
    pris = []

    async def verrou(db):
        pris.append(banc.horloge["t"])
        banc.horloge["t"] = T0 + 2 * MIN

    monkeypatch.setattr(agent, "verrouiller_emission", verrou)
    poser(banc.db, "p-1", type="pause-auto", instance=CLE, regle="dcs")
    assert appeler(banc, jeton).status_code == 204 and pris == [T0]
    assert [o.etat for o in banc.db.ordres] == ["pose"]


def test_un_jeton_qui_part_refuse_aussi_un_reglage_pose(banc):
    pret_a_regler(banc)
    assert regler(banc).status_code == 201
    geste_sur_le_jeton(banc, "revoque")
    [o] = banc.db.ordres
    assert (o.etat, o.detail) == ("refuse", "jeton révoqué")


def test_le_centre_voit_le_reglage(banc):
    jeton = pret_a_regler(banc, "jamais")
    vues = instances_vues(banc)
    assert (vues[CLE]["pause_auto"], vues[CLE]["pause_auto_ordre"]) == ("jamais", None)
    assert (vues["DCS.server2"]["pause_auto"], vues["DCS.server2"]["pause_auto_ordre"]) == (None, None)
    assert regler(banc, "chargement").status_code == 201
    [o] = banc.db.ordres
    attendu = {"id": o.id, "regle": "chargement", "remis_le": None}
    assert instances_vues(banc)[CLE]["pause_auto_ordre"] == attendu
    banc.horloge["t"] = T0 + MIN
    assert len(appeler(banc, jeton).json()["ordres"]) == 1
    assert instances_vues(banc)[CLE]["pause_auto_ordre"] == attendu | {"remis_le": (T0 + MIN).isoformat()}
    assert instances_vues(banc)[CLE]["pause_auto"] == "jamais"          # le relevé, tant que l'agent n'a pas rendu
    assert rendre(banc, jeton, o.id, {"statut": "fait", "detail": "réglage pris"}).status_code == 200
    i = instances_vues(banc)[CLE]
    assert (i["pause_auto"], i["pause_auto_ordre"], i["deduit"]) == ("chargement", None, False)


def test_apres_fait_la_fiche_le_bandeau_et_la_pose_lisent_pareil(banc):
    """« Pause » faite : « Reprendre » se pose aussitôt, avec la mission et la date que l'écran montre."""
    jeton = pret(banc)
    pause = reussi(banc, "mission-pause")
    banc.horloge["t"] = T0 + MIN
    assert len(appeler(banc, jeton).json()["ordres"]) == 1
    assert rendre(banc, jeton, pause.id, {"statut": "fait"}).status_code == 200
    [garde] = banc.db.etats
    avant = (garde.etat_id, [dict(i) for i in garde.instances])
    etat = banc.centre.get(CENTRE).json()["etat"]["serveurs"][0]
    i = etat["instances"][0]
    assert (i["etat"], i["deduit"], etat["comptes"]["pauses"]) == ("en-pause", True, 1)
    assert refus(poser_au_centre(banc, demande("mission-pause"))) == (409, "Impossible dans l'état actuel de l'instance.")
    assert poser_au_centre(
        banc, demande("mission-reprendre", attendue=i["mission"], attendue_depuis=i["depuis"])).status_code == 201
    charge = banc.db.ordres[-1]
    charge.type, charge.etat, charge.rendu_le, charge.mission_nom = "mission-charger", "fait", T0 + MIN, "Syrie"
    i = instances_vues(banc)[CLE]
    assert (i["etat"], i["mission"], i["depuis"], i["joueurs"], i["duree_s"]) == ("en-cours", "Syrie", None, None, None)
    o = reussi(banc, "mission-relancer", attendue="Syrie", attendue_depuis=None)
    assert (o.attendue, o.attendue_depuis) == ("Syrie", None)
    assert (garde.etat_id, garde.instances) == avant                    # rien ne s'écrit dans l'état reçu
