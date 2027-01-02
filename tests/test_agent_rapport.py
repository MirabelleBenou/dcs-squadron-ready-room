"""Lot « Le diagnostic de l'agent » -- `POST /api/agent/diagnostic`, les types d'ordre que l'agent
annonce, la clé `rapports` et la lecture d'un rapport au Centre, et la cause d'un état `inconnu`.

Hors ligne : la base est la `FausseBase` de `test_agent_serveurs`, qui rejoue les instructions des routes. La contrainte
d'origine, la clé étrangère, le verrou et la migration sont ceux de PostgreSQL et ne se rejouent pas ici.
"""
from __future__ import annotations

import logging
import sys
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import test_agent_serveurs as serveurs_dcs
from test_agent_serveurs import (
    CENTRE, MEMBRE, PILOTE, T0, AgentJeton, AgentOrdre, AgentRapport, CommandJournal, ajouter, bearer, cookie_de_session,
    deux, lire_les_ordres,
)

from app import agent_etat, agent_ordres, defense
from app.db import engine, get_db
from app.main import app

banc = serveurs_dcs.banc   # la même fixture : la vraie App sur la base en mémoire

ROUTE = "/api/agent/diagnostic"
MIN = timedelta(minutes=1)
ANNONCE = {"X-RR-Agent-Ordres": "rrlog,agent-maj,agent-version,diagnostic"}


def envoyer(banc, jeton: str | None, octets: bytes = b"rapport", **en_tetes):
    entetes = bearer(jeton, **en_tetes) if jeton else en_tetes
    return banc.client.post(ROUTE, content=octets, headers=entetes)


def rapports(banc) -> list:
    return banc.centre.get(CENTRE).json()["rapports"]


def en_pilote(banc, user=PILOTE) -> None:
    banc.acteur["user"] = user
    banc.centre.headers["cookie"] = cookie_de_session(user)


# --- 1 · la réception -------------------------------------------------------------------------


def test_reception_du_texte(banc, caplog):
    jeton = ajouter(banc, "Alpha").jeton
    octets = "Rapport é\x00 ".encode() + b"\xff fin"
    with caplog.at_level(logging.DEBUG, logger="app"):
        r = envoyer(banc, jeton, octets, **{
            "X-RR-Agent-Version": "RRA-V1.10.0" + "x" * 40, "X-RR-Agent-Origine": "ordre",
            "X-RR-Agent-Ordre": "inconnu", "Content-Type": "application/octet-stream"})
    assert r.status_code == 200 and set(r.json()) == {"id"}
    [x] = banc.db[AgentRapport]
    assert (x.id, x.serveur_id, x.recu_le, x.origine, x.taille) == (r.json()["id"], 1, T0, "ordre", len(octets))
    assert x.contenu == "Rapport é \ufffd fin"                  # l'octet illisible remplacé, le `NUL` retiré
    assert x.version == ("RRA-V1.10.0" + "x" * 40)[:32]
    assert [g.action for g in banc.db[CommandJournal]] == ["agent.serveur.ajoute"]      # rien au journal du Centre
    assert "Rapport é" not in caplog.text                                                   # aucun contenu dans les logs
    # Origine absente ou inconnue : gardé sans origine ; version absente : nulle.
    for en_tetes in ({}, {"X-RR-Agent-Origine": "discord"}, {"X-RR-Agent-Origine": "ORDRE"}):
        assert envoyer(banc, jeton, b"r", **en_tetes).status_code == 200
    assert [(x.origine, x.version) for x in banc.db[AgentRapport][1:]] == [(None, None)] * 3
    assert envoyer(banc, jeton, b"r", **{"X-RR-Agent-Origine": "assistant"}).status_code == 200
    assert banc.db[AgentRapport][-1].origine == "assistant"


@pytest.mark.parametrize("octets", [b"", b"   \r\n\t ", b"\x00\x00", b" \x00 \n"], ids=["vide", "blancs", "nul", "les-deux"])
def test_reception_d_un_corps_vide(banc, octets):
    jeton = ajouter(banc, "Alpha").jeton
    r = envoyer(banc, jeton, octets)
    assert r.status_code == 422
    assert banc.db[AgentRapport] == []


def test_reception_plafond_et_jeton(banc):
    jeton = ajouter(banc, "Alpha").jeton
    assert defense.PLAFOND_DIAGNOSTIC == 262_144 == defense.plafond_du_corps(ROUTE)
    assert defense.plafond_du_corps(ROUTE + "/x") == defense.PLAFOND_DEFAUT
    assert defense.chemin_machine(ROUTE) and not defense.chemin_machine(ROUTE + "/x")
    assert envoyer(banc, jeton, b"x" * 262_144).status_code == 200
    r = envoyer(banc, jeton, b"x" * 262_145)
    assert r.status_code == 413
    # Sans `Content-Length` (par morceaux) : les octets se comptent à la lecture.
    r = banc.client.post(ROUTE, content=iter([b"x" * 200_000, b"x" * 62_145]), headers=bearer(jeton))
    assert r.status_code == 413
    assert [x.taille for x in banc.db[AgentRapport]] == [262_144]
    for faux in (None, "rra_inconnu"):
        r = envoyer(banc, faux)
        assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}
    # Le jeton d'abord : un corps vide sous un mauvais jeton reste un 401.
    assert envoyer(banc, "rra_inconnu", b"").status_code == 401
    assert len(banc.db[AgentRapport]) == 1


def test_reception_jeton_revoque_pendant_la_lecture(banc):
    jeton = ajouter(banc, "Alpha").jeton
    assert envoyer(banc, jeton).status_code == 200

    def revoquer():
        banc.db.lignes[AgentJeton][0].revoque_le = T0

    banc.db.sur_rollback = revoquer        # révoqué entre le contrôle du jeton et l'écriture
    r = envoyer(banc, jeton)
    assert r.status_code == 401 and r.json() == {"detail": "Jeton refusé."}
    assert len(banc.db[AgentRapport]) == 1
    assert envoyer(banc, jeton).status_code == 401


# --- 2 · la purge, le jeton, le serveur ---------------------------------------------------------


def test_purge_a_cinq_par_serveur(banc):
    a, b = deux(banc)
    assert envoyer(banc, b.jeton, b"B").status_code == 200
    ids = []
    for i in range(7):
        banc.horloge["t"] = T0 + i * MIN
        ids.append(envoyer(banc, a.jeton, f"A{i}".encode()).json()["id"])
    du_premier = [x for x in banc.db[AgentRapport] if x.serveur_id == a.id]
    assert sorted(x.contenu for x in du_premier) == ["A2", "A3", "A4", "A5", "A6"]
    assert [x.contenu for x in banc.db[AgentRapport] if x.serveur_id == b.id] == ["B"]      # l'autre serveur n'y perd rien
    liste = rapports(banc)
    assert [x["id"] for x in liste] == ids[:1:-1] + [liste[-1]["id"]]                        # du plus récent au plus ancien
    assert liste[-1]["serveur"] == {"id": b.id, "nom": "Bravo"}


def test_jeton_remplace_garde_les_rapports_serveur_retire_les_efface(banc):
    a, b = deux(banc)
    assert envoyer(banc, a.jeton).status_code == 200
    assert envoyer(banc, b.jeton).status_code == 200
    neuf = banc.centre.post(f"{CENTRE}/jeton?serveur={a.id}").json()["jeton"]
    assert envoyer(banc, a.jeton).status_code == 401
    assert [x["serveur"]["nom"] for x in rapports(banc)].count("Alpha") == 1
    assert envoyer(banc, neuf).status_code == 200
    assert banc.centre.delete(f"{CENTRE}/jeton?serveur={b.id}").status_code == 204          # révoqué : ils restent
    assert sorted(x["serveur"]["nom"] for x in rapports(banc)) == ["Alpha", "Alpha", "Bravo"]
    retire = next(x for x in banc.db[AgentRapport] if x.serveur_id == b.id).id
    assert banc.centre.delete(f"{CENTRE}/serveurs/{b.id}").status_code == 204
    assert [x.serveur_id for x in banc.db[AgentRapport]] == [a.id, a.id]
    assert [x["serveur"]["nom"] for x in rapports(banc)] == ["Alpha", "Alpha"]
    assert banc.centre.get(f"{CENTRE}/rapports/{retire}").status_code == 404


# --- 3 · les types annoncés et l'ordre ------------------------------------------------------------


def test_types_annonces_gardes_puis_perdus(banc):
    a = ajouter(banc, "Alpha")

    def vu():
        return banc.centre.get(CENTRE).json()["serveurs"][0]["diagnostic"]

    jeton = banc.db[AgentJeton][0]
    assert jeton.ordres_annonces is None and vu() is False
    # Ceux de la Ready Room seuls, dans son ordre.
    lire_les_ordres(banc, a.jeton, **{"X-RR-Agent-Ordres": "diagnostic, inconnu,agent-version ,rrlog,rrlog"})
    assert jeton.ordres_annonces == "rrlog,agent-version,diagnostic" and vu() is True
    lire_les_ordres(banc, a.jeton, **{"X-RR-Agent-Ordres": "rrlog"})
    assert jeton.ordres_annonces == "rrlog" and vu() is False
    lire_les_ordres(banc, a.jeton, **ANNONCE)
    assert vu() is True
    lire_les_ordres(banc, a.jeton)          # en-tête absent : nul
    assert jeton.ordres_annonces is None and vu() is False
    # Un jeton neuf repart à nul.
    lire_les_ordres(banc, a.jeton, **ANNONCE)
    assert banc.centre.post(CENTRE + "/jeton").status_code == 201
    assert banc.db[AgentJeton][-1].ordres_annonces is None and vu() is False


def test_ordre_diagnostic_refuse_sans_annonce(banc):
    a = ajouter(banc, "Alpha")
    refus = {"detail": "L'agent de ce serveur ne sait pas envoyer de diagnostic."}
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "diagnostic"})
    assert r.status_code == 409 and r.json() == refus
    assert banc.db[AgentOrdre] == []
    # Les trois autres ne sont jamais soumis à l'annonce.
    for type_ in ("rrlog", "agent-maj", "agent-version"):
        assert banc.centre.post(CENTRE + "/ordres", json={"type": type_}).status_code == 201
    lire_les_ordres(banc, a.jeton, **ANNONCE)
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "diagnostic"})
    assert r.status_code == 201
    assert "diagnostic" in [o["type"] for o in r.json()["ordres"]["liste"]]
    remis = lire_les_ordres(banc, a.jeton, **ANNONCE).json()["ordres"]
    assert [o["type"] for o in remis] == ["diagnostic"]
    assert banc.centre.delete(CENTRE + "/jeton").status_code == 204
    r = banc.centre.post(CENTRE + "/ordres", json={"type": "diagnostic"})
    assert r.status_code == 409 and r.json() == {"detail": "Aucun jeton actif."}
    assert agent_ordres.TYPES == (       # lot « Piloter les missions » : les six ordres de mission, après les quatre
        "rrlog", "agent-maj", "agent-version", "diagnostic", "mission-charger", "mission-relancer", "mission-pause",
        "mission-reprendre", "mission-arreter",
        "mission-supprimer",             # lot « rr-v2.0.1+47 » : la suppression occupe l'instance
        "mission-annuler",
        "pause-auto",                    # lot « La pause automatique » : le réglage
        "mission-deposer",               # lot « rr-v2.0.1+47 » : le dépôt (avant : le dernier)
        "machine-arreter", "machine-annuler")      # lot « rr-v2.0.1+48 » : la machine, en dernier


# --- 4 · ce que lit le Centre ----------------------------------------------------------------------


def test_cle_rapports_et_lecture_par_droit(banc):
    jeton = ajouter(banc, "Alpha").jeton
    banc.horloge["t"] = T0 + 62 * MIN + timedelta(seconds=40)
    texte = '<script>alert("é")</script>\n'
    ident = envoyer(banc, jeton, texte.encode(), **{
        "X-RR-Agent-Version": "RRA-V1.10.0", "X-RR-Agent-Origine": "assistant"}).json()["id"]
    attendu = [{
        "id": ident, "recu_le": (T0 + 62 * MIN + timedelta(seconds=40)).isoformat(), "origine": "assistant",
        "version": "RRA-V1.10.0", "taille": len(texte.encode()), "serveur": {"id": 1, "nom": "Alpha"}}]

    def lire():
        r = banc.centre.get(f"{CENTRE}/rapports/{ident}")
        assert r.status_code == 200
        assert r.text == texte                                              # tel quel, jamais échappé ni interprété
        assert r.headers["content-type"] == "text/plain; charset=utf-8"
        assert r.headers["content-disposition"] == 'attachment; filename="diagnostic-agent-20261219-1302.txt"'
        assert r.headers["cache-control"] == "private, no-store"
        assert r.headers["x-content-type-options"] == "nosniff"

    assert rapports(banc) == attendu
    lire()
    assert banc.centre.get(f"{CENTRE}/rapports/inconnu").status_code == 404
    vrai, requetes = banc.db.execute, []

    async def execute(instruction, parametres=None):
        requetes.append(str(instruction))
        return await vrai(instruction, parametres)

    banc.db.execute = execute
    for hors_forme in ("%00", ident + "%00", "a_b", "a.b", "x" * 65):        # inconnus, sans requête en base
        r = banc.centre.get(f"{CENTRE}/rapports/{hors_forme}")
        assert r.status_code == 404 and r.json()["detail"] == "Rapport inconnu.", hors_forme
    assert not [s for s in requetes if "agent_rapport" in s]
    banc.db.execute = vrai
    en_pilote(banc)                                                          # `agent.pilot`
    d = banc.centre.get(CENTRE).json()
    assert d["rapports"] == attendu and d["serveurs"][0]["diagnostic"] is False and "recus" not in d
    lire()
    en_pilote(banc, MEMBRE)                                                  # un pilote sans le droit
    assert banc.centre.get(CENTRE).status_code == 403
    assert banc.centre.get(f"{CENTRE}/rapports/{ident}").status_code == 403
    assert banc.centre.get(f"{CENTRE}/rapports/inconnu").status_code == 403
    assert banc.centre.get(f"{CENTRE}/rapports/%00").status_code == 403         # le droit d'abord


def test_le_moteur_tait_les_valeurs_liees():
    """Une erreur de base ne recopie pas les valeurs liées, dont le texte d'un rapport, dans les logs."""
    assert engine.sync_engine.hide_parameters is True


def test_la_liste_ne_charge_pas_le_contenu(banc):
    """La requête de la clé `rapports` ne nomme pas la colonne `contenu`."""
    jeton = ajouter(banc, "Alpha").jeton
    envoyer(banc, jeton)
    db, requetes = banc.db, []
    vrai = db.execute

    async def execute(instruction, parametres=None):
        requetes.append(str(instruction))
        return await vrai(instruction, parametres)

    async def _db():
        db.execute = execute
        return db

    app.dependency_overrides[get_db] = _db
    assert banc.centre.get(CENTRE).status_code == 200
    [sql] = [s for s in requetes if "FROM agent_rapport" in s]
    assert "contenu" not in sql


# --- 5 · la cause d'un état inconnu -----------------------------------------------------------------


def test_cause_gardee_ou_ignoree(banc):
    jeton = ajouter(banc, "Alpha").jeton

    def instance(cle, etat="inconnu", **plus):
        return {"cle": cle, "etat": etat, **plus}

    gardees = [instance(c, cause=c) for c in agent_etat.CAUSES]
    ignorees = [
        instance("z-absente"), instance("z-autre", cause="en-panne"), instance("z-nombre", cause=3),
        instance("z-liste", cause=["fige"]), instance("z-objet", cause={"fige": 1}), instance("z-nul", cause=None),
        instance("z-en-cours", "en-cours", cause="fige"), instance("z-arrete", "dcs-arrete", cause="fige"),
    ]
    r = banc.client.post("/api/agent/etat", headers=bearer(jeton), json={
        "format": 1, "releve_le": T0.isoformat(), "instances": gardees + ignorees})
    assert r.status_code == 200                                                    # jamais un refus
    vues = {i["nom"]: i["cause"] for i in banc.centre.get(CENTRE).json()["etat"]["serveurs"][0]["instances"]}
    assert vues == {**{c: c for c in agent_etat.CAUSES}, **{i["cle"]: None for i in ignorees}}
    # Une ligne écrite avant le lot n'a pas la clé : la vue la rend nulle.
    ligne = banc.db.lignes[serveurs_dcs.AgentEtat][0]
    ligne.instances = [{k: v for k, v in i.items() if k != "cause"} for i in ligne.instances]
    assert {i["cause"] for i in banc.centre.get(CENTRE).json()["etat"]["serveurs"][0]["instances"]} == {None}
