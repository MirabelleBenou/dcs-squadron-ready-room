"""Lot « Piloter les missions depuis Discord » -- le panneau `/rr-agent missions` (`app/agent_discord_missions.py`).

1. la commande, l'aiguillage des clics, le droit (à la commande et à chaque action) ;
2. les vues : choisir, le panneau et ses raisons, les boutons selon l'état, les menus de missions, la confirmation ;
3. les gestes : ce qui a changé entre deux clics (rien de posé), le double clic, l'ordre égal à celui du Centre,
   l'annulation des deux sortes ;
4. les textes repris du Centre ; la forme de chaque message ; le jeton d'interaction nulle part ;
5. le suivi : chaque étape, chaque fin, le suivi périmé.

Hors ligne : la base est celle de `test_agent_discord` ; la base réelle (verrou, courses) se joue au rapport.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import agent_discord, agent_discord_missions as missions, agent_ordres, discord_rsvp, langue
from app.auth import get_current_user
from app.capabilities import require_command_access
from app.config import settings
from app.db import get_db
from app.main import app
from app.models import AgentOrdre
from test_agent_discord import (
    CLIENT_ID, JETON_INTERACTION, MEMBRE_ID, ROLE_AUTRE, ROLE_PILOTE_AGENT, Base, Session, logs_app,
)
from test_agent_ordres import ADMIN, T0, TestClient, cookie_de_session, donner_un_jeton, serveur_dcs

RACINE = Path(__file__).resolve().parent.parent
FR, EN = langue.TEXTES["fr"], langue.TEXTES["en"]
MIN = timedelta(minutes=1)
SEC = timedelta(seconds=1)
TOUS = ",".join(agent_ordres.TYPES)
MISSION = "Foothold Caucasus"
LISTE = [("m-1", MISSION), ("m-2", "Kobuleti CAS"), ("m-3", "Range Caucasus")]
SUIVRE = missions.suivre      # le vrai suivi : la fixture `banc` le remplace par un double qui note ses arguments


# --- Le banc ----------------------------------------------------------------------------------------------------------------


@pytest.fixture
def banc(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "DISCORD_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    horloge = {"t": T0}
    monkeypatch.setattr(agent_ordres, "_maintenant", lambda: horloge["t"])
    db = Base()
    suivis = []

    async def faux_suivi(*args):
        suivis.append(args)

    monkeypatch.setattr(missions, "suivre", faux_suivi)
    missions._SUIVIS.clear()
    yield SimpleNamespace(db=db, horloge=horloge, suivis=suivis)
    missions._SUIVIS.clear()


def inst(cle="DCS.server1", etat="en-cours", *, nom="Campagne Caucase", mission=MISSION, joueurs=7, depuis=-134 * MIN,
         pilotable=True):
    """Une instance telle que l'état la garde."""
    avec = etat in ("en-cours", "en-pause")
    return {"cle": cle, "nom": nom, "etat": etat, "mission": mission if avec else None,
            "joueurs": joueurs if avec else None, "cause": None, "pilotable": pilotable,
            "depuis": (T0 + depuis).isoformat() if depuis is not None else None}


def serveur(db, ident=1, instances=(), *, nom="Serveur DCS", pilotage=True, annonces=TOUS, jeton=True, vu=timedelta(0),
            listes=None):
    """Un serveur, son jeton, son dernier état, et la liste des missions de chaque instance qui en reçoit une."""
    db.serveurs.append(serveur_dcs(ident, nom=nom))
    if not jeton:
        return
    donner_un_jeton(db, serveur_id=ident, pilotage_serveur=pilotage, ordres_annonces=annonces)
    ident_jeton = db.jetons[-1].id
    recu = T0 - vu
    db.etats.append(SimpleNamespace(jeton_id=ident_jeton, vu_le=recu, recu_le=recu, releve_le=recu, etat_id=f"e{ident}",
                                    instances=list(instances)))
    for i in instances:
        liste = LISTE if listes is None else listes.get(i["cle"])
        if liste is not None:
            donner_la_liste(db, ident_jeton, i["cle"], liste)


def donner_la_liste(db, jeton_id, cle, liste, *, en_cours="m-1", tronquee=False):
    db.missions = [m for m in db.missions if (m.jeton_id, m.instance) != (jeton_id, cle)]
    db.missions.append(SimpleNamespace(
        jeton_id=jeton_id, instance=cle, en_cours=en_cours, tronquee=tronquee, recu_le=T0, change_le=T0,
        missions=[{"id": i, "nom": n} for i, n in liste]))


def une_instance(banc, etat="en-cours", **plus):
    serveur(banc.db, instances=[inst(etat=etat, **plus)])
    return banc.db.etats[0].instances


def deux_instances(banc, etat="en-cours", **plus):
    serveur(banc.db, instances=[
        inst(etat=etat, **plus), inst("DCS.server2", "en-pause", nom="Campagne Syrie", mission="Syria v3", joueurs=0)])
    return banc.db.etats[0].instances


def changer(banc, rang=0, **plus):
    """L'état change : une liste neuve d'instances, comme un envoi de l'agent."""
    instances = [dict(i) for i in banc.db.etats[0].instances]
    instances[rang].update(plus)
    banc.db.etats[0].instances = instances


# --- Les interactions -------------------------------------------------------------------------------------------------------


def membre(user_id=MEMBRE_ID, roles=(ROLE_PILOTE_AGENT,), permissions="0", nick="Hunter"):
    return {"user": {"id": user_id, "username": "hunter42", "global_name": "Hunter"}, "nick": nick, "roles": list(roles),
            "permissions": permissions}


def commande(db, locale="fr", **plus):
    body = {"type": 2, "locale": locale, "token": JETON_INTERACTION, "member": membre(**plus),
            "data": {"name": "rr-agent", "type": 1, "options": [{"name": "missions", "type": 1}]}}
    rep = asyncio.run(agent_discord.traiter(db, body))
    assert rep["type"] == 4 and rep["data"]["flags"] == 64
    return forme(rep)


def corps_clic(custom_id, values=None, *, message="900", locale="fr", jeton=JETON_INTERACTION, **plus):
    data = {"custom_id": custom_id, "component_type": 3 if values else 2}
    if values:
        data["values"] = values
    return {"type": 3, "locale": locale, "token": jeton, "member": membre(**plus), "message": {"id": message}, "data": data}


def clic(db, custom_id, values=None, **plus):
    rep = asyncio.run(missions.clic(db, corps_clic(custom_id, values, **plus)))
    assert rep["type"] == 7 and "flags" not in rep["data"], rep
    return forme(rep)


def forme(rep):
    """Les limites de Discord, tenues par toute réponse : 5 rangées ; 5 boutons ou un menu par rangée ; 25 options ;
    `custom_id` de 1 à 100 caractères, uniques ; libellé de bouton 80 ; libellé, valeur et description d'option 100 ;
    contenu 2000 ; aucune mention, et la liste des composants toujours dite."""
    data = rep["data"]
    assert data["allowed_mentions"] == {"parse": []}
    assert 1 <= len(data["content"]) <= 2000
    forme_composants(data["components"])
    return rep


def forme_composants(rangees):
    assert len(rangees) <= 5
    idents = []
    for rangee in rangees:
        assert rangee["type"] == 1
        composants = rangee["components"]
        assert composants
        if composants[0]["type"] == 3:
            [menu] = composants
            assert 1 <= len(menu["options"]) <= 25 and len(menu["placeholder"]) <= 150
            assert len({o["value"] for o in menu["options"]}) == len(menu["options"])
            for o in menu["options"]:
                assert 1 <= len(o["label"]) <= 100 and 1 <= len(o["value"]) <= 100
                assert len(o.get("description", "")) <= 100
        else:
            assert len(composants) <= 5
            for b in composants:
                assert b["type"] == 2 and b["style"] in (1, 2, 3, 4) and 1 <= len(b["label"]) <= 80
        for c in composants:
            assert 1 <= len(c["custom_id"]) <= 100
            idents.append(c["custom_id"])
    assert len(idents) == len(set(idents))


def contenu(rep):
    return rep["data"]["content"]


def lignes(rep):
    return contenu(rep).split("\n")


def boutons(rep):
    return [b for r in rep["data"]["components"] for b in r["components"] if b["type"] == 2]


def libelles(rep):
    return [b["label"] for b in boutons(rep)]


def bouton(rep, libelle):
    return next(b["custom_id"] for b in boutons(rep) if b["label"] == libelle)


def menus(rep):
    return [c for r in rep["data"]["components"] for c in r["components"] if c["type"] == 3]


def tous_les_ids(rep):
    return [c["custom_id"] for r in rep["data"]["components"] for c in r["components"]]


def valeur(menu, libelle):
    return next(o["value"] for o in menu["options"] if o["label"] == libelle)


def choisir_mission(db, panneau, nom, **plus):
    menu = next(m for m in menus(panneau) if any(o["label"] == nom for o in m["options"]))
    return clic(db, menu["custom_id"], [valeur(menu, nom)], **plus)


# --- 1 · la commande, l'aiguillage, le droit ------------------------------------------------------------------------------------


def test_definition_de_la_commande():
    for plusieurs in (False, True):
        c = agent_discord.commande_dcs(plusieurs)
        assert [o["name"] for o in c["options"]] == ["statut", "missions", "rrlog", "maj", "version"]
        sous = c["options"][1]
        assert sous == {"type": 1, "name": "missions", "description": "Control the server's missions",
                        "description_localizations": {"fr": "Piloter les missions du serveur"}}
        assert c["description"] == "DCS server: status, missions, agent orders"
        assert c["description_localizations"] == {"fr": "Serveur DCS : état, missions, ordres à l'agent"}


def test_aiguillage_des_clics(monkeypatch):
    monkeypatch.setattr(settings, "DISCORD_PUBLIC_KEY", "00" * 32)
    monkeypatch.setattr(discord_rsvp, "verify_signature", lambda *a: True)
    vus = []

    async def faux_panneau(db, body):
        vus.append("panneau")
        return {"type": 7, "data": {}}

    async def faux_rsvp(db, body):
        vus.append("rsvp")
        return {"type": 7, "data": {}}

    monkeypatch.setattr(missions, "clic", faux_panneau)
    monkeypatch.setattr(discord_rsvp, "_handle_rsvp_click", faux_rsvp)

    async def _db():
        return None

    app.dependency_overrides[get_db] = _db
    try:
        client = TestClient(app, follow_redirects=False)
        entetes = {"X-Signature-Ed25519": "00", "X-Signature-Timestamp": "1"}
        for data in ({"custom_id": "rra:l"}, {"custom_id": "rra:n'importe quoi"}, {"custom_id": "rsvp:rra:l"},
                     {"custom_id": "RRA:l"}, {"custom_id": 3}, {}):
            client.post("/discord/interactions", json={"type": 3, "data": data}, headers=entetes)
        client.post("/discord/interactions", json={"type": 3}, headers=entetes)
    finally:
        app.dependency_overrides.clear()
    assert vus == ["panneau", "panneau", "rsvp", "rsvp", "rsvp", "rsvp", "rsvp"]


def test_le_droit_a_la_commande(banc):
    une_instance(banc)
    for locale, t in (("fr", FR), ("en-US", EN)):
        rep = commande(banc.db, locale, roles=[ROLE_AUTRE])
        assert contenu(rep) == t["dcs_refus_droit"] and rep["data"]["components"] == []
    for plus in ({"roles": [], "user_id": ADMIN["id"]}, {"roles": [], "permissions": "8"}, {}):
        assert contenu(commande(banc.db, **plus)).startswith("**Campagne Caucase**"), plus
    # Hors du serveur Discord (pas de `member`) : le refus, de la même forme.
    body = {"type": 2, "locale": "fr", "user": {"id": ADMIN["id"]},
            "data": {"name": "rr-agent", "options": [{"name": "missions"}]}}
    rep = forme(asyncio.run(agent_discord.traiter(banc.db, body)))
    assert contenu(rep) == FR["dcs_refus_droit"] and rep["data"]["components"] == []


def test_le_droit_perdu_entre_deux_clics_a_chaque_action(banc):
    deux_instances(banc)
    accueil = commande(banc.db)
    [choix] = menus(accueil)
    panneau = clic(banc.db, choix["custom_id"], [choix["options"][0]["value"]])
    confirmation = clic(banc.db, bouton(panneau, "Relancer"))
    [charger] = menus(panneau)
    gestes = [(i, None) for i in tous_les_ids(panneau) + tous_les_ids(confirmation) if ":m0:" not in i]
    gestes += [(charger["custom_id"], [charger["options"][0]["value"]]), (choix["custom_id"], [choix["options"][0]["value"]])]
    # L'annulation : un ordre posé, sa vue, puis le droit retiré.
    ordre = clic(banc.db, bouton(panneau, "Pause"))
    gestes += [(i, None) for i in tous_les_ids(ordre)]
    assert len(banc.db.ordres) == 1 and any(i.startswith("rra:x:") for i, _ in gestes)
    banc.db.capacites = set()
    banc.suivis.clear()
    for custom_id, values in gestes:
        rep = clic(banc.db, custom_id, values)
        assert contenu(rep) == FR["dcs_refus_droit"] and rep["data"]["components"] == [], custom_id
    assert [o.etat for o in banc.db.ordres] == ["pose"] and banc.suivis == [] and missions._SUIVIS == {}


# --- 2 · les vues ---------------------------------------------------------------------------------------------------------------


def test_aucune_instance(banc):
    rep = commande(banc.db)
    assert lignes(rep) == [FR["dcs_statut_sans_jeton"], FR["dcs_statut_aucune"]]
    assert libelles(rep) == ["Actualiser"]
    serveur(banc.db, instances=[])
    rep = commande(banc.db)
    assert lignes(rep) == ["État serveur : OK · relevé il y a 0 s", FR["dcs_statut_aucune"]]
    assert libelles(rep) == ["Actualiser"] and menus(rep) == []
    rep = clic(banc.db, bouton(rep, "Actualiser"))
    assert lignes(rep)[-1] == FR["dcs_statut_aucune"]


def test_une_instance_ouvre_le_panneau(banc):
    une_instance(banc)
    rep = commande(banc.db)
    assert lignes(rep) == ["**Campagne Caucase**", "En cours · Foothold Caucasus · 2 h 14 · 7 joueurs"]
    assert libelles(rep) == ["Pause", "Relancer", "Arrêter", "Actualiser"]
    assert [b["style"] for b in boutons(rep)] == [2, 2, 4, 2]
    [menu] = menus(rep)
    assert menu["placeholder"] == "Charger une mission"
    assert [o["label"] for o in menu["options"]] == ["Kobuleti CAS", "Range Caucasus"]      # sans la mission qui tourne
    assert banc.suivis == [] and banc.db.commits == 0 and banc.db.ordres == []
    rep = commande(banc.db, "en-US")
    assert lignes(rep)[1] == "Running · Foothold Caucasus · 2 h 14 · 7 players"
    assert libelles(rep) == ["Pause", "Restart", "Stop", "Refresh"] and menus(rep)[0]["placeholder"] == "Load a mission"


def test_plusieurs_instances_on_choisit(banc):
    deux_instances(banc)
    rep = commande(banc.db)
    assert contenu(rep) == "État serveur : OK · relevé il y a 0 s" and boutons(rep) == []
    [menu] = menus(rep)
    assert menu["placeholder"] == "Choisir une instance"
    assert [(o["label"], o["description"]) for o in menu["options"]] == [
        ("Campagne Caucase", "En cours · Foothold Caucasus · 7 joueurs"),
        ("Campagne Syrie", "En pause · Syria v3 · 0 joueur"),
    ]
    panneau = clic(banc.db, menu["custom_id"], [menu["options"][1]["value"]])
    assert lignes(panneau)[0] == "**Campagne Syrie**"
    assert libelles(panneau) == ["Reprendre", "Relancer", "Arrêter", "Actualiser", "Autre instance"]
    retour = clic(banc.db, bouton(panneau, "Autre instance"))
    assert menus(retour)[0]["options"] == menu["options"]


def test_deux_serveurs(banc):
    serveur(banc.db, 1, [inst()], nom="Alpha_1")
    serveur(banc.db, 2, [inst("DCS.server1", nom="Soirée", etat="mission-arretee")], nom="Bravo")
    serveur(banc.db, 3, nom="Sans jeton", jeton=False)
    rep = commande(banc.db)
    assert lignes(rep) == [
        "**Alpha\\_1** · État serveur : OK · relevé il y a 0 s",
        "**Bravo** · État serveur : OK · relevé il y a 0 s",
        "**Sans jeton** · " + FR["dcs_statut_sans_jeton"],
    ]
    [menu] = menus(rep)
    assert [o["label"] for o in menu["options"]] == ["Alpha_1 · Campagne Caucase", "Bravo · Soirée"]
    assert [o["description"] for o in menu["options"]][1] == "Mission arrêtée"
    panneau = clic(banc.db, menu["custom_id"], [menu["options"][1]["value"]])
    assert lignes(panneau)[:2] == ["**Soirée** · Bravo", "Mission arrêtée · 2 h 14"]
    # Deux serveurs, une seule instance : le panneau s'ouvre directement, avec le serveur.
    banc.db.etats[1].instances = []
    rep = commande(banc.db)
    assert lignes(rep)[0] == "**Campagne Caucase** · Alpha\\_1" and "Autre instance" not in libelles(rep)


def test_menus_d_instances_cent_vingt_cinq_au_plus(banc):
    for n in range(1, 6):
        serveur(banc.db, n, [inst(f"i{k:02d}", nom=f"Instance {k:02d}") for k in range(30)], nom=f"Serveur {n}",
                listes={})
    rep = commande(banc.db)
    assert [len(m["options"]) for m in menus(rep)] == [25] * 5
    assert lignes(rep)[-1] == FR["dcs_statut_reste"].replace("{n}", "25")
    assert len({o["value"] for m in menus(rep) for o in m["options"]}) == 125


@pytest.mark.parametrize("plus, raison", [
    ({"pilotage": False}, "dcs_m_srv_p_non"),
    ({"pilotage": None}, "dcs_m_srv_p_requis"),
    ({"annonces": "rrlog,agent-maj,mission-annuler"}, "dcs_m_srv_p_requis"),
    ({"vu": 10 * MIN}, "dcs_m_srv_p_injoignable"),
    ({"pilotable": False}, "dcs_m_srv_p_pas_prete"),
    ({"pilotage": False, "vu": 10 * MIN, "pilotable": False}, "dcs_m_srv_p_non"),      # la barre d'abord
    ({"vu": 10 * MIN, "pilotable": False}, "dcs_m_srv_p_injoignable"),
])
def test_chaque_raison_du_panneau(banc, plus, raison):
    pilotable = plus.pop("pilotable", True)
    serveur(banc.db, instances=[inst(pilotable=pilotable)], **plus)
    rep = commande(banc.db)
    assert lignes(rep)[2:] == [FR[raison]]
    assert libelles(rep) == ["Actualiser"] and menus(rep) == []
    assert lignes(commande(banc.db, "en-US"))[2:] == [EN[raison]]


@pytest.mark.parametrize("etat", ["dcs-arrete", "inconnu"])
def test_ni_bouton_ni_raison_quand_l_etat_le_dit(banc, etat):
    serveur(banc.db, instances=[inst(etat=etat, pilotable=False)])
    rep = commande(banc.db)
    assert len(lignes(rep)) == 2 and libelles(rep) == ["Actualiser"] and menus(rep) == []


@pytest.mark.parametrize("etat, gestes, menu", [
    ("en-cours", ["Pause", "Relancer", "Arrêter"], True),
    ("en-pause", ["Reprendre", "Relancer", "Arrêter"], True),
    ("mission-arretee", [], True),
    ("dcs-arrete", [], False),
    ("inconnu", [], False),
])
def test_les_boutons_selon_l_etat(banc, etat, gestes, menu):
    une_instance(banc, etat)
    rep = commande(banc.db)
    assert libelles(rep) == gestes + ["Actualiser"] and bool(menus(rep)) is menu
    if etat == "mission-arretee":
        assert [o["label"] for o in menus(rep)[0]["options"]] == [n for _, n in LISTE]


def test_seuls_les_ordres_annonces_ont_un_bouton(banc):
    serveur(banc.db, instances=[inst()], annonces="mission-relancer")
    rep = commande(banc.db)
    assert libelles(rep) == ["Relancer", "Actualiser"] and menus(rep) == []


@pytest.mark.parametrize("n, tailles, titres", [
    (26, [25, 1], ["Charger une mission (1 à 25)", "Charger une mission (26 à 26)"]),
    (100, [25, 25, 25, 25], [f"Charger une mission ({a} à {a + 24})" for a in (1, 26, 51, 76)]),
])
def test_les_menus_de_missions(banc, n, tailles, titres):
    liste = [(f"x-{k}", f"Mission {k:03d}") for k in range(1, n + 1)]
    serveur(banc.db, instances=[inst(etat="mission-arretee")], listes={"DCS.server1": liste})
    rep = commande(banc.db)
    assert [len(m["options"]) for m in menus(rep)] == tailles and [m["placeholder"] for m in menus(rep)] == titres
    assert [o["label"] for m in menus(rep) for o in m["options"]] == [nom for _, nom in liste]
    assert len(rep["data"]["components"]) == 1 + len(tailles)


@pytest.mark.parametrize("liste, tronquee, phrase", [
    (None, False, "dcs_m_srv_p_liste_attente"), ([], False, "dcs_m_srv_p_liste_vide"),
    (LISTE, True, "dcs_m_srv_p_liste_coupee"),
])
def test_les_phrases_de_la_liste(banc, liste, tronquee, phrase):
    serveur(banc.db, instances=[inst()], listes={})
    if liste is not None:
        donner_la_liste(banc.db, banc.db.jetons[0].id, "DCS.server1", liste, tronquee=tronquee)
    rep = commande(banc.db)
    assert lignes(rep)[2:] == [FR[phrase]] and bool(menus(rep)) is bool(liste)


@pytest.mark.parametrize("joueurs, phrase, preavis", [
    (0, "Aucun joueur connecté.", False), (1, "1 joueur connecté.", True), (7, "7 joueurs connectés.", True),
    (None, "", True),
])
def test_la_confirmation_selon_les_joueurs(banc, joueurs, phrase, preavis):
    une_instance(banc, joueurs=joueurs)
    rep = clic(banc.db, bouton(commande(banc.db), "Relancer"))
    attendu = ["**Relancer « Foothold Caucasus » ?**",
               " ".join(p for p in ("**Campagne Caucase**.", "La mission repart de zéro.", phrase) if p)]
    if preavis:
        assert lignes(rep) == attendu + ["Préavis en jeu :"]
        assert [(b["label"], b["style"]) for b in boutons(rep)] == [("1 min", 1), ("5 min", 2), ("Aucun", 4), ("Retour", 2)]
    else:
        assert lignes(rep) == attendu
        assert [(b["label"], b["style"]) for b in boutons(rep)] == [("Relancer", 4), ("Retour", 2)]
    assert banc.db.ordres == [] and banc.db.commits == 0
    assert lignes(clic(banc.db, bouton(rep, "Retour")))[0] == "**Campagne Caucase**"


def test_les_confirmations_d_arret_et_de_charge(banc):
    une_instance(banc)
    panneau = commande(banc.db)
    arret = clic(banc.db, bouton(panneau, "Arrêter"))
    assert lignes(arret)[:2] == ["**Arrêter « Foothold Caucasus » ?**",
                                "**Campagne Caucase**. DCS reste ouvert, sans mission. 7 joueurs connectés."]
    charge = choisir_mission(banc.db, panneau, "Kobuleti CAS")
    assert lignes(charge) == ["**Charger « Kobuleti CAS » ?**",
                              "**Campagne Caucase**. La mission en cours s'arrête. 7 joueurs connectés.", "Préavis en jeu :"]
    en = clic(banc.db, bouton(commande(banc.db, "en-US"), "Stop"), locale="en-US")
    assert lignes(en) == ["**Stop “Foothold Caucasus”?**",
                          "**Campagne Caucase**. DCS stays open, with no mission. 7 players connected.", "In-game notice:"]
    assert libelles(en) == ["1 min", "5 min", "None", "Back"]


def test_la_confirmation_mission_arretee(banc):
    une_instance(banc, "mission-arretee")
    rep = choisir_mission(banc.db, commande(banc.db), "Kobuleti CAS")
    assert lignes(rep) == ["**Charger « Kobuleti CAS » ?**", "**Campagne Caucase**. Le serveur repart sur cette mission."]
    assert [(b["label"], b["style"]) for b in boutons(rep)] == [("Charger", 1), ("Retour", 2)]
    rep = clic(banc.db, bouton(rep, "Charger"))
    [o] = banc.db.ordres
    assert (o.type, o.mission, o.preavis_s, o.preavis_texte, o.attendue) == ("mission-charger", "m-2", 0, None, None)
    assert lignes(rep) == ["**Campagne Caucase**", "Charger « Kobuleti CAS » : en attente de l'agent."]


# --- 3 · les gestes -------------------------------------------------------------------------------------------------------------


def _confirmation(banc, geste="Relancer"):
    panneau = commande(banc.db)
    if geste == "Charger":
        return panneau, choisir_mission(banc.db, panneau, "Kobuleti CAS")
    return panneau, clic(banc.db, bouton(panneau, geste))


CHANGEMENTS = {
    "autre-mission": {"mission": "Range Caucasus"},
    "relance": {"depuis": (T0 - 1 * MIN).isoformat()},      # le même nom, un autre `depuis`
    "arretee": {"etat": "mission-arretee", "mission": None, "joueurs": None},
}


@pytest.mark.parametrize("changement", CHANGEMENTS)
@pytest.mark.parametrize("geste", ["Relancer", "Arrêter", "Charger"])
def test_la_mission_change_entre_le_panneau_et_la_confirmation(banc, changement, geste):
    une_instance(banc)
    panneau = commande(banc.db)
    changer(banc, **CHANGEMENTS[changement])
    rep = (choisir_mission(banc.db, panneau, "Kobuleti CAS") if geste == "Charger"
           else clic(banc.db, bouton(panneau, geste)))
    assert lignes(rep)[:2] == ["La mission a changé.", "**Campagne Caucase**"]
    assert banc.db.ordres == [] and banc.db.commits == 0


@pytest.mark.parametrize("changement", CHANGEMENTS)
@pytest.mark.parametrize("geste", ["Relancer", "Arrêter", "Charger"])
def test_la_mission_change_entre_la_confirmation_et_le_preavis(banc, changement, geste):
    une_instance(banc)
    _, confirmation = _confirmation(banc, geste)
    changer(banc, **CHANGEMENTS[changement])
    for libelle in ("1 min", "5 min", "Aucun"):
        rep = clic(banc.db, bouton(confirmation, libelle))
        assert lignes(rep)[0] == "La mission a changé."
    assert banc.db.ordres == [] and banc.db.commits == 0 and banc.db.journal == [] and banc.suivis == []


@pytest.mark.parametrize("geste", ["Pause", "Relancer"])
def test_un_depuis_a_deux_secondes_pres(banc, geste):
    une_instance(banc)
    panneau = commande(banc.db)
    changer(banc, depuis=(T0 - 134 * MIN + 2 * SEC).isoformat())
    rep = clic(banc.db, bouton(panneau, geste))
    assert "La mission a changé." not in contenu(rep)
    changer(banc, depuis=(T0 - 134 * MIN + 3 * SEC).isoformat())
    rep = clic(banc.db, bouton(panneau, "Relancer"))
    assert lignes(rep)[0] == "La mission a changé."


@pytest.mark.parametrize("liste", [
    [("m-1", MISSION), ("m-2", "Autre fichier")],                   # même identifiant, autre nom
    [("m-1", MISSION), ("m-9", "Kobuleti CAS")],                    # même nom, autre identifiant
    [("m-1", MISSION)],
])
def test_la_liste_change_avant_de_charger(banc, liste):
    une_instance(banc)
    panneau, confirmation = _confirmation(banc, "Charger")
    donner_la_liste(banc.db, banc.db.jetons[0].id, "DCS.server1", liste)
    assert lignes(clic(banc.db, bouton(confirmation, "1 min")))[0] == "Mission introuvable."
    assert lignes(choisir_mission(banc.db, panneau, "Kobuleti CAS"))[0] == "Mission introuvable."
    assert banc.db.ordres == [] and banc.db.commits == 0


def test_pause_et_reprendre_partent_sans_confirmation(banc):
    une_instance(banc)
    rep = clic(banc.db, bouton(commande(banc.db), "Pause"))
    [o] = banc.db.ordres
    assert (o.type, o.preavis_s, o.preavis_texte, o.attendue) == ("mission-pause", 0, None, MISSION)
    assert lignes(rep) == ["**Campagne Caucase**", "Pause : en attente de l'agent."]
    assert libelles(rep) == ["Annuler l'ordre", "Actualiser"] and banc.db.commits == 1


@pytest.mark.parametrize("libelle", ["1 min", "Aucun"])
def test_un_double_clic_ne_pose_qu_un_ordre(banc, libelle):
    une_instance(banc)
    _, confirmation = _confirmation(banc)
    clic(banc.db, bouton(confirmation, libelle))
    rep = clic(banc.db, bouton(confirmation, libelle))
    assert len(banc.db.ordres) == 1
    assert lignes(rep)[0] == "Un ordre est déjà en cours sur cette instance."
    assert lignes(rep)[-1] == "Relancer : en attente de l'agent."


def test_des_joueurs_arrivent_apres_la_confirmation_sans_preavis(banc):
    une_instance(banc, joueurs=0)
    _, confirmation = _confirmation(banc)
    changer(banc, joueurs=3)
    rep = clic(banc.db, bouton(confirmation, "Relancer"))
    assert banc.db.ordres == [] and libelles(rep) == ["1 min", "5 min", "Aucun", "Retour"]
    # Les joueurs partis après le choix d'un préavis : aucun préavis, comme le Centre.
    changer(banc, joueurs=0)
    clic(banc.db, bouton(rep, "5 min"))
    assert [(o.preavis_s, o.preavis_texte) for o in banc.db.ordres] == [(0, None)]


def _au_centre(banc, demande):
    """Le même geste par la route du Centre, sur la même base."""
    async def _db():
        return banc.db

    async def _acces():
        return ADMIN

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _acces
    app.dependency_overrides[require_command_access] = _acces
    try:
        client = TestClient(app, follow_redirects=False, headers={"cookie": cookie_de_session(ADMIN)})
        r = client.post("/api/command/agent/ordres", json=demande)
    finally:
        app.dependency_overrides.clear()
    assert r.status_code == 201, r.text


COLONNES = [c.name for c in AgentOrdre.__table__.columns if c.name not in ("id", "source", "par_id", "par_nom")]


@pytest.mark.parametrize("type_, etat, geste, preavis, locale", [
    ("mission-charger", "en-cours", "Charger", 60, "fr"),
    ("mission-relancer", "en-pause", "Relancer", 300, "en-US"),
    ("mission-arreter", "en-cours", "Arrêter", 0, "fr"),
    ("mission-pause", "en-cours", "Pause", 0, "fr"),
    ("mission-reprendre", "en-pause", "Reprendre", 0, "en-US"),
])
def test_l_ordre_pose_est_celui_du_centre(banc, type_, etat, geste, preavis, locale):
    une_instance(banc, etat)
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace(global_name="Hunter", username="hunter42")
    langue_ = langue.langue_discord(locale)
    panneau = commande(banc.db, locale)
    libelle = langue.TEXTES[langue_]["dcs_m_" + "agent_ordre_" + type_.replace("-", "_")]
    if type_ == "mission-charger":
        rep = choisir_mission(banc.db, panneau, "Kobuleti CAS", locale=locale)
    else:
        rep = clic(banc.db, bouton(panneau, libelle), locale=locale)
    if preavis or type_ == "mission-arreter":
        choix = {60: "1 min", 300: "5 min", 0: langue.TEXTES[langue_]["dcs_m_srv_p_sans_preavis"]}[preavis]
        clic(banc.db, bouton(rep, choix), locale=locale)
    [discord] = banc.db.ordres
    [journal_discord] = banc.db.journal
    banc.db.ordres, banc.db.journal = [], []
    _au_centre(banc, {"type": type_, "instance": "DCS.server1", "mission": "m-2" if type_ == "mission-charger" else None,
                      "attendue": MISSION, "attendue_depuis": (T0 - 134 * MIN).isoformat(), "preavis_s": preavis,
                      "langue": langue_})
    [centre] = banc.db.ordres
    assert [getattr(discord, c) for c in COLONNES] == [getattr(centre, c) for c in COLONNES]
    assert (discord.source, discord.par_id, discord.par_nom) == ("discord", MEMBRE_ID, "Hunter")
    assert (centre.source, centre.par_id) == ("centre", ADMIN["id"])
    [journal_centre] = banc.db.journal
    assert (journal_discord.action, journal_discord.objet) == (journal_centre.action, journal_centre.objet)
    assert journal_discord.objet.startswith(f"{type_} · Campagne Caucase") and journal_discord.par_id == int(MEMBRE_ID)


def test_le_journal_dit_le_serveur_et_seulement_avec_un_profil(banc):
    serveur(banc.db, 1, [inst()], nom="Alpha")
    serveur(banc.db, 2, [], nom="Bravo")
    clic(banc.db, bouton(commande(banc.db), "Pause"))
    assert len(banc.db.ordres) == 1 and banc.db.journal == []
    banc.db.ordres = []
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    clic(banc.db, bouton(commande(banc.db), "Pause"))
    assert [j.objet for j in banc.db.journal] == ["mission-pause · Campagne Caucase · Alpha"]


def test_l_annulation_d_un_ordre_pose_par_l_app_seule(banc):
    une_instance(banc)
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    vue = clic(banc.db, bouton(commande(banc.db), "Pause"))
    signaux = agent_ordres.generation_rendu()
    rep = clic(banc.db, bouton(vue, "Annuler l'ordre"))
    assert lignes(rep) == ["**Campagne Caucase**", "Pause : annulé."] and libelles(rep) == ["Retour au panneau"]
    [o] = banc.db.ordres
    assert (o.etat, o.detail) == ("refuse", "annulé") and agent_ordres.generation_rendu() == signaux + 1
    assert [j.objet for j in banc.db.journal][-1] == "mission-annuler · Campagne Caucase"
    assert lignes(clic(banc.db, bouton(rep, "Retour au panneau")))[1].startswith("En cours")
    # Le même bouton, une seconde fois : « Rien à annuler. », rien de neuf.
    encore = clic(banc.db, bouton(vue, "Annuler l'ordre"))
    assert lignes(encore)[0] == "Rien à annuler." and len(banc.db.ordres) == 1


def test_l_annulation_d_un_ordre_remis_pose_mission_annuler(banc):
    une_instance(banc)
    _, confirmation = _confirmation(banc)
    vue = clic(banc.db, bouton(confirmation, "1 min"))
    [o] = banc.db.ordres
    o.etat, o.remis_le, o.etape = "remis", T0, "preavis"
    vue = clic(banc.db, bouton(vue, "Actualiser"))
    assert lignes(vue)[1] == "Relancer : préavis 1 min."
    signaux = agent_ordres.generation()
    rep = clic(banc.db, bouton(vue, "Annuler l'ordre"))
    assert [(x.type, x.etat, x.annule, x.source) for x in banc.db.ordres[1:]] == [
        ("mission-annuler", "pose", o.id, "discord")]
    assert agent_ordres.generation() == signaux + 1
    assert lignes(rep)[1] == "Relancer : préavis 1 min. Annulation demandée." and "Annuler l'ordre" not in libelles(rep)
    assert banc.suivis[-1][0] == o.id
    encore = clic(banc.db, bouton(vue, "Annuler l'ordre"))
    assert lignes(encore)[0] == "Annulation déjà demandée." and len(banc.db.ordres) == 2


def test_une_annulation_vise_l_ordre_vu_et_son_instance(banc):
    deux_instances(banc)
    [choix] = menus(commande(banc.db))
    premier = clic(banc.db, choix["custom_id"], [choix["options"][0]["value"]])
    vue = clic(banc.db, bouton(premier, "Pause"))
    annuler = bouton(vue, "Annuler l'ordre")
    # L'identifiant de l'ordre posé sur l'autre instance, forgé sous celle-ci : rien.
    _, _, serveur_id, _, ordre_id = annuler.split(":")
    autre = choix["options"][1]["value"].split(":")[1]
    rep = clic(banc.db, f"rra:x:{serveur_id}:{autre}:{ordre_id}")
    assert lignes(rep)[0] == "Ordre inconnu." and banc.db.commits == 1
    # L'ordre vu est fini, un autre est posé : l'annulation en retard ne le touche pas.
    # Lot « La pause automatique » : rendu avant le dernier état reçu, l'instance reste « En cours ».
    banc.db.ordres[0].etat, banc.db.ordres[0].rendu_le = "fait", T0 - MIN
    clic(banc.db, bouton(premier, "Pause"))
    rep = clic(banc.db, annuler)
    assert lignes(rep)[0] == "Rien à annuler." and [o.etat for o in banc.db.ordres] == ["fait", "pose"]


def test_annuler_absent_hors_de_ses_conditions(banc):
    une_instance(banc)
    _, confirmation = _confirmation(banc)
    vue = clic(banc.db, bouton(confirmation, "1 min"))
    [o] = banc.db.ordres
    actualiser = bouton(vue, "Actualiser")

    def voir(**plus):
        for cle, v in plus.items():
            setattr(o, cle, v)
        return libelles(clic(banc.db, actualiser))

    assert "Annuler l'ordre" in voir()                                        # posé, pas encore remis
    assert "Annuler l'ordre" in voir(etat="remis", remis_le=T0, etape=None)   # remis, avec un préavis
    assert "Annuler l'ordre" not in voir(etape="chargement")
    assert "Annuler l'ordre" not in voir(etape=None, preavis_s=0)
    banc.db.jetons[0].ordres_annonces = "mission-relancer"
    assert "Annuler l'ordre" not in voir(preavis_s=60)                        # l'agent ne sait pas annuler
    banc.db.jetons[0].ordres_annonces, banc.db.jetons[0].pilotage_serveur = TOUS, False
    assert "Annuler l'ordre" not in voir()                                    # la barre du Centre


def test_l_ordre_d_un_autre_prend_la_place_du_panneau(banc):
    une_instance(banc)
    banc.db.ordres.append(AgentOrdre(
        id="3f1c0b1e-0000-4000-8000-000000000001", serveur_id=1, type="mission-charger", etat="pose", emis_le=T0,
        par_id=ADMIN["id"], par_nom="Kestrel", source="centre", instance="DCS.server1",
        instance_nom="Campagne Caucase", mission="m-2", mission_nom="Kobuleti CAS", preavis_s=0))
    rep = commande(banc.db)
    assert lignes(rep) == ["**Campagne Caucase**", "Charger « Kobuleti CAS » : en attente de l'agent."]
    assert menus(rep) == [] and banc.suivis == []           # la commande tapée ne lance pas de suivi
    clic(banc.db, bouton(rep, "Actualiser"))
    assert [s[0] for s in banc.suivis] == ["3f1c0b1e-0000-4000-8000-000000000001"]


def test_un_refus_s_affiche_en_premiere_ligne(banc):
    une_instance(banc)
    panneau = commande(banc.db)
    banc.db.jetons[0].pilotage_serveur = False
    rep = clic(banc.db, bouton(panneau, "Pause"))
    assert lignes(rep)[0] == "Pilotage non autorisé : case décochée dans l'agent."
    assert lignes(rep)[1] == "**Campagne Caucase**" and banc.db.ordres == [] and banc.db.rollbacks == 1
    banc.db.jetons[0].pilotage_serveur = True
    banc.db.etats[0].vu_le = T0 - 10 * MIN
    assert lignes(clic(banc.db, bouton(panneau, "Pause"), locale="en-US"))[0] == "Server unreachable."


# --- 4 · les textes, les formes, les clics forgés -------------------------------------------------------------------------------


def _centre():
    """Les textes `fr` et `en` du Centre et sa table des détails, lus dans `app.js`."""
    js = (RACINE / "app" / "static" / "app.js").read_text(encoding="utf-8")
    bloc = js[js.index("const COMMAND_SRV_DETAILS"):]
    details = dict(re.findall(r'\["([^"]+)", "(cc_\w+)"\]', bloc[: bloc.index("]);")]))

    def textes_de(cle):
        trouves = re.findall(r'(?m)(?:^|[\s,{])' + cle + r'\s*:\s*("(?:[^"\\]|\\.)*")', js)
        assert len(trouves) == 2, cle
        return [json.loads(x) for x in trouves]

    return textes_de, details


def test_les_textes_repris_du_centre():
    textes_de, details = _centre()
    assert set(missions.DETAILS) == set(details)
    assert all(missions.DETAILS[k] == "dcs_m_" + details[k].removeprefix("cc_") for k in details)
    reprises = set(missions.DETAILS.values())
    reprises |= {k for k in FR if k.startswith(("dcs_m_agent_", "dcs_m_srv_"))}
    for cle in sorted(reprises):
        fr, en = textes_de("cc_" + cle.removeprefix("dcs_m_"))
        assert (FR[cle].rstrip("."), EN[cle].rstrip(".")) == (fr.rstrip("."), en.rstrip(".")), cle
    assert {k for k in FR if k.startswith("dcs_m_")} == {k for k in EN if k.startswith("dcs_m_")}


def test_un_detail_connu_prend_son_point_un_inconnu_reste_tel_quel():
    assert missions._detail(FR, "refusé sur le serveur") == "Refusé sur le serveur."
    assert missions._detail(FR, " La mission a changé. ") == "La mission a changé."
    assert missions._detail(EN, "mission chargée") == "Mission loaded."
    assert missions._detail(FR, "disque *plein* @everyone") == "disque \\*plein\\* @everyone"
    assert missions._detail(FR, None) == ""


def test_noms_a_markdown_a_mention_et_de_cent_caracteres(banc):
    nom, mission = "*a*_b_ @everyone <@&1> [x](y)", "`" * 100
    serveur(banc.db, 1, [inst(nom=nom, mission=mission), inst("DCS.server2", nom="n" * 100, mission="m" * 100)],
            nom="*" * 40, listes={"DCS.server1": [("m-1", "a"), ("m-2", "**\nb " + "é" * 95), ("m-3", "c" * 100)]})
    serveur(banc.db, 2, [], nom="B")
    accueil = commande(banc.db)
    [menu] = menus(accueil)
    assert menu["options"][0]["label"] == f"{'*' * 40} · {nom}"          # dans un menu : tel quel, sur une ligne
    assert menu["options"][1]["label"].endswith("…") and len(menu["options"][1]["label"]) == 100
    assert menu["options"][1]["description"].endswith("…")
    panneau = clic(banc.db, menu["custom_id"], [menu["options"][0]["value"]])
    assert lignes(panneau)[0].startswith("**\\*a\\*\\_b\\_ @everyone <@&1\\> \\[x\\](y)** · \\*")
    assert "\\`" * 100 in lignes(panneau)[1]
    [charger] = menus(panneau)
    assert charger["options"][0]["label"] == "** b " + "é" * 95
    confirmation = clic(banc.db, charger["custom_id"], [charger["options"][1]["value"]])
    assert lignes(confirmation)[0] == f"**Charger « {'c' * 100} » ?**"
    vue = clic(banc.db, bouton(confirmation, "5 min"))
    assert lignes(vue)[1] == f"Charger « {'c' * 100} » : en attente de l'agent."


def test_le_plus_long_custom_id(banc):
    """Un identifiant de serveur à 19 chiffres, une date de l'an 9999 : tout tient en 100 caractères."""
    grand = 9_223_372_036_854_775_807
    une = inst(cle="k" * 64)
    une["depuis"] = "9999-12-31T23:59:59.999999+00:00"
    serveur(banc.db, grand, [une], listes={"k" * 64: LISTE})
    banc.db.etats[0].releve_le = T0
    panneau = commande(banc.db)
    confirmation = choisir_mission(banc.db, panneau, "Kobuleti CAS")
    ids = tous_les_ids(panneau) + tous_les_ids(confirmation)
    assert max(map(len, ids)) <= 100 and all("k" * 12 not in i and "Kobuleti" not in i for i in ids)
    rep = clic(banc.db, bouton(confirmation, "5 min"))
    assert [o.serveur_id for o in banc.db.ordres] == [grand]
    assert max(map(len, tous_les_ids(rep))) <= 100


@pytest.mark.parametrize("custom_id, values", [
    ("rra:", None), ("rra:z", None), ("rra:l:1", None), ("rra:p:1", None), ("rra:p:1:zzzzzzzzzzzz", None),
    ("rra:p:١:000000000000", None), ("rra:p:99999999999999999999:000000000000", None),
    ("rra:p:9999999999999999999:000000000000", None), ("rra:i0", None), ("rra:i0", ["x"]), ("rra:i0", ["1:000"]),
    ("rra:i9", ["1:000000000000"]), ("rra:m0:1:000000000000::", ["pas hexa"]),
    ("rra:gpa:1:000000000000:", None), ("rra:gpa:1:000000000000::999999999999999", None),
    ("rra:gch:1:000000000000::", None), ("rra:orl:1:000000000000::::30", None),
    ("rra:och:1:000000000000::::0", None), ("rra:x:1:000000000000:", None), ("rra:x:1:000000000000:a b", None),
])
def test_un_custom_id_forge_ou_tronque(banc, custom_id, values):
    une_instance(banc)
    rep = clic(banc.db, custom_id, values)
    assert contenu(rep) == "Instance inconnue." and libelles(rep) == ["Autre instance"]
    assert banc.db.ordres == [] and banc.db.commits == 0
    assert lignes(clic(banc.db, bouton(rep, "Autre instance")))[0] == "**Campagne Caucase**"


@pytest.mark.parametrize("disparition", ["serveur", "instance", "jeton"])
def test_un_serveur_retire_ou_une_instance_disparue(banc, disparition):
    une_instance(banc)
    panneau, confirmation = _confirmation(banc)
    if disparition == "serveur":
        banc.db.serveurs[0].retire_le = T0
    elif disparition == "instance":
        banc.db.etats[0].instances = []
    else:
        banc.db.jetons[0].revoque_le = T0
    for custom_id in tous_les_ids(panneau)[:-1] + tous_les_ids(confirmation):
        rep = clic(banc.db, custom_id)
        assert contenu(rep) == "Instance inconnue." and libelles(rep) == ["Autre instance"], custom_id
    assert banc.db.ordres == []


def test_une_exception_imprevue(banc, monkeypatch, caplog):
    une_instance(banc)
    panneau = commande(banc.db)

    async def casse(*a, **k):
        raise RuntimeError("base cassée " + JETON_INTERACTION)

    monkeypatch.setattr(agent_ordres, "poser", casse)
    rep = forme(asyncio.run(missions.clic(banc.db, corps_clic(bouton(panneau, "Pause")))))
    assert rep == {"type": 4, "data": {"flags": 64, "content": FR["dcs_erreur"], "components": [],
                                       "allowed_mentions": {"parse": []}}}
    assert banc.db.rollbacks == 1 and banc.db.ordres == [] and banc.suivis == []
    monkeypatch.setattr(missions, "_lire", casse)
    assert contenu(commande(banc.db, "en-US")) == EN["dcs_erreur"]
    assert "base cassée" in logs_app(caplog) and JETON_INTERACTION not in logs_app(caplog)


def test_le_jeton_d_interaction_n_est_ni_au_journal_ni_en_base(banc, caplog):
    caplog.set_level(logging.DEBUG)
    une_instance(banc)
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    vue = clic(banc.db, bouton(commande(banc.db), "Pause"))
    assert banc.suivis[0][1] == JETON_INTERACTION
    for objet in banc.db.ordres + banc.db.journal:
        assert JETON_INTERACTION not in repr(vars(objet))
    assert JETON_INTERACTION not in logs_app(caplog) and JETON_INTERACTION not in json.dumps(vue)


# --- 5 · le suivi ---------------------------------------------------------------------------------------------------------------


@pytest.fixture
def suivi(monkeypatch, banc):
    """Le suivi sans attente réelle : l'attente avance l'horloge et joue l'étape suivante ; les `PATCH` s'enregistrent.
    `reponses` : ce que Discord répond, dans l'ordre (une exception se lève) ; épuisée, 200. `trace` : les écritures,
    l'attente entre deux essais (que rien ne réveille) et l'attente d'un résultat, dans l'ordre."""
    Session.ouvertes = 0
    appels, attentes, etapes, reponses, trace = [], [], [], [], []

    async def faux_bot(methode, chemin, *, json_body=None):
        forme_composants(json_body["components"])
        assert json_body["allowed_mentions"] == {"parse": []} and len(json_body["content"]) <= 2000
        appels.append((methode, chemin, json_body))
        reponse = reponses.pop(0) if reponses else SimpleNamespace(status_code=200, text="")
        trace.append("écrire")
        if isinstance(reponse, Exception):
            raise reponse
        return reponse

    async def faux_attendre(secondes, depuis=None):
        assert Session.ouvertes == 0            # aucune connexion tenue pendant l'attente
        assert secondes <= 10
        attentes.append(secondes)
        trace.append(("résultat", secondes))
        banc.horloge["t"] += timedelta(seconds=max(secondes, 0))
        if etapes:
            etapes.pop(0)()
        return False

    async def faux_dormir(secondes):
        assert Session.ouvertes == 0
        trace.append(("essai", secondes))
        banc.horloge["t"] += timedelta(seconds=secondes)

    monkeypatch.setattr(discord_rsvp, "_bot_request", faux_bot)
    monkeypatch.setattr(agent_ordres, "attendre_rendu", faux_attendre)
    monkeypatch.setattr(missions, "asyncio", SimpleNamespace(sleep=faux_dormir, current_task=asyncio.current_task))
    monkeypatch.setattr(missions, "AsyncSessionLocal", lambda: Session(banc.db))
    return SimpleNamespace(
        appels=appels, attentes=attentes, etapes=etapes, reponses=reponses, trace=trace, banc=banc)


def lancer(banc, preavis="1 min"):
    """Une relance posée depuis Discord ; rend l'ordre et les arguments du suivi que le clic a lancé."""
    une_instance(banc)
    _, confirmation = _confirmation(banc)
    clic(banc.db, bouton(confirmation, preavis))
    return banc.db.ordres[0], banc.suivis[-1]


def mettre(o, **plus):
    def etape():
        for cle, v in plus.items():
            setattr(o, cle, v)
    return etape


def test_le_suivi_modifie_a_chaque_etape_puis_au_resultat(suivi):
    o, args = lancer(suivi.banc)
    suivi.etapes[:] = [
        lambda: None,
        mettre(o, etat="remis", remis_le=T0, etape="preavis"),
        lambda: None,
        mettre(o, etape="chargement"),
        mettre(o, etat="fait", detail="mission relancée", rendu_le=T0),
    ]
    asyncio.run(SUIVRE(*args))
    assert [c[2]["content"].split("\n")[1] for c in suivi.appels] == [
        "Relancer : préavis 1 min.", "Relancer : chargement.", "Relancer : fait. Mission relancée."]
    assert [libelles({"data": c[2]}) for c in suivi.appels] == [
        ["Annuler l'ordre", "Actualiser"], ["Actualiser"], ["Retour au panneau"]]
    assert {(c[0], c[1]) for c in suivi.appels} == {
        ("PATCH", f"/webhooks/{CLIENT_ID}/{JETON_INTERACTION}/messages/@original")}
    assert set(suivi.attentes) == {10} and missions._SUIVIS == {}


@pytest.mark.parametrize("plus, verdict", [
    ({"etat": "fait", "detail": "mission relancée"}, "Relancer : fait. Mission relancée."),
    ({"etat": "refuse", "detail": "la mission a changé"}, "Relancer : refusé. La mission a changé."),
    ({"etat": "echec", "detail": "DCS n'a pas répondu"}, "Relancer : échec. DCS n'a pas répondu."),
    ({"etat": "echec", "detail": "disque_plein"}, "Relancer : échec. disque\\_plein"),
    ({"etat": "refuse", "detail": "annulé"}, "Relancer : annulé."),
])
def test_le_suivi_les_resultats(suivi, plus, verdict):
    o, args = lancer(suivi.banc)
    suivi.etapes[:] = [mettre(o, **plus)]
    asyncio.run(SUIVRE(*args))
    [(_, _, corps_)] = suivi.appels
    assert corps_["content"] == "**Campagne Caucase**\n" + verdict
    assert libelles({"data": corps_}) == ["Retour au panneau"]


def test_le_suivi_expire_a_deux_minutes(suivi):
    _, args = lancer(suivi.banc)
    asyncio.run(SUIVRE(*args))
    assert [c[2]["content"].split("\n")[1] for c in suivi.appels] == [
        "Relancer : non récupéré sous 2 min. L'agent n'a pas appelé."]
    assert suivi.banc.horloge["t"] - T0 == 2 * MIN and missions._SUIVIS == {}


def test_le_suivi_sans_reponse_compte_le_preavis(suivi):
    o, args = lancer(suivi.banc, "5 min")
    mettre(o, etat="remis", remis_le=T0, etape="preavis")()
    asyncio.run(SUIVRE(*args))
    # Sans réponse à 10 min après la remise plus le préavis : 15 min, au-delà des 14 du jeton.
    assert [c[2]["content"].split("\n")[1] for c in suivi.appels][-1] == FR["dcs_sans_resultat"].replace("{ordre}", "Relancer")
    assert libelles({"data": suivi.appels[-1][2]}) == ["Actualiser"]
    assert suivi.banc.horloge["t"] - T0 == 14 * MIN
    suivi.appels.clear()
    o.preavis_s = 0
    suivi.banc.horloge["t"] = T0      # le même clic rejoué, sans préavis : 10 min après la remise
    asyncio.run(SUIVRE(*args))
    assert suivi.appels[-1][2]["content"].split("\n")[1] == FR["dcs_sans_reponse"].replace("{ordre}", "Relancer")
    assert suivi.banc.horloge["t"] - T0 == 10 * MIN


def test_le_suivi_dit_l_annulation_demandee(suivi):
    """Une annulation posée d'ailleurs (le Centre) : le suivi la dit, puis dit l'ordre annulé."""
    o, args = lancer(suivi.banc)
    annulation = AgentOrdre(id="a-1", serveur_id=1, type="mission-annuler", etat="pose", emis_le=T0, par_nom="Kestrel",
                            source="centre", instance="DCS.server1", annule=o.id)

    def demander():
        mettre(o, etat="remis", remis_le=T0, etape="preavis")()
        suivi.banc.db.ordres.append(annulation)

    suivi.etapes[:] = [demander, mettre(o, etat="refuse", detail="annulé")]
    asyncio.run(SUIVRE(*args))
    assert [c[2]["content"].split("\n")[1] for c in suivi.appels] == [
        "Relancer : préavis 1 min. Annulation demandée.", "Relancer : annulé."]
    assert libelles({"data": suivi.appels[0][2]}) == ["Actualiser"]


def test_le_suivi_ordre_purge(suivi):
    _, args = lancer(suivi.banc)
    suivi.banc.db.ordres = []
    asyncio.run(SUIVRE(*args))
    assert suivi.appels == []


def _en_taches(monkeypatch):
    """Le vrai suivi, lancé par le clic en tâche de fond."""
    monkeypatch.setattr(missions, "suivre", SUIVRE)


def _rafraichir():
    return corps_clic(f"rra:p:1:{missions._empreinte('DCS.server1')}")


def test_un_suivi_perime_est_annule(suivi, monkeypatch):
    une_instance(suivi.banc)
    _, confirmation = _confirmation(suivi.banc)
    _en_taches(monkeypatch)
    db = suivi.banc.db

    async def scenario():
        await missions.clic(db, corps_clic(bouton(confirmation, "1 min")))
        premier = missions._SUIVIS["900"]
        await missions.clic(db, _rafraichir())            # un second clic, même message : avant même son premier pas
        second = missions._SUIVIS["900"]
        assert premier is not second and premier.cancelling()
        mettre(db.ordres[0], etat="fait", detail="mission relancée")()
        await second
        await asyncio.sleep(0)
        assert premier.cancelled()

    asyncio.run(scenario())
    assert len(suivi.appels) == 1 and missions._SUIVIS == {}


def test_deux_messages_ont_chacun_leur_suivi(suivi, monkeypatch):
    une_instance(suivi.banc)
    _, confirmation = _confirmation(suivi.banc)
    _en_taches(monkeypatch)
    db = suivi.banc.db

    async def scenario():
        await missions.clic(db, corps_clic(bouton(confirmation, "1 min")))
        await missions.clic(db, corps_clic(f"rra:p:1:{missions._empreinte('DCS.server1')}", message="901"))
        assert set(missions._SUIVIS) == {"900", "901"}
        assert not any(t.cancelling() for t in missions._SUIVIS.values())

    asyncio.run(scenario())


@pytest.mark.parametrize("ou", ["attente d'un résultat", "modification"])
def test_un_clic_arrete_le_suivi_la_ou_il_attend(suivi, monkeypatch, caplog, ou):
    """Au milieu de sa modification (`_bot_request` qui attend une limite de débit) comme dans son attente : un clic
    l'annule, rien ne s'écrit ensuite, rien ne se journalise, la mémoire se vide."""
    caplog.set_level(logging.DEBUG)
    une_instance(suivi.banc)
    _, confirmation = _confirmation(suivi.banc)
    _en_taches(monkeypatch)
    db, ecrits = suivi.banc.db, []

    async def scenario():
        entree, liberer = asyncio.Event(), asyncio.Event()

        async def bloque():
            entree.set()
            await liberer.wait()

        async def bot_lent(methode, chemin, *, json_body=None):
            if ou == "modification":
                await bloque()
            ecrits.append(json_body["content"])
            return SimpleNamespace(status_code=200, text="")

        async def attente_longue(secondes, depuis=None):
            await bloque()

        monkeypatch.setattr(discord_rsvp, "_bot_request", bot_lent)
        if ou != "modification":
            monkeypatch.setattr(agent_ordres, "attendre_rendu", attente_longue)
        await missions.clic(db, corps_clic(bouton(confirmation, "1 min")))
        tache = missions._SUIVIS["900"]
        if ou == "modification":
            mettre(db.ordres[0], etat="remis", remis_le=T0, etape="chargement")()
        await asyncio.wait_for(entree.wait(), 5)
        mettre(db.ordres[0], etat="fait", detail="mission relancée")()
        caplog.clear()
        await missions.clic(db, _rafraichir())            # l'ordre est fini : aucun suivi neuf
        liberer.set()
        for _ in range(5):
            await asyncio.sleep(0)
        assert tache.cancelled()

    asyncio.run(scenario())
    assert ecrits == [] and missions._SUIVIS == {} and logs_app(caplog) == ""


def test_un_clic_entre_la_lecture_et_l_ecriture(suivi, monkeypatch):
    une_instance(suivi.banc)
    _, confirmation = _confirmation(suivi.banc)
    _en_taches(monkeypatch)
    db = suivi.banc.db
    vrai = missions._ou_en_est

    async def puis_un_clic(*a):
        lu = await vrai(*a)
        missions._arreter_le_suivi("900")
        return lu

    monkeypatch.setattr(missions, "_ou_en_est", puis_un_clic)

    async def scenario():
        await missions.clic(db, corps_clic(bouton(confirmation, "1 min")))
        tache = missions._SUIVIS["900"]
        mettre(db.ordres[0], etat="fait")()
        await asyncio.wait([tache])

    asyncio.run(scenario())
    assert suivi.appels == [] and missions._SUIVIS == {}


# --- Une modification refusée par Discord : elle se réessaie ------------------------------------------------------------------


def _refusee(code=500):
    return SimpleNamespace(status_code=code, text="")


@pytest.mark.parametrize("reponse, attendu", [
    (_refusee(200), True), (_refusee(204), True), (_refusee(404), False), (_refusee(429), False), (None, False),
    (RuntimeError("réseau"), False),
])
def test_modifier_la_reponse_dit_si_discord_a_accepte(monkeypatch, reponse, attendu):
    async def faux_bot(methode, chemin, *, json_body=None):
        if isinstance(reponse, Exception):
            raise reponse
        return reponse

    monkeypatch.setattr(discord_rsvp, "_bot_request", faux_bot)
    assert asyncio.run(agent_discord._modifier_la_reponse(JETON_INTERACTION, "x", True)) is attendu


def test_un_echec_puis_un_succes_a_l_etape_puis_au_resultat(suivi):
    o, args = lancer(suivi.banc)
    suivi.etapes[:] = [mettre(o, etat="remis", remis_le=T0, etape="preavis"), lambda: None,
                       mettre(o, etat="fait", detail="mission relancée")]
    suivi.reponses[:] = [_refusee(), _refusee(200), _refusee(), _refusee(200)]
    asyncio.run(SUIVRE(*args))
    etape, resultat = "Relancer : préavis 1 min.", "Relancer : fait. Mission relancée."
    assert [c[2]["content"].split("\n")[1] for c in suivi.appels] == [etape, etape, resultat, resultat]
    # Après un échec : 2 s que rien n'abrège, puis le reste du tour.
    assert suivi.trace == [
        ("résultat", 10), "écrire", ("essai", 2), ("résultat", 8), "écrire", ("résultat", 10),
        "écrire", ("essai", 2), ("résultat", 8), "écrire"]
    assert (missions.SUIVI_ESSAIS, missions.SUIVI_ENTRE_ESSAIS) == (3, 2)


@pytest.mark.parametrize("echec", [_refusee(), None, RuntimeError("réseau")])
def test_trois_echecs_de_suite_le_suivi_s_arrete(suivi, caplog, echec):
    o, args = lancer(suivi.banc)
    mettre(o, etat="fait", detail="mission relancée")()
    suivi.reponses[:] = [echec] * 5
    asyncio.run(SUIVRE(*args))
    assert len(suivi.appels) == 3 and suivi.trace.count(("essai", 2)) == 2
    assert "suivi abandonné, message non modifié (essais : 3)." in logs_app(caplog)
    assert JETON_INTERACTION not in logs_app(caplog)


def test_les_echecs_se_comptent_de_suite(suivi):
    o, args = lancer(suivi.banc)
    suivi.etapes[:] = [mettre(o, etat="remis", remis_le=T0, etape="preavis"), lambda: None, lambda: None,
                       mettre(o, etat="fait")]
    suivi.reponses[:] = [_refusee(), _refusee(), _refusee(200), _refusee(), _refusee(), _refusee(200)]
    asyncio.run(SUIVRE(*args))
    assert len(suivi.appels) == 6 and suivi.appels[-1][2]["content"].endswith("Relancer : fait.")


def test_apres_14_minutes_un_seul_essai(suivi, caplog):
    o, args = lancer(suivi.banc, "5 min")
    mettre(o, etat="remis", remis_le=T0, etape="preavis")()
    suivi.reponses[:] = [_refusee(200), _refusee(), _refusee()]

    def au_bout():
        suivi.banc.horloge["t"] = T0 + 14 * MIN

    suivi.etapes[:] = [au_bout]
    asyncio.run(SUIVRE(*args))
    assert [c[2]["content"].split("\n")[1] for c in suivi.appels] == [
        "Relancer : préavis 5 min.", FR["dcs_sans_resultat"].replace("{ordre}", "Relancer")]
    assert ("essai", 2) not in suivi.trace and "(essais : 1)." in logs_app(caplog)


def test_le_suivi_apres_un_refus_ne_le_retire_qu_a_l_etape_neuve(suivi):
    o, _ = lancer(suivi.banc)
    clic(suivi.banc.db, f"rra:gpa:1:{missions._empreinte('DCS.server1')}:{missions._empreinte(MISSION)}:")
    args = suivi.banc.suivis[-1]
    suivi.etapes[:] = [lambda: None, mettre(o, etat="remis", remis_le=T0, etape="chargement"),
                       mettre(o, etat="fait")]
    asyncio.run(SUIVRE(*args))
    assert [c[2]["content"].split("\n")[1] for c in suivi.appels] == ["Relancer : chargement.", "Relancer : fait."]


def test_le_suivi_nomme_le_serveur_et_survit_a_son_retrait(suivi):
    serveur(suivi.banc.db, 1, [inst()], nom="Alpha")
    serveur(suivi.banc.db, 2, [], nom="Bravo")
    clic(suivi.banc.db, bouton(commande(suivi.banc.db), "Pause"))
    o = suivi.banc.db.ordres[0]
    suivi.etapes[:] = [mettre(o, etat="remis", remis_le=T0),
                       lambda: (setattr(suivi.banc.db.serveurs[0], "retire_le", T0), mettre(o, etat="refuse",
                                                                                            detail="Serveur retiré.")())]
    asyncio.run(SUIVRE(*suivi.banc.suivis[-1]))
    assert [c[2]["content"] for c in suivi.appels] == [
        "**Campagne Caucase** · Alpha\nPause : en cours.", "**Campagne Caucase**\nPause : refusé. Serveur retiré."]


def test_le_suivi_ne_leve_jamais(suivi, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    _, args = lancer(suivi.banc)

    async def casse(*a):
        raise RuntimeError("boum " + JETON_INTERACTION)

    monkeypatch.setattr(missions, "_ou_en_est", casse)
    asyncio.run(SUIVRE(*args))
    assert "suivi interrompu (RuntimeError)" in logs_app(caplog) and JETON_INTERACTION not in logs_app(caplog)
    assert missions._SUIVIS == {}


def test_le_suivi_est_une_tache_gardee(banc, monkeypatch):
    from app import taches

    une_instance(banc)
    panneau = commande(banc.db)
    vus = []

    async def lent(*args):
        vus.append(len(taches._TACHES))

    monkeypatch.setattr(missions, "suivre", lent)

    async def scenario():
        await missions.clic(banc.db, corps_clic(bouton(panneau, "Pause")))
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert vus == [1]


def test_une_etape_de_l_agent_reveille_le_suivi(banc):
    """`rendre_un_ordre` signale après le commit d'une étape."""
    jeton = donner_un_jeton(banc.db)
    banc.db.ordres.append(AgentOrdre(id="o-1", serveur_id=1, type="mission-relancer", etat="remis", emis_le=T0,
                                     remis_le=T0, par_nom="Kestrel", source="discord"))
    signaux = []
    vrai = agent_ordres.signaler_rendu

    async def _db():
        return banc.db

    app.dependency_overrides[get_db] = _db
    agent_ordres.signaler_rendu = lambda: signaux.append(banc.db.commits)
    try:
        client = TestClient(app, follow_redirects=False)
        entetes = {"Authorization": f"Bearer {jeton}"}
        r = client.post("/api/agent/ordres/o-1", json={"statut": "en-cours", "detail": "préavis"}, headers=entetes)
        assert r.status_code == 200 and signaux == [1]
        r = client.post("/api/agent/ordres/inconnu", json={"statut": "en-cours"}, headers=entetes)
        assert r.status_code == 404 and signaux == [1]
    finally:
        agent_ordres.signaler_rendu = vrai
        app.dependency_overrides.clear()


# --- L'ordre des gestes : verrou, lecture, écriture, commit, signal -------------------------------------------------------------


def _espionner(banc, monkeypatch):
    """Note, dans l'ordre : le verrou, la lecture de l'état, l'ajout d'un ordre (ou l'annulation d'un ordre posé), le
    commit et les signaux."""
    notes, db = [], banc.db

    def noter(objet, nom, mot, si=lambda *a: True):
        vrai = getattr(objet, nom)

        if asyncio.iscoroutinefunction(vrai):
            async def espion(*a, **k):
                if si(*a):
                    notes.append(mot)
                return await vrai(*a, **k)
        else:
            def espion(*a, **k):
                if si(*a):
                    notes.append(mot)
                return vrai(*a, **k)
        monkeypatch.setattr(objet, nom, espion)

    noter(missions.agent_mod, "verrouiller_emission", "verrou")
    noter(missions.agent_etat, "vue", "lecture")
    noter(db, "add", "ajout", lambda objet: isinstance(objet, AgentOrdre))
    noter(agent_ordres, "annuler_le_pose", "annulation")
    noter(db, "commit", "commit")
    noter(agent_ordres, "signaler", "signal")
    noter(agent_ordres, "signaler_rendu", "signal de résultat")
    return notes


@pytest.mark.parametrize("cas, attendu", [
    ("pose", ["verrou", "lecture", "ajout", "commit", "signal", "lecture"]),
    ("annulation d'un ordre posé", ["verrou", "lecture", "annulation", "commit", "signal de résultat"]),
    ("annulation d'un ordre remis", ["verrou", "lecture", "ajout", "commit", "signal", "lecture"]),
])
def test_l_ordre_des_gestes(banc, monkeypatch, cas, attendu):
    une_instance(banc)
    _, confirmation = _confirmation(banc)
    if cas == "pose":
        notes = _espionner(banc, monkeypatch)
        clic(banc.db, bouton(confirmation, "1 min"))
    else:
        vue = clic(banc.db, bouton(confirmation, "1 min"))
        if cas.endswith("remis"):
            mettre(banc.db.ordres[0], etat="remis", remis_le=T0, etape="preavis")()
        notes = _espionner(banc, monkeypatch)
        clic(banc.db, bouton(vue, "Annuler l'ordre"))
    assert notes == attendu


# --- Après le commit, l'ordre est parti : plus d'« erreur » --------------------------------------------------------------------


@pytest.mark.parametrize("cas, etat, ligne", [
    ("Pause", "en-cours", "Pause : en attente de l'agent."),
    ("Reprendre", "en-pause", "Reprendre : en attente de l'agent."),
    ("Relancer", "en-cours", "Relancer : en attente de l'agent."),
    ("Arrêter", "en-cours", "Arrêter : en attente de l'agent."),
    ("Charger", "en-cours", "Charger « Kobuleti CAS » : en attente de l'agent."),
    ("annuler un ordre posé", "en-cours", "Relancer : annulé."),
    ("annuler un ordre remis", "en-cours", "Annulation demandée."),
])
def test_une_relecture_en_echec_apres_le_commit(banc, monkeypatch, caplog, cas, etat, ligne):
    une_instance(banc, etat)
    if cas.startswith("annuler"):
        _, confirmation = _confirmation(banc)
        vue = clic(banc.db, bouton(confirmation, "1 min"))
        if cas.endswith("remis"):
            mettre(banc.db.ordres[0], etat="remis", remis_le=T0, etape="preavis")()
        dernier = bouton(vue, "Annuler l'ordre")
    elif cas in ("Pause", "Reprendre"):
        dernier = bouton(commande(banc.db), cas)
    else:
        _, confirmation = _confirmation(banc, cas)
        dernier = bouton(confirmation, "1 min")
    banc.suivis.clear()
    commits, rollbacks = banc.db.commits, banc.db.rollbacks
    vrai_lire = missions._lire

    async def lire_puis_casser(db):
        if banc.db.commits > commits:
            raise RuntimeError("base partie " + JETON_INTERACTION)
        return await vrai_lire(db)

    monkeypatch.setattr(missions, "_lire", lire_puis_casser)
    rep = clic(banc.db, dernier)
    assert contenu(rep).split("\n")[-1] == ligne and banc.db.commits == commits + 1
    assert FR["dcs_erreur"] not in contenu(rep)
    assert JETON_INTERACTION not in logs_app(caplog)
    if cas == "annuler un ordre posé":      # rien ne se relit après ce commit-là
        assert libelles(rep) == ["Retour au panneau"] and banc.db.rollbacks == rollbacks
        return
    assert contenu(rep) == ligne and libelles(rep) == ["Actualiser"] and banc.db.rollbacks == rollbacks + 1
    assert "base partie" in logs_app(caplog)
    assert [s[0] for s in banc.suivis] == [banc.db.ordres[0].id]      # l'ordre actif est suivi
    monkeypatch.setattr(missions, "_lire", vrai_lire)
    assert lignes(clic(banc.db, bouton(rep, "Actualiser")))[0] == "**Campagne Caucase**"


# --- Le nom de l'instance dans la confirmation --------------------------------------------------------------------------------


@pytest.mark.parametrize("nom", ["# Alpha", "- x"])
def test_le_nom_de_l_instance_est_en_gras_dans_la_confirmation(banc, nom):
    serveur(banc.db, 1, [inst(nom=nom)], nom="Un")
    _, confirmation = _confirmation(banc)
    assert lignes(confirmation)[1].startswith(f"**{agent_discord._echappe(nom)}**. ")
    serveur(banc.db, 2, [], nom="Bravo")
    _, confirmation = _confirmation(banc)
    assert lignes(confirmation)[1].startswith(f"**{agent_discord._echappe(nom)}** · Un. ")


def test_pause_faite_reprendre_se_pose_aussitot_depuis_discord(banc):
    """Lot « La pause automatique » : le panneau montre l'effet d'un ordre fait, et le geste suivant se pose sur lui."""
    une_instance(banc)
    banc.db.profils[int(MEMBRE_ID)] = SimpleNamespace()
    vue = clic(banc.db, bouton(commande(banc.db), "Pause"))
    banc.db.ordres[0].etat, banc.db.ordres[0].rendu_le = "fait", T0
    panneau = clic(banc.db, bouton(vue, "Actualiser"))
    assert any(l.startswith("En pause") for l in lignes(panneau))
    clic(banc.db, bouton(panneau, "Reprendre"))
    assert [(o.type, o.etat) for o in banc.db.ordres] == [("mission-pause", "fait"), ("mission-reprendre", "pose")]


def test_apres_charger_le_menu_propose_l_ancienne_et_plus_la_neuve(banc):
    """Lot « La pause automatique » : la liste reçue dit encore l'ancienne mission en cours ; le « Charger » fait l'emporte."""
    une_instance(banc)
    [avant] = menus(commande(banc.db))
    libelles_avant = [o["label"] for o in avant["options"]]
    neuve = banc.db.missions[0].missions[1]
    assert neuve["nom"] in libelles_avant
    banc.db.ordres.append(AgentOrdre(
        id="3f1c0b1e-0000-4000-8000-000000000002", serveur_id=1, type="mission-charger", etat="fait", emis_le=T0,
        rendu_le=T0, par_id=ADMIN["id"], par_nom="Kestrel", source="centre", instance="DCS.server1",
        instance_nom="Campagne Caucase", mission=neuve["id"], mission_nom=neuve["nom"], preavis_s=0))
    [apres] = menus(commande(banc.db))
    libelles_apres = [o["label"] for o in apres["options"]]
    assert neuve["nom"] not in libelles_apres and MISSION in libelles_apres


def test_une_suppression_en_cours_se_voit_sans_annulation(banc):
    """Lot « rr-v2.0.1+47 » : une suppression occupe l'instance -- le panneau la montre, sans « Annuler l'ordre »."""
    une_instance(banc)
    banc.db.ordres.append(AgentOrdre(
        id="3f1c0b1e-0000-4000-8000-000000000047", serveur_id=1, type="mission-supprimer", etat="pose", emis_le=T0,
        par_id=ADMIN["id"], par_nom="Kestrel", source="centre", instance="DCS.server1",
        instance_nom="Campagne Caucase", mission="m-2", mission_nom="Kobuleti CAS"))
    rep = commande(banc.db)
    assert lignes(rep) == ["**Campagne Caucase**", "Suppression : en attente de l'agent."]
    assert libelles(rep) == ["Actualiser"] and menus(rep) == []
    assert lignes(commande(banc.db, locale="en-US"))[1].startswith("Deletion")
