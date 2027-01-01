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
6. `test_deposer_kind_nom_422` -- `kind=inconnu`, `nom` vide, `nom` de 121 caractères : 422 ;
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

Lot « Poster sur Discord » (rr-v1.2.0+13) -- les deux routes `GET` et `POST /api/depots/{id}/prevenir` ; Discord est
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
l'ouvrir ; les messages de « Poster sur Discord » se gardent (`DepotMessage`) et s'effacent au retrait et à la purge.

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

Lot « Le partage de Mission Map, côté serveur » (rr-v1.2.0+17) -- les `kind` `paquet` et `calque`, plusieurs par pilote,
le plafond de 30 par occurrence, `PUT /api/depots/{id}` (remplacer le sien) et `GET /api/missions/miennes`.

28. `test_deposer_paquet_v1_v2_201` -- un `present` dépose un paquet v1 puis un paquet v2 : 201 chacun, deux lignes,
    `format` = celui reçu ;
29. `test_plusieurs_paquets_calques` -- le même pilote : deux paquets et un calque, trois `id` distincts ; son `travail`
    reste unique (un second le remplace) ;
30. `test_formats_par_kind_422` -- un calque au format paquet, un paquet au format des calques, un paquet au format du
    travail : 422 chacun ;
31. `test_plafond_30_par_occurrence` -- 30 paquets et calques de deux pilotes, le 31e : 409, rien d'écrit ; un `travail`
    passe encore ;
32. `test_remplacer_le_sien_200` -- `PUT` sur son calque : 200, même `id`, `sha256` et fichier neufs, `nom` gardé sans
    `nom=`, changé avec ;
33. `test_remplacer_autrui_403` -- un autre `present`, un responsable, un administrateur non inscrit : « Réservé au
    déposant » ; le déposant passé `maybe` : « Réservé aux présents de la mission » ;
34. `test_remplacer_422_413` -- mauvais format pour son `kind` : 422 ; 10 485 761 octets : 413 ; les plafonds du corps ;
35. `test_remplacer_404` -- dépôt absent : « Dépôt introuvable » ; puis les deux 404 de la fiche ;
36. `test_remplacer_invalidate` -- un `PUT` : un signal `depots` après le commit, sans nom ni contenu ;
37. `test_mes_missions` -- la fenêtre de − 12 h à + 7 jours, `present` seul, l'annulée et le privé caché en moins, l'ordre,
    les comptes `paquets` et `calques` ;
38. `test_mes_missions_invite_403` -- un invité : 403, sans lire la base ;
39. `test_prevenir_travail_seul` -- `GET` et `POST …/prevenir` sur un paquet ou un calque : 422.

Lot « Les messages s'effacent à la suppression d'un évènement » (rr-v1.3.0+9) -- `delete_event` efface les messages de
« Poster sur Discord » ; la base est un faux minimal (`_BaseSuppression`), l'effacement est noté sans réseau.

40. `test_suppression_evenement_efface_messages` -- deux travaux de deux dates d'une série, chacun un message :
    `scope=series` soumet les deux paires à l'effacement ;
41. `test_annulation_efface_messages_garde_depots` -- `scope=occurrence` : la seule paire de la date annulée est soumise,
    ses lignes `depot_message` sont effacées avant le commit, les deux travaux restent, l'autre paire aussi ;
42. `test_suppression_sans_bot_ni_message` -- sans jeton du bot, puis sans aucun message : rien n'est soumis, la
    suppression et l'annulation réussissent comme avant.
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
from app import auth, discord_rsvp, events, taches
from app.config import settings
from app.debrief_models import DebriefSession, RouteGardee
from app.models import Depot, DepotMessage, Event, OccurrenceMessage, Presence, Profile, RoleCapability, Squadron, SquadronMembership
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

    def scalar_one(self):
        (valeur,) = self._valeurs
        return valeur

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
        # `(profile_id, rôle, close, statut de l'escadrille)` et les messages « Poster sur Discord » gardés.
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
                # `ON DELETE CASCADE` : les messages de « Poster sur Discord » partent avec leur travail.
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
        if entite is Squadron:   # le rôle de l'escadrille du déposant (« Poster sur Discord »)
            return _Resultat([self.role_escadrille] if self.role_escadrille else [])
        if entite is Presence and len(desc) == 2:   # `mes_missions` : (évènement, date) où je suis `present`, dans la fenêtre
            p = _params(stmt)
            return _Resultat(
                (ev, jour) for (ev, jour, pid), etat in self.reponses.items()
                if pid == p["profile_id_1"] and etat == p["state_1"] and p["occ_date_1"] <= jour <= p["occ_date_2"]
            )
        if entite is Presence:
            ev = next(v for v in valeurs if isinstance(v, uuid.UUID))
            jour = next(v for v in valeurs if isinstance(v, date))
            pid = next(v for v in valeurs if isinstance(v, int))
            etat = self.reponses.get((ev, jour, pid))
            return _Resultat([etat] if etat else [])
        # Lot « La route prévue » : la purge lit les travaux échus, les séances et les routes gardées (ici : ni séance
        # ni route gardée ; `test_routes_seance.py` les joue).
        if entite in (DebriefSession, RouteGardee):
            return _Resultat([])
        assert entite is Depot, entite
        if desc[0]["name"] == "Depot" and any(isinstance(v, list) for v in valeurs):
            ids = next(v for v in valeurs if isinstance(v, list))
            return _Resultat(d for d in self.depots.values() if d.id in ids and d.kind == "travail")
        if desc[0]["name"] == "count":   # `_compter_multiples` : les paquets et calques d'une occurrence
            p = _params(stmt)
            return _Resultat([sum(
                1 for d in self.depots.values()
                if d.event_id == p["event_id_1"] and d.occ_date == p["occ_date_1"] and d.kind in p["kind_1"]
            )])
        if len(desc) == 4:   # `mes_missions` : (évènement, date, kind, compte) groupés
            p = _params(stmt)
            comptes: dict = {}
            for d in self.depots.values():
                if d.event_id in p["event_id_1"] and d.occ_date in p["occ_date_1"] and d.kind in p["kind_1"]:
                    cle = (d.event_id, d.occ_date, d.kind)
                    comptes[cle] = comptes.get(cle, 0) + 1
            return _Resultat((*cle, n) for cle, n in comptes.items())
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
    monkeypatch.setattr(auth, "_acces_serveur_cache", False)   # l'ouverture à tout le serveur éteinte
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
    """La réponse entière de la liste : `depots`, `lecteur` et `responsable`."""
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
    _refus(lambda: _deposer(base, ev, P1, _travail(), kind="inconnu"), 422, "Type de dépôt inconnu")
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
    assert defense.plafond_du_corps("/api/depots/" + str(uuid.uuid4())) == 10_485_760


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
    """Les quatre routes de `+12`, puis les deux de « Poster sur Discord » : six."""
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
        _refus(geste, 404, "Évènement introuvable")
    # L'évènement absent : le même texte (liste et dépôt par son identifiant ; les routes par `depot_id`
    # lisent l'évènement du dépôt).
    del base.events[ev.id]
    for geste in _quatre_routes(base, ev, P1, depot_id):
        _refus(geste, 404, "Évènement introuvable")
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


# --- 16 à 22 : « Poster sur Discord » --------------------------------------------------------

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
    _refus(lambda: _prevenir(base, P1, depot_id), 429, "Déjà posté sur Discord il y a moins de 15 minutes.")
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
    _refus(lambda: _prevenir(base, P1, deposes[P1["id"]]), 429, "Déjà posté sur Discord il y a moins de 15 minutes.")
    assert len(faux.messages) == 3 and len(faux.appels) == lectures
    depots._en_cours.discard(depot_id)
    assert depots._en_cours == set()                       # vide après un envoi réussi…
    horloge["t"] = 2800.0
    _prevenir(base, P1, depot_id)
    assert depots._en_cours == set() and len(faux.messages) == 4

    # Un envoi que Discord refuse n'arme pas le délai : le travail jamais posté se renvoie aussitôt.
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
    assert set(rendu) == {"depots", "lecteur", "responsable"} and rendu["lecteur"] is False
    assert rendu["responsable"] is True   # lot « Préparer dans Mission Generator »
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


# --- Lot « Le partage de Mission Map, côté serveur » (rr-v1.2.0+17) -----------------------------

FORMAT_PAQUET_V1 = "dcs-flight-package-v1"
FORMAT_PAQUET_V2 = "dcs-flight-package-v2"
FORMAT_CALQUE = "dcs-layers-v1"


def _fichier(format_, marque="x", **plus) -> bytes:
    """Un fichier minimal de ce format : le serveur ne lit que `format`, le reste est opaque."""
    corps = {"format": format_, "marque": marque}
    corps.update(plus)
    return json.dumps(corps, ensure_ascii=False).encode("utf-8")


def _paquet(version=1, marque="paquet") -> bytes:
    return _fichier(FORMAT_PAQUET_V1 if version == 1 else FORMAT_PAQUET_V2, marque)


def _calque(marque="calque") -> bytes:
    return _fichier(FORMAT_CALQUE, marque)


def _remplacer(base, depot_id, user, corps, nom=None):
    rep = asyncio.run(depots.remplacer_depot(_requete(corps), depot_id, nom, user, base))
    return rep.status_code, json.loads(rep.body)


def test_deposer_paquet_v1_v2_201(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    v1, v2 = _paquet(1, "un"), _paquet(2, "deux")
    statut1, rendu1 = _deposer(base, ev, P1, v1, kind="paquet", nom="Paquet un")
    statut2, rendu2 = _deposer(base, ev, P1, v2, kind="paquet", nom="Paquet deux")
    assert (statut1, statut2) == (201, 201) and set(rendu1) == {"id", "sha256"}
    assert rendu1["id"] != rendu2["id"]
    assert rendu1["sha256"] == hashlib.sha256(v1).hexdigest() and rendu2["sha256"] == hashlib.sha256(v2).hexdigest()

    # Deux lignes : la ligne garde le format reçu (v1, puis v2), le `kind`, le nom, la taille.
    lignes = {str(d.id): d for d in base.depots.values()}
    assert len(lignes) == 2
    assert (lignes[rendu1["id"]].kind, lignes[rendu1["id"]].format, lignes[rendu1["id"]].nom) == \
        ("paquet", FORMAT_PAQUET_V1, "Paquet un")
    assert (lignes[rendu2["id"]].kind, lignes[rendu2["id"]].format, lignes[rendu2["id"]].taille) == \
        ("paquet", FORMAT_PAQUET_V2, len(v2))
    # Le fichier de chacun : les octets reçus tels quels.
    for rendu, corps in ((rendu1, v1), (rendu2, v2)):
        assert gzip.decompress((tmp_path / "depots" / f"{rendu['id']}.json.gz").read_bytes()) == corps
    assert _temporaires(tmp_path) == []
    # La liste rend les deux, avec leur `kind` et leur `format`.
    assert sorted((d["kind"], d["format"]) for d in _lister(base, ev, P2)) == \
        [("paquet", FORMAT_PAQUET_V1), ("paquet", FORMAT_PAQUET_V2)]


def test_plusieurs_paquets_calques(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    rendus = [
        _deposer(base, ev, P1, _paquet(1, "a"), kind="paquet", nom="A"),
        _deposer(base, ev, P1, _paquet(2, "b"), kind="paquet", nom="B"),
        _deposer(base, ev, P1, _calque("c"), kind="calque", nom="C"),
    ]
    assert [r[0] for r in rendus] == [201, 201, 201]
    assert len({r[1]["id"] for r in rendus}) == 3 and len(base.depots) == 3 and len(_fichiers(tmp_path)) == 3
    # Même nom, même contenu : toujours une ligne neuve (aucun remplacement hors du `travail`).
    assert _deposer(base, ev, P1, _calque("c"), kind="calque", nom="C")[0] == 201 and len(base.depots) == 4

    # Son `travail` reste unique : le second remplace le premier (même `id`, 200), à côté des autres.
    statut1, travail1 = _deposer(base, ev, P1, _travail("un"))
    statut2, travail2 = _deposer(base, ev, P1, _travail("deux"))
    assert (statut1, statut2) == (201, 200) and travail1["id"] == travail2["id"]
    assert sorted(d.kind for d in base.depots.values()) == ["calque", "calque", "paquet", "paquet", "travail"]


def test_formats_par_kind_422(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    for kind, corps in (("calque", _paquet(1)), ("calque", _paquet(2)), ("calque", _travail()),
                        ("paquet", _calque()), ("paquet", _travail()),
                        ("travail", _paquet(1)), ("travail", _calque())):
        _refus(lambda: _deposer(base, ev, P1, corps, kind=kind), 422, "Format de fichier non reconnu")
    # Un `format` qui n'est pas du texte : refusé de même, jamais une erreur.
    for format_ in (["dcs-layers-v1"], {"a": 1}, 1, None):
        _refus(lambda: _deposer(base, ev, P1, json.dumps({"format": format_}).encode(), kind="calque"),
               422, "Format de fichier non reconnu")
    assert base.depots == {} and _fichiers(tmp_path) == [] and _temporaires(tmp_path) == [] and signaux == []


def test_plafond_30_par_occurrence(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    # 30 paquets et calques de deux pilotes, mêlés.
    for i in range(30):
        pilote = P1 if i % 2 == 0 else P2
        if i % 3 == 0:
            statut, _ = _deposer(base, ev, pilote, _calque(str(i)), kind="calque", nom=f"c{i}")
        else:
            statut, _ = _deposer(base, ev, pilote, _paquet(1 + i % 2, str(i)), kind="paquet", nom=f"p{i}")
        assert statut == 201, i
    assert len(base.depots) == 30 and len(_fichiers(tmp_path)) == 30
    signaux.clear()

    # Le 31e, d'un pilote ou de l'autre, paquet ou calque : 409, rien d'écrit, aucun signal, aucun temporaire.
    for pilote, kind, corps in ((P1, "paquet", _paquet(1)), (P2, "calque", _calque()), (P1, "calque", _calque())):
        _refus(lambda: _deposer(base, ev, pilote, corps, kind=kind), 409, "La mission a déjà 30 paquets et calques")
    assert len(base.depots) == 30 and len(_fichiers(tmp_path)) == 30 and _temporaires(tmp_path) == [] and signaux == []

    # Un `travail` n'entre pas dans le compte et n'y est pas soumis : 201, puis son remplacement 200.
    assert _deposer(base, ev, P1, _travail())[0] == 201
    assert _deposer(base, ev, P1, _travail("v2"))[0] == 200
    assert len(base.depots) == 31
    # Retirer un des 30 libère une place ; un autre jour de la même série n'est pas compté.
    un = next(d for d in base.depots.values() if d.kind in ("paquet", "calque"))
    _retirer(base, un.id, P1 if un.profile_id == int(P1["id"]) else P2)
    assert _deposer(base, ev, P1, _calque("de nouveau"), kind="calque")[0] == 201
    _refus(lambda: _deposer(base, ev, P1, _calque(), kind="calque"), 409, "La mission a déjà 30 paquets et calques")
    autre_jour = date(2026, 12, 17)
    base.reponses[(ev.id, autre_jour, int(P1["id"]))] = "present"
    assert _deposer(base, ev, P1, _calque(), kind="calque", occ=autre_jour)[0] == 201


def test_remplacer_le_sien_200(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    ancien = _calque("v1")
    _, rendu = _deposer(base, ev, P1, ancien, kind="calque", nom="Mes calques")
    _, autre = _deposer(base, ev, P2, _calque("celui de P2"), kind="calque", nom="Ceux de P2")
    depot_id = uuid.UUID(rendu["id"])
    avant = base.depots[depot_id].updated_at

    # Sans `nom=` : le nom est gardé.
    nouveau = _calque("v2")
    statut, rep = _remplacer(base, depot_id, P1, nouveau)
    assert statut == 200 and set(rep) == {"id", "sha256"} and rep["id"] == rendu["id"]
    assert rep["sha256"] == hashlib.sha256(nouveau).hexdigest() != rendu["sha256"]
    ligne = base.depots[depot_id]
    assert (ligne.nom, ligne.kind, ligne.format, ligne.taille, ligne.sha256) == \
        ("Mes calques", "calque", FORMAT_CALQUE, len(nouveau), rep["sha256"])
    assert ligne.updated_at > avant and len(base.depots) == 2
    # Le fichier est remplacé sous le même nom, rien ne traîne dans `_tmp/` ; celui de P2 est intact.
    assert gzip.decompress((tmp_path / "depots" / f"{rendu['id']}.json.gz").read_bytes()) == nouveau
    assert len(_fichiers(tmp_path)) == 2 and _temporaires(tmp_path) == []
    assert base.depots[uuid.UUID(autre["id"])].sha256 == autre["sha256"]
    assert _lire(base, depot_id, P2).body == nouveau

    # Avec `nom=` : le nom change (rogné), le reste suit.
    encore = _calque("v3")
    statut, rep = _remplacer(base, depot_id, P1, encore, nom="  Calques v3  ")
    assert statut == 200 and rep["id"] == rendu["id"]
    assert (base.depots[depot_id].nom, base.depots[depot_id].sha256) == ("Calques v3", hashlib.sha256(encore).hexdigest())
    assert gzip.decompress((tmp_path / "depots" / f"{rendu['id']}.json.gz").read_bytes()) == encore

    # Un paquet v1 remplacé par un v2 : la ligne garde le format reçu. Un `travail` se remplace aussi.
    _, p = _deposer(base, ev, P1, _paquet(1), kind="paquet", nom="Paquet")
    assert _remplacer(base, uuid.UUID(p["id"]), P1, _paquet(2))[0] == 200
    assert base.depots[uuid.UUID(p["id"])].format == FORMAT_PAQUET_V2
    _, t = _deposer(base, ev, P1, _travail("avant"))
    assert _remplacer(base, uuid.UUID(t["id"]), P1, _travail("après"))[0] == 200
    assert gzip.decompress((tmp_path / "depots" / f"{t['id']}.json.gz").read_bytes()) == _travail("après")


def test_remplacer_autrui_403(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path, createur=CREATEUR)
    origine = _calque("à moi")
    _, rendu = _deposer(base, ev, P1, origine, kind="calque", nom="Les miens")
    depot_id = uuid.UUID(rendu["id"])
    signaux.clear()

    # Un autre `present`, le créateur de l'évènement (responsable, non inscrit), un administrateur non inscrit : aucun
    # ne remplace le dépôt d'un autre.
    for autre in (P2, CREATEUR, ADMIN):
        _refus(lambda: _remplacer(base, depot_id, autre, _calque("volé")), 403, "Réservé au déposant")
    assert base.depots[depot_id].sha256 == rendu["sha256"] and signaux == []
    assert gzip.decompress((tmp_path / "depots" / f"{rendu['id']}.json.gz").read_bytes()) == origine

    # Le déposant devenu `maybe`, ou `absent` : plus présent, plus de remplacement.
    for etat in ("maybe", "absent"):
        base.repondre(ev, P1, etat)
        _refus(lambda: _remplacer(base, depot_id, P1, _calque("trop tard")), 403, "Réservé aux présents de la mission")
    assert base.depots[depot_id].sha256 == rendu["sha256"] and signaux == []
    assert gzip.decompress((tmp_path / "depots" / f"{rendu['id']}.json.gz").read_bytes()) == origine
    assert _temporaires(tmp_path) == []
    # Redevenu `present`, il remplace.
    base.repondre(ev, P1, "present")
    assert _remplacer(base, depot_id, P1, _calque("de nouveau"))[0] == 200


def test_remplacer_422_413(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    _, calque = _deposer(base, ev, P1, _calque(), kind="calque", nom="Calques")
    _, paquet = _deposer(base, ev, P1, _paquet(1), kind="paquet", nom="Paquet")
    _, travail = _deposer(base, ev, P1, _travail())
    avant = {d.id: d.sha256 for d in base.depots.values()}
    signaux.clear()

    # Le format se contrôle selon le `kind` du dépôt, comme au dépôt.
    for rendu, corps in ((calque, _paquet(1)), (calque, _travail()), (paquet, _calque()), (paquet, _travail()),
                         (travail, _paquet(2)), (travail, _calque())):
        _refus(lambda: _remplacer(base, uuid.UUID(rendu["id"]), P1, corps), 422, "Format de fichier non reconnu")
    for corps, detail in ((b"ceci n'est pas du JSON", "Le fichier n'est pas du JSON valide"),
                          (b'["dcs-layers-v1"]', "Le fichier doit être un objet JSON")):
        _refus(lambda: _remplacer(base, uuid.UUID(calque["id"]), P1, corps), 422, detail)
    # Le nom, s'il est donné, se contrôle comme au dépôt ; absent, il n'est pas exigé.
    for nom in ("", "   ", "n" * 121):
        _refus(lambda: _remplacer(base, uuid.UUID(calque["id"]), P1, _calque("n"), nom=nom), 422,
               "Le nom doit faire de 1 à 120 caractères")
    # 10 485 761 octets : 413 ; exactement 10 Mio : passe.
    _refus(lambda: _remplacer(base, uuid.UUID(calque["id"]), P1, b"x" * 10_485_761), 413, "Fichier de plus de 10 Mio")
    assert {d.id: d.sha256 for d in base.depots.values()} == avant and signaux == [] and _temporaires(tmp_path) == []
    plein = _fichier(FORMAT_CALQUE, rempli="")
    plein = plein[:-2] + b"x" * (10_485_760 - len(plein)) + plein[-2:]
    assert len(plein) == 10_485_760
    assert _remplacer(base, uuid.UUID(calque["id"]), P1, plein, nom="n" * 120)[0] == 200

    # Le plafond du corps : 10 Mio à `/api/depots/<uuid>`, 8 Mio à `…/prevenir` et à tout autre chemin voisin.
    identifiant = str(uuid.uuid4())
    assert defense.plafond_du_corps(f"/api/depots/{identifiant}") == 10_485_760 == defense.PLAFOND_DEPOT_TRAVAIL
    assert defense.plafond_du_corps(f"/api/depots/{identifiant}/prevenir") == 8_388_608
    assert defense.plafond_du_corps(f"/api/depots/{identifiant}/x") == 8_388_608
    assert defense.plafond_du_corps("/api/depots/") == 8_388_608
    assert defense.plafond_du_corps("/api/depots") == 8_388_608


def test_remplacer_404(monkeypatch, tmp_path):
    base, ev, signaux, annulees = _monde(monkeypatch, tmp_path, prive=True)
    _, rendu = _deposer(base, ev, P1, _calque(), kind="calque")
    depot_id = uuid.UUID(rendu["id"])
    signaux.clear()

    # Un dépôt absent : 404 « Dépôt introuvable », avant tout contrôle de l'occurrence et du droit.
    _refus(lambda: _remplacer(base, uuid.uuid4(), P1, _calque()), 404, "Dépôt introuvable")
    _refus(lambda: _remplacer(base, uuid.uuid4(), SANS, _calque()), 404, "Dépôt introuvable")
    # Puis les deux 404 de la fiche : l'évènement privé caché à un invité, l'évènement absent, l'occurrence annulée.
    _refus(lambda: _remplacer(base, depot_id, INVITE, _calque()), 404, "Évènement introuvable")
    annulees.add((ev.id, OCC))
    _refus(lambda: _remplacer(base, depot_id, P1, _calque()), 404, "Occurrence introuvable ou annulée")
    annulees.clear()
    del base.events[ev.id]
    _refus(lambda: _remplacer(base, depot_id, P1, _calque()), 404, "Évènement introuvable")
    assert list(base.depots) == [depot_id] and base.depots[depot_id].sha256 == rendu["sha256"] and signaux == []
    assert _temporaires(tmp_path) == []

    # Un retrait qui passe pendant l'attente du verrou : la ligne relue manque, 404, aucun temporaire.
    base.events[ev.id] = ev
    relue = depots._depot_ou_404

    async def retire_avant(db, depot_id_, frais=False):
        if frais:
            base.depots.pop(depot_id_, None)
        return await relue(db, depot_id_, frais)

    monkeypatch.setattr(depots, "_depot_ou_404", retire_avant)
    _refus(lambda: _remplacer(base, depot_id, P1, _calque("trop tard")), 404, "Dépôt introuvable")
    assert _temporaires(tmp_path) == [] and signaux == []


def test_remplacer_invalidate(monkeypatch, tmp_path):
    base, ev, signaux, _ = _monde(monkeypatch, tmp_path)
    _, rendu = _deposer(base, ev, P1, _calque("secret du pilote"), kind="calque", nom="Nom d'origine")
    depot_id = uuid.UUID(rendu["id"])
    signaux.clear()
    commits = base.commits

    _remplacer(base, depot_id, P1, _calque("secret remplacé"), nom="Nom remplacé")
    assert len(signaux) == 1
    (args, kwargs, commits_au_signal, lignes_au_signal, ajouts_au_signal) = signaux[0]
    assert args == ("depots", str(ev.id), OCC.isoformat()) and kwargs == {}
    # Après le commit : le remplacement est commité, rien n'attend plus d'être écrit.
    assert commits_au_signal == commits + 1 and lignes_au_signal == {depot_id} and ajouts_au_signal == 0
    # Un signal, jamais un nom ni un contenu.
    texte = json.dumps(signaux, default=str)
    for interdit in ("secret", "Nom d'origine", "Nom remplacé", FORMAT_CALQUE, "Kestrel", rendu["sha256"]):
        assert interdit not in texte
    # Un remplacement refusé n'envoie rien.
    _refus(lambda: _remplacer(base, depot_id, P2, _calque()), 403, "Réservé au déposant")
    assert len(signaux) == 1


def _monde_missions(monkeypatch, tmp_path, maintenant):
    """Des occurrences à diverses heures, pour `P1` : (base, {nom -> évènement}, occurrences annulées). Chaque
    occurrence a son évènement ; l'heure effective vient d'une table, `depots._maintenant` est figée."""
    base, _ev, _signaux, _annulees = _monde(monkeypatch, tmp_path)
    base.events.clear()
    base.reponses.clear()
    monkeypatch.setattr(depots, "_maintenant", lambda: maintenant)

    async def pas_de_prive(db, user):
        return False

    monkeypatch.setattr(depots, "_prive_cache", pas_de_prive)
    table: dict = {}

    async def effective(db, event, occ_date):
        debut = table.get((event.id, occ_date))
        if debut is None:   # annulée, ou absente
            return None, None
        return SimpleNamespace(title=event.title, map_name=event.map_name, start_at_utc=debut), None

    monkeypatch.setattr(depots, "_effective_occurrence", effective)

    def occurrence(nom, debut, etat="present", pilote=P1, *, carte="Caucasus", annulee=False, prive=False):
        evenement = _evenement(prive=prive)
        evenement.title, evenement.map_name = nom, carte
        base.events[evenement.id] = evenement
        jour = debut.astimezone(depots.fuseau_reference()).date()
        if not annulee:
            table[(evenement.id, jour)] = debut
        if etat is not None:
            base.reponses[(evenement.id, jour, int(pilote["id"]))] = etat
        return evenement, jour

    return base, occurrence


def test_mes_missions(monkeypatch, tmp_path):
    maintenant = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    base, occurrence = _monde_missions(monkeypatch, tmp_path, maintenant)

    def h(**delta):
        return maintenant + timedelta(**delta)

    ev_plus_2h, j_plus_2h = occurrence("Dans deux heures", h(hours=2))
    ev_demain, j_demain = occurrence("Demain", h(days=1, hours=7), carte="Syria")
    ev_en_cours, j_en_cours = occurrence("Commencée", h(hours=-11), carte=None)
    ev_limite_basse, _ = occurrence("Il y a 12 h pile", h(hours=-12))
    ev_limite_haute, _ = occurrence("Dans 7 jours pile", h(days=7))
    # Dehors : −13 h, +8 jours, `maybe`, `absent`, sans réponse, annulée, celle d'un autre pilote.
    occurrence("Trop tôt", h(hours=-13))
    occurrence("Trop tard", h(days=8))
    occurrence("Peut-être", h(hours=3), etat="maybe")
    occurrence("Absent", h(hours=3), etat="absent")
    occurrence("Sans réponse", h(hours=3), etat=None)
    occurrence("Annulée", h(hours=3), annulee=True)
    occurrence("De P2", h(hours=3), pilote=P2)

    # Les dépôts : paquets et calques de plusieurs pilotes ; un `travail` ne compte pas ; ceux d'une autre date non plus.
    def pose(ev, jour, kind, pilote=P1):
        ligne = Depot(id=uuid.uuid4(), event_id=ev.id, occ_date=jour, profile_id=int(pilote["id"]), kind=kind,
                      nom="x", format={"travail": FORMAT, "paquet": FORMAT_PAQUET_V1, "calque": FORMAT_CALQUE}[kind],
                      taille=1, sha256="0" * 64)
        base.depots[ligne.id] = ligne

    for kind, pilote in (("paquet", P1), ("paquet", P2), ("calque", P2), ("travail", P1)):
        pose(ev_demain, j_demain, kind, pilote)
    pose(ev_plus_2h, j_plus_2h, "calque", P2)
    pose(ev_plus_2h, j_plus_2h, "travail", P2)
    pose(ev_plus_2h, j_demain, "paquet")   # une autre date du même évènement : ne se mêle pas
    pose(ev_en_cours, j_demain, "calque")   # la date d'une autre occurrence, d'un autre évènement : idem

    rep = asyncio.run(depots.mes_missions(P1, base))
    assert set(rep) == {"missions"}
    attendu = [
        ("Il y a 12 h pile", h(hours=-12), "Caucasus", 0, 0),
        ("Commencée", h(hours=-11), None, 0, 0),
        ("Dans deux heures", h(hours=2), "Caucasus", 0, 1),
        ("Demain", h(days=1, hours=7), "Syria", 2, 1),
        ("Dans 7 jours pile", h(days=7), "Caucasus", 0, 0),
    ]
    # La plus proche en tête ; `debut` en ISO UTC ; la forme exacte de chaque entrée.
    assert [(m["titre"], m["debut"], m["map_name"], m["paquets"], m["calques"]) for m in rep["missions"]] == \
        [(t, d.isoformat(), c, p, k) for t, d, c, p, k in attendu]
    assert all(set(m) == {"event_id", "occ_date", "titre", "debut", "map_name", "paquets", "calques"}
               for m in rep["missions"])
    assert rep["missions"][0]["debut"] == "2026-12-09T00:00:00+00:00"
    par_titre = {m["titre"]: m for m in rep["missions"]}
    assert par_titre["Demain"]["event_id"] == str(ev_demain.id) and par_titre["Demain"]["occ_date"] == j_demain.isoformat()
    assert par_titre["Il y a 12 h pile"]["event_id"] == str(ev_limite_basse.id)
    assert par_titre["Dans 7 jours pile"]["event_id"] == str(ev_limite_haute.id)

    # P2 ne voit que ce qui est à lui. Un privé visible y est ; caché à l'agissant, il n'y est pas.
    assert [m["titre"] for m in asyncio.run(depots.mes_missions(P2, base))["missions"]] == ["De P2"]
    occurrence("Privé", h(hours=3), prive=True)
    assert "Privé" in [m["titre"] for m in asyncio.run(depots.mes_missions(P1, base))["missions"]]

    async def prive_cache(db, user):
        return True

    monkeypatch.setattr(depots, "_prive_cache", prive_cache)
    assert "Privé" not in [m["titre"] for m in asyncio.run(depots.mes_missions(P1, base))["missions"]]

    # Rien à venir : une liste vide, pas d'erreur ; l'heure se lit à chaque appel.
    monkeypatch.setattr(depots, "_maintenant", lambda: maintenant + timedelta(days=60))
    assert asyncio.run(depots.mes_missions(P1, base)) == {"missions": []}


def test_mes_missions_invite_403(monkeypatch, tmp_path):
    class _BaseInterdite:
        """Aucune lecture : l'invité n'a pas de profil, son identifiant est celui d'une invitation."""

        async def execute(self, *_a, **_k):
            raise AssertionError("la base ne se lit pas pour un invité")

        get = execute

    _monde(monkeypatch, tmp_path)
    _refus(lambda: asyncio.run(depots.mes_missions(INVITE, _BaseInterdite())), 403, "Réservé aux membres")
    # Même avec l'identifiant d'un profil qui est `present` quelque part : un invité n'est pas un membre.
    invite_p1 = {**INVITE, "id": P1["id"]}
    _refus(lambda: asyncio.run(depots.mes_missions(invite_p1, _BaseInterdite())), 403, "Réservé aux membres")


def test_prevenir_travail_seul(monkeypatch, tmp_path):
    base, ev, _, _ = _monde(monkeypatch, tmp_path)
    _, paquet = _deposer(base, ev, P1, _paquet(2), kind="paquet", nom="Paquet")
    _, calque = _deposer(base, ev, P1, _calque(), kind="calque", nom="Calques")
    _, travail = _deposer(base, ev, P1, _travail())

    # Un paquet, un calque : 422 sur les deux routes (le bot n'est pas configuré ici : le 422 passe avant le 503).
    texte = "Seuls un travail et un briefing se postent sur Discord"
    for rendu in (paquet, calque):
        depot_id = uuid.UUID(rendu["id"])
        _refus(lambda: _choix(base, P1, depot_id), 422, texte)
        _refus(lambda: _prevenir(base, P1, depot_id), 422, texte)
        # Après les contrôles existants du déposant : un autre `present`, un administrateur non inscrit : 403 d'abord.
        for autre in (P2, ADMIN):
            _refus(lambda: _choix(base, autre, depot_id), 403, "Réservé à celui qui a déposé ce travail")
            _refus(lambda: _prevenir(base, autre, depot_id), 403, "Réservé à celui qui a déposé ce travail")
    # Un travail, lui, suit son chemin : ici, 503 sans bot.
    _refus(lambda: _choix(base, P1, uuid.UUID(travail["id"])), 503, "Le bot Discord n'est pas configuré.")
    _refus(lambda: _prevenir(base, P1, uuid.UUID(travail["id"])), 503, "Le bot Discord n'est pas configuré.")
    assert depots._prevenus == {}


# --- 40 à 42 : la suppression d'un évènement et l'annulation d'une date --------------------------------------


class _BaseSuppression:
    """Le faux minimal de `delete_event` (lot « Les messages s'effacent… ») : un évènement, des travaux `(id, date)` et
    leurs messages. `journal` note, dans l'ordre, ce que la suppression écrit et `commit` ; les messages effacés par
    `delete(DepotMessage)` le sont vraiment, rien d'autre ne se simule."""

    def __init__(self, evenement, travaux, messages):
        self.evenement = evenement
        self.travaux = dict(travaux)   # depot_id -> occ_date
        self.messages = list(messages)   # DepotMessage
        self.journal: list = []
        self.requetes_messages = 0

    async def get(self, modele, cle, **_kw):
        assert modele is Event
        return self.evenement if cle == self.evenement.id else None

    async def execute(self, stmt):
        valeurs = list(_params(stmt).values())
        jour = next((v for v in valeurs if isinstance(v, date)), None)
        if isinstance(stmt, Delete):
            nom = stmt.table.name
            if nom == "depot_message":
                self.journal.append(("delete", nom))
                dates = {i for i, d in self.travaux.items() if jour is None or d == jour}
                self.messages = [m for m in self.messages if m.depot_id not in dates]
            else:
                self.journal.append(("delete", nom))
            return None
        if stmt.__class__.__name__ == "Insert":   # l'annulation : la ligne `occurrence_override`
            self.journal.append(("insert", stmt.table.name))
            return None
        entite = stmt.column_descriptions[0]["entity"]
        if entite is Depot:   # `select(Depot.id)` : les travaux de l'évènement, de la date si elle est donnée
            return _Resultat(i for i, d in self.travaux.items() if jour is None or d == jour)
        if entite is DepotMessage:
            self.requetes_messages += 1
            ids = next(v for v in valeurs if isinstance(v, list))
            return _Resultat((m.salon_id, m.message_id) for m in self.messages if m.depot_id in ids)
        assert entite is OccurrenceMessage, entite   # les messages de l'évènement : aucun ici
        return _Resultat([])

    async def commit(self):
        self.journal.append(("commit",))


def _monde_suppression(monkeypatch, *, jetons=True, effacement_reel=False):
    """Une série de deux dates, un travail et un message par date. Rend (base, évènement, paires soumises, dates, travaux)."""
    monkeypatch.setattr(settings, "ADMIN_IDS", ADMIN["id"])
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-factice" if jetons else "")
    ev = _evenement()
    d1, d2 = uuid.uuid4(), uuid.uuid4()
    messages = [DepotMessage(id=uuid.uuid4(), depot_id=d1, salon_id=C_PUBLIC, message_id="930000000000000081"),
                DepotMessage(id=uuid.uuid4(), depot_id=d2, salon_id=C_PRIVE, message_id="930000000000000082")]
    jours = (date(2026, 12, 10), date(2026, 12, 17))
    base = _BaseSuppression(ev, {d1: jours[0], d2: jours[1]}, messages)
    soumises: list = []
    if not effacement_reel:
        monkeypatch.setattr(depots, "_planifier_effacement", lambda paires: soumises.append(list(paires)))
    monkeypatch.setattr(events, "_raw_occurrence_exists", lambda *_a: True)
    for nom in ("_schedule_digest_refresh_full_safe", "_schedule_reproject_occurrence_safe",
                "_schedule_delete_event_messages_safe"):
        monkeypatch.setattr(events, nom, lambda *_a, **_k: None)
    monkeypatch.setattr(events, "publish_invalidate", lambda *_a, **_k: None)
    return base, ev, soumises, jours, (d1, d2)


def _supprimer(base, ev, scope, occ=None):
    return asyncio.run(events.delete_event(ev.id, scope=scope, occ_date=occ, user=ADMIN, db=base))


def test_suppression_evenement_efface_messages(monkeypatch):
    base, ev, soumises, _, _ = _monde_suppression(monkeypatch)
    assert _supprimer(base, ev, "series") is None
    # Les deux paires, lues avant les `delete`, soumises une fois après le commit.
    assert soumises == [[(C_PUBLIC, "930000000000000081"), (C_PRIVE, "930000000000000082")]]
    assert base.journal[-1] == ("commit",) and ("delete", "events") in base.journal


def test_annulation_efface_messages_garde_depots(monkeypatch):
    base, ev, soumises, jours, (d1, d2) = _monde_suppression(monkeypatch)
    assert _supprimer(base, ev, "occurrence", jours[0]) is None
    # La seule paire de la date annulée est soumise ; ses lignes partent, dans la transaction de l'annulation.
    assert soumises == [[(C_PUBLIC, "930000000000000081")]]
    assert [m.message_id for m in base.messages] == ["930000000000000082"]
    assert set(base.travaux) == {d1, d2}   # les travaux restent jusqu'à la purge
    assert base.journal == [("insert", "occurrence_overrides"), ("delete", "depot_message"), ("commit",)]


def test_suppression_sans_bot_ni_message(monkeypatch):
    lancees: list = []
    monkeypatch.setattr(taches, "lancer", lambda coroutine: (lancees.append(coroutine), coroutine.close()))
    # Sans jeton du bot : les deux gestes réussissent, aucun effacement n'est programmé.
    base, ev, _, jours, _ = _monde_suppression(monkeypatch, jetons=False, effacement_reel=True)
    assert _supprimer(base, ev, "occurrence", jours[0]) is None
    assert _supprimer(base, ev, "series") is None
    assert lancees == []

    # Avec le jeton mais sans aucun travail ni message : rien n'est soumis, aucune lecture des messages.
    monkeypatch.setattr(settings, "DISCORD_BOT_TOKEN", "jeton-factice")
    vide = _BaseSuppression(ev, {}, [])
    assert _supprimer(vide, ev, "series") is None
    assert _supprimer(vide, ev, "occurrence", jours[0]) is None
    assert lancees == [] and vide.requetes_messages == 0
