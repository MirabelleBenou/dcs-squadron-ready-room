"""Lot « Préparer dans Mission Plan » : `GET /api/events/{id}/occurrences/{date}/contexte`, le contexte de mission
(`dcs-mission-context-v1`). Hors ligne -- ni base, ni réseau : la base est une doublure en mémoire (patron de
`test_depots.py`), la route se joue par HTTP sur le routeur `/api` de l'application. Noms et identifiants inventés.

1. `test_le_format_est_fige` -- un évènement d'essai et le JSON attendu en entier, clés et ordre compris ;
2. `test_refus_dans_leur_ordre` -- 401, puis 403 pour l'invité, puis les deux 404 de la fiche ; un évènement privé
   caché ; une occurrence déplacée : l'ancien jour rend 404, le nouveau 200 ;
3. `test_peut_deposer_et_mon_travail` -- présent, « peut-être », non inscrit ;
4. `test_les_quatorze_cartes_ont_leur_identifiant` -- la table du contrat ; sans carte, `null` ;
5. `test_autant_de_requetes_pour_deux_inscrits_que_pour_vingt`.
6. `test_peut_deposer_mission` -- lot « Préparer dans Mission Generator » : vrai pour un responsable, inscrit ou non.
"""
from __future__ import annotations

import json
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from sqlalchemy.dialects import postgresql
from starlette.middleware.sessions import SessionMiddleware
from starlette.testclient import TestClient

from app import api
from app import auth
from app.auth import get_current_user
from app.config import settings
from app.db import get_db
from app.models import (
    Depot, Event, OccurrenceOverride, Presence, RoleCapability, Squadron, SquadronMembership, Wing,
)
from app.schemas import CARTES_DCS, THEATRES_DCS
from test_acces_invite import INVITE

R_AMI = "910000000000000070"
JOUR = date(2027, 1, 6)
MOI, BUSE, MILAN, AIGLE, GERFAUT, PARTI = (800000000000000000 + rang for rang in range(1, 7))
NON_INSCRIT = 800000000000000099
TRAVAIL_ID = uuid.UUID("0f0e0d0c-0000-4000-8000-000000000001")


def _membre(ident, roles=()):
    return {"id": str(ident), "roles": list(roles)}


def _escadrille(ident, designation, callsign, *, reserve=False, amie=False, statut="actif"):
    return Squadron(id=ident, designation=designation, callsign=callsign, reserve=reserve, amie=amie, status=statut)


# La réserve a le plus petit identifiant : l'escadrille active passe tout de même devant elle.
ESCADRILLES = (
    _escadrille(1, "RESERVE-4", "Renfort", reserve=True),
    _escadrille(2, "ALPHA-1", " Exemple "),
    _escadrille(3, "BRAVO-2", None),
    _escadrille(4, "AMIS-9", "Voisin", amie=True),
    _escadrille(5, "DELTA-5", "Sommeil", statut="sommeil"),
)


def _travail(qui, ident=TRAVAIL_ID, nom="Sortie du soir"):
    return Depot(id=ident, event_id=None, occ_date=JOUR, profile_id=qui, kind="travail", nom=nom,
                 updated_at=datetime(2027, 1, 2, 18, 12, tzinfo=timezone.utc))


class _Resultat:
    def __init__(self, valeurs):
        self._valeurs = list(valeurs)

    def scalars(self):
        return self

    def all(self):
        return self._valeurs

    def scalar_one_or_none(self):
        return self._valeurs[0] if self._valeurs else None

    def first(self):
        return self._valeurs[0] if self._valeurs else None


class _Base:
    """Une base en mémoire qui lit les requêtes de la route : un évènement, ses réponses `(profile_id, état, nom,
    appareils, escadrille amie)`, les appartenances ouvertes `(profile_id, squadron_id)`, les travaux. `requetes`
    compte les lectures."""

    def __init__(self, evenement, reponses=(), appartenances=(), travaux=()):
        self.evenement = evenement
        self.reponses = list(reponses)
        self.appartenances = list(appartenances)
        self.travaux = list(travaux)
        self.annulations: dict = {}
        self.chefs: set = set()
        self.requetes = 0

    async def get(self, modele, cle, **_kw):
        assert modele is Event, modele
        self.requetes += 1
        return self.evenement if cle == self.evenement.id else None

    async def execute(self, stmt):
        self.requetes += 1
        params = stmt.compile(dialect=postgresql.dialect()).params
        desc = stmt.column_descriptions
        entite, noms = desc[0]["entity"], [d["name"] for d in desc]
        if entite is OccurrenceOverride:
            ligne = self.annulations.get(params["occ_date_1"])
            return _Resultat([ligne] if ligne else [])
        if entite is RoleCapability:   # `planif.ami` : les évènements privés sont cachés à ce rôle ; `event.edit_any`
            if params["capability_1"] == "event.edit_any":   # un responsable de la mission
                return _Resultat([])
            assert params["capability_1"] == "planif.ami", params
            return _Resultat(["x"] if R_AMI in params["role_id_1"] else [])
        if entite is Presence:
            assert noms == ["state", "aircraft", "id", "username", "global_name", "escadrille_amie_id"], noms
            if params["occ_date_1"] != JOUR:
                return _Resultat([])
            return _Resultat(
                (etat, appareils, ident, nom.lower(), nom, amie)
                for ident, etat, nom, appareils, amie in self.reponses
            )
        if entite is Wing:
            return _Resultat(["EXW"])
        if entite is Squadron:
            if noms == ["designation"]:
                return _Resultat(e.designation for e in ESCADRILLES)
            assert noms == ["Squadron"], noms
            return _Resultat(ESCADRILLES)
        if entite is SquadronMembership:
            sql = str(stmt.compile(dialect=postgresql.dialect()))
            assert "ended_at IS NULL" in sql, sql
            if noms == ["id"]:   # `_est_responsable` : chef ou adjoint d'une escadrille active
                return _Resultat(["x"] if params["profile_id_1"] in self.chefs else [])
            voulus = params["profile_id_1"]
            return _Resultat((p, s) for p, s in self.appartenances if p in voulus)
        assert entite is Depot, noms
        return _Resultat(
            d for d in self.travaux
            if d.profile_id == params["profile_id_1"] and d.kind == params["kind_1"]
            and d.occ_date == params["occ_date_1"]
        )


def _evenement(*, carte="Germany (Cold War)", prive=False, debut=None):
    debut = debut or datetime(2027, 1, 6, 20, 0, tzinfo=timezone.utc)
    return Event(id=uuid.UUID("7c1f0c52-6a0e-4b7e-9f0e-2f1f5f0a9d11"), type="mission", game_label="DCS",
                 map_name=carte, title="Fulda, deuxième soir", description="", start_at=debut, duration_min=120,
                 recurrence=None, prive=prive, created_by=MOI, created_at=debut, updated_at=debut)


def _appeler(base, user, jour=JOUR, evenement=None):
    """La route, par HTTP ; `user` `None` : la vraie dépendance de session, sans cookie."""
    application = FastAPI()
    application.add_middleware(SessionMiddleware, secret_key="secret-d-essai-" * 3)
    application.include_router(api.router)
    application.dependency_overrides[get_db] = lambda: base
    if user is not None:
        application.dependency_overrides[get_current_user] = lambda: user
    ident = evenement or base.evenement.id
    return TestClient(application).get(f"/api/events/{ident}/occurrences/{jour.isoformat()}/contexte")


def _pilote(nom, etat, moi, escadrille, types):
    return {"nom": nom, "etat": etat, "moi": moi, "escadrille": escadrille, "types": types}


def test_le_format_est_fige(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    base = _Base(
        _evenement(),
        reponses=[
            (MILAN, "present", "Milan", ["A-4E-C"], 4),
            (BUSE, "present", "BRAVO-2 Buse", None, None),
            (AIGLE, "maybe", "Aigle", [], None),
            (PARTI, "absent", "Parti", ["Mi-24P"], None),
            (MOI, "present", "[EXW] ALPHA-1 | Faucon", ["Mi-24P", "mi-24p", "Mi-8", "LotATC"], None),
            (GERFAUT, "maybe", "Gerfaut", ["F-5E"], None),
            (NON_INSCRIT - 1, "maybe", "Hibou", [], None),
        ],
        appartenances=[(MOI, 2), (BUSE, 3), (GERFAUT, 1), (GERFAUT, 2), (NON_INSCRIT - 1, 5), (PARTI, 2)],
        travaux=[_travail(MOI), _travail(BUSE, uuid.uuid4(), "Le travail d'un autre")],
    )
    attendu = {
        "format": "dcs-mission-context-v1",
        "event_id": "7c1f0c52-6a0e-4b7e-9f0e-2f1f5f0a9d11",
        "occ_date": "2027-01-06",
        "titre": "Fulda, deuxième soir",
        "type": "mission",
        "debut": "2027-01-06T20:00:00+00:00",
        "duree_min": 120,
        "theatre": "GermanyCW",
        "map_name": "Germany (Cold War)",
        "inscrits": [
            # L'ordre de la fiche : le nom affiché tel qu'il est écrit, préfixe compris.
            _pilote("Faucon", "present", True, {"designation": "ALPHA-1", "callsign": "Exemple"},
                    ["Mi-24P", "Mi-8MT"]),
            _pilote("Buse", "present", False, {"designation": "BRAVO-2", "callsign": None}, []),
            _pilote("Milan", "present", False, {"designation": "AMIS-9", "callsign": None}, ["A-4E-C"]),
            _pilote("Aigle", "maybe", False, None, []),
            _pilote("Gerfaut", "maybe", False, {"designation": "ALPHA-1", "callsign": "Exemple"},
                    ["F-5E-3", "F-5E-3_FC"]),
            _pilote("Hibou", "maybe", False, {"designation": "DELTA-5", "callsign": None}, []),
        ],
        "mon_travail": {"id": str(TRAVAIL_ID), "nom": "Sortie du soir", "le": "2027-01-02T18:12:00+00:00"},
        "peut_deposer": True,
        "peut_deposer_mission": True,
    }
    reponse = _appeler(base, _membre(MOI))
    assert reponse.status_code == 200, reponse.text
    assert reponse.headers["cache-control"] == "no-store"
    assert reponse.text == json.dumps(attendu, ensure_ascii=False, separators=(",", ":"))


def test_refus_dans_leur_ordre(monkeypatch):
    monkeypatch.setattr(auth, "_acces_serveur_cache", False)   # l'ouverture à tout le serveur éteinte
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    monkeypatch.setattr(settings, "MODE_DEMO", False)
    base = _Base(_evenement(), reponses=[(MOI, "present", "Faucon", [], None)])
    inconnu = uuid.uuid4()

    def refus(reponse, statut, detail):
        assert (reponse.status_code, reponse.json()["detail"]) == (statut, detail)

    refus(_appeler(base, None, evenement=inconnu), 401, "Non authentifié")
    refus(_appeler(base, INVITE, evenement=inconnu), 403, "Réservé aux membres")
    assert base.requetes == 0   # ni l'un ni l'autre ne lit la base
    refus(_appeler(base, _membre(MOI), evenement=inconnu), 404, "Évènement introuvable")
    refus(_appeler(base, _membre(MOI), date(2027, 1, 7)), 404, "Occurrence introuvable ou annulée")
    base.annulations[JOUR] = OccurrenceOverride(occ_date=JOUR, status="cancelled", patch=None)
    refus(_appeler(base, _membre(MOI)), 404, "Occurrence introuvable ou annulée")
    base.annulations.clear()
    # Un non-inscrit lit le contexte : tout membre qui peut ouvrir la fiche.
    assert _appeler(base, _membre(NON_INSCRIT)).status_code == 200
    base.evenement = _evenement(prive=True)
    refus(_appeler(base, _membre(NON_INSCRIT, [R_AMI])), 404, "Évènement introuvable")
    assert _appeler(base, _membre(NON_INSCRIT)).status_code == 200
    # Déplacé au lendemain : l'ancienne adresse ne répond plus, la nouvelle si.
    base.evenement = _evenement(debut=datetime(2027, 1, 7, 20, 0, tzinfo=timezone.utc))
    refus(_appeler(base, _membre(MOI)), 404, "Occurrence introuvable ou annulée")
    nouvelle = _appeler(base, _membre(MOI), date(2027, 1, 7))
    assert nouvelle.status_code == 200 and nouvelle.json()["occ_date"] == "2027-01-07"


def test_peut_deposer_et_mon_travail(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    base = _Base(
        _evenement(),
        reponses=[(MOI, "present", "Faucon", [], None), (BUSE, "maybe", "Buse", [], None),
                  (PARTI, "absent", "Parti", [], None)],
        travaux=[_travail(MOI)],
    )
    for qui, depose, travail in ((MOI, True, str(TRAVAIL_ID)), (BUSE, False, None), (PARTI, False, None),
                                 (NON_INSCRIT, False, None)):
        lu = _appeler(base, _membre(qui)).json()
        assert lu["peut_deposer"] is depose, qui
        assert (lu["mon_travail"] or {}).get("id") == travail, qui
        assert [p["moi"] for p in lu["inscrits"]] == [qui == MOI, qui == BUSE]


def test_peut_deposer_mission(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", str(AIGLE))
    base = _Base(_evenement(), reponses=[(BUSE, "present", "Buse", [], None)])   # l'évènement est créé par `MOI`
    base.chefs = {MILAN}
    for qui, attendu in ((MOI, True), (AIGLE, True), (MILAN, True), (BUSE, False), (NON_INSCRIT, False)):
        lu = _appeler(base, _membre(qui)).json()
        assert lu["peut_deposer_mission"] is attendu, qui
        assert list(lu)[-1] == "peut_deposer_mission"


def test_les_quatorze_cartes_ont_leur_identifiant(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    contrat = {
        "Syria": "Syria", "Germany (Cold War)": "GermanyCW", "Caucasus": "Caucasus", "Marianas": "MarianaIslands",
        "Marianas WWII": "MarianaIslandsWWII", "Normandy": "Normandy", "Afghanistan": "Afghanistan",
        "Persian Gulf": "PersianGulf", "Sinai": "SinaiMap", "Iraq": "Iraq", "Kola": "Kola",
        "South Atlantic": "Falklands", "Nevada": "Nevada", "The Channel": "TheChannel",
    }
    assert len(CARTES_DCS) == 14 and set(THEATRES_DCS) == set(CARTES_DCS) == set(contrat)
    for carte in (*CARTES_DCS, None):
        lu = _appeler(_Base(_evenement(carte=carte)), _membre(MOI)).json()
        assert (lu["theatre"], lu["map_name"]) == (contrat.get(carte), carte)


def test_autant_de_requetes_pour_deux_inscrits_que_pour_vingt(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_IDS", "")
    comptes = []
    for effectif in (2, 20):
        pilotes = [800000000000000100 + rang for rang in range(effectif)]
        base = _Base(
            _evenement(),
            reponses=[(p, "present" if rang % 2 else "maybe", f"Pilote {rang}", ["Mi-24P"], None)
                      for rang, p in enumerate(pilotes)],
            appartenances=[(p, 2) for p in pilotes],
        )
        assert len(_appeler(base, _membre(MOI)).json()["inscrits"]) == effectif
        comptes.append(base.requetes)
    assert comptes[0] == comptes[1]
