"""Lot « Le dépôt par occurrence » (rr-v1.2.0+12) : le travail que le membre d'une occurrence de mission
donne à ses inscrits -- la liste, la lecture, le dépôt, le retrait, le plafond du corps, le signal
temps réel et la purge. Hors ligne -- ni base, ni réseau : la base est une doublure en mémoire qui lit
les requêtes de l'application (patron de `test_planif_prive.py`), les routes s'appellent directement,
le stockage va dans `tmp_path`. Aucun identifiant réel : des identifiants fictifs de 18 chiffres.

1. `test_deposer_present_201` -- un `present` dépose : 201, la ligne, le `.json.gz` qui se décompresse
   en les octets envoyés, le `sha256` ;
2. `test_deposer_remplace_le_sien` -- un second dépôt du même pilote : 200, même `id`, une seule ligne,
   le contenu et le `sha256` neufs ; deux dépôts simultanés se reprennent en remplacement ;
3. `test_deposer_maybe_403` -- un `maybe` : 403, rien d'écrit ;
4. `test_deposer_non_inscrit_403` -- `absent`, puis sans réponse : 403 ;
5. `test_deposer_format_422` -- `format` absent, autre format, un tableau, du non-JSON : 422 ;
6. `test_deposer_kind_nom_422` -- `kind=calque`, `nom` vide, `nom` de 121 caractères : 422 ;
7. `test_deposer_trop_gros_413` -- 10 485 761 octets : 413 ; le plafond du chemin, celui d'un voisin ;
8. `test_occurrence_annulee_404` -- le 404 de l'occurrence annulée, sur les six routes ;
9. `test_evenement_prive_cache_404` -- le 404 de l'évènement absent ou privé caché, sur les six routes ;
10. `test_lister_maybe_lit` -- un `maybe` liste (sans contenu, `mien` et `peut_retirer` faux) et lit ; un `absent` non ;
    un administrateur non inscrit liste (`lecteur` faux), sans lire ;
11. `test_lire_etag_304` -- `ETag` = `sha256` entre guillemets, `If-None-Match` égal : 304 ;
12. `test_retirer` -- le déposant ; un autre `present` non responsable, un `maybe`, une personne sans réponse : 403 ;
13. `test_invalidate_sans_contenu` -- dépôt, remplacement, retrait : trois signaux après commit ;
14. `test_purge` -- J−31 effacé avec son fichier, J−30 gardé, un fichier orphelin effacé, `_tmp/` : le récent intact,
    celui de plus de 24 h effacé ;
15. `test_depots_concurrents` -- deux dépôts du même pilote lancés ensemble, le premier renommage ralenti : une
    ligne, un fichier dont la décompression porte le `sha256` de la ligne ; un dépôt et un retrait simultanés : ni
    500, ni fichier sans ligne.

Lot « Prévenir la mission » (rr-v1.2.0+13) -- les deux routes `GET` et `POST /api/depots/{id}/prevenir` ; Discord est
la doublure de `discord_rsvp._bot_request` (`test_discord_droits.py`). Les tests 8 et 9 passent sur six routes.

16. `test_prevenir_choix_et_defauts` -- le `GET` : la liste, le salon par défaut (public, puis privé), le rôle de
    l'escadrille du déposant ; un rôle d'escadrille hors liste : `null` ;
17. `test_prevenir_envoie` -- avec un rôle : un seul `POST /channels/<salon>/messages`, le corps exact ; sans rôle :
    `{"parse": []}`, aucun `<@&` ;
18. `test_prevenir_nettoie` -- un nom de travail `@everyone <@&1> **x**` sur deux lignes : rien de mentionné, rien
    de mis en forme, une seule ligne ; la coupe à 120 caractères ;
19. `test_prevenir_hors_liste_422` -- un salon, un rôle hors liste ; un rôle non mentionnable dans un salon où le bot
    n'a pas `MENTION_EVERYONE` : 422 chacun, aucun envoi ;
20. `test_prevenir_pas_deposant_403` -- un autre `present` et un administrateur non inscrit : 403 sur les deux routes ;
21. `test_prevenir_delai_429` -- deux envois en moins de 900 s : 429, un seul message ; après 900 s : envoyé ; un envoi
    refusé par Discord n'arme pas le délai ;
22. `test_prevenir_discord_indisponible` -- sans jeton : 503 sur les deux routes ; Discord injoignable : 502 ; refus de
    Discord : 502 avec la raison ; aucun délai armé.

Lot « Supprimer un partage » (rr-v1.2.0+14) -- un responsable voit la liste et retire n'importe quel travail, sans
l'ouvrir ; les messages de « Prévenir la mission » se gardent (`DepotMessage`) et s'effacent au retrait et à la purge.

23. `test_responsable_liste_sans_ouvrir` -- un administrateur non inscrit : liste 200, `lecteur` faux, tout `peut_retirer`
    vrai, aucun `mien`, contenu 403 ; le créateur inscrit retire tout, un inscrit non responsable le sien seul ; un
    non-inscrit non responsable : 403 ;
24. `test_responsable_retire` -- le créateur non inscrit, un profil à `event.edit_any`, un chef et un adjoint d'escadrille
    active, un administrateur retirent le travail de P2 (204) ; refusés : un `present` non responsable, un simple
    membre, un chef d'escadrille non active, un adjoint à l'appartenance close, un invité ;
25. `test_retrait_efface_messages` -- deux envois, deux lignes ; le retrait par un responsable : 204 puis exactement deux
    `DELETE`, les bonnes paires ; refus de Discord : 204 quand même ; sans jeton : 204, aucun `DELETE` ;
26. `test_prevenir_garde_message` -- un envoi réussi : une ligne ; réponse sans `id`, envoi refusé : aucune ; la course
    avec un retrait (`IntegrityError`) : 200, et le message posté s'efface ;
27. `test_purge_efface_messages` -- les deux messages du travail échu s'effacent, pas celui du travail gardé ; Discord
    qui ne répond pas : la purge va au bout ; sans jeton : aucun `DELETE`.
"""
from __future__ import annotations

import asyncio
import gzip
import os
import time
import hashlib
import json
import logging
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.sql.dml import Delete
from starlette.requests import Request

import app.defense as defense
import app.depots as depots
import app.discord_droits as discord_droits
from app import discord_rsvp, taches
from app.config import settings
from app.models import Depot, DepotMessage, Event, Presence, Profile, RoleCapability, Squadron, SquadronMembership
from test_acces_invite import INVITE
from test_discord_droits import (
    BOT_ID, C_PRIVE, C_PUBLIC, C_SANS_TOUS, MENTION_EVERYONE, R_A, R_BOT, R_ESCADRILLE, R_FERME, R_GERE, Reponse,
    SERVEUR_ID, membre, monde_discord, overwrite, role, salon, serveur,
)

# Des identifiants fictifs de 18 chiffres : deux présents, un peut-être, un absent, un inconnu de l'occurrence,
# un administrateur qui n'y est pas inscrit.
P1 = {"id": "800000000000000001", "roles": []}
P2 = {"id": "800000000000000002", "roles": []}
MAYBE = {"id": "800000000000000003", "roles": []}
ABSENT = {"id": "800000000000000004", "roles": []}
SANS = {"id": "800000000000000005", "roles": []}
ADMIN = {"id": "800000000000000900", "roles": []}
# Lot « Supprimer un partage » : le créateur d'un évènement qui n'y est pas inscrit, un profil à `event.edit_any` par son
# rôle, un chef, un adjoint, un chef d'escadrille non active, un adjoint dont l'appartenance est close, un simple
# membre d'escadrille, un troisième inscrit `present`.
R_EDIT = "910000000000000050"
P3 = {"id": "800000000000000006", "roles": []}
CREATEUR = {"id": "800000000000000010", "roles": []}
EDITEUR = {"id": "800000000000000011", "roles": [R_EDIT]}
CHEF = {"id": "800000000000000012", "roles": []}
ADJOINT = {"id": "800000000000000013", "roles": []}
CHEF_INACTIF = {"id": "800000000000000014", "roles": []}
ADJOINT_CLOS = {"id": "800000000000000015", "roles": []}
MEMBRE_ESC = {"id": "800000000000000016", "roles": []}
# username, global_name : P2 n'a pas de nom global, le nom d'utilisateur sert.
NOMS = {P1["id"]: ("kestrel", "Kestrel"), P2["id"]: ("ghost", None), MAYBE["id"]: ("odin", "Odin"),
        ABSENT["id"]: ("fog", "Fog"), SANS["id"]: ("thorn", "Thorn"), ADMIN["id"]: ("chef", "Chef")}
OCC = date(2026, 12, 10)
AUJOURDHUI = date(2026, 12, 7)
FORMAT = "dcs-mission-plan-work-v1"


def _travail(nom="Sortie du soir", **plus) -> bytes:
    """Un fichier de travail minimal, tel que Mission Plan l'écrit (accents compris : les octets se
    gardent tels quels)."""
    corps = {"format": FORMAT, "createdAt": "2026-12-07T10:00:00.000Z", "version": 1, "theatre": "caucasus",
             "keys": {"titre": nom}}
    corps.update(plus)
    return json.dumps(corps, ensure_ascii=False).encode("utf-8")


# --- La base en mémoire ------------------------------------------------------------------------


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


def _params(stmt) -> dict:
    return stmt.compile(dialect=postgresql.dialect()).params


class _Base:
    """Une base en mémoire : évènements, réponses `(event_id, occ_date, profile_id) -> état`, noms
    `id -> (username, global_name)`, dépôts. Elle lit les requêtes que l'application lui passe ; `ajouts`
    garde ce qu'un `add` attend du `commit`. `course` rejoue deux dépôts simultanés : la lecture du dépôt
    existant ne le voit pas, puis l'index unique refuse l'insertion."""

    def __init__(self, evenements=(), reponses=None):
        self.events = {e.id: e for e in evenements}
        self.reponses = dict(reponses or {})
        self.depots: dict[uuid.UUID, Depot] = {}
        self.ajouts: list = []
        self.commits = 0
        self.course = False
        self._course_insertion = False
        self.horloge = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
        self.role_escadrille = None   # le rôle Discord de l'escadrille ouverte et active du déposant
        # Lot « Supprimer un partage » : les rôles Discord qui portent `event.edit_any`, les appartenances
        # `(profile_id, rôle, close, statut de l'escadrille)` et les messages « Prévenir la mission » gardés.
        self.roles_edit_any: set[str] = set()
        self.appartenances: list[tuple[int, str, bool, str]] = []
        self.messages: list[DepotMessage] = []
        self.fk_refuse = False   # le travail a disparu : la clé étrangère refuse la ligne `DepotMessage`

    def repondre(self, event, user, etat):
        self.reponses[(event.id, OCC, int(user["id"]))] = etat

    def appartient(self, user, role, *, close=False, statut="actif"):
        self.appartenances.append((int(user["id"]), role, close, statut))

    async def get(self, modele, cle, **_kw):
        if modele is Event:
            return self.events.get(cle)
        if modele is Depot:
            return self.depots.get(cle)
        if modele is Profile:
            return SimpleNamespace(username=NOMS[str(cle)][0], global_name=NOMS[str(cle)][1])
        raise AssertionError(f"lecture inattendue : {modele}")

    async def execute(self, stmt):
        valeurs = list(_params(stmt).values())
        if isinstance(stmt, Delete):
            assert stmt.table.name == "depot", stmt.table.name
            ids = next((v for v in valeurs if isinstance(v, list)), None)
            if ids is None:   # `Depot.id == …`
                ids = [next(v for v in valeurs if isinstance(v, uuid.UUID))]
            for i in ids:
                self.depots.pop(i, None)
                # `ON DELETE CASCADE` : les messages de « Prévenir la mission » partent avec leur travail.
                self.messages = [m for m in self.messages if m.depot_id != i]
            return None
        desc = stmt.column_descriptions
        entite = desc[0]["entity"]
        if entite is RoleCapability:   # `has_capability` : un des rôles porte-t-il la capacité ?
            params = _params(stmt)
            assert params["capability_1"] == "event.edit_any", params
            return _Resultat(["x"] if self.roles_edit_any & set(params["role_id_1"]) else [])
        if entite is SquadronMembership:   # `_est_responsable` : chef ou adjoint ouvert d'une escadrille active
            sql, params = str(stmt.compile(dialect=postgresql.dialect())), _params(stmt)
            assert "ended_at IS NULL" in sql and "LIMIT" in sql and "actif" in params.values(), sql
            roles = next(v for v in params.values() if isinstance(v, list))
            assert sorted(roles) == ["deputy", "leader"], roles
            pid = params["profile_id_1"]
            return _Resultat(
                ["x"] for (p, r, close, statut) in self.appartenances
                if p == pid and r in roles and not close and statut == "actif"
            )
        if entite is DepotMessage:   # les paires `(salon, message)` des travaux nommés, dans l'ordre d'envoi
            ids = next(v for v in valeurs if isinstance(v, list))
            return _Resultat((m.salon_id, m.message_id) for m in self.messages if m.depot_id in ids)
        if entite is Squadron:   # le rôle de l'escadrille du déposant (« Prévenir la mission »)
            return _Resultat([self.role_escadrille] if self.role_escadrille else [])
        if entite is Presence:
            ev = next(v for v in valeurs if isinstance(v, uuid.UUID))
            jour = next(v for v in valeurs if isinstance(v, date))
            pid = next(v for v in valeurs if isinstance(v, int))
            etat = self.reponses.get((ev, jour, pid))
            return _Resultat([etat] if etat else [])
        assert entite is Depot, entite
        if desc[0]["name"] == "id":   # la purge : les identifiants, échus ou tous
            limite = next((v for v in valeurs if isinstance(v, date)), None)
            return _Resultat(d.id for d in self.depots.values() if limite is None or d.occ_date < limite)
        ev = next(v for v in valeurs if isinstance(v, uuid.UUID))
        jour = next(v for v in valeurs if isinstance(v, date))
        meme = [d for d in self.depots.values() if d.event_id == ev and d.occ_date == jour]
        if len(desc) == 3:   # la liste : (dépôt, username, global_name), le plus récent d'abord
            meme.sort(key=lambda d: (d.updated_at, d.id), reverse=True)
            return _Resultat((d, *NOMS[str(d.profile_id)]) for d in meme)
        pid = next(v for v in valeurs if isinstance(v, int))
        kind = next(v for v in valeurs if isinstance(v, str))
        if self.course and not self._course_insertion:   # l'autre requête n'a pas encore commité
            self._course_insertion = True
            return _Resultat([])
        return _Resultat(d for d in meme if d.profile_id == pid and d.kind == kind)

    def add(self, objet):
        self.ajouts.append(objet)

    async def commit(self):
        if self.course and any(isinstance(o, Depot) for o in self.ajouts):
            self.course = False
            raise IntegrityError("INSERT INTO depot", {}, Exception("ux_depot_travail_pilote"))
        for objet in self.ajouts:
            if isinstance(objet, DepotMessage):
                # La clé étrangère : le travail doit exister encore (sinon `IntegrityError`, la ligne n'entre pas).
                if self.fk_refuse or objet.depot_id not in self.depots:
                    raise IntegrityError("INSERT INTO depot_message", {}, Exception("depot_message_depot_id_fkey"))
        for objet in self.ajouts:
            if isinstance(objet, DepotMessage):
                objet.id = objet.id or uuid.uuid4()
                self.messages.append(objet)
            else:
                self.depots[objet.id] = objet
        self.ajouts.clear()
        for d in self.depots.values():   # les `now()` du serveur
            if not isinstance(d.created_at, datetime):
                d.created_at = self._poste_le()
            if not isinstance(d.updated_at, datetime):
                d.updated_at = self._poste_le()
        self.commits += 1

    async def rollback(self):
        self.ajouts.clear()

    def _poste_le(self):
        self.horloge += timedelta(minutes=1)
        return self.horloge


def _evenement(prive=False, createur=P1):
    debut = datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc)
    return Event(id=uuid.uuid4(), type="mission", game_label="DCS", map_name=None, title="Sortie",
                 description="", start_at=debut, duration_min=None, recurrence=None, prive=prive,
                 created_by=int(createur["id"]), created_at=debut, updated_at=debut)


def _monde(monkeypatch, tmp_path, *, prive=False, titre="Sortie", createur=P1):
    """Une occurrence, ses inscrits et un stockage dans `tmp_path`. Rend (base, évènement, signaux,
    annulées) : `signaux` note chaque `publish_invalidate`, `annulées` les occurrences annulées."""
    monkeypatch.setattr(settings, "DEPOT_STORAGE_DIR", str(tmp_path / "depots"))
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    evenement = _evenement(prive, createur)
    base = _Base([evenement])
    for user, etat in ((P1, "present"), (P2, "present"), (MAYBE, "maybe"), (ABSENT, "absent")):
        base.repondre(evenement, user, etat)
    signaux: list = []
    annulees: set = set()

    async def effective(db, event, occ_date):
        occ = SimpleNamespace(title=titre, start_at_utc=datetime(2026, 12, 10, 19, 0, tzinfo=timezone.utc))
        return (None if (event.id, occ_date) in annulees else occ), None

    monkeypatch.setattr(depots, "_effective_occurrence", effective)
    monkeypatch.setattr(
        depots, "publish_invalidate",
        lambda *a, **k: signaux.append((a, k, base.commits, set(base.depots), len(base.ajouts))),
    )
    return base, evenement, signaux, annulees


def _requete(corps: bytes = b"", entetes=()) -> Request:
    """Une vraie `Request` Starlette dont le corps arrive par morceaux de 64 Kio, comme d'un client."""
    morceaux = [corps[i:i + 65536] for i in range(0, len(corps), 65536)] or [b""]
    messages = [{"type": "http.request", "body": m, "more_body": i < len(morceaux) - 1}
                for i, m in enumerate(morceaux)]

    async def recevoir():
        return messages.pop(0) if messages else {"type": "http.disconnect"}

    scope = {"type": "http", "method": "POST", "path": "/", "query_string": b"",
             "headers": [(k.lower().encode(), v.encode()) for k, v in entetes]}
    return Request(scope, recevoir)


def _deposer(base, ev, user, corps, kind="travail", nom="Sortie du soir", occ=OCC):
    rep = asyncio.run(depots.deposer(_requete(corps), ev.id, occ, kind, nom, user, base))
    return rep.status_code, json.loads(rep.body)


def _liste(base, ev, user, occ=OCC) -> dict:
    """La réponse entière de la liste : `depots` et `lecteur`."""
    return asyncio.run(depots.lister_depots(ev.id, occ, user, base))


def _lister(base, ev, user, occ=OCC):
    return _liste(base, ev, user, occ)["depots"]


def _lire(base, depot_id, user, entetes=()):
    return asyncio.run(depots.lire_depot(depot_id, _requete(entetes=entetes), user, base))


def _retirer(base, depot_id, user):
    return asyncio.run(depots.retirer_depot(depot_id, user, base))


def _refus(appel, statut, detail):
    with pytest.raises(HTTPException) as e:
        appel()
    assert e.value.status_code == statut and e.value.detail == detail, (e.value.status_code, e.value.detail)


def _fichiers(tmp_path) -> list[Path]:
    return sorted((tmp_path / "depots").glob("*.json.gz")) if (tmp_path / "depots").exists() else []


def _temporaires(tmp_path) -> list[Path]:
    return sorted((tmp_path / "depots" / "_tmp").glob("*")) if (tmp_path / "depots" / "_tmp").exists() else []


# --- 1 à 7 : le dépôt --------------------------------------------------------------------------


def test_deposer_present_201(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    corps = _travail("Sortie du soir — Mi-24P")
    statut, rendu = _deposer(base, ev, P1, corps)
    assert statut == 201 and set(rendu) == {"id", "sha256"}
    assert rendu["sha256"] == hashlib.sha256(corps).hexdigest()

    (ligne,) = base.depots.values()
    assert str(ligne.id) == rendu["id"] and ligne.sha256 == rendu["sha256"]
    assert (ligne.event_id, ligne.occ_date, ligne.profile_id) == (ev.id, OCC, int(P1["id"]))
    assert (ligne.kind, ligne.nom, ligne.format, ligne.taille) == ("travail", "Sortie du soir", FORMAT, len(corps))

    # Le fichier : `<id>.json.gz`, les octets reçus tels quels une fois décompressés ; rien ne traîne dans `_tmp/`.
    (fichier,) = _fichiers(tmp_path)
    assert fichier.name == f"{ligne.id}.json.gz"
    assert gzip.decompress(fichier.read_bytes()) == corps
    assert _temporaires(tmp_path) == []

    # Un dépôt exactement au plafond passe ; le nom de 120 caractères aussi.
    plein = _travail(rempli="")
    plein = plein[:-2] + b"x" * (10_485_760 - len(plein)) + plein[-2:]
    assert len(plein) == 10_485_760
    assert _deposer(base, ev, P2, plein, nom="n" * 120)[0] == 201


def test_deposer_remplace_le_sien(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    _, premier = _deposer(base, ev, P1, _travail("v1"), nom="Premier jet")
    _, autre = _deposer(base, ev, P2, _travail("celui de P2"))
    avant = base.depots[uuid.UUID(premier["id"])].updated_at

    nouveau = _travail("v2", keys={"x": [1, 2, 3]})
    statut, rendu = _deposer(base, ev, P1, nouveau, nom="Second jet")
    assert statut == 200 and rendu["id"] == premier["id"]
    assert rendu["sha256"] == hashlib.sha256(nouveau).hexdigest() != premier["sha256"]
    # Une ligne par pilote : le sien remplacé, celui de P2 intact.
    assert len(base.depots) == 2 and rendu["id"] != autre["id"]
    ligne = base.depots[uuid.UUID(rendu["id"])]
    assert (ligne.nom, ligne.taille, ligne.sha256) == ("Second jet", len(nouveau), rendu["sha256"])
    assert ligne.updated_at > avant
    assert gzip.decompress((tmp_path / "depots" / f"{rendu['id']}.json.gz").read_bytes()) == nouveau
    assert len(_fichiers(tmp_path)) == 2 and _temporaires(tmp_path) == []

    # Deux dépôts simultanés du même pilote : l'index unique refuse l'insertion du second, qui se reprend
    # comme un remplacement -- même `id`, une seule ligne.
    base.course = True
    simultane = _travail("v3")
    statut, rendu3 = _deposer(base, ev, P1, simultane)
    assert statut == 200 and rendu3["id"] == premier["id"] and len(base.depots) == 2
    assert gzip.decompress((tmp_path / "depots" / f"{premier['id']}.json.gz").read_bytes()) == simultane

    # Un renommage qui échoue ne laisse aucun temporaire.
    def en_echec(tmp, depot_id):
        raise OSError("disque plein")

    monkeypatch.setattr(depots, "_finaliser", en_echec)
    with pytest.raises(OSError):
        _deposer(base, ev, P1, _travail("v4"))
    assert _temporaires(tmp_path) == []


def test_deposer_maybe_403(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    _refus(lambda: _deposer(base, ev, MAYBE, _travail()), 403, "Réservé aux présents de la mission")
    assert base.depots == {} and _fichiers(tmp_path) == [] and _temporaires(tmp_path) == [] and signaux == []


def test_deposer_non_inscrit_403(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    for user in (ABSENT, SANS):
        _refus(lambda: _deposer(base, ev, user, _travail()), 403, "Réservé aux présents de la mission")
    assert base.depots == {} and _fichiers(tmp_path) == [] and signaux == []


def test_deposer_format_422(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    sans_format = json.dumps({"createdAt": "x", "keys": {}}).encode()
    autre_format = json.dumps({"format": "dcs-mission-map-v1", "keys": {}}).encode()
    for corps, detail in ((sans_format, "Format de fichier non reconnu"),
                          (autre_format, "Format de fichier non reconnu"),
                          (b'[{"format": "%s"}]' % FORMAT.encode(), "Le fichier doit être un objet JSON"),
                          (b"ceci n'est pas du JSON", "Le fichier n'est pas du JSON valide"),
                          (b"", "Le fichier n'est pas du JSON valide"),
                          (b"[" * 100_000, "Le fichier n'est pas du JSON valide")):
        _refus(lambda: _deposer(base, ev, P1, corps), 422, detail)
    assert base.depots == {} and _fichiers(tmp_path) == [] and _temporaires(tmp_path) == [] and signaux == []


def test_deposer_kind_nom_422(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    _refus(lambda: _deposer(base, ev, P1, _travail(), kind="calque"), 422, "Type de dépôt inconnu")
    for nom in ("", "   ", "n" * 121):
        _refus(lambda: _deposer(base, ev, P1, _travail(), nom=nom), 422, "Le nom doit faire de 1 à 120 caractères")
    assert base.depots == {} and _fichiers(tmp_path) == [] and signaux == []


def test_deposer_trop_gros_413(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    _refus(lambda: _deposer(base, ev, P1, b"x" * 10_485_761), 413, "Fichier de plus de 10 Mio")
    assert base.depots == {} and _fichiers(tmp_path) == [] and _temporaires(tmp_path) == [] and signaux == []

    # Le plafond du corps (la garde, avant toute lecture) : 10 Mio au chemin du dépôt, quelle que soit
    # l'occurrence ; un chemin voisin garde les 8 Mio de défaut.
    chemin = f"/api/events/{ev.id}/occurrences/{OCC.isoformat()}/depots"
    assert defense.plafond_du_corps(chemin) == 10_485_760 == defense.PLAFOND_DEPOT_TRAVAIL
    assert defense.plafond_du_corps(f"/api/events/{ev.id}") == 8_388_608
    assert defense.plafond_du_corps(f"/api/events/{ev.id}/occurrences/{OCC.isoformat()}") == 8_388_608
    assert defense.plafond_du_corps(chemin + "/x") == 8_388_608
    assert defense.plafond_du_corps("/api/depots/" + str(uuid.uuid4())) == 8_388_608


def _choix(base, user, depot_id):
    return asyncio.run(depots.choix_prevenir(depot_id, user, base))


def _prevenir(base, user, depot_id, salon_id=C_PUBLIC, role_id=None):
    corps = depots._PrevenirCorps(salon_id=salon_id, role_id=role_id)
    return asyncio.run(depots.prevenir(depot_id, corps, user, base))


@pytest.fixture(autouse=True)
def _prevenir_propre():
    """Le délai et le cache de Discord sont en mémoire du processus : ils ne passent pas d'un test à l'autre."""
    depots._prevenus.clear()
    discord_droits.vider_cache()
    yield
    depots._prevenus.clear()
    discord_droits.vider_cache()


# --- 8 et 9 : les deux 404 de la fiche, sur les six routes -------------------------------------


def _quatre_routes(base, ev, user, depot_id, occ=OCC):
    """Les quatre routes de `+12`, puis les deux de « Prévenir la mission » : six."""
    return [lambda: _lister(base, ev, user, occ),
            lambda: _deposer(base, ev, user, _travail(), occ=occ),
            lambda: _lire(base, depot_id, user),
            lambda: _retirer(base, depot_id, user),
            lambda: _choix(base, user, depot_id),
            lambda: _prevenir(base, user, depot_id)]


def test_occurrence_annulee_404(monkeypatch, tmp_path):
    base, ev, signaux, annulees = _monde(monkeypatch, tmp_path)
    _, rendu = _deposer(base, ev, P1, _travail())
    depot_id = uuid.UUID(rendu["id"])
    signaux.clear()
    annulees.add((ev.id, OCC))
    for geste in _quatre_routes(base, ev, P1, depot_id):
        _refus(geste, 404, "Occurrence introuvable ou annulée")
    # Rien n'a bougé : le dépôt est là, aucun signal.
    assert list(base.depots) == [depot_id] and len(_fichiers(tmp_path)) == 1 and signaux == []


def test_evenement_prive_cache_404(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path, prive=True)
    _, rendu = _deposer(base, ev, P1, _travail())   # le membre voit le privé et y dépose
    depot_id = uuid.UUID(rendu["id"])
    signaux.clear()
    # L'invité (qui n'a pas de réponse) le voit caché : le même 404, avant le droit de lire ou d'écrire.
    for geste in _quatre_routes(base, ev, INVITE, depot_id):
        _refus(geste, 404, "Événement introuvable")
    # L'évènement absent : le même texte (liste et dépôt par son identifiant ; les routes par `depot_id`
    # lisent l'évènement du dépôt).
    del base.events[ev.id]
    for geste in _quatre_routes(base, ev, P1, depot_id):
        _refus(geste, 404, "Événement introuvable")
    assert list(base.depots) == [depot_id] and signaux == []
    # Un dépôt qui n'existe pas : 404 « Dépôt introuvable », avant les contrôles de l'occurrence.
    _refus(lambda: _lire(base, uuid.uuid4(), P1), 404, "Dépôt introuvable")
    _refus(lambda: _retirer(base, uuid.uuid4(), P1), 404, "Dépôt introuvable")


# --- 10 et 11 : la liste et la lecture ---------------------------------------------------------


def test_lister_maybe_lit(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    corps = _travail("lu par un maybe")
    _, premier = _deposer(base, ev, P1, corps, nom="Premier")
    _, second = _deposer(base, ev, P2, _travail("deuxième"), nom="Second")

    # Un `maybe` liste : le plus récent d'abord, sans contenu, `mien` faux, `par` comme au roster.
    liste = _lister(base, ev, MAYBE)
    assert [d["id"] for d in liste] == [second["id"], premier["id"]]
    assert set(liste[0]) == {"id", "kind", "nom", "format", "par", "le", "taille", "sha256", "mien", "peut_retirer"}
    assert liste[1]["par"] == {"profile_id": P1["id"], "nom": "Kestrel"}
    assert liste[0]["par"] == {"profile_id": P2["id"], "nom": "ghost"}   # sans nom global : le nom d'utilisateur
    assert [d["mien"] for d in liste] == [False, False]
    assert [d["peut_retirer"] for d in liste] == [False, False]   # un inscrit non responsable ne retire que le sien
    assert _liste(base, ev, MAYBE)["lecteur"] is True
    assert (liste[1]["kind"], liste[1]["nom"], liste[1]["format"]) == ("travail", "Premier", FORMAT)
    assert liste[1]["taille"] == len(corps) and liste[1]["sha256"] == premier["sha256"]
    assert datetime.fromisoformat(liste[1]["le"]) == base.depots[uuid.UUID(premier["id"])].updated_at
    assert "keys" not in json.dumps(liste)
    # Le déposant se reconnaît.
    assert [d["mien"] for d in _lister(base, ev, P1)] == [False, True]

    # Il lit aussi le contenu : les octets d'origine, en `application/json`.
    lu = _lire(base, uuid.UUID(premier["id"]), MAYBE)
    assert lu.status_code == 200 and lu.body == corps and lu.media_type == "application/json"

    # Un `absent`, une personne sans réponse : ni liste ni contenu.
    for user in (ABSENT, SANS):
        _refus(lambda: _lister(base, ev, user), 403, "Réservé aux inscrits de la mission")
        _refus(lambda: _lire(base, uuid.UUID(premier["id"]), user), 403, "Réservé aux inscrits de la mission")
    # Un administrateur non inscrit (responsable) : la liste, avec `lecteur` faux ; jamais le contenu.
    assert _liste(base, ev, ADMIN)["lecteur"] is False and len(_lister(base, ev, ADMIN)) == 2
    _refus(lambda: _lire(base, uuid.UUID(premier["id"]), ADMIN), 403, "Réservé aux inscrits de la mission")


def test_lire_etag_304(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    corps = _travail("avec ETag")
    _, rendu = _deposer(base, ev, P1, corps)
    depot_id, etag = uuid.UUID(rendu["id"]), f'"{rendu["sha256"]}"'

    lu = _lire(base, depot_id, P2)
    assert lu.status_code == 200 and lu.body == corps
    assert lu.headers["etag"] == etag == f'"{hashlib.sha256(corps).hexdigest()}"'
    assert lu.headers["cache-control"] == "private, no-cache"

    # `If-None-Match` égal : 304, sans corps, avec le même `ETag` ; une liste et la forme faible passent aussi.
    for valeur in (etag, f'W/{etag}', f'"autre", {etag}', "*"):
        conditionnel = _lire(base, depot_id, P2, entetes=[("If-None-Match", valeur)])
        assert conditionnel.status_code == 304 and conditionnel.body == b""
        assert conditionnel.headers["etag"] == etag and conditionnel.headers["cache-control"] == "private, no-cache"
    # Un autre `ETag` : le contenu entier ; et le droit se contrôle avant l'`ETag`.
    assert _lire(base, depot_id, P2, entetes=[("If-None-Match", '"autre"')]).status_code == 200
    _refus(lambda: _lire(base, depot_id, SANS, entetes=[("If-None-Match", etag)]), 403,
           "Réservé aux inscrits de la mission")
    # Le dépôt remplacé change d'`ETag`.
    _, remplace = _deposer(base, ev, P1, _travail("changé"))
    assert _lire(base, depot_id, P2).headers["etag"] == f'"{remplace["sha256"]}"' != etag

    # L'`ETag` du 200 est celui des octets servis, pas celui de la ligne (un renommage en retard) ; le 304 se décide
    # contre la ligne.
    autre = _travail("fichier en avance sur sa ligne")
    (tmp_path / "depots" / f"{depot_id}.json.gz").write_bytes(gzip.compress(autre))
    lu = _lire(base, depot_id, P2)
    assert lu.body == autre and lu.headers["etag"] == f'"{hashlib.sha256(autre).hexdigest()}"'
    assert _lire(base, depot_id, P2, entetes=[("If-None-Match", f'"{remplace["sha256"]}"')]).status_code == 304

    # Un fichier illisible, ou absent : 404 « Dépôt introuvable », jamais 500.
    (tmp_path / "depots" / f"{depot_id}.json.gz").write_bytes(b"ceci n'est pas du gzip")
    _refus(lambda: _lire(base, depot_id, P2), 404, "Dépôt introuvable")
    (tmp_path / "depots" / f"{depot_id}.json.gz").write_bytes(gzip.compress(autre)[:-9])
    _refus(lambda: _lire(base, depot_id, P2), 404, "Dépôt introuvable")
    (tmp_path / "depots" / f"{depot_id}.json.gz").unlink()
    _refus(lambda: _lire(base, depot_id, P2), 404, "Dépôt introuvable")


# --- 12 à 14 : le retrait, le signal, la purge -------------------------------------------------


def test_retirer(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    _, rendu = _deposer(base, ev, P1, _travail())
    depot_id = uuid.UUID(rendu["id"])

    # Un autre `present` (P2 n'est pas responsable), un `maybe`, une personne sans réponse : 403, rien ne bouge.
    # (L'administrateur non inscrit, lui, retire : `test_responsable_retire`.)
    for user in (P2, MAYBE, SANS):
        _refus(lambda: _retirer(base, depot_id, user), 403, "Réservé au déposant et aux responsables de la mission")
    assert list(base.depots) == [depot_id] and len(_fichiers(tmp_path)) == 1

    # Le déposant : 204 (aucun corps), la ligne et le fichier partis.
    assert _retirer(base, depot_id, P1) is None
    assert base.depots == {} and _fichiers(tmp_path) == []
    _refus(lambda: _retirer(base, depot_id, P1), 404, "Dépôt introuvable")
    # Le pilote peut redéposer : un dépôt neuf (201), pas un remplacement.
    assert _deposer(base, ev, P1, _travail())[0] == 201


def test_invalidate_sans_contenu(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    _, rendu = _deposer(base, ev, P1, _travail("secret du pilote"), nom="Nom du travail")
    depot_id = uuid.UUID(rendu["id"])
    _deposer(base, ev, P1, _travail("secret remplacé"), nom="Nom remplacé")
    _retirer(base, depot_id, P1)

    attendu = ("depots", str(ev.id), OCC.isoformat())
    assert [s[0] for s in signaux] == [attendu] * 3 and all(s[1] == {} for s in signaux)
    # Après le commit : rien n'attend plus d'être écrit, et la base est dans son état final.
    assert [(s[2], s[4]) for s in signaux] == [(1, 0), (2, 0), (3, 0)]
    assert [s[3] for s in signaux] == [{depot_id}, {depot_id}, set()]
    # Un signal, jamais un nom ni un contenu.
    texte = json.dumps(signaux, default=str)
    for interdit in ("secret", "Nom du travail", "Nom remplacé", FORMAT, "Kestrel", rendu["sha256"]):
        assert interdit not in texte


def test_purge(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    dossier = tmp_path / "depots"

    def pose(jour):
        ligne = Depot(id=uuid.uuid4(), event_id=ev.id, occ_date=jour, profile_id=int(P1["id"]), kind="travail",
                      nom="x", format=FORMAT, taille=1, sha256="0" * 64)
        base.depots[ligne.id] = ligne
        ecrire(dossier / f"{ligne.id}.json.gz")
        return ligne

    def ecrire(chemin):
        chemin.parent.mkdir(parents=True, exist_ok=True)
        chemin.write_bytes(gzip.compress(b"{}"))

    echu, limite, hier, futur = (pose(AUJOURDHUI - timedelta(days=n)) for n in (31, 30, 1, -3))
    orphelin = dossier / f"{uuid.uuid4()}.json.gz"        # la cascade d'un évènement supprimé : sa ligne n'est plus
    ecrire(orphelin)
    temporaire = dossier / "_tmp" / f"{uuid.uuid4().hex}.tmp"   # un dépôt en cours : le récent ne se touche pas
    ecrire(temporaire)
    reste = dossier / "_tmp" / f"{uuid.uuid4().hex}.tmp"        # un reste de plus de 24 h : effacé
    ecrire(reste)
    vieux = time.time() - 25 * 3600
    os.utime(reste, (vieux, vieux))
    etranger = dossier / "notes.txt"                      # ce qui n'est pas un fichier de dépôt reste
    etranger.write_text("à moi")

    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI)) == (1, 1)
    assert set(base.depots) == {limite.id, hier.id, futur.id}   # J−31 effacé, J−30 gardé
    assert not (dossier / f"{echu.id}.json.gz").exists() and not orphelin.exists()
    assert all((dossier / f"{d.id}.json.gz").exists() for d in (limite, hier, futur))
    assert temporaire.exists() and etranger.exists() and not reste.exists()
    # Rejouée le lendemain : J−30 est devenu J−31.
    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI + timedelta(days=1))) == (1, 0)
    assert set(base.depots) == {hier.id, futur.id} and not (dossier / f"{limite.id}.json.gz").exists()
    # Rejouée sans rien à faire.
    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI + timedelta(days=1))) == (0, 0)


# --- 15 : les dépôts simultanés ---------------------------------------------------------------


def _ralentir_premier_renommage(monkeypatch):
    """Une doublure de `_finaliser` : le premier renommage attend 0,3 s (dans son fil) avant de s'exécuter, après le commit
    de sa ligne -- le temps à un second dépôt de passer, s'il n'est pas retenu. Le code livré n'est pas touché."""
    reel, appels = depots._finaliser, []

    def lent(tmp, depot_id):
        appels.append(depot_id)
        if len(appels) == 1:
            time.sleep(0.3)
        return reel(tmp, depot_id)

    monkeypatch.setattr(depots, "_finaliser", lent)


def _requete_de(base, ev, corps):
    return depots.deposer(_requete(corps), ev.id, OCC, "travail", "Sortie du soir", P1, base)


def test_depots_concurrents(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    _ralentir_premier_renommage(monkeypatch)
    a, b = _travail("premier"), _travail("second")

    async def deux_depots():
        return await asyncio.gather(_requete_de(base, ev, a), _requete_de(base, ev, b))

    reponses = asyncio.run(deux_depots())
    assert sorted(r.status_code for r in reponses) == [200, 201]
    (ligne,) = base.depots.values()
    (fichier,) = _fichiers(tmp_path)
    assert fichier.name == f"{ligne.id}.json.gz" and _temporaires(tmp_path) == []
    # Le fichier est celui dont la ligne porte l'empreinte (sans le verrou, le renommage ralenti l'écrasait).
    assert hashlib.sha256(gzip.decompress(fichier.read_bytes())).hexdigest() == ligne.sha256

    # Un dépôt et un retrait simultanés du même pilote : ni 500, ni fichier sans ligne.
    for premier_le_depot in (True, False):
        monkeypatch.undo()
        base, ev, _, _ = _monde(monkeypatch, tmp_path / ("x" if premier_le_depot else "y"))
        _, rendu = _deposer(base, ev, P1, _travail("initial"))
        _ralentir_premier_renommage(monkeypatch)
        depot_id = uuid.UUID(rendu["id"])

        async def depot_et_retrait():
            gestes = [_requete_de(base, ev, _travail("remplace")), depots.retirer_depot(depot_id, P1, base)]
            return await asyncio.gather(*(gestes if premier_le_depot else gestes[::-1]), return_exceptions=True)

        for r in asyncio.run(depot_et_retrait()):
            assert not isinstance(r, BaseException) or (isinstance(r, HTTPException) and r.status_code == 404), r
        dossier = tmp_path / ("x" if premier_le_depot else "y")
        sur_disque = {f.name[: -len(".json.gz")] for f in (dossier / "depots").glob("*.json.gz")}
        assert sur_disque == {str(i) for i in base.depots}
        assert not list((dossier / "depots" / "_tmp").glob("*"))

    # Deux retraits simultanés : l'un efface, l'autre relit la ligne sous le verrou et trouve « introuvable ».
    _, rendu = _deposer(base, ev, P1, _travail("à retirer deux fois"))
    depot_id = uuid.UUID(rendu["id"])

    async def deux_retraits():
        return await asyncio.gather(depots.retirer_depot(depot_id, P1, base),
                                    depots.retirer_depot(depot_id, P1, base), return_exceptions=True)

    gagne, perd = asyncio.run(deux_retraits())
    assert gagne is None and isinstance(perd, HTTPException) and perd.status_code == 404


# --- 16 à 22 : « Prévenir la mission » --------------------------------------------------------

DEBUT = 1796929200   # le 10 décembre 2026, 19 h UTC : `<t:…:F>` du message
R_INCONNU = "910000000000000099"
SALON_INCONNU = "920000000000000099"


def _monde_prevenir(monkeypatch, tmp_path, *, prive=False, titre="Sortie", nom="Sortie du soir", deposants=(P1,)):
    """Le monde des dépôts, le bot configuré et un faux serveur Discord : trois salons (le troisième retire
    `MENTION_EVERYONE` au bot), des rôles (un non mentionnable que seul `MENTION_EVERYONE` du bot rend proposé).
    Rend (base, évènement, Discord, {pilote -> identifiant de son dépôt})."""
    base, ev, _, _ = _monde(monkeypatch, tmp_path, prive=prive, titre=titre)
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-factice")
    monkeypatch.setattr(settings, "BASE_URL", "https://rr.example.org/")
    monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", C_PUBLIC)
    monkeypatch.setattr(settings, "DISCORD_PRIVATE_CHANNEL_ID", C_PRIVE)
    s = serveur([
        role(R_BOT, "Bot", MENTION_EVERYONE, managed=True),
        role(R_GERE, "Integration", managed=True, mentionable=True),
        role(R_A, "Alpha", mentionable=True),
        role(R_FERME, "Officiers"),
        role(R_ESCADRILLE, "Escadrille test", mentionable=True),
    ])
    salons = [
        salon(C_PUBLIC, "general", position=0),
        salon(C_PRIVE, "prive", position=1),
        salon(C_SANS_TOUS, "sans-mention", position=2, overwrites=[overwrite(R_BOT, deny=MENTION_EVERYONE)]),
    ]
    membres = {BOT_ID: membre(BOT_ID, [R_BOT])}
    membres.update({u["id"]: membre(u["id"]) for u in deposants})
    faux = monde_discord(monkeypatch, s, salons, membres)
    deposes = {}
    for u in deposants:
        _, rendu = _deposer(base, ev, u, _travail(), nom=nom)
        deposes[u["id"]] = uuid.UUID(rendu["id"])
    return base, ev, faux, deposes


def test_prevenir_choix_et_defauts(monkeypatch, tmp_path):
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path)
    depot_id = deposes[P1["id"]]
    base.role_escadrille = R_ESCADRILLE
    rendu = _choix(base, P1, depot_id)
    assert set(rendu) == {"salons", "roles", "salon", "role"}
    assert rendu["salons"] == [{"id": C_PUBLIC, "nom": "general"}, {"id": C_PRIVE, "nom": "prive"},
                               {"id": C_SANS_TOUS, "nom": "sans-mention"}]
    # Le bot a `MENTION_EVERYONE` : le rôle non mentionnable est proposé ; `@everyone` et le rôle géré non.
    assert [r["nom"] for r in rendu["roles"]] == ["Alpha", "Escadrille test", "Officiers"]
    assert rendu["salon"] == C_PUBLIC and rendu["role"] == R_ESCADRILLE
    assert faux.messages == []                                   # lire ne poste rien

    # Un rôle d'escadrille hors de la liste (un rôle géré, un inconnu, aucun) : `null`.
    for hors in (R_GERE, R_INCONNU, SERVEUR_ID, None):
        base.role_escadrille = hors
        assert _choix(base, P1, depot_id)["role"] is None
    # Un salon par défaut que le bot ne propose pas : `null`.
    monkeypatch.setattr(settings, "DISCORD_NOTIFY_CHANNEL_ID", SALON_INCONNU)
    assert _choix(base, P1, depot_id)["salon"] is None

    # Un évènement privé : le salon des réponses privées.
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path / "prive", prive=True)
    assert _choix(base, P1, deposes[P1["id"]])["salon"] == C_PRIVE


def test_prevenir_envoie(monkeypatch, tmp_path):
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path, nom="Sortie du soir", titre="Sortie")
    depot_id = deposes[P1["id"]]
    assert _prevenir(base, P1, depot_id, C_PUBLIC, R_A) == {"message_id": "930000000000000001"}
    (chemin, corps), = faux.messages
    assert chemin == f"/channels/{C_PUBLIC}/messages"
    assert corps == {
        "content": (
            f"<@&{R_A}> — **Kestrel** a partagé un travail Mission Plan pour **Sortie**, le <t:{DEBUT}:F> : "
            "« Sortie du soir »\n"
            f"https://rr.example.org/outils/mission-plan/?partage={depot_id}\n"
            "-# Lien réservé aux inscrits de la mission, connectés à la Ready Room."),
        "allowed_mentions": {"parse": [], "roles": [R_A]},
        "flags": 4,
    }
    # Le message est le seul appel d'écriture ; en base, seule la ligne qui le garde s'ajoute (le dépôt, puis elle).
    assert [m for m, _, _ in faux.appels if m != "GET"] == ["POST"] and base.commits == 2
    assert [(m.depot_id, m.salon_id, m.message_id) for m in base.messages] == [
        (depot_id, C_PUBLIC, "930000000000000001")]

    # Sans rôle : aucune mention, le préfixe n'existe pas.
    depots._prevenus.clear()
    assert _prevenir(base, P1, depot_id, C_PRIVE, None) == {"message_id": "930000000000000001"}
    chemin, corps = faux.messages[1]
    assert chemin == f"/channels/{C_PRIVE}/messages"
    assert corps["allowed_mentions"] == {"parse": []} and corps["flags"] == 4 and set(corps) == {
        "content", "allowed_mentions", "flags"}
    assert "<@&" not in corps["content"] and corps["content"].startswith("**Kestrel** a partagé")
    assert len(faux.messages) == 2


def test_prevenir_nettoie(monkeypatch, tmp_path):
    base, ev, faux, deposes = _monde_prevenir(
        monkeypatch, tmp_path, nom="@everyone <@&1> **x**\nligne", titre="@here <#2> `y` ~z~ |w| _v_")
    _prevenir(base, P1, deposes[P1["id"]])
    contenu = faux.messages[0][1]["content"]
    lignes = contenu.split("\n")
    assert len(lignes) == 3 and lignes[1].startswith("https://") and lignes[2].startswith("-# ")
    assert "ligne »" in lignes[0]                                  # le retour à la ligne est devenu une espace
    assert "@everyone" not in contenu and "@​everyone" in contenu
    assert "@here" not in contenu and "@​here" in contenu
    assert "<@&1>" not in contenu and "<#2>" not in contenu
    assert "‹@​&1›" in contenu                       # `<` et `>` remplacés
    assert "**x**" not in contenu and "\\*\\*x\\*\\*" in contenu
    assert "\\`y\\` \\~z\\~ \\|w\\| \\_v\\_" in contenu
    # Seul le gras du message lui-même reste : celui du pilote et celui du titre.
    assert lignes[0].count("**") == 4

    # La coupe à 120 caractères, après nettoyage ; une barre inverse seule ne reste pas au bout de la coupe.
    depots._prevenus.clear()
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path / "long", nom="a" + "*" * 119)
    _prevenir(base, P1, deposes[P1["id"]])
    nom = faux.messages[0][1]["content"].split("« ")[1].split(" »")[0]
    assert nom == "a" + "\\*" * 59 and len(nom) <= 120
    assert depots._texte_sur("x" * 300) == "x" * 120
    assert depots._texte_sur(None) == ""

    # Un nom qui ressemble à un lien masqué ressort échappé : Discord n'en fait pas un lien.
    depots._prevenus.clear()
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path / "lien", nom="[x](https://exemple.invalid)")
    _prevenir(base, P1, deposes[P1["id"]])
    contenu = faux.messages[0][1]["content"]
    assert "\\[x\\]\\(https://exemple.invalid\\)" in contenu and "[x](" not in contenu
    assert depots._texte_sur("\\" * 121) == "\\" * 120


def test_prevenir_hors_liste_422(monkeypatch, tmp_path):
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path)
    depot_id = deposes[P1["id"]]
    _refus(lambda: _prevenir(base, P1, depot_id, SALON_INCONNU), 422, "Salon non disponible")
    _refus(lambda: _prevenir(base, P1, depot_id, C_PUBLIC, R_INCONNU), 422, "Rôle non disponible")
    _refus(lambda: _prevenir(base, P1, depot_id, C_PUBLIC, R_GERE), 422, "Rôle non disponible")        # un rôle géré
    _refus(lambda: _prevenir(base, P1, depot_id, C_PUBLIC, SERVEUR_ID), 422, "Rôle non disponible")    # `@everyone`
    # Un rôle non mentionnable, dans un salon où le bot n'a pas `MENTION_EVERYONE` : refusé…
    _refus(lambda: _prevenir(base, P1, depot_id, C_SANS_TOUS, R_FERME), 422, "Rôle non disponible")
    assert faux.messages == [] and depots._prevenus == {}
    # … et accepté dans un salon où il l'a ; un rôle mentionnable passe aussi dans le salon qui le lui retire.
    _prevenir(base, P1, depot_id, C_PUBLIC, R_FERME)
    depots._prevenus.clear()
    _prevenir(base, P1, depot_id, C_SANS_TOUS, R_A)
    assert [c for c, _ in faux.messages] == [f"/channels/{C_PUBLIC}/messages", f"/channels/{C_SANS_TOUS}/messages"]


def test_prevenir_pas_deposant_403(monkeypatch, tmp_path):
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path, deposants=(P1, P2))
    depot_id = deposes[P1["id"]]
    texte = "Réservé à celui qui a déposé ce travail"
    for autre in (P2, MAYBE, ADMIN):     # un autre présent, un peut-être, un administrateur non inscrit
        _refus(lambda: _choix(base, autre, depot_id), 403, texte)
        _refus(lambda: _prevenir(base, autre, depot_id), 403, texte)
    assert faux.messages == [] and faux.appels == [] and depots._prevenus == {}
    # Le déposant, lui, passe.
    assert _choix(base, P1, depot_id)["salons"]


def test_prevenir_delai_429(monkeypatch, tmp_path):
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path, deposants=(P1, P2))
    horloge = {"t": 1000.0}
    monkeypatch.setattr(depots, "time", SimpleNamespace(monotonic=lambda: horloge["t"], time=time.time))
    depot_id = deposes[P1["id"]]
    _prevenir(base, P1, depot_id)
    assert len(faux.messages) == 1

    # Moins de 900 s plus tard : 429, rien d'envoyé, et le délai se teste avant toute lecture de Discord.
    horloge["t"] = 1899.0
    lectures = len(faux.appels)
    _refus(lambda: _prevenir(base, P1, depot_id), 429, "Mission déjà prévenue il y a moins de 15 minutes.")
    assert len(faux.messages) == 1 and len(faux.appels) == lectures
    # Le délai est celui du travail : le dépôt d'un autre pilote n'est pas retenu.
    _prevenir(base, P2, deposes[P2["id"]])
    assert len(faux.messages) == 2

    # Après 900 s : envoyé.
    horloge["t"] = 1900.0
    _prevenir(base, P1, depot_id)
    assert len(faux.messages) == 3

    # Un envoi à la fois par travail : un travail « en cours » reçoit le même 429, sans envoi ni lecture de Discord.
    depots._en_cours.add(depot_id)
    lectures = len(faux.appels)
    _refus(lambda: _prevenir(base, P1, deposes[P1["id"]]), 429, "Mission déjà prévenue il y a moins de 15 minutes.")
    assert len(faux.messages) == 3 and len(faux.appels) == lectures
    depots._en_cours.discard(depot_id)
    assert depots._en_cours == set()                       # vide après un envoi réussi…
    horloge["t"] = 2800.0
    _prevenir(base, P1, depot_id)
    assert depots._en_cours == set() and len(faux.messages) == 4

    # Un envoi que Discord refuse n'arme pas le délai : le travail jamais prévenu se renvoie aussitôt.
    base2, ev2, faux2, deposes2 = _monde_prevenir(monkeypatch, tmp_path / "refus", deposants=(P1,))
    depots._prevenus.clear()
    faux2.envoi = Reponse(403, {"code": 50013, "message": "Missing Permissions"})
    depot2 = deposes2[P1["id"]]
    with pytest.raises(HTTPException) as e:
        _prevenir(base2, P1, depot2)
    assert e.value.status_code == 502 and depots._prevenus == {} and depots._en_cours == set()   # … et après un refus
    faux2.envoi = Reponse(200, {"id": "930000000000000002"})
    assert _prevenir(base2, P1, depot2) == {"message_id": "930000000000000002"}
    assert len(faux2.messages) == 2 and depot2 in depots._prevenus


def test_prevenir_discord_indisponible(monkeypatch, tmp_path):
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path)
    depot_id = deposes[P1["id"]]

    # Sans jeton : 503 sur les deux routes, aucun appel à Discord.
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "")
    _refus(lambda: _choix(base, P1, depot_id), 503, "Le bot Discord n'est pas configuré.")
    _refus(lambda: _prevenir(base, P1, depot_id), 503, "Le bot Discord n'est pas configuré.")
    assert faux.appels == []
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-factice")

    # `_bot_request` rend `None` : 502, sur la lecture comme sur l'envoi.
    ne_repond_pas = "Discord ne répond pas, réessayez plus tard."
    faux.indisponible = True
    _refus(lambda: _choix(base, P1, depot_id), 502, ne_repond_pas)
    _refus(lambda: _prevenir(base, P1, depot_id), 502, ne_repond_pas)
    faux.indisponible = False
    faux.envoi = None
    _refus(lambda: _prevenir(base, P1, depot_id), 502, ne_repond_pas)

    # Discord refuse le message : 502 avec sa raison.
    faux.envoi = Reponse(403, {"code": 50013, "message": "Missing Permissions"})
    _refus(lambda: _prevenir(base, P1, depot_id), 502,
           "Discord a refusé le message (statut 403, code 50013 : Missing Permissions).")
    faux.envoi = Reponse(500, ValueError("pas du JSON"))
    _refus(lambda: _prevenir(base, P1, depot_id), 502, "Discord a refusé le message (statut 500).")

    # Aucun délai armé, aucun message posté.
    assert depots._prevenus == {}


# --- 23 à 27 : « Supprimer un partage » ------------------------------------------------------


def _suivre_taches(monkeypatch) -> list:
    """Les tâches de fond que `taches.lancer` crée pendant le test : `asyncio.run` annule celles qui restent à la fin de
    son appel, donc `_jouer` les attend."""
    lancees: list = []
    reel = taches.lancer

    def lancer(coroutine):
        tache = reel(coroutine)
        lancees.append(tache)
        return tache

    monkeypatch.setattr(taches, "lancer", lancer)
    return lancees


def _jouer(coroutine, lancees):
    """Joue la coroutine, puis attend les tâches de fond qu'elle a lancées (l'effacement des messages sur Discord)."""
    async def geste():
        debut = len(lancees)   # les tâches d'un appel précédent appartiennent à une boucle déjà fermée
        resultat = await coroutine
        if lancees[debut:]:
            await asyncio.gather(*lancees[debut:])
        return resultat

    return asyncio.run(geste())


def _effaces(faux) -> list:
    return [a for a in faux.appels if a[0] == "DELETE"]


def test_responsable_liste_sans_ouvrir(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    _, d1 = _deposer(base, ev, P1, _travail("celui du créateur"), nom="Premier")
    _, d2 = _deposer(base, ev, P2, _travail("celui de P2"), nom="Second")

    # Un administrateur non inscrit : la liste en 200, `lecteur` faux, il retire tout, rien n'est à lui, jamais le contenu.
    rendu = _liste(base, ev, ADMIN)
    assert set(rendu) == {"depots", "lecteur"} and rendu["lecteur"] is False
    assert [d["id"] for d in rendu["depots"]] == [d2["id"], d1["id"]]
    assert [d["peut_retirer"] for d in rendu["depots"]] == [True, True]
    assert [d["mien"] for d in rendu["depots"]] == [False, False]
    assert "keys" not in json.dumps(rendu)
    for depot in (d1, d2):
        _refus(lambda: _lire(base, uuid.UUID(depot["id"]), ADMIN), 403, "Réservé aux inscrits de la mission")

    # P1, inscrit et créateur de l'évènement : `lecteur` vrai, il retire le sien et celui de P2.
    rendu = _liste(base, ev, P1)
    assert rendu["lecteur"] is True
    assert {d["id"]: (d["mien"], d["peut_retirer"]) for d in rendu["depots"]} == {
        d1["id"]: (True, True), d2["id"]: (False, True)}

    # P2, inscrit et non responsable : le sien seul.
    rendu = _liste(base, ev, P2)
    assert rendu["lecteur"] is True
    assert {d["id"]: (d["mien"], d["peut_retirer"]) for d in rendu["depots"]} == {
        d1["id"]: (False, False), d2["id"]: (True, True)}

    # Un non-inscrit qui n'est pas responsable : 403, comme avant ; un invité aussi, sans lire aucun droit.
    for user in (SANS, ABSENT, INVITE):
        _refus(lambda: _lister(base, ev, user), 403, "Réservé aux inscrits de la mission")
    # Un chef d'escadrille non inscrit voit la liste, lui aussi.
    base.appartient(CHEF, "leader")
    assert _liste(base, ev, CHEF)["lecteur"] is False and len(_lister(base, ev, CHEF)) == 2


def test_responsable_retire(monkeypatch, tmp_path):
    texte = "Réservé au déposant et aux responsables de la mission"

    # Les responsables : chacun retire le travail de P2 (204), sur un évènement neuf.
    cas = [
        ("createur", CREATEUR, CREATEUR, lambda b: None),                      # le créateur de l'évènement, non inscrit
        ("editeur", EDITEUR, P1, lambda b: b.roles_edit_any.add(R_EDIT)),      # `event.edit_any` par son rôle
        ("chef", CHEF, P1, lambda b: b.appartient(CHEF, "leader")),
        ("adjoint", ADJOINT, P1, lambda b: b.appartient(ADJOINT, "deputy")),
        ("admin", ADMIN, P1, lambda b: None),
    ]
    for nom, agissant, createur, pose in cas:
        base, ev, signaux, _ = _monde(monkeypatch, tmp_path / nom, createur=createur)
        pose(base)
        assert base.reponses.get((ev.id, OCC, int(agissant["id"]))) is None     # il n'est pas inscrit
        _, rendu = _deposer(base, ev, P2, _travail(nom), nom=nom)
        depot_id = uuid.UUID(rendu["id"])
        signaux.clear()
        assert _retirer(base, depot_id, agissant) is None, nom
        assert base.depots == {} and _fichiers(tmp_path / nom) == [] and len(signaux) == 1, nom

    # Les refus : rien ne bouge.
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path / "refus")
    base.repondre(ev, P3, "present")
    base.appartient(MEMBRE_ESC, "member")
    base.appartient(CHEF_INACTIF, "leader", statut="archive")
    base.appartient(ADJOINT_CLOS, "deputy", close=True)
    _, rendu = _deposer(base, ev, P2, _travail("celui de P2"))
    depot_id = uuid.UUID(rendu["id"])
    signaux.clear()
    # Un invité n'est jamais responsable, même si son identifiant est celui d'un administrateur ou d'un chef : la garde
    # `est_invite` passe avant tout (sans elle, ces deux cas retireraient).
    invite_admin = {**INVITE, "id": ADMIN["id"]}
    invite_chef = {**INVITE, "id": CHEF["id"]}
    base.appartient(CHEF, "leader")
    for refuse in (P3, MEMBRE_ESC, CHEF_INACTIF, ADJOINT_CLOS, INVITE, invite_admin, invite_chef):
        _refus(lambda: _retirer(base, depot_id, refuse), 403, texte)
    assert list(base.depots) == [depot_id] and len(_fichiers(tmp_path / "refus")) == 1 and signaux == []
    # Un travail introuvable : le 404 passe avant le droit, pour un responsable aussi.
    _refus(lambda: _retirer(base, uuid.uuid4(), ADMIN), 404, "Dépôt introuvable")
    assert _retirer(base, depot_id, P2) is None   # le déposant retire toujours le sien


def test_retrait_efface_messages(monkeypatch, tmp_path):
    lancees = _suivre_taches(monkeypatch)
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path, deposants=(P1, P2))
    horloge = {"t": 1000.0}
    monkeypatch.setattr(depots, "time", SimpleNamespace(monotonic=lambda: horloge["t"], time=time.time))

    def envoyer(user, depot_id, salon, message_id):
        faux.envoi = Reponse(200, {"id": message_id})
        horloge["t"] += depots.DELAI_PREVENIR_S
        _prevenir(base, user, depot_id, salon)

    dep2, dep1 = deposes[P2["id"]], deposes[P1["id"]]
    envoyer(P2, dep2, C_PUBLIC, "930000000000000011")
    envoyer(P2, dep2, C_PRIVE, "930000000000000012")
    envoyer(P1, dep1, C_PUBLIC, "930000000000000013")
    assert [(m.depot_id, m.salon_id, m.message_id) for m in base.messages] == [
        (dep2, C_PUBLIC, "930000000000000011"), (dep2, C_PRIVE, "930000000000000012"),
        (dep1, C_PUBLIC, "930000000000000013")]

    # Un responsable non inscrit retire le travail de P2 : 204, puis exactement deux `DELETE`, les bonnes paires.
    assert _jouer(depots.retirer_depot(dep2, ADMIN, base), lancees) is None
    assert faux.effaces == [f"/channels/{C_PUBLIC}/messages/930000000000000011",
                            f"/channels/{C_PRIVE}/messages/930000000000000012"]
    assert len(_effaces(faux)) == 2
    # Le travail de P1 et son message ne sont pas touchés.
    assert list(base.depots) == [dep1] and [m.message_id for m in base.messages] == ["930000000000000013"]

    # Discord refuse d'effacer (403) : le retrait rend 204 quand même, le travail est parti.
    _, rendu = _deposer(base, ev, P2, _travail("à retirer sous refus"))
    dep3 = uuid.UUID(rendu["id"])
    envoyer(P2, dep3, C_PUBLIC, "930000000000000021")
    faux.effacement = Reponse(403, {"code": 50013, "message": "Missing Permissions"})
    avant = len(_effaces(faux))
    assert _jouer(depots.retirer_depot(dep3, ADMIN, base), lancees) is None
    assert len(_effaces(faux)) == avant + 1 and dep3 not in base.depots
    assert [m.message_id for m in base.messages] == ["930000000000000013"]

    # Le déposant retire aussi le sien, et efface le sien (Discord de nouveau d'accord).
    faux.effacement = Reponse(204)
    assert _jouer(depots.retirer_depot(dep1, P1, base), lancees) is None
    assert faux.effaces[-1] == f"/channels/{C_PUBLIC}/messages/930000000000000013" and base.messages == []

    # Un retrait sans message ne touche pas Discord.
    _, rendu = _deposer(base, ev, P2, _travail("sans message"))
    avant = len(_effaces(faux))
    assert _jouer(depots.retirer_depot(uuid.UUID(rendu["id"]), ADMIN, base), lancees) is None
    assert len(_effaces(faux)) == avant

    # Sans jeton : 204, aucun `DELETE` tenté.
    _, rendu = _deposer(base, ev, P2, _travail("sans jeton"))
    dep4 = uuid.UUID(rendu["id"])
    envoyer(P2, dep4, C_PUBLIC, "930000000000000031")
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "")
    avant = len(_effaces(faux))
    assert _jouer(depots.retirer_depot(dep4, ADMIN, base), lancees) is None
    assert len(_effaces(faux)) == avant and dep4 not in base.depots


def test_prevenir_garde_message(monkeypatch, tmp_path):
    lancees = _suivre_taches(monkeypatch)
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path)
    depot_id = deposes[P1["id"]]

    def prevenir():
        depots._prevenus.clear()
        corps = depots._PrevenirCorps(salon_id=C_PUBLIC, role_id=None)
        return _jouer(depots.prevenir(depot_id, corps, P1, base), lancees)

    # Un envoi réussi : une ligne, le travail, le salon, le message que Discord a rendu.
    assert prevenir() == {"message_id": "930000000000000001"}
    assert [(m.depot_id, m.salon_id, m.message_id) for m in base.messages] == [
        (depot_id, C_PUBLIC, "930000000000000001")]

    # Une réponse de Discord sans `id` : aucune ligne de plus (le message part quand même).
    for sans_id in (Reponse(200, {}), Reponse(200, {"id": None}), Reponse(200, ValueError("pas du JSON"))):
        faux.envoi = sans_id
        assert prevenir() == {"message_id": ""}
    assert len(base.messages) == 1 and len(faux.messages) == 4

    # Un envoi refusé (403) : 502, aucune ligne.
    faux.envoi = Reponse(403, {"code": 50013, "message": "Missing Permissions"})
    with pytest.raises(HTTPException) as e:
        prevenir()
    assert e.value.status_code == 502 and len(base.messages) == 1

    # L'insertion du message se fait sous le verrou du déposant (celui que le retrait tient de la lecture des paires au
    # commit) : verrou tenu, Discord reçoit le message mais la ligne attend ; le verrou relâché, la ligne est posée.
    faux.envoi = Reponse(200, {"id": "930000000000000042"})
    avant_lignes, avant_envois = len(base.messages), len(faux.messages)

    async def sous_verrou():
        depots._prevenus.clear()
        corps = depots._PrevenirCorps(salon_id=C_PUBLIC, role_id=None)
        async with depots._verrou(ev.id, OCC, int(P1["id"])):
            tache = asyncio.ensure_future(depots.prevenir(depot_id, corps, P1, base))
            for _ in range(200):
                await asyncio.sleep(0)
            assert not tache.done() and len(faux.messages) == avant_envois + 1   # envoyé, hors du verrou
            assert len(base.messages) == avant_lignes                               # mais pas encore écrit
        return await tache

    assert asyncio.run(sous_verrou()) == {"message_id": "930000000000000042"}
    assert len(base.messages) == avant_lignes + 1 and base.messages[-1].message_id == "930000000000000042"

    # La course : le travail a été retiré entre l'envoi et l'écriture (la clé étrangère refuse la ligne). La route rend
    # 200 avec le `message_id`, aucune ligne ne reste, et le message qu'on vient de poster est effacé.
    faux.envoi = Reponse(200, {"id": "930000000000000041"})
    base.fk_refuse = True
    assert prevenir() == {"message_id": "930000000000000041"}
    assert len(base.messages) == avant_lignes + 1 and base.ajouts == []
    assert faux.effaces == [f"/channels/{C_PUBLIC}/messages/930000000000000041"]


def test_purge_efface_messages(monkeypatch, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="app.depots")
    base, ev, faux, deposes = _monde_prevenir(monkeypatch, tmp_path, deposants=())
    dossier = tmp_path / "depots"

    def pose(jour, *messages):
        ligne = Depot(id=uuid.uuid4(), event_id=ev.id, occ_date=jour, profile_id=int(P1["id"]), kind="travail",
                      nom="x", format=FORMAT, taille=1, sha256="0" * 64)
        base.depots[ligne.id] = ligne
        dossier.mkdir(parents=True, exist_ok=True)
        (dossier / f"{ligne.id}.json.gz").write_bytes(gzip.compress(b"{}"))
        for salon_id, message_id in messages:
            base.messages.append(DepotMessage(id=uuid.uuid4(), depot_id=ligne.id, salon_id=salon_id,
                                              message_id=message_id))
        return ligne

    echu = pose(AUJOURDHUI - timedelta(days=31), (C_PUBLIC, "930000000000000051"), (C_PRIVE, "930000000000000052"))
    garde = pose(AUJOURDHUI - timedelta(days=30), (C_PUBLIC, "930000000000000053"))

    # Les deux messages du travail échu s'effacent, pas celui du travail gardé ; la valeur de retour ne change pas.
    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI)) == (1, 0)
    assert "2 message(s) Discord soumis à l'effacement" in caplog.messages[-1]   # le compte du journal
    assert faux.effaces == [f"/channels/{C_PUBLIC}/messages/930000000000000051",
                            f"/channels/{C_PRIVE}/messages/930000000000000052"]
    assert set(base.depots) == {garde.id} and [m.message_id for m in base.messages] == ["930000000000000053"]
    assert not (dossier / f"{echu.id}.json.gz").exists() and (dossier / f"{garde.id}.json.gz").exists()

    # Discord ne répond pas (`_bot_request` rend `None`) : la purge va au bout et rend ses comptes.
    faux.indisponible = True
    pose(AUJOURDHUI - timedelta(days=40), (C_PUBLIC, "930000000000000061"))
    avant = len(_effaces(faux))
    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI)) == (1, 0)
    assert len(_effaces(faux)) == avant + 1 and set(base.depots) == {garde.id}
    faux.indisponible = False

    # Discord refuse d'effacer : la purge va au bout aussi.
    faux.effacement = Reponse(403, {"code": 50013, "message": "Missing Permissions"})
    pose(AUJOURDHUI - timedelta(days=40), (C_PUBLIC, "930000000000000062"))
    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI)) == (1, 0)
    assert faux.effaces[-1] == f"/channels/{C_PUBLIC}/messages/930000000000000062"
    faux.effacement = Reponse(204)

    # Sans jeton : le travail s'efface, aucun `DELETE`.
    pose(AUJOURDHUI - timedelta(days=40), (C_PUBLIC, "930000000000000071"))
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "")
    avant = len(_effaces(faux))
    assert asyncio.run(depots.purger_depots(base, AUJOURDHUI)) == (1, 0)
    assert len(_effaces(faux)) == avant and set(base.depots) == {garde.id}
    assert "0 message(s) Discord soumis à l'effacement" in caplog.messages[-1]   # rien n'est soumis sans jeton
