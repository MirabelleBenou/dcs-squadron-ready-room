"""Lot « Mon agenda » (`rr-v1.3.0+63`) -- les évènements où un pilote est Présent, dans son agenda personnel
(Google, Apple, Outlook), par l'abonnement à un flux iCalendar : ni adresse mail, ni compte relié, ni envoi.

Quatre routes de pilote (`/api/agenda`, session exigée, invité refusé, jamais d'identifiant en entrée : seul le
profil du compte connecté est lu et écrit) et une route publique, `GET /agenda/{jeton}.ics`, que l'agenda de
l'utilisateur relit tout seul. Le jeton (`secrets.token_urlsafe(32)`, 43 caractères) est l'adresse : seul son
empreinte (sha256 hexadécimal) se garde (`profiles.agenda_empreinte`), le jeton en clair n'est rendu qu'une fois,
par la réponse de `POST /api/agenda`, et ne s'écrit nulle part -- ni en base, ni au journal (le journal d'accès
d'uvicorn masque le chemin : `_MasqueJeton`), ni dans une exception.

Le flux s'écrit à la main (RFC 5545) : `construire_ics` est une fonction pure ; `selectionner` lit les
présences du profil et développe les évènements par `recurrence.expand` (les exceptions comprises).
"""
from __future__ import annotations

import hashlib
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import recurrence
from app.auth import get_current_user
from app.capabilities import est_invite, is_admin
from app.config import settings
from app.db import get_db
from app.events import _load_events_and_overrides, prive_cache_pour
from app.models import Presence, Profile

logger = logging.getLogger(__name__)

router = APIRouter()

# La fenêtre du flux, en jours de l'escadre : de J-30 à J+90 (120 jours : `recurrence.check_window` l'accepte).
JOURS_AVANT = 30
JOURS_APRES = 90
# Durée d'une occurrence sans durée (minutes).
DUREE_PAR_DEFAUT_MIN = 120

_FORME_JETON = re.compile(r"[A-Za-z0-9_-]{43}")
_CHEMIN_FLUX = re.compile(r"/agenda/[A-Za-z0-9_-]{43}\.ics")
_CONTROLES = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


# --- Le journal d'accès : jamais le jeton --------------------------------------------------------------------------


class _MasqueJeton(logging.Filter):
    """Le jeton est dans le chemin : la ligne d'accès d'uvicorn (`uvicorn.access`, chemin en 3e argument) le
    porterait. Le chemin de la route publique y est réécrit `/agenda/***.ics` avant tout écrivain."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = args[:2] + (_CHEMIN_FLUX.sub("/agenda/***.ics", args[2]),) + args[3:]
        return True


logging.getLogger("uvicorn.access").addFilter(_MasqueJeton())


# --- Le jeton ------------------------------------------------------------------------------------------------------


def nouveau_jeton() -> str:
    """Un jeton neuf : 32 octets aléatoires, alphabet URL-safe (43 caractères)."""
    return secrets.token_urlsafe(32)


def empreinte(jeton: str) -> str:
    """Le sha256 hexadécimal de l'UTF-8 du jeton -- la seule chose qui se garde."""
    return hashlib.sha256(jeton.encode("utf-8")).hexdigest()


def _base() -> str:
    return settings.BASE_URL.rstrip("/")


def url_du_flux(jeton: str) -> str:
    """L'adresse du flux : `BASE_URL` sans `/` final, `/agenda/`, le jeton, `.ics`."""
    return f"{_base()}/agenda/{jeton}.ics"


def adresse_webcal(url: str) -> str:
    """La même adresse en `webcal://` (`https://` ou `http://` remplacé)."""
    return re.sub(r"^https?://", "webcal://", url)


def adresse_google(webcal: str) -> str:
    """Le lien « Ajouter à Google Agenda » : l'adresse webcal, encodée en entier."""
    return "https://calendar.google.com/calendar/r?cid=" + quote(webcal, safe="")


def lien_occurrence(event_id, occ_date: date) -> str:
    """Le lien profond d'une occurrence (la fiche de la Planche) ; vide sans `BASE_URL`."""
    base = _base()
    return f"{base}/#planif/evenement/{event_id}/{occ_date.isoformat()}" if base else ""


# --- Le flux : une fonction pure -----------------------------------------------------------------------------------


@dataclass
class OccAgenda:
    """Une occurrence à écrire dans le flux, déjà choisie et ses exceptions appliquées."""

    event_id: str
    occ_date: date
    start_at_utc: datetime
    duree_min: int | None
    titre: str
    description: str
    map_name: str | None
    peut_etre: bool
    lien: str


def _echapper(texte: str) -> str:
    """Les valeurs texte (RFC 5545 §3.3.11) : `\\`, `;` et `,` précédés d'une barre, fin de ligne en `\\n`."""
    t = _CONTROLES.sub("", texte or "")
    t = t.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    return re.sub(r"\r\n|\r|\n", "\\\\n", t)


def _plier(ligne: str) -> str:
    """Une ligne de plus de 75 octets se plie (CRLF et une espace), sans couper un caractère UTF-8 :
    75 octets au plus par ligne, l'espace de reprise comprise."""
    brut = ligne.encode("utf-8")
    if len(brut) <= 75:
        return ligne
    morceaux: list[str] = []
    debut, limite = 0, 75
    while debut < len(brut):
        fin = min(debut + limite, len(brut))
        while fin < len(brut) and (brut[fin] & 0xC0) == 0x80:   # au milieu d'un caractère : on recule à son début
            fin -= 1
        morceaux.append(brut[debut:fin].decode("utf-8"))
        debut, limite = fin, 74
    return "\r\n ".join(morceaux)


def _horodatage(d: datetime) -> str:
    return d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def construire_ics(occurrences: list[OccAgenda], maintenant: datetime, hote: str) -> str:
    """Le calendrier iCalendar des `occurrences` (triées par début) : lignes terminées par CRLF ; un flux sans
    occurrence reste un calendrier valide. `maintenant` date les `DTSTAMP` ; `hote` termine les `UID`."""
    lignes = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Squadron Ready Room//Mon agenda//FR",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:Ready Room",
        "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    stamp = _horodatage(maintenant)
    for o in sorted(occurrences, key=lambda x: (x.start_at_utc, x.event_id, x.occ_date)):
        duree = o.duree_min if o.duree_min and o.duree_min > 0 else DUREE_PAR_DEFAUT_MIN
        fin = o.start_at_utc + timedelta(minutes=duree)
        description = o.description or ""
        if o.lien:
            description = (description + "\n\n" if description else "") + o.lien
        lignes += [
            "BEGIN:VEVENT",
            f"UID:{o.event_id}-{o.occ_date.strftime('%Y%m%d')}@{hote}",
            f"DTSTAMP:{stamp}",
            f"DTSTART:{_horodatage(o.start_at_utc)}",
            f"DTEND:{_horodatage(fin)}",
            "SUMMARY:" + _echapper(("? " if o.peut_etre else "") + o.titre),
        ]
        if o.map_name:
            lignes.append("LOCATION:" + _echapper(o.map_name))
        if description:
            lignes.append("DESCRIPTION:" + _echapper(description))
        if o.lien:
            lignes.append("URL:" + o.lien)
        lignes += ["STATUS:" + ("TENTATIVE" if o.peut_etre else "CONFIRMED"), "END:VEVENT"]
    lignes.append("END:VCALENDAR")
    return "".join(_plier(l) + "\r\n" for l in lignes)


def hote_de_base() -> str:
    """L'hôte de `BASE_URL` (fin des `UID`) ; `ready-room` si l'adresse n'en porte pas."""
    return urlsplit(settings.BASE_URL).hostname or "ready-room"


# --- La sélection ---------------------------------------------------------------------------------------------------


async def selectionner(db: AsyncSession, profil: Profile, maintenant: datetime) -> list[OccAgenda]:
    """Les occurrences du flux du `profil` : ses réponses Présent (et Peut-être si `agenda_peut_etre`) des jours
    J-30 à J+90 de l'escadre ; seules les occurrences EFFECTIVES d'une date portant une réponse retenue (une
    occurrence annulée n'y est plus, une modifiée porte son patch). Un évènement privé n'y entre que si la règle
    des privés ne le cache pas à ce profil (rôles de `roles_snapshot`, administrateur par `is_admin`)."""
    aujourd_hui = maintenant.astimezone(recurrence.fuseau_reference()).date()
    du, au = aujourd_hui - timedelta(days=JOURS_AVANT), aujourd_hui + timedelta(days=JOURS_APRES)
    etats = ["present", "maybe"] if profil.agenda_peut_etre else ["present"]

    lignes = (
        await db.execute(
            select(Presence).where(
                Presence.profile_id == profil.id,
                Presence.state.in_(etats),
                Presence.occ_date >= du,
                Presence.occ_date <= au,
            )
        )
    ).scalars().all()
    etat_de: dict[tuple[UUID, date], str] = {(p.event_id, p.occ_date): p.state for p in lignes}
    if not etat_de:
        return []

    evenements, exceptions = await _load_events_and_overrides(db, du, au)
    retenus = {eid for eid, _ in etat_de}
    prive_cache: bool | None = None   # calculée une fois, seulement si un évènement privé se présente
    resultat: list[OccAgenda] = []
    for ev in evenements:
        if ev.id not in retenus:
            continue
        if ev.prive:
            if prive_cache is None:
                prive_cache = await prive_cache_pour(
                    db,
                    invite=False,
                    admin=is_admin({"id": str(profil.id)}),
                    roles=list(profil.roles_snapshot or []),
                    profile_id=profil.id,
                )
            if prive_cache:
                continue
        try:
            occurrences = recurrence.expand(ev, exceptions.get(ev.id, {}), du, au)
        except recurrence.UnsupportedRecurrenceRule:
            logger.warning("Mon agenda : règle de récurrence non supportée, évènement %s écarté", ev.id)
            continue
        for occ in occurrences:
            etat = etat_de.get((ev.id, occ.occ_date))
            if etat is None:
                continue
            resultat.append(
                OccAgenda(
                    event_id=str(ev.id),
                    occ_date=occ.occ_date,
                    start_at_utc=occ.start_at_utc,
                    duree_min=occ.duration_min,
                    titre=occ.title,
                    description=occ.description,
                    map_name=occ.map_name,
                    peut_etre=(etat == "maybe"),
                    lien=lien_occurrence(ev.id, occ.occ_date),
                )
            )
    return resultat


# --- Les routes du pilote --------------------------------------------------------------------------------------------


class AgendaIn(BaseModel):
    peut_etre: bool | None = None


class CaseIn(BaseModel):
    peut_etre: bool


async def pilote_connecte(user: dict = Depends(get_current_user)) -> dict:
    """Session exigée (401 par `get_current_user`) ; l'invité est refusé (403)."""
    if est_invite(user):
        raise HTTPException(status_code=403, detail="Réservé aux membres.")
    return user


async def _profil_du_compte(db: AsyncSession, user: dict) -> Profile:
    profil = await db.get(Profile, int(user["id"]))
    if profil is None:   # `get_current_user` garantit le profil : défense en profondeur
        raise HTTPException(status_code=404, detail="Profil introuvable.")
    return profil


def _etat(profil: Profile) -> dict:
    return {
        "actif": profil.agenda_empreinte is not None,
        "depuis": profil.agenda_le.isoformat() if profil.agenda_le else None,
        "peut_etre": bool(profil.agenda_peut_etre),
    }


@router.get("/api/agenda")
async def lire_agenda(user: dict = Depends(pilote_connecte), db: AsyncSession = Depends(get_db)) -> dict:
    return _etat(await _profil_du_compte(db, user))


@router.post("/api/agenda")
async def creer_agenda(
    response: Response,
    body: AgendaIn | None = None,
    user: dict = Depends(pilote_connecte),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Crée l'adresse, ou la remplace (l'ancienne cesse de répondre). La seule réponse qui porte le jeton."""
    profil = await _profil_du_compte(db, user)
    jeton = nouveau_jeton()
    profil.agenda_empreinte = empreinte(jeton)
    profil.agenda_le = datetime.now(timezone.utc)
    if body is not None and body.peut_etre is not None:
        profil.agenda_peut_etre = body.peut_etre
    await db.commit()
    url = url_du_flux(jeton)
    webcal = adresse_webcal(url)
    response.headers["Cache-Control"] = "no-store"
    return {**_etat(profil), "url": url, "webcal": webcal, "google": adresse_google(webcal)}


@router.put("/api/agenda")
async def regler_agenda(
    body: CaseIn, user: dict = Depends(pilote_connecte), db: AsyncSession = Depends(get_db)
) -> dict:
    """Enregistre la case « Peut-être », adresse active ou non."""
    profil = await _profil_du_compte(db, user)
    profil.agenda_peut_etre = body.peut_etre
    await db.commit()
    return _etat(profil)


@router.delete("/api/agenda", status_code=204)
async def effacer_agenda(user: dict = Depends(pilote_connecte), db: AsyncSession = Depends(get_db)) -> Response:
    """Efface l'adresse (empreinte et date) ; la case reste."""
    profil = await _profil_du_compte(db, user)
    profil.agenda_empreinte = None
    profil.agenda_le = None
    await db.commit()
    return Response(status_code=204)


# --- La route publique ------------------------------------------------------------------------------------------------


@router.api_route("/agenda/{jeton}.ics", methods=["GET", "HEAD"])
async def flux_agenda(request: Request, jeton: str, db: AsyncSession = Depends(get_db)) -> Response:
    """Le flux d'un pilote, sans session : l'adresse est le secret. Un jeton mal formé, inconnu, ou d'un profil
    archivé : 404, le même corps vide. `HEAD` : mêmes statuts et mêmes en-têtes, sans corps."""
    introuvable = Response(status_code=404)
    if not _FORME_JETON.fullmatch(jeton):
        return introuvable
    profil = (
        await db.execute(select(Profile).where(Profile.agenda_empreinte == empreinte(jeton)))
    ).scalars().first()
    if profil is None or profil.archived_at is not None:
        return introuvable
    maintenant = datetime.now(timezone.utc)
    tete = request.method == "HEAD"
    ics = "" if tete else construire_ics(await selectionner(db, profil, maintenant), maintenant, hote_de_base())
    return Response(
        content=ics.encode("utf-8"),
        headers={
            "Content-Type": "text/calendar; charset=utf-8",
            "Cache-Control": "no-cache, private",
            "Content-Disposition": 'inline; filename="ready-room.ics"',
            "X-Robots-Tag": "noindex",
            "Referrer-Policy": "no-referrer",
        },
    )
