"""Router `/api/command/*` — Centre de Commandement, socle (lot 3.1) +
routes de lecture (lot 3.2b Volet 3 : /squadrons ; lot 3.2c Volet 3 :
/members) + droits (lot 3.2d Volet 3, premier temps) + l'appel (lot
« L'appel » : /members/appel).

Monté sous `/command` par ce module ; le préfixe `/api` est appliqué par le
router parent (`app/api.py`), même patron que `debrief_router`. Aucune
garde route par route ici -- le verrou est déjà posé au point de montage
unique (`app/api.py`, `Depends(require_command_access)`), cf. spec Socle
v1.1 §11 point 2. Les contrôles d'autorité du Volet 3 (admin, leader d'une
escadrille précise) ne sont PAS des gardes d'accès au module : ce sont des
contrôles métier à l'intérieur d'un module déjà verrouillé -- ils lèvent
403, jamais un `Depends` supplémentaire (Lot 3.2d §7, motif d'arrêt sinon).
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, StrictBool
from sqlalchemy import delete, func, select, text, update
from sqlalchemy import and_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

import uuid

from app import agent as agent_mod
from app import agent_etat, agent_machine, agent_missions, agent_ordres, agent_rapport, agent_versions
from app import appel, connexion_secours, crests, demandes, discord_etat, effectif, relances, reglages, sauvegardes, sauvegardes_auto
from app.auth import (
    CLE_ACCES_SERVEUR,
    _app_access_role_ids,
    acces_serveur_ouvert,
    echeance_initiale,
    echeance_prolongee,
    get_current_user,
    has_app_access,
    identifiant_discord_valide,
    invalidate_acces_serveur_cache,
    invalidate_app_access_cache,
    invitation_active,
)
from app.capabilities import (
    AGENT_PILOT,
    can_admin_squadron,
    can_delete_campaigns,
    can_manage_campaigns,
    has_command_access,
    is_admin,
    peut_gerer_missions,
    peut_piloter_agent,
)
from app.config import settings
from app.db import get_db
from app.command import acces, journal
from app.debrief import categorize, referentiel
from app.debrief.api import _fiche_publique, clause_session_avec_vol
from app.debrief_models import (
    Campaign,
    DebriefEvent,
    DebriefFlight,
    DebriefGraveyard,
    DebriefSession,
    DebriefUnitCategory,
    ReferentielArme,
)
from app.depots import _controler_miz, _recevoir_mission      # lot « rr-v2.0.1+47 » : la réception d'une mission, réemployée
from app.discord_rsvp import _bot_request
from app.events import (
    _build_name_strip_regex,
    _callsign,
    _premiere_date_touchee,
    _schedule_reproject_event_horizon_safe,
)
from app.realtime import publish_invalidate
from app.squadron import joindre_escadrilles, sync_squadron_membership
from app.models import (
    AccountCapability,
    AgentCalque,
    AgentJeton,
    AgentRapport,
    AgentRrlog,
    AgentServeur,
    AgentVersionDesignee,
    CommandJournal,
    Event,
    EventEscadrilleAmie,
    Invitation,
    Presence,
    Profile,
    Reglage,
    RoleCapability,
    SauvegardeAutoReglage,
    Squadron,
    SquadronMembership,
    Wing,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/command")


class ChefRolePayload(BaseModel):
    """Corps de `PUT /command/rights/chef-role` (§7.6). `role_id` nul
    retire la ligne sans en poser d'autre."""

    role_id: Optional[str] = None


class SquadronLeaderPayload(BaseModel):
    """Corps de `PUT /command/squadrons/{id}/leader` (§7.3). `profile_id`
    nul retire le chef sans en poser d'autre."""

    profile_id: Optional[str] = None


class SquadronDeputyPayload(BaseModel):
    """Corps de `PUT /command/squadrons/{id}/deputy` (§7.4). Même forme
    que `SquadronLeaderPayload` -- `profile_id` nul retire l'adjoint sans
    en poser d'autre."""

    profile_id: Optional[str] = None


class EventEditorsPayload(BaseModel):
    """Corps de `PUT /command/rights/event-editors` (§7.5). Remplacement
    COMPLET des deux listes -- pas une modification incrémentale."""

    role_ids: list[str] = []
    profile_ids: list[str] = []


class AppAccessPayload(BaseModel):
    """Corps de `PUT /command/rights/app-access` (Lot 3.2d Volet 3, second
    temps, §6.2). Remplacement COMPLET de la liste -- même patron que
    `EventEditorsPayload`."""

    role_ids: list[str] = []


class ServerAccessPayload(BaseModel):
    """Lot « L'accès de tout le serveur » -- corps de `PUT /command/rights/server-access` :
    l'option « tout le serveur Discord », un booléen strict (ni « 1 », ni « true » en texte)."""

    actif: StrictBool


class DebriefAccessPayload(BaseModel):
    """Corps de `PUT /command/rights/debrief-access` (brief « Accès au
    module Débriefing », 22 août 2026). Remplacement COMPLET de la liste
    -- même patron que `EventEditorsPayload` / `AppAccessPayload`. Route
    dédiée comme `app-access` (une porte de module a sa route, ne rejoint
    pas `PUT /rights/content` qui porte les droits sur les objets) --
    mais SANS ses deux garde-fous (409 sur liste vide, invalidation de
    cache) : vider cette liste ne ferme aucune porte, `debrief.access`
    n'est ni cachée ni lue à chaque requête (§4/§5 du brief)."""

    role_ids: list[str] = []


class AgentPilotPayload(BaseModel):
    """Lot « /dcs et « Piloter l'agent » » (`rr-v1.3.0+61`) -- corps de `PUT /command/rights/agent-pilot`. Remplacement COMPLET
    de la liste des rôles qui envoient des ordres à l'agent (capacité `agent.pilot`), même patron que `DebriefAccessPayload`."""

    role_ids: list[str] = []


class AmisPayload(BaseModel):
    """Lot « L'évènement privé » (C1) -- corps de `PUT /command/rights/amis`.
    Remplacement COMPLET de la liste des rôles « amis » (capacité `planif.ami`),
    même patron que `DebriefAccessPayload`."""

    role_ids: list[str] = []


class RelancesPayload(BaseModel):
    """Corps de `PUT /command/rights/relances` (lot « Les relances », R7 ;
    étendu par le lot « Les relances nominatives », R3). Remplacement COMPLET
    des deux listes -- les rôles destinataires et les comptes destinataires
    --, même patron que `EventEditorsPayload`. Une clé absente vaut une liste
    vide. Deux listes vides sont permises : aucun MP ne part, la liste reste à
    l'écran Membres."""

    role_ids: list[str] = []
    profile_ids: list[str] = []


class ContentRightsPayload(BaseModel):
    """Corps de `PUT /command/rights/content` (Lot 3.3, §3 ; étendu Lot
    3.4, §6). Remplacement COMPLET des quatre listes -- même patron que
    `EventEditorsPayload` / `AppAccessPayload`. Par rôle Discord
    UNIQUEMENT, aucun octroi nominatif (`account_capability` n'est pas
    concernée : elle porte `event.create` et `relances.destinataire`). Pas de 409 sur
    liste vide : vider ces listes ne ferme aucune porte -- les
    administrateurs conservent les quatre droits en dur, et le créateur
    d'un événement peut toujours modifier le sien (§3, différence assumée
    avec `app.access`). `campaign_manage_role_ids`/`campaign_delete_role_ids`
    neufs au Lot 3.4 : un seul droit pour créer ET modifier une campagne
    (même métier, même objet), la suppression en distincte à part
    (arbitrage du porteur du 22 août)."""

    session_edit_role_ids: list[str] = []
    event_edit_any_role_ids: list[str] = []
    campaign_manage_role_ids: list[str] = []
    campaign_delete_role_ids: list[str] = []


class WingUpdatePayload(BaseModel):
    """Corps de `PATCH /command/wing` (lot « L'écran Escadre du Centre »).
    Champs PRÉSENTS seulement -- `model_fields_set` distingue « absent » de
    « remis à vide », même patron que `SquadronUpdatePayload`."""

    designation: Optional[str] = None
    full_name: Optional[str] = None
    period: Optional[str] = None
    sigle: Optional[str] = None
    tag: Optional[str] = None


class SauvegardeAutoPayload(BaseModel):
    """Corps de `PUT /command/archives/automatique` (lot « Les sauvegardes
    automatiques ») : la fréquence en heures et la rétention, les deux requises.
    `sauvegardes_auto.valider_reglage` dit lesquelles sont permises."""

    intervalle_h: int
    garder: int


class SquadronCreatePayload(BaseModel):
    """Corps de `POST /command/squadrons` (Lot 3.2e, volet ①, §Volet C).
    `discord_role_id` nul -> escadrille active sans rattachement (le
    bandeau « partiel » le signale déjà, cf. 3.2b). Lot « L'identité de
    l'escadrille » (R189) : seul l'identifiant est requis ; le callsign et
    le nom complet sont facultatifs."""

    designation: Optional[str] = None
    callsign: Optional[str] = None
    full_name: Optional[str] = None
    discord_role_id: Optional[str] = None
    # Lot « Les escadrilles amies » (R1091) : marquer l'escadrille « amie » dès la création.
    amie: Optional[bool] = None
    # Lot « Un membre peut appartenir à plusieurs escadrilles » : marquer l'escadrille « de
    # réserve » dès la création (administrateur seul ; jamais avec `amie`, 422).
    reserve: Optional[bool] = None


class LiveryPayload(BaseModel):
    """Lot « La config d'escadre de Mission Plan fabriquée par le Centre » -- une
    livrée d'escadrille telle que le PATCH la reçoit. Aucun champ n'est exigé
    ici : c'est `_normaliser_livrees` qui refuse, avec ses messages."""

    name: Optional[str] = None
    aircraft: list[str] = []
    jeu: bool = False


class SquadronUpdatePayload(BaseModel):
    """Corps de `PATCH /command/squadrons/{id}` (§6.1). Champs PRÉSENTS
    seulement -- `model_fields_set` distingue "absent" de "remis à vide",
    même patron que `SessionEditPayload` (app/debrief/schemas.py).
    `discord_role_id` est le SEUL champ réservé à l'administrateur (§6.1) ;
    `designation`/`callsign`/`full_name` sont ouverts au chef et à l'adjoint
    (§5.1, lot « L'identité de l'escadrille »), comme
    `aircraft` (lot « L'appareil de l'escadrille »), normalisé par
    `_normalize_aircraft`. Lot « La config d'escadre de Mission Plan fabriquée
    par le Centre » : `nickname` (60 caractères, comme `full_name` sinon), `liveries` et `default_liveries`, normalisées par
    `_normaliser_livrees` et `_normaliser_defauts`, ouvertes au chef et à
    l'adjoint comme `aircraft`."""

    designation: Optional[str] = None
    callsign: Optional[str] = None
    full_name: Optional[str] = None
    discord_role_id: Optional[str] = None
    aircraft: Optional[list[str]] = None
    nickname: Optional[str] = None
    liveries: Optional[list[LiveryPayload]] = None
    default_liveries: Optional[dict[str, str]] = None
    # Lot « Les escadrilles amies » (R1091) : la marque « amie », réservée à l'administrateur
    # comme `discord_role_id`.
    amie: Optional[bool] = None
    # Lot « Un membre peut appartenir à plusieurs escadrilles » : la marque « réserve », réservée à
    # l'administrateur comme `amie`, et jamais avec elle (422).
    reserve: Optional[bool] = None


class SquadronWakePayload(BaseModel):
    """Corps de `PUT /command/squadrons/{id}/wake` (§2 point 5, §6.2).
    `discord_role_id` OBLIGATOIRE fonctionnellement -- vérifié en 409, pas
    en 422 de schéma (nul/absent traités identiquement, cf. §Volet C)."""

    discord_role_id: Optional[str] = None


class CampaignUpsertPayload(BaseModel):
    """Corps de `POST /command/campaigns` (Lot 3.4, §3/§6). Une SEULE
    route pour créer ET modifier -- même bloc de formulaire côté écran
    (§3 : « Un seul bloc. Modifier une campagne le bascule en édition »),
    même geste côté route : `id` absent -> création, `id` présent ->
    modification de la campagne désignée. `name` reste le seul champ
    obligatoire dans les deux cas (vérifié dans la route, pas ici -- même
    raison que `SquadronUpdatePayload` : le message d'erreur diffère
    entre absence et valeur vide). `status`/`sim` ont une valeur de repli
    à la création (`en_cours`/`dcs`) appliquée dans la route, jamais ici."""

    id: Optional[str] = None
    name: Optional[str] = None
    sim: Optional[str] = None
    map_name: Optional[str] = None
    status: Optional[str] = None
    description: Optional[str] = None


AIRCRAFT_MAX = 8
AIRCRAFT_NAME_MAX = 40


def _normalize_aircraft(values: list[str] | None) -> list[str] | None:
    """Lot « L'appareil de l'escadrille » -- la liste des appareils déclarés au
    Centre, telle qu'elle s'enregistre : chaque nom débarrassé de ses espaces
    de bord, les vides retirés, les doublons retirés sans tenir compte de la
    casse, l'ordre de saisie gardé. Une liste vide s'enregistre `NULL` --
    rien de déclaré. Huit appareils au plus (arbitrage du porteur, R1086), 40
    caractères par nom : au-delà, refus 422, rien n'est écrit."""
    noms: list[str] = []
    for valeur in values or []:
        nom = str(valeur).strip()
        if nom and nom.casefold() not in {n.casefold() for n in noms}:
            noms.append(nom)
    if len(noms) > AIRCRAFT_MAX:
        raise HTTPException(status_code=422, detail=f"{AIRCRAFT_MAX} appareils au plus.")
    if any(len(n) > AIRCRAFT_NAME_MAX for n in noms):
        raise HTTPException(
            status_code=422,
            detail=f"Un nom d'appareil tient en {AIRCRAFT_NAME_MAX} caractères au plus.",
        )
    return noms or None


NICKNAME_MAX = 60
LIVREES_MAX = 30
LIVREE_NOM_MAX = 80


def _ecriture_appareil(valeur: str, appareils: list[str]) -> str | None:
    """L'appareil `valeur` écrit comme l'escadrille l'écrit (comparaison sans
    casse), ou `None` s'il n'en est pas."""
    cle = str(valeur).strip().casefold()
    for appareil in appareils:
        if appareil.casefold() == cle:
            return appareil
    return None


def _normaliser_livrees(values: list[dict] | None, appareils: list[str]) -> list[dict] | None:
    """Lot « La config d'escadre de Mission Plan fabriquée par le Centre » --
    les livrées d'une escadrille, telles qu'elles s'enregistrent. `appareils`
    sont ceux de l'escadrille APRÈS l'écriture en cours. Refus 422, rien n'est
    écrit, sur le premier défaut rencontré : plus de 30 livrées ; puis, livrée
    par livrée dans l'ordre de saisie, un nom vide ou de plus de 80
    caractères, un appareil que l'escadrille ne déclare pas, aucun appareil,
    un nom déjà vu (sans casse). Le nom perd ses espaces de bord ; chaque
    appareil est comparé sans casse et réécrit dans l'écriture de l'escadrille,
    ses doublons retirés ; `jeu` est gardé (faux par défaut) ; l'ordre de saisie
    est gardé ; une liste vide s'enregistre `NULL`."""
    values = list(values or [])
    if len(values) > LIVREES_MAX:
        raise HTTPException(
            status_code=422, detail=f"{LIVREES_MAX} livrées au plus par escadrille."
        )
    livrees: list[dict] = []
    vus: set[str] = set()
    for valeur in values:
        nom = str(valeur.get("name") or "").strip()
        if not nom:
            raise HTTPException(status_code=422, detail="Chaque livrée a un nom.")
        if len(nom) > LIVREE_NOM_MAX:
            raise HTTPException(
                status_code=422,
                detail=f"Le nom d'une livrée tient en {LIVREE_NOM_MAX} caractères.",
            )
        ecrits: list[str] = []
        for brut in valeur.get("aircraft") or []:
            if not str(brut).strip():
                continue
            ecrit = _ecriture_appareil(brut, appareils)
            if ecrit is None:
                raise HTTPException(
                    status_code=422,
                    detail=f"La livrée {nom} porte un appareil que l'escadrille ne déclare pas.",
                )
            if ecrit not in ecrits:
                ecrits.append(ecrit)
        if not ecrits:
            raise HTTPException(status_code=422, detail=f"La livrée {nom} n'a aucun appareil.")
        if nom.casefold() in vus:
            raise HTTPException(status_code=422, detail=f"La livrée {nom} est en double.")
        vus.add(nom.casefold())
        livrees.append({"name": nom, "aircraft": ecrits, "jeu": bool(valeur.get("jeu"))})
    return livrees or None


def _normaliser_defauts(values: dict | None, appareils: list[str]) -> dict | None:
    """Les livrées par défaut d'une escadrille, telles qu'elles s'enregistrent :
    chaque clé comparée sans casse aux appareils de l'escadrille (APRÈS
    l'écriture en cours) et réécrite dans leur écriture -- une clé qu'elle ne
    déclare pas est refusée en 422 ; la valeur perd ses espaces de bord, vide
    la clé part, plus de 80 caractères est refusé en 422. Un objet vide
    s'enregistre `NULL`. La valeur n'est pas confrontée aux livrées."""
    defauts: dict[str, str] = {}
    for cle, valeur in (values or {}).items():
        ecrit = _ecriture_appareil(cle, appareils)
        if ecrit is None:
            raise HTTPException(
                status_code=422,
                detail="La livrée par défaut porte un appareil que l'escadrille ne déclare pas.",
            )
        nom = str(valeur or "").strip()
        if len(nom) > LIVREE_NOM_MAX:
            raise HTTPException(
                status_code=422,
                detail=f"Le nom d'une livrée tient en {LIVREE_NOM_MAX} caractères.",
            )
        if nom:
            defauts[ecrit] = nom
        else:
            defauts.pop(ecrit, None)
    return defauts or None


def _elaguer_livrees(
    liveries: list | None, default_liveries: dict | None, appareils: list[str]
) -> tuple[list | None, dict | None]:
    """Pure. Un PATCH qui change les appareils sans toucher aux livrées élague
    ce qui est en base : un appareil retiré quitte chaque livrée (les autres
    sont réécrits dans la nouvelle écriture de l'escadrille), une livrée qui
    n'a plus d'appareil part, une livrée par défaut d'un appareil retiré part.
    Rend les deux valeurs, `None` quand elles sont vides."""
    livrees: list[dict] = []
    for livree in liveries or []:
        restants: list[str] = []
        for brut in livree.get("aircraft") or []:
            ecrit = _ecriture_appareil(brut, appareils)
            if ecrit is not None and ecrit not in restants:
                restants.append(ecrit)
        if restants:
            livrees.append({**livree, "aircraft": restants})
    defauts: dict[str, str] = {}
    for cle, valeur in (default_liveries or {}).items():
        ecrit = _ecriture_appareil(cle, appareils)
        if ecrit is not None:
            defauts[ecrit] = valeur
    return livrees or None, defauts or None


async def _roles_de(db: AsyncSession, capacite: str) -> list[str]:
    """Lot « Polish du Centre » -- les rôles qui portent `capacite`, triés : l'« avant »
    d'une écriture des écrans Droits, relevé avant que la route ne l'efface."""
    return sorted(
        str(r)
        for r in (
            await db.execute(
                select(RoleCapability.role_id).where(RoleCapability.capability == capacite)
            )
        ).scalars().all()
    )


async def _comptes_de(db: AsyncSession, capacite: str) -> list[str]:
    """Idem pour les comptes (`account_capability`), en texte, triés par identifiant."""
    return [
        str(p)
        for p in (
            await db.execute(
                select(AccountCapability.profile_id)
                .where(AccountCapability.capability == capacite)
                .order_by(AccountCapability.profile_id)
            )
        ).scalars().all()
    ]


def _est_amie(sq) -> bool:
    """Lot « Les escadrilles amies » : la marque « amie » d'une escadrille. Lecture tolérante --
    les doublures hors ligne des tests d'avant le lot (`SimpleNamespace`) n'ont pas la colonne :
    une escadrille sans marque n'est pas amie."""
    return bool(getattr(sq, "amie", False))


def _est_reserve(sq) -> bool:
    """Lot « Un membre peut appartenir à plusieurs escadrilles » : la marque « réserve » d'une
    escadrille. Lecture tolérante, comme `_est_amie` (les doublures hors ligne n'ont pas la
    colonne)."""
    return bool(getattr(sq, "reserve", False))


def _etat_escadrille(sq: Squadron) -> dict:
    """Lot « Polish du Centre » -- les champs que `squadron.edit` compare. Lot « La
    config d'escadre de Mission Plan fabriquée par le Centre » : deux listes de
    textes de plus, pour que le journal écrive ce qui est ajouté et retiré --
    `liveries` (« Nom (Mi-24P, Mi-8) ») et `default_liveries` (« Mi-24P : Nom »)."""
    return {
        "designation": sq.designation,
        "callsign": sq.callsign,
        "full_name": sq.full_name,
        "nickname": sq.nickname,
        "discord_role_id": sq.discord_role_id,
        "aircraft": list(sq.aircraft or []),
        "amie": _est_amie(sq),  # lot « Les escadrilles amies »
        "reserve": _est_reserve(sq),  # lot « plusieurs escadrilles »
        "liveries": [
            f"{l.get('name')} ({', '.join(l.get('aircraft') or [])})"
            for l in (sq.liveries or [])
        ],
        "default_liveries": [
            f"{appareil} : {nom}" for appareil, nom in (sq.default_liveries or {}).items()
        ],
    }


_CHAMPS_CAMPAGNE = ("name", "sim", "map_name", "status", "description")


def _etat_campagne(c: Campaign) -> dict:
    """Lot « Polish du Centre » -- les champs que `campaign.edit` compare."""
    return {k: getattr(c, k) for k in _CHAMPS_CAMPAGNE}


_CHAMPS_ESCADRE = ("designation", "full_name", "period", "sigle", "tag")


def _squadron_to_dict(sq: Squadron) -> dict:
    """Patron de `_campaign_to_dict` (`app/debrief/api.py`). Champs rendus :
    id, designation, callsign, full_name, status, discord_role_id, crest_sha,
    aircraft, nickname, liveries, default_liveries -- rien
    d'autre, pas de wing_id (colonne non affichée à ce lot, cf. brief
    §Volet 3). `crest_sha` ajouté au Lot 3.2e, volet ② (§5.2) ; `aircraft` au
    lot « L'appareil de l'escadrille », toujours une liste -- vide si rien
    n'est déclaré ; `callsign` et `full_name` au lot « L'identité de
    l'escadrille », `None` quand ils sont vides."""
    return {
        "id": sq.id,
        "designation": sq.designation,
        "callsign": sq.callsign,
        "full_name": sq.full_name,
        "nickname": sq.nickname,
        "status": sq.status,
        "discord_role_id": sq.discord_role_id,
        "crest_sha": sq.crest_sha,
        "aircraft": sq.aircraft or [],
        "liveries": sq.liveries or [],
        "default_liveries": sq.default_liveries or {},
        "amie": _est_amie(sq),  # lot « Les escadrilles amies » (R1091)
        "reserve": _est_reserve(sq),  # lot « Un membre peut appartenir à plusieurs escadrilles »
    }


def _campaign_full_dict(c: Campaign, mission_count: int) -> dict:
    """Forme complète pour l'écran Campagnes du Centre de Commandement
    (Lot 3.4, §3/§8 P5) -- distincte de `_campaign_to_dict()`
    (`app/debrief/api.py`), qui sert les sélecteurs du Débriefing et ne
    rend que `{id, name, status, sim}`. Celle-ci ajoute `map_name`
    (« Théâtre » à l'écran, le nom interne ne change pas, brief §3),
    `description` (saisie mais affichée nulle part dans ce lot -- doit
    tout de même revenir ici pour que le formulaire d'édition puisse la
    restituer) et `mission_count` (le compte du serveur, jamais déduit
    côté client, §7)."""
    return {
        "id": str(c.id),
        "name": c.name,
        "sim": c.sim,
        "map_name": c.map_name,
        "status": c.status,
        "description": c.description,
        "mission_count": mission_count,
    }


@router.get("/squadrons")
async def list_command_squadrons(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Patron de route de lecture : `list_campaigns`
    (`app/debrief/api.py`). Tri `Squadron.id` croissant -- l'ordre de
    résolution de `_resolve_squadron_ids()` (`app/squadron.py`), pas un
    ordre alphabétique flatteur.

    Lot 3.2e, volet ① : ajoute `you` -- `is_admin` et l'appartenance
    OUVERTE de l'agissant (`squadron_id`, `role`). Le serveur reste seul
    juge à l'écriture (`can_admin_squadron()`, §6) ; ce bloc sert
    uniquement à l'écran à savoir quelles lignes proposer en édition, sans
    dupliquer la règle d'autorité côté client."""
    result = await db.execute(select(Squadron).order_by(Squadron.id.asc()))
    squadrons = result.scalars().all()

    # Effectif courant par escadrille (appartenances OUVERTES) -- annonce
    # de la conséquence d'un endormissement (§7.3, cc_sqn_sleep_confirm).
    counts = dict(
        (
            await db.execute(
                select(SquadronMembership.squadron_id, func.count())
                .where(SquadronMembership.ended_at.is_(None))
                .group_by(SquadronMembership.squadron_id)
            )
        ).all()
    )

    # Lot « Supprimer une escadrille en sommeil » : TOUTES les appartenances, ouvertes et closes --
    # ce que la suppression efface avec l'escadrille (cc_sqn_delete_confirm).
    totaux = dict(
        (
            await db.execute(
                select(SquadronMembership.squadron_id, func.count())
                .group_by(SquadronMembership.squadron_id)
            )
        ).all()
    )

    squadrons_payload = []
    for sq in squadrons:
        entry = _squadron_to_dict(sq)
        entry["member_count"] = counts.get(sq.id, 0)
        entry["membership_count"] = totaux.get(sq.id, 0)
        squadrons_payload.append(entry)

    actor_id = int(user["id"])
    own_stmt = (
        select(SquadronMembership.squadron_id, SquadronMembership.role)
        .where(
            SquadronMembership.profile_id == actor_id,
            SquadronMembership.ended_at.is_(None),
        )
        .order_by(SquadronMembership.squadron_id.asc())
    )
    own = (await db.execute(own_stmt)).all()

    # Lot « Un membre peut appartenir à plusieurs escadrilles » : `you` est une LISTE, une entrée par
    # appartenance ouverte (ordre des ids) ; chaque entrée porte `is_admin`. Sans appartenance, une
    # seule entrée `{is_admin, squadron_id: null, role: null}` : `you[0].is_admin` se lit toujours.
    admin = is_admin(user)
    return {
        "squadrons": squadrons_payload,
        "you": (
            [{"is_admin": admin, "squadron_id": sid, "role": role} for sid, role in own]
            or [{"is_admin": admin, "squadron_id": None, "role": None}]
        ),
    }


# =========================================================================
# Lot 3.2e « Les Escadrilles », volet ① -- les quatre routes d'écriture.
# =========================================================================


async def _active_squadron_holding_role(
    db: AsyncSession, discord_role_id: str, exclude_id: int | None = None
) -> Squadron | None:
    """Escadrille ACTIVE portant déjà `discord_role_id`, hors `exclude_id`
    (§6.1/§6.2). Filet applicatif AVANT écriture -- l'index unique partiel
    (migration 0016) reste le juge final en base, cf. `IntegrityError`
    attrapée à chaque commit d'écriture du rôle."""
    stmt = select(Squadron).where(
        Squadron.discord_role_id == discord_role_id,
        Squadron.status == "actif",
    )
    if exclude_id is not None:
        stmt = stmt.where(Squadron.id != exclude_id)
    return (await db.execute(stmt)).scalar_one_or_none()


# Lot « Le Centre côté serveur » : les bornes de l'identité d'une escadrille.
# Un refus est un `HTTPException` de la route, jamais une borne Pydantic
# (`max_length` rendrait un `detail` en liste, que l'écran afficherait mal).
_DESIGNATION_MAX = 24
_CALLSIGN_MAX = 32
_FULL_NAME_MAX = 100


def _bornes_escadrille(designation, callsign, full_name) -> Optional[str]:
    """Lot « Le Centre côté serveur » : le texte du PREMIER refus de longueur,
    ou `None`. Chaque argument est une chaîne déjà `strip()`-ée, ou `None`
    (champ absent ou vide) ; la longueur est celle de `len()`, borne comprise
    (24 passe, 25 est refusé). Ordre : identifiant, callsign, nom complet.
    Fonction PURE : testée hors ligne (tests/test_centre_serveur.py)."""
    if designation is not None and len(designation) > _DESIGNATION_MAX:
        return f"L'identifiant dépasse {_DESIGNATION_MAX} caractères."
    if callsign is not None and len(callsign) > _CALLSIGN_MAX:
        return f"Le callsign dépasse {_CALLSIGN_MAX} caractères."
    if full_name is not None and len(full_name) > _FULL_NAME_MAX:
        return f"Le nom complet dépasse {_FULL_NAME_MAX} caractères."
    return None


def _identifiant_pris(designation, escadrilles, sauf_id=None) -> Optional[str]:
    """Lot « Le Centre côté serveur » : la désignation de la première AUTRE
    escadrille (par `id` croissant, `id != sauf_id`) dont la désignation, sans
    espaces de bord ni casse, égale celle demandée ; `None` sinon.
    `escadrilles` : des couples `(id, désignation)`, TOUTES, en sommeil
    comprises. Fonction PURE."""
    voulue = designation.strip().lower()
    for sid, nom in sorted(escadrilles, key=lambda c: c[0]):
        if sid != sauf_id and (nom or "").strip().lower() == voulue:
            return nom
    return None


async def _toutes_escadrilles(db: AsyncSession) -> list:
    """Les couples `(id, désignation)` de toutes les escadrilles, en sommeil
    comprises -- l'entrée de `_identifiant_pris`."""
    return [
        (sid, nom)
        for sid, nom in (
            await db.execute(select(Squadron.id, Squadron.designation))
        ).all()
    ]


async def _reponses_a_venir_amie(db: AsyncSession, squadron_id: int) -> list[tuple]:
    """Lot « Les escadrilles amies » (R1094 ④) : les réponses À VENIR -- `Presence` à partir de
    maintenant, par évènement (`_premiere_date_touchee`) -- des fiches de cette escadrille amie
    (`Profile.escadrille_amie_id`), hors administrateurs, aux évènements privés qui l'admettent.
    Rend des `(presence.id, event_id, profile_id)`."""
    maintenant = datetime.now(timezone.utc)
    lignes = (
        await db.execute(
            select(Presence.id, Presence.event_id, Presence.profile_id, Presence.occ_date, Event.start_at)
            .join(Event, Event.id == Presence.event_id)
            .join(
                EventEscadrilleAmie,
                and_(
                    EventEscadrilleAmie.event_id == Event.id,
                    EventEscadrilleAmie.squadron_id == squadron_id,
                ),
            )
            .join(Profile, Profile.id == Presence.profile_id)
            .where(Event.prive.is_(True), Profile.escadrille_amie_id == squadron_id)
        )
    ).all()
    return [
        (pid, event_id, profile_id)
        for pid, event_id, profile_id, occ_date, start_at in lignes
        if str(profile_id) not in settings.admin_ids_set
        and occ_date >= _premiere_date_touchee(maintenant, start_at)
    ]


@router.post("/squadrons")
async def create_squadron(
    payload: SquadronCreatePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Créer une escadrille (§2 point 1) -- administrateur seul, patron de
    `POST /api/debrief/campaigns`. Toujours créée `actif` : une escadrille
    en sommeil n'aurait jamais eu de rôle à perdre. Rattachée à l'unique
    `wing` du dépôt (Lot 2.2b)."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    designation = (payload.designation or "").strip()
    if not designation:
        raise HTTPException(status_code=422, detail="Identifiant requis.")
    # Lot « L'identité de l'escadrille » : facultatifs, vides -> NULL.
    callsign = (payload.callsign or "").strip() or None
    full_name = (payload.full_name or "").strip() or None
    # Lot « Le Centre côté serveur » : les bornes (422), puis l'unicité (409).
    refus = _bornes_escadrille(designation, callsign, full_name)
    if refus is not None:
        raise HTTPException(status_code=422, detail=refus)
    pris = _identifiant_pris(designation, await _toutes_escadrilles(db))
    if pris is not None:
        raise HTTPException(
            status_code=409, detail=f"Cet identifiant est déjà celui de {pris}."
        )

    # Lot « Un membre peut appartenir à plusieurs escadrilles » : réserve et amie s'excluent.
    if payload.reserve and payload.amie:
        raise HTTPException(
            status_code=422, detail="Une escadrille ne peut pas être à la fois amie et de réserve."
        )

    role_id = str(payload.discord_role_id) if payload.discord_role_id else None
    if role_id:
        holder = await _active_squadron_holding_role(db, role_id)
        if holder is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Ce rôle Discord rattache déjà {holder.designation}.",
            )

    wing_id = (
        await db.execute(select(Wing.id).order_by(Wing.id.asc()).limit(1))
    ).scalar_one_or_none()
    if wing_id is None:
        raise HTTPException(
            status_code=500, detail="Aucune escadre en base -- incident à signaler."
        )

    squadron = Squadron(
        designation=designation,
        callsign=callsign,
        full_name=full_name,
        status="actif",
        discord_role_id=role_id,
        wing_id=wing_id,
        amie=bool(payload.amie),
        reserve=bool(payload.reserve),
    )
    db.add(squadron)
    # Lot « Polish du Centre » : le journal, dans la transaction de la route.
    journal.consigner(
        db, user, "squadron.create", objet=designation,
        lignes=journal.ecarts({}, {
            "designation": designation, "callsign": callsign,
            "full_name": full_name, "discord_role_id": role_id,
            **({"amie": True} if payload.amie else {}),
            **({"reserve": True} if payload.reserve else {}),
        }),
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Ce rôle Discord rattache déjà une escadrille active.",
        )
    await db.refresh(squadron)
    # Lot « rr-appel-apres-config » : une escadrille neuve change l'appel -- après le commit.
    appel.demander_appel("escadrilles")
    return _squadron_to_dict(squadron)


@router.patch("/squadrons/{squadron_id}")
async def update_squadron(
    squadron_id: int,
    payload: SquadronUpdatePayload,
    # Lot « Les escadrilles amies » (R1094 ④) : confirmer le retrait des réponses à venir.
    retirer_amis: bool = Query(default=False),
    # Lot « Une escadrille avec membres devient amie » : confirmer le départ de ses membres.
    confirmer_membres: bool = Query(default=False),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Renommer / changer le callsign ou le nom complet / re-router le rôle
    Discord (§5.3, §5.4, §6.1). ⚠⚠ DEUX gardes dans une route :
    `can_admin_squadron()` (admin, chef ou adjoint DE CETTE escadrille) ouvre
    l'entrée et autorise `designation`/`callsign`/`full_name` ; SEUL un
    administrateur peut toucher
    `discord_role_id`. Refus GLOBAL, jamais partiel -- si le corps porte
    `discord_role_id` et que l'agissant n'est pas administrateur, RIEN
    n'est écrit, pas même la désignation."""
    squadron = await db.get(Squadron, squadron_id)
    if squadron is None:
        raise HTTPException(status_code=404, detail="Escadrille introuvable.")

    if not await can_admin_squadron(db, user, squadron_id):
        raise HTTPException(
            status_code=403,
            detail="Réservé à l'administrateur, au chef ou à l'adjoint de cette escadrille.",
        )

    fields = payload.model_fields_set

    if "discord_role_id" in fields and not is_admin(user):
        raise HTTPException(
            status_code=403,
            detail="Le rôle Discord de rattachement est réservé à l'administrateur.",
        )
    # Lot « Les escadrilles amies » (R1091) : la marque « amie » est réservée à l'administrateur,
    # même refus global.
    if "amie" in fields and not is_admin(user):
        raise HTTPException(
            status_code=403,
            detail="La marque « amie » est réservée à l'administrateur.",
        )

    # Lot « Un membre peut appartenir à plusieurs escadrilles » : la marque « réserve » est
    # réservée à l'administrateur, même refus global.
    if "reserve" in fields and not is_admin(user):
        raise HTTPException(
            status_code=403,
            detail="La marque « réserve » est réservée à l'administrateur.",
        )

    new_designation = squadron.designation
    if "designation" in fields:
        new_designation = (payload.designation or "").strip()
        if not new_designation:
            raise HTTPException(status_code=422, detail="Identifiant requis.")

    # Lot « Le Centre côté serveur » : les bornes seulement sur les champs
    # PRÉSENTS au corps (une valeur déjà en base au-delà d'une borne n'est
    # refusée que si le corps la renvoie) ; l'unicité seulement si
    # `designation` y est, hors l'escadrille elle-même.
    refus = _bornes_escadrille(
        new_designation if "designation" in fields else None,
        ((payload.callsign or "").strip() or None) if "callsign" in fields else None,
        ((payload.full_name or "").strip() or None) if "full_name" in fields else None,
    )
    if refus is not None:
        raise HTTPException(status_code=422, detail=refus)
    if "designation" in fields:
        pris = _identifiant_pris(
            new_designation, await _toutes_escadrilles(db), sauf_id=squadron_id
        )
        if pris is not None:
            raise HTTPException(
                status_code=409, detail=f"Cet identifiant est déjà celui de {pris}."
            )

    new_aircraft = squadron.aircraft
    if "aircraft" in fields:
        new_aircraft = _normalize_aircraft(payload.aircraft)

    # Lot « La config d'escadre de Mission Plan fabriquée par le Centre » : les
    # appareils de référence des livrées sont ceux de l'escadrille APRÈS ce
    # PATCH. Un PATCH qui change les appareils élague d'abord ce qui est en
    # base, puis ce que le corps porte l'emporte (et se normalise).
    appareils_ref = list(new_aircraft or [])
    new_liveries = squadron.liveries
    new_default_liveries = squadron.default_liveries
    if "aircraft" in fields:
        new_liveries, new_default_liveries = _elaguer_livrees(
            new_liveries, new_default_liveries, appareils_ref
        )
    if "liveries" in fields:
        new_liveries = _normaliser_livrees(
            [l.model_dump() for l in (payload.liveries or [])], appareils_ref
        )
    if "default_liveries" in fields:
        new_default_liveries = _normaliser_defauts(payload.default_liveries, appareils_ref)

    new_nickname = squadron.nickname
    if "nickname" in fields:
        new_nickname = (payload.nickname or "").strip() or None
        if new_nickname and len(new_nickname) > NICKNAME_MAX:
            raise HTTPException(
                status_code=422, detail=f"Le surnom tient en {NICKNAME_MAX} caractères."
            )

    new_role_id = squadron.discord_role_id
    if "discord_role_id" in fields:
        new_role_id = str(payload.discord_role_id) if payload.discord_role_id else None
        if new_role_id and squadron.status == "actif":
            holder = await _active_squadron_holding_role(
                db, new_role_id, exclude_id=squadron_id
            )
            if holder is not None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Ce rôle Discord rattache déjà {holder.designation}.",
                )

    # Lot « Les escadrilles amies » : marquer compte les membres (sans `confirmer_membres`, 409 qui
    # compte, rien d'écrit ; confirmé, leurs fiches repassent par la synchro) ; ôter la marque
    # compte les réponses à venir de ses pilotes aux privés qui l'admettent -- sans
    # `retirer_amis`, 409 qui compte, rien d'écrit.
    amie_voulue = bool(payload.amie) if "amie" in fields else _est_amie(squadron)
    # Lot « Un membre peut appartenir à plusieurs escadrilles » : réserve et amie s'excluent --
    # l'état voulu après ce PATCH ne porte jamais les deux marques (422, rien d'écrit).
    reserve_voulue = bool(payload.reserve) if "reserve" in fields else _est_reserve(squadron)
    if amie_voulue and reserve_voulue:
        raise HTTPException(
            status_code=422, detail="Une escadrille ne peut pas être à la fois amie et de réserve."
        )
    marquer = amie_voulue and not _est_amie(squadron)
    oter = _est_amie(squadron) and not amie_voulue
    a_retirer: list[tuple] = []
    membres_ouverts: list[int] = []
    if marquer:
        # Une escadrille en sommeil ne devient pas amie (cas exclu, R546) : rien n'est écrit.
        if squadron.status != "actif":
            raise HTTPException(status_code=409, detail={"code": "escadrille_en_sommeil"})
        membres = await db.scalar(
            select(func.count())
            .select_from(SquadronMembership)
            .where(
                SquadronMembership.squadron_id == squadron_id,
                SquadronMembership.ended_at.is_(None),
            )
        ) or 0
        if membres and not confirmer_membres:
            raise HTTPException(
                status_code=409,
                detail={"code": "escadrille_avec_membres", "membres": membres},
            )
        if membres:
            membres_ouverts = list((await db.execute(
                select(SquadronMembership.profile_id).where(
                    SquadronMembership.squadron_id == squadron_id,
                    SquadronMembership.ended_at.is_(None),
                )
            )).scalars().all())
    if oter:
        a_retirer = await _reponses_a_venir_amie(db, squadron_id)
        if a_retirer and not retirer_amis:
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "amis_a_retirer",
                    "reponses": len(a_retirer),
                    "personnes": len({profile_id for _p, _e, profile_id in a_retirer}),
                },
            )

    renamed = "designation" in fields and new_designation != squadron.designation

    avant_journal = _etat_escadrille(squadron)   # lot « Polish du Centre »
    role_change = "discord_role_id" in fields and new_role_id != squadron.discord_role_id
    squadron.designation = new_designation
    # Lot « L'identité de l'escadrille » : facultatifs, vides -> NULL.
    if "callsign" in fields:
        squadron.callsign = (payload.callsign or "").strip() or None
    if "full_name" in fields:
        squadron.full_name = (payload.full_name or "").strip() or None
    if "nickname" in fields:
        squadron.nickname = new_nickname
    if "discord_role_id" in fields:
        squadron.discord_role_id = new_role_id
    demandes_closes: list[int] = []
    if "amie" in fields:
        squadron.amie = amie_voulue
        if amie_voulue:
            sur_validation = squadron.entree_discord == "validation"
            squadron.entree_discord = "fermee"  # lot « Rejoindre une escadrille depuis Discord »
            if sur_validation:   # lot « Sur validation du chef ou adjoint » : ses demandes se closent avec elle
                demandes_closes = await demandes.clore(db, squadron_id)
    if "reserve" in fields:
        squadron.reserve = reserve_voulue
    if "aircraft" in fields:
        squadron.aircraft = new_aircraft
    if "aircraft" in fields or "liveries" in fields or "default_liveries" in fields:
        squadron.liveries = new_liveries
        squadron.default_liveries = new_default_liveries

    if renamed:
        # ⚠⚠ dette 16 (§5.3) -- `Profile.squadron` recopie la désignation
        # EN TOUTES LETTRES (cache d'affichage). MÊME transaction. Appartenances OUVERTES
        # seulement -- le champ décrit où est le membre AUJOURD'HUI, pas où il était ; les
        # appartenances closes ne sont jamais touchées.
        # Lot « Un membre peut appartenir à plusieurs escadrilles » : le cache d'un membre de
        # plusieurs escadrilles est la suite de leurs désignations jointes par « · » (ordre des
        # ids) : chaque profil de cette escadrille est recalculé, sans toucher aux autres.
        await db.flush()   # la désignation neuve est lue ci-dessous
        touches = (await db.execute(
            select(SquadronMembership.profile_id).where(
                SquadronMembership.squadron_id == squadron_id,
                SquadronMembership.ended_at.is_(None),
            )
        )).scalars().all()
        for pid in touches:
            designations = (await db.execute(
                select(Squadron.designation)
                .join(SquadronMembership, SquadronMembership.squadron_id == Squadron.id)
                .where(SquadronMembership.profile_id == pid, SquadronMembership.ended_at.is_(None))
                .order_by(Squadron.id.asc())
            )).scalars().all()
            await db.execute(
                update(Profile).where(Profile.id == pid).values(squadron=joindre_escadrilles(list(designations)))
            )

    lignes = journal.ecarts(avant_journal, _etat_escadrille(squadron))
    evenements_touches: set = set()
    if oter:
        # Lot « Les escadrilles amies » (R1094 ④) : les réponses à venir de ses pilotes, ses
        # lignes d'admission, puis la marque de ses fiches -- dans la transaction, avec le journal.
        if a_retirer:
            await db.execute(delete(Presence).where(Presence.id.in_([p for p, _e, _pr in a_retirer])))
            lignes.append({
                "champ": "profile_ids",
                "ajoutes": [],
                "retires": sorted({str(profile_id) for _p, _e, profile_id in a_retirer}),
            })
            evenements_touches = {event_id for _p, event_id, _pr in a_retirer}
        await db.execute(
            delete(EventEscadrilleAmie).where(EventEscadrilleAmie.squadron_id == squadron_id)
        )
        await db.execute(
            update(Profile)
            .where(Profile.escadrille_amie_id == squadron_id)
            .values(escadrille_amie_id=None)
        )
    if membres_ouverts:
        # Lot « Une escadrille avec membres devient amie » (R1095) : les membres ouverts quittent
        # l'escadre ; la synchro (après le commit) ferme leur appartenance.
        lignes.append({
            "champ": "profile_ids",
            "ajoutes": [],
            "retires": sorted(str(pid) for pid in membres_ouverts),
        })
    journal.consigner(db, user, "squadron.edit", objet=squadron.designation, lignes=lignes)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Ce rôle Discord rattache déjà une escadrille active.",
        )
    demandes.annoncer_cloture(demandes_closes)
    await db.refresh(squadron)
    for pid in membres_ouverts:
        # La règle existante ferme l'appartenance et pose `escadrille_amie_id` (R1094 ⑤).
        fiche = await db.get(Profile, pid)
        if fiche is not None:
            await sync_squadron_membership(db, pid, {str(r) for r in (fiche.roles_snapshot or [])})
    for event_id in evenements_touches:
        publish_invalidate("events", str(event_id))
        _schedule_reproject_event_horizon_safe(event_id)
    if role_change or marquer or oter:
        # Lot « rr-appel-apres-config » : le rôle Discord a changé -- après le commit. Lot
        # « Les escadrilles amies » : la marque aussi (ses porteurs changent de fiche).
        appel.demander_appel("escadrilles")
    return _squadron_to_dict(squadron)


@router.put("/squadrons/{squadron_id}/crest")
async def put_squadron_crest(
    squadron_id: int,
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Téléverser/remplacer l'écusson d'une escadrille (Lot 3.2e, volet ②,
    §7.1). Multipart, un seul champ fichier. **13 → 14 routes du module.**

    ⚠⚠ Route séparée de `PATCH /squadrons/{id}` -- ne JAMAIS les fondre
    (motif d'arrêt du brief sinon). Ce `PATCH` porte déjà deux gardes dans
    une route et est éprouvé par trois portes ; le passer en multipart
    pour y loger un fichier rouvrirait tout ce contrôle, et un envoi à
    moitié réussi laisserait la rangée à moitié écrite.

    **Autorité : `can_admin_squadron()`** -- administrateur, chef ou
    adjoint DE CETTE escadrille précise. Même autorité que le nom (le
    cadrage 3.2e §3 range l'écusson avec la désignation) -- réemployée
    telle quelle, jamais réécrite.

    **Ordre imposé, non négociable (§7.1) :**
    1. escadrille existe -> sinon 404 ;
    2. autorité -> sinon 403 (AVANT la lecture du fichier -- un refus ne
       doit jamais coûter le décodage d'une image de 2 Mo, sans quoi la
       route deviendrait un levier de charge accessible à tout compte du
       module, cf. P23) ;
    3. lecture bornée, reconnaissance, décodage, normalisation (`app.crests`) ;
    4. écriture du temporaire (pas encore visible) ;
    5. `crest_sha` en base, commit ;
    6. remplacement atomique (APRÈS le commit -- si le commit échoue, le
       fichier live n'a jamais été touché).
    """
    squadron = await db.get(Squadron, squadron_id)
    if squadron is None:
        raise HTTPException(status_code=404, detail="Escadrille introuvable.")

    if not await can_admin_squadron(db, user, squadron_id):
        raise HTTPException(
            status_code=403,
            detail="Réservé à l'administrateur, au chef ou à l'adjoint de cette escadrille.",
        )

    try:
        raw_bytes = await crests.read_bounded(file)
    except crests.CrestTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    try:
        png_bytes, report = crests.normalize_crest(raw_bytes)
    except crests.CrestInvalidFormat as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    tmp_path = crests.write_temp(squadron_id, png_bytes)
    try:
        squadron.crest_sha = hashlib.sha256(png_bytes).hexdigest()
        journal.consigner(db, user, "squadron.crest", objet=squadron.designation, toujours=True)
        await db.commit()
        await db.refresh(squadron)
        crests.finalize_crest(tmp_path, squadron_id)
    finally:
        # P21 -- aucun temporaire résiduel après un téléversement réussi
        # (déjà déplacé par finalize_crest, donc n'existe plus) NI après un
        # refus (le commit a levé avant finalize_crest -- idempotent.
        crests.discard_temp(tmp_path)

    payload = _squadron_to_dict(squadron)
    payload["crest_report"] = {
        "source_format": report.source_format,
        "source_width": report.source_width,
        "source_height": report.source_height,
        "source_bytes": report.source_bytes,
        "stored_side": report.stored_side,
        "stored_bytes": report.stored_bytes,
        "first_frame_retained": report.first_frame_retained,
    }
    return payload


@router.put("/squadrons/{squadron_id}/sleep")
async def sleep_squadron(
    squadron_id: int,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Endormir (§5.2, §6) -- administrateur seul. `status` -> 'sommeil' ET
    `discord_role_id` -> NULL, dans la MÊME transaction (§2 point 6 :
    aucune escadrille ne disparaît, elle dort). Aucun geste sur les
    appartenances -- `_resolve_squadron_ids()` filtre déjà `status ==
    'actif'` ; `sync_squadron_membership()` clôt l'appartenance ouverte à
    la connexion suivante. Le produit fait déjà ce que la réalité impose."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    squadron = await db.get(Squadron, squadron_id)
    if squadron is None:
        raise HTTPException(status_code=404, detail="Escadrille introuvable.")
    # Lot « Les escadrilles amies » : une amie ne s'endort pas -- on ôte d'abord la marque.
    if _est_amie(squadron):
        raise HTTPException(status_code=409, detail={"code": "escadrille_amie"})

    squadron.status = "sommeil"
    squadron.discord_role_id = None
    sur_validation = squadron.entree_discord == "validation"
    squadron.entree_discord = "fermee"  # lot « Rejoindre une escadrille depuis Discord »
    # Lot « Sur validation du chef ou adjoint » : ses demandes en attente se closent avec elle.
    demandes_closes = await demandes.clore(db, squadron_id) if sur_validation else []
    journal.consigner(db, user, "squadron.sleep", objet=squadron.designation, toujours=True)
    await db.commit()
    demandes.annoncer_cloture(demandes_closes)
    await db.refresh(squadron)
    # Lot « rr-appel-apres-config » : endormir change l'effectif -- après le commit.
    appel.demander_appel("escadrilles")
    return _squadron_to_dict(squadron)


@router.put("/squadrons/{squadron_id}/wake")
async def wake_squadron(
    squadron_id: int,
    payload: SquadronWakePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Réveiller (§2 point 5, §6.2) -- administrateur seul, `discord_role_id`
    OBLIGATOIRE au corps. Réveiller n'est pas un interrupteur : un réveil
    sans rôle produirait une escadrille active qui ne rattache personne,
    en silence -- refusé en 409, jamais un 422 de schéma."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    squadron = await db.get(Squadron, squadron_id)
    if squadron is None:
        raise HTTPException(status_code=404, detail="Escadrille introuvable.")

    role_id = str(payload.discord_role_id) if payload.discord_role_id else None
    if not role_id:
        raise HTTPException(
            status_code=409,
            detail="Le réveil exige un rôle Discord de rattachement.",
        )

    holder = await _active_squadron_holding_role(db, role_id, exclude_id=squadron_id)
    if holder is not None:
        raise HTTPException(
            status_code=409,
            detail=f"Ce rôle Discord rattache déjà {holder.designation}.",
        )

    ancien_role = squadron.discord_role_id
    squadron.status = "actif"
    squadron.discord_role_id = role_id
    journal.consigner(
        db, user, "squadron.wake", objet=squadron.designation, toujours=True,
        lignes=journal.ecarts({"discord_role_id": ancien_role}, {"discord_role_id": role_id}),
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Ce rôle Discord rattache déjà une escadrille active.",
        )
    await db.refresh(squadron)
    # Lot « rr-appel-apres-config » : réveiller change l'effectif -- après le commit.
    appel.demander_appel("escadrilles")
    return _squadron_to_dict(squadron)


@router.delete("/squadrons/{squadron_id}")
async def delete_squadron(
    squadron_id: int,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Supprimer une escadrille en sommeil (R1007) -- administrateur seul,
    sur le patron de `delete_command_campaign`. Quatre refus, dans cet ordre :
    non administrateur (403), escadrille absente (404), escadrille qui n'est
    pas en sommeil (409 : on l'endort d'abord), membres encore rattachés
    (409, avec leur nombre : le sommeil ne détache les membres qu'au prochain
    appel ou à leur prochaine connexion). Sinon, dans UNE transaction : la
    ligne du journal, les appartenances closes, l'escadrille. L'écusson
    s'efface APRÈS le `commit` (le patron de `tests/test_suppression_apres_commit.py`) :
    un échec d'effacement se journalise et ne change pas la réponse. Aucun
    appel : sans appartenance ouverte, l'effectif ne change pas."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    # Ligne verrouillée : une seconde suppression attend la première, puis rend 404 ; un réveil concurrent attend de même.
    squadron = await db.get(Squadron, squadron_id, with_for_update=True)
    if squadron is None:
        raise HTTPException(status_code=404, detail="Escadrille introuvable.")
    # Lot « Les escadrilles amies » : une amie ne se supprime pas -- on ôte d'abord la marque.
    if _est_amie(squadron):
        raise HTTPException(status_code=409, detail={"code": "escadrille_amie"})

    if squadron.status != "sommeil":
        raise HTTPException(
            status_code=409,
            detail="Seule une escadrille en sommeil se supprime : endormez-la d'abord.",
        )

    n = await db.scalar(
        select(func.count())
        .select_from(SquadronMembership)
        .where(
            SquadronMembership.squadron_id == squadron.id,
            SquadronMembership.ended_at.is_(None),
        )
    ) or 0
    if n > 0:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{n} membres sont encore rattachés à {squadron.designation} : "
                "ils la quittent au prochain appel ou à leur prochaine connexion."
            ),
        )

    journal.consigner(db, user, "squadron.delete", objet=squadron.designation, toujours=True)
    await db.execute(
        delete(SquadronMembership).where(SquadronMembership.squadron_id == squadron.id)
    )
    await db.delete(squadron)
    await db.commit()

    # Après le commit seulement : un fichier effacé avant un commit qui échoue serait perdu pour rien.
    try:
        crests.crest_path(squadron_id).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning(
            "Écusson de l'escadrille %s : effacement impossible après suppression (%s)", squadron_id, exc
        )
    return {"deleted": True}


# --- Campagnes (Lot 3.4, §3/§6/§7) -------------------------------------------
#
# Trois routes neuves (brief §8 P5) : liste (tous simulateurs confondus,
# une campagne close reste dans la liste -- §11, pas d'écran Archives à ce
# lot), création ET modification réunies dans une seule route (même bloc
# de formulaire côté écran, §3), suppression sous garde (§7). Distinctes
# des routes `/api/debrief/campaigns` (`app/debrief/api.py`, lot 2.3) --
# celles-ci restent administrées à l'API, filtrées par simulateur, et
# continuent de servir les deux sélecteurs du Débriefing (dépôt, édition
# de session) ; ce lot ne les touche que sur les trois colonnes retirées
# (§4) et ne leur ajoute ni garde ni verrou nouveaux.


async def _campaign_mission_count(db: AsyncSession, campaign_id: uuid.UUID) -> int:
    """Le compte qui gouverne le verrou simulateur (§5) ET le refus de
    suppression (§7) -- UNE fonction, deux appelants, jamais recalculé
    différemment. Le compte vient toujours du serveur (§7, dernier
    avertissement) : cette fonction est le seul endroit qui l'interroge."""
    return (
        await db.scalar(
            select(func.count(DebriefSession.id)).where(
                DebriefSession.campaign_id == campaign_id
            )
        )
    ) or 0


@router.get("/campaigns")
async def list_command_campaigns(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """La liste, lisible par tout compte admis dans le module (§3 légende
    maquette : « reste lisible par tous ceux qui entrent dans le module »)
    -- aucune garde de capacité ici, à la différence des deux routes
    suivantes. Tous simulateurs confondus (colonne « Simulateur » de
    l'écran) ; le compte de missions par campagne est calculé en une seule
    requête agrégée, jamais en N+1."""
    stmt = (
        select(Campaign, func.count(DebriefSession.id))
        # Lot « rr-sessions-sans-vol » : seules les sessions montrées se comptent ; une campagne sans
        # session montrée reste listée, à 0 (la clause entre dans la condition de la jointure).
        .outerjoin(
            DebriefSession,
            and_(DebriefSession.campaign_id == Campaign.id, clause_session_avec_vol()),
        )
        .group_by(Campaign.id)
        .order_by(Campaign.name)
    )
    rows = (await db.execute(stmt)).all()
    return {"campaigns": [_campaign_full_dict(c, n) for c, n in rows]}


@router.post("/campaigns")
async def upsert_command_campaign(
    payload: CampaignUpsertPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Création ET modification (§3/§6) -- `id` absent crée, `id` présent
    modifie la campagne désignée. Capacité `campaign.manage`, admin
    toujours passant (§6, garde-fou anti-lock-out, même patron que
    `can_edit_session`). `name` reste seul obligatoire dans les deux cas.

    Verrou simulateur (§5) : une modification qui changerait `sim` est
    refusée en 409, avec le compte, DÈS QU'AU MOINS UNE mission est
    rattachée -- déplacer une campagne rendrait ses missions invisibles
    dans des sélecteurs filtrés par simulateur. Le champ désactivé côté
    écran n'est qu'une commodité : cette route revérifie, elle ne fait
    jamais confiance à un champ simplement absent du corps."""
    if not (is_admin(user) or await can_manage_campaigns(db, user)):
        raise HTTPException(
            status_code=403,
            detail="Réservé aux porteurs du droit de gestion des campagnes.",
        )

    name = (payload.name or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="Nom de campagne requis.")
    if len(name) > 80:
        raise HTTPException(
            status_code=422, detail="Nom de campagne trop long (80 caractères max)."
        )
    map_name = (payload.map_name or "").strip() or None
    description = (payload.description or "").strip() or None
    status = payload.status or "en_cours"
    if status not in ("en_cours", "close"):
        raise HTTPException(
            status_code=422, detail="status doit être 'en_cours' ou 'close'."
        )

    if payload.id:
        try:
            campaign_id = uuid.UUID(payload.id)
        except ValueError:
            raise HTTPException(status_code=404, detail="Campagne introuvable.")
        campaign = await db.get(Campaign, campaign_id)
        if campaign is None:
            raise HTTPException(status_code=404, detail="Campagne introuvable.")

        new_sim = (payload.sim or campaign.sim or "dcs").strip() or "dcs"
        mission_count = await _campaign_mission_count(db, campaign.id)
        if new_sim != campaign.sim and mission_count > 0:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Le simulateur ne peut plus être changé : {mission_count} "
                    "missions sont rattachées à cette campagne."
                ),
            )
        avant_journal = _etat_campagne(campaign)   # lot « Polish du Centre »
        campaign.name = name
        campaign.sim = new_sim
        campaign.map_name = map_name
        campaign.status = status
        campaign.description = description
        journal.consigner(
            db, user, "campaign.edit", objet=campaign.name,
            lignes=journal.ecarts(avant_journal, _etat_campagne(campaign)),
        )
    else:
        mission_count = 0
        campaign = Campaign(
            name=name,
            sim=(payload.sim or "dcs").strip() or "dcs",
            map_name=map_name,
            status=status,
            description=description,
        )
        db.add(campaign)
        journal.consigner(
            db, user, "campaign.create", objet=name,
            lignes=journal.ecarts({}, {
                "name": name, "sim": campaign.sim, "map_name": map_name,
                "status": status, "description": description,
            }),
        )

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Une campagne de ce nom existe déjà pour ce simulateur.",
        )
    await db.refresh(campaign)
    return _campaign_full_dict(campaign, mission_count)


@router.delete("/campaigns/{campaign_id}")
async def delete_command_campaign(
    campaign_id: uuid.UUID,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Suppression sous garde (§7) -- capacité `campaign.delete`, distincte
    de `campaign.manage` (arbitrage du porteur du 22 août). Refusée en 409 dès
    qu'au moins une mission est rattachée, AVEC le nombre : le besoin visé
    est l'erreur de saisie, pas l'histoire (§5.7 du cadrage CC, « on ne
    supprime rien » pour ce qui a servi). La clé étrangère l'imposerait de
    toute façon -- ce contrôle refuse proprement plutôt que de laisser
    remonter une erreur d'intégrité technique."""
    if not (is_admin(user) or await can_delete_campaigns(db, user)):
        raise HTTPException(
            status_code=403,
            detail="Réservé aux porteurs du droit de suppression des campagnes.",
        )
    campaign = await db.get(Campaign, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campagne introuvable.")

    mission_count = await _campaign_mission_count(db, campaign.id)
    if mission_count > 0:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{mission_count} missions sont rattachées à cette campagne : "
                "détache-les d'abord depuis l'édition de session."
            ),
        )
    journal.consigner(db, user, "campaign.delete", objet=campaign.name, toujours=True)
    await db.delete(campaign)
    await db.commit()
    return {"deleted": True}


@router.get("/members")
async def list_command_members(db: AsyncSession = Depends(get_db)):
    """Annuaire des membres (lot 3.2c, Volet 3). `Profile` LEFT JOIN
    l'appartenance OUVERTE (`ended_at IS NULL`) LEFT JOIN `Squadron` : les
    deux jointures sont externes, un Free Agent (aucune appartenance
    ouverte) reste dans le résultat. Tri serveur `global_name, username`
    -- miroir de `app/events.py:1055`, base stable ; le tri d'affichage
    (groupé par escadrille) est fait côté front.

    Lot « Un membre peut appartenir à plusieurs escadrilles » : une entrée par membre ET par
    appartenance ouverte (le membre paraît sous chacune de ses escadrilles, `id` identique),
    triée par id d'escadrille ; `deux_actives` (booléen de chaque entrée) : le membre porte les
    rôles de deux escadrilles actives non réserve. Un compte de personnes se fait sur les `id`
    distincts.

    Lot « rr-acces-premiere-connexion » : option « tout le serveur Discord » allumée, une fiche
    jamais venue (`effectif.jamais_venus`) n'est ni dans `members` ni dans `hors_effectif`, qui
    garde les seuls administrateurs.

    Lot « L'appel » (R184, R185) : sans les profils archivés, et avec le
    compte rendu du dernier appel (`appel`), que l'écran montre en tête.
    L'annuaire de l'écran Droits lit aussi cette route : un archivé qui y
    détient un droit nominatif s'affiche par son identifiant, avec la
    mention d'absence -- le repli existant."""
    result = await db.execute(
        select(Profile, SquadronMembership.role, Squadron.designation)
        .select_from(Profile)
        .outerjoin(
            SquadronMembership,
            and_(
                SquadronMembership.profile_id == Profile.id,
                SquadronMembership.ended_at.is_(None),
            ),
        )
        .outerjoin(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(Profile.archived_at.is_(None))
        .order_by(Profile.global_name, Profile.username, Squadron.id)
    )
    # Lot « rr-admin-hors-effectif » (R1004) : un administrateur hors effectif
    # ne figure dans aucune liste.
    dehors = await effectif.hors_effectif(db)
    # Lot « Les escadrilles amies » (R1094 ②) : le pilote d'une amie n'est pas à l'annuaire.
    amies = await effectif.fiches_amies(db)
    # Lot « rr-acces-premiere-connexion » : la fiche jamais venue ne paraît dans aucun des deux groupes.
    jamais = await effectif.jamais_venus(db)
    toutes = [r for r in result.all() if r[0].id not in amies and r[0].id not in jamais]
    # Lot « Un membre peut appartenir à plusieurs escadrilles » : un membre qui
    # porte les rôles de DEUX escadrilles actives (non réserve) garde les deux appartenances, sans
    # principale ; l'écran le signale (`deux_actives`).
    deux_actives = await effectif.deux_actives(db)

    def _entree(p, role, designation) -> dict:
        return {
            # ⚠ str() impératif : snowflake Discord (BigInteger, 19
            # chiffres) au-delà de Number.MAX_SAFE_INTEGER -- idiome
            # repris de `app/events.py:1059`.
            "id": str(p.id),
            "name": p.global_name or p.username,
            "avatar_hash": p.avatar_hash,
            "squadron": designation,
            "rank": role,
            "is_admin": str(p.id) in settings.admin_ids_set,
            "last_login_at": p.last_login_at.isoformat() if p.last_login_at else None,
            "deux_actives": p.id in deux_actives,
        }

    return {
        "appel": appel.dernier_appel(),
        "members": [_entree(*r) for r in toutes if r[0].id not in dehors],
        # Lot « rr-admin-hors-effectif » : les profils écartés de `members`, de la même forme,
        # que l'annuaire de l'écran Droits relit (un droit nominatif ou une relance par nom).
        "hors_effectif": [_entree(*r) for r in toutes if r[0].id in dehors],
    }


@router.post("/members/appel")
async def post_members_appel(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « L'appel » (R185) -- le bouton « Faire l'appel » de l'écran
    Membres. Ouvert à quiconque entre au Centre (arbitrage du porteur, 30/09) :
    la garde est celle du point de montage. Un appel déjà en cours n'en lance
    pas un second (`appel.faire_appel`). Rend la charge de `GET /members`,
    lue après l'appel : l'écran se redessine d'un seul aller-retour.

    Lot « Polish du Centre » : l'appel au bouton se consigne (qui, combien sont
    entrés -- arrivés ou revenus --, combien sont sortis) ; un appel qui rend une
    `erreur` se consigne sans lignes. L'appel automatique quotidien ne se consigne
    pas. La réponse ne change pas."""
    cr = await appel.faire_appel("bouton")
    lignes = [] if cr.get("erreur") else journal.ecarts({}, {
        # `arrivent` est groupé par destination (`{"vers", "noms"}`) : on compte les noms.
        "entres": sum(len(g["noms"]) for g in cr.get("arrivent") or []) + len(cr.get("reviennent") or []),
        "sortis": len(cr.get("sortent") or []),
    })
    journal.consigner(db, user, "members.appel", lignes=lignes, toujours=True)
    await db.commit()
    return await list_command_members(db)


@router.get("/relances")
async def get_relances(db: AsyncSession = Depends(get_db)):
    """Lot « Les relances » (R8, R9) -- la liste de l'écran Membres : les
    pilotes d'escadrille en retard de planning, par escadrille, les
    destinataires des MP et ceux dont le dernier envoi est refusé. Calculée à
    la demande ; la garde est celle du point de montage du Centre, comme
    `GET /members`. La forme est lue par le banc : ne la changez pas."""
    return await relances.etat(db)


# =========================================================================
# Lot 3.2d « Les Droits », premier temps -- Volet 3 : les six routes.
# =========================================================================

_DISCORD_ROLES_CACHE: dict = {"roles": None, "fetched_at": 0.0}
_DISCORD_ROLES_TTL_SECONDS = 300


@router.get("/discord-roles")
async def get_discord_roles():
    """Rôles du serveur Discord, triés par nom (§7.1). `gere` : le rôle est géré par une intégration (le `managed`
    de Discord). Réemploi du client
    bot existant (`_bot_request`, app/discord_rsvp.py:241-269), qui porte
    déjà le retry 429 et NE PROPAGE JAMAIS d'exception. Cache en mémoire de
    processus, 5 minutes, avec conservation de la DERNIÈRE VALEUR BONNE :
    si Discord est injoignable et que le cache porte une valeur, la
    renvoyer avec `available:true` ; s'il est vide, `{"roles": [],
    "available": false}`. Ne jamais lever. Filtre `@everyone` (son `id`
    vaut celui du guild)."""
    now = time.monotonic()
    if (
        _DISCORD_ROLES_CACHE["roles"] is not None
        and (now - _DISCORD_ROLES_CACHE["fetched_at"]) < _DISCORD_ROLES_TTL_SECONDS
    ):
        return {"roles": _DISCORD_ROLES_CACHE["roles"], "available": True}

    response = await _bot_request("GET", f"guilds/{settings.DISCORD_GUILD_ID}/roles")
    if response is not None and response.status_code == 200:
        try:
            raw = response.json()
        except ValueError:
            raw = None
        if isinstance(raw, list):
            roles = sorted(
                (
                    {"id": str(r.get("id")), "name": str(r.get("name")), "gere": bool(r.get("managed"))}
                    for r in raw
                    if str(r.get("id")) != str(settings.DISCORD_GUILD_ID)
                ),
                key=lambda r: r["name"],
            )
            _DISCORD_ROLES_CACHE["roles"] = roles
            _DISCORD_ROLES_CACHE["fetched_at"] = now
            return {"roles": roles, "available": True}

    # Discord injoignable ou réponse invalide -- dernière valeur bonne.
    if _DISCORD_ROLES_CACHE["roles"] is not None:
        return {"roles": _DISCORD_ROLES_CACHE["roles"], "available": True}
    return {"roles": [], "available": False}


def _chef_a_le_centre(profile_id, roles_snapshot, chef_role_id, admin_ids) -> bool:
    """Lot « Le Centre de Commandement dit ce qu'il fait » (R3, R4) -- pure : la
    réponse de `has_command_access` pour un CHEF (la branche adjoint ne le
    concerne pas). Vrai si le compte est administrateur (`ADMIN_IDS`), ou si le
    rôle des chefs est configuré et figure dans les rôles relevés ; faux sinon."""
    if str(profile_id) in admin_ids:
        return True
    if not chef_role_id:
        return False
    return str(chef_role_id) in {str(r) for r in (roles_snapshot or [])}


def _deputy_squadron_id(lignes):
    """Lot « Le Centre de Commandement dit ce qu'il fait » (R2, R4) -- pure :
    `lignes` = les appartenances du membre, `(role, ended_at, status,
    squadron_id)`. L'identifiant de l'escadrille ACTIVE dont il est adjoint
    (appartenance ouverte de rang `deputy`), sinon `None`. Lot « plusieurs escadrilles » :
    adjoint de plusieurs, la plus petite id (l'ordre de l'écran Escadrilles)."""
    ids = [
        squadron_id for role, ended_at, status, squadron_id in lignes
        if role == "deputy" and ended_at is None and status == "actif"
    ]
    return min(ids) if ids else None


@router.get("/rights")
async def get_rights(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Tout ce que l'écran Droits affiche, en un appel (§7.2). Escadrilles
    `status = 'actif'` uniquement, triées par `Squadron.id` croissant --
    l'ordre de résolution, pas un ordre alphabétique flatteur. `candidates`
    = membres à appartenance OUVERTE sur CETTE escadrille dont
    `roles_snapshot` (JSONB, photo des rôles prise à la connexion, au clic RSVP,
    au lien de secours et à chaque appel -- PAS Discord en direct) contient
    `chef_role_id` -- vide si `chef_role_id` est nul. `str(...)` sur tout identifiant Discord (idiome
    `app/events.py:1059`).

    Lot « Le Centre de Commandement dit ce qu'il fait » : `you` gagne
    `deputy_squadron_id` (R2) et chaque `leader` non nul gagne `centre` (R3).
    Lot « Un membre peut appartenir à plusieurs escadrilles » : `you.leads_squadron_ids`, la liste
    des escadrilles actives qu'il dirige (ex-`leads_squadron_id`)."""
    is_user_admin = is_admin(user)
    actor_id = int(user["id"])

    leads_stmt = (
        select(SquadronMembership.squadron_id)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(
            SquadronMembership.profile_id == actor_id,
            SquadronMembership.role == "leader",
            SquadronMembership.ended_at.is_(None),
            Squadron.status == "actif",
        )
        .order_by(SquadronMembership.squadron_id.asc())
    )
    # Lot « Un membre peut appartenir à plusieurs escadrilles » : chef de plusieurs escadrilles,
    # la liste de leurs ids (ordre des ids) -- plus `scalar_one_or_none`, qui levait
    # `MultipleResultsFound` dès la deuxième.
    leads_squadron_ids = list((await db.execute(leads_stmt)).scalars().all())

    # Lot « Le Centre de Commandement dit ce qu'il fait » (R2) : l'escadrille
    # active dont le membre est adjoint -- l'écran Droits lui montre son rang.
    deputy_rows = (
        await db.execute(
            select(
                SquadronMembership.role,
                SquadronMembership.ended_at,
                Squadron.status,
                SquadronMembership.squadron_id,
            )
            .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
            .where(SquadronMembership.profile_id == actor_id)
        )
    ).all()
    deputy_squadron_id = _deputy_squadron_id(deputy_rows)

    chef_role_stmt = (
        select(RoleCapability.role_id)
        .where(RoleCapability.capability == "command.access")
        .limit(1)
    )
    chef_role_id = (await db.execute(chef_role_stmt)).scalar_one_or_none()

    squadrons_result = await db.execute(
        select(Squadron).where(Squadron.status == "actif").order_by(Squadron.id.asc())
    )
    squadrons = squadrons_result.scalars().all()
    squadron_ids = [sq.id for sq in squadrons]

    members_by_squadron: dict[int, list] = {sid: [] for sid in squadron_ids}
    if squadron_ids:
        members_stmt = (
            select(Profile, SquadronMembership.role, SquadronMembership.squadron_id)
            .join(SquadronMembership, SquadronMembership.profile_id == Profile.id)
            .where(
                SquadronMembership.squadron_id.in_(squadron_ids),
                SquadronMembership.ended_at.is_(None),
            )
            .order_by(Profile.global_name, Profile.username)
        )
        for profile, role, sid in (await db.execute(members_stmt)).all():
            members_by_squadron[sid].append((profile, role))

    squadrons_payload = []
    for sq in squadrons:
        leader = None
        deputy = None
        members = []
        candidates = []
        for profile, role in members_by_squadron[sq.id]:
            entry = {"id": str(profile.id), "name": profile.global_name or profile.username}
            members.append(entry)
            if role == "leader":
                # Lot « Le Centre de Commandement dit ce qu'il fait » (R3) : une
                # COPIE de l'entrée -- `members` et `candidates` ne gagnent pas `centre`.
                leader = {
                    **entry,
                    "centre": _chef_a_le_centre(
                        profile.id, profile.roles_snapshot, chef_role_id,
                        settings.admin_ids_set,
                    ),
                }
            elif role == "deputy":
                deputy = entry
            snapshot = profile.roles_snapshot or []
            if chef_role_id and chef_role_id in snapshot:
                candidates.append(entry)
        squadrons_payload.append({
            "id": sq.id,
            "designation": sq.designation,
            "leader": leader,
            "deputy": deputy,
            "candidates": candidates,
            "members": members,
            # Lot 3.2d Volet 3, second temps (§6.1) : qualifie chaque rôle
            # d'accès de son rattachement d'escadrille (décision 3, écran
            # Droits). Aucune requête supplémentaire -- déjà chargé sur `sq`.
            "discord_role_id": sq.discord_role_id,
            # Lot « rr-v1.1.0+34 » : la marque « amie » -- l'écran des chefs et adjoints ne
            # liste pas les amies, qui n'en ont pas ; la qualification des rôles les garde.
            "amie": _est_amie(sq),
        })

    role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "event.create")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )
    profile_ids = [
        str(pid)
        for pid in (
            await db.execute(
                select(AccountCapability.profile_id)
                .where(AccountCapability.capability == "event.create")
                .order_by(AccountCapability.profile_id)
            )
        ).scalars().all()
    ]

    # Lot 3.2d Volet 3, second temps (§6.1) : accès à l'application, résolu
    # par la même fonction que le login (`auth.py`) et le miroir bot
    # (`discord_rsvp.py`) -- un seul point de vérité.
    app_access_role_ids = await _app_access_role_ids(db)

    # Lot 3.3, §3 -- les deux droits sur le contenu, PAR RÔLE UNIQUEMENT
    # (aucun octroi nominatif, `account_capability` conservée pour
    # `event.create` et `relances.destinataire`). Même patron de requête que `role_ids`
    # ci-dessus (event.create).
    session_edit_role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "session.edit")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )
    event_edit_any_role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "event.edit_any")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )

    # Lot 3.4, §6 -- les deux droits sur les campagnes, MÊME patron de
    # requête que `session_edit_role_ids`/`event_edit_any_role_ids`
    # ci-dessus. `campaign.manage` gouverne création ET modification (un
    # seul droit, même métier) ; `campaign.delete` est distinct
    # (arbitrage du porteur du 22 août).
    campaign_manage_role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "campaign.manage")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )
    campaign_delete_role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "campaign.delete")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )

    # Brief « Accès au module Débriefing », 22 août 2026 -- porte de
    # module, PAS un droit sur le contenu : forme réduite, `role_ids`
    # seulement (§4). Pas d'`impact` ni `from_env` : ces deux champs
    # répondent à des problèmes que `app_access` a et que ce droit n'a
    # pas (aucun garde-fou anti-verrouillage, aucune résolution par
    # variable d'environnement).
    debrief_access_role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "debrief.access")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )

    # Lot « /dcs et « Piloter l'agent » » (rr-v1.3.0+61) : les rôles qui envoient des ordres à l'agent -- même forme que
    # `debrief_access`.
    agent_pilot_role_ids = await _roles_de(db, AGENT_PILOT)

    # Lot « L'évènement privé » (C3) : les rôles « amis », qui ne voient pas les
    # évènements privés -- même forme que `debrief_access`.
    amis_role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "planif.ami")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )

    # Lot « Les relances » (R7) : les rôles dont les porteurs reçoivent les MP
    # de relance. Lot « Les relances nominatives » (R3) : et les comptes
    # choisis par leur nom (`account_capability`), en texte -- snowflake
    # Discord, au-delà de Number.MAX_SAFE_INTEGER.
    relances_role_ids = list(
        (
            await db.execute(
                select(RoleCapability.role_id)
                .where(RoleCapability.capability == "relances.destinataire")
                .order_by(RoleCapability.role_id)
            )
        ).scalars().all()
    )
    relances_profile_ids = [
        str(pid)
        for pid in (
            await db.execute(
                select(AccountCapability.profile_id)
                .where(AccountCapability.capability == "relances.destinataire")
                .order_by(AccountCapability.profile_id)
            )
        ).scalars().all()
    ]

    # Lot 3.3, §4 -- UNE SEULE requête pour tout ce qui suit (impact du
    # bloc 4 ET compte du tableau de référence, bloc 6) : id + snapshot de
    # TOUS les profils. Jamais envoyé au front tel quel -- seuls des
    # agrégats (compte par rôle) en sortent (§4④ : « le compte ne se
    # déduit jamais côté client, le front n'a pas les rôles des membres et
    # ne doit pas les recevoir »).
    all_profiles_snapshots = (
        await db.execute(select(Profile.id, Profile.roles_snapshot))
    ).all()

    # --- §4③/§4④ : impact d'un retrait, PAR rôle de la liste d'accès ---
    # impact(R) = nombre de profils NON ADMINISTRATEURS dont
    # roles_snapshot ∩ app_access_role_ids == {R} exactement. L'exclusion
    # des administrateurs n'est pas un détail (§4③) : un administrateur
    # entre toujours, quels que soient ses rôles -- l'inclure ferait
    # sur-affirmer la phrase, exactement la faute que ce lot répare.
    impact_by_role: dict[str, int] = {rid: 0 for rid in app_access_role_ids}
    # Lot « L'accès de tout le serveur » : option allumée, une fiche non archivée entre sans rôle ;
    # retirer un rôle ne fait alors perdre l'entrée qu'aux fiches déjà archivées.
    ouvert = await acces_serveur_ouvert(db)
    non_archives: set[int] = set()
    if ouvert:
        non_archives = set((await db.execute(
            select(Profile.id).where(Profile.archived_at.is_(None))
        )).scalars().all())
    if app_access_role_ids:
        for pid, snapshot in all_profiles_snapshots:
            if str(pid) in settings.admin_ids_set or pid in non_archives:
                continue
            snap = {str(r) for r in (snapshot or [])}
            inter = snap & app_access_role_ids
            if len(inter) == 1:
                (only_role,) = inter
                impact_by_role[only_role] += 1

    # --- §4⑤ : le tableau de référence -- périmètre des rôles que
    # l'application référence, ET EUX SEULS (pas le catalogue complet du
    # serveur Discord) : accès, rattachement d'escadrille, désignation des
    # chefs, édition du planning, plus les deux droits neufs. Ordre
    # déterministe, dédoublonné -- un rôle qui cumule plusieurs offices
    # (ex. rattache une escadrille ET édite le planning) n'apparaît
    # qu'une fois.
    role_reference_perimeter: list[str] = []

    def _add_ref_role(rid: str | None) -> None:
        if rid and rid not in role_reference_perimeter:
            role_reference_perimeter.append(rid)

    for rid in sorted(app_access_role_ids):
        _add_ref_role(rid)
    for sq in squadrons:
        _add_ref_role(sq.discord_role_id)
    _add_ref_role(chef_role_id)
    for rid in role_ids:  # event.create
        _add_ref_role(rid)
    for rid in session_edit_role_ids:
        _add_ref_role(rid)
    for rid in event_edit_any_role_ids:
        _add_ref_role(rid)
    for rid in campaign_manage_role_ids:
        _add_ref_role(rid)
    for rid in campaign_delete_role_ids:
        _add_ref_role(rid)
    for rid in debrief_access_role_ids:
        _add_ref_role(rid)
    for rid in amis_role_ids:
        _add_ref_role(rid)
    for rid in agent_pilot_role_ids:   # rr-v1.3.0+61 : « Piloter l'agent » (l'office se déduit au front)
        _add_ref_role(rid)

    # Compte simple par rôle référencé -- TOUS les profils (aucune
    # exclusion d'administrateur ici, à la différence de l'impact
    # ci-dessus : §4⑤ ne le demande pas, c'est un décompte de lecture, pas
    # une conséquence de retrait). Une seule passe sur les données déjà
    # récupérées -- « une seule requête pour tous les rôles » (§4⑤).
    ref_perimeter_set = set(role_reference_perimeter)
    counts_by_role: dict[str, int] = {rid: 0 for rid in role_reference_perimeter}
    for _pid, snapshot in all_profiles_snapshots:
        for rid in (snapshot or []):
            rid = str(rid)
            if rid in ref_perimeter_set:
                counts_by_role[rid] += 1

    role_reference = [
        {"role_id": rid, "count": counts_by_role[rid]}
        for rid in role_reference_perimeter
    ]

    return {
        "you": {
            "is_admin": is_user_admin,
            "leads_squadron_ids": leads_squadron_ids,
            "deputy_squadron_id": deputy_squadron_id,
        },
        "chef_role_id": chef_role_id,
        "squadrons": squadrons_payload,
        "event_editors": {
            "role_ids": role_ids,
            "profile_ids": profile_ids,
        },
        "content_rights": {
            "session_edit": {"role_ids": session_edit_role_ids},
            "event_edit_any": {"role_ids": event_edit_any_role_ids},
            "campaign_manage": {"role_ids": campaign_manage_role_ids},
            "campaign_delete": {"role_ids": campaign_delete_role_ids},
        },
        "role_reference": role_reference,
        "app_access": {
            "role_ids": sorted(app_access_role_ids),
            "impact": impact_by_role,
        },
        "debrief_access": {
            "role_ids": debrief_access_role_ids,
        },
        "server_access": {
            "actif": ouvert,
            "entres": await _entres_sans_role(db) if ouvert else 0,
        },
        "agent_pilot": {
            "role_ids": agent_pilot_role_ids,
        },
        "relances": {
            "role_ids": relances_role_ids,
            "profile_ids": relances_profile_ids,
        },
        "amis": {
            "role_ids": amis_role_ids,
        },
    }


async def _entres_sans_role(db: AsyncSession) -> int:
    """Lot « L'accès de tout le serveur » : les fiches non archivées qui ne tiennent qu'à
    l'option (`effectif.sans_role`). Lot « rr-acces-premiere-connexion » : et qui sont venues."""
    return len(await effectif.sans_role(db) & await effectif.venues(db))


@router.put("/rights/chef-role")
async def put_chef_role(
    payload: ChefRolePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Écrit l'UNIQUE ligne `role_capabilities(role_id, 'command.access')`
    (§7.6) : supprime les lignes existantes de cette capacité, insère la
    nouvelle. `role_id` nul -> aucune ligne. Ce geste peut fermer le
    module à des gens -- il ne peut pas le fermer à l'agissant, admin par
    construction (branche 1 du §6.1). Aucun garde-fou supplémentaire
    requis."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    ancien_role = next(iter(await _roles_de(db, "command.access")), None)   # lot « Polish du Centre »
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "command.access")
    )
    role_id = str(payload.role_id) if payload.role_id else None
    if role_id:
        db.add(RoleCapability(role_id=role_id, capability="command.access"))
    journal.consigner(
        db, user, "rights.chef_role",
        lignes=journal.ecarts({"role_id": ancien_role}, {"role_id": role_id}),
    )
    await db.commit()

    return {"chef_role_id": role_id}


@router.put("/squadrons/{squadron_id}/leader")
async def put_squadron_leader(
    squadron_id: int,
    payload: SquadronLeaderPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Le geste atomique de désignation du chef (§7.3) : abaisser le
    titulaire à `member` s'il existe, `flush()`, PUIS promouvoir -- l'ordre
    et le `flush()` sont impératifs, l'index unique partiel rejetterait
    sinon un instant deux `leader` ouverts (idiome exact de
    `app/squadron.py:104-106`). Si le nouveau chef était `deputy` de cette
    escadrille, son poste d'adjoint est libéré (même ligne, changement de
    rang -- il ne peut pas être les deux)."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    squadron = await db.get(Squadron, squadron_id)
    if squadron is None or squadron.status != "actif":
        raise HTTPException(
            status_code=404, detail="Escadrille introuvable ou non active."
        )

    actor_id = int(user["id"])
    now = datetime.now(timezone.utc)

    target_membership = None
    if payload.profile_id is not None:
        target_id = int(payload.profile_id)
        stmt = select(SquadronMembership).where(
            SquadronMembership.profile_id == target_id,
            SquadronMembership.squadron_id == squadron_id,
            SquadronMembership.ended_at.is_(None),
        )
        target_membership = (await db.execute(stmt)).scalar_one_or_none()
        if target_membership is None:
            raise HTTPException(
                status_code=422,
                detail="Ce compte ne porte pas d'appartenance ouverte sur cette escadrille.",
            )
        chef_role_stmt = (
            select(RoleCapability.role_id)
            .where(RoleCapability.capability == "command.access")
            .limit(1)
        )
        chef_role_id = (await db.execute(chef_role_stmt)).scalar_one_or_none()
        target_profile = await db.get(Profile, target_id)
        snapshot = (target_profile.roles_snapshot if target_profile else None) or []
        if not chef_role_id or chef_role_id not in snapshot:
            raise HTTPException(
                status_code=422,
                detail="Ce membre ne porte pas le rôle Discord des chefs au dernier relevé (connexion ou appel).",
            )

    current_leader_stmt = select(SquadronMembership).where(
        SquadronMembership.squadron_id == squadron_id,
        SquadronMembership.role == "leader",
        SquadronMembership.ended_at.is_(None),
    )
    current_leader = (await db.execute(current_leader_stmt)).scalar_one_or_none()
    ancien_chef = str(current_leader.profile_id) if current_leader is not None else None   # lot « Polish du Centre »
    if current_leader is not None and (
        target_membership is None or current_leader.id != target_membership.id
    ):
        current_leader.role = "member"
        current_leader.role_granted_by = actor_id
        current_leader.role_granted_at = now
        await db.flush()  # impératif -- l'index unique partiel rejetterait sinon un instant deux 'leader' ouverts

    if target_membership is not None:
        target_membership.role = "leader"  # libère aussi le poste d'adjoint : même ligne
        target_membership.role_granted_by = actor_id
        target_membership.role_granted_at = now

    journal.consigner(
        db, user, "squadron.leader", objet=squadron.designation,
        lignes=journal.ecarts(
            {"profile_id": ancien_chef},
            {"profile_id": str(target_membership.profile_id) if target_membership is not None else None},
        ),
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="Conflit lors de la désignation du chef -- réessayez."
        )

    leader_out = None
    if target_membership is not None:
        promoted = await db.get(Profile, target_membership.profile_id)
        leader_out = {
            "id": str(promoted.id),
            "name": promoted.global_name or promoted.username,
        }
    return {"leader": leader_out}


@router.put("/squadrons/{squadron_id}/deputy")
async def put_squadron_deputy(
    squadron_id: int,
    payload: SquadronDeputyPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Désignation/révocation de l'adjoint (§7.4). Même geste atomique que
    le chef (§7.3), SANS la condition de rôle Discord -- l'adjoint se
    choisit parmi TOUS les membres de l'escadrille. Autorité : admin OU
    `leader` DE CETTE ESCADRILLE PRÉCISE (jamais un leader d'une autre).
    422 si la cible est le `leader` en poste."""
    squadron = await db.get(Squadron, squadron_id)
    if squadron is None or squadron.status != "actif":
        raise HTTPException(
            status_code=404, detail="Escadrille introuvable ou non active."
        )

    actor_id = int(user["id"])
    if not is_admin(user):
        leader_here_stmt = select(SquadronMembership.id).where(
            SquadronMembership.profile_id == actor_id,
            SquadronMembership.squadron_id == squadron_id,
            SquadronMembership.role == "leader",
            SquadronMembership.ended_at.is_(None),
        )
        is_leader_here = (await db.execute(leader_here_stmt)).first() is not None
        if not is_leader_here:
            raise HTTPException(
                status_code=403,
                detail="Réservé à l'administrateur ou au chef de cette escadrille.",
            )

    now = datetime.now(timezone.utc)

    target_membership = None
    if payload.profile_id is not None:
        target_id = int(payload.profile_id)
        stmt = select(SquadronMembership).where(
            SquadronMembership.profile_id == target_id,
            SquadronMembership.squadron_id == squadron_id,
            SquadronMembership.ended_at.is_(None),
        )
        target_membership = (await db.execute(stmt)).scalar_one_or_none()
        if target_membership is None:
            raise HTTPException(
                status_code=422,
                detail="Ce compte ne porte pas d'appartenance ouverte sur cette escadrille.",
            )
        if target_membership.role == "leader":
            raise HTTPException(
                status_code=422, detail="Le chef en poste ne peut pas être aussi adjoint."
            )

    current_deputy_stmt = select(SquadronMembership).where(
        SquadronMembership.squadron_id == squadron_id,
        SquadronMembership.role == "deputy",
        SquadronMembership.ended_at.is_(None),
    )
    current_deputy = (await db.execute(current_deputy_stmt)).scalar_one_or_none()
    ancien_adjoint = str(current_deputy.profile_id) if current_deputy is not None else None   # lot « Polish du Centre »
    if current_deputy is not None and (
        target_membership is None or current_deputy.id != target_membership.id
    ):
        current_deputy.role = "member"
        current_deputy.role_granted_by = actor_id
        current_deputy.role_granted_at = now
        await db.flush()  # impératif -- même contrainte que le chef

    if target_membership is not None:
        target_membership.role = "deputy"
        target_membership.role_granted_by = actor_id
        target_membership.role_granted_at = now

    journal.consigner(
        db, user, "squadron.deputy", objet=squadron.designation,
        lignes=journal.ecarts(
            {"profile_id": ancien_adjoint},
            {"profile_id": str(target_membership.profile_id) if target_membership is not None else None},
        ),
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409, detail="Conflit lors de la désignation de l'adjoint -- réessayez."
        )

    deputy_out = None
    if target_membership is not None:
        promoted = await db.get(Profile, target_membership.profile_id)
        deputy_out = {
            "id": str(promoted.id),
            "name": promoted.global_name or promoted.username,
        }
    return {"deputy": deputy_out}


@router.put("/rights/event-editors")
async def put_event_editors(
    payload: EventEditorsPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remplacement COMPLET des deux listes d'éditeurs du planning (§7.5).
    409 si les deux sont vides -- « au moins un éditeur du planning doit
    subsister ». Les `profile_ids` doivent exister dans `profiles` -> 422
    sinon."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    role_ids = [str(r) for r in payload.role_ids]
    profile_ids_raw = [str(p) for p in payload.profile_ids]

    if not role_ids and not profile_ids_raw:
        raise HTTPException(
            status_code=409, detail="Au moins un éditeur du planning doit subsister."
        )

    profile_ids_int = []
    for pid in profile_ids_raw:
        try:
            profile_ids_int.append(int(pid))
        except ValueError:
            raise HTTPException(
                status_code=422, detail=f"Identifiant de compte invalide : {pid}"
            )

    if profile_ids_int:
        existing_stmt = select(Profile.id).where(Profile.id.in_(profile_ids_int))
        existing_ids = set((await db.execute(existing_stmt)).scalars().all())
        missing = [str(pid) for pid in profile_ids_int if pid not in existing_ids]
        if missing:
            raise HTTPException(
                status_code=422, detail=f"Compte(s) inconnu(s) : {', '.join(missing)}"
            )

    avant_roles = await _roles_de(db, "event.create")   # lot « Polish du Centre »
    avant_comptes = await _comptes_de(db, "event.create")
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "event.create")
    )
    await db.execute(
        delete(AccountCapability).where(AccountCapability.capability == "event.create")
    )
    for rid in role_ids:
        db.add(RoleCapability(role_id=rid, capability="event.create"))
    for pid in profile_ids_int:
        db.add(
            AccountCapability(
                profile_id=pid, capability="event.create", granted_by=int(user["id"])
            )
        )
    journal.consigner(
        db, user, "rights.event_editors",
        lignes=journal.ecarts(
            {"role_ids": avant_roles, "profile_ids": avant_comptes},
            {"role_ids": role_ids, "profile_ids": [str(p) for p in profile_ids_int]},
        ),
    )
    await db.commit()

    return {
        "event_editors": {
            "role_ids": role_ids,
            "profile_ids": [str(p) for p in profile_ids_int],
        }
    }


@router.put("/rights/server-access")
async def put_server_access(
    payload: ServerAccessPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « L'accès de tout le serveur » : allume ou éteint l'option qui fait entrer tout membre
    du serveur Discord sans rôle. Administrateur seul -> 403 sinon. Même valeur qu'en place : rien
    n'est écrit ni journalisé. Sinon : écriture, journal, commit, cache vidé, puis l'appel -- qui
    crée les fiches à l'allumage, et range aux Archives à l'extinction."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    avant = await acces_serveur_ouvert(db)
    if payload.actif != avant:
        poser = {"valeur": "1" if payload.actif else "0", "maj_le": func.now(), "maj_par": int(user["id"])}
        await db.execute(
            pg_insert(Reglage)
            .values(cle=CLE_ACCES_SERVEUR, **poser)
            .on_conflict_do_update(index_elements=[Reglage.cle], set_=poser)
        )
        journal.consigner(
            db, user, "rights.server_access",
            lignes=journal.ecarts({"actif": avant}, {"actif": payload.actif}),
        )
        await db.commit()
        invalidate_acces_serveur_cache()  # après commit, jamais avant
        appel.demander_appel("droits")

    return {
        "server_access": {
            "actif": payload.actif,
            "entres": await _entres_sans_role(db) if payload.actif else 0,
        }
    }


@router.put("/rights/app-access")
async def put_app_access(
    payload: AppAccessPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remplacement COMPLET de la liste des rôles qui ouvrent la connexion
    (Lot 3.2d Volet 3, second temps, §6.2) -- même patron que
    `PUT /rights/event-editors`. Administrateur seul -> 403 sinon.
    409 si la liste est vide -- « au moins un rôle doit ouvrir la
    connexion ». AUCUN garde-fou serveur sur le rôle que l'agissant porte
    lui-même : l'administrateur entre inconditionnellement (§5.1), il ne
    peut pas se verrouiller dehors -- le garde-fou est une confirmation
    d'écran, pas une règle serveur. AUCUNE validation contre la liste des
    rôles du serveur Discord : un rôle référencé mais absent du serveur
    reste conservable et retirable, le signaler est le travail de l'écran.
    """
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    role_ids = [str(r) for r in payload.role_ids]

    if not role_ids:
        raise HTTPException(
            status_code=409, detail="Au moins un rôle doit ouvrir la connexion."
        )

    avant_roles = await _roles_de(db, "app.access")   # lot « Polish du Centre »
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "app.access")
    )
    for rid in role_ids:
        db.add(RoleCapability(role_id=rid, capability="app.access"))
    journal.consigner(
        db, user, "rights.app_access",
        lignes=journal.ecarts({"role_ids": avant_roles}, {"role_ids": role_ids}),
    )
    await db.commit()

    # Sans quoi l'effet immédiat promis par l'écran Droits n'existe pas
    # (§6.2) -- après commit, jamais avant.
    invalidate_app_access_cache()
    # Lot « rr-appel-apres-config » : les rôles d'accès changent l'effectif -- après le commit.
    appel.demander_appel("droits")

    return {
        "app_access": {
            "role_ids": role_ids,
        }
    }


@router.put("/rights/debrief-access")
async def put_debrief_access(
    payload: DebriefAccessPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remplacement COMPLET de la liste des rôles qui ouvrent le module
    Débriefing (brief « Accès au module Débriefing », 22 août 2026) --
    une porte de module a sa route, même patron structurel que
    `PUT /rights/app-access`. Administrateur seul -> 403 sinon.

    **Aucun 409 sur liste vide** (à la différence de `app-access`) :
    vider cette liste est un geste légitime et sans danger -- le module
    redevient réservé aux administrateurs, exactement son état
    d'aujourd'hui ; personne ne perd un accès qu'il ne peut pas
    récupérer (§5 du brief).

    **Aucune invalidation de cache** (à la différence de `app-access`) :
    `app.access` en a un parce qu'il est lu à chaque requête pour garder
    la porte d'entrée. `debrief.access` passe par `has_capability()`,
    lu à chaque requête via `require_debrief_access` -- rien à invalider
    ici (§4 du brief).

    **Aucun compte d'impact** (à la différence de `app_access`) : ce
    champ répond à un problème d'anti-verrouillage que cette porte n'a
    pas."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    role_ids = [str(r) for r in payload.role_ids]

    avant_roles = await _roles_de(db, "debrief.access")   # lot « Polish du Centre »
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "debrief.access")
    )
    for rid in role_ids:
        db.add(RoleCapability(role_id=rid, capability="debrief.access"))
    journal.consigner(
        db, user, "rights.debrief_access",
        lignes=journal.ecarts({"role_ids": avant_roles}, {"role_ids": role_ids}),
    )
    await db.commit()

    return {
        "debrief_access": {
            "role_ids": role_ids,
        }
    }


@router.put("/rights/agent-pilot")
async def put_agent_pilot(
    payload: AgentPilotPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « /dcs et « Piloter l'agent » » (`rr-v1.3.0+61`) -- remplacement COMPLET de la liste des rôles qui envoient des
    ordres à l'agent du serveur DCS (capacité `agent.pilot` : `/dcs` sur Discord et les boutons de l'onglet Serveur DCS).
    Copie de `PUT /rights/debrief-access` : administrateur seul -> 403 sinon ; aucun 409 sur liste vide (les
    administrateurs pilotent toujours), aucune invalidation, aucun rôle refusé."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    role_ids = [str(r) for r in payload.role_ids]

    avant_roles = await _roles_de(db, AGENT_PILOT)
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == AGENT_PILOT)
    )
    for rid in role_ids:
        db.add(RoleCapability(role_id=rid, capability=AGENT_PILOT))
    journal.consigner(
        db, user, "rights.agent_pilot",
        lignes=journal.ecarts({"role_ids": avant_roles}, {"role_ids": role_ids}),
    )
    await db.commit()

    return {
        "agent_pilot": {
            "role_ids": role_ids,
        }
    }


@router.put("/rights/amis")
async def put_amis(
    payload: AmisPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « L'évènement privé » (C2) -- remplacement COMPLET de la liste des rôles
    « amis » (capacité `planif.ami`) : leurs porteurs ne voient pas les évènements
    privés de la Planification, ni ne peuvent y répondre. Copie de
    `PUT /rights/debrief-access` : administrateur seul -> 403 sinon ; aucun 409 sur
    liste vide. Rien d'autre : aucune réponse déjà faite n'est retirée, aucun appel à
    Discord."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    role_ids = [str(r) for r in payload.role_ids]

    avant_roles = await _roles_de(db, "planif.ami")
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "planif.ami")
    )
    for rid in role_ids:
        db.add(RoleCapability(role_id=rid, capability="planif.ami"))
    journal.consigner(
        db, user, "rights.amis",
        lignes=journal.ecarts({"role_ids": avant_roles}, {"role_ids": role_ids}),
    )
    await db.commit()

    return {
        "amis": {
            "role_ids": role_ids,
        }
    }


@router.put("/rights/relances")
async def put_relances(
    payload: RelancesPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « Les relances » (R7) -- remplacement COMPLET des rôles dont les
    porteurs reçoivent un MP quand un pilote d'escadrille n'a répondu à aucune
    occurrence de la fenêtre de `relances.en_retard` (R1). Administrateur seul -> 403
    sinon. Même patron que `PUT /rights/debrief-access` : aucune 409 sur
    liste vide (sans destinataire, aucun MP ne part) et aucun cache à
    invalider.

    Lot « Les relances nominatives » (R3, R5) : la route remplace aussi, dans
    la même écriture, les COMPTES destinataires (`account_capability`, la
    capacité `relances.destinataire`) ; une clé absente vaut une liste vide.
    Un identifiant de profil inconnu ou non numérique -> 422, avant toute
    écriture : rien ne s'écrit. Un compte archivé est accepté et gardé (il
    n'est jamais destinataire, cf. `relances.retenir_destinataires`) ;
    `granted_by` est l'administrateur qui enregistre, comme pour
    `PUT /rights/event-editors`. Après l'enregistrement, la passe des relances tourne sous
    le verrou de l'appel (`appel.passe_apres_reglage`) et se termine avant la
    réponse : un destinataire ajouté reçoit aussitôt la liste en cours. Une
    erreur de la passe se journalise, la route répond 200."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    role_ids = [str(r) for r in payload.role_ids]

    profile_ids_int: list[int] = []
    for pid in payload.profile_ids:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail=f"Compte inconnu : {pid}")
        if pid_int not in profile_ids_int:
            profile_ids_int.append(pid_int)

    if profile_ids_int:
        valides = set(
            (
                await db.execute(
                    select(Profile.id).where(Profile.id.in_(profile_ids_int))
                )
            ).scalars().all()
        )
        refuses = [str(pid) for pid in profile_ids_int if pid not in valides]
        if refuses:
            raise HTTPException(
                status_code=422, detail=f"Compte inconnu : {', '.join(refuses)}"
            )

    avant_roles = await _roles_de(db, "relances.destinataire")   # lot « Polish du Centre »
    avant_comptes = await _comptes_de(db, "relances.destinataire")
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "relances.destinataire")
    )
    await db.execute(
        delete(AccountCapability).where(AccountCapability.capability == "relances.destinataire")
    )
    for rid in role_ids:
        db.add(RoleCapability(role_id=rid, capability="relances.destinataire"))
    for pid in profile_ids_int:
        db.add(
            AccountCapability(
                profile_id=pid, capability="relances.destinataire", granted_by=int(user["id"])
            )
        )
    journal.consigner(
        db, user, "rights.relances",
        lignes=journal.ecarts(
            {"role_ids": avant_roles, "profile_ids": avant_comptes},
            {"role_ids": role_ids, "profile_ids": [str(p) for p in profile_ids_int]},
        ),
    )
    await db.commit()

    await appel.passe_apres_reglage()

    return {
        "relances": {
            "role_ids": role_ids,
            "profile_ids": [str(p) for p in profile_ids_int],
        }
    }


@router.put("/rights/content")
async def put_content_rights(
    payload: ContentRightsPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Remplacement COMPLET des quatre listes de rôles du bloc « Droits sur
    le contenu » (Lot 3.3, §3 ; étendu Lot 3.4, §6) -- `session.edit`,
    `event.edit_any`, `campaign.manage`, `campaign.delete` -- même patron
    que `PUT /rights/event-editors` / `PUT /rights/app-access`.
    Administrateur seul. **Refus global, jamais partiel** : la seule
    garde de cette route est `is_admin`, testée avant toute écriture --
    un refus ne touche rien, une acceptation écrit les quatre listes dans
    la même transaction. Aucune route neuve pour les deux droits
    campagne (§6) : ils entrent dans le payload de cette route existante.

    **Aucun 409 sur liste vide** (à la différence de `app-access`) :
    vider ces listes ne ferme aucune porte, les administrateurs
    conservent les quatre droits en dur et le créateur d'un événement peut
    toujours modifier le sien (§3)."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    session_edit_role_ids = [str(r) for r in payload.session_edit_role_ids]
    event_edit_any_role_ids = [str(r) for r in payload.event_edit_any_role_ids]
    campaign_manage_role_ids = [str(r) for r in payload.campaign_manage_role_ids]
    campaign_delete_role_ids = [str(r) for r in payload.campaign_delete_role_ids]

    avant_journal = {   # lot « Polish du Centre »
        "session_edit_role_ids": await _roles_de(db, "session.edit"),
        "event_edit_any_role_ids": await _roles_de(db, "event.edit_any"),
        "campaign_manage_role_ids": await _roles_de(db, "campaign.manage"),
        "campaign_delete_role_ids": await _roles_de(db, "campaign.delete"),
    }
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "session.edit")
    )
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "event.edit_any")
    )
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "campaign.manage")
    )
    await db.execute(
        delete(RoleCapability).where(RoleCapability.capability == "campaign.delete")
    )
    for rid in session_edit_role_ids:
        db.add(RoleCapability(role_id=rid, capability="session.edit"))
    for rid in event_edit_any_role_ids:
        db.add(RoleCapability(role_id=rid, capability="event.edit_any"))
    for rid in campaign_manage_role_ids:
        db.add(RoleCapability(role_id=rid, capability="campaign.manage"))
    for rid in campaign_delete_role_ids:
        db.add(RoleCapability(role_id=rid, capability="campaign.delete"))
    journal.consigner(
        db, user, "rights.content",
        lignes=journal.ecarts(avant_journal, {
            "session_edit_role_ids": session_edit_role_ids,
            "event_edit_any_role_ids": event_edit_any_role_ids,
            "campaign_manage_role_ids": campaign_manage_role_ids,
            "campaign_delete_role_ids": campaign_delete_role_ids,
        }),
    )
    await db.commit()

    return {
        "content_rights": {
            "session_edit": {"role_ids": session_edit_role_ids},
            "event_edit_any": {"role_ids": event_edit_any_role_ids},
            "campaign_manage": {"role_ids": campaign_manage_role_ids},
            "campaign_delete": {"role_ids": campaign_delete_role_ids},
        }
    }


# --- Lot « L'écran Escadre du Centre » : l'identité de l'escadre -------------

_SIGLE_RE = re.compile(r"^[A-Z0-9-]{1,12}$")

# Libellé du champ et plafond de caractères, pour « {Champ} : {n} caractères au plus. »
_WING_LIMITS = {
    "designation": ("Désignation", 40),
    "tag": ("Tag", 40),
    "full_name": ("Nom complet", 120),
    "period": ("Période", 60),
}


def _valider_identite_escadre(champs: dict) -> dict:
    """Valide et normalise les SEULS champs présents dans le corps de
    `PATCH /command/wing`. Fonction pure : rend les valeurs normalisées, lève
    `ValueError(message)` -- la route en fait un 422 portant ce message en
    `detail`.

    - `designation`, `tag` : rognés, ni vides ni au-delà de 40 caractères ;
    - `full_name`, `period` : rognés, vide -> `None`, 120 / 60 caractères au
      plus ;
    - `sigle` : rogné et mis en capitales, vide -> `None`, sinon
      `^[A-Z0-9-]{1,12}$`."""
    out: dict = {}
    for cle, valeur in champs.items():
        texte = (valeur or "").strip()
        if cle in ("designation", "tag"):
            libelle, plafond = _WING_LIMITS[cle]
            if not texte:
                article = "La désignation" if cle == "designation" else "Le tag"
                raise ValueError(f"{article} ne peut pas être vide.")
            if len(texte) > plafond:
                raise ValueError(f"{libelle} : {plafond} caractères au plus.")
            out[cle] = texte
        elif cle in ("full_name", "period"):
            libelle, plafond = _WING_LIMITS[cle]
            if len(texte) > plafond:
                raise ValueError(f"{libelle} : {plafond} caractères au plus.")
            out[cle] = texte or None
        elif cle == "sigle":
            texte = texte.upper()
            if texte and not _SIGLE_RE.match(texte):
                raise ValueError(
                    "Le sigle ne prend que des lettres, des chiffres et le tiret, douze au plus."
                )
            out[cle] = texte or None
    return out


def _wing_to_dict(wing: Wing) -> dict:
    """L'identité de l'escadre, EXACTEMENT ces six clés -- `NULL` compris.
    Aussi la clé `wing` de `/api/me`, seule source du front."""
    return {
        "designation": wing.designation,
        "full_name": wing.full_name,
        "period": wing.period,
        "sigle": wing.sigle,
        "tag": wing.tag,
        "emblem_sha": wing.emblem_sha,
    }


async def _load_wing(db: AsyncSession) -> Wing:
    wing = (
        await db.execute(select(Wing).order_by(Wing.id.asc()).limit(1))
    ).scalar_one_or_none()
    if wing is None:
        raise HTTPException(status_code=404, detail="Escadre introuvable.")
    return wing


@router.get("/wing")
async def get_wing(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """L'identité de l'escadre + `you: {is_admin}` -- le front choisit la vue
    administrateur ou la lecture seule. Garde : celle du module (accès au
    Centre), posée au point de montage."""
    wing = await _load_wing(db)
    payload = _wing_to_dict(wing)
    payload["you"] = {"is_admin": is_admin(user)}
    return payload


@router.patch("/wing")
async def patch_wing(
    payload: WingUpdatePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Écrire l'identité de l'escadre -- administrateur seul (403 sinon, rien
    d'écrit). Les champs présents sont validés par `_valider_identite_escadre`
    (422 avec son message). Le tag ne sert qu'à l'affichage (retrait des
    préfixes à la lecture) : rien de stocké n'est réécrit."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    wing = await _load_wing(db)
    champs = {k: getattr(payload, k) for k in payload.model_fields_set}
    try:
        valeurs = _valider_identite_escadre(champs)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    avant_journal = {c: getattr(wing, c) for c in _CHAMPS_ESCADRE}   # lot « Polish du Centre »
    for cle, valeur in valeurs.items():
        setattr(wing, cle, valeur)
    journal.consigner(
        db, user, "wing.edit",
        lignes=journal.ecarts(avant_journal, {c: getattr(wing, c) for c in _CHAMPS_ESCADRE}),
    )
    await db.commit()
    if "designation" in valeurs:
        # Lot « rr-wing-id-prerempli » : la première désignation fige l'identifiant de l'escadre.
        await reglages.figer_wing_id(db, user)
    await db.refresh(wing)
    return _wing_to_dict(wing)


@router.put("/wing/emblem")
async def put_wing_emblem(
    file: UploadFile = File(...),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Téléverser/remplacer l'emblème de l'escadre -- administrateur seul.
    Le circuit exact de `PUT /squadrons/{id}/crest` : autorité d'abord (un
    refus ne coûte jamais le décodage d'une image), lecture bornée (413),
    normalisation (422), temporaire, `emblem_sha` au commit, remplacement
    atomique APRÈS le commit."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    wing = await _load_wing(db)

    try:
        raw_bytes = await crests.read_bounded(file)
    except crests.CrestTooLarge as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    try:
        png_bytes, report = crests.normalize_crest(raw_bytes)
    except crests.CrestInvalidFormat as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    tmp_path = crests.write_temp_wing(png_bytes)
    try:
        wing.emblem_sha = hashlib.sha256(png_bytes).hexdigest()
        journal.consigner(db, user, "wing.emblem", toujours=True)
        await db.commit()
        await db.refresh(wing)
        crests.finalize_wing_emblem(tmp_path)
    finally:
        crests.discard_temp(tmp_path)

    payload = _wing_to_dict(wing)
    payload["crest_report"] = {
        "source_format": report.source_format,
        "source_width": report.source_width,
        "source_height": report.source_height,
        "source_bytes": report.source_bytes,
        "stored_side": report.stored_side,
        "stored_bytes": report.stored_bytes,
        "first_frame_retained": report.first_frame_retained,
    }
    return payload


# --- Lot « Les référentiels : types et armes » ------------------------------
# L'onglet Référentiels du Centre : à chaque clé DCS d'unité ou d'arme, un
# libellé ; à chaque type, sa catégorie (automatique, ou forcée). Lire est
# ouvert aux porteurs de l'accès au Centre (la garde du module) ; écrire est
# réservé aux administrateurs. Le référentiel ne change que l'AFFICHAGE et la
# catégorie des bilans -- jamais un décompte.

_REF_CONTRAT = "readyroom_referentiel_types_armes"
_REF_CLE_MAX = 120
_REF_LIBELLE_MAX = 60


class ReferentielTypePayload(BaseModel):
    """Corps de `PATCH /command/referentiels/types`. Champs PRÉSENTS seulement
    (`model_fields_set`) : `libelle` absent ne change rien, vide l'efface ;
    `categorie` absente ne change rien, `null` remet l'automatique."""

    cle: str
    libelle: Optional[str] = None
    categorie: Optional[str] = None


class ReferentielArmePayload(BaseModel):
    """Corps de `PATCH /command/referentiels/armes`."""

    cle: str
    libelle: Optional[str] = None


def _ref_libelle(valeur) -> Optional[str]:
    """Un libellé saisi à l'écran : rogné, vide -> `None`, 60 caractères au
    plus (`ValueError` sinon -> 422)."""
    texte = (valeur or "").strip()
    if len(texte) > _REF_LIBELLE_MAX:
        raise ValueError(f"Libellé : {_REF_LIBELLE_MAX} caractères au plus.")
    return texte or None


def _type_ref_to_dict(cle: str, row: Optional[DebriefUnitCategory]) -> dict:
    """Un type du référentiel : `categorie` = la catégorie sous laquelle ses
    destructions se rangent (`categorie_cible`), `categorie_auto` = celle de
    `categorize`, `forcee` = vrai si l'écran en a posé une."""
    return {
        "cle": cle,
        "libelle": row.libelle if row is not None else None,
        "categorie": referentiel.categorie_cible(cle),
        "categorie_auto": categorize.categorize(cle)[1],
        "forcee": bool(row is not None and row.categorie_forcee is not None),
    }


def _cle_tri(cle: str) -> tuple[str, str]:
    return (cle.casefold(), cle)


def _lire_entree_import(entree, vues: set, liste: str, avec_categorie: bool):
    """Lit UNE entrée d'un fichier importé. Rend `(cle, libelle, categorie,
    None)` ou `(cle, None, None, raison)` si l'entrée est refusée.

    `libelle` : `None` = ne change rien (absent, `null`, vide). `categorie` :
    `"absente"` (ne change rien), `None` (remet l'automatique) ou une valeur de
    `CATEGORIES`. Une clé n'entre dans `vues` que si elle est lisible : la
    seconde occurrence d'une même clé est refusée (par liste : une clé peut
    être à la fois un type et une arme)."""
    if not isinstance(entree, dict):
        return ("", None, None, f"{liste} : entrée illisible")
    cle = entree.get("cle")
    if not isinstance(cle, str) or not cle.strip():
        return ("", None, None, f"{liste} : clé absente ou vide")
    affichee = cle if len(cle) <= 40 else cle[:40] + "…"
    if len(cle) > _REF_CLE_MAX:
        return (affichee, None, None, f"{liste} : clé de plus de {_REF_CLE_MAX} caractères")
    if cle in vues:
        return (cle, None, None, f"{liste} : clé en double dans le fichier")
    vues.add(cle)

    libelle = None
    brut = entree.get("libelle")
    if brut is not None:
        if not isinstance(brut, str):
            return (cle, None, None, f"{liste} : libellé illisible")
        libelle = brut.strip() or None
        if libelle is not None and len(libelle) > _REF_LIBELLE_MAX:
            return (
                cle, None, None,
                f"{liste} : libellé de plus de {_REF_LIBELLE_MAX} caractères",
            )

    categorie = "absente"
    if avec_categorie and "categorie" in entree:
        brut = entree["categorie"]
        if brut is None:
            categorie = None
        elif not isinstance(brut, str) or brut not in referentiel.CATEGORIES:
            return (cle, None, None, f"{liste} : catégorie « {brut} » inconnue")
        else:
            categorie = brut
    return (cle, libelle, categorie, None)


def _analyser_import(contenu: dict, types_existants: dict, armes_existantes: dict) -> dict:
    """Analyse un fichier de référentiel (contrat `readyroom_referentiel_types_
    armes`, version 1). Fonction PURE : n'écrit rien, ne lit pas la base.

    - `types_existants` : `{cle: {"libelle": str | None, "categorie_forcee":
      str | None}}` (les lignes de `debrief_unit_category`) ;
    - `armes_existantes` : `{cle: libelle | None}` (les lignes de
      `referentiel_arme`).

    Rend `{"bilan": ..., "ecritures": {"types": [...], "armes": [...]}}`.
    `ValueError(message)` si le fichier est illisible (contrat ou version
    différents, `types` ou `armes` absents ou qui ne sont pas des listes) --
    la route en fait un 422.

    Les règles : une entrée refusée (clé vide ou de plus de 120 caractères,
    libellé de plus de 60, catégorie hors `CATEGORIES`, clé en double) va au
    bilan avec sa raison, le reste passe. Un libellé absent, `null` ou vide ne
    change RIEN ; une catégorie absente non plus, une catégorie `null` remet
    l'automatique. Rien n'est jamais supprimé. Un type que la table n'a pas
    encore vu est inséré avec le `display_name`, la `category` et le
    `resolved_from` de `categorize` -- s'il y a quelque chose à poser : une
    entrée qui ne changerait rien n'écrit pas de ligne."""
    if not isinstance(contenu, dict):
        raise ValueError("le fichier n'est pas un objet JSON")
    if contenu.get("contrat") != _REF_CONTRAT:
        raise ValueError(f"le contrat doit être « {_REF_CONTRAT} »")
    version = contenu.get("version")
    if type(version) is not int or version != 1:
        raise ValueError("la version du contrat doit être 1")
    for nom in ("types", "armes"):
        if not isinstance(contenu.get(nom), list):
            raise ValueError(f"« {nom} » est absent ou n'est pas une liste")

    refuses: list[dict] = []
    ecr_types: list[dict] = []
    ecr_armes: list[dict] = []
    t_poses = t_inchanges = t_forcees = 0
    a_poses = a_inchanges = 0

    vues: set = set()
    for entree in contenu["types"]:
        cle, libelle, categorie, raison = _lire_entree_import(entree, vues, "types", True)
        if raison is not None:
            refuses.append({"cle": cle, "raison": raison})
            continue
        ex = types_existants.get(cle)
        ex_libelle = ex.get("libelle") if ex else None
        ex_forcee = ex.get("categorie_forcee") if ex else None
        libelle_change = libelle is not None and libelle != ex_libelle
        if categorie == "absente":
            categorie_change = False
        elif categorie is None:
            categorie_change = ex_forcee is not None
        else:
            categorie_change = categorie != ex_forcee
        if libelle_change:
            t_poses += 1
        else:
            t_inchanges += 1
        if categorie_change:
            t_forcees += 1
        if not (libelle_change or categorie_change):
            continue
        ecriture: dict = {"cle": cle, "nouveau": ex is None}
        if libelle_change:
            ecriture["libelle"] = libelle
        if categorie_change:
            ecriture["categorie_forcee"] = categorie
        if ex is None:
            display_name, category, resolved_from = categorize.categorize(cle)
            ecriture.update(
                display_name=display_name, category=category, resolved_from=resolved_from
            )
        ecr_types.append(ecriture)

    vues = set()
    for entree in contenu["armes"]:
        cle, libelle, _, raison = _lire_entree_import(entree, vues, "armes", False)
        if raison is not None:
            refuses.append({"cle": cle, "raison": raison})
            continue
        if libelle is not None and libelle != armes_existantes.get(cle):
            a_poses += 1
            ecr_armes.append({"cle": cle, "libelle": libelle})
        else:
            a_inchanges += 1

    return {
        "bilan": {
            "contrat": contenu["contrat"],
            "version": version,
            "types": {"poses": t_poses, "inchanges": t_inchanges, "forcees": t_forcees},
            "armes": {"poses": a_poses, "inchanges": a_inchanges},
            "refuses": refuses,
        },
        "ecritures": {"types": ecr_types, "armes": ecr_armes},
    }


def _types_affiches(lignes, cles_vues: set) -> list:
    """Lot « Les référentiels n'affichent que les types vus » : filtre les
    lignes de `debrief_unit_category` pour l'écran Référentiels. Fonction
    PURE : n'écrit rien, ne lit pas la base.

    Garde une ligne si sa clé est vue par les écrans (`cles_vues`), ou si elle
    porte un libellé ou une catégorie forcée -- rien de ce qu'un
    administrateur a posé ne disparaît. Écarte le reste (les missiles, bombes,
    obus et leurres que le moteur recense aussi, et que les écrans n'affichent
    jamais). La table n'est pas touchée."""
    return [
        r for r in lignes
        if r.unit_type in cles_vues or r.libelle or r.categorie_forcee
    ]


def _cles_emport(emports) -> set[str]:
    """Les clés d'arme des emports des vols (`stats.rrlog_vol.emport`), pour les Référentiels."""
    cles: set[str] = set()
    for emport in emports:
        for e in emport or []:
            arme = e.get("arme") if isinstance(e, dict) else None
            if isinstance(arme, str) and arme.strip():
                cles.add(arme)
    return cles


@router.get("/referentiels")
async def get_referentiels(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Le référentiel entier, pour l'écran : les types vus (les lignes de
    `debrief_unit_category` que les écrans affichent -- évènements, cimetière,
    vols -- ou qui portent un libellé ou une catégorie forcée), les armes (les clés de `referentiel_arme` UNION
    les armes distinctes des évènements), les catégories admises et
    `you: {is_admin}`. Tri sans casse sur la clé. Garde : celle du module."""
    lignes = (await db.execute(select(DebriefUnitCategory))).scalars().all()
    # Lot « Les référentiels n'affichent que les types vus » : les clés que les
    # écrans affichent.
    cles_vues: set = set()
    for colonne in (
        DebriefEvent.initiator_unit_type,
        DebriefEvent.target_unit_type,
        DebriefGraveyard.unit_type,
        DebriefFlight.aircraft_type,
    ):
        cles_vues.update(
            (await db.execute(select(colonne).where(colonne.is_not(None)).distinct()))
            .scalars().all()
        )
    types = [_type_ref_to_dict(r.unit_type, r) for r in _types_affiches(lignes, cles_vues)]
    types.sort(key=lambda t: _cle_tri(t["cle"]))

    libelles = {
        cle: libelle
        for cle, libelle in (
            await db.execute(select(ReferentielArme.cle, ReferentielArme.libelle))
        ).all()
    }
    vues = (
        await db.execute(
            select(DebriefEvent.weapon).where(DebriefEvent.weapon.is_not(None)).distinct()
        )
    ).scalars().all()
    # Lot « Retouches d'audit, lot B » : les armes de l'emport des vols (`rrlog_vol.emport`) y paraissent aussi.
    chemin = DebriefFlight.stats["rrlog_vol"]["emport"]
    emports = (await db.execute(select(chemin).where(chemin.is_not(None)))).scalars().all()
    cles_armes = set(libelles) | set(vues) | _cles_emport(emports)
    armes = [{"cle": cle, "libelle": libelles.get(cle)} for cle in cles_armes]
    armes.sort(key=lambda a: _cle_tri(a["cle"]))

    return {
        "types": types,
        "armes": armes,
        "categories": list(referentiel.CATEGORIES),
        "you": {"is_admin": is_admin(user)},
    }


@router.patch("/referentiels/types")
async def patch_referentiel_type(
    payload: ReferentielTypePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Écrire le libellé et/ou la catégorie d'un type -- administrateur seul
    (403 sinon, rien d'écrit). Champs présents seulement : `libelle` vide ->
    `NULL` ; `categorie` `null` -> automatique, sinon dans `CATEGORIES` (422).
    404 pour une clé absente de la table. Le dictionnaire des catégories
    forcées est relu après l'écriture : les bilans la suivent sans
    redémarrage."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    ligne = await db.get(DebriefUnitCategory, payload.cle)
    if ligne is None:
        raise HTTPException(status_code=404, detail="Type introuvable.")

    champs = payload.model_fields_set
    avant_journal = {"libelle": ligne.libelle, "categorie": ligne.categorie_forcee}   # lot « Polish du Centre »
    if "libelle" in champs:
        try:
            ligne.libelle = _ref_libelle(payload.libelle)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if "categorie" in champs:
        if payload.categorie is not None and payload.categorie not in referentiel.CATEGORIES:
            raise HTTPException(status_code=422, detail="Catégorie inconnue.")
        ligne.categorie_forcee = payload.categorie

    journal.consigner(
        db, user, "ref.type", objet=ligne.unit_type,
        lignes=journal.ecarts(
            avant_journal, {"libelle": ligne.libelle, "categorie": ligne.categorie_forcee}
        ),
    )
    await db.commit()
    await referentiel.charger(db)
    return _type_ref_to_dict(ligne.unit_type, ligne)


@router.patch("/referentiels/armes")
async def patch_referentiel_arme(
    payload: ReferentielArmePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Écrire le libellé d'une arme -- administrateur seul. Upsert dans
    `referentiel_arme` ; libellé vide -> `NULL`."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    cle = payload.cle
    if not cle.strip() or len(cle) > _REF_CLE_MAX:
        raise HTTPException(status_code=422, detail="Clé d'arme invalide.")
    try:
        libelle = _ref_libelle(payload.libelle)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    ligne = await db.get(ReferentielArme, cle)
    ancien_libelle = ligne.libelle if ligne is not None else None   # lot « Polish du Centre »
    if ligne is None:
        ligne = ReferentielArme(cle=cle, libelle=libelle)
        db.add(ligne)
    else:
        ligne.libelle = libelle
    journal.consigner(
        db, user, "ref.arme", objet=cle,
        lignes=journal.ecarts({"libelle": ancien_libelle}, {"libelle": libelle}),
    )
    await db.commit()
    return {"cle": ligne.cle, "libelle": ligne.libelle}


def _insertion_type(w: dict):
    """Lot « Le Centre côté serveur » : l'instruction qui insère un type
    NEUF du référentiel importé. Fonction PURE : construit l'instruction, ne
    l'exécute pas. Les six colonnes sont celles qu'écrivait `db.add`. Si un
    dépôt a créé la même clé au même instant, l'instruction ne tombe plus
    (`ON CONFLICT`) : elle ne pose que `libelle` et `categorie_forcee`, et
    seulement celles que l'écriture `w` porte ; `display_name`, `category` et
    `resolved_from` d'une ligne que le dépôt vient de créer ne sont jamais
    écrasés. Sans `libelle` ni `categorie_forcee`, `DO NOTHING`."""
    stmt = pg_insert(DebriefUnitCategory).values(
        unit_type=w["cle"],
        display_name=w["display_name"],
        category=w["category"],
        resolved_from=w["resolved_from"],
        libelle=w.get("libelle"),
        categorie_forcee=w.get("categorie_forcee"),
    )
    cles = [c for c in ("libelle", "categorie_forcee") if c in w]
    if cles:
        return stmt.on_conflict_do_update(
            index_elements=["unit_type"],
            set_={c: getattr(stmt.excluded, c) for c in cles},
        )
    return stmt.on_conflict_do_nothing(index_elements=["unit_type"])


def _insertion_arme(w: dict):
    """Lot « Le Centre côté serveur » : l'instruction qui insère une arme
    NEUVE du référentiel importé -- même patron que `_insertion_type`. Un
    conflit sur `cle` pose le libellé importé. Fonction PURE."""
    stmt = pg_insert(ReferentielArme).values(cle=w["cle"], libelle=w["libelle"])
    return stmt.on_conflict_do_update(
        index_elements=["cle"], set_={"libelle": stmt.excluded.libelle}
    )


@router.post("/referentiels/import")
async def post_referentiels_import(
    contenu: dict = Body(...),
    appliquer: int = Query(0, ge=0, le=1),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Importer un fichier de référentiel -- administrateur seul. `appliquer=0` :
    RIEN n'est écrit, la route rend le bilan ; `appliquer=1` : écrit, relit les
    catégories forcées, rend le même bilan. Fichier illisible -> 422
    (`_analyser_import`)."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    lignes = (await db.execute(select(DebriefUnitCategory))).scalars().all()
    par_cle = {r.unit_type: r for r in lignes}
    types_existants = {
        cle: {"libelle": r.libelle, "categorie_forcee": r.categorie_forcee}
        for cle, r in par_cle.items()
    }
    armes_lignes = (await db.execute(select(ReferentielArme))).scalars().all()
    armes_par_cle = {r.cle: r for r in armes_lignes}
    armes_existantes = {cle: r.libelle for cle, r in armes_par_cle.items()}

    try:
        analyse = _analyser_import(contenu, types_existants, armes_existantes)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if appliquer == 1:
        for w in analyse["ecritures"]["types"]:
            if w["nouveau"]:
                # Lot « Le Centre côté serveur » : sans heurt si un dépôt a
                # créé le même type entre la lecture et l'écriture.
                await db.execute(_insertion_type(w))
                continue
            ligne = par_cle[w["cle"]]
            if "libelle" in w:
                ligne.libelle = w["libelle"]
            if "categorie_forcee" in w:
                ligne.categorie_forcee = w["categorie_forcee"]
        for w in analyse["ecritures"]["armes"]:
            ligne = armes_par_cle.get(w["cle"])
            if ligne is None:
                await db.execute(_insertion_arme(w))   # lot « Le Centre côté serveur »
            else:
                ligne.libelle = w["libelle"]
        bilan = analyse["bilan"]   # lot « Polish du Centre »
        journal.consigner(
            db, user, "ref.import", toujours=True,
            lignes=journal.ecarts({}, {
                "poses": bilan["types"]["poses"] + bilan["armes"]["poses"],
                "refuses": len(bilan["refuses"]),
            }),
        )
        await db.commit()
        await referentiel.charger(db)

    return analyse["bilan"]


# ---------------------------------------------------------------------------
# Lot « L'écran Archives du Centre » -- les membres archivés et les
# sauvegardes. Le verrou d'accès au Centre est posé au point de montage ;
# les sauvegardes sont réservées à l'administrateur (403 sinon, comme
# `PATCH /command/wing`) et la liste n'est même pas rendue aux autres.
# ---------------------------------------------------------------------------


def _derniere_escadrille(appartenances) -> Optional[str]:
    """La désignation de l'escadrille de l'appartenance close la plus récente
    (`ended_at` le plus grand), quel que soit le statut de l'escadrille.
    `appartenances` : des couples `(ended_at, désignation)` ; une appartenance
    sans `ended_at` (ouverte) n'est pas une sortie et ne compte pas. `None`
    sans appartenance. Pure : testée hors ligne (tests/test_archives.py).

    Lot « Un membre peut appartenir à plusieurs escadrilles » : un membre de plusieurs escadrilles
    les quitte d'un seul instant (l'appel) ; les désignations closes à ce MÊME instant se joignent
    par « · », dans l'ordre reçu (celui des ids). Une seule appartenance close la plus récente :
    sa désignation seule, comme avant."""
    closes = [(fin, nom) for fin, nom in appartenances if fin is not None]
    if not closes:
        return None
    derniere = max(c[0] for c in closes)
    return joindre_escadrilles([nom for fin, nom in closes if fin == derniere])


@router.get("/archives")
async def get_archives(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """L'écran Archives : les membres archivés (`archived_at` posé), du plus
    récent au plus ancien puis par nom, et -- pour un administrateur seul --
    les sauvegardes. Les missions et les heures sont la `participation` de
    `_fiche_publique`, la source de F et de A : l'écran dit le même chiffre
    que F, rien n'est recompté ici."""
    profils = (
        await db.execute(
            select(Profile)
            .where(Profile.archived_at.is_not(None))
            .order_by(Profile.archived_at.desc(), func.coalesce(Profile.global_name, Profile.username))
        )
    ).scalars().all()
    appartenances: dict = {p.id: [] for p in profils}
    if profils:
        lignes = (
            await db.execute(
                select(SquadronMembership.profile_id, SquadronMembership.ended_at, Squadron.designation)
                .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
                .where(
                    SquadronMembership.profile_id.in_(list(appartenances)),
                    SquadronMembership.ended_at.is_not(None),
                )
                .order_by(Squadron.id.asc())
            )
        ).all()
        for profile_id, fin, designation in lignes:
            appartenances[profile_id].append((fin, designation))
    membres = []
    for p in profils:
        publique = await _fiche_publique(db, p.id)
        participation = publique[0]["participation"] if publique is not None else {}
        membres.append(
            {
                # str() impératif : snowflake Discord au-delà de Number.MAX_SAFE_INTEGER.
                "id": str(p.id),
                "name": p.global_name or p.username,
                "avatar_hash": p.avatar_hash,
                "archived_at": p.archived_at.isoformat(),
                "escadrille": _derniere_escadrille(appartenances[p.id]),
                "missions": participation.get("missions", 0),
                "heures": participation.get("heures", 0.0),
            }
        )
    admin = is_admin(user)
    return {
        "you": {"is_admin": admin},
        "membres": membres,
        "sauvegardes": sauvegardes.lister(settings.BACKUP_DIR) if admin else None,
        # Lot « Les sauvegardes automatiques » : le réglage, pour l'administrateur seul.
        "automatique": await _archives_automatique(db) if admin else None,
    }


async def _archives_automatique(db: AsyncSession) -> dict:
    """Lot « Les sauvegardes automatiques » : l'objet `automatique` de l'écran
    Archives -- le réglage effectif et l'échec de la dernière tentative
    (`{"date", "raison"}`, ou `null`)."""
    reglage = await sauvegardes_auto.lire_reglage(db)
    return {**reglage, "echec": sauvegardes_auto.dernier_echec()}


@router.put("/archives/automatique")
async def put_archives_automatique(
    payload: SauvegardeAutoPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « Les sauvegardes automatiques » : régler la sauvegarde automatique
    -- administrateur seul (403 sinon, avant toute lecture). La fréquence et la
    rétention sont validées par `sauvegardes_auto.valider_reglage` (422 avec son
    message). Écrit la ligne `id = 1`, créée si elle manque, et consigne le
    changement au journal. Aucune purge ici : une rétention réduite ne purge
    qu'à la sauvegarde automatique réussie suivante. Rend le même objet que
    `GET /command/archives`."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    try:
        apres = sauvegardes_auto.valider_reglage(payload.intervalle_h, payload.garder)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    avant = await sauvegardes_auto.lire_reglage(db)
    ligne = (
        await db.execute(select(SauvegardeAutoReglage).where(SauvegardeAutoReglage.id == 1))
    ).scalars().first()
    if ligne is None:
        db.add(SauvegardeAutoReglage(id=1, **apres))
    else:
        ligne.intervalle_h = apres["intervalle_h"]
        ligne.garder = apres["garder"]
        ligne.modifie_le = func.now()
    journal.consigner(
        db, user, "archives.automatique", lignes=journal.ecarts(avant, apres)
    )
    await db.commit()
    return await _archives_automatique(db)


@router.post("/archives/sauvegarde")
async def post_archives_sauvegarde(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """La sauvegarde manuelle -- administrateur seul (403 sinon). La base
    (`pg_dump`) et les écussons (une archive du volume `crests`) s'écrivent
    dans `BACKUP_DIR`, sous la révision Alembic en cours. Rend l'entrée neuve.
    409 si une sauvegarde est déjà en cours ; 500 si elle échoue -- rien n'est
    alors gardé. La restauration ne se fait jamais d'ici."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    version = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalars().first()
    revision = sauvegardes.etiquette_revision(version)
    try:
        entree = await sauvegardes.sauvegarder(
            settings.BACKUP_DIR, settings.DATABASE_URL, settings.CREST_STORAGE_DIR, revision
        )
        # Lot « Polish du Centre » : la sauvegarde réussie se consigne.
        journal.consigner(
            db, user, "archives.sauvegarde", toujours=True,
            lignes=journal.ecarts({}, {"fichier": entree["fichier_base"]}),
        )
        await db.commit()
        return entree
    except sauvegardes.SauvegardeEnCours as exc:
        raise HTTPException(status_code=409, detail="Une sauvegarde est déjà en cours.") from exc
    except sauvegardes.SauvegardeEchec as exc:
        raise HTTPException(
            status_code=500,
            detail=f"La sauvegarde a échoué : {exc}. Rien n'a été gardé.",
        ) from exc


@router.get("/archives/sauvegardes/{fichier}")
async def get_archives_sauvegarde(
    fichier: str,
    user: dict = Depends(get_current_user),
):
    """Le téléchargement d'une sauvegarde -- administrateur seul (403 sinon).
    404 si le nom n'est pas l'une des sept formes reconnues
    (`sauvegardes.nom_valide`) ou si le fichier manque dans `BACKUP_DIR`."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    if not sauvegardes.nom_valide(fichier):
        raise HTTPException(status_code=404, detail="Sauvegarde introuvable.")
    dossier = Path(settings.BACKUP_DIR).resolve()
    chemin = (dossier / fichier).resolve()
    if chemin.parent != dossier or not chemin.is_file():
        raise HTTPException(status_code=404, detail="Sauvegarde introuvable.")
    media = "application/gzip" if fichier.endswith(".tar.gz") else "application/octet-stream"
    return FileResponse(chemin, media_type=media, filename=fichier)


# ---------------------------------------------------------------------------
# Lot « La réception du .rrlog de l'agent » (v1.0089) -- le bloc « Serveur DCS »
# de l'écran Archives : le jeton de l'agent et les derniers fichiers reçus.
# Routes réservées à l'administrateur (403 avant toute lecture en base). Le jeton
# en clair n'est rendu qu'à la réponse de l'émission ; le journal ne le porte
# jamais, ni son empreinte.
# Lot « Plusieurs serveurs DCS » : chaque serveur a son jeton ; les routes d'écriture visent un serveur (`?serveur=`,
# facultatif quand il n'y en a qu'un).
# ---------------------------------------------------------------------------

AGENT_RECUS_PAGE = 20
NOM_SERVEUR_MAX = 40


async def _serveur_vise(db: AsyncSession, serveur: int | None) -> AgentServeur | None:
    """Lot « Plusieurs serveurs DCS » : le serveur qu'une écriture vise. `serveur` donné : celui-là, 404 s'il manque ou est
    retiré. Absent : le seul serveur non retiré, `None` s'il n'y en a aucun, 422 s'il y en a plusieurs."""
    vivants = await agent_mod.serveurs(db)
    if serveur is not None:
        trouve = next((s for s in vivants if s.id == serveur), None)
        if trouve is None:
            raise HTTPException(status_code=404, detail="Serveur inconnu.")
        return trouve
    if len(vivants) > 1:
        raise HTTPException(status_code=422, detail="Serveur à préciser.")
    return vivants[0] if vivants else None


async def _creer_serveur(
    db: AsyncSession, nom: str, user: dict, maintenant: datetime, fournit_calque: bool
) -> AgentServeur:
    """Ajoute un serveur et lui donne son identifiant (`flush`). Sans commit ; sous `verrouiller_emission`."""
    serveur = AgentServeur(nom=nom, cree_le=maintenant, cree_par=str(user["id"]), fournit_calque=fournit_calque)
    db.add(serveur)
    await db.flush()
    return serveur


def _poser_le_jeton(
    db: AsyncSession, serveur_id: int, user: dict, maintenant: datetime, mode_impose: str | None = None
) -> str:
    """Ajoute un jeton actif à ce serveur et rend le clair. Sans commit."""
    clair, empreinte = agent_mod.nouveau_jeton()
    db.add(AgentJeton(
        serveur_id=serveur_id, empreinte=empreinte, emis_le=maintenant, emis_par=str(user["id"]), mode_impose=mode_impose,
    ))
    return clair


async def _revoquer_du_serveur(db: AsyncSession, serveur_id: int, maintenant: datetime) -> None:
    """Révoque le jeton actif de ce serveur seul, et efface son état et ses listes de missions. Sans commit."""
    await db.execute(
        update(AgentJeton)
        .where(AgentJeton.serveur_id == serveur_id, AgentJeton.revoque_le.is_(None))
        .values(revoque_le=maintenant)
    )
    await agent_etat.effacer(db)   # lot « L'état du serveur DCS » : l'état des jetons révoqués
    await agent_missions.effacer_des_revoques(db)   # lot « Piloter les missions : le socle » : après l'état, comme partout


def _fiche_serveur(serveur: AgentServeur | None) -> dict | None:
    return {"id": serveur.id, "nom": serveur.nom} if serveur is not None else None


async def _agent_jeton(db: AsyncSession, actif: AgentJeton | None) -> dict | None:
    """La clé `jeton` de `GET /agent` : `null` sans jeton actif ; sinon qui l'a émis, quand, et son dernier envoi."""
    if actif is None:
        return None
    nom = actif.emis_par
    try:
        profil = await db.get(Profile, int(actif.emis_par))
    except ValueError:
        profil = None
    if profil is not None:
        nom = profil.global_name or profil.username
    return {
        "emis_le": actif.emis_le.astimezone(timezone.utc).isoformat(),
        "emis_par": {"id": actif.emis_par, "nom": nom},
        "dernier_envoi_le": (
            actif.dernier_envoi_le.astimezone(timezone.utc).isoformat()
            if actif.dernier_envoi_le is not None
            else None
        ),
    }


def _ordres_missions(actif: AgentJeton | None) -> list[str]:
    """Lot « Piloter les missions : le socle » : les types d'ordre de mission que ce jeton annonce. Lot « La pause
    automatique » : `pause-auto` aussi."""
    return [t for t in agent_ordres.TYPES_BREFS if agent_ordres.annonce(actif, t)]


@router.get("/agent")
async def get_agent(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """L'état du jeton de l'agent et les 20 derniers fichiers reçus (le plus récent
    d'abord). Administrateur seul.

    Lot « /dcs et « Piloter l'agent » » (`rr-v1.3.0+61`) : un non-administrateur qui a le droit « Piloter l'agent »
    (`agent.pilot`) reçoit la seule clé `ordres` (l'écran se réduit au bloc Ordres) ; sans ce droit, 403.

    Lot « L'état du serveur DCS » (`rr-v2.0.1+1`) : la clé `etat` (`agent_etat.vue`), pour l'un comme pour l'autre.

    Lot « Plusieurs serveurs DCS » : la clé `serveurs`, un élément par serveur non retiré (l'administrateur : son jeton,
    sa version, son écoute, le calque ; `agent.pilot` : ni `jeton` ni `maj`). Chaque reçu et chaque ordre porte son
    `serveur`, retiré compris.

    Lot « Plusieurs serveurs DCS : l'écran » : `serveurs` est la seule source du jeton, de la mise à jour et de l'écoute ;
    `ordres` ne porte que la liste.

    Lot « Le diagnostic de l'agent » : la clé `rapports` (`agent_rapport.vue`, sans le contenu), pour l'un comme pour l'autre ;
    chaque élément de `serveurs` porte `diagnostic` (son jeton actif annonce cet ordre).

    Lot « Piloter les missions : le socle » : chaque élément de `serveurs` porte aussi `pilotage_serveur` et `ordres_missions`
    (les types de mission que son jeton actif annonce), pour l'un comme pour l'autre ; chaque instance de `etat` porte
    `cle`, `depuis`, `pilotable`, `missions` et `ordre` (`agent_missions.completer_l_etat`).

    Lot « rr-v2.0.1+47 » : ouverte aussi à qui change les missions (`peut_gerer_missions`). Tous reçoivent `peut_piloter` et
    `peut_gerer_missions` ; qui ne pilote pas reçoit `etat`, `serveurs` et les seuls ordres de dépôt et de suppression,
    sans `rapports`."""
    admin = is_admin(user)
    pilote = await peut_piloter_agent(db, user)
    gere = await peut_gerer_missions(db, user)
    if not pilote and not gere:
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    droits = {"peut_piloter": pilote, "peut_gerer_missions": gere}
    tous, du_jeton = await agent_mod.annuaire(db)
    vivants = [s for s in tous if s.retire_le is None]
    actifs = {j.serveur_id: j for j in await agent_mod._jetons_actifs(db)}
    maintenant = agent_ordres._maintenant()
    # Lot « Piloter les missions : le socle » : l'état, complété des listes de missions et des ordres actifs.
    etat = await agent_missions.completer_l_etat(
        db, await agent_etat.vue(db, agent_ordres._maintenant()), actifs, maintenant
    )
    if not admin:
        vue = {
            **droits,
            "ordres": await agent_ordres.vue_centre(
                db, maintenant, tous, types=None if pilote else agent_ordres.TYPES_GERER
            ),
            "etat": etat,
            "serveurs": [
                {
                    "id": s.id, "nom": s.nom, "jeton_actif": s.id in actifs,
                    **agent_ordres.ecoute(actifs.get(s.id), maintenant),
                    "diagnostic": agent_ordres.annonce(actifs.get(s.id), "diagnostic"),
                    "pilotage_serveur": actifs[s.id].pilotage_serveur if s.id in actifs else None,
                    "ordres_missions": _ordres_missions(actifs.get(s.id)),
                }
                for s in vivants
            ],
        }
        if pilote:
            vue["rapports"] = await agent_rapport.vue(db, vivants)
        return vue
    serveurs = []
    for s in vivants:
        actif = actifs.get(s.id)
        serveurs.append({
            "id": s.id,
            "nom": s.nom,
            "jeton": await _agent_jeton(db, actif),
            "maj": await _agent_maj(db, s.id, actif),
            "pilotage_serveur": actif.pilotage_serveur if actif is not None else None,
            **agent_ordres.ecoute(actif, maintenant),
            "fournit_calque": s.fournit_calque,
            "diagnostic": agent_ordres.annonce(actif, "diagnostic"),
            "ordres_missions": _ordres_missions(actif),
        })
    recus = (
        await db.execute(
            select(AgentRrlog).order_by(AgentRrlog.recu_le.desc(), AgentRrlog.id.desc()).limit(AGENT_RECUS_PAGE)
        )
    ).scalars().all()
    # Lot « Le moteur du Débrief lit le journal du serveur DCS » (R8, addendum 1 A6) : la session
    # d'un reçu lu, seulement si elle existe encore (`null` sinon : l'écran dit « Lu » sans lien).
    ids_sessions = [r.session_id for r in recus if r.session_id is not None]
    existantes = set()
    if ids_sessions:
        existantes = set(
            (await db.execute(select(DebriefSession.id).where(DebriefSession.id.in_(ids_sessions)))).scalars().all()
        )
    return {
        **droits,
        # Lot « Le calque Battleground » : `null` quand le réglage est éteint ; sinon ce que dit la ligne unique du
        # dernier calque reçu (`recu_le` à `null` sans ligne).
        "battleground": await _agent_battleground(db),
        # Lot « Les ordres à l'agent » (rr-v1.3.0+60) : les 20 derniers ordres.
        "ordres": await agent_ordres.vue_centre(db, maintenant, tous),
        # Lot « L'état du serveur DCS » : le dernier état reçu des instances.
        "etat": etat,
        # Lot « Le diagnostic de l'agent » : les rapports reçus, sans leur contenu.
        "rapports": await agent_rapport.vue(db, vivants),
        "recus": [
            {
                "recu_le": r.recu_le.astimezone(timezone.utc).isoformat(),
                "fichier": r.fichier,
                "mission": r.mission,
                "theatre": r.theatre,
                "date_mission": r.date_mission,
                "taille": r.taille,
                "etat": r.etat,
                "session_id": str(r.session_id) if r.session_id in existantes else None,
                "raison": r.raison,
                "serveur": _fiche_serveur(du_jeton.get(r.jeton_id)),
            }
            for r in recus
        ],
        "serveurs": serveurs,
    }


async def _agent_battleground(db: AsyncSession) -> dict | None:
    """La clé `battleground` de `GET /agent` : `null` si `BATTLEGROUND_LAYER_ENABLED` est éteint ;
    `{"recu_le": null}` sans calque reçu ; sinon `{"recu_le", "objets", "ignores"}` du dernier calque reçu."""
    if not settings.BATTLEGROUND_LAYER_ENABLED:
        return None
    ligne = (await db.execute(select(AgentCalque).where(AgentCalque.id == 1))).scalars().first()
    if ligne is None:
        return {"recu_le": None}
    return {
        "recu_le": ligne.recu_le.astimezone(timezone.utc).isoformat(),
        "objets": ligne.objets,
        "ignores": ligne.ignores,
    }


@router.post("/agent/jeton", status_code=201)
async def post_agent_jeton(
    serveur: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Émet le jeton de l'agent d'un serveur et révoque l'actif de ce serveur, dans la même transaction ; le neuf reprend
    son `mode_impose`, rien d'autre. Sans aucun serveur, « Serveur DCS » est créé. La seule réponse qui porte le jeton en
    clair (avec `POST /agent/serveurs`). Administrateur seul."""
    _admin_seul(user)
    maintenant = datetime.now(timezone.utc)
    # Addendum 2 (A5) : un seul jeton actif, même en concurrence -- le verrou de transaction se prend avant
    # de lire le serveur, de révoquer l'actif et d'insérer le neuf.
    await agent_mod.verrouiller_emission(db)
    cible = await _serveur_vise(db, serveur)
    if cible is None:
        cible = await _creer_serveur(db, agent_mod.NOM_SERVEUR_DEFAUT, user, maintenant, fournit_calque=True)
    ancien = await agent_mod.jeton_actif(db, cible.id)
    mode = ancien.mode_impose if ancien is not None else None
    await _revoquer_du_serveur(db, cible.id, maintenant)
    refuses = await agent_ordres.refuser_les_missions_posees(db, cible.id, "jeton remplacé", agent_ordres._maintenant())
    clair = _poser_le_jeton(db, cible.id, user, maintenant, mode)
    journal.consigner(db, user, "agent.jeton.emis", objet=await agent_mod.objet_du_geste(db, cible), toujours=True)
    await db.commit()
    if refuses:
        agent_ordres.signaler_rendu()     # après le commit, comme un résultat rendu
    await agent_missions.effacer_les_fichiers(db)    # lot « rr-v2.0.1+47 »
    return {"jeton": clair, "emis_le": maintenant.isoformat()}


class OrdreAgentPayload(BaseModel):
    """Corps de `POST /command/agent/ordres`. Lot « Piloter les missions : le socle » : les clés des ordres de mission sont
    facultatives et sans type ici (`app.agent_missions` les vérifie, avec ses refus) ; les autres ordres les ignorent."""

    type: str
    instance: Any = None
    mission: Any = None
    attendue: Any = None
    attendue_depuis: Any = None
    preavis_s: Any = None
    annule: Any = None
    langue: Any = None
    regle: Any = None      # lot « La pause automatique »
    joueurs_vus: Any = None      # lot « rr-v2.0.1+48 »


@router.post("/agent/ordres", status_code=201)
async def post_agent_ordre(
    payload: OrdreAgentPayload,
    serveur: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « Les ordres à l'agent » (rr-v1.3.0+60) -- pose un ordre à l'agent d'un serveur (`rrlog`, `agent-maj`,
    `agent-version` ou `diagnostic`) : 422 pour un autre type, 409 sans jeton actif, ou pour `diagnostic` quand le jeton actif
    ne l'annonce pas. Aucun blocage des doublons. L'ordre se consigne au journal, la file
    se purge au-delà de ses 200 plus récents, puis, la transaction close, les attentes de l'agent se réveillent. Rend la clé
    `ordres` à jour. Administrateur, ou un rôle qui a le droit « Piloter l'agent » (`rr-v1.3.0+61`) ; 403 sinon.

    Lot « Piloter les missions : le socle » : les cinq ordres de mission qui agissent se vérifient sous le même verrou
    (`agent_missions.preparer`), un seul actif par instance ; ce qui s'écrit vient de l'App. `mission-annuler` vise l'ordre
    `annule` : encore `pose`, l'App l'annule seule, sans rien poser (`agent_missions.annuler`).

    Lot « La pause automatique » : `pause-auto` (`agent_missions.preparer_la_regle`) ne s'ajoute pas à un choix encore en
    attente, il le remplace.

    Lot « rr-v2.0.1+47 » : `mission-supprimer` (`agent_missions.preparer_la_suppression`) demande le droit de changer les
    missions, non « Piloter l'agent » ; `mission-deposer` ne se pose pas ici, mais avec son fichier
    (`POST /command/agent/missions`).

    Lot « rr-v2.0.1+48 » : `machine-arreter` (`agent_machine.preparer`) et `machine-annuler` (`agent_machine.annuler`)
    demandent le même droit que changer les missions. Tant qu'un arrêt court, les autres ordres de ce serveur se
    refusent."""
    supprime = payload.type == agent_ordres.TYPE_SUPPRIMER
    machine = payload.type in agent_ordres.TYPES_MACHINE      # lot « rr-v2.0.1+48 »
    droit = peut_gerer_missions if supprime or machine else peut_piloter_agent
    if not await droit(db, user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    if payload.type not in agent_ordres.TYPES or payload.type == agent_ordres.TYPE_DEPOSER:
        raise HTTPException(status_code=422, detail="Ordre inconnu.")
    # Lu avant le verrou : la réponse de qui ne pilote pas se réduit aux types que ce droit lui montre.
    types = None if not (supprime or machine) or await peut_piloter_agent(db, user) else agent_ordres.TYPES_GERER
    # Lot « Plusieurs serveurs DCS » : sous le verrou des gestes sur les serveurs, aucun ordre ne naît sur un serveur
    # qu'on retire.
    await agent_mod.verrouiller_emission(db)
    agit = payload.type in agent_ordres.TYPES_AGIR
    if agit:       # lot « Piloter les missions » : le corps se refuse avant toute lecture
        preavis_s = agent_missions.lire_le_preavis(payload.type, payload.preavis_s)
        attendue_depuis = agent_missions.lire_la_date(payload.attendue_depuis)
    regle_pause = payload.type == agent_ordres.TYPE_PAUSE_AUTO
    if regle_pause:       # lot « La pause automatique » : de même
        regle = agent_missions.lire_la_regle(payload.regle)
    arrete = payload.type == agent_ordres.TYPE_ARRETER_MACHINE
    if arrete:       # lot « rr-v2.0.1+48 » : de même
        preavis_s = agent_machine.lire_le_preavis(payload.preavis_s)
        joueurs_vus = agent_machine.lire_les_joueurs_vus(payload.joueurs_vus)
    cible = await _serveur_vise(db, serveur)
    jeton = await agent_mod.jeton_actif(db, cible.id) if cible is not None else None
    mission: dict = {}
    precisions: tuple = ()      # lot « rr-v2.0.1+48 » : ce que l'objet du journal ajoute au type
    if payload.type == agent_ordres.TYPE_ANNULER_MACHINE:       # lot « rr-v2.0.1+48 »
        _, mission = await agent_machine.annuler(
            db, cible.id if cible is not None else None, jeton, payload.annule, agent_ordres._maintenant()
        )
        if mission is None:      # annulé par l'App seule : rien à poser
            await _consigner_l_ordre(db, user, cible, payload.type)
            await db.commit()
            agent_ordres.signaler_rendu()
            return await _ordres_du_centre(db, types)
    elif payload.type == agent_ordres.TYPE_ANNULER:
        vise, mission = await agent_missions.annuler(
            db, cible.id if cible is not None else None, jeton, payload.annule, agent_ordres._maintenant()
        )
        if mission is None:      # annulé par l'App seule : rien à poser
            await _consigner_l_ordre(db, user, cible, payload.type, vise.instance_nom)
            await db.commit()
            agent_ordres.signaler_rendu()     # après le commit, comme un résultat rendu
            return await _ordres_du_centre(db)
    else:
        if jeton is None:
            raise HTTPException(status_code=409, detail="Aucun jeton actif.")
        # Lot « Le diagnostic de l'agent » : cet ordre dépend de ce que l'agent annonce.
        if payload.type == "diagnostic" and not agent_ordres.annonce(jeton, "diagnostic"):
            raise HTTPException(status_code=409, detail="L'agent de ce serveur ne sait pas envoyer de diagnostic.")
        # Lot « rr-v2.0.1+48 » : les ordres d'entretien attendent la fin d'un arrêt ; les ordres de mission et
        # `pause-auto` le vérifient avec leur instance.
        if not (agit or supprime or regle_pause or arrete):
            await agent_machine.refuser_si_arret(db, cible.id, agent_ordres._maintenant())
        if arrete:
            mission = await agent_machine.preparer(
                db, jeton, preavis_s=preavis_s, joueurs_vus=joueurs_vus, demandee=payload.langue,
                maintenant=agent_ordres._maintenant(),
            )
            precisions = agent_machine.precisions_du_journal(preavis_s, joueurs_vus)
        if agit:
            mission = await agent_missions.preparer(
                db, jeton, payload.type, instance=payload.instance, mission=payload.mission, attendue=payload.attendue,
                attendue_depuis=attendue_depuis, preavis_s=preavis_s, demandee=payload.langue,
                maintenant=agent_ordres._maintenant(),
            )
        if supprime:
            mission = await agent_missions.preparer_la_suppression(
                db, jeton, instance=payload.instance, mission=payload.mission, maintenant=agent_ordres._maintenant()
            )
        if regle_pause:
            mission = await agent_missions.preparer_la_regle(
                db, jeton, instance=payload.instance, regle=regle, maintenant=agent_ordres._maintenant()
            )
            await agent_ordres.remplacer_la_regle_posee(
                db, cible.id, mission["instance"], agent_ordres._maintenant()
            )
    await agent_ordres.poser(
        db, payload.type, serveur_id=cible.id, par_id=str(user["id"]), par_nom=await _nom_de_l_auteur(db, user),
        source="centre", **mission
    )
    await _consigner_l_ordre(
        db, user, cible, payload.type, mission.get("instance_nom"), mission.get("mission_nom"), mission.get("regle"),
        *precisions,
    )
    await db.commit()
    agent_ordres.signaler()
    return await _ordres_du_centre(db, types)


async def _nom_de_l_auteur(db: AsyncSession, user: dict) -> str:
    """Le nom que garde un ordre posé au Centre : celui du profil, sinon l'identifiant du compte."""
    try:
        profil = await db.get(Profile, int(user["id"]))
    except ValueError:
        profil = None
    return str(user["id"]) if profil is None else profil.global_name or profil.username


async def _consigner_l_ordre(
    db: AsyncSession, user: dict, cible: AgentServeur, type_: str, *precisions: str | None
) -> None:
    """`agent.ordre.pose`, avec l'objet d'`agent_missions.objet_de_l_ordre` (le même que depuis Discord)."""
    objet = await agent_missions.objet_de_l_ordre(db, cible, type_, *precisions)
    journal.consigner(db, user, "agent.ordre.pose", objet=objet, toujours=True)


async def _ordres_du_centre(db: AsyncSession, types: tuple | None = None) -> dict:
    """La réponse de la pose d'un ordre : la clé `ordres` à jour (`types`, lot « rr-v2.0.1+47 » : les seuls types que lit
    qui ne pilote pas)."""
    tous, _ = await agent_mod.annuaire(db)
    return {"ordres": await agent_ordres.vue_centre(db, agent_ordres._maintenant(), tous, types=types)}


@router.get("/agent/missions")
async def get_agent_missions(
    serveur: Optional[int] = Query(None),
    instance: Optional[str] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « Piloter les missions : le socle » -- la liste des missions d'une instance, hors de `GET /agent` (relu toutes les
    10 s) : `change_le` y dit quand la relire. 403 sans le droit « Piloter l'agent » ni celui de changer les missions (lot
    « rr-v2.0.1+47 ») ; 404 « Liste inconnue. » sans liste, sans jeton actif, ou quand le serveur ne se pilote pas."""
    if not (await peut_piloter_agent(db, user) or await peut_gerer_missions(db, user)):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    cible = await _serveur_vise(db, serveur)
    jeton = await agent_mod.jeton_actif(db, cible.id) if cible is not None else None
    liste = None
    # Une clé hors de la règle (un `NUL`, que la base refuse) est inconnue, sans requête.
    if jeton is not None and jeton.pilotage_serveur is True and agent_etat.cle_valide(instance):
        liste = await agent_missions.lire(db, jeton.id, instance)
    if liste is None:
        raise HTTPException(status_code=404, detail="Liste inconnue.")
    return JSONResponse(
        {
            "instance": liste.instance,
            "change_le": liste.change_le.astimezone(timezone.utc).isoformat(),
            "en_cours": liste.en_cours,
            "tronquee": liste.tronquee,
            "missions": liste.missions,
        },
        headers={"Cache-Control": "private, no-store"},
    )


# --- Le dépôt d'une mission sur le serveur DCS -------------------------------------------------------------------------------
# Lot « rr-v2.0.1+47 » : le corps de la requête est le `.miz`, que la Ready Room garde le temps que l'agent le prenne.


async def _refus_du_depot(
    db: AsyncSession, serveur: int | None, instance: str | None, nom: str, remplacer: str | None
) -> tuple[AgentServeur, dict]:
    """Tous les refus d'un dépôt autres que le droit et le nom : le serveur visé et les colonnes de l'ordre à poser."""
    cible = await _serveur_vise(db, serveur)
    jeton = await agent_mod.jeton_actif(db, cible.id) if cible is not None else None
    mission = await agent_missions.preparer_le_depot(
        db, jeton, instance=instance, nom=nom, remplacer=remplacer, maintenant=agent_ordres._maintenant()
    )
    return cible, mission


async def _relire_l_auteur(db: AsyncSession, user: dict) -> dict:
    """Après un envoi qui a pu durer : les rôles du profil se relisent, puis l'accès à l'application (`401`), au Centre et
    le droit de changer les missions (`403`)."""
    profil = await db.get(Profile, int(user["id"]), populate_existing=True)
    relu = {**user, "roles": list((profil and profil.roles_snapshot) or []),
            "archive": profil is None or profil.archived_at is not None}
    if not await has_app_access(db, relu):
        raise HTTPException(status_code=401, detail="Accès retiré")
    if not (await has_command_access(db, relu) and await peut_gerer_missions(db, relu)):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    return relu


def _poser_le_fichier(temporaire: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporaire.replace(destination)


# Lot « rr-v2.0.1+47 » : le nom du fichier déposé est dans la requête de `POST /command/agent/missions` ; la ligne d'accès
# d'uvicorn (`uvicorn.access`, chemin en 3e argument) le porterait. Il y est masqué avant tout écrivain.
_NOM_EN_REQUETE = re.compile(r"([?&]nom=)[^&]*")


class _MasqueNomDeMission(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) \
                and "/api/command/agent/missions?" in args[2]:
            record.args = args[:2] + (_NOM_EN_REQUETE.sub(r"\1***", args[2]),) + args[3:]
        return True


logging.getLogger("uvicorn.access").addFilter(_MasqueNomDeMission())


@router.post("/agent/missions", status_code=201)
async def post_agent_mission(
    request: Request,
    serveur: Optional[int] = Query(None),
    instance: Optional[str] = Query(None),
    nom: Optional[str] = Query(None),
    remplacer: Optional[str] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Dépose un `.miz` (le corps) et pose l'ordre `mission-deposer` ; `201`, la réponse de la pose d'un ordre.

    Dans cet ordre : le droit (`403`) ; le nom (`422`) ; les refus de la pose (`409`, `404`), avant de lire le corps ; la
    session rendue ; la réception par morceaux dans un temporaire (100 Mio au plus, `413`) ; le contrôle de l'archive
    (`422`) ; puis, sous `verrouiller_emission`, le droit et les refus relus, l'ordre, son fichier, le journal et le
    commit. Un échec à n'importe quel pas ne laisse ni fichier ni ordre."""
    if not await peut_gerer_missions(db, user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    if nom is None or not agent_missions.nom_de_fichier_admis(nom):
        raise HTTPException(status_code=422, detail="Nom de fichier refusé.")
    await _refus_du_depot(db, serveur, instance, nom, remplacer)
    await agent_missions.effacer_les_fichiers(db)
    # Aucune connexion à la base n'est tenue pendant la réception.
    await db.close()
    temporaire, taille, sha256 = await _recevoir_mission(request)
    pose = None
    try:
        await asyncio.to_thread(_controler_miz, temporaire)
        await agent_mod.verrouiller_emission(db)
        relu = await _relire_l_auteur(db, user)
        types = None if await peut_piloter_agent(db, relu) else agent_ordres.TYPES_GERER
        cible, mission = await _refus_du_depot(db, serveur, instance, nom, remplacer)
        ordre = await agent_ordres.poser(
            db, agent_ordres.TYPE_DEPOSER, serveur_id=cible.id, par_id=str(user["id"]),
            par_nom=await _nom_de_l_auteur(db, user), source="centre", octets=taille, sha256=sha256, **mission
        )
        pose = agent_missions.chemin_du_fichier(ordre.id)
        await asyncio.to_thread(_poser_le_fichier, temporaire, pose)
        await _consigner_l_ordre(db, user, cible, ordre.type, mission["instance_nom"], mission["mission_nom"], sha256)
        await db.commit()
    except BaseException:
        temporaire.unlink(missing_ok=True)
        if pose is not None:
            pose.unlink(missing_ok=True)
        raise
    agent_ordres.signaler()
    return await _ordres_du_centre(db, types)


@router.get("/agent/rapports/{id}")
async def get_agent_rapport(
    id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « Le diagnostic de l'agent » -- le texte d'un rapport de diagnostic, en pièce jointe `text/plain` : l'écran le lit
    et « Télécharger » le garde. 403 sans le droit « Piloter l'agent » (l'administrateur l'a) ; 404 inconnu, ou d'un serveur
    retiré."""
    if not await peut_piloter_agent(db, user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    # Un identifiant hors forme (un `NUL`, que la base refuse) est inconnu, sans requête.
    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", id):
        raise HTTPException(status_code=404, detail="Rapport inconnu.")
    rapport = (await db.execute(select(AgentRapport).where(AgentRapport.id == id))).scalars().first()
    if rapport is None or rapport.serveur_id not in {s.id for s in await agent_mod.serveurs(db)}:
        raise HTTPException(status_code=404, detail="Rapport inconnu.")
    recu = rapport.recu_le.astimezone(timezone.utc)
    return Response(
        content=rapport.contenu,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="diagnostic-agent-{recu:%Y%m%d-%H%M}.txt"',
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/agent/jeton", status_code=204)
async def delete_agent_jeton(
    serveur: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Révoque le jeton actif de l'agent d'un serveur, qui reste ; 409 s'il n'y en a pas. Administrateur seul."""
    _admin_seul(user)
    cible = await _serveur_vise(db, serveur)
    if cible is None or await agent_mod.jeton_actif(db, cible.id) is None:
        raise HTTPException(status_code=409, detail="Aucun jeton actif.")
    await _revoquer_du_serveur(db, cible.id, datetime.now(timezone.utc))
    refuses = await agent_ordres.refuser_les_missions_posees(db, cible.id, "jeton révoqué", agent_ordres._maintenant())
    journal.consigner(db, user, "agent.jeton.revoque", objet=await agent_mod.objet_du_geste(db, cible), toujours=True)
    await db.commit()
    if refuses:
        agent_ordres.signaler_rendu()     # après le commit, comme un résultat rendu
    await agent_missions.effacer_les_fichiers(db)    # lot « rr-v2.0.1+47 »
    return Response(status_code=204)


# ---------------------------------------------------------------------------
# Lot « La Ready Room pilote la mise à jour de l'agent du serveur DCS » (rr-v1.3.0+12) -- la partie « Version de
# l'agent » du bloc « Serveur DCS » : ce que l'agent annonce à `GET /api/agent/version`, la version que la Ready Room
# désigne (une par serveur, lot « Plusieurs serveurs DCS », parmi les releases officielles lues sur GitHub), le mode qu'elle impose au
# serveur et la demande « Mettre à jour maintenant ». Quatre routes, administrateur seul (403 avant toute lecture) ;
# chacune consigne son geste au journal, avant le `commit`. L'annonce, le mode et la demande vivent sur le jeton.
# ---------------------------------------------------------------------------


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat() if dt is not None else None


async def _agent_maj(db: AsyncSession, serveur_id: int | None, jeton: AgentJeton | None) -> dict:
    """L'objet `maj` d'un serveur (`GET /agent` et la réponse des trois routes d'écriture) : `serveur` (l'annonce de son
    jeton actif, `null` sans jeton actif ou sans annonce), `designee` (sa ligne désignée, `null` sans ligne), `mode_impose`
    (`prevenir` quand aucun mode n'a été choisi ; `null` sans jeton actif) et `maintenant` (`null` sans jeton actif).
    Lot « La version de l'agent, instance par instance » : `situation`, `delai`, `instances` et `instances_vu_le`
    (`agent_versions.lire`)."""
    ligne = await agent_mod.version_designee(db, serveur_id)
    designee = None
    if ligne is not None:
        nom = ligne.designee_par
        try:
            profil = await db.get(Profile, int(ligne.designee_par))
        except ValueError:
            profil = None
        if profil is not None:
            nom = profil.global_name or profil.username
        designee = {
            "version": ligne.version,
            "sha256": ligne.sha256,
            "designee_le": _iso_utc(ligne.designee_le),
            "designee_par": {"id": ligne.designee_par, "nom": nom},
        }
    serveur = None
    if jeton is not None and jeton.annonce_le is not None:
        serveur = {
            "version": jeton.annonce_version,
            "mode": jeton.annonce_mode,
            "pilotage": jeton.annonce_pilotage,
            "etat": jeton.annonce_etat,
            "detail": jeton.annonce_detail,
            "vu_le": _iso_utc(jeton.annonce_le),
        }
    lue = await agent_versions.lire(db, jeton, ligne, agent_ordres._maintenant())
    return {
        "serveur": serveur,
        "designee": designee,
        "mode_impose": (jeton.mode_impose or "prevenir") if jeton is not None else None,
        "maintenant": _iso_utc(jeton.maintenant_le) if jeton is not None else None,
        **{cle: lue[cle] for cle in ("situation", "delai", "instances", "instances_vu_le")},
    }


async def _demander_la_maj(
    db: AsyncSession, user: dict, cible: AgentServeur, jeton: AgentJeton, version: str
) -> None:
    """Lot « La version de l'agent, instance par instance » : « mettre à jour maintenant ». La demande prend l'heure du
    geste (une nouvelle demande la renouvelle) ; un ordre `agent-maj` se pose au nom de l'auteur, sauf si un autre attend
    encore l'agent ou si l'agent n'a jamais appelé le canal. Le journal garde la seule demande. Sous
    `verrouiller_emission` ; sans commit : l'appelant le fait, puis `agent_ordres.signaler()`. Lot « rr-v2.0.1+48 » :
    `409` pendant un arrêt de la machine, avant toute écriture."""
    maintenant = agent_ordres._maintenant()
    await agent_machine.refuser_si_arret(db, cible.id, maintenant)
    jeton.maintenant_le = maintenant
    if jeton.ordres_appel_le is not None and "pose" not in await agent_versions.ordres_de_maj(db, cible.id, maintenant):
        await agent_ordres.poser(
            db, "agent-maj", serveur_id=cible.id, par_id=str(user["id"]), par_nom=await _nom_de_l_auteur(db, user),
            source="centre",
        )
    journal.consigner(
        db, user, "agent.maj.demandee", objet=await agent_mod.objet_du_geste(db, cible, version), toujours=True
    )


@router.get("/agent/releases")
async def get_agent_releases(user: dict = Depends(get_current_user)):
    """Les releases officielles de l'agent, lues sur GitHub (`agent.lister_releases`), telles quelles :
    `{disponible, releases: [{version, publiee_le, sha256}]}`. Administrateur seul."""
    _admin_seul(user)
    return await agent_mod.lister_releases()


@router.put("/agent/version")
async def put_agent_version(
    payload: Any = Body(None),
    serveur: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Désigne la version de l'agent d'un serveur, ou la retire (`null`). Administrateur seul : le 403 vient avant toute lecture
    du corps, qui se lit ensuite -- `{"version": <texte ou null>}`, la clé requise (422 sinon), et `maintenant`, un booléen
    facultatif (422 pour un autre type) : vrai, la mise à jour se demande dans la même transaction quand le serveur se
    laisse piloter et que la version désignée est plus récente que l'annoncée ; sinon elle se désigne seulement. La version doit être
    une release officielle (422 sinon ; 502 si GitHub ne répond pas) et son sha256 est celui de la liste, jamais celui
    du corps. Une version désignée neuve, ou retirée, annule la demande « maintenant » du jeton actif. Rend `maj`."""
    _admin_seul(user)
    if not isinstance(payload, dict) or "version" not in payload or not (
        payload["version"] is None or isinstance(payload["version"], str)
    ):
        raise HTTPException(status_code=422, detail="Corps attendu : {\"version\": texte ou null}.")
    if not isinstance(payload.get("maintenant", False), bool):
        raise HTTPException(status_code=422, detail="Corps attendu : {\"maintenant\": booléen}.")
    version = payload["version"]
    serveur_id = serveur
    release = None
    if version is not None:
        # Le serveur se valide avant l'appel à GitHub ; la connexion est rendue (`rollback`) avant de l'attendre.
        cible = await _serveur_vise(db, serveur)
        serveur_id = cible.id if cible is not None else None
        await db.rollback()
        liste = await agent_mod.lister_releases()
        if not liste["disponible"]:
            raise HTTPException(status_code=502, detail="La liste des releases n'a pas pu être lue sur GitHub.")
        release = next((r for r in liste["releases"] if r["version"] == version), None)
        if release is None:
            raise HTTPException(status_code=422, detail="Cette version n'est pas une release officielle de l'agent.")
    # Le verrou des gestes sur les serveurs, jamais pris pendant l'appel à GitHub ; le serveur se (re)lit sous lui : retiré
    # entre-temps, il ne reçoit rien (404).
    await agent_mod.verrouiller_emission(db)
    cible = await _serveur_vise(db, serveur_id)
    if cible is None and version is not None:
        # Aucun serveur encore (aucun jeton jamais émis) : la désignation a besoin du sien.
        cible = await _creer_serveur(
            db, agent_mod.NOM_SERVEUR_DEFAUT, user, datetime.now(timezone.utc), fournit_calque=True
        )
    serveur_id = cible.id if cible is not None else None
    jeton = await agent_mod.jeton_actif(db, serveur_id) if cible is not None else None
    if version is None:
        ligne = await agent_mod.version_designee(db, serveur_id)
        if ligne is not None:
            await db.delete(ligne)
        if jeton is not None:
            jeton.maintenant_le = None
        journal.consigner(db, user, "agent.version.retiree", objet=await agent_mod.objet_du_geste(db, cible), toujours=True)
        await db.commit()
        return await _agent_maj(db, serveur_id, jeton)

    ligne = await agent_mod.version_designee(db, serveur_id)
    # « Maintenant » retombe quand la ligne manque, quand la version change ou quand son sha256 change.
    change = ligne is None or ligne.version != release["version"] or ligne.sha256 != release["sha256"]
    if ligne is None:
        db.add(AgentVersionDesignee(
            id=serveur_id, version=release["version"], sha256=release["sha256"],
            designee_le=datetime.now(timezone.utc), designee_par=str(user["id"]),
        ))
    else:
        ligne.version = release["version"]
        ligne.sha256 = release["sha256"]
        ligne.designee_le = datetime.now(timezone.utc)
        ligne.designee_par = str(user["id"])
    if change and jeton is not None:
        jeton.maintenant_le = None
    journal.consigner(
        db, user, "agent.version.designee", objet=await agent_mod.objet_du_geste(db, cible, release["version"]), toujours=True
    )
    demande = (
        payload.get("maintenant", False) and jeton is not None and jeton.annonce_pilotage is True
        and agent_versions.triplet(release["version"]) > agent_versions.triplet(jeton.annonce_version)
    )
    if demande:
        await _demander_la_maj(db, user, cible, jeton, release["version"])
    await db.commit()
    if demande:
        agent_ordres.signaler()
    return await _agent_maj(db, serveur_id, jeton)


@router.put("/agent/mode")
async def put_agent_mode(
    payload: Any = Body(None),
    serveur: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Impose un mode au serveur (`prevenir`, Manuel, ou `automatique`). Administrateur
    seul : le 403 vient avant toute lecture du corps, `{"mode": <texte>}`. 409 sans jeton actif, 422 pour un
    corps ou une valeur autre (`null` compris). La case « laisser la Ready Room piloter » ne se contrôle pas ici : sans elle, l'agent
    ignore le mode. Rend `maj`."""
    _admin_seul(user)
    cible = await _serveur_vise(db, serveur)
    jeton = await agent_mod.jeton_actif(db, cible.id) if cible is not None else None
    if jeton is None:
        raise HTTPException(status_code=409, detail="Aucun jeton actif.")
    if not isinstance(payload, dict) or payload.get("mode", "?") not in ("prevenir", "automatique"):
        raise HTTPException(status_code=422, detail="Corps attendu : {\"mode\": \"prevenir\" ou \"automatique\"}.")
    mode = payload["mode"]
    jeton.mode_impose = mode
    journal.consigner(db, user, "agent.mode.impose", objet=await agent_mod.objet_du_geste(db, cible, mode), toujours=True)
    await db.commit()
    return await _agent_maj(db, cible.id, jeton)


@router.post("/agent/maintenant")
async def post_agent_maintenant(
    serveur: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Demande « Mettre à jour maintenant » (`_demander_la_maj`) : un ordre `agent-maj` part à l'agent.
    Administrateur seul. 409 sans jeton actif, sans version désignée, ou quand le serveur n'a pas autorisé le
    pilotage. Une demande répétée renouvelle son heure et se consigne. Rend `maj`."""
    _admin_seul(user)
    await agent_mod.verrouiller_emission(db)
    cible = await _serveur_vise(db, serveur)
    jeton = await agent_mod.jeton_actif(db, cible.id) if cible is not None else None
    if jeton is None:
        raise HTTPException(status_code=409, detail="Aucun jeton actif.")
    ligne = await agent_mod.version_designee(db, cible.id)
    if ligne is None:
        raise HTTPException(status_code=409, detail="Aucune version désignée.")
    if jeton.annonce_pilotage is not True:
        raise HTTPException(status_code=409, detail="Le serveur n'a pas autorisé le pilotage par la Ready Room.")
    await _demander_la_maj(db, user, cible, jeton, ligne.version)
    await db.commit()
    agent_ordres.signaler()
    return await _agent_maj(db, cible.id, jeton)


# ---------------------------------------------------------------------------
# Lot « Plusieurs serveurs DCS » : ajouter, renommer et retirer un serveur, choisir celui qui fournit le calque
# Battleground. Administrateur seul (403 avant toute lecture, du corps comme de la base) ; chaque geste prend le verrou
# des émissions et se consigne au journal, avant le `commit`.
# ---------------------------------------------------------------------------

_DETAIL_NOM = f"Nom du serveur : 1 à {NOM_SERVEUR_MAX} caractères."
_DETAIL_NOM_PRIS = "Un serveur porte déjà ce nom."


async def _nom_du_corps(request: Request) -> str:
    """Le `nom` du corps `{"nom"}`, espaces de bord retirées : 1 à 40 caractères, ni `NUL`, ni saut de ligne, ni
    demi-substitut (422). Lu à la main, après le contrôle d'administrateur."""
    try:
        corps = await request.json()
    except (ValueError, RecursionError):
        corps = None
    nom = corps.get("nom") if isinstance(corps, dict) else None
    nom = nom.strip() if isinstance(nom, str) else ""
    if not 1 <= len(nom) <= NOM_SERVEUR_MAX or nom.splitlines() != [nom] or agent_mod._nettoye(nom) != nom:
        raise HTTPException(status_code=422, detail=_DETAIL_NOM)
    return nom


def _exiger_nom_libre(nom: str, serveurs: list[AgentServeur]) -> None:
    """409 si un de ces serveurs porte ce nom, sans casse. L'index `uq_agent_serveur_nom` tient le reste."""
    if any(s.nom.lower() == nom.lower() for s in serveurs):
        raise HTTPException(status_code=409, detail=_DETAIL_NOM_PRIS)


def _serveur_du_chemin(brut: str, vivants: list[AgentServeur]) -> AgentServeur:
    """Le serveur non retiré que dit le chemin (404 sinon). Le paramètre est lu en texte : le 403 d'un non-administrateur
    passe avant tout contrôle de sa forme."""
    trouve = None
    if re.fullmatch(r"[0-9]{1,18}", brut):
        trouve = next((s for s in vivants if s.id == int(brut)), None)
    if trouve is None:
        raise HTTPException(status_code=404, detail="Serveur inconnu.")
    return trouve


@router.post("/agent/serveurs", status_code=201)
async def post_agent_serveur(
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Crée un serveur et émet son jeton, en une transaction ; corps `{"nom"}`. Le premier serveur fournit le calque
    Battleground. Rend `{id, nom, jeton, emis_le}`."""
    _admin_seul(user)
    nom = await _nom_du_corps(request)
    maintenant = datetime.now(timezone.utc)
    await agent_mod.verrouiller_emission(db)
    vivants = await agent_mod.serveurs(db)
    _exiger_nom_libre(nom, vivants)
    try:
        serveur = await _creer_serveur(db, nom, user, maintenant, fournit_calque=not vivants)
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=_DETAIL_NOM_PRIS) from exc
    clair = _poser_le_jeton(db, serveur.id, user, maintenant)
    journal.consigner(db, user, "agent.serveur.ajoute", objet=nom, toujours=True)
    await db.commit()
    if len(vivants) == 1:       # lot « Plusieurs serveurs DCS : Discord » : de un à deux, `/rr-agent` prend son option
        connexion_secours.lancer_redeclaration_agent()
    return {"id": serveur.id, "nom": nom, "jeton": clair, "emis_le": maintenant.isoformat()}


@router.put("/agent/serveurs/{id}")
async def put_agent_serveur(
    id: str,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Renomme un serveur ; corps `{"nom"}`. 404 inconnu ou retiré. Rend `{id, nom}`."""
    _admin_seul(user)
    nom = await _nom_du_corps(request)
    await agent_mod.verrouiller_emission(db)
    vivants = await agent_mod.serveurs(db)
    serveur = _serveur_du_chemin(id, vivants)
    _exiger_nom_libre(nom, [s for s in vivants if s.id != serveur.id])
    ancien, serveur.nom = serveur.nom, nom
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(status_code=409, detail=_DETAIL_NOM_PRIS) from exc
    journal.consigner(db, user, "agent.serveur.renomme", objet=f"{ancien} → {nom}", toujours=True)
    await db.commit()
    return {"id": serveur.id, "nom": nom}


@router.delete("/agent/serveurs/{id}", status_code=204)
async def delete_agent_serveur(
    id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Retire un serveur (404 inconnu ou déjà retiré) : jeton révoqué, état effacé, ordres encore posés refusés
    (« Serveur retiré. »), rapports de diagnostic effacés, désignation effacée ; s'il fournissait le calque Battleground, son dernier calque s'efface et le
    plus ancien serveur restant le fournit. Ses fichiers reçus et ses ordres gardent son nom, qui redevient libre."""
    _admin_seul(user)
    await agent_mod.verrouiller_emission(db)
    vivants = await agent_mod.serveurs(db)
    serveur = _serveur_du_chemin(id, vivants)
    maintenant = datetime.now(timezone.utc)
    fournissait = serveur.fournit_calque
    serveur.retire_le = maintenant
    serveur.fournit_calque = False
    await db.flush()       # la place du calque se libère avant qu'un autre la prenne (index unique)
    await _revoquer_du_serveur(db, serveur.id, maintenant)
    await agent_ordres.refuser_du_serveur(db, serveur.id, "Serveur retiré.", agent_ordres._maintenant())
    await agent_rapport.effacer_du_serveur(db, serveur.id)    # lot « Le diagnostic de l'agent »
    ligne = await agent_mod.version_designee(db, serveur.id)
    if ligne is not None:
        await db.delete(ligne)
    if fournissait:
        await db.execute(delete(AgentCalque))      # ses dessins ne se servent pas sous un autre serveur
        restants = await agent_mod.serveurs(db)
        if restants:
            restants[0].fournit_calque = True
    journal.consigner(db, user, "agent.serveur.retire", objet=serveur.nom, toujours=True)
    await db.commit()
    agent_ordres.signaler_rendu()   # le suivi d'un ordre posé depuis Discord relit l'ordre, après le commit
    await agent_missions.effacer_les_fichiers(db)    # lot « rr-v2.0.1+47 »
    if len(vivants) == 2:       # lot « Plusieurs serveurs DCS : Discord » : de deux à un, `/rr-agent` perd son option
        connexion_secours.lancer_redeclaration_agent()
    return Response(status_code=204)


@router.put("/agent/calque")
async def put_agent_calque(
    serveur: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Ce serveur fournit le calque Battleground, à la place de celui qui le fournissait. La source change : le dernier
    calque s'efface, le neuf arrive à l'envoi suivant de l'agent ; redésigner la source n'efface rien. Rend `{id, nom}`."""
    _admin_seul(user)
    await agent_mod.verrouiller_emission(db)
    cible = await _serveur_vise(db, serveur)
    if cible is None:
        raise HTTPException(status_code=404, detail="Serveur inconnu.")
    if not cible.fournit_calque:
        await db.execute(delete(AgentCalque))
    # D'abord l'ancien, puis le neuf (au `commit`) : un seul serveur le fournit à tout instant (index unique).
    await db.execute(
        update(AgentServeur)
        .where(AgentServeur.fournit_calque.is_(True), AgentServeur.id != cible.id)
        .values(fournit_calque=False)
    )
    cible.fournit_calque = True
    journal.consigner(db, user, "agent.calque.source", objet=cible.nom, toujours=True)
    await db.commit()
    return {"id": cible.id, "nom": cible.nom}


# ---------------------------------------------------------------------------
# Lot « Polish du Centre » -- le journal des modifications et le diagnostic
# d'accès. Deux routes de lecture, réservées à l'administrateur (403 sinon).
# ---------------------------------------------------------------------------

JOURNAL_PAGE = 50


@router.get("/journal")
async def get_journal(
    avant: Optional[int] = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Le journal des modifications -- administrateur seul. Les 50 entrées
    d'identifiant inférieur à `avant` (toutes sans `avant`), de la plus récente à
    la plus ancienne ; `suite` est vrai s'il en reste d'autres. `par.nom` est le
    nom brut du profil (l'écran applique `callsign()`) ; les comptes des lignes
    passent par `_callsign`, comme les destinataires des relances."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")

    stmt = select(CommandJournal).order_by(CommandJournal.id.desc()).limit(JOURNAL_PAGE + 1)
    if avant is not None:
        stmt = stmt.where(CommandJournal.id < avant)
    rows = list((await db.execute(stmt)).scalars().all())
    suite = len(rows) > JOURNAL_PAGE
    rows = rows[:JOURNAL_PAGE]

    ids: set[int] = {r.par_id for r in rows}
    for r in rows:
        for ligne in r.lignes:
            if ligne.get("champ") in ("profile_id", "profile_ids"):
                for cle in ("avant", "apres", "ajoutes", "retires"):
                    v = ligne.get(cle)
                    for x in v if isinstance(v, list) else [v]:
                        try:
                            if x is not None:
                                ids.add(int(x))
                        except (TypeError, ValueError):
                            pass
    profils = {}
    if ids:
        profils = {
            p.id: p
            for p in (
                await db.execute(select(Profile).where(Profile.id.in_(ids)))
            ).scalars().all()
        }
    rx = await _build_name_strip_regex(db)
    noms = {str(i): _callsign(p.global_name or p.username, rx) for i, p in profils.items()}

    return {
        "entrees": [
            {
                "id": r.id,
                "fait_le": r.fait_le.isoformat(),
                "par": {
                    "id": str(r.par_id),
                    "nom": (
                        (profils[r.par_id].global_name or profils[r.par_id].username)
                        if r.par_id in profils else str(r.par_id)
                    ),
                },
                "action": r.action,
                "objet": r.objet,
                "lignes": journal.lisibles(r.lignes, noms),
            }
            for r in rows
        ],
        "suite": suite,
    }


@router.get("/members/{profile_id}/acces")
async def get_member_acces(
    profile_id: int,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Le diagnostic d'accès d'un membre -- administrateur seul (403 sinon) ; 404
    si le profil n'existe pas. Ses rôles relevés (`roles_snapshot`) et, pour chacun
    des neuf droits de l'écran Droits, s'il l'a et ce qui le lui ouvre : le
    verdict des vrais résolveurs, rejoué par `app.command.acces.diagnostic` sur un
    état lu en base une fois par appel."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    profil = await db.get(Profile, profile_id)
    if profil is None:
        raise HTTPException(status_code=404, detail="Profil introuvable.")
    roles = sorted(str(r) for r in (profil.roles_snapshot or []))
    etat = await acces.lire_etat(db, profil.id)
    return {
        "profil": {"id": str(profil.id), "nom": profil.global_name or profil.username},
        "roles": roles,
        "droits": acces.diagnostic(profil.id, roles, profil.archived_at is not None, etat),
        # Lot « rr-diag-garde-free-agent » : ce qui garde la fiche d'un Free Agent (`None` sinon).
        "free_agent": await acces.lire_gardes(db, profil, roles),
    }


@router.post("/members/{profile_id}/lien-secours")
async def post_member_lien_secours(
    profile_id: int,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « La connexion de secours » (R325) -- émet un lien de connexion de
    secours pour un membre : administrateur seul (403 avant toute lecture en
    base), 404 si le profil n'existe pas, 409 si le membre n'a pas le droit de
    connexion (archivé, ou ni administrateur ni porteur d'un rôle d'accès sur
    `roles_snapshot`, l'ouverture à tout le serveur éteinte -- un lien ne lui
    ouvrirait rien). Valable 24 heures, une
    seule fois ; en émettre un nouveau annule le précédent. Une ligne au
    journal du Centre ; le lien n'est rendu qu'ici, jamais conservé."""
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")
    profil = await db.get(Profile, profile_id)
    if profil is None:
        raise HTTPException(status_code=404, detail="Profil introuvable.")
    droit = profil.archived_at is None and (
        str(profil.id) in settings.admin_ids_set
        or await has_app_access(db, {"id": profil.id, "roles": profil.roles_snapshot, "archive": False})
    )
    if not droit:
        raise HTTPException(
            status_code=409,
            detail="Ce membre n'a pas le droit de connexion : un lien ne lui ouvrirait rien.",
        )
    url, expire = await connexion_secours.emettre_lien(
        db, profil.id, "admin", int(user["id"])
    )
    journal.consigner(
        db, user, "members.lien_secours",
        objet=profil.global_name or profil.username, toujours=True,
    )
    await db.commit()
    return {"url": url, "expires_at": expire.isoformat()}


# --- Lot « L'accès invité » (v1.0070) : les invités de la démonstration ------
#
# Une personne hors du serveur Discord de l'escadre, autorisée par son
# identifiant Discord, voit la Ready Room en lecture seule (R1 à R9). Cinq
# routes, administrateur seul : 403 avant toute lecture en base, comme
# `put_app_access`. L'invité n'a pas de profil : la table `invitations` est
# sa seule trace, et le journal se signe de l'administrateur (`par_id` est
# une clé étrangère vers `profiles`).

_BIGINT_MAX = 2**63 - 1


class InvitationPayload(BaseModel):
    """Corps de `POST /command/invites`."""

    discord_id: str


def _admin_seul(user: dict) -> None:
    if not is_admin(user):
        raise HTTPException(status_code=403, detail="Réservé à l'administrateur.")


def _jour_utc(dt: datetime) -> str:
    """La date (AAAA-MM-JJ) d'un horodatage, en UTC -- pour le journal."""
    return dt.astimezone(timezone.utc).date().isoformat()


async def _entree_invite(db: AsyncSession, inv: Invitation) -> dict:
    """L'invitation telle que la lit l'écran Droits (`GET /invites`)."""
    par = await db.get(Profile, inv.invite_par)
    return {
        "discord_id": str(inv.discord_id),
        "nom": inv.nom,
        "username": inv.username,
        "invite_par": (par.global_name or par.username) if par is not None else "",
        "jusqua": inv.jusqua.astimezone(timezone.utc).isoformat(),
        "derniere_entree": (
            inv.derniere_entree.astimezone(timezone.utc).isoformat()
            if inv.derniere_entree is not None
            else None
        ),
    }


async def _verifier_compte_discord(db: AsyncSession, brut: str) -> tuple[int, str, str]:
    """Les contrôles communs à `GET /invites/verifier` et à `POST /invites`,
    dans l'ordre : forme de l'identifiant (422), compte déjà connu de la Ready
    Room (409), lecture du compte par le bot (503 / 404). Rend
    `(identifiant, nom, username)`."""
    if not identifiant_discord_valide(brut):
        raise HTTPException(
            status_code=422, detail="Identifiant Discord invalide : 17 à 20 chiffres."
        )
    discord_id = int(brut.strip())
    # Au-delà de 2^63 - 1 (hors d'un BigInteger) aucun profil ne peut le porter.
    if discord_id <= _BIGINT_MAX and await db.get(Profile, discord_id) is not None:
        raise HTTPException(
            status_code=409,
            detail="Ce compte est déjà connu de la Ready Room : c'est un membre, pas un invité.",
        )
    reponse = (
        await _bot_request("GET", f"/users/{discord_id}")
        if settings.bot_token_present
        else None
    )
    if reponse is None or reponse.status_code not in (200, 404):
        raise HTTPException(
            status_code=503, detail="Discord ne répond pas : réessaie dans un instant."
        )
    if reponse.status_code == 404 or discord_id > _BIGINT_MAX:
        raise HTTPException(
            status_code=404, detail="Aucun compte Discord ne porte cet identifiant."
        )
    try:
        compte = reponse.json()
        username = str(compte["username"])
    except (ValueError, KeyError, TypeError):
        raise HTTPException(
            status_code=503, detail="Discord ne répond pas : réessaie dans un instant."
        )
    nom = compte.get("global_name") or username
    return discord_id, nom, username


@router.get("/invites")
async def get_invites(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Les invitations ACTIVES, triées par échéance croissante. Administrateur
    seul."""
    _admin_seul(user)
    maintenant = datetime.now(timezone.utc)
    lignes = (
        await db.execute(
            select(Invitation)
            .where(Invitation.revoque_le.is_(None), Invitation.jusqua > maintenant)
            .order_by(Invitation.jusqua.asc())
        )
    ).scalars().all()
    return {"invites": [await _entree_invite(db, inv) for inv in lignes]}


@router.get("/invites/verifier")
async def verifier_invite(
    discord_id: str = Query(""),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lit le compte Discord avant d'inviter : `{discord_id, nom, username}`.
    Administrateur seul."""
    _admin_seul(user)
    identifiant, nom, username = await _verifier_compte_discord(db, discord_id)
    return {"discord_id": str(identifiant), "nom": nom, "username": username}


@router.post("/invites", status_code=201)
async def post_invite(
    payload: InvitationPayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Invite pour 30 jours. Mêmes contrôles que `verifier`, puis : une
    invitation active existe -> 409 ; une ligne échue ou révoquée se réécrit.
    Administrateur seul."""
    _admin_seul(user)
    identifiant, nom, username = await _verifier_compte_discord(db, payload.discord_id)
    maintenant = datetime.now(timezone.utc)
    inv = await db.get(Invitation, identifiant)
    if invitation_active(inv, maintenant):
        raise HTTPException(
            status_code=409,
            detail="Cette personne est déjà invitée : prolonge son invitation.",
        )
    jusqua = echeance_initiale(maintenant)
    if inv is None:
        inv = Invitation(
            discord_id=identifiant, nom=nom, username=username,
            invite_par=int(user["id"]), cree_le=maintenant, jusqua=jusqua,
        )
        db.add(inv)
    else:
        inv.nom = nom
        inv.username = username
        inv.invite_par = int(user["id"])
        inv.cree_le = maintenant
        inv.jusqua = jusqua
        inv.revoque_le = None
        inv.derniere_entree = None
    journal.consigner(
        db, user, "invites.ajout", objet=nom,
        lignes=[{"champ": "jusqua", "avant": None, "apres": _jour_utc(jusqua)}],
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Cette personne est déjà invitée : prolonge son invitation.",
        )
    return await _entree_invite(db, inv)


async def _invitation_active_ou_404(db: AsyncSession, brut: str) -> Invitation:
    """L'invitation active de ce compte, sinon 404 « introuvable ou échue »."""
    inv = None
    if identifiant_discord_valide(brut) and int(brut.strip()) <= _BIGINT_MAX:
        inv = await db.get(Invitation, int(brut.strip()))
    if not invitation_active(inv, datetime.now(timezone.utc)):
        raise HTTPException(status_code=404, detail="Invitation introuvable ou échue.")
    return inv


@router.post("/invites/{discord_id}/prolonger")
async def prolonger_invite(
    discord_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Prolonge l'invitation de 30 jours (`jusqua` + 30 jours). Administrateur
    seul."""
    _admin_seul(user)
    inv = await _invitation_active_ou_404(db, discord_id)
    avant = inv.jusqua
    inv.jusqua = echeance_prolongee(avant)
    journal.consigner(
        db, user, "invites.prolongation", objet=inv.nom,
        lignes=[{"champ": "jusqua", "avant": _jour_utc(avant), "apres": _jour_utc(inv.jusqua)}],
    )
    await db.commit()
    return await _entree_invite(db, inv)


@router.delete("/invites/{discord_id}", status_code=204)
async def revoquer_invite(
    discord_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Révoque l'invitation : `revoque_le` = maintenant. Administrateur seul."""
    _admin_seul(user)
    inv = await _invitation_active_ou_404(db, discord_id)
    inv.revoque_le = datetime.now(timezone.utc)
    journal.consigner(
        db, user, "invites.revocation", objet=inv.nom, lignes=[], toujours=True
    )
    await db.commit()
    return Response(status_code=204)


# --- Lot « rr-env-epure » (v1.0105) : les réglages en base et les administrateurs nommés ---
# Les routes de la future page « Configuration » du Centre (chantier `rr-centre-reglages`).
# Chacune est réservée à l'administrateur (`_admin_seul`), comme `POST /squadrons`.


class ReglagePayload(BaseModel):
    """Corps de `PUT /command/reglages/{cle}` : toute valeur JSON ; vide ou `null`, le
    réglage reprend son défaut."""

    valeur: Any


async def _element_reglage(db: AsyncSession, definition: reglages.Definition) -> dict:
    """L'élément servi pour un réglage : `rempli` = la ligne existe ; `lisible` d'un
    secret = la clé est valide et le jeton se déchiffre ; la valeur d'un réglage en clair
    est celle en vigueur sur `settings`."""
    ligne = await db.get(Reglage, definition.cle, populate_existing=True)
    cle_ok = reglages.cle_valide(settings.CONFIG_KEY)
    lisible = cle_ok and (
        ligne is None or reglages.dechiffrer(settings.CONFIG_KEY, ligne.valeur) is not None
    )
    return reglages.element(
        definition,
        None if definition.secret else getattr(settings, definition.cle),
        ligne is not None,
        lisible,
        ligne.maj_le if ligne is not None else None,
        ligne.maj_par if ligne is not None else None,
    )


@router.get("/reglages")
async def lire_reglages(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Les quinze réglages en base, dans l'ordre des définitions ; jamais un secret en
    clair. Administrateur seul.

    Lot « L'état chez Discord » : `discord` dit ce que Discord a accepté ou refusé, sans l'appeler."""
    _admin_seul(user)
    return {
        "cle_presente": reglages.cle_valide(settings.CONFIG_KEY),
        "reglages": [await _element_reglage(db, d) for d in reglages.DEFINITIONS],
        "discord": discord_etat.instantane(),
    }


@router.post("/reglages/discord/essai")
async def essayer_discord(user: dict = Depends(get_current_user)):
    """Lot « L'état chez Discord » : joue maintenant le passage de la boucle (`discord_etat.passage`), attend son
    résultat et rend l'état. 409 `rien_a_essayer` quand aucun sujet n'est essayable. Administrateur seul."""
    _admin_seul(user)
    if not any(discord_etat.essayable(sujet) for sujet in discord_etat.SUJETS):
        raise HTTPException(status_code=409, detail={"code": "rien_a_essayer"})
    await discord_etat.passage()
    return {"discord": discord_etat.instantane()}


@router.get("/reglages/modeles")
async def lister_modeles_recit(user: dict = Depends(get_current_user)):
    """Les modèles actifs d'Anthropic qui conviennent au Récit (`reglages.lister_modeles`) ;
    toujours 200 pour un administrateur, `disponible` dit si la liste est là. Administrateur seul."""
    _admin_seul(user)
    return await reglages.lister_modeles()


@router.get("/reglages/dossiers")
async def lister_dossiers_montes(user: dict = Depends(get_current_user)):
    """Les trois dossiers branchés par Docker (suites, tuiles, tuiles gardées) : présent ou non, nombre de fichiers
    (`reglages.etat_dossiers`). Lecture seule, en tâche de fond : le compte touche au disque. Administrateur seul."""
    _admin_seul(user)
    return {"dossiers": await asyncio.to_thread(reglages.etat_dossiers, settings)}


@router.put("/reglages/{cle}")
async def ecrire_reglage(
    cle: str,
    payload: ReglagePayload,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Écrit un réglage (`reglages.ecrire`) et rend son élément. 404 réglage inconnu ;
    422 `valeur_invalide` ; 409 `cle_absente` (un secret sans `CONFIG_KEY` valide).
    Administrateur seul."""
    _admin_seul(user)
    definition = reglages.PAR_CLE.get(cle)
    if definition is None:
        raise HTTPException(status_code=404, detail="Réglage inconnu.")
    try:
        await reglages.ecrire(db, definition, payload.valeur, user)
    except ValueError:
        raise HTTPException(
            status_code=422, detail={"code": "valeur_invalide", "cle": definition.cle}
        )
    except reglages.CleAbsente:
        raise HTTPException(status_code=409, detail={"code": "cle_absente"})
    return await _element_reglage(db, definition)


def _fondateurs() -> list[str]:
    """Les administrateurs fondateurs (`ADMIN_IDS`), identifiants faits de chiffres,
    triés par identifiant."""
    ids = {i.strip() for i in settings.ADMIN_IDS.split(",") if re.fullmatch(r"[0-9]+", i.strip())}
    return sorted(ids, key=int)


def _nom_profil(profil: Profile | None) -> str | None:
    """`global_name`, sinon `username`, sinon `None` (un fondateur peut n'avoir jamais
    ouvert de session)."""
    if profil is None:
        return None
    return profil.global_name or profil.username or None


async def _administrateurs(db: AsyncSession) -> dict:
    """La forme commune du `GET`, du `PUT` et du `DELETE` de `/administrateurs`."""
    nommes = (
        await db.execute(
            select(AccountCapability)
            .where(AccountCapability.capability == "admin")
            .order_by(AccountCapability.profile_id.asc())
        )
    ).scalars().all()
    fondateurs = _fondateurs()
    ids = {int(i) for i in fondateurs if int(i) <= _BIGINT_MAX} | {n.profile_id for n in nommes}
    profils = {
        p.id: p
        for p in (await db.execute(select(Profile).where(Profile.id.in_(ids)))).scalars().all()
    } if ids else {}
    return {
        "fondateurs": [
            {"id": i, "nom": _nom_profil(profils.get(int(i)))} for i in fondateurs
        ],
        "nommes": [
            {
                "id": str(n.profile_id),
                "nom": _nom_profil(profils.get(n.profile_id)),
                "nomme_le": n.granted_at.isoformat() if n.granted_at else None,
                "nomme_par": str(n.granted_by) if n.granted_by is not None else None,
            }
            for n in nommes
        ],
    }


def _refuser_fondateur(profile_id: str) -> None:
    """Un fondateur ne se nomme ni ne se retire : 409 `fondateur`. Il se reconnaît en entier
    (`0123` est le fondateur `123`)."""
    brut = profile_id.strip()
    if re.fullmatch(r"[0-9]+", brut) and int(brut) in {int(f) for f in _fondateurs()}:
        raise HTTPException(status_code=409, detail={"code": "fondateur"})


@router.get("/administrateurs")
async def lire_administrateurs(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Les administrateurs fondateurs (`ADMIN_IDS`) et les administrateurs nommés dans
    l'application. Administrateur seul."""
    _admin_seul(user)
    return await _administrateurs(db)


@router.put("/administrateurs/{profile_id}")
async def nommer_administrateur(
    profile_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Nomme un administrateur : la ligne `account_capability(profile_id, "admin")`.
    Un fondateur : 409 `fondateur` ; un profil absent : 404 ; déjà nommé : 200 sans
    écriture. Administrateur seul."""
    _admin_seul(user)
    _refuser_fondateur(profile_id)
    brut = profile_id.strip()
    profil = (
        await db.get(Profile, int(brut))
        if re.fullmatch(r"[0-9]+", brut) and int(brut) <= _BIGINT_MAX
        else None
    )
    if profil is None:
        raise HTTPException(status_code=404, detail="Profil inconnu.")
    if await db.get(AccountCapability, (profil.id, "admin")) is None:
        db.add(AccountCapability(profile_id=profil.id, capability="admin", granted_by=int(user["id"])))
        journal.consigner(db, user, "admin.nommer", objet=str(profil.id), lignes=[], toujours=True)
        await db.commit()
        settings.ADMINS_NOMMES = settings.ADMINS_NOMMES | {str(profil.id)}
    return await _administrateurs(db)


@router.delete("/administrateurs/{profile_id}")
async def retirer_administrateur(
    profile_id: str,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Retire un administrateur nommé. Un fondateur : 409 `fondateur` ; pas nommé : 404.
    Administrateur seul."""
    _admin_seul(user)
    _refuser_fondateur(profile_id)
    brut = profile_id.strip()
    ligne = (
        await db.get(AccountCapability, (int(brut), "admin"))
        if re.fullmatch(r"[0-9]+", brut) and int(brut) <= _BIGINT_MAX
        else None
    )
    if ligne is None:
        raise HTTPException(status_code=404, detail="Administrateur nommé inconnu.")
    retire = str(ligne.profile_id)
    await db.delete(ligne)
    journal.consigner(db, user, "admin.retirer", objet=retire, lignes=[], toujours=True)
    await db.commit()
    settings.ADMINS_NOMMES = settings.ADMINS_NOMMES - {retire}
    return await _administrateurs(db)
