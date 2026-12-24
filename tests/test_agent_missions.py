"""Lot « Piloter les missions : le socle » -- les ordres de mission, la liste des missions (`POST /api/agent/missions`,
`app/agent_missions.py`) et ce que le canal des ordres en fait.

Hors ligne : la base est celle de `test_agent_etat` (la `FausseBase` des ordres, avec `agent_etat`), étendue à
`agent_missions` ; l'heure est celle de `agent_ordres._maintenant`, à la main. La base réelle (verrous, courses, cascade,
migration) se joue au rapport.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent_ordres, defense
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentMissions
from test_agent_etat import Base, corps as corps_etat, envoyer as envoyer_etat, instance
from test_agent_ordres import (
    ADMIN, CANAL, CENTRE, T0, TestClient, _Resultat, cookie_de_session, donner_un_jeton, lire, poser, rendre,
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
])
def test_en_cours_accents_et_casse(banc, detail, attendue):
    assert agent_ordres.etape_dite(detail) == attendue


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
