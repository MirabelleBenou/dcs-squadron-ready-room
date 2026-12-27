"""Lot « La version de l'agent, instance par instance » -- les règles d'`agent_versions`, les trois clés de
l'état, la demande de mise à jour au Centre, la version relue au canal des ordres, les résultats d'`agent-maj`, puis
`/rr-agent version`.

Hors ligne : les règles pures se jouent sur des objets simples ; les routes sur la base en mémoire de
`test_agent_serveurs`, où l'heure du canal est celle du banc.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import test_agent_serveurs as serveurs_dcs
from test_agent_discord import corps as interaction, texte, traiter
from test_agent_serveurs import (
    CENTRE, SHA, T0, AgentJeton, AgentOrdre, AgentVersionDesignee, actifs, ajouter, bearer, etat, journal, lire_les_ordres,
)

from app import agent_etat, agent_versions, langue

banc = serveurs_dcs.banc   # la même fixture : la vraie App sur la base en mémoire

MIN = timedelta(minutes=1)
V9, V10, V11 = "RRA-V1.9.0", "RRA-V1.10.0", "RRA-V1.11.0"


# --- Les règles pures --------------------------------------------------------------------------------------------------


def jeton(**plus) -> SimpleNamespace:
    """Un jeton annoncé, piloté, en 1.10.0, sans demande ni mode imposé."""
    champs = {"annonce_le": T0, "annonce_version": V10, "annonce_etat": "disponible", "annonce_pilotage": True,
              "maintenant_le": None, "mode_impose": None}
    return SimpleNamespace(**(champs | plus))


def voulue(version: str = V11, designee_le: datetime = T0 - MIN) -> SimpleNamespace:
    return SimpleNamespace(version=version, designee_le=designee_le)


@pytest.mark.parametrize("un_jeton, designee, attendu", [
    (None, voulue(), "muet"),
    (jeton(annonce_le=None), voulue(), "muet"),
    (jeton(annonce_le=None), None, "muet"),                                    # muet avant « sans désignée »
    (jeton(), None, "sans-designee"),
    (jeton(annonce_version=V11, annonce_etat="echec"), voulue(), "a-jour"),    # à jour avant l'échec
    (jeton(annonce_etat="echec"), voulue(V9), "plus-ancienne"),                # plus ancienne avant l'échec
    (jeton(annonce_version=V9), voulue(V10), "a-lancer"),                      # 1.10 après 1.9 : en nombres
    (jeton(annonce_etat="echec"), voulue(), "echec"),
    (jeton(annonce_etat="manuelle"), voulue(), "manuelle"),
    (jeton(annonce_etat="echec", annonce_pilotage=False), voulue(), "echec"),  # l'échec avant « assistant »
    (jeton(annonce_etat="echec"), voulue(designee_le=T0 + MIN), "a-lancer"),   # annonce d'avant la désignation
    (jeton(annonce_etat="echec", maintenant_le=T0 + MIN), voulue(), "en-cours"),   # annonce d'avant la demande
    (jeton(annonce_etat="echec", maintenant_le=T0 - MIN), voulue(), "echec"),
    (jeton(annonce_pilotage=False, maintenant_le=T0), voulue(), "assistant"),  # « assistant » avant « en cours »
    (jeton(annonce_pilotage=None), voulue(), "assistant"),
    (jeton(maintenant_le=T0, mode_impose="automatique"), voulue(), "en-cours"),    # « en cours » avant « programmée »
    (jeton(mode_impose="automatique"), voulue(), "programmee"),
    (jeton(mode_impose="prevenir"), voulue(), "a-lancer"),
    (jeton(), voulue(), "a-lancer"),
])
def test_la_situation(un_jeton, designee, attendu):
    assert agent_versions.situation(un_jeton, designee) == attendu


@pytest.mark.parametrize("appel, attendu", [
    (None, None), (T0, "ecoute"), (T0 - timedelta(seconds=60), "ecoute"), (T0 - timedelta(seconds=61), "proche"),
    (T0 - timedelta(seconds=599), "proche"), (T0 - 10 * MIN, "loin"), (T0 - timedelta(days=2), "loin"),
])
def test_le_passage(appel, attendu):
    assert agent_versions.passage(appel, T0) == attendu


@pytest.mark.parametrize("code, passage, ordre, attendu", [
    ("en-cours", "loin", True, "passage"), ("en-cours", None, True, "passage"), ("programmee", "loin", False, "passage"),
    ("en-cours", "ecoute", True, "5min"), ("en-cours", "proche", True, "5min"), ("en-cours", "ecoute", False, "heure"),
    ("programmee", "ecoute", True, "heure"), ("programmee", "proche", False, "heure"),
    ("a-lancer", "ecoute", True, None), ("a-jour", "loin", False, None), ("echec", None, True, None),
])
def test_le_delai(code, passage, ordre, attendu):
    assert agent_versions.delai(code, passage, ordre) == attendu


def brute(service="1.9.0", pose="1.10.0", attend=None, **plus) -> dict:
    return {"cle": "c", "nom": "Caucase", "agent_service": service, "agent_pose": pose, "agent_attend": attend} | plus


@pytest.mark.parametrize("instance, designee, code, cible", [
    (brute(attend="mission"), V11, "mission", "1.10.0"),            # l'attente avant « à venir »
    (brute(attend="demarrage", service=None), V11, "demarrage", "1.10.0"),
    (brute(attend="echec"), V11, "echec", "1.10.0"),
    (brute(attend="mission", pose=None), None, "inconnue", None),   # sans version posée, l'attente ne dit rien
    (brute(pose=None), V11, "inconnue", None),                      # la version en service ne suffit pas
    (brute(service=None), V11, "inconnue", None),
    ({"cle": "c"}, V11, "inconnue", None),                          # les clés manquent
    (brute(pose="1.10.0", service="1.10.0"), V11, "a-venir", "1.11.0"),
    (brute(pose="1.9.0"), "RRA-V1.10.0", "a-venir", "1.10.0"),      # en nombres
    (brute(pose="1.11.0"), V11, "a-jour", None),
    (brute(pose="1.11.0"), V10, "a-jour", None),
    (brute(), None, "a-jour", None),
])
def test_une_instance(instance, designee, code, cible):
    lue = agent_versions.instance(instance, designee)
    assert (lue["code"], lue["cible"]) == (code, cible)
    assert lue["version"] == instance.get("agent_service") and lue["nom"] == instance.get("nom", "c")


def test_les_instances_dans_l_ordre_des_cles_ou_nul():
    assert agent_versions.instances([], V11) is None
    assert agent_versions.instances([{"cle": "a", "nom": "A"}], V11) is None
    brutes = [brute(cle="b", nom=None), {"cle": "A", "nom": "Ancien"}]
    assert [(i["nom"], i["code"]) for i in agent_versions.instances(brutes, V11)] == [("Ancien", "inconnue"), ("b", "a-venir")]


# --- Les trois clés de l'état -------------------------------------------------------------------------------------------


def corps(**plus) -> dict:
    return {"format": 1, "version": V10, "releve_le": "2026-12-19T12:00:00+00:00",
            "instances": [{"cle": "a", "etat": "inconnu"} | plus]}


def gardee(**plus) -> dict:
    return agent_etat.valider(corps(**plus))["instances"][0]


CLES = ("agent_service", "agent_pose", "agent_attend")


def test_sans_les_cles_rien_ne_s_ecrit():
    assert not set(CLES) & set(gardee())


def test_une_cle_presente_les_ecrit_toutes():
    assert [gardee(agent_pose="1.10.0")[c] for c in CLES] == [None, "1.10.0", None]
    lue = gardee(agent_service="1.9.0", agent_pose="1.10.0", agent_attend="mission")
    assert [lue[c] for c in CLES] == ["1.9.0", "1.10.0", "mission"]
    assert [gardee(agent_attend=None)[c] for c in CLES] == [None, None, None]


@pytest.mark.parametrize("valeur", [V9, "1.9", "1.9.0.1", "12345.0.0", "1.9.0 ", "1.9.0\n", "\u0661.\u0669.\u0660", 190, True, [], {}, ""])
def test_une_version_hors_forme_vaut_nul_sans_refus(valeur):
    lue = gardee(agent_service=valeur, agent_pose=valeur)
    assert (lue["agent_service"], lue["agent_pose"]) == (None, None)


@pytest.mark.parametrize("valeur", ["Mission", "redemarrage", "", 1, [], {}, ["mission"]])
def test_une_attente_inconnue_vaut_nul_sans_refus(valeur):
    assert gardee(agent_attend=valeur)["agent_attend"] is None


# --- Les routes ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def releases(banc, monkeypatch):
    async def lire():
        return {"disponible": True, "releases": [{"version": v, "publiee_le": None, "sha256": SHA} for v in (V11, V10, V9)]}

    monkeypatch.setattr(serveurs_dcs.agent, "lister_releases", lire)


def annoncer(banc, s, version=V10, pilotage="1", etat_="disponible", canal=True, **plus):
    r = banc.client.get("/api/agent/version", headers=bearer(s.jeton, **{
        "X-RR-Agent-Version": version, "X-RR-Agent-Mode": "prevenir", "X-RR-Agent-Pilotage": pilotage,
        "X-RR-Agent-Etat": etat_}, **plus))
    assert r.status_code == 200
    if canal:
        lire_les_ordres(banc, s.jeton, **{"X-RR-Agent-Pilotage-Serveur": pilotage})


def serveur(banc, **plus):
    s = ajouter(banc, "Alpha")
    annoncer(banc, s, **plus)
    return s


def designer(banc, version=V11, **plus):
    return banc.centre.put(CENTRE + "/version", json={"version": version} | plus)


def le_jeton(banc) -> AgentJeton:
    return actifs(banc)[1]


def ordres(banc) -> list[tuple]:
    return [(o.type, o.etat, o.source, o.par_id) for o in banc.db[AgentOrdre]]


def test_designer_maintenant_pose_la_demande_et_l_ordre(banc, releases):
    serveur(banc)
    r = designer(banc, maintenant=True)
    assert r.status_code == 200
    assert (r.json()["situation"], r.json()["delai"]) == ("en-cours", "5min")
    assert le_jeton(banc).maintenant_le == T0 and ordres(banc) == [("agent-maj", "pose", "centre", "111")]
    assert journal(banc)[-2:] == [("agent.version.designee", V11), ("agent.maj.demandee", V11)]


@pytest.mark.parametrize("annonce, version, maintenant, situation", [
    ({"pilotage": "0"}, V11, True, "assistant"),
    ({}, V9, True, "plus-ancienne"),
    ({}, V10, True, "a-jour"),
    ({}, V11, False, "a-lancer"),
    ({}, V11, None, "a-lancer"),     # la clé absente : comme avant
])
def test_designer_seulement_sans_refus(banc, releases, annonce, version, maintenant, situation):
    serveur(banc, **annonce)
    r = designer(banc, version, **({} if maintenant is None else {"maintenant": maintenant}))
    assert r.status_code == 200 and r.json()["situation"] == situation
    assert le_jeton(banc).maintenant_le is None and ordres(banc) == []
    assert [a for a, _ in journal(banc)].count("agent.maj.demandee") == 0


@pytest.mark.parametrize("valeur", [None, 1, "true", [], {}])
def test_maintenant_d_un_autre_type_422(banc, releases, valeur):
    serveur(banc)
    commits = banc.db.commits
    assert designer(banc, maintenant=valeur).status_code == 422
    assert banc.db.commits == commits and ordres(banc) == []


def test_l_ordre_ne_se_pose_qu_une_fois_et_l_heure_se_renouvelle(banc, releases):
    serveur(banc)
    designer(banc, maintenant=True)
    banc.horloge["t"] = T0 + MIN
    r = banc.centre.post(CENTRE + "/maintenant")
    assert r.status_code == 200 and le_jeton(banc).maintenant_le == T0 + MIN
    assert len(ordres(banc)) == 1 and [a for a, _ in journal(banc)].count("agent.maj.demandee") == 2
    # Un ordre expiré (15 min) n'occupe plus la place ; un ordre remis non plus.
    banc.horloge["t"] = T0 + 16 * MIN
    banc.centre.post(CENTRE + "/maintenant")
    assert len(ordres(banc)) == 2
    lire_les_ordres(banc, ajoute_jeton(banc))
    banc.centre.post(CENTRE + "/maintenant")
    assert [o[1] for o in ordres(banc)] == ["pose", "remis", "pose"]


def ajoute_jeton(banc) -> str:
    """Le clair du jeton du premier serveur : un jeton neuf posé sur la ligne active."""
    clair, empreinte = serveurs_dcs.agent.nouveau_jeton()
    le_jeton(banc).empreinte = empreinte
    return clair


def test_pas_d_ordre_pour_un_agent_qui_n_a_jamais_appele_le_canal(banc, releases):
    serveur(banc, canal=False)
    r = designer(banc, maintenant=True)
    assert r.status_code == 200 and (r.json()["situation"], r.json()["delai"]) == ("en-cours", "passage")
    assert ordres(banc) == [] and le_jeton(banc).maintenant_le == T0
    assert journal(banc)[-1] == ("agent.maj.demandee", V11)


def test_le_delai_sans_ordre_actif_est_dans_l_heure(banc, releases):
    serveur(banc)
    designer(banc, maintenant=True)
    banc.db[AgentOrdre][0].etat = "echec"
    assert etat(banc)["serveurs"][0]["maj"]["delai"] == "heure"
    banc.horloge["t"] = T0 + 11 * MIN
    assert etat(banc)["serveurs"][0]["maj"]["delai"] == "passage"
    assert etat(banc)["serveurs"][0]["passage"] == "loin"


def envoyer_l_etat(banc, s, *instances):
    r = banc.client.post("/api/agent/etat", headers=bearer(s.jeton), json={
        "format": 1, "version": V10, "releve_le": "2026-12-19T12:00:00+00:00", "instances": list(instances)})
    assert r.status_code == 200, r.text


def test_les_instances_et_l_heure_d_un_etat_perime(banc, releases):
    s = serveur(banc)
    designer(banc)
    envoyer_l_etat(banc, s, {"cle": "a", "nom": "Caucase", "etat": "inconnu"})
    lu = etat(banc)
    assert lu["serveurs"][0]["maj"]["instances"] is None and lu["serveurs"][0]["maj"]["instances_vu_le"] is None
    envoyer_l_etat(banc, s, {"cle": "a", "nom": "Caucase", "etat": "inconnu", "agent_service": "1.9.0",
                             "agent_pose": "1.10.0", "agent_attend": "mission"})
    lu = etat(banc)
    assert lu["serveurs"][0]["maj"]["instances"] == [
        {"nom": "Caucase", "version": "1.9.0", "code": "mission", "cible": "1.10.0"}]
    # La vue `etat` ne porte pas les trois clés.
    assert not set(CLES) & set(lu["etat"]["serveurs"][0]["instances"][0])
    banc.horloge["t"] = T0 + 10 * MIN
    assert etat(banc)["serveurs"][0]["maj"]["instances_vu_le"] == T0.isoformat()


# --- La version relue au canal ---------------------------------------------------------------------------------------------


def relire(banc, s, version):
    r = lire_les_ordres(banc, s.jeton, **({} if version is None else {"X-RR-Agent-Version": version}))
    assert r.status_code in (200, 204)


def vue(banc) -> tuple:
    j = le_jeton(banc)
    return (j.annonce_version, j.annonce_etat, j.annonce_detail, j.maintenant_le, j.annonce_le)


def test_une_version_neuve_au_canal_remplace_l_annoncee(banc, releases):
    s = serveur(banc)
    designer(banc)
    le_jeton(banc).maintenant_le = T0
    annonce_le = le_jeton(banc).annonce_le
    relire(banc, s, V9)
    assert vue(banc) == (V9, "disponible", None, T0, annonce_le)
    le_jeton(banc).annonce_detail = "un détail"
    relire(banc, s, V11)                                       # la désignée
    assert vue(banc) == (V11, "a-jour", None, None, annonce_le)


@pytest.mark.parametrize("version", [None, "1.11.0", "RRA-V1.11", "rra-v1.11.0", ""])
def test_une_version_hors_forme_au_canal_ne_change_rien(banc, releases, version):
    s = serveur(banc)
    designer(banc)
    avant = vue(banc)
    relire(banc, s, version)
    assert vue(banc) == avant


def test_rien_ne_s_ecrit_quand_rien_ne_change(banc, releases):
    s = serveur(banc)
    designer(banc, V10)
    le_jeton(banc).maintenant_le = T0
    avant = vue(banc)
    banc.db.gestes.clear()
    relire(banc, s, V10)                                       # la même, pourtant désignée
    assert vue(banc) == avant
    assert "lit:agent_version_designee" not in banc.db.gestes   # la désignée n'est même pas lue


def test_un_jeton_jamais_annonce_ne_prend_pas_la_version_du_canal(banc, releases):
    s = ajouter(banc, "Alpha")
    relire(banc, s, V11)
    assert le_jeton(banc).annonce_version is None and le_jeton(banc).annonce_le is None


# --- Le résultat d'un ordre `agent-maj` -----------------------------------------------------------------------------------


def ordre_remis(banc, s, type_="agent-maj") -> str:
    assert banc.centre.post(CENTRE + "/ordres", json={"type": type_}).status_code == 201
    r = lire_les_ordres(banc, s.jeton)
    return r.json()["ordres"][-1]["id"]


def rendre(banc, s, ident, statut="fait", detail=None):
    r = banc.client.post(f"/api/agent/ordres/{ident}", headers=bearer(s.jeton),
                         json={"statut": statut, "detail": detail})
    assert r.status_code == 200, r.text


def dater_la_designation(banc, quand):
    """La désignation s'écrit à l'heure de la machine : le test la ramène à l'heure du banc."""
    banc.db[AgentVersionDesignee][0].designee_le = quand


@pytest.mark.parametrize("detail, version, situation", [
    ("a-jour", V10, "en-cours"), ("disponible", V10, "en-cours"), ("installee", V11, "a-jour"),
    ("manuelle", V10, "manuelle"), ("echec", V10, "echec"),
])
def test_les_cinq_resultats_d_agent_maj(banc, releases, detail, version, situation):
    s = serveur(banc, etat_="echec", **{"X-RR-Agent-Detail": "ancien"})
    designer(banc)
    dater_la_designation(banc, T0 - MIN)
    le_jeton(banc).annonce_le, le_jeton(banc).maintenant_le = T0 - 2 * MIN, T0      # annonce antérieure à la demande
    ident = ordre_remis(banc, s)
    banc.horloge["t"] = T0 + MIN
    rendre(banc, s, ident, detail=detail)
    j = le_jeton(banc)
    assert (j.annonce_etat, j.annonce_version, j.annonce_le) == (detail, version, T0 + MIN)
    assert j.annonce_detail == ("ancien" if detail == "echec" else None)    # il part quand l'état change
    assert j.maintenant_le == (None if detail == "installee" else T0)
    assert etat(banc)["serveurs"][0]["maj"]["situation"] == situation


def test_installee_d_un_ordre_remis_avant_la_designation_ne_note_rien(banc, releases):
    s = serveur(banc, version=V9)
    designer(banc, V10, maintenant=True)
    ident = lire_les_ordres(banc, s.jeton).json()["ordres"][-1]["id"]
    banc.horloge["t"] = T0 + MIN
    designer(banc, V11, maintenant=True)
    dater_la_designation(banc, T0 + MIN)
    avant = vue(banc)
    rendre(banc, s, ident, detail="installee")
    assert vue(banc) == avant and le_jeton(banc).maintenant_le == T0 + MIN


@pytest.mark.parametrize("type_, statut, detail", [
    ("agent-maj", "fait", "autre chose"), ("agent-maj", "fait", None), ("agent-maj", "echec", "installee"),
    ("agent-maj", "refuse", "installee"), ("rrlog", "fait", "installee"), ("agent-version", "fait", "installee"),
])
def test_un_autre_resultat_ne_change_rien(banc, releases, type_, statut, detail):
    s = serveur(banc)
    designer(banc)
    le_jeton(banc).maintenant_le = T0
    avant = vue(banc)
    rendre(banc, s, ordre_remis(banc, s, type_), statut=statut, detail=detail)
    assert vue(banc) == avant


def test_un_resultat_d_un_jeton_jamais_annonce_ne_change_rien(banc, releases):
    s = ajouter(banc, "Alpha")
    lire_les_ordres(banc, s.jeton)
    rendre(banc, s, ordre_remis(banc, s), detail="installee")
    assert le_jeton(banc).annonce_etat is None


# --- `/rr-agent version` --------------------------------------------------------------------------------------------------


FR, EN = langue.TEXTES["fr"], langue.TEXTES["en"]


def demander_version(banc, serveur_=None, *, locale="fr", permissions="8"):
    b = interaction("version", permissions=permissions, locale=locale)
    if serveur_ is not None:
        b["data"]["options"][0]["options"] = [{"name": "serveur", "type": 3, "value": serveur_}]
    return traiter(banc.db, b)


def heure(quand: datetime) -> str:
    return f"<t:{int(quand.timestamp())}:f>"


def instance_etat(cle, service="1.9.0", pose="1.10.0", attend=None, **plus) -> dict:
    return {"cle": cle, "nom": cle, "etat": "inconnu", "agent_service": service, "agent_pose": pose,
            "agent_attend": attend} | plus


def rien_ne_s_ecrit(banc, avant):
    assert (banc.db.commits, len(journal(banc)), len(banc.db[AgentOrdre])) == avant
    assert "verrou" not in banc.db.gestes and "commit" not in banc.db.gestes


def test_version_a_un_serveur(banc, releases):
    s = serveur(banc)
    designer(banc, V10)
    envoyer_l_etat(banc, s, instance_etat("Syrie", attend="mission"), instance_etat("Caucase", "1.10.0"),
                   instance_etat("Essais", None, "1.10.0", "demarrage"))
    avant = (banc.db.commits, len(journal(banc)), len(banc.db[AgentOrdre]))
    banc.db.gestes.clear()
    rep = demander_version(banc)
    assert texte(rep) == "\n".join([
        "Sur le serveur : RRA-V1.10.0 · à jour avec la version désignée",
        "- **Caucase** : 1.10.0 · à jour",
        "- **Essais** : — · 1.10.0 au démarrage de DCS",
        "- **Syrie** : 1.9.0 · 1.10.0 à la prochaine mission",
        "Agent à l'écoute",
    ])
    assert rep["data"]["allowed_mentions"] == {"parse": []}
    rien_ne_s_ecrit(banc, avant)


@pytest.mark.parametrize("apres, passage", [(T0 + 2 * MIN, "Agent's next run within 5 min"), (T0 + 10 * MIN, None)])
def test_version_le_passage_et_l_etat_ancien(banc, releases, apres, passage):
    s = serveur(banc)
    envoyer_l_etat(banc, s, instance_etat("Caucase"))
    banc.horloge["t"] = apres
    lignes = texte(demander_version(banc, locale="en-US")).split("\n")
    assert lignes[0] == "On the server: RRA-V1.10.0 · no designated version"
    assert lignes[-1] == (passage or f"Agent's last run: {heure(T0)}")
    assert (f"Last status received: {heure(T0)}" in lignes) is (passage is None)


def test_version_requis_et_jamais(banc, releases):
    s = serveur(banc, canal=False)
    designer(banc, V11)
    assert texte(demander_version(banc)).split("\n") == [
        "Sur le serveur : RRA-V1.10.0 · RRA-V1.11.0 disponible, à lancer depuis la Ready Room",
        FR["dcs_v_requis"], "Agent jamais à l'écoute"]
    s.jeton = ajoute_jeton(banc)
    le_jeton(banc).annonce_le = None
    assert texte(demander_version(banc)).startswith("Sur le serveur : — · jamais annoncé\n")


@pytest.mark.parametrize("champs, delai_passage, attendu", [
    ({"maintenant_le": T0}, True, "RRA-V1.11.0 demandée, installée d'ici une heure"),
    ({"mode_impose": "automatique"}, True, "RRA-V1.11.0 programmée, installée d'ici une heure"),
    ({"mode_impose": "automatique"}, False, "RRA-V1.11.0 programmée, installée au prochain passage de l'agent"),
    ({"annonce_pilotage": False}, True, "RRA-V1.11.0 à installer dans l'assistant, sur le serveur"),
    ({"annonce_etat": "manuelle"}, True, "RRA-V1.11.0 à installer dans l'assistant, sur le serveur"),
    ({"annonce_etat": "manuelle", "annonce_detail": "à la *main*"}, True,
     "RRA-V1.11.0 à installer dans l'assistant, sur le serveur : à la \\*main\\*"),
    ({"annonce_etat": "echec"}, True, "échec de la mise à jour"),
    ({"annonce_etat": "echec", "annonce_detail": "disque plein"}, True, "échec de la mise à jour : disque plein"),
    ({"annonce_version": "RRA-V2.0.0"}, True, "plus récente que la version désignée"),
])
def test_version_les_situations(banc, releases, champs, delai_passage, attendu):
    serveur(banc)
    designer(banc, V11)
    j = le_jeton(banc)
    # L'annonce suit la désignation, à l'heure réelle de celle-ci.
    j.annonce_le = datetime.now(timezone.utc) + timedelta(days=1)
    for cle, valeur in champs.items():
        setattr(j, cle, valeur)
    if not delai_passage:
        banc.horloge["t"] = T0 + 11 * MIN
    assert texte(demander_version(banc)).split("\n")[0].split(" · ", 1)[1] == attendu


def test_version_en_cours_dans_les_cinq_minutes(banc, releases):
    serveur(banc)
    designer(banc, V11, maintenant=True)
    assert "RRA-V1.11.0 en cours d'installation, dans les 5 minutes" in texte(demander_version(banc))


def test_version_a_deux_serveurs_et_ses_refus(banc, releases):
    a, b = ajouter(banc, "Alpha"), ajouter(banc, "Essai_B")
    annoncer(banc, a)
    annoncer(banc, b, version=V9)
    avant = (banc.db.commits, len(journal(banc)), len(banc.db[AgentOrdre]))
    banc.db.gestes.clear()
    assert texte(demander_version(banc, "essai_b")).split("\n")[:2] == [
        "**Essai\\_B**", "Sur le serveur : RRA-V1.9.0 · aucune version désignée"]
    assert texte(demander_version(banc)) == FR["dcs_serveur_a_preciser"]
    assert texte(demander_version(banc, "Zoulou")) == FR["dcs_serveur_inconnu"]
    assert texte(traiter(banc.db, interaction("version"))) == FR["dcs_refus_droit"]
    rien_ne_s_ecrit(banc, avant)


def test_version_sans_jeton(banc):
    assert texte(demander_version(banc)) == FR["dcs_statut_sans_jeton"]
    s = ajouter(banc, "Alpha")
    banc.centre.delete(CENTRE + "/jeton")
    assert texte(demander_version(banc, locale="en-US")) == EN["dcs_statut_sans_jeton"]
    assert s.id == 1


def test_version_trente_deux_instances_sans_couper_une_ligne(banc, releases):
    s = serveur(banc)
    noms = [f"{n:02d} " + "Caucase du Nord " * 6 for n in range(32)]
    envoyer_l_etat(banc, s, *[instance_etat(f"c{n:02d}", nom=nom) for n, nom in enumerate(noms)])
    message = texte(demander_version(banc))
    lignes = message.split("\n")
    montrees = [x for x in lignes if x.startswith("- **")]
    assert len(message) <= 2000 and 0 < len(montrees) < 32
    assert all(x.endswith(" · à jour") for x in montrees)
    assert lignes[-2:] == [FR["dcs_statut_reste"].replace("{n}", str(32 - len(montrees))), "Agent à l'écoute"]
    assert lignes[0].startswith("Sur le serveur : ")


# --- Les textes de Discord et du Centre --------------------------------------------------------------------------------


def test_les_textes_de_discord_sont_ceux_du_centre():
    """Chaque situation, instance et passage : la même phrase, mot pour mot, dans les deux langues."""
    js = (Path(__file__).resolve().parent.parent / "app" / "static" / "app.js").read_text(encoding="utf-8")

    def centre(cle: str) -> list[str]:
        trouvees = re.findall(r'(?m)(?:^|[\s,{])' + cle + r'\s*:\s*("(?:[^"\\]|\\.)*")', js)
        assert len(trouvees) == 2, cle
        return [json.loads(x) for x in trouvees]

    propres = {"serveur", "instance", "a_lancer", "loin", "etat_ancien"}       # sans pendant mot pour mot au Centre
    communes = {c.removeprefix("dcs_v_") for c in langue.TEXTES["fr"] if c.startswith("dcs_v_")} - propres
    du_centre = set(re.findall(r'(?m)^ +cc_av_((?:[sip]_\w+)|requis):', js)) - {"s_a_lancer", "p_loin"}
    assert communes == du_centre
    for cle in sorted(communes):
        assert [langue.TEXTES[l]["dcs_v_" + cle] for l in ("fr", "en")] == centre("cc_av_" + cle), cle
