"""Lot « Les photos des points » (rr-v2.0.1+25) : la photo qu'un pilote joint à un point du Route Planner de Mission
Plan. Elle vit dans la Ready Room ; le travail n'en porte que l'adresse.

Deux routes, montées sous `/api` à côté de celles des dépôts (`app/api.py`) :

- `POST /api/photos`          -- un membre connecté, le corps est le JPEG brut (`Content-Type` n'est pas lu) ;
- `GET  /api/photos/{sha256}` -- tout membre qui a l'adresse, jamais un invité.

La photo est toujours réécrite (`nettoyer`) : redressée, en RVB, 1 600 px de grand côté au plus, sans aucune
métadonnée ; son empreinte est celle des octets réécrits. Pas de table : le disque suffit, `<sha256>.jpg` dans
`DEPOT_STORAGE_DIR/_photos/`, 512 Mio en tout. La purge (`purger_photos`, jouée par la boucle quotidienne de
`app/discord_rsvp.py`) efface une photo que personne n'a ouverte ni renvoyée depuis 180 jours : la date du fichier
est celle de sa dernière lecture, à 24 h près. Le journal ne nomme ni pilote, ni photo, ni empreinte."""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import re
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from PIL import Image, ImageOps

from app.auth import get_current_user
from app.capabilities import est_invite
from app.config import settings
from app.defense import PLAFOND_PHOTO
from app.depots import _correspond

router = APIRouter()
logger = logging.getLogger(__name__)

PIXELS_MAX = 4096 * 4096
COTE_MAX = 1600
QUALITE = 85
QUOTA = 536_870_912  # 512 Mio
JOURS_DE_GARDE = 180
AGE_TEMPORAIRE_S = 24 * 3600
# Une lecture ne réécrit la date d'une photo que si elle a plus de cet âge.
RAFRAICHIR_APRES_S = 24 * 3600

_DOSSIER = "_photos"
_SHA256 = re.compile(r"[0-9a-f]{64}")
_NOM_DE_PHOTO = re.compile(r"[0-9a-f]{64}\.jpg")


class PhotoIllisible(Exception):
    """Les octets ne sont pas un JPEG que la Ready Room sait réécrire."""


def nettoyer(octets: bytes) -> bytes:
    """Pure. Le JPEG à garder, tiré des seuls pixels de celui qui est reçu : redressé selon l'orientation EXIF, en
    RVB, réduit à `COTE_MAX` px de grand côté (jamais agrandi), qualité `QUALITE`, sans aucune métadonnée. Lève
    `PhotoIllisible`."""
    try:
        with Image.open(io.BytesIO(octets), formats=["JPEG"]) as image:
            # Les dimensions se lisent à l'en-tête, avant tout décodage des pixels.
            largeur, hauteur = image.size
            if largeur * hauteur > PIXELS_MAX:
                raise PhotoIllisible
            image.load()
            photo = ImageOps.exif_transpose(image).convert("RGB")
        photo.thumbnail((COTE_MAX, COTE_MAX), Image.Resampling.LANCZOS)
        # `save` recopie de lui-même ce que `info` porte de la source (le commentaire, par exemple).
        photo.info.clear()
        sortie = io.BytesIO()
        photo.save(sortie, "JPEG", quality=QUALITE)
    except PhotoIllisible:
        raise
    except Exception as erreur:  # tout échec de décodage est un refus, jamais une trace
        raise PhotoIllisible from erreur
    return sortie.getvalue()


# --- Le stockage ----------------------------------------------------------------------------


def _dossier() -> Path:
    return Path(settings.DEPOT_STORAGE_DIR) / _DOSSIER


def _taille_des_photos(dossier: Path) -> int:
    """La somme des tailles des photos gardées (le quota)."""
    total = 0
    for chemin in dossier.iterdir():
        if _NOM_DE_PHOTO.fullmatch(chemin.name):
            try:
                total += chemin.stat().st_size
            except FileNotFoundError:
                pass
    return total


def _ranger(sha: str, octets: bytes) -> int:
    """Range la photo et rend le code : 201 gardée, 200 déjà là (sa date est rafraîchie), 507 plus de place. Jamais un
    fichier écrasé ; aucun temporaire laissé. Lève `OSError` quand le disque échoue."""
    dossier = _dossier()
    chemin = dossier / f"{sha}.jpg"
    if chemin.is_file():
        try:
            os.utime(chemin)
            return 200
        except FileNotFoundError:
            pass  # la purge vient de l'effacer : elle se réécrit
        except OSError:
            return 200  # la photo est gardée ; seule sa date n'a pas bougé
    dossier.mkdir(parents=True, exist_ok=True)
    if _taille_des_photos(dossier) + len(octets) > QUOTA:
        return 507
    temporaire = dossier / f".tmp-{uuid.uuid4().hex}"
    try:
        temporaire.write_bytes(octets)
        try:
            os.link(temporaire, chemin)
        except FileExistsError:
            return 200  # un envoi simultané l'a rangée
        return 201
    finally:
        try:
            temporaire.unlink(missing_ok=True)
        except OSError:
            pass  # la purge l'effacera


def _ouvrir(sha: str, avec_les_octets: bool) -> bytes | None:
    """Les octets de la photo (vides quand on ne les demande pas), ou `None` quand elle n'est pas là. La lecture
    rafraîchit sa date quand elle a plus de `RAFRAICHIR_APRES_S` ; un échec à cet endroit n'empêche pas de servir."""
    chemin = _dossier() / f"{sha}.jpg"
    try:
        date_du_fichier = chemin.stat().st_mtime
        octets = chemin.read_bytes() if avec_les_octets else b""
    except OSError:
        return None
    if time.time() - date_du_fichier > RAFRAICHIR_APRES_S:
        try:
            os.utime(chemin)
        except OSError:
            pass
    return octets


def purger_photos() -> int:
    """Efface les photos dont la date a plus de `JOURS_DE_GARDE` jours et les temporaires de plus de 24 h ; tout autre
    nom reste. Rend le compte effacé, seule chose journalisée. Dossier absent : zéro."""
    maintenant = time.time()
    effaces = 0
    try:
        fichiers = list(_dossier().iterdir())
    except FileNotFoundError:
        fichiers = []
    for chemin in fichiers:
        if _NOM_DE_PHOTO.fullmatch(chemin.name):
            age_max = JOURS_DE_GARDE * 86_400
        elif chemin.name.startswith(".tmp-"):
            age_max = AGE_TEMPORAIRE_S
        else:
            continue
        try:
            if maintenant - chemin.stat().st_mtime > age_max:
                chemin.unlink()
                effaces += 1
        except OSError:
            continue
    logger.info("Purge des photos : %d fichier(s) effacé(s)", effaces)
    return effaces


# --- Les routes -----------------------------------------------------------------------------


def _exiger_membre(user: dict) -> None:
    if est_invite(user):
        raise HTTPException(status_code=403, detail="Réservé aux membres")


@router.post("/photos")
async def recevoir_une_photo(request: Request, user: dict = Depends(get_current_user)):
    _exiger_membre(user)
    recu = bytearray()
    async for morceau in request.stream():
        recu += morceau
        if len(recu) > PLAFOND_PHOTO:
            raise HTTPException(status_code=413, detail="Photo trop lourde.")
    try:
        octets = await asyncio.to_thread(nettoyer, bytes(recu))
    except PhotoIllisible:
        raise HTTPException(status_code=422, detail="Photo illisible.")
    sha = hashlib.sha256(octets).hexdigest()
    try:
        code = await asyncio.to_thread(_ranger, sha, octets)
    except OSError:
        raise HTTPException(status_code=503, detail="Écriture de la photo impossible, réessayer.")
    if code == 507:
        raise HTTPException(status_code=507, detail="Plus de place pour les photos.")
    return JSONResponse({"sha256": sha, "type": "image/jpeg", "url": f"/api/photos/{sha}"}, status_code=code)


@router.get("/photos/{sha256}")
async def lire_une_photo(sha256: str, request: Request, user: dict = Depends(get_current_user)):
    _exiger_membre(user)
    absente = HTTPException(status_code=404, detail="Aucune photo.")
    if not _SHA256.fullmatch(sha256):
        raise absente  # jamais un chemin bâti sur autre chose que 64 hexadécimaux
    etag = f'"{sha256}"'
    inchangee = _correspond(request.headers.get("if-none-match"), etag)
    octets = await asyncio.to_thread(_ouvrir, sha256, not inchangee)
    if octets is None:
        raise absente
    entetes = {"ETag": etag, "Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"}
    if inchangee:
        return Response(status_code=304, headers=entetes)
    return Response(content=octets, media_type="image/jpeg", headers=entetes)
