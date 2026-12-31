"""Lot « Le dépôt par occurrence » (rr-v1.2.0+12) : le travail qu'un pilote prépare dans Mission Plan
et donne aux inscrits d'une occurrence de mission.

Quatre routes, montées sous `/api` à côté de celles des évènements (`app/api.py`) :

- `GET    /api/events/{event_id}/occurrences/{occ_date}/depots` -- la liste, sans contenu ;
- `GET    /api/depots/{depot_id}` -- le contenu, `ETag` = le `sha256` entre guillemets (304 sur
  `If-None-Match` égal) ;
- `POST   /api/events/{event_id}/occurrences/{occ_date}/depots?kind=travail&nom=…` -- le corps est le
  fichier lui-même ; un seul `travail` par pilote et par occurrence : un second dépôt remplace le
  premier, même `id` ;
- `DELETE /api/depots/{depot_id}` -- le déposant, ou un responsable de la mission (lot « Supprimer un partage »,
  rr-v1.2.0+14) ; le retrait efface aussi, sur Discord, les messages que « Poster sur Discord » a postés pour ce travail ;
- lot « Poster sur Discord » (rr-v1.2.0+13) : `GET` et `POST /api/depots/{depot_id}/prevenir` -- le déposant seul
  choisit un salon et un rôle, et le bot y poste le lien du travail (un `travail` ou un `briefing` : 422 pour un
  paquet ou un calque) ;
- lot « Le partage de Mission Map, côté serveur » (rr-v1.2.0+17) : deux `kind` neufs, `paquet` (format
  `dcs-flight-package-v1` ou `-v2`) et `calque` (`dcs-layers-v1`), **plusieurs par pilote** -- chaque `POST` en crée un
  (201), à la différence du `travail` ; au plus 30 paquets et calques par occurrence, tous déposants confondus (409
  au 31e ; un `travail` n'entre pas dans ce compte) ; trois routes de plus :
  `PUT    /api/depots/{depot_id}?nom=…` -- le déposant, présent, remplace le sien (tout `kind`) : même `id`, 200,
  corps = le fichier, `nom` facultatif (absent : le nom gardé) ;
  `GET    /api/missions/miennes` -- les occurrences où je suis `present`, de maintenant − 12 h à maintenant + 7 jours,
  avec le compte de leurs paquets et de leurs calques (la tuile à venir de Mission Map) ; un invité : 403.
- lot « Le briefing PDF d'un évènement » : un `kind` de plus, `briefing`, le PDF du Briefing Generator de Mission
  Plan. **Un par pilote et par occurrence**, comme le `travail` ; hors du plafond des 30 et des comptes de
  `/missions/miennes`. Le corps commence par `%PDF-` (422 sinon), rien d'autre n'en est lu ; la lecture le rend en
  `application/pdf` sous son nom ; « Poster sur Discord » le joint au message, au lieu d'un lien.

Qui : LIT un inscrit `present` ou `maybe` à l'occurrence ; DÉPOSE un `present` ; RETIRE son propre dépôt, ou, s'il
est responsable, celui de n'importe qui. Les responsables (`_est_responsable`) : le créateur de l'évènement, qui peut
modifier tout évènement, le chef ou l'adjoint d'une escadrille active, un administrateur -- jamais un invité. Un
responsable non inscrit voit la liste des travaux (sans contenu) et peut les retirer, mais ne lit aucun contenu. Avant ces contrôles,
les deux 404 de la fiche de l'occurrence, dans le même ordre et avec les mêmes textes (évènement absent
ou privé caché ; occurrence absente ou annulée). L'invité est déjà arrêté en écriture par le mur
(`MurInvite`) ; en lecture, il n'a pas de réponse, donc pas de droit.

Le contenu ne vit jamais en base : les octets reçus, tels quels, compressés en gzip dans
`DEPOT_STORAGE_DIR/<id>.json.gz` (écrits dans `_tmp/` puis renommés, jamais réécrits par le serveur).
Un PDF porte le même suffixe : c'est celui d'un fichier de dépôt, que la purge reconnaît, pas la nature du contenu.
Le serveur ne lit dans un fichier JSON que `format`, dans un PDF que ses premiers octets. Le temps réel ne porte qu'un
signal (`depots`), jamais un contenu ni un nom. La purge (`purger_depots`) efface les dépôts échus, les messages Discord
de « Poster sur Discord » qu'ils avaient et les fichiers sans ligne ; elle est jouée par la boucle quotidienne
(`app/discord_rsvp.py`)."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import time
import unicodedata
import uuid
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import discord_droits, taches
from app.auth import entrant_sans_role, get_current_user
from app.capabilities import can_edit_event, est_invite
from app.config import settings
from app.crests import CrestTooLarge, read_bounded
from app.db import get_db
from app.defense import PLAFOND_DEPOT_TRAVAIL
from app.events import _effective_occurrence, _prive_cache
from app.models import Depot, DepotMessage, Event, Presence, Profile, Squadron, SquadronMembership
from app.realtime import publish_invalidate
from app.recurrence import fuseau_reference

router = APIRouter()
logger = logging.getLogger(__name__)

# Les formats que le serveur admet pour chaque `kind` : le fichier de travail de Mission Plan ; les paquets de vol (v1, v2) ;
# les calques ; le briefing en PDF. La ligne garde le format reçu (celui d'un PDF est posé par le serveur).
FORMAT_TRAVAIL = "dcs-mission-plan-work-v1"
FORMAT_PAQUET_V1 = "dcs-flight-package-v1"
FORMAT_PAQUET_V2 = "dcs-flight-package-v2"
FORMAT_CALQUE = "dcs-layers-v1"
FORMAT_BRIEFING = "pdf"
FORMATS = {
    "travail": (FORMAT_TRAVAIL,),
    "paquet": (FORMAT_PAQUET_V1, FORMAT_PAQUET_V2),
    "calque": (FORMAT_CALQUE,),
    "briefing": (FORMAT_BRIEFING,),
}
# Les `kind` dont un pilote dépose autant qu'il veut (une ligne neuve à chaque dépôt), sous un plafond par occurrence.
KINDS_MULTIPLES = ("paquet", "calque")
PLAFOND_PAR_OCCURRENCE = 30
NOM_MAX = 120
# Un dépôt s'efface 30 jours après l'occurrence : `occ_date` plus ancienne que `aujourd'hui − 30`.
JOURS_DE_GARDE = 30

_SUFFIXE = ".json.gz"
# Un temporaire de `_tmp/` plus vieux que cela est un reste (processus tombé en route) : la purge l'efface.
AGE_TEMPORAIRE_S = 24 * 3600

# Un verrou par (évènement, date, pilote) : l'App tourne en UN SEUL processus (`uvicorn` sans `--workers`, `entrypoint.sh`),
# un verrou en mémoire suffit ; une entrée qui reste est sans conséquence.
_verrous: dict[tuple, asyncio.Lock] = {}


def _verrou(event_id: UUID, occ_date: date, profile_id: int) -> asyncio.Lock:
    return _verrous.setdefault((event_id, occ_date, profile_id), asyncio.Lock())


# --- Le stockage ----------------------------------------------------------------------------


def _depot_dir() -> Path:
    """Patron de `app.crests._storage_dir()` : le répertoire des dépôts, créé à la demande."""
    d = Path(settings.DEPOT_STORAGE_DIR)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _chemin(depot_id: UUID) -> Path:
    return _depot_dir() / f"{depot_id}{_SUFFIXE}"


def _ecrire_temp(compresse: bytes) -> Path:
    """Les octets compressés dans `_tmp/`, sous un nom propre à cette écriture : deux dépôts concurrents
    ne se marchent pas dessus. Rien n'est lisible tant que `_finaliser` ne l'a pas renommé."""
    tmp_dir = _depot_dir() / "_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / f"{uuid.uuid4().hex}.tmp"
    tmp.write_bytes(compresse)
    return tmp


def _finaliser(tmp: Path, depot_id: UUID) -> None:
    """Le renommage atomique (même volume), APRÈS le commit en base : un échec du commit ne laisse
    qu'un temporaire, jamais un fichier sans sa ligne."""
    os.replace(tmp, _chemin(depot_id))


def _lire_fichier(depot_id: UUID) -> tuple[bytes, str] | None:
    """Les octets d'origine du dépôt, décompressés, et leur `sha256` ; `None` quand le fichier manque ou ne
    se lit pas (gzip corrompu, erreur de disque) : le journal le dit, sans nom."""
    try:
        compresse = _chemin(depot_id).read_bytes()
    except FileNotFoundError:
        logger.warning("Dépôt : la ligne existe, son fichier manque")
        return None
    except OSError:
        logger.warning("Dépôt : son fichier ne se lit pas")
        return None
    try:
        octets = gzip.decompress(compresse)
    except (gzip.BadGzipFile, EOFError, OSError, zlib.error):
        logger.warning("Dépôt : son fichier est illisible")
        return None
    return octets, hashlib.sha256(octets).hexdigest()


# Lot « Le briefing PDF d'un évènement » : ce qu'un nom de fichier ne porte pas.
_HORS_NOM_DE_FICHIER = '/\\:*?"<>|'


def _nom_pdf(nom: str) -> str:
    """Le nom de fichier d'un briefing, à la lecture comme sur Discord : les caractères de contrôle et
    `/ \\ : * ? " < > |` deviennent `_`, les espaces et les points de fin tombent, un nom vide devient
    `briefing`, et `.pdf` s'ajoute s'il n'y est pas déjà (sans tenir compte de la casse)."""
    propre = "".join(
        "_" if c in _HORS_NOM_DE_FICHIER or unicodedata.category(c) == "Cc" else c for c in nom
    )
    while propre and (propre[-1] == "." or propre[-1].isspace()):
        propre = propre[:-1]
    propre = propre or "briefing"
    return propre if propre.lower().endswith(".pdf") else f"{propre}.pdf"


def _effacer_fichier(depot_id: UUID) -> bool:
    """Efface le fichier d'un dépôt ; faux quand il ne s'efface pas (un fichier déjà absent compte
    pour effacé)."""
    try:
        _chemin(depot_id).unlink(missing_ok=True)
        return True
    except OSError:
        return False


# --- Les gardes -----------------------------------------------------------------------------


async def _occurrence_ou_404(db: AsyncSession, user: dict, event_id: UUID, occ_date: date) -> tuple:
    """Les deux 404 de la fiche de l'occurrence (`events.get_occurrence_detail`), dans le même ordre et
    avec les mêmes textes : l'évènement absent ou privé caché, puis l'occurrence absente ou annulée.
    Rend (évènement, occurrence) ; les routes de `+12` l'ignorent."""
    event = await db.get(Event, event_id)
    if event is None or (event.prive and await _prive_cache(db, user)):
        raise HTTPException(status_code=404, detail="Évènement introuvable")
    occ, _ = await _effective_occurrence(db, event, occ_date)
    if occ is None:
        raise HTTPException(status_code=404, detail="Occurrence introuvable ou annulée")
    return event, occ


async def _etat_de(db: AsyncSession, user: dict, event_id: UUID, occ_date: date) -> str | None:
    """La réponse de l'agissant à l'occurrence : `present`, `maybe`, `absent`, ou rien."""
    result = await db.execute(
        select(Presence.state).where(
            Presence.event_id == event_id,
            Presence.occ_date == occ_date,
            Presence.profile_id == int(user["id"]),
        )
    )
    return result.scalar_one_or_none()


async def _exiger_lecteur(db: AsyncSession, user: dict, event_id: UUID, occ_date: date) -> None:
    if await _etat_de(db, user, event_id, occ_date) not in ("present", "maybe"):
        raise HTTPException(status_code=403, detail="Réservé aux inscrits de la mission")


async def _est_responsable(db: AsyncSession, user: dict, event: Event) -> bool:
    """Lot « Supprimer un partage » : un responsable de la mission voit la liste des travaux et retire n'importe lequel
    (jamais il n'en lit le contenu). Les responsables : qui peut modifier l'évènement (administrateur, créateur,
    capacité `event.edit_any`, `can_edit_event`), ou le chef (`leader`) ou l'adjoint (`deputy`) d'une escadrille
    active, quelle qu'elle soit, par son appartenance ouverte (un évènement n'a pas d'escadrille). Un invité n'est
    jamais responsable : il se teste avant toute lecture."""
    if est_invite(user):
        return False
    if await can_edit_event(db, user, event.created_by):
        return True
    ligne = await db.execute(
        select(SquadronMembership.id)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(
            SquadronMembership.profile_id == int(user["id"]),
            SquadronMembership.role.in_(("leader", "deputy")),
            SquadronMembership.ended_at.is_(None),
            Squadron.status == "actif",
        )
        .limit(1)
    )
    return ligne.first() is not None


async def _depot_ou_404(db: AsyncSession, depot_id: UUID, frais: bool = False) -> Depot:
    """La ligne du dépôt, ou 404 ; `frais` la relit en base (sans lui, la session rend son exemplaire déjà lu)."""
    depot = await db.get(Depot, depot_id, populate_existing=frais)
    if depot is None:
        raise HTTPException(status_code=404, detail="Dépôt introuvable")
    return depot


# --- GET : la liste -------------------------------------------------------------------------


@router.get("/events/{event_id}/occurrences/{occ_date}/depots")
async def lister_depots(
    event_id: UUID,
    occ_date: date,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    event, _occ = await _occurrence_ou_404(db, user, event_id, occ_date)
    lecteur = await _etat_de(db, user, event_id, occ_date) in ("present", "maybe")
    # Ni lecteur ni responsable : 403. Un inscrit qui ne voit que ses travaux ne lit aucun droit de plus.
    responsable = None
    if not lecteur:
        responsable = await _est_responsable(db, user, event)
        if not responsable:
            raise HTTPException(status_code=403, detail="Réservé aux inscrits de la mission")
    lignes = await db.execute(
        select(Depot, Profile.username, Profile.global_name)
        .join(Profile, Profile.id == Depot.profile_id)
        .where(Depot.event_id == event_id, Depot.occ_date == occ_date)
        .order_by(Depot.updated_at.desc(), Depot.id)
    )
    moi = int(user["id"])
    lignes = lignes.all()
    if responsable is None and any(depot.profile_id != moi for depot, _u, _g in lignes):
        responsable = await _est_responsable(db, user, event)
    return {
        "depots": [
            {
                "id": str(depot.id),
                "kind": depot.kind,
                "nom": depot.nom,
                "format": depot.format,
                # Copie du roster de `get_occurrence_detail` (`app/events.py`) : à garder identiques.
                "par": {"profile_id": str(depot.profile_id), "nom": global_name or username},
                "le": depot.updated_at.isoformat(),
                "taille": depot.taille,
                "sha256": depot.sha256,
                "mien": depot.profile_id == moi,
                "peut_retirer": depot.profile_id == moi or bool(responsable),
            }
            for depot, username, global_name in lignes
        ],
        "lecteur": lecteur,
    }


# --- GET : le contenu -----------------------------------------------------------------------


def _correspond(si_none_match: str | None, etag: str) -> bool:
    """`If-None-Match` désigne-t-il cet `ETag` ? Une liste, une forme faible (`W/`) et `*` sont admises."""
    if not si_none_match:
        return False
    for candidat in si_none_match.split(","):
        candidat = candidat.strip()
        if candidat == "*" or candidat.removeprefix("W/") == etag:
            return True
    return False


@router.get("/depots/{depot_id}")
async def lire_depot(
    depot_id: UUID,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    depot = await _depot_ou_404(db, depot_id)
    await _occurrence_ou_404(db, user, depot.event_id, depot.occ_date)
    await _exiger_lecteur(db, user, depot.event_id, depot.occ_date)
    etag = f'"{depot.sha256}"'
    entetes = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if _correspond(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=entetes)
    lu = await asyncio.to_thread(_lire_fichier, depot.id)
    if lu is None:
        raise HTTPException(status_code=404, detail="Dépôt introuvable")
    octets, sha_servi = lu
    # L'`ETag` du 200 est celui des octets servis, non celui de la ligne : un lecteur pris entre le commit et le
    # renommage d'un remplacement garde une paire juste (le 304, lui, se décide plus haut, contre la ligne).
    if sha_servi != depot.sha256:
        logger.info("Dépôt : l'empreinte du fichier diffère de celle de sa ligne (remplacement en cours ?)")
    entetes["ETag"] = f'"{sha_servi}"'
    if depot.kind == "briefing":
        # Le nom s'encode en entier : aucun nom ne peut casser l'en-tête.
        entetes["Content-Disposition"] = (
            f"inline; filename=\"briefing.pdf\"; filename*=UTF-8''{quote(_nom_pdf(depot.nom), safe='')}"
        )
        return Response(content=octets, media_type="application/pdf", headers=entetes)
    return Response(content=octets, media_type="application/json", headers=entetes)


# --- POST : le dépôt ------------------------------------------------------------------------


class _Flux:
    """Ce que `crests.read_bounded` attend d'un téléversement (`read(n)`), posé sur le corps brut de la
    requête : le fichier est le corps, il n'y a pas de formulaire."""

    def __init__(self, request: Request):
        self._morceaux = request.stream().__aiter__()

    async def read(self, _n: int = -1) -> bytes:
        try:
            return await self._morceaux.__anext__()
        except StopAsyncIteration:
            return b""


def _compresser(octets: bytes, format_lu: str) -> tuple[bytes, str, str]:
    return gzip.compress(octets, compresslevel=6, mtime=0), hashlib.sha256(octets).hexdigest(), format_lu


def _preparer(octets: bytes, kind: str) -> tuple[bytes, str, str]:
    """Hors de la boucle d'évènements : la seule lecture du contenu (un objet JSON dont `format` est
    l'un de ceux du `kind` ; pour un `briefing`, les seuls premiers octets d'un PDF), puis le gzip et l'empreinte
    des octets reçus. Rend (compressé, sha256, format)."""
    if kind == "briefing":
        if not octets.startswith(b"%PDF-"):
            raise HTTPException(status_code=422, detail="Le fichier n'est pas un PDF")
        return _compresser(octets, FORMAT_BRIEFING)
    try:
        contenu = json.loads(octets)
    except (ValueError, RecursionError):
        raise HTTPException(status_code=422, detail="Le fichier n'est pas du JSON valide")
    if not isinstance(contenu, dict):
        raise HTTPException(status_code=422, detail="Le fichier doit être un objet JSON")
    format_lu = contenu.get("format")
    if not isinstance(format_lu, str) or format_lu not in FORMATS[kind]:
        raise HTTPException(status_code=422, detail="Format de fichier non reconnu")
    return _compresser(octets, format_lu)


async def _enregistrer(
    db: AsyncSession, event_id: UUID, occ_date: date, profile_id: int,
    kind: str, nom: str, format_lu: str, taille: int, sha256: str,
) -> tuple[UUID, bool]:
    """La ligne du `travail` ou du `briefing` : remplacée (même `id`) quand le pilote a déjà son dépôt de ce `kind` sur
    l'occurrence, créée sinon.
    Rend (id, créée). Deux dépôts simultanés du même pilote : l'index unique refuse le second ; il se
    reprend alors comme un remplacement."""
    for _ in range(2):
        existant = (
            await db.execute(
                select(Depot).where(
                    Depot.event_id == event_id,
                    Depot.occ_date == occ_date,
                    Depot.profile_id == profile_id,
                    Depot.kind == kind,
                )
            )
        ).scalar_one_or_none()
        if existant is not None:
            existant.nom, existant.format = nom, format_lu
            existant.taille, existant.sha256 = taille, sha256
            existant.updated_at = func.now()
            await db.commit()
            return existant.id, False
        depot = Depot(
            id=uuid.uuid4(), event_id=event_id, occ_date=occ_date, profile_id=profile_id,
            kind=kind, nom=nom, format=format_lu, taille=taille, sha256=sha256,
        )
        db.add(depot)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            continue
        return depot.id, True
    # L'évènement a disparu entre le contrôle et l'écriture : la clé étrangère refuse la ligne.
    raise HTTPException(status_code=404, detail="Évènement introuvable")


async def _compter_multiples(db: AsyncSession, event_id: UUID, occ_date: date) -> int:
    """Les paquets et calques de l'occurrence, tous déposants confondus (un `travail` n'y entre pas)."""
    return (
        await db.execute(
            select(func.count(Depot.id)).where(
                Depot.event_id == event_id,
                Depot.occ_date == occ_date,
                Depot.kind.in_(KINDS_MULTIPLES),
            )
        )
    ).scalar_one()


async def _ajouter(
    db: AsyncSession, event_id: UUID, occ_date: date, profile_id: int,
    kind: str, nom: str, format_lu: str, taille: int, sha256: str,
) -> UUID:
    """Un paquet ou un calque : toujours une ligne neuve. Le plafond de l'occurrence se lit ici, sous le verrou du
    déposant : deux pilotes qui déposent le 30e au même instant peuvent faire 31, ce que le design tolère."""
    if await _compter_multiples(db, event_id, occ_date) >= PLAFOND_PAR_OCCURRENCE:
        raise HTTPException(
            status_code=409, detail=f"La mission a déjà {PLAFOND_PAR_OCCURRENCE} paquets et calques"
        )
    depot = Depot(
        id=uuid.uuid4(), event_id=event_id, occ_date=occ_date, profile_id=profile_id,
        kind=kind, nom=nom, format=format_lu, taille=taille, sha256=sha256,
    )
    db.add(depot)
    try:
        await db.commit()
    except IntegrityError:
        # L'évènement a disparu entre le contrôle et l'écriture : la clé étrangère refuse la ligne.
        await db.rollback()
        raise HTTPException(status_code=404, detail="Évènement introuvable")
    return depot.id


@router.post("/events/{event_id}/occurrences/{occ_date}/depots")
async def deposer(
    request: Request,
    event_id: UUID,
    occ_date: date,
    kind: str = Query(...),
    nom: str = Query(...),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await _occurrence_ou_404(db, user, event_id, occ_date)
    if await _etat_de(db, user, event_id, occ_date) != "present":
        raise HTTPException(status_code=403, detail="Réservé aux présents de la mission")
    if kind not in FORMATS:
        raise HTTPException(status_code=422, detail="Type de dépôt inconnu")
    nom = nom.strip()
    if not nom or len(nom) > NOM_MAX:
        raise HTTPException(status_code=422, detail=f"Le nom doit faire de 1 à {NOM_MAX} caractères")
    try:
        octets = await read_bounded(_Flux(request), PLAFOND_DEPOT_TRAVAIL)
    except CrestTooLarge:
        raise HTTPException(status_code=413, detail="Fichier de plus de 10 Mio")
    compresse, sha256, format_lu = await asyncio.to_thread(_preparer, octets, kind)

    tmp = await asyncio.to_thread(_ecrire_temp, compresse)
    # Deux dépôts du même pilote, ou un dépôt et un retrait, ne s'entrelacent pas : le `SELECT`, le commit et le renommage
    # se font sous le verrou de (évènement, date, pilote).
    async with _verrou(event_id, occ_date, int(user["id"])):
        try:
            if kind in KINDS_MULTIPLES:   # une ligne neuve à chaque dépôt, sous le plafond de l'occurrence
                depot_id, creee = await _ajouter(
                    db, event_id, occ_date, int(user["id"]), kind, nom, format_lu, len(octets), sha256
                ), True
            else:
                depot_id, creee = await _enregistrer(
                    db, event_id, occ_date, int(user["id"]), kind, nom, format_lu, len(octets), sha256
                )
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        try:
            await asyncio.to_thread(_finaliser, tmp, depot_id)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    publish_invalidate("depots", str(event_id), occ_date.isoformat())
    return JSONResponse({"id": str(depot_id), "sha256": sha256}, status_code=201 if creee else 200)


# --- PUT : remplacer le sien ----------------------------------------------------------------


@router.put("/depots/{depot_id}")
async def remplacer_depot(
    request: Request,
    depot_id: UUID,
    nom: str | None = Query(None),
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « Le partage de Mission Map, côté serveur » : le déposant, présent à l'occurrence, remplace le contenu de son
    dépôt (tout `kind`) : même `id`, mêmes contrôles du corps qu'au dépôt selon le `kind` du dépôt, `nom` facultatif
    (absent : le nom gardé). Ni un responsable ni un administrateur ne remplacent le dépôt d'un autre."""
    depot = await _depot_ou_404(db, depot_id)
    await _occurrence_ou_404(db, user, depot.event_id, depot.occ_date)
    if depot.profile_id != int(user["id"]):
        raise HTTPException(status_code=403, detail="Réservé au déposant")
    if await _etat_de(db, user, depot.event_id, depot.occ_date) != "present":
        raise HTTPException(status_code=403, detail="Réservé aux présents de la mission")
    if nom is not None:
        nom = nom.strip()
        if not nom or len(nom) > NOM_MAX:
            raise HTTPException(status_code=422, detail=f"Le nom doit faire de 1 à {NOM_MAX} caractères")
    # Capturés avant les attentes : la session peut expirer, et le verrou est celui du déposant.
    event_id, occ_date, profile_id, kind = depot.event_id, depot.occ_date, depot.profile_id, depot.kind
    try:
        octets = await read_bounded(_Flux(request), PLAFOND_DEPOT_TRAVAIL)
    except CrestTooLarge:
        raise HTTPException(status_code=413, detail="Fichier de plus de 10 Mio")
    compresse, sha256, format_lu = await asyncio.to_thread(_preparer, octets, kind)

    tmp = await asyncio.to_thread(_ecrire_temp, compresse)
    # Même verrou qu'au dépôt et au retrait : la ligne et le renommage du fichier ne s'entrelacent pas avec eux.
    async with _verrou(event_id, occ_date, profile_id):
        try:
            # Un retrait a pu passer pendant l'attente du verrou : la ligne se relit.
            depot = await _depot_ou_404(db, depot_id, frais=True)
            if nom is not None:
                depot.nom = nom
            depot.format, depot.taille, depot.sha256 = format_lu, len(octets), sha256
            depot.updated_at = func.now()
            await db.commit()
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        try:
            await asyncio.to_thread(_finaliser, tmp, depot_id)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    publish_invalidate("depots", str(event_id), occ_date.isoformat())
    return JSONResponse({"id": str(depot_id), "sha256": sha256}, status_code=200)


# --- DELETE : le retrait --------------------------------------------------------------------


@router.delete("/depots/{depot_id}", status_code=204)
async def retirer_depot(
    depot_id: UUID,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    depot = await _depot_ou_404(db, depot_id)
    event, _occ = await _occurrence_ou_404(db, user, depot.event_id, depot.occ_date)
    # Le déposant, ou un responsable de la mission (lot « Supprimer un partage »).
    if depot.profile_id != int(user["id"]) and not await _est_responsable(db, user, event):
        raise HTTPException(status_code=403, detail="Réservé au déposant et aux responsables de la mission")
    event_id, occ_date = depot.event_id, depot.occ_date
    # Le verrou reste celui du déposant, quel que soit celui qui retire.
    async with _verrou(event_id, occ_date, depot.profile_id):
        # Un remplacement ou un autre retrait a pu passer pendant l'attente du verrou : la ligne se relit.
        await _depot_ou_404(db, depot_id, frais=True)
        # Les messages Discord du travail se lisent avant le `delete` : la cascade les emporte.
        paires = await _paires_des_messages(db, [depot_id])
        await db.execute(delete(Depot).where(Depot.id == depot_id))
        await db.commit()
        await asyncio.to_thread(_effacer_fichier, depot_id)
    publish_invalidate("depots", str(event_id), occ_date.isoformat())
    _planifier_effacement(paires)
    return None


async def _paires_des_messages(db: AsyncSession, depot_ids: list[UUID]) -> list[tuple[str, str]]:
    """Les messages « Poster sur Discord » de ces travaux, `(salon_id, message_id)`, dans l'ordre où ils ont été postés."""
    lignes = await db.execute(
        select(DepotMessage.salon_id, DepotMessage.message_id)
        .where(DepotMessage.depot_id.in_(depot_ids))
        .order_by(DepotMessage.created_at, DepotMessage.id)
    )
    return [(salon_id, message_id) for salon_id, message_id in lignes.all()]


def _planifier_effacement(paires: list[tuple[str, str]]) -> None:
    """Efface ces messages sur Discord, en tâche de fond : le retrait ne dépend jamais de Discord. Rien sans message ni
    sans jeton du bot ; sans boucle d'évènements, un avertissement et rien de plus. Un message que Discord refuse
    d'effacer est abandonné. Aucun nom ni contenu au journal."""
    from app import discord_rsvp   # à l'appel : `discord_rsvp` importe ce module en tête

    if not paires or not settings.bot_token_present:
        return
    coroutine = discord_rsvp._delete_event_messages(list(paires))
    try:
        taches.lancer(coroutine)
    except RuntimeError:
        coroutine.close()
        logger.warning("Dépôt : impossible de programmer l'effacement des messages Discord (pas de boucle)")


async def messages_de_l_evenement(
    db: AsyncSession, event_id: UUID, occ_date: date | None = None
) -> list[tuple[str, str]]:
    """Les messages « Poster sur Discord » des travaux de l'évènement, ou de sa seule date `occ_date` si elle est donnée
    (lot « Les messages s'effacent à la suppression d'un évènement », R1229). `[]` sans travail, sans requête de plus."""
    requete = select(Depot.id).where(Depot.event_id == event_id)
    if occ_date is not None:
        requete = requete.where(Depot.occ_date == occ_date)
    ids = list((await db.execute(requete)).scalars().all())
    return await _paires_des_messages(db, ids) if ids else []


async def oublier_messages_de_l_occurrence(db: AsyncSession, event_id: UUID, occ_date: date) -> None:
    """Efface les lignes `depot_message` des travaux de cette date, sans les travaux : l'annulation les garde jusqu'à
    la purge. Sans commit : l'appelant commite avec l'annulation (lot « Les messages s'effacent… », R1229)."""
    await db.execute(
        delete(DepotMessage).where(
            DepotMessage.depot_id.in_(
                select(Depot.id).where(Depot.event_id == event_id, Depot.occ_date == occ_date)
            )
        )
    )


async def messages_des_dates(db: AsyncSession, event_id: UUID, dates) -> list[tuple[str, str]]:
    """Comme `messages_de_l_evenement` pour plusieurs dates à la fois (une série modifiée retire des dates) : les
    messages « Poster sur Discord » des travaux de l'évènement dont la date est dans `dates`, en une requête de
    sélection. `[]` sans date, sans travail, sans requête de plus."""
    dates = list(dates)
    if not dates:
        return []
    ids = list(
        (
            await db.execute(select(Depot.id).where(Depot.event_id == event_id, Depot.occ_date.in_(dates)))
        )
        .scalars()
        .all()
    )
    return await _paires_des_messages(db, ids) if ids else []


async def oublier_messages_des_dates(db: AsyncSession, event_id: UUID, dates) -> None:
    """Comme `oublier_messages_de_l_occurrence` pour plusieurs dates : efface les lignes `depot_message` des travaux
    de ces dates, sans les travaux. Sans commit : l'appelant commite avec la modification de la série."""
    dates = list(dates)
    if not dates:
        return
    await db.execute(
        delete(DepotMessage).where(
            DepotMessage.depot_id.in_(
                select(Depot.id).where(Depot.event_id == event_id, Depot.occ_date.in_(dates))
            )
        )
    )


# --- Lot « Poster sur Discord » : le bot poste le lien d'un travail partagé, ou le PDF d'un briefing ---

# Au plus un envoi réussi par travail et par quart d'heure : `depot_id -> time.monotonic()` du dernier envoi
# réussi. En mémoire du processus (l'App tourne en UN SEUL processus) : ni migration, ni trace sur la fiche.
DELAI_PREVENIR_S = 900.0
_prevenus: dict[UUID, float] = {}
# Les travaux dont un envoi court : un second `POST` n'attend pas, il reçoit le même 429.
_en_cours: set[UUID] = set()
# Lot « Le briefing PDF d'un évènement » : l'envoi d'une pièce jointe de plusieurs Mio dépasse les 10 s ordinaires.
DELAI_ENVOI_PDF_S = 60.0

_TEXTE_MAX = 120
_SAUTS_DE_LIGNE = re.compile("[\r\n\u2028\u2029\x85]+")
_MARKDOWN = re.compile(r"([\\*_~|`\[\]()])")


class _PrevenirCorps(BaseModel):
    salon_id: str
    role_id: str | None = None


def _texte_sur(valeur: str | None) -> str:
    """Un texte libre (pilote, titre, nom du travail) posé dans le message du bot : sur une seule ligne, sans
    mention (`@` suivi d'une espace sans largeur, `<` et `>` remplacés par `‹` et `›`), sans mise en forme ni lien
    masqué (les caractères `\\ * _ ~ | [ ] ( )` et l'accent grave échappés), coupé à 120 caractères. `None` : vide."""
    texte = _SAUTS_DE_LIGNE.sub(" ", "" if valeur is None else str(valeur))
    texte = texte.replace("@", "@\u200b").replace("<", "\u2039").replace(">", "\u203a")
    texte = _MARKDOWN.sub(r"\\\1", texte)[:_TEXTE_MAX]
    # Une coupe ne laisse pas une barre inverse seule : elle échapperait le gras qui suit.
    barres = len(texte) - len(texte.rstrip("\\"))
    return texte[:-1] if barres % 2 else texte


async def _exiger_deposant(db: AsyncSession, user: dict, depot_id: UUID) -> tuple:
    """L'ordre de `retirer_depot` : le dépôt, les deux 404 de l'occurrence, puis le déposant (403, le même texte,
    même pour un administrateur). Rend (dépôt, évènement, occurrence)."""
    depot = await _depot_ou_404(db, depot_id)
    event, occ = await _occurrence_ou_404(db, user, depot.event_id, depot.occ_date)
    if depot.profile_id != int(user["id"]):
        raise HTTPException(status_code=403, detail="Réservé à celui qui a déposé ce travail")
    return depot, event, occ


def _exiger_postable(depot: Depot) -> None:
    """Lot « Le partage de Mission Map, côté serveur », puis « Le briefing PDF d'un évènement » : « Poster sur
    Discord » ne vaut que pour un `travail` ou un `briefing`."""
    if depot.kind not in ("travail", "briefing"):
        raise HTTPException(status_code=422, detail="Seuls un travail et un briefing se postent sur Discord")


def _bot_prevu() -> None:
    if not settings.bot_token_present:
        raise HTTPException(status_code=503, detail="Le bot Discord n'est pas configuré.")


async def _choix_ou_502(profile_id: int, kind: str, restreint: bool) -> dict:
    try:
        # Un briefing part en pièce jointe : seuls les salons où le bot peut joindre un fichier sont proposés.
        return await discord_droits.choix_pour(profile_id, joindre=kind == "briefing", restreint=restreint)
    except discord_droits.DiscordIndisponible:
        logger.warning("Poster sur Discord : lecture de Discord impossible")
        raise HTTPException(status_code=502, detail="Discord ne répond pas, réessayez plus tard.")


@router.get("/depots/{depot_id}/prevenir")
async def choix_prevenir(
    depot_id: UUID,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from app import discord_rsvp   # à l'appel : `discord_rsvp` importe ce module en tête

    depot, event, _occ = await _exiger_deposant(db, user, depot_id)
    _exiger_postable(depot)
    _bot_prevu()
    # Lot « L'accès de tout le serveur » : qui n'entre que par l'option n'obtient du bot que ses propres droits Discord.
    restreint = await entrant_sans_role(db, user["id"], user.get("roles", []))
    choix = await _choix_ou_502(depot.profile_id, depot.kind, restreint)
    salon = discord_rsvp.salon_voulu(event)
    # Lot « Un membre peut appartenir à plusieurs escadrilles » : le déposant peut avoir plusieurs
    # escadrilles ; le rôle proposé est celui de la première que Discord offre, l'active d'abord
    # puis les réserves, par id (l'ordre du Dossier).
    roles_du_deposant = (
        await db.execute(
            select(Squadron.discord_role_id)
            .join(SquadronMembership, SquadronMembership.squadron_id == Squadron.id)
            .where(
                SquadronMembership.profile_id == depot.profile_id,
                SquadronMembership.ended_at.is_(None),
                Squadron.status == "actif",
            )
            .order_by(Squadron.reserve.asc(), Squadron.id.asc())
        )
    ).scalars().all()
    offerts = {r["id"] for r in choix["roles"]}
    role = next((r for r in roles_du_deposant if r in offerts), roles_du_deposant[0] if roles_du_deposant else None)
    return {
        "salons": choix["salons"],
        "roles": choix["roles"],
        "salon": salon if salon in {s["id"] for s in choix["salons"]} else None,
        "role": role if role in {r["id"] for r in choix["roles"]} else None,
    }


@router.post("/depots/{depot_id}/prevenir")
async def prevenir(
    depot_id: UUID,
    corps: _PrevenirCorps,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    depot, _event, occ = await _exiger_deposant(db, user, depot_id)
    _exiger_postable(depot)
    _bot_prevu()
    dernier = _prevenus.get(depot_id)
    if (dernier is not None and time.monotonic() - dernier < DELAI_PREVENIR_S) or depot_id in _en_cours:
        raise HTTPException(status_code=429, detail="Déjà posté sur Discord il y a moins de 15 minutes.")
    # Un envoi à la fois par travail : posé juste après le test (aucun `await` entre les deux), retiré quoi qu'il arrive.
    _en_cours.add(depot_id)
    try:
        restreint = await entrant_sans_role(db, user["id"], user.get("roles", []))
        return await _envoyer_prevenir(db, depot, occ, corps, restreint)
    finally:
        _en_cours.discard(depot_id)


async def _envoyer_prevenir(db: AsyncSession, depot: Depot, occ, corps: _PrevenirCorps, restreint: bool) -> dict:
    """Les contrôles de Discord, le message, puis l'armement du délai (sur succès seul)."""
    from app import discord_rsvp   # à l'appel : `discord_rsvp` importe ce module en tête

    # Capturés avant l'envoi : l'insertion du message se fait sous le verrou du déposant, et la session peut avoir expiré.
    depot_id, event_id, occ_date, profile_id = depot.id, depot.event_id, depot.occ_date, depot.profile_id
    choix = await _choix_ou_502(depot.profile_id, depot.kind, restreint)
    if corps.salon_id not in {s["id"] for s in choix["salons"]}:
        raise HTTPException(status_code=422, detail="Salon non disponible")
    if corps.role_id is not None:
        if corps.role_id not in {r["id"] for r in choix["roles"]}:
            raise HTTPException(status_code=422, detail="Rôle non disponible")
        try:
            mentionnable = await discord_droits.role_mentionnable_dans(
                corps.role_id, corps.salon_id, deposant=choix.get("deposant"))
        except discord_droits.DiscordIndisponible:
            logger.warning("Poster sur Discord : lecture de Discord impossible")
            raise HTTPException(status_code=502, detail="Discord ne répond pas, réessayez plus tard.")
        if not mentionnable:
            raise HTTPException(status_code=422, detail="Rôle non disponible")

    profil = await db.get(Profile, depot.profile_id)
    pilote = _texte_sur(profil.global_name or profil.username)
    debut = int(occ.start_at_utc.timestamp())
    mention = f"<@&{corps.role_id}> — " if corps.role_id is not None else ""
    autorises = {"parse": []} if corps.role_id is None else {"parse": [], "roles": [corps.role_id]}
    chemin = f"/channels/{corps.salon_id}/messages"
    if depot.kind == "briefing":
        # Lot « Le briefing PDF d'un évènement » : le PDF en pièce jointe, sans lien. Il se lit ici, après les contrôles
        # du salon et du rôle : illisible ou absent, rien ne part et le délai ne s'arme pas.
        nom_fichier = _nom_pdf(depot.nom)
        contenu = f"{mention}**{pilote}** a partagé le briefing de **{_texte_sur(occ.title)}**, le <t:{debut}:F>."
        lu = await asyncio.to_thread(_lire_fichier, depot_id)
        if lu is None:
            raise HTTPException(status_code=404, detail="Dépôt introuvable")
        reponse = await discord_rsvp._bot_request(
            "POST", chemin,
            json_body={"content": contenu, "allowed_mentions": autorises},
            fichier=(nom_fichier, lu[0], "application/pdf"), delai=DELAI_ENVOI_PDF_S,
        )
    else:
        lien = f"{settings.BASE_URL.rstrip('/')}/outils/mission-plan/?partage={depot.id}"
        contenu = (
            f"{mention}**{pilote}** a partagé un travail Mission Plan pour **{_texte_sur(occ.title)}**, "
            f"le <t:{debut}:F> : « {_texte_sur(depot.nom)} »\n"
            f"{lien}\n"
            "-# Lien réservé aux inscrits de la mission, connectés à la Ready Room."
        )
        reponse = await discord_rsvp._bot_request(
            "POST", chemin,
            json_body={"content": contenu, "allowed_mentions": autorises, "flags": 4},   # 4 : sans aperçu du lien
        )
    if reponse is None:
        logger.warning("Poster sur Discord : Discord injoignable à l'envoi")
        # Lot « Le briefing PDF d'un évènement » : le PDF a pu arriver sans que la réponse revienne ; le délai ne
        # s'arme pas, le texte le dit avant qu'on reposte.
        detail = (
            "Discord ne répond pas. Vérifiez le salon avant de reposter." if depot.kind == "briefing"
            else "Discord ne répond pas, réessayez plus tard."
        )
        raise HTTPException(status_code=502, detail=detail)
    if not 200 <= reponse.status_code < 300:
        raison = discord_rsvp._raison_discord(reponse)
        logger.warning("Poster sur Discord : message refusé (statut %s%s)", reponse.status_code, raison)
        raise HTTPException(
            status_code=502, detail=f"Discord a refusé le message (statut {reponse.status_code}{raison})."
        )
    # Le délai ne s'arme qu'après un envoi réussi ; les entrées échues s'oublient au passage.
    maintenant = time.monotonic()
    for ancien in [d for d, t in _prevenus.items() if maintenant - t >= DELAI_PREVENIR_S]:
        del _prevenus[ancien]
    _prevenus[depot_id] = maintenant
    try:
        identifiant = reponse.json()["id"]
        message_id = "" if identifiant is None else str(identifiant)
    except (ValueError, KeyError, TypeError):
        message_id = ""
    if message_id:
        # Le message se garde pour l'effacer au retrait du travail ou à sa purge. Le retrait tient le verrou du déposant
        # de la lecture des paires au commit : l'insertion passe avant (il la lit) ou après (la clé étrangère la refuse,
        # et le message qu'on vient de poster s'efface). L'envoi à Discord, lui, reste hors du verrou.
        async with _verrou(event_id, occ_date, profile_id):
            db.add(DepotMessage(depot_id=depot_id, salon_id=corps.salon_id, message_id=message_id))
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                _planifier_effacement([(corps.salon_id, message_id)])
    logger.info("Poster sur Discord : message posté (rôle mentionné : %s)", "oui" if corps.role_id else "non")
    return {"message_id": message_id}


# --- Mes missions ---------------------------------------------------------------------------

# La fenêtre de « mes missions » : de maintenant − 12 h (une mission commencée) à maintenant + 7 jours.
AVANT_MISSION = timedelta(hours=12)
APRES_MISSION = timedelta(days=7)


def _maintenant() -> datetime:
    return datetime.now(timezone.utc)


@router.get("/missions/miennes")
async def mes_missions(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lot « Le partage de Mission Map, côté serveur » : les occurrences où je suis `present`, dont l'heure effective
    est entre maintenant − 12 h et maintenant + 7 jours, la plus proche en tête, avec le compte de leurs paquets et de
    leurs calques (la tuile à venir de Mission Map). Une occurrence annulée, ou d'un évènement privé caché, n'y est
    pas. Un invité n'a pas de profil : 403, sans lire la base."""
    if est_invite(user):
        raise HTTPException(status_code=403, detail="Réservé aux membres")
    maintenant = _maintenant()
    debut_fenetre, fin_fenetre = maintenant - AVANT_MISSION, maintenant + APRES_MISSION
    # L'heure effective d'une occurrence est celle de sa série à la date `occ_date` (fuseau de l'escadre) : les dates
    # candidates se lisent en base avec un jour de marge, l'heure effective tranche ensuite.
    fuseau = fuseau_reference()
    du = debut_fenetre.astimezone(fuseau).date() - timedelta(days=1)
    au = fin_fenetre.astimezone(fuseau).date() + timedelta(days=1)
    candidates = (
        await db.execute(
            select(Presence.event_id, Presence.occ_date).where(
                Presence.profile_id == int(user["id"]),
                Presence.state == "present",
                Presence.occ_date >= du,
                Presence.occ_date <= au,
            )
        )
    ).all()
    gardees = []
    if candidates:
        prive_cache = await _prive_cache(db, user)
        for event_id, occ_date in candidates:
            event = await db.get(Event, event_id)
            if event is None or (event.prive and prive_cache):
                continue
            occ, _ = await _effective_occurrence(db, event, occ_date)
            if occ is not None and debut_fenetre <= occ.start_at_utc <= fin_fenetre:
                gardees.append((event_id, occ_date, occ))
    gardees.sort(key=lambda g: (g[2].start_at_utc, str(g[0])))
    comptes: dict[tuple, dict[str, int]] = {}
    if gardees:
        # Une seule requête groupée pour toutes les occurrences gardées.
        lignes = await db.execute(
            select(Depot.event_id, Depot.occ_date, Depot.kind, func.count(Depot.id))
            .where(
                Depot.event_id.in_({g[0] for g in gardees}),
                Depot.occ_date.in_({g[1] for g in gardees}),
                Depot.kind.in_(KINDS_MULTIPLES),
            )
            .group_by(Depot.event_id, Depot.occ_date, Depot.kind)
        )
        for event_id, occ_date, kind, n in lignes.all():
            comptes.setdefault((event_id, occ_date), {})[kind] = n
    return {
        "missions": [
            {
                "event_id": str(event_id),
                "occ_date": occ_date.isoformat(),
                "titre": occ.title,
                "debut": occ.start_at_utc.astimezone(timezone.utc).isoformat(),
                "map_name": occ.map_name,
                "paquets": comptes.get((event_id, occ_date), {}).get("paquet", 0),
                "calques": comptes.get((event_id, occ_date), {}).get("calque", 0),
            }
            for event_id, occ_date, occ in gardees
        ]
    }


# --- La purge -------------------------------------------------------------------------------


def _fichiers_des_depots() -> list[tuple[UUID, Path]]:
    """Les fichiers `<uuid>.json.gz` du répertoire ; `_tmp/` et tout ce qui n'a pas ce nom sont ignorés."""
    trouves = []
    for chemin in _depot_dir().iterdir():
        if not chemin.is_file() or not chemin.name.endswith(_SUFFIXE):
            continue
        try:
            trouves.append((UUID(chemin.name[: -len(_SUFFIXE)]), chemin))
        except ValueError:
            continue
    return trouves


def _purger_temporaires() -> int:
    """Efface les fichiers de `_tmp/` de plus de 24 h (date de modification) ; les plus récents, peut-être un dépôt en
    cours, restent. Rend le compte effacé."""
    dossier = _depot_dir() / "_tmp"
    if not dossier.is_dir():
        return 0
    limite = time.time() - AGE_TEMPORAIRE_S
    efface = 0
    for chemin in dossier.iterdir():
        try:
            if chemin.is_file() and chemin.stat().st_mtime < limite:
                chemin.unlink()
                efface += 1
        except OSError:
            continue
    return efface


async def purger_depots(db: AsyncSession, aujourd_hui: date) -> tuple[int, int]:
    """Efface les lignes dont `occ_date` précède de plus de 30 jours `aujourd_hui` (un dépôt à J−30 est
    gardé, à J−31 effacé) avec leurs fichiers, puis les fichiers sans ligne (la cascade d'un évènement
    supprimé ne les voit pas), enfin les temporaires de `_tmp/` de plus de 24 h. Rend (lignes effacées, fichiers sans ligne
    effacés) ; ne journalise qu'un compte, jamais un nom.
    Lot « La route prévue » (`rr-v2.0.1+17`) : les routes d'un travail ou d'un vol remis échu dont le jour a une séance se gardent dans la
    même transaction que son effacement ; une route gardée dont le jour n'a plus de séance s'efface."""
    from app.debrief import routes_seance   # à l'appel : `routes_seance` importe ce module en tête

    limite = aujourd_hui - timedelta(days=JOURS_DE_GARDE)
    echus = list(
        (await db.execute(select(Depot.id).where(Depot.occ_date < limite))).scalars().all()
    )
    paires: list[tuple[str, str]] = []
    if echus:
        # Lot « La route prévue » : les routes se gardent avant le `delete`, dans la même transaction.
        await routes_seance.garder_routes(db, echus)
        # Les messages Discord des travaux échus se lisent avant le `delete` : la cascade les emporte.
        paires = await _paires_des_messages(db, echus)
        await db.execute(delete(Depot).where(Depot.id.in_(echus)))
    routes_effacees = await routes_seance.effacer_routes_sans_seance(db)
    if echus or routes_effacees:
        await db.commit()
    non_effaces = sum(1 for depot_id in echus if not _effacer_fichier(depot_id))
    a_effacer = len(paires) if settings.bot_token_present else 0   # ce que la purge soumet vraiment à Discord
    if paires and settings.bot_token_present:
        # On est déjà dans la boucle quotidienne : pas de tâche de fond. Une erreur n'arrête pas la purge.
        from app import discord_rsvp   # à l'appel : `discord_rsvp` importe ce module en tête

        await discord_rsvp._delete_event_messages(paires)
    # Le répertoire se lit AVANT la base : un fichier n'existe qu'après le commit de sa ligne, donc un
    # fichier lu ici dont l'identifiant manque à la base lue ensuite est bien sans ligne.
    fichiers = _fichiers_des_depots()
    connus = set((await db.execute(select(Depot.id))).scalars().all())
    sans_ligne = 0
    for depot_id, _chemin_du_fichier in fichiers:
        if depot_id in connus:
            continue
        if _effacer_fichier(depot_id):
            sans_ligne += 1
        else:
            non_effaces += 1
    temporaires = _purger_temporaires()
    logger.info(
        "Purge des dépôts : %d ligne(s) échue(s) effacée(s), %d fichier(s) sans ligne effacé(s), "
        "%d temporaire(s) périmé(s) effacé(s), %d fichier(s) non effacé(s), %d message(s) Discord soumis à l'effacement, "
        "%d route(s) gardée(s) effacée(s) faute de séance",
        len(echus), sans_ligne, temporaires, non_effaces, a_effacer, routes_effacees,
    )
    return len(echus), sans_ligne
