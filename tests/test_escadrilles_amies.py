"""Lot « Les escadrilles amies » (v1.1.0+29) : une ligne de l'écran Escadrilles marquée « amie »,
avec son rôle Discord, hors de l'escadre ; ses pilotes s'inscrivent par le bot, sans portail ni
appartenance ; un évènement privé choisit les amies qu'il admet.

Hors ligne -- ni base, ni réseau : la base est une doublure en mémoire (`_Mem`) qui lit les
requêtes de l'application (le patron de `test_planif_prive.py`) ; les doublures de ce lot (les
routes des évènements, les MP, l'occurrence du bot) sont celles de ce fichier-là. Aucun
identifiant Discord réel : des identifiants fictifs de 18 chiffres.

1. `test_resolution_escadre_prime` -- rôles de l'escadre + d'une amie : l'escadre ; l'amie seule :
   aucune appartenance, `escadrille_amie_id` posé, `squadron` « Free Agent » ;
2. `test_clic_amie_public` -- un évènement public : la réponse s'écrit, la fiche naît avec son amie ;
3. `test_clic_amie_prive_admise` -- un privé qui admet l'amie : la réponse s'écrit ;
4. `test_clic_amie_prive_non_admise` -- un privé qui ne l'admet pas : refus, ni fiche ni réponse ;
5. `test_patch_retire_amie_409` -- retirer une amie d'un privé : 409 qui compte, puis le retrait ;
6. `test_amies_inconnue_422` -- un identifiant qui n'est pas celui d'une amie active : 422 ;
7. `test_marquer_amie_avec_membres_409` -- marquer compte les membres (409 sans confirmation, puis la
   synchro de chacun avec confirmation) ; ni sommeil ni suppression d'une amie ;
8. `test_oter_marque_retire_reponses` -- ôter la marque : 409 qui compte, puis les réponses, les
   admissions et la marque des fiches ;
9. `test_amie_hors_escadre` -- hors de l'ORBAT, de la config d'escadre et de l'annuaire du Centre ;
10. `test_roster_nom_amie` -- la fiche de l'évènement, le Tableau hebdo et le bordereau la
    nomment.
"""
from __future__ import annotations

import asyncio
import sys
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.dml import Delete, Insert, Update

import app.auth as auth_mod
import app.command.api as command_api
import app.debrief.api as debrief_api
import app.discord_rsvp as discord_rsvp
import app.events as events
import app.main as main_mod
from app import effectif, squadron
from app.models import (
    CommandJournal,
    Event,
    EventEscadrilleAmie,
    Presence,
    Profile,
    RoleCapability,
    Squadron,
    SquadronMembership,
)
from app.schemas import EventCreate, EventPatchBody
from test_planif_prive import (
    ADMIN,
    ROLE_AMI,
    _admins,
    _evenement,
    _jour,
    _mp,
    _occurrences,
    _patch,
    _routes_evenements,
)

# Des identifiants fictifs de 18 chiffres.
R_ALPHA = "700000000000000601"    # le rôle d'une escadrille de l'escadre
R_AMIE_A = "700000000000000602"   # le rôle de l'escadrille amie A
R_AMIE_B = "700000000000000603"   # le rôle de l'escadrille amie B
R_PORTE = "700000000000000605"    # le rôle qui ouvre le portail
PILOTE_A = 700000000000000911     # un pilote de l'amie A
PILOTE_B = 700000000000000912     # un pilote de l'amie B
MEMBRE = 700000000000000913       # un pilote de l'escadre
AMI_ID = 700000000000000914       # le porteur d'un rôle ami (`planif.ami`), sans amie
MP_FR = ("**Planification** — L'évènement « Soirée » est désormais réservé à l'escadre : vos réponses "
         "aux dates à venir ont été retirées.")


# --- La base en mémoire ------------------------------------------------------------------------


class _Res:
    def __init__(self, valeurs):
        self._v = list(valeurs)

    def scalars(self):
        return self

    def all(self):
        return self._v

    def first(self):
        return self._v[0] if self._v else None

    def one(self):
        assert len(self._v) == 1
        return self._v[0]

    def scalar_one_or_none(self):
        return self._v[0] if self._v else None

    def scalar(self):
        return self._v[0] if self._v else None


def _compile(stmt):
    comp = stmt.compile(dialect=postgresql.dialect())
    return str(comp), comp.params


class _Mem:
    """Une base en mémoire : escadrilles, profils, appartenances, évènements, réponses,
    admissions, capacités, journal. Elle lit les requêtes que l'application lui passe (leur SQL
    compilé) ; `commit` applique ce qu'un `add` attend, `rollback` rend l'état du dernier `commit`."""

    def __init__(self):
        self.squadrons: dict[int, Squadron] = {}
        self.profiles: dict[int, Profile] = {}
        self.memberships: list[SquadronMembership] = []
        self.events: dict[uuid.UUID, Event] = {}
        self.presences: dict[uuid.UUID, SimpleNamespace] = {}   # id -> (event_id, occ_date, profile_id)
        self.admissions: set[tuple[uuid.UUID, int]] = set()
        self.capacites: set[tuple[str, str]] = set()
        self.journal: list[CommandJournal] = []
        self.ajouts: list = []

    # -- le contenu --
    def escadrille(self, id_, designation, role=None, amie=False, status="actif"):
        self.squadrons[id_] = Squadron(
            id=id_, designation=designation, callsign=None, full_name=None, nickname=None, status=status,
            discord_role_id=role, wing_id=1, amie=amie, aircraft=None, liveries=None, default_liveries=None,
        )

    def profil(self, id_, nom, escadrille="Free Agent", amie_id=None, roles=(), locale="fr"):
        self.profiles[id_] = Profile(
            id=id_, username=nom, global_name=nom, avatar_hash=None, locale=locale, squadron=escadrille,
            roles_snapshot=sorted(roles), archived_at=None, escadrille_amie_id=amie_id,
        )

    def membre(self, profile_id, squadron_id, role="member"):
        self.memberships.append(SquadronMembership(
            profile_id=profile_id, squadron_id=squadron_id, started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            ended_at=None, role=role,
        ))

    def reponse(self, event, jour, profile_id, etat="present"):
        self.presences[uuid.uuid4()] = SimpleNamespace(event_id=event.id, occ_date=jour, profile_id=profile_id, state=etat)

    def reponses(self):
        return {(p.event_id, p.occ_date, p.profile_id) for p in self.presences.values()}

    def _ouvertes(self, profile_id):
        return [m for m in self.memberships if m.profile_id == profile_id and m.ended_at is None]

    # -- l'instantané du dernier commit --
    def instantane(self):
        self._cases = {i: (e.prive, e.start_at, e.recurrence) for i, e in self.events.items()}
        self._presences = dict(self.presences)
        self._admissions = set(self.admissions)
        self._amies = {i: p.escadrille_amie_id for i, p in self.profiles.items()}
        self._marques = {i: s.amie for i, s in self.squadrons.items()}

    async def rollback(self):
        self.ajouts.clear()
        for i, (case, debut, recurrence) in self._cases.items():
            self.events[i].prive, self.events[i].start_at, self.events[i].recurrence = case, debut, recurrence
        self.presences = dict(self._presences)
        self.admissions = set(self._admissions)
        for i, amie in self._amies.items():
            self.profiles[i].escadrille_amie_id = amie
        for i, marque in self._marques.items():
            self.squadrons[i].amie = marque

    # -- l'interface de la session --
    async def get(self, modele, cle, **_kw):
        if modele is Event:
            return self.events.get(cle)
        if modele is Squadron:
            return self.squadrons.get(cle)
        if modele is Profile:
            return self.profiles.get(cle)
        if modele is EventEscadrilleAmie:
            return SimpleNamespace(event_id=cle[0], squadron_id=cle[1]) if tuple(cle) in self.admissions else None
        raise AssertionError(f"lecture inattendue : {modele}")

    def add(self, objet):
        self.ajouts.append(objet)

    async def delete(self, objet):
        self.admissions.discard((objet.event_id, objet.squadron_id))

    async def flush(self):
        for objet in self.ajouts:
            if isinstance(objet, Event):
                objet.id = objet.id or uuid.uuid4()
                self.events[objet.id] = objet

    async def commit(self):
        await self.flush()
        for objet in self.ajouts:
            if isinstance(objet, CommandJournal):
                self.journal.append(objet)
            elif isinstance(objet, EventEscadrilleAmie):
                self.admissions.add((objet.event_id, objet.squadron_id))
            elif isinstance(objet, SquadronMembership):
                self.memberships.append(objet)
            elif isinstance(objet, Event):
                objet.created_at = objet.updated_at = datetime.now(timezone.utc)
        self.ajouts.clear()
        self.instantane()

    async def refresh(self, objet):
        return None

    async def scalar(self, stmt):
        # Le compte des appartenances ouvertes d'une escadrille (`update_squadron`).
        _sql, params = _compile(stmt)
        sid = next(v for k, v in params.items() if k.startswith("squadron_id"))
        return sum(1 for m in self.memberships if m.squadron_id == sid and m.ended_at is None)

    async def execute(self, stmt):
        if isinstance(stmt, Insert):
            assert stmt.table.name == "profiles", stmt.table.name
            p = _compile(stmt)[1]
            existant = self.profiles.get(p["id"])
            if existant is None:
                self.profil(p["id"], p["username"], escadrille=None, roles=p["roles_snapshot"])
                self.profiles[p["id"]].global_name = p["global_name"]
            else:
                existant.username, existant.global_name = p["username"], p["global_name"]
                existant.roles_snapshot = p["roles_snapshot"]
            return None
        sql, params = _compile(stmt)
        if isinstance(stmt, Delete):
            table = stmt.table.name
            if table == "presences" and "presences.id IN" in sql:
                ids = next(v for v in params.values() if isinstance(v, list))
                for i in ids:
                    self.presences.pop(i, None)
            elif table == "presences":   # E7 : les réponses à venir de ces fiches à cet évènement
                ev = next(v for v in params.values() if isinstance(v, uuid.UUID))
                depuis = next(v for v in params.values() if isinstance(v, date))
                liste = set(next(v for v in params.values() if isinstance(v, list)))
                self.presences = {i: p for i, p in self.presences.items()
                                  if not (p.event_id == ev and p.occ_date >= depuis and p.profile_id in liste)}
            elif table == "event_escadrille_amie":
                sid = next(iter(params.values()))
                self.admissions = {a for a in self.admissions if a[1] != sid}
            else:
                raise AssertionError(f"effacement inattendu : {table}")
            return None
        if isinstance(stmt, Update):
            assert stmt.table.name == "profiles"
            sid = params["escadrille_amie_id_1"]
            for p in self.profiles.values():
                if p.escadrille_amie_id == sid:
                    p.escadrille_amie_id = None
            return None
        desc = stmt.column_descriptions
        entite = desc[0]["entity"]
        noms = [d["name"] for d in desc]
        if entite is Squadron:
            if noms == ["id", "discord_role_id"]:   # la résolution de l'escadrille
                amie = "squadron.amie IS true" in sql
                assert amie or "squadron.amie IS false" in sql, sql   # jamais sans la marque
                return _Res(
                    (s.id, s.discord_role_id) for s in sorted(self.squadrons.values(), key=lambda s: s.id)
                    if s.status == "actif" and s.discord_role_id is not None and s.amie is amie
                )
            if noms == ["id"]:   # `_verifier_amies`
                ids = next(v for v in params.values() if isinstance(v, list))
                assert "squadron.amie IS true" in sql
                return _Res(s.id for s in self.squadrons.values() if s.id in ids and s.status == "actif" and s.amie)
            if noms == ["Squadron"]:   # toute la ligne : l'ORBAT, la config d'escadre
                lignes = sorted(self.squadrons.values(), key=lambda s: s.id)
                if "squadron.amie IS false" in sql:
                    lignes = [s for s in lignes if not s.amie]
                return _Res(lignes)
        if entite is SquadronMembership:
            if noms == ["SquadronMembership"] and "ended_at IS NULL" in sql and "profile_id" in sql:
                return _Res(self._ouvertes(params["profile_id_1"])[:1])
            if noms == ["profile_id"] and "GROUP BY" in sql:   # lot « plusieurs escadrilles » : deux actives / réserve seule (aucun cas ici)
                return _Res([])
            if noms == ["profile_id"]:   # les membres ouverts d'une escadrille qui devient amie
                sid = params["squadron_id_1"]
                return _Res(m.profile_id for m in self.memberships if m.squadron_id == sid and m.ended_at is None)
            if noms == ["role"] and "ended_at IS NOT NULL" in sql:
                return _Res([])
            if noms == ["SquadronMembership"]:
                return _Res(self.memberships)
        if entite is Presence:
            if noms == ["profile_id", "roles_snapshot", "locale"]:   # E7 : les réponses à venir du privé
                ev = next(v for v in params.values() if isinstance(v, uuid.UUID))
                depuis = next(v for v in params.values() if isinstance(v, date))
                return _Res(
                    (p.profile_id, self.profiles[p.profile_id].roles_snapshot, self.profiles[p.profile_id].locale)
                    for p in self.presences.values() if p.event_id == ev and p.occ_date >= depuis
                )
            if noms == ["id", "event_id", "profile_id", "occ_date", "start_at"]:   # ôter la marque
                sid = params["squadron_id_1"]
                return _Res(
                    (i, p.event_id, p.profile_id, p.occ_date, self.events[p.event_id].start_at)
                    for i, p in self.presences.items()
                    if (p.event_id, sid) in self.admissions and self.events[p.event_id].prive
                    and self.profiles[p.profile_id].escadrille_amie_id == sid
                )
            if noms[0] == "state":   # la fiche de l'évènement
                ev = next(v for v in params.values() if isinstance(v, uuid.UUID))
                jour = next(v for v in params.values() if isinstance(v, date))
                lignes = []
                for p in self.presences.values():
                    if p.event_id != ev or p.occ_date != jour:
                        continue
                    f = self.profiles[p.profile_id]
                    amie = self.squadrons[f.escadrille_amie_id].designation if f.escadrille_amie_id else None
                    lignes.append((p.state, f.id, f.username, f.global_name, f.avatar_hash, f.squadron, None, None, amie))
                return _Res(lignes)
            if noms == ["profile_id"]:   # `_mes_reponses`, `_presence_counts` : patchés par `_routes_evenements`
                return _Res([])
        if entite is Profile:
            if noms == ["id", "escadrille_amie_id"]:   # E7 : l'amie de ces fiches
                ids = next(v for v in params.values() if isinstance(v, list))
                return _Res((i, p.escadrille_amie_id) for i, p in self.profiles.items()
                            if i in ids and p.escadrille_amie_id is not None)
            if noms == ["id"]:   # `effectif.fiches_amies`
                assert "escadrille_amie_id IS NOT NULL" in sql
                return _Res(i for i, p in self.profiles.items() if p.escadrille_amie_id is not None)
            if noms == ["Profile", "role", "designation"]:   # l'annuaire du Centre
                return _Res(
                    (p, (self._ouvertes(p.id) or [SimpleNamespace(role=None)])[0].role,
                     self.squadrons[self._ouvertes(p.id)[0].squadron_id].designation if self._ouvertes(p.id) else None)
                    for p in self.profiles.values() if p.archived_at is None
                )
            if noms == ["Profile", "squadron_id", "role"]:   # l'ORBAT : les profils et leur appartenance
                return _Res(
                    (p, (self._ouvertes(p.id) or [SimpleNamespace(squadron_id=None)])[0].squadron_id,
                     (self._ouvertes(p.id) or [SimpleNamespace(role=None)])[0].role)
                    for p in self.profiles.values() if p.archived_at is None
                )
            if noms == ["Profile", "designation"]:   # le Tableau hebdo
                return _Res(
                    (p, self.squadrons[p.escadrille_amie_id].designation if p.escadrille_amie_id else None)
                    for p in self.profiles.values() if p.archived_at is None
                )
            if noms == ["Profile", "designation", "designation_1"]:   # le bordereau
                return _Res(
                    (p,
                     self.squadrons[self._ouvertes(p.id)[0].squadron_id].designation if self._ouvertes(p.id) else None,
                     self.squadrons[p.escadrille_amie_id].designation if p.escadrille_amie_id else None)
                    for p in self.profiles.values()
                )
        if entite is EventEscadrilleAmie:
            ev = next(v for v in params.values() if isinstance(v, uuid.UUID))
            return _Res(sorted(s for e, s in self.admissions if e == ev))
        if entite is RoleCapability:
            caps, roles = [], None
            for cle, v in params.items():
                if cle.startswith("capability"):
                    caps.extend(v if isinstance(v, list) else [v])
                elif cle.startswith("role_id"):
                    roles = v if isinstance(v, list) else [v]
            porteurs = sorted(r for r, c in self.capacites if c in caps)
            return _Res([(r,) for r in porteurs if roles is None or r in roles]
                        if roles is not None else porteurs)
        return _Res([])   # tout le reste : rien (wing, campagnes, vols…)


def _base():
    """L'escadre ALPHA et deux amies, A et B ; un pilote de chacune, un pilote de l'escadre."""
    base = _Mem()
    base.escadrille(1, "ALPHA", R_ALPHA)
    base.escadrille(2, "AMIE-A", R_AMIE_A, amie=True)
    base.escadrille(3, "AMIE-B", R_AMIE_B, amie=True)
    base.profil(PILOTE_A, "Pilote A", amie_id=2, roles=[R_AMIE_A])
    base.profil(PILOTE_B, "Pilote B", amie_id=3, roles=[R_AMIE_B])
    base.profil(MEMBRE, "Pilote ALPHA", escadrille="ALPHA", roles=[R_ALPHA])
    base.membre(MEMBRE, 1)
    base.instantane()
    return base


# --- 1 : la résolution -------------------------------------------------------------------------


def test_resolution_escadre_prime(monkeypatch):
    _admins(monkeypatch)
    monkeypatch.setattr(auth_mod, "_app_access_cache", {R_PORTE})   # la porte du portail
    base = _base()
    base.profil(901, "Les deux rôles")
    base.profil(902, "Une amie seule")
    base.instantane()

    # Le rôle de l'escadre et celui d'une amie : l'escadre prime -- appartenance, rien d'amie.
    nom = asyncio.run(squadron.sync_squadron_membership(base, 901, {R_ALPHA, R_AMIE_A}))
    assert nom == "ALPHA" and base.profiles[901].squadron == "ALPHA"
    assert [m.squadron_id for m in base._ouvertes(901)] == [1]
    assert base.profiles[901].escadrille_amie_id is None

    # Une amie seule : aucune appartenance, la fiche porte son amie, « Free Agent ».
    nom = asyncio.run(squadron.sync_squadron_membership(base, 902, {R_AMIE_A}))
    assert nom == "Free Agent" and base.profiles[902].squadron == "Free Agent"
    assert base._ouvertes(902) == [] and base.profiles[902].escadrille_amie_id == 2

    # La première amie, par id : deux rôles d'amies -> A. Le rôle perdu : la marque s'efface.
    asyncio.run(squadron.sync_squadron_membership(base, 902, {R_AMIE_B, R_AMIE_A}))
    assert base.profiles[902].escadrille_amie_id == 2
    asyncio.run(squadron.sync_squadron_membership(base, 902, set()))
    assert base.profiles[902].escadrille_amie_id is None

    # L'escadre prime aussi par la porte : qui passe la porte du portail n'est jamais pilote d'amie
    # (la fiche et le bot disent la même chose) ; ni un administrateur.
    base.profil(903, "Porte et amie")
    base.instantane()
    asyncio.run(squadron.sync_squadron_membership(base, 903, {R_PORTE, R_AMIE_A}))
    assert base.profiles[903].escadrille_amie_id is None and base._ouvertes(903) == []
    assert asyncio.run(squadron.amie_du_membre(base, {R_PORTE, R_AMIE_A})) is None
    admin = int(ADMIN["id"])
    base.profil(admin, "Administrateur")
    asyncio.run(squadron.sync_squadron_membership(base, admin, {R_AMIE_A}))
    assert base.profiles[admin].escadrille_amie_id is None
    assert asyncio.run(squadron.amie_du_membre(base, {R_AMIE_A}, admin)) is None
    assert asyncio.run(squadron.amie_du_membre(base, {R_AMIE_A}, 902)) == 2

    # Une amie en sommeil ne se résout pas.
    base.squadrons[2].status = "sommeil"
    assert asyncio.run(squadron.amie_du_membre(base, {R_AMIE_A})) is None
    assert asyncio.run(squadron.amie_du_membre(base, {R_AMIE_B})) == 3
    assert asyncio.run(squadron.amie_du_membre(base, {R_ALPHA, R_AMIE_B})) is None


# --- 2 à 4 : le bot ----------------------------------------------------------------------------


def _clics(monkeypatch, prive, admises=()):
    """Un clic de bouton : la porte ne rend que le rôle de l'escadre ; `appliquer_roles` et la
    base sont ceux de l'application. Rend `(clic, base, ecrites)`."""
    _occurrences(monkeypatch)
    _admins(monkeypatch)
    monkeypatch.setattr(auth_mod, "_app_access_cache", {R_ALPHA})   # la porte, lue par la synchro de la fiche
    ecrites = []

    async def portes(db):
        return {R_ALPHA}

    async def ecrire(db, **kw):
        ecrites.append(kw["profile_id"])

    monkeypatch.setattr(discord_rsvp, "_app_access_role_ids", portes)
    monkeypatch.setattr(discord_rsvp, "set_presence_state", ecrire)
    evenement = _evenement(prive=prive)
    base = _base()
    base.profiles.clear()
    base.events[evenement.id] = evenement
    base.admissions = {(evenement.id, a) for a in admises}
    base.instantane()

    def clic(user_id, roles):
        return asyncio.run(discord_rsvp._handle_rsvp_click(base, {
            "data": {"custom_id": f"rsvp:v1:{evenement.id}:{evenement.start_at.date().isoformat()}:present"},
            "member": {"user": {"id": str(user_id), "username": "pilote"}, "roles": roles},
        }))

    return clic, base, ecrites


def test_clic_amie_public(monkeypatch):
    clic, base, ecrites = _clics(monkeypatch, prive=False)
    rendu = clic(PILOTE_A, [R_AMIE_A])
    assert rendu["type"] == 7 and ecrites == [PILOTE_A]
    # La fiche naît avec son amie, sans appartenance ; « Free Agent ».
    fiche = base.profiles[PILOTE_A]
    assert fiche.escadrille_amie_id == 2 and fiche.squadron == "Free Agent"
    assert base._ouvertes(PILOTE_A) == [] and fiche.archived_at is None
    # Un rôle qui n'ouvre rien : toujours refusé, rien d'écrit.
    rendu = clic(PILOTE_B + 1, ["700000000000000999"])
    assert rendu["type"] == 4 and rendu["data"]["content"].startswith("Accès non autorisé")
    assert ecrites == [PILOTE_A] and set(base.profiles) == {PILOTE_A}


def test_clic_amie_prive_admise(monkeypatch):
    clic, base, ecrites = _clics(monkeypatch, prive=True)
    (evenement,) = base.events.values()
    base.admissions = {(evenement.id, 2)}
    rendu = clic(PILOTE_A, [R_AMIE_A])
    assert rendu["type"] == 7 and ecrites == [PILOTE_A]
    assert base.profiles[PILOTE_A].escadrille_amie_id == 2


def test_clic_amie_prive_non_admise(monkeypatch):
    clic, base, ecrites = _clics(monkeypatch, prive=True, admises=(3,))   # le privé n'admet que B
    rendu = clic(PILOTE_A, [R_AMIE_A])
    assert rendu == {"type": 4, "data": {"flags": 64, "content": "Cet évènement est réservé à l'escadre."}}
    # Ni fiche ni réponse : le refus passe avant toute écriture.
    assert base.profiles == {} and ecrites == []
    # Une amie admise passe ; un membre de l'escadre, jamais touché par le privé.
    assert clic(PILOTE_B, [R_AMIE_B])["type"] == 7
    assert clic(MEMBRE, [R_ALPHA])["type"] == 7
    assert ecrites == [PILOTE_B, MEMBRE]
    # Aucun privé n'admet d'amie par défaut.
    base.admissions = set()
    assert clic(PILOTE_B, [R_AMIE_B])["type"] == 4


# --- 5 et 6 : l'évènement ----------------------------------------------------------------------


def _base_prive(monkeypatch):
    """Un privé qui admet l'amie A ; des réponses de son pilote (une passée, deux à venir) et
    d'un membre de l'escadre."""
    horizons = _routes_evenements(monkeypatch)
    ev = _evenement(prive=True, jour=1)
    base = _base()
    base.events[ev.id] = ev
    base.admissions = {(ev.id, 2)}
    passee, demain, apres = _jour(-3), _jour(1), _jour(8)
    for jour in (passee, demain, apres):
        base.reponse(ev, jour, PILOTE_A)
    base.reponse(ev, demain, MEMBRE)
    base.instantane()
    return horizons, ev, base, (passee, demain, apres)


def test_patch_retire_amie_409(monkeypatch):
    horizons, ev, base, (passee, demain, apres) = _base_prive(monkeypatch)
    # Un porteur d'un rôle ami, sans amie, a une réponse à venir : sur un privé qui l'était déjà,
    # il ne compte pas (déclarer un rôle ami plus tard ne retire rien).
    base.profil(AMI_ID, "Ami", roles=[ROLE_AMI])
    base.capacites = {(ROLE_AMI, "planif.ami")}
    base.reponse(ev, demain, AMI_ID)
    base.instantane()
    avant = base.reponses()
    deposes = _mp(monkeypatch)

    # Garder l'amie, ou en ajouter une : rien ne se retire.
    rendu = _patch(base, ev, {"amies": [2, 3]})
    assert rendu["amies"] == [2, 3] and base.admissions == {(ev.id, 2), (ev.id, 3)}
    assert base.reponses() == avant and deposes == [] and base.journal == []
    base.admissions, base.ajouts = {(ev.id, 2)}, []
    base.instantane()

    # Retirer l'amie : 409 qui compte ses deux réponses à venir, rien d'écrit.
    with pytest.raises(HTTPException) as e:
        _patch(base, ev, {"amies": []})
    assert e.value.status_code == 409
    assert e.value.detail == {"code": "amis_a_retirer", "reponses": 2, "personnes": 1}
    assert base.admissions == {(ev.id, 2)} and base.reponses() == avant and base.journal == []

    # Confirmé : l'admission, les deux réponses à venir, un MP après le commit, le journal.
    rendu = _patch(base, ev, {"amies": []}, retirer_amis=True)
    assert rendu["amies"] == [] and base.admissions == set()
    assert base.reponses() == avant - {(ev.id, demain, PILOTE_A), (ev.id, apres, PILOTE_A)}
    assert rendu["amis_retires"] == {"reponses": 2, "personnes": 1, "mp_refuses": 0, "mp_echecs": 0}
    assert deposes == [(str(PILOTE_A), MP_FR)]
    assert [(j.action, j.objet, j.lignes) for j in base.journal] == [
        ("planif.prive", "Soirée", [{"champ": "profile_ids", "ajoutes": [], "retires": [str(PILOTE_A)]}])
    ]
    assert horizons[-1] == ev.id

    # Rendre privé un évènement public : le porteur d'un rôle ami et l'amie non admise y perdent
    # leurs réponses -- le rôle ami ne compte qu'à ce passage.
    ev.prive = False
    base.admissions = set()
    base.reponse(ev, demain, PILOTE_B)
    base.instantane()
    with pytest.raises(HTTPException) as e:
        _patch(base, ev, {"prive": True, "amies": []})
    assert e.value.detail == {"code": "amis_a_retirer", "reponses": 2, "personnes": 2}
    # Admise au même geste : sa réponse reste.
    rendu = _patch(base, ev, {"prive": True, "amies": [3]}, retirer_amis=True)
    assert rendu["amies"] == [3] and (ev.id, demain, PILOTE_B) in base.reponses()
    assert (ev.id, demain, AMI_ID) not in base.reponses()

    # Les admissions n'existent que sur un privé : un évènement public créé avec des amies n'en
    # garde aucune, et un privé rendu public efface les siennes.
    corps = EventCreate(type="jeulibre", title="Soirée", start_at="2026-12-20T20:30:00+01:00", amies=[2])
    cree = asyncio.run(events.create_event(corps, ADMIN, base))
    assert cree["amies"] == [] and not any(a[0] == uuid.UUID(cree["id"]) for a in base.admissions)
    assert base.admissions == {(ev.id, 3)}
    rendu = _patch(base, ev, {"prive": False})
    assert rendu["amies"] == [] and base.admissions == set()


def test_amies_inconnue_422(monkeypatch):
    _routes_evenements(monkeypatch)
    ev = _evenement(prive=True)
    base = _base()
    base.escadrille(4, "AMIE-DORT", None, amie=True, status="sommeil")
    base.events[ev.id] = ev
    base.instantane()

    # Ni une escadrille de l'escadre, ni une amie en sommeil, ni un identifiant inconnu.
    for faux in ([1], [4], [99], [2, 99]):
        with pytest.raises(HTTPException) as e:
            _patch(base, ev, {"amies": faux})
        assert e.value.status_code == 422 and e.value.detail == {"code": "amie_inconnue"}
        corps = EventCreate(type="jeulibre", title="Soirée", start_at="2026-12-20T20:30:00+01:00", prive=True, amies=faux)
        with pytest.raises(HTTPException) as e:
            asyncio.run(events.create_event(corps, ADMIN, base))
        assert e.value.status_code == 422 and e.value.detail == {"code": "amie_inconnue"}
    assert base.admissions == set()

    # À la création : aucune par défaut ; avec une amie, l'admission s'écrit.
    assert EventCreate(type="jeulibre", title="Soirée", start_at="2026-12-20T20:30:00+01:00").amies == []
    corps = EventCreate(type="jeulibre", title="Soirée", start_at="2026-12-20T20:30:00+01:00", prive=True, amies=[3, 2, 3])
    cree = asyncio.run(events.create_event(corps, ADMIN, base))
    assert cree["amies"] == [2, 3]
    assert base.admissions == {(uuid.UUID(cree["id"]), 2), (uuid.UUID(cree["id"]), 3)}
    assert asyncio.run(events.get_event(uuid.UUID(cree["id"]), ADMIN, base))["amies"] == [2, 3]

    # La liste vaut pour toute la série : refusée en portée occurrence.
    with pytest.raises(HTTPException) as e:
        _patch(base, ev, {"amies": [2]}, scope="occurrence", occ_date=ev.start_at.date())
    assert e.value.status_code == 400
    assert EventPatchBody().amies is None


# --- 7 et 8 : le Centre ------------------------------------------------------------------------


def _centre(monkeypatch):
    """Les routes du Centre sans leurs effets de bord ; rend `(appels, horizons)` : les appels
    demandés et les évènements dont l'horizon est à refaire."""
    _admins(monkeypatch)
    appels, horizons = [], []
    monkeypatch.setattr(command_api.appel, "demander_appel", appels.append)
    monkeypatch.setattr(command_api, "publish_invalidate", lambda *a, **k: None)
    monkeypatch.setattr(command_api, "_schedule_reproject_event_horizon_safe", horizons.append)
    return appels, horizons


def _modifier(base, id_, user=ADMIN, retirer_amis=False, confirmer_membres=False, **corps):
    return asyncio.run(command_api.update_squadron(
        id_, command_api.SquadronUpdatePayload(**corps), retirer_amis=retirer_amis,
        confirmer_membres=confirmer_membres, user=user, db=base))


def test_marquer_amie_avec_membres_409(monkeypatch):
    appels, _ = _centre(monkeypatch)
    base = _base()
    base.escadrille(4, "T-VIDE", "700000000000000604")
    base.profil(901, "Membre 901", escadrille="T-VIDE", roles={"700000000000000604", "700000000000000999"})
    base.profil(902, "Membre 902", escadrille="T-VIDE", roles={"700000000000000604"})
    base.membre(901, 4)
    base.membre(902, 4)
    base.instantane()
    synchros = []

    async def espion(db, profile_id, roles):
        synchros.append((profile_id, set(roles)))
        return "Free Agent"

    monkeypatch.setattr(command_api, "sync_squadron_membership", espion)

    # Une escadrille en sommeil ne devient pas amie : 409, rien d'écrit.
    base.escadrille(5, "T-DORT", None, status="sommeil")
    base.instantane()
    with pytest.raises(HTTPException) as e:
        _modifier(base, 5, amie=True)
    assert e.value.status_code == 409 and e.value.detail == {"code": "escadrille_en_sommeil"}
    assert base.squadrons[5].amie is False and appels == [] and base.journal == []

    # Des appartenances ouvertes : 409 avec leur compte, rien d'écrit.
    with pytest.raises(HTTPException) as e:
        _modifier(base, 4, amie=True)
    assert e.value.status_code == 409 and e.value.detail == {"code": "escadrille_avec_membres", "membres": 2}
    assert base.squadrons[4].amie is False and appels == [] and base.journal == []

    assert synchros == []

    # Une escadrille en sommeil : le sommeil passe avant le compte, même confirmé.
    with pytest.raises(HTTPException) as e:
        _modifier(base, 5, confirmer_membres=True, amie=True)
    assert e.value.detail == {"code": "escadrille_en_sommeil"}

    # Confirmé : marquée ; le journal liste les membres, la synchro de chacun passe après le commit, puis l'appel.
    rendu = _modifier(base, 4, confirmer_membres=True, amie=True)
    assert rendu["amie"] is True and base.squadrons[4].amie is True and appels == ["escadrilles"]
    assert [(j.action, j.objet, j.lignes) for j in base.journal] == [
        ("squadron.edit", "T-VIDE", [
            {"champ": "amie", "avant": False, "apres": True},
            {"champ": "profile_ids", "ajoutes": [], "retires": ["901", "902"]},
        ])
    ]
    assert sorted(synchros, key=lambda s: s[0]) == [
        (901, {"700000000000000604", "700000000000000999"}), (902, {"700000000000000604"}),
    ]

    # Réservée à l'administrateur.
    with pytest.raises(HTTPException) as e:
        _modifier(base, 3, user={"id": str(MEMBRE), "roles": []}, amie=False)
    assert e.value.status_code == 403
    assert base.squadrons[3].amie is True

    # Une amie ne s'endort ni ne se supprime : 409, rien d'écrit.
    for route in (command_api.sleep_squadron, command_api.delete_squadron):
        with pytest.raises(HTTPException) as e:
            asyncio.run(route(4, ADMIN, base))
        assert e.value.status_code == 409 and e.value.detail == {"code": "escadrille_amie"}
    assert base.squadrons[4].status == "actif" and 4 in base.squadrons


def test_oter_marque_retire_reponses(monkeypatch):
    appels, horizons = _centre(monkeypatch)
    ev = _evenement(prive=True, jour=1)
    base = _base()
    base.events[ev.id] = ev
    base.admissions = {(ev.id, 2), (ev.id, 3)}
    public = _evenement(prive=False, jour=1)
    base.events[public.id] = public
    passee, demain, apres = _jour(-3), _jour(1), _jour(8)
    for jour in (passee, demain, apres):
        base.reponse(ev, jour, PILOTE_A)
    base.reponse(ev, demain, PILOTE_B)        # une autre amie : intacte
    base.reponse(public, demain, PILOTE_A)    # un évènement public : intact
    base.instantane()
    avant = base.reponses()

    # Les réponses à venir de l'amie aux privés qui l'admettent : 409 qui compte, rien d'écrit.
    with pytest.raises(HTTPException) as e:
        _modifier(base, 2, amie=False)
    assert e.value.status_code == 409
    assert e.value.detail == {"code": "amis_a_retirer", "reponses": 2, "personnes": 1}
    assert base.squadrons[2].amie is True and base.reponses() == avant
    assert base.admissions == {(ev.id, 2), (ev.id, 3)} and base.profiles[PILOTE_A].escadrille_amie_id == 2
    assert base.journal == [] and appels == []

    # Confirmé : les réponses, les admissions, la marque de ses fiches ; le journal, puis l'appel.
    rendu = _modifier(base, 2, retirer_amis=True, amie=False)
    assert rendu["amie"] is False and base.squadrons[2].amie is False
    assert base.reponses() == avant - {(ev.id, demain, PILOTE_A), (ev.id, apres, PILOTE_A)}
    assert base.admissions == {(ev.id, 3)}
    assert base.profiles[PILOTE_A].escadrille_amie_id is None and base.profiles[PILOTE_B].escadrille_amie_id == 3
    assert [(j.action, j.objet, j.lignes) for j in base.journal] == [
        ("squadron.edit", "AMIE-A", [
            {"champ": "amie", "avant": True, "apres": False},
            {"champ": "profile_ids", "ajoutes": [], "retires": [str(PILOTE_A)]},
        ])
    ]
    assert appels == ["escadrilles"] and horizons == [ev.id]

    # Une seule réponse : le 409 la compte ; sans réponse à retirer, la marque s'ôte d'elle-même.
    with pytest.raises(HTTPException) as e:
        _modifier(base, 3, amie=False)
    assert e.value.detail == {"code": "amis_a_retirer", "reponses": 1, "personnes": 1}
    base.presences = {i: p for i, p in base.presences.items() if p.profile_id != PILOTE_B}
    base.instantane()
    rendu = _modifier(base, 3, amie=False)
    assert rendu["amie"] is False and base.profiles[PILOTE_B].escadrille_amie_id is None
    assert base.admissions == set() and appels == ["escadrilles", "escadrilles"]


# --- 9 et 10 : hors de l'escadre, sous son nom ---------------------------------------------------


def test_amie_hors_escadre(monkeypatch):
    _admins(monkeypatch)
    base = _base()

    async def personne(db):
        return set()

    async def aucun(db):
        return {}

    monkeypatch.setattr(effectif, "hors_effectif", personne)
    monkeypatch.setattr(debrief_api, "_significant_object_ids_par_session", aucun)

    # L'ORBAT : l'escadrille de l'escadre seule ; l'effectif ne compte pas le pilote d'une amie.
    escadre = asyncio.run(debrief_api.get_escadre(ADMIN, base))
    assert [s["designation"] for s in escadre["squadrons"]] == ["ALPHA"]
    assert [m["name"] for m in escadre["squadrons"][0]["members"]] == ["Pilote ALPHA"]
    assert escadre["free_agents"] == []

    # La config d'escadre de Mission Plan : de même.
    vues = []

    class _Session:
        async def __aenter__(self):
            return base

        async def __aexit__(self, *a):
            return False

    def fabriquer(escadre_, escadrilles, *a):
        vues.append([s.designation for s in escadrilles])
        return b"{}"

    monkeypatch.setattr(main_mod, "AsyncSessionLocal", lambda: _Session())
    monkeypatch.setattr(main_mod.wing_config, "en_memoire", fabriquer)
    reponse = asyncio.run(main_mod.wing_config_suite(SimpleNamespace(headers={}), ADMIN))
    assert reponse.status_code == 200 and vues == [["ALPHA"]]

    # L'annuaire du Centre : le pilote de l'escadre y est, celui d'une amie non.
    membres = asyncio.run(command_api.list_command_members(base))
    assert [m["name"] for m in membres["members"]] == ["Pilote ALPHA"]

    # Lot « rr-v1.1.0+34 » : l'écran Droits reçoit la marque de chaque escadrille (les amies
    # restent servies pour la qualification des rôles ; l'écran des chefs les écarte).
    droits = asyncio.run(command_api.get_rights(ADMIN, base))
    assert [(s["designation"], s["amie"]) for s in droits["squadrons"]] == [
        ("ALPHA", False), ("AMIE-A", True), ("AMIE-B", True)
    ]
    assert membres["hors_effectif"] == []


def test_roster_nom_amie(monkeypatch):
    _routes_evenements(monkeypatch)
    ev = _evenement(prive=False, jour=1)
    base = _base()
    base.events[ev.id] = ev
    jour = ev.start_at.date()
    base.reponse(ev, jour, PILOTE_A)
    base.reponse(ev, jour, MEMBRE, etat="maybe")
    base.instantane()

    # La fiche de l'évènement : la désignation de l'amie, `amie: true` ; l'escadre inchangée.
    fiche = asyncio.run(events.get_occurrence_detail(ev.id, jour, ADMIN, base))
    (pilote,) = fiche["roster"]["present"]
    assert (pilote["name"], pilote["squadron"], pilote["amie"]) == ("Pilote A", "AMIE-A", True)
    (membre,) = fiche["roster"]["maybe"]
    assert (membre["name"], membre["squadron"], membre["amie"]) == ("Pilote ALPHA", "ALPHA", False)

    # Le Tableau hebdo : les fiches, sous le nom de leur amie.
    async def aucun(db, a, b):
        return [], {}

    monkeypatch.setattr(events, "_load_events_and_overrides", aucun)
    hebdo = asyncio.run(events.hebdo(jour, ADMIN, base))
    par_nom = {m["name"]: (m["squadron"], m["amie"]) for m in hebdo["members"]}
    assert par_nom == {"Pilote A": ("AMIE-A", True), "Pilote B": ("AMIE-B", True), "Pilote ALPHA": ("ALPHA", False)}

    # Le choix du pilote d'un bordereau : de même.
    membres = asyncio.run(debrief_api.list_debrief_members(ADMIN, base))["members"]
    par_nom = {m["name"]: (m["squadron"], m["amie"]) for m in membres}
    assert par_nom == {"Pilote A": ("AMIE-A", True), "Pilote B": ("AMIE-B", True), "Pilote ALPHA": ("ALPHA", False)}
