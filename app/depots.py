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
  rr-v1.2.0+14) ; le retrait efface aussi, sur Discord, les messages que « Prévenir la mission » a postés pour ce travail ;
- lot « Prévenir la mission » (rr-v1.2.0+13) : `GET` et `POST /api/depots/{depot_id}/prevenir` -- le déposant seul
  choisit un salon et un rôle, et le bot y poste le lien du travail.

Qui : LIT un inscrit `present` ou `maybe` à l'occurrence ; DÉPOSE un `present` ; RETIRE son propre dépôt, ou, s'il
est responsable, celui de n'importe qui. Les responsables (`_est_responsable`) : le créateur de l'évènement, qui peut
modifier tout évènement, le chef ou l'adjoint d'une escadrille active, un administrateur -- jamais un invité. Un
responsable non inscrit voit la liste des travaux (sans contenu) et peut les retirer, mais ne lit aucun contenu. Avant ces contrôles,
les deux 404 de la fiche de l'occurrence, dans le même ordre et avec les mêmes textes (évènement absent
ou privé caché ; occurrence absente ou annulée). L'invité est déjà arrêté en écriture par le mur
(`MurInvite`) ; en lecture, il n'a pas de réponse, donc pas de droit.

Le contenu ne vit jamais en base : les octets reçus, tels quels, compressés en gzip dans
`DEPOT_STORAGE_DIR/<id>.json.gz` (écrits dans `_tmp/` puis renommés, jamais réécrits par le serveur).
Le serveur ne lit dans le fichier que `format`. Le temps réel ne porte qu'un signal (`depots`), jamais un
contenu ni un nom. La purge (`purger_depots`) efface les dépôts échus, les messages Discord de « Prévenir la mission »
qu'ils avaient et les fichiers sans ligne ; elle est jouée par la boucle quotidienne (`app/discord_rsvp.py`)."""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import time
import uuid
import zlib
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import discord_droits, taches
from app.auth import get_current_user
from app.capabilities import can_edit_event, est_invite
from app.config import settings
from app.crests import CrestTooLarge, read_bounded
from app.db import get_db
from app.defense import PLAFOND_DEPOT_TRAVAIL
from app.events import _effective_occurrence, _prive_cache
from app.models import Depot, DepotMessage, Event, Presence, Profile, Squadron, SquadronMembership
from app.realtime import publish_invalidate

router = APIRouter()
logger = logging.getLogger(__name__)

# Le format que le serveur exige pour chaque `kind` : un seul pour l'instant, le fichier de travail
# de Mission Plan.
FORMAT_TRAVAIL = "dcs-mission-plan-work-v1"
FORMATS = {"travail": FORMAT_TRAVAIL}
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
        raise HTTPException(status_code=404, detail="Événement introuvable")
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


def _preparer(octets: bytes, kind: str) -> tuple[bytes, str]:
    """Hors de la boucle d'évènements : la seule lecture du contenu (un objet JSON dont `format` est
    celui du `kind`), puis le gzip et l'empreinte des octets reçus. Rend (compressé, sha256)."""
    try:
        contenu = json.loads(octets)
    except (ValueError, RecursionError):
        raise HTTPException(status_code=422, detail="Le fichier n'est pas du JSON valide")
    if not isinstance(contenu, dict):
        raise HTTPException(status_code=422, detail="Le fichier doit être un objet JSON")
    if contenu.get("format") != FORMATS[kind]:
        raise HTTPException(status_code=422, detail="Format de fichier non reconnu")
    return gzip.compress(octets, compresslevel=6, mtime=0), hashlib.sha256(octets).hexdigest()


async def _enregistrer(
    db: AsyncSession, event_id: UUID, occ_date: date, profile_id: int,
    kind: str, nom: str, taille: int, sha256: str,
) -> tuple[UUID, bool]:
    """La ligne : remplacée (même `id`) quand le pilote a déjà son dépôt sur l'occurrence, créée sinon.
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
            existant.nom, existant.format = nom, FORMATS[kind]
            existant.taille, existant.sha256 = taille, sha256
            existant.updated_at = func.now()
            await db.commit()
            return existant.id, False
        depot = Depot(
            id=uuid.uuid4(), event_id=event_id, occ_date=occ_date, profile_id=profile_id,
            kind=kind, nom=nom, format=FORMATS[kind], taille=taille, sha256=sha256,
        )
        db.add(depot)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            continue
        return depot.id, True
    # L'évènement a disparu entre le contrôle et l'écriture : la clé étrangère refuse la ligne.
    raise HTTPException(status_code=404, detail="Événement introuvable")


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
    compresse, sha256 = await asyncio.to_thread(_preparer, octets, kind)

    tmp = await asyncio.to_thread(_ecrire_temp, compresse)
    # Deux dépôts du même pilote, ou un dépôt et un retrait, ne s'entrelacent pas : le `SELECT`, le commit et le renommage
    # se font sous le verrou de (évènement, date, pilote).
    async with _verrou(event_id, occ_date, int(user["id"])):
        try:
            depot_id, creee = await _enregistrer(
                db, event_id, occ_date, int(user["id"]), kind, nom, len(octets), sha256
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
    """Les messages « Prévenir la mission » de ces travaux, `(salon_id, message_id)`, dans l'ordre où ils ont été postés."""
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


# --- Lot « Prévenir la mission » : le bot poste le lien d'un travail partagé ------------------

# Au plus un envoi réussi par travail et par quart d'heure : `depot_id -> time.monotonic()` du dernier envoi
# réussi. En mémoire du processus (l'App tourne en UN SEUL processus) : ni migration, ni trace sur la fiche.
DELAI_PREVENIR_S = 900.0
_prevenus: dict[UUID, float] = {}
# Les travaux dont un envoi court : un second `POST` n'attend pas, il reçoit le même 429.
_en_cours: set[UUID] = set()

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


def _bot_prevu() -> None:
    if not settings.bot_token_present:
        raise HTTPException(status_code=503, detail="Le bot Discord n'est pas configuré.")


async def _choix_ou_502(profile_id: int) -> dict:
    try:
        return await discord_droits.choix_pour(profile_id)
    except discord_droits.DiscordIndisponible:
        logger.warning("Prévenir la mission : lecture de Discord impossible")
        raise HTTPException(status_code=502, detail="Discord ne répond pas, réessayez plus tard.")


@router.get("/depots/{depot_id}/prevenir")
async def choix_prevenir(
    depot_id: UUID,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    from app import discord_rsvp   # à l'appel : `discord_rsvp` importe ce module en tête

    depot, event, _occ = await _exiger_deposant(db, user, depot_id)
    _bot_prevu()
    choix = await _choix_ou_502(depot.profile_id)
    salon = discord_rsvp.salon_voulu(event)
    role = (
        await db.execute(
            select(Squadron.discord_role_id)
            .join(SquadronMembership, SquadronMembership.squadron_id == Squadron.id)
            .where(
                SquadronMembership.profile_id == depot.profile_id,
                SquadronMembership.ended_at.is_(None),
                Squadron.status == "actif",
            )
        )
    ).scalar_one_or_none()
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
    _bot_prevu()
    dernier = _prevenus.get(depot_id)
    if (dernier is not None and time.monotonic() - dernier < DELAI_PREVENIR_S) or depot_id in _en_cours:
        raise HTTPException(status_code=429, detail="Mission déjà prévenue il y a moins de 15 minutes.")
    # Un envoi à la fois par travail : posé juste après le test (aucun `await` entre les deux), retiré quoi qu'il arrive.
    _en_cours.add(depot_id)
    try:
        return await _envoyer_prevenir(db, depot, occ, corps)
    finally:
        _en_cours.discard(depot_id)


async def _envoyer_prevenir(db: AsyncSession, depot: Depot, occ, corps: _PrevenirCorps) -> dict:
    """Les contrôles de Discord, le message, puis l'armement du délai (sur succès seul)."""
    from app import discord_rsvp   # à l'appel : `discord_rsvp` importe ce module en tête

    # Capturés avant l'envoi : l'insertion du message se fait sous le verrou du déposant, et la session peut avoir expiré.
    depot_id, event_id, occ_date, profile_id = depot.id, depot.event_id, depot.occ_date, depot.profile_id
    choix = await _choix_ou_502(depot.profile_id)
    if corps.salon_id not in {s["id"] for s in choix["salons"]}:
        raise HTTPException(status_code=422, detail="Salon non disponible")
    if corps.role_id is not None:
        if corps.role_id not in {r["id"] for r in choix["roles"]}:
            raise HTTPException(status_code=422, detail="Rôle non disponible")
        try:
            mentionnable = await discord_droits.role_mentionnable_dans(corps.role_id, corps.salon_id)
        except discord_droits.DiscordIndisponible:
            logger.warning("Prévenir la mission : lecture de Discord impossible")
            raise HTTPException(status_code=502, detail="Discord ne répond pas, réessayez plus tard.")
        if not mentionnable:
            raise HTTPException(status_code=422, detail="Rôle non disponible")

    profil = await db.get(Profile, depot.profile_id)
    pilote = _texte_sur(profil.global_name or profil.username)
    lien = f"{settings.BASE_URL.rstrip('/')}/outils/mission-plan/?partage={depot.id}"
    debut = int(occ.start_at_utc.timestamp())
    mention = f"<@&{corps.role_id}> — " if corps.role_id is not None else ""
    contenu = (
        f"{mention}**{pilote}** a partagé un travail Mission Plan pour **{_texte_sur(occ.title)}**, "
        f"le <t:{debut}:F> : « {_texte_sur(depot.nom)} »\n"
        f"{lien}\n"
        "-# Lien réservé aux inscrits de la mission, connectés à la Ready Room."
    )
    autorises = {"parse": []} if corps.role_id is None else {"parse": [], "roles": [corps.role_id]}
    reponse = await discord_rsvp._bot_request(
        "POST", f"/channels/{corps.salon_id}/messages",
        json_body={"content": contenu, "allowed_mentions": autorises, "flags": 4},   # 4 : sans aperçu du lien
    )
    if reponse is None:
        logger.warning("Prévenir la mission : Discord injoignable à l'envoi")
        raise HTTPException(status_code=502, detail="Discord ne répond pas, réessayez plus tard.")
    if not 200 <= reponse.status_code < 300:
        raison = discord_rsvp._raison_discord(reponse)
        logger.warning("Prévenir la mission : message refusé (statut %s%s)", reponse.status_code, raison)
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
    logger.info("Prévenir la mission : message posté (rôle mentionné : %s)", "oui" if corps.role_id else "non")
    return {"message_id": message_id}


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
    effacés) ; ne journalise qu'un compte, jamais un nom."""
    limite = aujourd_hui - timedelta(days=JOURS_DE_GARDE)
    echus = list(
        (await db.execute(select(Depot.id).where(Depot.occ_date < limite))).scalars().all()
    )
    paires: list[tuple[str, str]] = []
    if echus:
        # Les messages Discord des travaux échus se lisent avant le `delete` : la cascade les emporte.
        paires = await _paires_des_messages(db, echus)
        await db.execute(delete(Depot).where(Depot.id.in_(echus)))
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
        "%d temporaire(s) périmé(s) effacé(s), %d fichier(s) non effacé(s), %d message(s) Discord soumis à l'effacement",
        len(echus), sans_ligne, temporaires, non_effaces, a_effacer,
    )
    return len(echus), sans_ligne
