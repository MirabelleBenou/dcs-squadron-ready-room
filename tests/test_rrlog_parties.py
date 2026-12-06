"""Lot « Les parties d'un enregistrement coupé complètent la session » (`rr-v1.2.0+5`, `rr-rrlog-parties`) --
l'agent 1.1.0 coupe un enregistrement en parties (cause `vide` : le serveur est vide depuis 15 minutes réelles ;
cause `duree` : toutes les 4 heures de mission), chaque partie est un fichier envoyé seul. Une partie complète la
session, elle ne la remplace jamais : une coupe `duree` prolonge la session, une coupe `vide` en ouvre une neuve.

Hors ligne : le banc de `tests/test_rrlog_ingestion.py` (sa fausse base, la réception qui range le gzip, ses
fixtures anonymisées). `couper(lignes, t_coupe, cause)` fabrique deux parties conformes au format v5 (« Par quoi
une partie neuve commence ») d'un `.rrlog` tiré de `tests/fixtures/rrlog/rrlog_v4.rrlog.gz` : la tête de la
partie 2 -- `H`, les `C`, `M`, une `J` `reprise` par joueur présent, puis une `O` et un premier `P` par objet encore en
vie, au `t` de la coupe -- ne reprend ni `E`, ni `A`, ni `Z`.

Le monde : le journal v4 devenu v5 (un enregistrement, une partie), un équipier du Mi-24P de « Joueur 19 » (slot
`1000022_2`, de 610 s à 2500 s) en plus. La coupe : `T_COUPE` = 1500 s, un instant où sept joueurs volent, aucune arme
n'est en l'air et aucune rafale de canon n'est ouverte (un `S_EVENT_HIT` dont le tir est dans la partie précédente
reste sans lien tir-impact, une limite du lecteur par fichier ; le test 3 choisit une coupe où elle ne joue pas).

1. `test_h_et_f_v5` -- `lire` rend `enregistrement`, `partie`, `fin_raison`, `fin_cause` ; un v4 rend `None` partout
   sauf la raison `fin` s'il a un `F`.
2. `test_reception_enregistrement_partie` -- `recevoir` pose `enregistrement` et `partie` sur `agent_rrlog` ; une
   partie non entière : `None`, sans refus.
3. `test_duree_equivalence` -- les deux parties d'une coupe `duree`, lues dans l'ordre, donnent une seule session
   égale en tout à celle du fichier non coupé : vols (ids, `t_start`, `t_end`, identité, statistiques), évènements,
   kills, durée, `maxima`, `lignes_a`, équipage, pistes.
4. `test_duree_ordre_inverse` -- la partie 2 reçue d'abord reste `en_attente` ; après la partie 1, une seule session.
5. `test_vide_deux_sessions` -- une coupe `vide` donne deux sessions ; la seconde a le même titre et
   `reference_time` = `H c[8]` de la partie 2.
6. `test_orpheline_apres_attente` -- partie 2 sans partie 1 : lue seule après 6 h, en attente avant.
7. `test_precedente_refusee` -- partie 1 refusée : la partie 2 est lue aussitôt, session neuve.
8. `test_doublon_partie` -- une partie redéposée : `deja_recu`, rien de recompté.
9. `test_corrections_gardees` -- identité posée à la main, `display_name`, `wing_note` gardés après la partie 2.
10. `test_tete_ne_cree_rien` -- la partie 2 lue seule : aucun `under control`, des vies seulement pour les `O` de
    tête à joueur, aucune connexion, `fin_de_mission` sans effet.
11. `test_titre_de_la_plus_petite_partie` -- l'ordre des parties, pas celui des dépôts.
12. `test_fusion_meme_enregistrement` -- la fusion à la main de deux sessions du même enregistrement ; 409 sinon.
13. `test_sommeil_dans_une_partie` -- un `Z` dans une partie : toutes sont traitées en endormi, aucune écartée.
14. `test_rattachement_partie_pg` -- volet PostgreSQL (`RR_TEST_PG_URL`, sauté sans elle) : la base migrée à `0058`
    accepte `rattachement = 'partie'` et refuse une valeur hors liste.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app import agent
from app.debrief import engine, pistes as pistes_mod, rrlog
from app.debrief_models import DebriefEvent, DebriefFlight, DebriefSession, DebriefUpload
from app.models import AgentRrlog
from fastapi import HTTPException
from app.debrief import api as dapi
from app.debrief.schemas import FusionnerPayload
from test_rrlog_ingestion import Fabrique, _base, _octets, banc, chiffres, recevoir  # noqa: F401 -- `banc` est une fixture
from test_rrlog_sources import ADMIN, _base_lot, admin  # noqa: F401
import test_agent_reception as reception

ENR = "rr_2026-11-23_Mission_Raid"
T_COUPE = 1500.0
RACINE = Path(__file__).resolve().parent.parent


# --- Les parties fabriquées ----------------------------------------------------------------------------


def _decouper(octets: bytes) -> list[list[str]]:
    return [ligne.split("\t") for ligne in octets.decode("utf-8").rstrip("\n").split("\n")]


def _texte(lignes: list[list[str]]) -> bytes:
    return ("\n".join("\t".join(c) for c in lignes) + "\n").encode("utf-8")


def _t(c: list[str]) -> float | None:
    if c[0] in ("E", "P", "O", "D", "A", "J", "S", "Z", "F"):
        try:
            return float(c[1] if c[0] != "S" and c[0] != "Z" and c[0] != "F" else c[2])
        except (ValueError, IndexError):
            return None
    return None


def _inserer(lignes: list[list[str]], ligne: list[str]) -> None:
    """Pose `ligne` avant la première ligne datée plus tard (l'ordre du fichier suit le temps)."""
    t = float(ligne[1])
    for i, c in enumerate(lignes):
        if c[0] in ("E", "P", "O", "D", "A", "J") and float(c[1]) > t:
            lignes.insert(i, ligne)
            return
    lignes.append(ligne)


def _f(raison: str, t: float, cause: str = "") -> list[str]:
    return ["F", "2026-11-23T21:50:16Z", f"{t:.3f}", raison, "H=1", cause]


def non_coupe(avec_f: bool = True) -> list[list[str]]:
    """Le `.rrlog` v4 des fixtures, tel que l'agent 1.1.0 l'écrirait sans jamais le couper : `H` à 11 champs
    (un enregistrement, la partie 1), un équipier au Mi-24P de « Joueur 19 », et un `F` `fin`."""
    lignes = _decouper(_octets("rrlog_v4.rrlog.gz"))
    h = lignes[0][:2] + ["5", "1.1.0"] + lignes[0][4:] + [ENR, "1"]
    assert len(h) == 11
    lignes[0] = h
    equipier = ["Joueur 99", "99999999999999999999999999999999"]
    for t, action, slot in ((600.0, "connexion", ""), (610.0, "slot", "1000022_2"), (2500.0, "deconnexion", "1000022_2")):
        _inserer(lignes, ["J", f"{t:.3f}", "2026-11-23T20:30:00Z", action, "9", equipier[0], equipier[1], "2", slot])
    # Des relevés du Mi-24P de « Joueur 19 » (la fixture réduite n'a qu'un `P` par objet) : de part et d'autre de la
    # coupe -- 1450 s et 1480 s avant, 1520 s après (un seul morceau), 1600 s (150 s plus tard : un autre) --, le plus
    # haut et le plus rapide après elle (les `maxima`).
    for t, alt, vitesse in ((1400.0, 900, 40.0), (1450.0, 950, 41.0), (1480.0, 980, 42.0), (1520.0, 1100, 45.0),
                            (1600.0, 5000, 99.9)):
        _inserer(lignes, ["P", f"{t:.3f}", "16777730", str(10000 + int(t)), str(20000 + int(t)), str(alt), "90",
                          f"{vitesse}"])
    if avec_f:
        lignes.append(_f("fin", 3300.0))
    return lignes


def couper(lignes: list[list[str]], t_coupe: float, cause: str) -> tuple[list[list[str]], list[list[str]]]:
    """Deux parties, conformes au format v5, de `lignes` (un `.rrlog` v5 non coupé, avec ou sans `F`) coupé à
    `t_coupe`. La partie 1 : les lignes jusqu'à la coupe, puis `F` raison `partie` et sa cause. La partie 2 :
    `H` (`partie` 2, `c[8]` = l'heure réelle de la coupe), les `C` et `M` de départ, une `J` `reprise` par joueur
    présent, une `O` et un premier `P` par objet encore en vie (dans l'ordre où ils ont été annoncés), tous au `t` de
    la coupe ; puis la suite du fichier. Aucun `E`, `A` ni `Z` n'est repris."""
    corps = [c for c in lignes[1:] if c[0] != "F"]
    coupe = next((i for i, c in enumerate(corps) if c[0] in ("E", "P", "O", "D", "A", "J") and float(c[1]) > t_coupe),
                 len(corps))
    avant, apres = corps[:coupe], corps[coupe:]
    h = lignes[0]
    ts = f"{t_coupe:.3f}"
    partie1 = [h] + avant + [_f("partie", t_coupe, cause)]

    # L'état à la coupe.
    ordre: list[str] = []
    objets: dict[str, list[str]] = {}
    vivants: set[str] = set()
    dernier_p: dict[str, list[str]] = {}
    joueurs: dict[str, list[str]] = {}
    for c in avant:
        if c[0] == "O" and c[2] not in objets:
            objets[c[2]] = c
            ordre.append(c[2])
            vivants.add(c[2])
        elif c[0] == "D":
            vivants.discard(c[2])
        elif c[0] == "P":
            dernier_p[c[2]] = c
        elif c[0] == "J":
            if c[3] == "deconnexion":
                joueurs.pop(c[4], None)
            else:
                joueurs[c[4]] = c
    depart = datetime.fromisoformat(h[8].replace("Z", "+00:00"))
    h2 = h[:8] + [(depart + timedelta(seconds=t_coupe)).strftime("%Y-%m-%dT%H:%M:%SZ"), ENR, "2"]
    tete = [h2] + [c for c in lignes[1:] if c[0] in ("C", "M")]
    for j in joueurs.values():
        tete.append(["J", ts, "2026-11-23T20:40:00Z", "reprise"] + j[4:])
    pilote_de = {j[8]: j[5] for j in joueurs.values() if j[8] and not j[8].endswith(("_2", "_3"))}
    for oid in ordre:
        if oid not in vivants:
            continue
        o = list(objets[oid])
        o[1] = ts
        if o[4] in ("avion", "helico"):
            o[10] = pilote_de.get(o[3], "")
        tete.append(o)
        if oid in dernier_p:
            p = list(dernier_p[oid])
            p[1] = ts
            tete.append(p)
    suite = [c for c in apres if c[0] != "Z"]
    partie2 = tete + suite + [_f("fin", 3300.0)]
    return partie1, partie2


def _deux_parties(cause: str = "duree", t_coupe: float = T_COUPE) -> tuple[bytes, bytes]:
    p1, p2 = couper(non_coupe(), t_coupe, cause)
    return _texte(p1), _texte(p2)


@pytest.fixture(autouse=True)
def reveils(monkeypatch) -> list[float]:
    """Le réveil de l'attente (`agent._programmer_reveil`) ne programme rien pendant ces tests : il note le délai
    demandé."""
    demandes: list[float] = []
    monkeypatch.setattr(agent, "_programmer_reveil", demandes.append)
    return demandes


def _lire(db, stockage) -> tuple[int, int, int]:
    return asyncio.run(agent.lire_les_recus(Fabrique(db)))


def _sessions(db) -> list:
    return list(db.lignes[DebriefSession])


def _vieillir(recu: AgentRrlog, heures: float) -> None:
    recu.recu_le = datetime.now(timezone.utc) - timedelta(hours=heures)


def _etat_session(db, session_id, stockage) -> dict:
    """Tout ce qu'une session donne à lire, sans les identifiants propres à une base : vols (statistiques
    comprises), évènements, cimetière, durée, équipage, pistes, mission en jeu, horloge."""
    ch = chiffres(db, session_id)
    session = next(s for s in db.lignes[DebriefSession] if s.id == session_id)
    equipage = sorted(
        (f.object_id or "", tuple((e.siege, e.nom, e.t_debut, e.t_fin) for e in f.equipage))
        for f in db.lignes[DebriefFlight] if f.session_id == session_id
    )
    fichier = pistes_mod.lire_fichier(stockage / str(session_id) / "pistes.json.gz")
    # Les objets se comparent par `id` : l'ordre d'un fichier de pistes est celui de la première apparition d'un
    # objet, et la fixture réduite donne à des aéronefs un premier `P` bien après leur `O` (le `P` de 16777732 est
    # à 1993 s, son `O` à 131 s) -- une coupe entre les deux les range autrement. Les points et les morceaux, eux, égalent.
    objets_pistes = sorted(fichier.objets, key=lambda o: o["id"])
    resume = {k: v for k, v in (session.pistes or {}).items() if k != "octets"}
    return {
        **ch, "equipage": equipage, "pistes": objets_pistes, "resume_pistes": resume,
        "jeu": session.jeu, "horloge": session.horloge_mission_s, "titre": session.title,
        "foi": session.serveur_fait_foi,
    }


# --- Les tests -----------------------------------------------------------------------------------------


def test_h_et_f_v5(tmp_path) -> None:
    p1, p2 = couper(non_coupe(), T_COUPE, "duree")
    a, b = (tmp_path / "p1.rrlog"), (tmp_path / "p2.rrlog")
    a.write_bytes(_texte(p1))
    b.write_bytes(_texte(p2))
    u1, u2 = rrlog.lire(a), rrlog.lire(b)
    assert (u1.enregistrement, u1.partie, u1.fin_raison, u1.fin_cause) == (ENR, 1, "partie", "duree")
    assert (u2.enregistrement, u2.partie, u2.fin_raison, u2.fin_cause) == (ENR, 2, "fin", None)
    assert u1.fin_de_mission and u2.fin_de_mission
    # Une `partie` qui n'est pas un entier, ou un `enregistrement` vide : `None`, jamais un refus.
    h = list(p1[0])
    h[10] = "deux"
    h[9] = ""
    (tmp_path / "x.rrlog").write_bytes(_texte([h] + p1[1:]))
    x = rrlog.lire(tmp_path / "x.rrlog")
    assert (x.enregistrement, x.partie) == (None, None)
    # Un v4 : `None` partout, sauf la raison `fin` s'il a un `F` (5 champs, sans cause).
    lu4 = rrlog.lire(Path(__file__).resolve().parent / "fixtures" / "rrlog" / "rrlog_v4.rrlog.gz")
    assert (lu4.enregistrement, lu4.partie, lu4.fin_raison, lu4.fin_cause) == (None, None, None, None)
    avec_f = _decouper(_octets("rrlog_v4.rrlog.gz")) + [["F", "2026-11-23T21:50:16Z", "3300.000", "fin", "H=1"]]
    (tmp_path / "v4f.rrlog").write_bytes(_texte(avec_f))
    lu4f = rrlog.lire(tmp_path / "v4f.rrlog")
    assert (lu4f.enregistrement, lu4f.partie, lu4f.fin_raison, lu4f.fin_cause) == (None, None, "fin", None)
    assert lu4f.fin_de_mission is True


def test_reception_enregistrement_partie(banc) -> None:
    db = _base()
    p1, p2 = _deux_parties()
    r1, r2 = recevoir(db, banc, p1, "rr_1.rrlog"), recevoir(db, banc, p2, "rr_2.rrlog")
    assert (r1.enregistrement, r1.partie) == (ENR, 1)
    assert (r2.enregistrement, r2.partie) == (ENR, 2)
    assert (r1.fin_raison, r1.fin_cause) == (None, None)       # écrits à la lecture, pas à la réception
    # `champs_de_la_ligne_h` : la partie est un entier ou `None`, jamais un refus.
    ligne = "\t".join(["H", "rrlog", "5", "1.1.0", "M", "T", "2026-11-23", "36000", "2026-11-23T19:32:13Z", "enr", "x"])
    assert agent.champs_de_la_ligne_h(ligne.encode())["partie"] is None
    assert agent.champs_de_la_ligne_h(ligne.encode())["enregistrement"] == "enr"
    v4 = "\t".join(["H", "rrlog", "4", "0.2.0", "M", "T", "2026-11-23", "36000", "2026-11-23T19:32:13Z"])
    assert (agent.champs_de_la_ligne_h(v4.encode())["enregistrement"], agent.champs_de_la_ligne_h(v4.encode())["partie"]) == (None, None)
    # Lue : la façon dont la partie se ferme s'écrit au registre.
    assert _lire(db, banc) == (2, 0, 0)
    assert (r1.fin_raison, r1.fin_cause) == ("partie", "duree")
    assert (r2.fin_raison, r2.fin_cause) == ("fin", None)


def test_duree_equivalence(banc) -> None:
    seul = _base()
    entier = recevoir(seul, banc, _texte(non_coupe()), "rr_entier.rrlog")
    assert _lire(seul, banc) == (1, 0, 0)
    attendu = _etat_session(seul, entier.session_id, banc)
    assert attendu["vols"] and attendu["evenements"] and attendu["equipage"]
    assert any(e for _, e in attendu["equipage"])          # l'équipier est bien au Mi-24P

    coupe = _base()
    p1, p2 = _deux_parties("duree")
    r1, r2 = recevoir(coupe, banc, p1, "rr_1.rrlog"), recevoir(coupe, banc, p2, "rr_2.rrlog")
    assert _lire(coupe, banc) == (2, 0, 0)
    assert r1.session_id == r2.session_id and len(_sessions(coupe)) == 1
    uploads = [u for u in coupe.lignes[DebriefUpload] if u.session_id == r1.session_id]
    assert sorted(u.rattachement for u in uploads) == ["partie", "titre"]
    obtenu = _etat_session(coupe, r1.session_id, banc)
    # Chaque point de la preuve, nommé : un écart dit lequel.
    for cle in ("vols", "evenements", "cimetiere", "duree", "equipage", "pistes", "resume_pistes", "jeu", "horloge",
                "titre", "foi"):
        assert obtenu[cle] == attendu[cle], cle
    assert obtenu == attendu
    # Les kills, les maxima (`alt_max`, `vitesse_max`) et les lignes `A` (`rrlog_vol`) sont dans les statistiques.
    vols = [f for f in coupe.lignes[DebriefFlight] if f.session_id == r1.session_id]
    assert any(f.stats["kills"] for f in vols)
    assert any(f.stats["vitesse_max"] for f in vols) and any(f.stats["rrlog_vol"] for f in vols)


def test_duree_ordre_inverse(banc) -> None:
    p1, p2 = _deux_parties("duree")
    db = _base()
    r2 = recevoir(db, banc, p2, "rr_2.rrlog")
    assert _lire(db, banc) == (0, 0, 0)
    assert r2.etat == "en_attente" and _sessions(db) == []
    r1 = recevoir(db, banc, p1, "rr_1.rrlog")
    assert _lire(db, banc) == (2, 0, 0)       # la partie 1 est lue, puis la partie 2 au repassage
    assert r1.etat == r2.etat == "ingere" and r1.session_id == r2.session_id and len(_sessions(db)) == 1
    dans_l_ordre = _base()
    a = recevoir(dans_l_ordre, banc, _texte(non_coupe()), "rr_entier.rrlog")
    _lire(dans_l_ordre, banc)
    assert _etat_session(db, r1.session_id, banc) == _etat_session(dans_l_ordre, a.session_id, banc)


def test_vide_deux_sessions(banc) -> None:
    # Une coupe `vide` : plus aucun joueur n'est connecté (après la dernière déconnexion, 3814 s).
    p1, p2 = couper(non_coupe(), 3900.0, "vide")
    db = _base()
    r1, r2 = recevoir(db, banc, _texte(p1), "rr_1.rrlog"), recevoir(db, banc, _texte(p2), "rr_2.rrlog")
    assert _lire(db, banc) == (2, 0, 0)
    assert r1.session_id != r2.session_id and len(_sessions(db)) == 2
    s1 = next(s for s in _sessions(db) if s.id == r1.session_id)
    s2 = next(s for s in _sessions(db) if s.id == r2.session_id)
    assert s1.title == s2.title
    assert s2.reference_time == rrlog.lire(banc / r2.chemin).depart_reel == datetime.fromisoformat(p2[0][8].replace("Z", "+00:00"))
    assert s1.reference_time != s2.reference_time
    # Directement : ni rattachement par contenu, ni par titre.
    assert [u.rattachement for u in db.lignes[DebriefUpload] if u.session_id == s2.id] == ["titre"]
    assert (r1.fin_cause, r2.fin_cause) == ("vide", None)


def test_orpheline_apres_attente(banc, reveils) -> None:
    _p1, p2 = _deux_parties("duree")
    db = _base()
    r2 = recevoir(db, banc, p2, "rr_2.rrlog")
    _vieillir(r2, 5.9)
    assert _lire(db, banc) == (0, 0, 0) and r2.etat == "en_attente" and _sessions(db) == []
    # Le réveil : demandé, à l'échéance de la partie (6 h après sa réception) plus une minute -- ici 0,1 h + 60 s.
    assert len(reveils) == 1 and abs(reveils[0] - (0.1 * 3600 + 60)) < 30
    _vieillir(r2, 6.1)
    assert agent.ATTENTE_PARTIE_S == 21600
    assert _lire(db, banc) == (1, 0, 0)
    assert len(reveils) == 1         # plus rien en attente : aucun réveil de plus
    assert r2.etat == "ingere" and r2.session_id is not None and len(_sessions(db)) == 1
    assert [u.rattachement for u in db.lignes[DebriefUpload]] == ["titre"]


def test_precedente_refusee(banc) -> None:
    p1, p2 = _deux_parties("duree")
    # La partie 1 porte une version que le lecteur ne connaît pas : elle est refusée.
    refusee = p1.replace(b"H\trrlog\t5\t", b"H\trrlog\t9\t", 1)
    db = _base()
    r1, r2 = recevoir(db, banc, refusee, "rr_1.rrlog"), recevoir(db, banc, p2, "rr_2.rrlog")
    assert (r1.enregistrement, r1.partie) == (ENR, 1)
    assert _lire(db, banc) == (1, 1, 0)
    assert (r1.etat, r1.raison) == ("refuse", "version")
    assert r2.etat == "ingere" and r2.session_id is not None
    assert len(_sessions(db)) == 1 and [u.rattachement for u in db.lignes[DebriefUpload]] == ["titre"]


def test_doublon_partie(banc, reception_banc) -> None:
    # Par la route de l'agent : la partie redéposée rend `deja_recu`, rien n'est recompté.
    boite = reception_banc
    jeton = reception.donner_un_jeton(boite.db)
    _p1, p2 = _deux_parties("duree")
    r = reception.envoyer(boite, gzip.compress(p2), reception.sha(p2), jeton, nom="rr_2.rrlog")
    assert (r.status_code, r.json()) == (201, {"statut": "recu"})
    assert (boite.db.recus[0].enregistrement, boite.db.recus[0].partie) == (ENR, 2)
    r = reception.envoyer(boite, gzip.compress(p2), reception.sha(p2), jeton, nom="rr_2.rrlog")
    assert (r.status_code, r.json()) == (200, {"statut": "deja_recu"})
    assert len(boite.db.recus) == 1

    # Par le moteur : une partie déjà lue qu'on relit -- la ligne `debrief_upload` existe, rien ne bouge.
    p1, p2 = _deux_parties("duree")
    db = _base()
    r1, r2 = recevoir(db, banc, p1, "rr_1.rrlog"), recevoir(db, banc, p2, "rr_2.rrlog")
    assert _lire(db, banc) == (2, 0, 0)
    comptes = [len(db.lignes[k]) for k in (DebriefUpload, DebriefFlight, DebriefEvent)]
    avant = _etat_session(db, r1.session_id, banc)
    r2.etat = "en_attente"
    assert asyncio.run(engine.ingest_rrlog(db, r2.id)) == "ingere"
    assert [len(db.lignes[k]) for k in (DebriefUpload, DebriefFlight, DebriefEvent)] == comptes
    assert r2.session_id == r1.session_id and _etat_session(db, r1.session_id, banc) == avant


# Le banc de la réception (sa fausse base, son client) sous un autre nom de fixture : `banc` est déjà pris.
reception_banc = reception.banc


def test_corrections_gardees(banc) -> None:
    db = _base()
    p1, p2 = _deux_parties("duree")
    r1 = recevoir(db, banc, p1, "rr_1.rrlog")
    assert _lire(db, banc) == (1, 0, 0)
    sid = r1.session_id
    session = next(s for s in _sessions(db) if s.id == sid)
    # Un vol de la partie 1 identifié à la main (la ligne `manuel` que la route pose), un nom, une note.
    vol = next(f for f in db.lignes[DebriefFlight] if f.session_id == sid and f.object_id == "16777730")
    vol.pilote_profile_id, vol.pilot_callsign = 7, "Deposant"
    vol.identity_state, vol.identity_source = "nomme", "manuel"
    session.display_name, session.wing_note = "Soirée du 23", "Une note"
    avant = (vol.pilote_profile_id, vol.pilot_callsign, vol.identity_state, vol.identity_source)

    recevoir(db, banc, p2, "rr_2.rrlog")
    assert _lire(db, banc) == (1, 0, 0) and len(_sessions(db)) == 1
    apres = next(f for f in db.lignes[DebriefFlight] if f.session_id == sid and f.object_id == "16777730")
    assert (apres.pilote_profile_id, apres.pilot_callsign, apres.identity_state, apres.identity_source) == avant
    assert (session.display_name, session.wing_note) == ("Soirée du 23", "Une note")
    # Et le vol est toujours un seul vol, de bout en bout.
    assert sum(1 for f in db.lignes[DebriefFlight] if f.session_id == sid and f.object_id == "16777730") == 1
    assert apres.t_end > T_COUPE


def test_tete_ne_cree_rien(banc, tmp_path) -> None:
    p1, p2 = couper(non_coupe(), T_COUPE, "duree")
    chemin = tmp_path / "p2.rrlog"
    chemin.write_bytes(_texte(p2))
    lu = rrlog.lire(chemin)
    tete_o = [c for c in p2 if c[0] == "O" and c[1] == f"{T_COUPE:.3f}" and c[4] in ("avion", "helico") and c[10]]
    assert len(tete_o) == 7
    # Des vies : celles des `O` de tête à joueur, au `t` de la coupe, au même `object_id` ; aucune autre.
    assert sorted(v.object_id for v in lu.vies if v.debut == T_COUPE) == sorted(c[2] for c in tete_o)
    assert all(v.debut == T_COUPE or v.debut > T_COUPE for v in lu.vies)
    # Aucun `under control` de tête (les `E` de naissance sont dans la partie 1) ; aucune connexion comptée.
    assert not any(e.type == "under control" and e.t <= T_COUPE for e in lu.events)
    assert [j.action for j in lu.joueurs if j.t == T_COUPE] == ["reprise"] * 8
    assert not any(j.action == "connexion" for j in lu.joueurs if j.t is not None and j.t <= T_COUPE)
    assert lu.fin_de_mission and lu.fin_raison == "fin"
    # Lue seule : la session n'a ni connexion ni `under control` de tête ; le `F` ne ferme rien.
    db = _base()
    r2 = recevoir(db, banc, _texte(p2), "rr_2.rrlog")
    _vieillir(r2, 7)
    assert _lire(db, banc) == (1, 0, 0)
    ev = [e for e in db.lignes[DebriefEvent] if e.session_id == r2.session_id]
    assert not any(e.type == "under control" and e.t <= T_COUPE for e in ev)
    sans_f = [c for c in p2 if c[0] != "F"]
    autre = _base()
    a = recevoir(autre, banc, _texte(sans_f), "rr_2b.rrlog")
    _vieillir(a, 7)
    assert _lire(autre, banc) == (1, 0, 0)
    assert chiffres(db, r2.session_id) == chiffres(autre, a.session_id)
    # Le `F` d'une partie 1 (raison `partie`) ne change rien non plus.
    seule1, sans_f1 = _base(), _base()
    b1 = recevoir(seule1, banc, _texte(p1), "rr_1.rrlog")
    b2 = recevoir(sans_f1, banc, _texte([c for c in p1 if c[0] != "F"]), "rr_1b.rrlog")
    _lire(seule1, banc), _lire(sans_f1, banc)
    assert chiffres(seule1, b1.session_id) == chiffres(sans_f1, b2.session_id)


def test_titre_de_la_plus_petite_partie(banc) -> None:
    p1, p2 = couper(non_coupe(), T_COUPE, "duree")
    p2[0] = p2[0][:4] + ["Mission_Suite", "Caucasus"] + p2[0][6:]      # une autre mission, un autre théâtre : visibles
    db = _base()
    r1, r2 = recevoir(db, banc, _texte(p1), "rr_1.rrlog"), recevoir(db, banc, _texte(p2), "rr_2.rrlog")
    assert _lire(db, banc) == (2, 0, 0)
    sid = r1.session_id
    depots = {u.sha256: u for u in db.lignes[DebriefUpload] if u.session_id == sid}
    # Les dépôts dans l'ordre inverse des parties : la partie 2 est la plus ancienne.
    depots[r2.sha256].uploaded_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    depots[r1.sha256].uploaded_at = datetime(2026, 12, 2, tzinfo=timezone.utc)
    asyncio.run(engine.recompute_session(db, sid))
    session = next(s for s in _sessions(db) if s.id == sid)
    lu1 = rrlog.lire(banc / r1.chemin)
    assert lu1.partie == 1 and rrlog.lire(banc / r2.chemin).partie == 2
    assert session.title == engine._display_mission_name(lu1.mission)
    assert session.title != engine._display_mission_name("Mission_Suite")
    assert session.reference_time == lu1.depart_reel and session.mission_date == lu1.depart_reel.date()
    assert session.jeu["theatre"] == "Syria" and session.horloge_mission_s == lu1.heure_depart_s == 36000
    assert session.jeu == engine._jeu_rrlog(lu1)


def _fusionner(db, gardee, source):
    return asyncio.run(dapi.fusionner_sessions(
        session_id=gardee, body=FusionnerPayload(source_id=source), user=ADMIN, db=db,
    ))


def test_fusion_meme_enregistrement(admin) -> None:
    # Une partie lue seule après l'attente, recousue à la main à la session de la partie précédente.
    p1, p2 = _deux_parties("duree")
    db = _base_lot()
    r1, r2 = recevoir(db, admin, p1, "rr_1.rrlog"), recevoir(db, admin, p2, "rr_2.rrlog")
    _vieillir(r2, 7)
    # La partie 2, reçue il y a plus de 6 h, est lue seule ; puis la partie 1 : deux sessions du même enregistrement.
    assert _lire(db, admin) == (2, 0, 0)
    assert r1.session_id != r2.session_id and len(_sessions(db)) == 2
    resume = _fusionner(db, r1.session_id, r2.session_id)
    assert resume["n_uploads"] == 2 and len(_sessions(db)) == 1
    assert sorted(u.session_id for u in db.lignes[DebriefUpload]) == [r1.session_id] * 2
    entier = _base()
    a = recevoir(entier, admin, _texte(non_coupe()), "rr_entier.rrlog")
    _lire(entier, admin)
    assert chiffres(db, r1.session_id)["vols"] == chiffres(entier, a.session_id)["vols"]
    assert chiffres(db, r1.session_id)["evenements"] == chiffres(entier, a.session_id)["evenements"]

    # D'enregistrements différents : 409 comme aujourd'hui, rien ne bouge.
    autre = list(non_coupe())
    autre[0] = autre[0][:9] + ["rr_un_autre_enregistrement", "1"]
    db2 = _base_lot()
    ra = recevoir(db2, admin, _texte(non_coupe()), "rr_a.rrlog")
    rb = recevoir(db2, admin, _texte(autre), "rr_b.rrlog")
    _lire(db2, admin)
    assert ra.session_id != rb.session_id
    avant = sorted((str(u.id), str(u.session_id)) for u in db2.lignes[DebriefUpload])
    with pytest.raises(HTTPException) as err:
        _fusionner(db2, ra.session_id, rb.session_id)
    assert err.value.status_code == 409
    assert avant == sorted((str(u.id), str(u.session_id)) for u in db2.lignes[DebriefUpload])


def test_sommeil_dans_une_partie(banc) -> None:
    def z(t: float) -> list[str]:
        return ["Z", "2026-11-23T20:50:00Z", f"{t:.3f}", "collecteur:pont muet"]

    # Un `Z` dans la partie 1 (juste avant son `F`) : les deux parties sont traitées en endormi, aucune écartée.
    p1, p2 = couper(non_coupe(), T_COUPE, "duree")
    p1 = p1[:-1] + [z(T_COUPE)] + p1[-1:]
    db = _base()
    r1, r2 = recevoir(db, banc, _texte(p1), "rr_1.rrlog"), recevoir(db, banc, _texte(p2), "rr_2.rrlog")
    assert _lire(db, banc) == (2, 0, 0)
    sid = r1.session_id
    assert r2.session_id == sid and len(_sessions(db)) == 1
    session = next(s for s in _sessions(db) if s.id == sid)
    assert session.serveur_fait_foi is False
    assert asyncio.run(engine._serveur_fait_foi(db, sid)) is False
    assert sum(1 for u in db.lignes[DebriefUpload] if u.session_id == sid and u.kind == "rrlog") == 2
    ev = [e for e in db.lignes[DebriefEvent] if e.session_id == sid]
    assert any(e.t < T_COUPE for e in ev) and any(e.t > T_COUPE for e in ev)       # rien n'est écarté
    # Les mêmes lignes dans le fichier non coupé, endormi à 1500 s : mêmes vols, mêmes évènements.
    entier = non_coupe()
    entier = entier[:-1] + [z(T_COUPE)] + entier[-1:]
    seul = _base()
    a = recevoir(seul, banc, _texte(entier), "rr_entier.rrlog")
    _lire(seul, banc)
    assert chiffres(db, sid)["evenements"] == chiffres(seul, a.session_id)["evenements"]
    assert chiffres(db, sid)["vols"] == chiffres(seul, a.session_id)["vols"]
    assert all(f.stats["serveur_complet"] == (f.t_end <= T_COUPE) for f in db.lignes[DebriefFlight] if f.t_end is not None)

    # Un `Z` dans la partie 2 seulement : la partie 1 est endormie avec elle.
    q1, q2 = couper(non_coupe(), T_COUPE, "duree")
    q2 = q2[:-1] + [z(3000.0)] + q2[-1:]
    db2 = _base()
    s1, s2 = recevoir(db2, banc, _texte(q1), "rr_1.rrlog"), recevoir(db2, banc, _texte(q2), "rr_2.rrlog")
    assert _lire(db2, banc) == (2, 0, 0)
    assert s1.session_id == s2.session_id
    assert next(s for s in _sessions(db2) if s.id == s1.session_id).serveur_fait_foi is False
    assert asyncio.run(engine._serveur_fait_foi(db2, s1.session_id)) is False
    # Sans aucun `Z`, les deux parties font foi ensemble.
    assert next(s for s in _sessions(db) if s.id == sid) is session
    ok = _base()
    t1, t2 = (recevoir(ok, banc, p, f"rr_{i}.rrlog") for i, p in enumerate(_deux_parties("duree")))
    _lire(ok, banc)
    assert next(s for s in _sessions(ok) if s.id == t1.session_id).serveur_fait_foi is True
    assert asyncio.run(engine._serveur_fait_foi(ok, t1.session_id)) is True


# --- Le volet PostgreSQL ------------------------------------------------------------------------------


def test_rattachement_partie_pg() -> None:
    url = os.environ.get("RR_TEST_PG_URL")
    if not url:
        pytest.skip("RR_TEST_PG_URL absent : le volet PostgreSQL du lot se joue au rapport")

    from sqlalchemy import delete
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from sqlalchemy.pool import NullPool

    from test_sessions_sans_vol import _tables

    moteur = create_async_engine(url, poolclass=NullPool)
    session = DebriefSession(id=uuid.uuid4(), title="Partie PG", sim="dcs", acmi_present=False)
    bon = DebriefUpload(
        id=uuid.uuid4(), session_id=session.id, kind="rrlog", filename="rr_partie.rrlog",
        sha256=hashlib.sha256(b"partie-pg-bon").hexdigest(), rattachement="partie",
    )

    async def jouer():
        if not await _tables(url):
            env = {**os.environ, "DATABASE_URL": url, "PYTHONDONTWRITEBYTECODE": "1"}
            migration = subprocess.run([sys.executable, "-B", "-m", "alembic", "upgrade", "head"], cwd=RACINE,
                                       env=env, capture_output=True, text=True, timeout=110)
            assert migration.returncode == 0, "alembic upgrade head : " + migration.stderr[-1500:]
        try:
            async with AsyncSession(moteur, expire_on_commit=False) as db:
                db.add(session)
                await db.flush()
                db.add(bon)
                await db.commit()                       # `partie` est une provenance admise
            async with AsyncSession(moteur, expire_on_commit=False) as db:
                db.add(DebriefUpload(
                    id=uuid.uuid4(), session_id=session.id, kind="rrlog", filename="rr_hors_liste.rrlog",
                    sha256=hashlib.sha256(b"partie-pg-mauvais").hexdigest(), rattachement="bidon",
                ))
                with pytest.raises(IntegrityError):
                    await db.commit()                   # une valeur hors liste est refusée
                await db.rollback()
        finally:
            async with AsyncSession(moteur) as db:
                await db.execute(delete(DebriefUpload).where(DebriefUpload.session_id == session.id))
                await db.execute(delete(DebriefSession).where(DebriefSession.id == session.id))
                await db.commit()

    asyncio.run(jouer())
