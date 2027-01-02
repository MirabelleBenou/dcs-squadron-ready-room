"""Lot « La réception du .rrlog de l'agent » (`v1.0089`, `rr-agent-reception`) -- la route
que l'agent du serveur DCS (0.2.0) appelle pour envoyer un `.rrlog`.

`POST /api/agent/rrlog` vit hors de la session : seul l'authentifie l'en-tête
`Authorization: Bearer <jeton>` (R1, R2). Le jeton ne se garde que haché (sha256) ; l'App ne
fait que ranger le fichier reçu (`DEBRIEF_STORAGE_DIR/_agent/<sha256>.rrlog.gz`) et le noter
au registre `agent_rrlog`. Lot « Le moteur du Débrief lit le journal du serveur DCS »
(`rr-v1.1.0+13`) : la lecture par le Débrief suit, en tâche de fond (`lire_les_recus`). Le
contrat d'envoi est celui du §3.4 de `ag-v0.2.0` : seul le code de la réponse compte pour
l'agent.

Lot « Les parties d'un enregistrement coupé complètent la session » (`rr-v1.2.0+5`) : la ligne
`H` du format v5 dit `enregistrement` et `partie` (écrits au registre à la réception) ; une partie
n >= 2 attend, à la lecture, que la partie n - 1 de son enregistrement soit lue
(`ATTENTE_PARTIE_S`), puis le moteur la rattache (`engine._ingest_rrlog_sous_verrou`).

Lot « Le calque Battleground » (`rr-v1.3.0+20`) : `POST /api/agent/battleground`, sur le même jeton, reçoit
le dernier calque de dessins de Battleground (`dcs-layers-v1`, un seul calque) et le garde -- une ligne, jamais
d'historique (`agent_calque`) ; le corps n'est pas de confiance, l'App revérifie son format.

Lot « Les images du calque Battleground » (`rr-v1.3.0+43`) : l'agent (`RRA-V1.5.0`) joint à chaque objet les empreintes
des images de Battleground (`images`) ; l'App répond au calque par celles qui lui manquent (`images_manquantes`), les
reçoit une à une (`POST /api/agent/battleground/images`), les range sur le disque (`_battleground/`, hors des
sauvegardes), ne garde que celles du dernier calque (24 h de grâce) et les sert avec lui (`app.api`).

Lot « L'état du serveur DCS » (`rr-v2.0.1+1`) : `POST /api/agent/etat`, sur le même jeton, reçoit l'état des instances (64 Kio
au plus) ; le canal des ordres lit l'en-tête `X-RR-Agent-Etat` (rien n'a changé). La validation et la vue sont dans
`app.agent_etat`.

Lot « Le diagnostic de l'agent » (migration 0070) : `POST /api/agent/diagnostic`, sur le même jeton, reçoit un rapport texte
(256 Kio au plus), gardé par serveur (`app.agent_rapport`) ; le canal des ordres garde l'en-tête `X-RR-Agent-Ordres`.

Lot « Les ordres à l'agent » (`rr-v1.3.0+60`) : le canal d'ordres, sur le même jeton -- `GET /api/agent/ordres` remet à
l'agent les ordres que le Centre a posés (il attend quelques secondes un ordre à venir, sans tenir de connexion à la base),
`POST /api/agent/ordres/{id}` en reçoit le résultat. La file et ses délais sont dans `app.agent_ordres`.

Lot « Plusieurs serveurs DCS » (migration 0069) : un jeton, une version désignée et une file d'ordres par serveur
(`agent_serveur`) ; chaque route de l'agent sert le serveur de son jeton, et le calque Battleground vient du seul serveur qui
le fournit.

Lot « Piloter les missions : le socle » (migration 0071) : `POST /api/agent/missions`, sur le même jeton, reçoit la liste
des missions d'une instance (64 Kio au plus) ; le canal des ordres remet les ordres de mission et accepte leur `en-cours`.
La liste et ce que vérifie la pose sont dans `app.agent_missions`.

Ce module sert aussi les routes du Centre (`app.command.api`) : fabrication et empreinte
du jeton, les serveurs et leur jeton actif.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
import unicodedata
import uuid
import zlib
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import agent_etat, agent_machine, agent_missions, agent_ordres, agent_rapport, taches
from app.config import settings
from app.db import AsyncSessionLocal, get_db
from app.debrief import engine as debrief_engine
from app.defense import PLAFOND_AGENT, PLAFOND_CALQUE, PLAFOND_IMAGE
from app.models import AgentCalque, AgentJeton, AgentRrlog, AgentServeur, AgentVersionDesignee

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/agent")

PLAFOND_AGENT_DECOMPRESSE = 134_217_728  # 128 Mio

_PREFIXE_JETON = "rra_"
_FORME_AUTORISATION = re.compile("^Bearer (" + re.escape(_PREFIXE_JETON) + "[A-Za-z0-9_-]{1,128})$")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ENTIER = re.compile(r"[0-9]{1,9}")
_ENTIER_SIGNE = re.compile(r"-?[0-9]{1,9}")
_POURCENT_MAL_FORME = re.compile(r"%(?![0-9A-Fa-f]{2})")
_TETE_MAX = 65_536  # la première ligne doit tenir dans ces octets
_PAS_DECOMPRESSION = 1_048_576  # `max_length` d'un appel de décompression
_DOSSIER = "_agent"
# Lot `rr-v1.2.0+5` (règle 4) : au-delà de ce délai après sa réception (6 heures), une partie n >= 2 dont
# la partie n - 1 n'est toujours pas lue est lue seule : une session neuve.
ATTENTE_PARTIE_S = 21600


# --- Le jeton ------------------------------------------------------------------


def empreinte_jeton(jeton: str) -> str:
    """L'empreinte (sha256 hexadécimal) d'un jeton : la seule chose qui se garde."""
    return hashlib.sha256(jeton.encode("utf-8")).hexdigest()


def nouveau_jeton() -> tuple[str, str]:
    """`(jeton en clair, empreinte)` : 32 octets aléatoires, préfixés. Le clair n'est
    rendu qu'à la réponse de l'émission."""
    clair = _PREFIXE_JETON + secrets.token_urlsafe(32)
    return clair, empreinte_jeton(clair)


# Lot « Plusieurs serveurs DCS » : le nom du serveur que la Ready Room crée d'elle-même.
NOM_SERVEUR_DEFAUT = "Serveur DCS"

# Lot « La réception du .rrlog de l'agent », addendum 2 (A5) : le verrou de transaction qui sérialise les
# émissions de jeton -- un seul jeton actif, même si deux émissions partent ensemble. Lot « Plusieurs serveurs DCS » : les
# gestes sur les serveurs (ajouter, renommer, retirer, choisir le calque), la pose d'un ordre et la désignation d'une
# version le prennent aussi.
VERROU_JETON = 5_240_177_103


async def verrouiller_emission(db: AsyncSession) -> None:
    """Prend le verrou de transaction des émissions (relâché au `commit` ou au `rollback`)."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:cle)"), {"cle": VERROU_JETON})


def _refus_jeton() -> JSONResponse:
    return JSONResponse({"detail": "Jeton refusé."}, status_code=401)


def _refus(code: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=code)


async def _jetons_actifs(db: AsyncSession) -> list[AgentJeton]:
    """Les jetons non révoqués (un par serveur au plus, par construction), dans l'ordre des serveurs."""
    return list(
        (
            await db.execute(
                select(AgentJeton).where(AgentJeton.revoque_le.is_(None)).order_by(AgentJeton.serveur_id)
            )
        ).scalars().all()
    )


# --- Les serveurs ------------------------------------------------------------------
# Lot « Plusieurs serveurs DCS ».


async def serveurs(db: AsyncSession) -> list[AgentServeur]:
    """Les serveurs non retirés, par `id` (le premier est le plus ancien)."""
    return list(
        (
            await db.execute(select(AgentServeur).where(AgentServeur.retire_le.is_(None)).order_by(AgentServeur.id))
        ).scalars().all()
    )


async def objet_du_geste(db: AsyncSession, serveur: AgentServeur | None, objet: str | None = None) -> str | None:
    """L'objet du journal pour le geste d'un serveur : à partir de deux serveurs, il finit par ` · <nom>` (ou est le nom) ;
    à un seul, il ne change pas."""
    if serveur is None or len(await serveurs(db)) < 2:
        return objet
    return serveur.nom if objet is None else f"{objet} · {serveur.nom}"


async def annuaire(db: AsyncSession) -> tuple[list[AgentServeur], dict[int, AgentServeur]]:
    """En une requête : tous les serveurs, retirés compris, par `id`, et le serveur de chaque jeton (`{jeton_id: serveur}`).
    Le Centre y lit le nom que portent les fichiers reçus et les ordres."""
    lignes = (
        await db.execute(
            select(AgentServeur, AgentJeton.id)
            .outerjoin(AgentJeton, AgentJeton.serveur_id == AgentServeur.id)
            .order_by(AgentServeur.id)
        )
    ).all()
    tous: dict[int, AgentServeur] = {}
    du_jeton: dict[int, AgentServeur] = {}
    for serveur, jeton_id in lignes:
        tous[serveur.id] = serveur
        if jeton_id is not None:
            du_jeton[jeton_id] = serveur
    return list(tous.values()), du_jeton


async def jeton_actif(db: AsyncSession, serveur_id: int) -> AgentJeton | None:
    """Le jeton actif d'un serveur, ou `None`."""
    return next((j for j in await _jetons_actifs(db) if j.serveur_id == serveur_id), None)


async def _serveur_du_jeton(db: AsyncSession, jeton_id: int) -> int | None:
    """L'identifiant du serveur d'un jeton encore actif, ou `None`. Un entier, lu avant tout `rollback`."""
    return next((j.serveur_id for j in await _jetons_actifs(db) if j.id == jeton_id), None)


async def _vient_du_serveur_du_calque(db: AsyncSession, jeton_id: int) -> bool:
    """Vrai quand le serveur de ce jeton est celui qui fournit le calque Battleground."""
    serveur_id = await _serveur_du_jeton(db, jeton_id)
    return any(s.id == serveur_id and s.fournit_calque for s in await serveurs(db))


def _refus_autre_serveur() -> JSONResponse:
    return _refus(403, "Calque fourni par un autre serveur.")


async def _jeton_accepte(db: AsyncSession, autorisation: str | None) -> int | None:
    """L'identifiant du jeton actif que porte l'en-tête, ou `None` : absent, d'une autre forme,
    inconnu ou révoqué. Comparé sur l'empreinte, à temps constant."""
    if not autorisation:
        return None
    forme = _FORME_AUTORISATION.match(autorisation)
    if forme is None:
        return None
    calculee = empreinte_jeton(forme.group(1)).encode("ascii")
    trouve = None
    for jeton in await _jetons_actifs(db):
        if hmac.compare_digest(str(jeton.empreinte).encode("ascii", "replace"), calculee):
            trouve = jeton.id
    return trouve


# --- Les en-têtes ----------------------------------------------------------------


def nom_de_fichier(brut: str | None) -> str | None:
    """Le nom décodé de `X-RR-Fichier`, ou `None` s'il est refusé : absent ou vide, pourcent mal
    formé, UTF-8 invalide, plus de 255 caractères, ou contenant `/`, `\\` ou un caractère de
    contrôle."""
    if not brut or not brut.isascii():
        return None    # des octets bruts non encodés en pourcent : refusé
    if _POURCENT_MAL_FORME.search(brut):
        return None
    try:
        nom = unquote(brut, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        return None
    if not nom or len(nom) > 255 or "/" in nom or "\\" in nom:
        return None
    if any(unicodedata.category(c) == "Cc" for c in nom):
        return None
    return nom


def champs_de_la_ligne_h(ligne: bytes) -> dict | None:
    """Les champs que dit la première ligne (`H` ⇥ `rrlog` ⇥ entier ⇥ version de l'agent ⇥ mission ⇥
    théâtre ⇥ date de mission ⇥ heure de départ ⇥ départ réel), ou `None` si ce n'est pas
    une ligne `H` de `rrlog`, ou si elle porte un caractère de contrôle autre que la tabulation. Un champ manquant ou vide reste `None`."""
    try:
        texte = ligne.rstrip(b"\r").decode("utf-8")
    except UnicodeDecodeError:
        return None
    # Aucun caractère de contrôle autre que la tabulation : un `\x00` ferait échouer l'écriture en base.
    if any(unicodedata.category(c) == "Cc" and c != "\t" for c in texte):
        return None
    champs = texte.split("\t")
    if len(champs) < 3 or champs[0] != "H" or champs[1] != "rrlog" or not _ENTIER.fullmatch(champs[2]):
        return None

    def lire(i: int) -> str | None:
        return (champs[i] or None) if i < len(champs) else None

    return {
        "format": int(champs[2]),
        "agent_version": lire(3),
        "mission": lire(4),
        "theatre": lire(5),
        "date_mission": lire(6),
        "depart_reel": lire(8),
        # Lot `rr-v1.2.0+5` : v5, champs 10 et 11 -- l'enregistrement, et la partie (entier, sinon `None` ;
        # jamais un refus).
        "enregistrement": lire(9),
        "partie": int(champs[10]) if len(champs) > 10 and _ENTIER.fullmatch(champs[10]) else None,
    }


# --- Le registre ------------------------------------------------------------------


async def _recu_par_sha(db: AsyncSession, sha: str) -> AgentRrlog | None:
    return (await db.execute(select(AgentRrlog).where(AgentRrlog.sha256 == sha))).scalars().first()


async def _poser_dernier_envoi(db: AsyncSession, jeton_id: int, quand: datetime) -> None:
    """R6 : le dernier envoi du jeton, à l'heure du serveur (UTC)."""
    await db.execute(update(AgentJeton).where(AgentJeton.id == jeton_id).values(dernier_envoi_le=quand))


def _retirer(chemin: Path | None) -> None:
    if chemin is not None:
        try:
            chemin.unlink()
        except FileNotFoundError:
            pass


class _Refus(Exception):
    """Un refus de la lecture du corps : le code et le `detail`."""

    def __init__(self, code: int, detail: str):
        self.code = code
        self.detail = detail


async def _lire_le_corps(request: Request, temporaire: Path) -> tuple[str, int, int, bytes]:
    """Lit le corps par morceaux : range le gzip tel que reçu dans `temporaire`, le décompresse au fil de
    la lecture (`max_length` à chaque appel : jamais plus de 128 Mio, jamais tout en mémoire) et calcule le
    sha256 du flux décompressé. Rend `(sha256, taille_gz, taille, tête)` -- `tête` : les premiers
    octets décompressés. Lève `_Refus` : 413 au-delà d'un plafond, 422 pour un gzip invalide ou tronqué."""
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    sha = hashlib.sha256()
    taille_gz = 0
    taille = 0
    tete = b""
    with open(temporaire, "wb") as sortie:
        async for morceau in request.stream():
            if not morceau:
                continue
            taille_gz += len(morceau)
            if taille_gz > PLAFOND_AGENT:
                raise _Refus(413, "Requête trop volumineuse.")
            sortie.write(morceau)
            restant = bytes(morceau)
            while restant:
                # `max_length` : au plus 1 Mio par appel, et jamais plus que ce que le plafond laisse
                # (plus un octet pour voir qu'il est dépassé) : une bombe ne tient jamais en mémoire.
                avant = len(restant)
                try:
                    sorti = decomp.decompress(
                        restant, min(PLAFOND_AGENT_DECOMPRESSE - taille + 1, _PAS_DECOMPRESSION)
                    )
                except zlib.error:
                    raise _Refus(422, "Fichier gzip invalide.") from None
                taille += len(sorti)
                if taille > PLAFOND_AGENT_DECOMPRESSE:
                    raise _Refus(413, "Fichier décompressé trop volumineux.")
                sha.update(sorti)
                if len(tete) < _TETE_MAX:
                    tete += sorti[: _TETE_MAX - len(tete)]
                restant = decomp.unconsumed_tail
                if decomp.eof:
                    break
                if not sorti and len(restant) >= avant:
                    raise _Refus(422, "Fichier gzip invalide.")  # aucun progrès : pas un gzip
            if decomp.eof and (decomp.unused_data or restant):
                raise _Refus(422, "Fichier gzip invalide.")
    if not decomp.eof:
        raise _Refus(422, "Fichier gzip tronqué.")
    if decomp.unused_data:
        raise _Refus(422, "Fichier gzip invalide.")
    return sha.hexdigest(), taille_gz, taille, tete


async def _retirer_si_orphelin(db: AsyncSession, sha: str, final: Path) -> None:
    """Retire le fichier rangé par cette requête, SEULEMENT si aucune ligne du registre ne porte ce sha256 (relu
    après le rollback). Si la relecture échoue, le fichier reste : mieux vaut un orphelin que le fichier d'un autre."""
    try:
        if await _recu_par_sha(db, sha) is None:
            _retirer(final)
    except Exception:
        pass


@router.post("/rrlog")
async def recevoir_rrlog(request: Request, db: AsyncSession = Depends(get_db)):
    """R1 à R6 : reçoit un `.rrlog` gzip de l'agent. 401 sans lire le corps ; puis les en-têtes (422) ; puis le
    corps (413 · 422) ; déjà reçu : 200 ; reçu : 201."""
    # R2 : le jeton d'abord, avant toute lecture du corps.
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    # Addendum 2 (A3) : la transaction de lecture se clôt ; la connexion ne reste pas prise pendant l'envoi.
    await db.rollback()

    # R3 : les en-têtes.
    fichier = nom_de_fichier(request.headers.get("x-rr-fichier"))
    if fichier is None:
        return _refus(422, "En-tête X-RR-Fichier absent ou invalide.")
    sha_annonce = request.headers.get("x-rr-sha256")
    if sha_annonce is None or not _SHA256.fullmatch(sha_annonce):
        return _refus(422, "En-tête X-RR-Sha256 absent ou invalide.")

    dossier = Path(settings.DEBRIEF_STORAGE_DIR) / _DOSSIER
    dossier.mkdir(parents=True, exist_ok=True)
    temporaire = dossier / (".tmp-" + uuid.uuid4().hex)
    final: Path | None = None
    cree = False       # le fichier rangé l'a été par CETTE requête
    sha = ""
    try:
        try:
            sha, taille_gz, taille, tete = await _lire_le_corps(request, temporaire)
        except _Refus as refus:
            return _refus(refus.code, refus.detail)
        if sha != sha_annonce:
            return _refus(422, "Le sha256 ne correspond pas au fichier.")
        premiere = tete.split(b"\n", 1)[0]
        if b"\n" not in tete and taille > _TETE_MAX:
            return _refus(422, "Première ligne illisible.")
        champs = champs_de_la_ligne_h(premiere)
        if champs is None:
            return _refus(422, "Première ligne : ce n'est pas un rrlog.")

        # Addendum 2 (A3) : avant l'écriture, le jeton est relu et doit être encore actif.
        if jeton_id not in [j.id for j in await _jetons_actifs(db)]:
            await db.rollback()
            return _refus_jeton()

        maintenant = datetime.now(timezone.utc)
        final = dossier / (sha + ".rrlog.gz")
        try:
            # R4 : déjà reçu.
            if await _recu_par_sha(db, sha) is not None:
                await _poser_dernier_envoi(db, jeton_id, maintenant)
                await db.commit()
                final = None
                return JSONResponse({"statut": "deja_recu"}, status_code=200)

            # R5 : reçu. Le gzip tel que reçu -- jamais d'écrasement d'un fichier déjà rangé --, puis la ligne
            # au registre. Toute l'écriture en base est dans ce `try` : l'`INSERT` part au `flush`.
            try:
                os.link(temporaire, final)
                cree = True
            except FileExistsError:
                cree = False
            db.add(
                AgentRrlog(
                    sha256=sha, fichier=fichier, chemin=f"{_DOSSIER}/{sha}.rrlog.gz",
                    taille_gz=taille_gz, taille=taille, recu_le=maintenant, jeton_id=jeton_id,
                    etat="en_attente", **champs,
                )
            )
            await db.flush()
            await _poser_dernier_envoi(db, jeton_id, maintenant)
            await db.commit()
            # Lot « Le moteur du Débrief lit le journal du serveur DCS » (R6) : la lecture, en
            # tâche de fond ; la réponse à l'agent ne change pas.
            _lancer_la_lecture()
            return JSONResponse({"statut": "recu"}, status_code=201)
        except IntegrityError:
            # Deux envois du même fichier : la contrainte d'unicité tranche, le perdant rend 200. Le fichier rangé
            # reste : la ligne du gagnant le porte. Une autre violation d'intégrité n'est pas un doublon.
            await db.rollback()
            if await _recu_par_sha(db, sha) is None:
                raise
            await _poser_dernier_envoi(db, jeton_id, maintenant)
            await db.commit()
            return JSONResponse({"statut": "deja_recu"}, status_code=200)
    except BaseException:
        # L'écriture en base a échoué : le fichier rangé par cette requête n'est retiré que si aucune ligne du
        # registre ne le porte.
        if cree and final is not None:
            try:
                await db.rollback()
            except Exception:
                pass
            await _retirer_si_orphelin(db, sha, final)
        raise
    finally:
        _retirer(temporaire)


# --- Le calque Battleground ----------------------------------------------------------------
# Lot « Le calque Battleground » (`rr-v1.3.0+20`) : l'agent (`RRA-V1.4.0`) envoie toutes les 5 minutes le calque des
# dessins de Battleground de la coalition de l'escadre (`dcs-layers-v1`, un seul calque, gzip). L'App garde le
# dernier reçu, sans historique, et le sert aux membres (`GET /api/calques/battleground`, `app.api`).

_IGNORES = re.compile(r"[0-9]{1,4}")
CALQUE_OBJETS_MAX = 2_000
_TYPES_OBJET = ("point", "zone", "circle")
_CLES_INTERDITES = ("side", "avatar")


async def _lire_le_calque(request: Request) -> bytes:
    """Lot « Le calque Battleground » : lit le corps gzip en mémoire, par morceaux, et rend le JSON décompressé. Mêmes
    gardes que `_lire_le_corps` : au plus `PLAFOND_CALQUE` octets gzip (413), décompression par `max_length` à
    chaque appel et jamais plus de `PLAFOND_CALQUE` octets décompressés (413) ; un gzip invalide, tronqué ou suivi
    de données : 422. Lève `_Refus`."""
    decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
    taille_gz = 0
    sortie = bytearray()
    async for morceau in request.stream():
        if not morceau:
            continue
        taille_gz += len(morceau)
        if taille_gz > PLAFOND_CALQUE:
            raise _Refus(413, "Requête trop volumineuse.")
        restant = bytes(morceau)
        while restant:
            avant = len(restant)
            try:
                # Au plus ce que le plafond laisse, plus un octet pour voir qu'il est dépassé.
                sorti = decomp.decompress(restant, min(PLAFOND_CALQUE - len(sortie) + 1, _PAS_DECOMPRESSION))
            except zlib.error:
                raise _Refus(422, "Fichier gzip invalide.") from None
            sortie += sorti
            if len(sortie) > PLAFOND_CALQUE:
                raise _Refus(413, "Calque décompressé trop volumineux.")
            restant = decomp.unconsumed_tail
            if decomp.eof:
                break
            if not sorti and len(restant) >= avant:
                raise _Refus(422, "Fichier gzip invalide.")  # aucun progrès : pas un gzip
        if decomp.eof and (decomp.unused_data or restant):
            raise _Refus(422, "Fichier gzip invalide.")
    if not decomp.eof:
        raise _Refus(422, "Fichier gzip tronqué.")
    if decomp.unused_data:
        raise _Refus(422, "Fichier gzip invalide.")
    return bytes(sortie)


def _refuser_constante(constante: str):
    raise ValueError(f"constante JSON refusée : {constante}")


def _porte_une_cle_interdite(valeur) -> bool:
    """Vrai si une clé `side` ou `avatar` figure dans `valeur`, à quelque profondeur que ce soit (parcours à pile,
    sans récursion : la profondeur du JSON ne borne pas l'interpréteur)."""
    pile = [valeur]
    while pile:
        courant = pile.pop()
        if isinstance(courant, dict):
            if any(cle in courant for cle in _CLES_INTERDITES):
                return True
            pile.extend(courant.values())
        elif isinstance(courant, list):
            pile.extend(courant)
    return False


def valider_calque(octets: bytes) -> tuple[str, int]:
    """Le format d'un calque reçu (`dcs-layers-v1`, un seul calque `battleground-…`) : rend `(serveur, nombre d'objets)`
    ou lève `ValueError`. Fonction pure : le corps n'est pas de confiance. UTF-8 strict, ni `NaN` ni `Infinity` ;
    `format`, `layers` (exactement un calque : `id`, `source.kind`, `source.server`, `source.updated` en UTC, `items`
    de 2 000 objets au plus, chacun un dictionnaire de `type` `point`, `zone` ou `circle`) ; jamais de clé `side` ni
    `avatar` (la coalition de l'escadre est filtrée chez l'agent : une fuite est la règle n° 1). Les champs des objets
    ne se vérifient pas : le lecteur (Mission Plan) est tolérant -- sauf `images`, facultative : une liste de 10
    éléments au plus, chacun exactement `sha256` et `type` (jamais une `url`, que seule l'App pose)."""
    try:
        doc = json.loads(octets.decode("utf-8"), parse_constant=_refuser_constante)
    except RecursionError:
        raise ValueError("JSON trop profond") from None
    if not isinstance(doc, dict) or doc.get("format") != "dcs-layers-v1":
        raise ValueError("format")
    couches = doc.get("layers")
    if not isinstance(couches, list) or len(couches) != 1 or not isinstance(couches[0], dict):
        raise ValueError("layers")
    calque = couches[0]
    ident = calque.get("id")
    if not isinstance(ident, str) or not ident.startswith("battleground-") or len(ident) > 200:
        raise ValueError("id")
    source = calque.get("source")
    if not isinstance(source, dict) or source.get("kind") != "battleground":
        raise ValueError("source")
    serveur = source.get("server")
    if not isinstance(serveur, str) or not serveur or len(serveur) > 200:
        raise ValueError("source.server")
    # `serveur` s'écrit en base (texte) : ni octet nul ni caractère de contrôle, ni demi-substitut (`\ud800`) que
    # l'UTF-8 ne sait pas encoder -- `UnicodeEncodeError` est une `ValueError`. `contenu`, lui, est le JSON brut,
    # décodé en UTF-8 strict : il ne porte que les échappements.
    if any(unicodedata.category(c) == "Cc" for c in serveur):
        raise ValueError("source.server")
    serveur.encode("utf-8")
    maj = source.get("updated")
    if not isinstance(maj, str) or not maj.endswith("Z"):
        raise ValueError("source.updated")
    datetime.fromisoformat(maj[:-1] + "+00:00")      # `ValueError` si illisible
    objets = calque.get("items")
    if not isinstance(objets, list) or len(objets) > CALQUE_OBJETS_MAX:
        raise ValueError("items")
    for objet in objets:
        if not isinstance(objet, dict) or not isinstance(objet.get("type"), str) or objet["type"] not in _TYPES_OBJET:
            raise ValueError("items.type")
        if "images" in objet and not _images_valides(objet["images"]):
            raise ValueError("items.images")
    if _porte_une_cle_interdite(doc):
        raise ValueError("clé interdite")
    return serveur, len(objets)


def _images_valides(images) -> bool:
    """Lot « Les images du calque Battleground » : la clé `images` d'un objet -- une liste de 10 éléments au plus,
    chacun un dictionnaire d'exactement deux clés, `sha256` (64 hexadécimaux minuscules) et `type` (l'un des quatre
    types d'image que l'App garde)."""
    if not isinstance(images, list) or len(images) > IMAGES_PAR_OBJET_MAX:
        return False
    for image in images:
        if not isinstance(image, dict) or set(image) != {"sha256", "type"}:
            return False
        empreinte, type_ = image["sha256"], image["type"]
        if not isinstance(empreinte, str) or not _SHA256.fullmatch(empreinte):
            return False
        if not isinstance(type_, str) or type_ not in _TYPES_IMAGE.values():
            return False
    return True


async def _ecrire_le_calque(
    db: AsyncSession, jeton_id: int, sha: str, contenu: str, serveur: str, objets: int, ignores: int
) -> int:
    """Range le calque reçu, sûr en concurrence : la ligne unique (`id = 1`) se lit sous verrou ; sans ligne, elle
    s'insère (`201`) -- si un envoi simultané l'a insérée entre-temps, la contrainte tranche et celui qui perd reprend
    en mise à jour ; même `sha256`, seuls `recu_le`, `ignores` et `jeton_id` bougent (`200`) ; sinon tout est remplacé
    (`201`). Rend le code de la réponse -- `503` si l'écriture échoue deux fois sur une contrainte (panne passagère,
    reprise par l'agent au passage suivant, jamais un `500`). `agent_jeton.dernier_envoi_le` ne bouge pas."""
    for _ in (1, 2):
        maintenant = datetime.now(timezone.utc)
        ligne = (
            await db.execute(select(AgentCalque).where(AgentCalque.id == 1).with_for_update())
        ).scalars().first()
        try:
            if ligne is None:
                db.add(
                    AgentCalque(
                        id=1, jeton_id=jeton_id, sha256=sha, contenu=contenu, serveur=serveur, objets=objets,
                        ignores=ignores, recu_le=maintenant, change_le=maintenant,
                    )
                )
                await db.flush()
                await db.commit()
                return 201
            ligne.jeton_id = jeton_id
            ligne.recu_le = maintenant
            ligne.ignores = ignores
            if ligne.sha256 == sha:
                await db.commit()
                return 200
            ligne.sha256 = sha
            ligne.contenu = contenu
            ligne.serveur = serveur
            ligne.objets = objets
            ligne.change_le = maintenant
            await db.commit()
            return 201
        except IntegrityError:
            await db.rollback()
    return 503


@router.post("/battleground")
async def recevoir_le_calque(request: Request, db: AsyncSession = Depends(get_db)):
    """Lot « Le calque Battleground » : reçoit le calque gzip de l'agent. Dans l'ordre : le jeton, avant toute lecture
    du corps (401) ; le réglage `BATTLEGROUND_LAYER_ENABLED` (403, corps non lu) ; le serveur du jeton, seul à fournir le
    calque (403, corps non lu) ; les en-têtes `X-RR-Sha256` et
    `X-RR-Calque-Ignores` (422) ; le corps (413 · 422) ; le sha256 (422) ; le format (422) ; le jeton relu
    avant l'écriture (401), et avec lui la source du calque (403) ; puis `201` reçu et changé, `200` inchangé, `503` si
    l'écriture échoue deux fois. Rien du contenu au journal. Lot « Les images du calque Battleground » : la réponse porte aussi `images_manquantes`, les
    images citées par le calque que l'App ne détient pas (liste vide permise)."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    if not settings.BATTLEGROUND_LAYER_ENABLED:
        return _refus(403, "Calque non activé.")
    if not await _vient_du_serveur_du_calque(db, jeton_id):
        return _refus_autre_serveur()
    await db.rollback()

    sha_annonce = request.headers.get("x-rr-sha256")
    if sha_annonce is None or not _SHA256.fullmatch(sha_annonce):
        return _refus(422, "En-tête X-RR-Sha256 absent ou invalide.")
    brut_ignores = request.headers.get("x-rr-calque-ignores")
    if brut_ignores is None:
        ignores = 0
    elif _IGNORES.fullmatch(brut_ignores) and int(brut_ignores) <= CALQUE_OBJETS_MAX:
        ignores = int(brut_ignores)
    else:
        return _refus(422, "En-tête X-RR-Calque-Ignores invalide.")

    try:
        octets = await _lire_le_calque(request)
    except _Refus as refus:
        return _refus(refus.code, refus.detail)
    sha = hashlib.sha256(octets).hexdigest()
    if sha != sha_annonce:
        return _refus(422, "Le sha256 ne correspond pas au calque.")
    try:
        serveur, objets = valider_calque(octets)
    except ValueError:
        return _refus(422, "Calque hors format.")

    # Comme `rrlog` : avant l'écriture, le jeton est relu et doit être encore actif.
    if jeton_id not in [j.id for j in await _jetons_actifs(db)]:
        await db.rollback()
        return _refus_jeton()
    # Lot « Plusieurs serveurs DCS » : la source du calque est relue avec lui.
    if not await _vient_du_serveur_du_calque(db, jeton_id):
        await db.rollback()
        return _refus_autre_serveur()
    contenu = octets.decode("utf-8")
    code = await _ecrire_le_calque(db, jeton_id, sha, contenu, serveur, objets, ignores)
    if code == 503:
        return _refus(503, "Écriture du calque impossible, réessayer.")
    # Lot « Les images du calque Battleground » : l'entretien du dossier des images (au fil des envois du calque),
    # puis la réponse dit à l'agent lesquelles des images citées manquent.
    citees = images_citees(contenu)
    _entretenir_les_images(citees)
    detenues = images_detenues()          # une seule lecture du dossier, après l'entretien
    manquantes = [empreinte for empreinte in citees if empreinte not in detenues]
    return JSONResponse(
        {"statut": "recu" if code == 201 else "inchange", "images_manquantes": manquantes}, status_code=code
    )


# --- Les images du calque Battleground ------------------------------------------------------
# Lot « Les images du calque Battleground » (`rr-v1.3.0+43`) : l'App garde et sert les images que l'agent
# (`RRA-V1.5.0`) joint aux objets du calque. Pas de table : le disque suffit -- une image est « détenue » quand son
# fichier existe, « citée » quand le dernier calque (`agent_calque.contenu`) porte son empreinte, et le quota est la
# somme des tailles du dossier. Le dossier `_battleground/` vit sur le volume du Débrief, hors des sauvegardes.

IMAGES_PAR_OBJET_MAX = 10
IMAGES_QUOTA = 268_435_456  # 256 Mio
IMAGE_GRACE_S = 86_400  # 24 h
_DOSSIER_IMAGES = "_battleground"
_TYPES_IMAGE = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
_TEMPORAIRE_AGE_S = 3_600  # un `.tmp-*` plus vieux qu'une heure est un reste d'envoi interrompu


def _dossier_images() -> Path:
    return Path(settings.DEBRIEF_STORAGE_DIR) / _DOSSIER_IMAGES


def type_aux_premiers_octets(octets: bytes) -> str | None:
    """L'extension (`png`, `jpg`, `gif` ou `webp`) que disent les premiers octets, ou `None` (un SVG, un texte, tout
    le reste). Le type se relit toujours ainsi : jamais l'en-tête `Content-Type` ni le `type` du calque."""
    if octets.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if octets.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if octets.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    if octets[:4] == b"RIFF" and octets[8:12] == b"WEBP":
        return "webp"
    return None


def images_citees(contenu: str) -> list[str]:
    """Les `sha256` des `images` de tous les objets du calque, dans l'ordre du calque, sans doublon. Un contenu
    illisible n'en cite aucune ; une entrée d'une forme que le format n'admet pas (une ligne plus ancienne que la règle)
    est ignorée."""
    try:
        doc = json.loads(contenu)
    except (ValueError, RecursionError):
        return []
    vues: dict[str, None] = {}
    couches = doc.get("layers") if isinstance(doc, dict) else None
    for couche in couches if isinstance(couches, list) else ():
        objets = couche.get("items") if isinstance(couche, dict) else None
        for objet in objets if isinstance(objets, list) else ():
            images = objet.get("images") if isinstance(objet, dict) else None
            for image in images if isinstance(images, list) else ():
                empreinte = image.get("sha256") if isinstance(image, dict) else None
                if isinstance(empreinte, str) and _SHA256.fullmatch(empreinte):
                    vues.setdefault(empreinte)
    return list(vues)


def image_detenue(sha: str) -> Path | None:
    """Le fichier `<sha>.<ext>` de l'image détenue (la première extension qui existe), sinon `None`. N'échoue jamais :
    une `OSError` (droits, disque) rend `None`."""
    if not _SHA256.fullmatch(sha):
        return None          # jamais un chemin bâti sur autre chose que 64 hexadécimaux
    dossier = _dossier_images()
    try:
        for extension in _TYPES_IMAGE:
            chemin = dossier / f"{sha}.{extension}"
            if chemin.is_file():
                return chemin
    except OSError:
        return None
    return None


def images_detenues() -> dict[str, Path]:
    """Les images détenues en une seule lecture du dossier : l'empreinte vers le chemin, pour les seuls noms
    `<64 hexadécimaux>.<extension de _TYPES_IMAGE>`. Dossier absent ou `OSError` : `{}`."""
    detenues: dict[str, Path] = {}
    try:
        for chemin in _dossier_images().iterdir():
            empreinte, point, extension = chemin.name.partition(".")
            if point and extension in _TYPES_IMAGE and _SHA256.fullmatch(empreinte):
                detenues[empreinte] = chemin
    except OSError:
        return {}
    return detenues


def _entretenir_les_images(citees: list[str]) -> None:
    """Dans le dossier : rafraîchit la date de chaque image citée détenue ; efface chaque image non citée dont la date
    a plus de `IMAGE_GRACE_S` ; efface chaque `.tmp-*` de plus d'une heure. Toute `OSError` est avalée -- l'entretien ne
    fait jamais échouer un envoi --, et rien ne va au journal."""
    gardees = set(citees)
    maintenant = time.time()
    try:
        fichiers = list(_dossier_images().iterdir())
    except OSError:
        return
    for chemin in fichiers:
        try:
            nom = chemin.name
            if nom.startswith(".tmp-"):
                if maintenant - chemin.stat().st_mtime > _TEMPORAIRE_AGE_S:
                    chemin.unlink()
                continue
            empreinte, point, extension = nom.partition(".")
            if not point or extension not in _TYPES_IMAGE or not _SHA256.fullmatch(empreinte):
                continue
            if empreinte in gardees:
                os.utime(chemin)
            elif maintenant - chemin.stat().st_mtime > IMAGE_GRACE_S:
                chemin.unlink()
        except OSError:
            continue


def _taille_des_images(dossier: Path) -> int:
    """La somme des tailles des `<sha>.<ext>` du dossier (le quota)."""
    total = 0
    for chemin in dossier.iterdir():
        empreinte, point, extension = chemin.name.partition(".")
        if point and extension in _TYPES_IMAGE and _SHA256.fullmatch(empreinte):
            try:
                total += chemin.stat().st_size
            except OSError:
                pass
    return total


async def _lire_l_image(request: Request) -> bytes:
    """Lit le corps brut d'une image en mémoire, par morceaux : au plus `PLAFOND_IMAGE` octets (413). Lève `_Refus`."""
    sortie = bytearray()
    async for morceau in request.stream():
        sortie += morceau
        if len(sortie) > PLAFOND_IMAGE:
            raise _Refus(413, "Image trop grosse.")
    return bytes(sortie)


@router.post("/battleground/images")
async def recevoir_une_image(request: Request, db: AsyncSession = Depends(get_db)):
    """Lot « Les images du calque Battleground » : reçoit une image du calque, octets bruts (pas de gzip). Dans l'ordre :
    le jeton, avant toute lecture du corps (401) ; le réglage `BATTLEGROUND_LAYER_ENABLED` (403, corps non lu) ;
    le serveur du jeton, seul à fournir le calque (403, corps non lu) ;
    `X-RR-Sha256` (422) -- `Content-Type`, `Content-Encoding` et `X-RR-Agent-*` ne sont pas lus ; le dernier calque doit
    citer l'empreinte (422, corps non lu) ; déjà détenue (200 `deja_la`, corps non lu) ; le corps (413) ; le sha256 (422) ;
    le type, relu aux premiers octets (422) ; le quota du dossier (413) ; le jeton relu avant l'écriture (401),
    et avec lui la source du calque (403) ; puis l'écriture, sans jamais écraser : 201 `gardee`, 200 `deja_la` si un envoi simultané l'a rangée, 503 si le disque
    échoue. Rien au journal ; `dernier_envoi_le` ne bouge pas."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    if not settings.BATTLEGROUND_LAYER_ENABLED:
        return _refus(403, "Calque non activé.")
    if not await _vient_du_serveur_du_calque(db, jeton_id):
        return _refus_autre_serveur()
    await db.rollback()

    sha_annonce = request.headers.get("x-rr-sha256")
    if sha_annonce is None or not _SHA256.fullmatch(sha_annonce):
        return _refus(422, "En-tête X-RR-Sha256 absent ou invalide.")
    ligne = (await db.execute(select(AgentCalque).where(AgentCalque.id == 1))).scalars().first()
    cite = ligne is not None and sha_annonce in images_citees(ligne.contenu)
    await db.rollback()          # la transaction de lecture se clôt : la connexion ne reste pas prise pendant l'envoi
    if not cite:
        return _refus(422, "Image non citée.")
    if image_detenue(sha_annonce) is not None:
        return JSONResponse({"statut": "deja_la"}, status_code=200)

    try:
        octets = await _lire_l_image(request)
    except _Refus as refus:
        return _refus(refus.code, refus.detail)
    if hashlib.sha256(octets).hexdigest() != sha_annonce:
        return _refus(422, "Le sha256 ne correspond pas à l'image.")
    extension = type_aux_premiers_octets(octets)
    if extension is None:
        return _refus(422, "Type refusé.")
    dossier = _dossier_images()
    try:
        dossier.mkdir(parents=True, exist_ok=True)
        if _taille_des_images(dossier) + len(octets) > IMAGES_QUOTA:
            return _refus(413, "Quota atteint.")
    except OSError:
        return _refus(503, "Écriture de l'image impossible, réessayer.")

    # Comme `rrlog` : avant l'écriture, le jeton est relu et doit être encore actif.
    if jeton_id not in [j.id for j in await _jetons_actifs(db)]:
        await db.rollback()
        return _refus_jeton()
    # Lot « Plusieurs serveurs DCS » : la source du calque est relue avec lui.
    if not await _vient_du_serveur_du_calque(db, jeton_id):
        await db.rollback()
        return _refus_autre_serveur()
    await db.rollback()

    temporaire = dossier / (".tmp-" + uuid.uuid4().hex)
    try:
        try:
            temporaire.write_bytes(octets)
            os.link(temporaire, dossier / f"{sha_annonce}.{extension}")
        except FileExistsError:
            return JSONResponse({"statut": "deja_la"}, status_code=200)
        except OSError:
            return _refus(503, "Écriture de l'image impossible, réessayer.")
        return JSONResponse({"statut": "gardee"}, status_code=201)
    finally:
        try:
            temporaire.unlink()
        except OSError:
            pass


# --- La mise à jour de l'agent ------------------------------------------------------------
# Lot « La Ready Room pilote la mise à jour de l'agent du serveur DCS » (`rr-v1.3.0+12`) : le contrat est celui
# de l'agent (`RRA-V1.3.0`). L'agent appelle `GET /api/agent/version` au plus une fois par heure : il annonce sa
# version, son mode, la case « laisser la Ready Room piloter » et l'état de sa mise à jour (en-têtes `X-RR-Agent-*`,
# gardés sur le jeton) ; la Ready Room répond par la version désignée et son sha256, le mode imposé et la demande
# « maintenant ». La liste des releases officielles se lit sur GitHub (`lister_releases`), jamais d'un navigateur.

RELEASES_AGENT = "https://api.github.com/repos/MirabelleBenou/dcs-squadron-ready-room-agent/releases"
# Les tests y posent un `httpx.MockTransport`.
_TRANSPORT_RELEASES = None

_FORME_TAG_AGENT = re.compile(r"RRA-V([0-9]{1,4})\.([0-9]{1,4})\.([0-9]{1,4})")
_FORME_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")
_MODES_AGENT = ("prevenir", "automatique")
_ETATS_AGENT = ("a-jour", "disponible", "installee", "manuelle", "echec")
_DETAIL_MAX = 200


def _releases_indisponibles(detail: str) -> dict:
    logger.warning("Liste des releases de l'agent : %s", detail)
    return {"disponible": False, "releases": []}


async def lister_releases() -> dict:
    """Les releases officielles de l'agent, lues sur GitHub (`GET` des releases, 30 au plus, sans jeton). Une
    release est gardée si elle n'est ni un brouillon ni une préversion, si son étiquette est de la forme
    `RRA-V<x>.<y>.<z>` et si elle porte l'asset `ReadyRoom-Agent-<étiquette>.zip` dont le `digest` est
    `sha256:<64 hexadécimaux minuscules>` : elle rend `{version, publiee_le, sha256}`. Triées de la plus récente à la
    plus ancienne par le triplet de version. En mode démo : `{disponible: False, releases: []}`, sans appel. Toute
    exception, un statut autre que 200 ou un corps qui n'est pas une liste : `disponible` faux, une ligne au journal
    du serveur, jamais une exception."""
    if settings.MODE_DEMO:
        return {"disponible": False, "releases": []}
    import httpx

    try:
        async with httpx.AsyncClient(timeout=10.0, transport=_TRANSPORT_RELEASES) as client:
            reponse = await client.get(
                RELEASES_AGENT,
                params={"per_page": 30},
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": "dcs-squadron-ready-room",
                },
            )
        if reponse.status_code != 200:
            return _releases_indisponibles(f"HTTP {reponse.status_code}")
        corps = reponse.json()
        if not isinstance(corps, list):
            return _releases_indisponibles("réponse sans liste")
        gardees = []
        for r in corps:
            if not isinstance(r, dict) or r.get("draft") is not False or r.get("prerelease") is not False:
                continue
            etiquette = r.get("tag_name")
            forme = _FORME_TAG_AGENT.fullmatch(etiquette) if isinstance(etiquette, str) else None
            if forme is None:
                continue
            sha = None
            for asset in r.get("assets") if isinstance(r.get("assets"), list) else []:
                if not isinstance(asset, dict) or asset.get("name") != f"ReadyRoom-Agent-{etiquette}.zip":
                    continue
                digest = asset.get("digest")
                trouve = _FORME_DIGEST.fullmatch(digest) if isinstance(digest, str) else None
                if trouve is not None:
                    sha = trouve.group(1)
                    break
            if sha is None:
                continue
            publiee = r.get("published_at")
            gardees.append((
                tuple(int(n) for n in forme.groups()),
                {"version": etiquette, "publiee_le": publiee if isinstance(publiee, str) else None, "sha256": sha},
            ))
        gardees.sort(key=lambda g: g[0], reverse=True)
        return {"disponible": True, "releases": [g[1] for g in gardees]}
    except Exception as e:
        return _releases_indisponibles(type(e).__name__)


def _detail_nettoye(brut: str | None) -> str | None:
    """Le détail d'une annonce (`X-RR-Agent-Detail`) : sans caractère de contrôle (catégorie Unicode `C*`), les
    espaces de bord retirées, 200 caractères au plus ; `None` s'il ne reste rien."""
    if brut is None:
        return None
    propre = "".join(c for c in brut if not unicodedata.category(c).startswith("C")).strip()[:_DETAIL_MAX]
    return propre or None


def _annonce_de_la_requete(en_tetes) -> dict | None:
    """L'annonce que portent les quatre en-têtes obligatoires, ou `None` si l'un manque ou est hors forme (alors
    aucune ne se garde). Le détail ne se garde que pour l'état `echec` ou `manuelle`."""
    version = en_tetes.get("x-rr-agent-version")
    mode = en_tetes.get("x-rr-agent-mode")
    pilotage = en_tetes.get("x-rr-agent-pilotage")
    etat = en_tetes.get("x-rr-agent-etat")
    if (
        version is None or _FORME_TAG_AGENT.fullmatch(version) is None
        or mode not in _MODES_AGENT
        or pilotage not in ("0", "1")
        or etat not in _ETATS_AGENT
    ):
        return None
    return {
        "annonce_version": version,
        "annonce_mode": mode,
        "annonce_pilotage": pilotage == "1",
        "annonce_etat": etat,
        "annonce_detail": _detail_nettoye(en_tetes.get("x-rr-agent-detail")) if etat in ("echec", "manuelle") else None,
    }


async def version_designee(db: AsyncSession, serveur_id: int | None) -> AgentVersionDesignee | None:
    """La ligne de la version désignée d'un serveur (`id` : le sien), ou `None` : rien n'est désigné."""
    if serveur_id is None:
        return None
    return (
        await db.execute(select(AgentVersionDesignee).where(AgentVersionDesignee.id == serveur_id))
    ).scalars().first()


@router.get("/version")
async def donner_la_version(request: Request, db: AsyncSession = Depends(get_db)):
    """Le contrat de l'agent (§2) : le jeton d'abord (401), puis l'annonce de l'agent, gardée sur le jeton quand
    ses quatre en-têtes sont bons (sinon elle ne bouge pas et la réponse part quand même) ; une demande
    « maintenant » retombe quand l'annonce de cet appel dit `installee` ou `a-jour` pour la version désignée. Rend
    `{version, sha256, mode, maintenant}` (`version` et `sha256` à `null` sans version désignée ; `mode` ne vaut
    jamais `null` : `prevenir` quand aucun mode n'a été imposé). Rien au journal du Centre, rien dans les logs."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    jeton = next((j for j in await _jetons_actifs(db) if j.id == jeton_id), None)
    if jeton is None:
        return _refus_jeton()
    designee = await version_designee(db, jeton.serveur_id)

    annonce = _annonce_de_la_requete(request.headers)
    if annonce is not None:
        for champ, valeur in annonce.items():
            setattr(jeton, champ, valeur)
        jeton.annonce_le = datetime.now(timezone.utc)
        if (
            jeton.maintenant_le is not None
            and annonce["annonce_etat"] in ("installee", "a-jour")
            and designee is not None
            and annonce["annonce_version"] == designee.version
        ):
            jeton.maintenant_le = None
    reponse = {
        "version": designee.version if designee is not None else None,
        "sha256": designee.sha256 if designee is not None else None,
        "mode": jeton.mode_impose or "prevenir",
        "maintenant": jeton.maintenant_le is not None and designee is not None,
    }
    if annonce is not None:
        await db.commit()
    return JSONResponse(reponse)


# --- Les ordres à l'agent ---------------------------------------------------------------
# Lot « Les ordres à l'agent » (`rr-v1.3.0+60`) : le canal que l'agent appelle pour recevoir les ordres du Centre, puis pour en
# rendre le résultat. Le jeton d'abord (401), comme partout ; les en-têtes `X-RR-Agent-*` ne sont ni exigés ni enregistrés
# (lot « L'état du serveur DCS » : `X-RR-Agent-Etat` se lit, sans être exigé, pour l'âge du dernier état ; lot « Le diagnostic
# de l'agent » : `X-RR-Agent-Ordres` se garde à chaque appel, sans être exigé).


def _nettoye(texte: str) -> str:
    """Le texte que l'agent rend, rendu rangeable en base : sans `NUL` (que PostgreSQL refuse), et ce qui ne s'encode pas en
    UTF-8 (un demi-substitut) remplacé. Jamais de refus pour cela."""
    return texte.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _attente_demandee(brut: str | None) -> int:
    """L'attente que demande l'agent (`?attente=`, en secondes) : absente ou illisible, `ATTENTE_DEFAUT` ; sinon ramenée
    dans [0, `ATTENTE_MAX`]."""
    if brut is None or not _ENTIER_SIGNE.fullmatch(brut.strip()):
        return agent_ordres.ATTENTE_DEFAUT
    return max(0, min(int(brut), agent_ordres.ATTENTE_MAX))


# Lot « La version de l'agent, instance par instance » : le canal porte la version, et le résultat d'un ordre `agent-maj` dit
# l'état de la mise à jour. La version relue ne touche pas `annonce_le` ; le résultat, lui, est une vérification et le date.

async def _jeton_annonce(db: AsyncSession, jeton_id: int) -> AgentJeton | None:
    """Le jeton actif, seulement s'il s'est déjà annoncé."""
    jeton = next((j for j in await _jetons_actifs(db) if j.id == jeton_id), None)
    return jeton if jeton is not None and jeton.annonce_le is not None else None


async def _relire_la_version(db: AsyncSession, jeton_id: int, version: str | None) -> None:
    """Une version de bonne forme, différente de celle gardée, la remplace ; si c'est la désignée, l'état devient
    `a-jour`, le détail et la demande « maintenant » s'effacent. Rien ne s'écrit quand rien ne change. Sans commit."""
    if version is None or _FORME_TAG_AGENT.fullmatch(version) is None:
        return
    jeton = await _jeton_annonce(db, jeton_id)
    if jeton is None or jeton.annonce_version == version:
        return
    jeton.annonce_version = version
    designee = await version_designee(db, jeton.serveur_id)
    if designee is not None and designee.version == version:
        jeton.annonce_etat = "a-jour"
        jeton.annonce_detail = None
        jeton.maintenant_le = None


async def _noter_le_resultat_de_maj(
    db: AsyncSession, jeton_id: int, etat: str, remis_le: datetime | None, maintenant: datetime
) -> None:
    """L'état après l'appel que rend un ordre `agent-maj` fait : une vérification, dont `annonce_le` prend l'heure ; il
    remplace l'état annoncé (et son détail s'il change). `installee` : la version annoncée devient la désignée et la
    demande « maintenant » s'efface -- seulement si l'ordre a été remis après la désignation, sinon rien ne se note
    (l'agent a pu lire une autre version : l'écoute suivante dit la sienne). Sans commit."""
    jeton = await _jeton_annonce(db, jeton_id)
    if jeton is None:
        return
    if etat == "installee":
        designee = await version_designee(db, jeton.serveur_id)
        if designee is None or remis_le is None or remis_le <= designee.designee_le:
            return
        jeton.annonce_version = designee.version
        jeton.maintenant_le = None
    if jeton.annonce_etat != etat:
        jeton.annonce_etat = etat
        jeton.annonce_detail = None
    jeton.annonce_le = maintenant


@router.get("/ordres")
async def donner_les_ordres(request: Request, db: AsyncSession = Depends(get_db)):
    """Remet à l'agent les ordres posés pour son serveur (`PAR_APPEL` au plus, dans l'ordre d'émission) : `200 {"ordres": [{id, type, emis}]}`
    (un ordre de mission porte des clés de plus : `agent_ordres.pour_l_agent`),
    ou `204` sans corps quand rien n'est venu pendant l'attente (`min(attente, ATTENTE_PLAFOND)` secondes ; l'agent
    rappelle ; jamais de `200` sans ordre : l'attente qui perd la course d'une remise reprend son attente). L'attente
    rend la connexion de la base au pool (`rollback`) et se réveille dès qu'un ordre est posé. Un
    appelant parti pendant l'attente ne reçoit rien et rien n'est remis : les ordres restent `pose`. L'en-tête
    `X-RR-Agent-Pilotage-Serveur` (`1` vrai, `0` faux, absent ou autre : nul) se garde à chaque appel, jamais exigé, comme
    les types d'ordre qu'annonce `X-RR-Agent-Ordres` (`agent_ordres.types_annonces`)."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    serveur_id = await _serveur_du_jeton(db, jeton_id)
    if serveur_id is None:
        return _refus_jeton()
    delai = min(_attente_demandee(request.query_params.get("attente")), agent_ordres.ATTENTE_PLAFOND)
    debut = agent_ordres._maintenant()
    pilotage = {"1": True, "0": False}.get(request.headers.get("x-rr-agent-pilotage-serveur"))
    annonces = agent_ordres.types_annonces(request.headers.get("x-rr-agent-ordres"))
    await agent_ordres.noter_l_appel(db, jeton_id, debut, pilotage, annonces)
    # Lot « L'état du serveur DCS » : « rien n'a changé » -- l'âge du dernier état reçu, dans la même transaction.
    await agent_etat.noter_l_en_tete(db, jeton_id, request.headers.get("x-rr-agent-etat"), debut)
    # Lot « La version de l'agent, instance par instance » : la version qui répond, relue sans attendre l'annonce horaire.
    await _relire_la_version(db, jeton_id, request.headers.get("x-rr-agent-version"))
    # Lot « Piloter les missions : le socle » : le serveur ne se pilote pas (ou ne le dit plus), ses listes s'oublient.
    if pilotage is not True:
        await agent_missions.effacer_du_jeton(db, jeton_id)
    await db.commit()
    dernier = False
    while True:
        # Lu avant de chercher : un ordre posé entre la recherche et l'attente réveille quand même.
        depuis = agent_ordres.generation()
        maintenant = agent_ordres._maintenant()
        ordres = await agent_ordres.ordres_poses(db, maintenant, serveur_id)
        # Lot « Piloter les missions : le socle » : un ordre de mission se remet sous le verrou de la pose, relu à une heure
        # prise après lui. Sans cela, un ordre lu juste avant son expiration pourrait être remis après qu'un second a été posé
        # sur la même instance.
        if any(o.type in agent_ordres.TYPES_BREFS for o in ordres):      # lot « La pause automatique » : la sienne aussi
            await verrouiller_emission(db)
            maintenant = agent_ordres._maintenant()
            ordres = await agent_ordres.ordres_poses(db, maintenant, serveur_id)
        if ordres:
            if await request.is_disconnected():
                await db.rollback()
                return Response(status_code=204)
            # Le jeton a pu être remplacé ou révoqué pendant l'attente : revérifié par son identifiant, dans la même
            # transaction que la remise (rien n'est remis à un jeton qui n'est plus actif).
            if not any(j.id == jeton_id for j in await _jetons_actifs(db)):
                await db.rollback()
                return _refus_jeton()
            remis = await agent_ordres.remettre(db, [o.id for o in ordres], maintenant, serveur_id=serveur_id)
            if remis:
                await db.commit()
                return JSONResponse({"ordres": [agent_ordres.pour_l_agent(o) for o in ordres if o.id in remis]})
            # Une autre attente du même jeton a remis ces ordres entre-temps : jamais de `200` sans ordre. Cette
            # attente annule sa transaction et reprend, pour le temps qui lui reste (sinon `204`).
        # Motif « A3 » : la connexion revient au pool pendant l'attente.
        await db.rollback()
        reste = delai - (maintenant - debut).total_seconds()
        if dernier or reste <= 0:
            return Response(status_code=204)
        dernier = not await agent_ordres.attendre(reste, depuis)


@router.post("/ordres/{id}")
async def rendre_un_ordre(request: Request, db: AsyncSession = Depends(get_db)):
    """Le résultat d'un ordre remis : corps `{"statut": "fait" | "refuse" | "echec" | "en-cours", "detail", "version"}`.
    `en-cours` ne vaut que pour un ordre de mission (`404` sinon) : l'ordre reste `remis`, `detail` (« préavis » ou
    « chargement ») note son étape. `422` pour un
    statut inconnu ou un corps illisible ; `detail` (chaîne ou nul) est nettoyé (sans `NUL`, rien d'inencodable) puis tronqué à 200 caractères, `version` (chaîne, nulle
    ou absente) à 32, jamais refusés pour leur longueur ; `404` quand l'ordre est inconnu, d'un autre serveur, jamais remis
    ou déjà rendu.
    Un résultat arrivé après 10 min s'accepte. Lot « rr-v2.0.1+48 » : seul le résultat d'un `machine-arreter` va au
    journal du Centre ; cet ordre a aussi les étapes « fermeture de DCS » et « envoi des .rrlog »."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    serveur_id = await _serveur_du_jeton(db, jeton_id)
    if serveur_id is None:
        return _refus_jeton()
    # Motif « A3 » : la transaction de lecture se clôt ; la connexion ne reste pas prise pendant la lecture du corps.
    await db.rollback()
    try:
        corps = await request.json()
    except ValueError:
        corps = None
    if not isinstance(corps, dict):
        return _refus(422, "Corps illisible.")
    statut = corps.get("statut")
    if not isinstance(statut, str) or statut not in (*agent_ordres.STATUTS_RENDUS, agent_ordres.STATUT_EN_COURS):
        return _refus(422, "Statut inconnu.")
    detail, version = corps.get("detail"), corps.get("version")
    if (detail is not None and not isinstance(detail, str)) or (version is not None and not isinstance(version, str)):
        return _refus(422, "Détail ou version illisible.")
    ordre_id = request.path_params["id"]
    if statut == agent_ordres.STATUT_EN_COURS:      # lot « Piloter les missions : le socle » : une étape, pas un résultat
        if not await agent_ordres.avancer(db, ordre_id, agent_ordres.etape_dite(detail), serveur_id=serveur_id):
            await db.rollback()
            return _refus(404, "Ordre inconnu ou déjà rendu.")
        await db.commit()
        agent_ordres.signaler_rendu()   # lot « Piloter les missions depuis Discord » : le suivi relit l'étape neuve
        return JSONResponse({"ok": True})
    maintenant = agent_ordres._maintenant()
    rendu = await agent_ordres.rendre(
        db, ordre_id, statut,
        _nettoye(detail)[:agent_ordres.DETAIL_MAX] if detail is not None else None,
        _nettoye(version)[:agent_ordres.VERSION_MAX] if version is not None else None,
        maintenant, serveur_id=serveur_id,
    )
    if not rendu:
        await db.rollback()
        return _refus(404, "Ordre inconnu ou déjà rendu.")
    # Lot « La version de l'agent, instance par instance » : un `agent-maj` fait dit où en est la mise à jour.
    if statut == "fait" and detail in _ETATS_AGENT:
        ordre = await agent_ordres.ordre_du_serveur(db, ordre_id, serveur_id)
        if ordre is not None and ordre.type == "agent-maj":
            await _noter_le_resultat_de_maj(db, jeton_id, detail, ordre.remis_le, maintenant)
    # Lot « rr-v2.0.1+48 » : le résultat d'un arrêt de la machine se consigne, dans la même transaction.
    await agent_machine.consigner_le_resultat(db, ordre_id, serveur_id)
    await db.commit()
    agent_ordres.signaler_rendu()   # rr-v1.3.0+61 : le suivi d'un ordre posé depuis Discord relit l'ordre, après le commit
    await agent_missions.effacer_les_fichiers(db)   # lot « rr-v2.0.1+47 » : le fichier d'un dépôt rendu
    return JSONResponse({"ok": True})


# --- Le fichier d'un dépôt ----------------------------------------------------------------
# Lot « rr-v2.0.1+47 » : le `.miz` d'un `mission-deposer`, que l'agent lit jusqu'à en rendre le résultat.

_PAQUET_FICHIER = 1_048_576      # les octets lus d'un coup


@router.get("/missions/fichiers/{id}")
async def donner_le_fichier(request: Request, db: AsyncSession = Depends(get_db)):
    """Le fichier d'un `mission-deposer` actif du serveur de ce jeton, autant de fois qu'il est demandé jusqu'au résultat.
    `401` sans jeton accepté ; `404` pour un ordre inconnu, d'un autre serveur, d'un autre type, clos, ou sans fichier.
    `200` : `application/octet-stream`, `Content-Length` exact, `Cache-Control: no-store`, ni redirection ni compression. La
    connexion à la base est rendue avant que les octets partent ; le fichier, ouvert ici, se lit jusqu'au bout même effacé
    entre-temps."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    serveur_id = await _serveur_du_jeton(db, jeton_id)
    if serveur_id is None:
        return _refus_jeton()
    ordre_id = request.path_params["id"]
    ordre = None
    if re.fullmatch(r"[A-Za-z0-9-]{1,64}", ordre_id):      # un identifiant hors forme est inconnu, sans requête
        ordre = await agent_ordres.ordre_du_serveur(db, ordre_id, serveur_id)
    if (
        ordre is None or ordre.type != agent_ordres.TYPE_DEPOSER
        or agent_ordres.etat_affiche(ordre, agent_ordres._maintenant()) not in ("pose", "remis")
    ):
        return _refus(404, "Fichier introuvable.")
    chemin = agent_missions.chemin_du_fichier(ordre_id)
    try:
        fichier = await asyncio.to_thread(open, chemin, "rb")
    except FileNotFoundError:
        return _refus(404, "Fichier introuvable.")
    taille = os.fstat(fichier.fileno()).st_size
    await db.close()

    async def _octets():
        try:
            while paquet := await asyncio.to_thread(fichier.read, _PAQUET_FICHIER):
                yield paquet
        finally:
            fichier.close()

    return StreamingResponse(
        _octets(), media_type="application/octet-stream",
        headers={"Content-Length": str(taille), "Cache-Control": "no-store"},
    )


# --- L'état du serveur DCS --------------------------------------------------------------
# Lot « L'état du serveur DCS » (`rr-v2.0.1+1`) : l'état des instances, que l'agent envoie au passage de sa tâche, et
# pendant le canal d'ordres quand il a changé.


@router.post("/etat")
async def recevoir_l_etat(request: Request, db: AsyncSession = Depends(get_db)):
    """Corps du contrat `{"format": 1, "version", "releve_le", "instances": [...]}` (64 Kio au plus : 413) ; remplace l'état
    du jeton et rend `200 {"id"}`. `401` d'abord (jeton, aussi quand il est révoqué pendant la lecture du corps), `422` pour
    un corps hors du contrat. Rien au journal du Centre."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    # Motif « A3 » : la transaction de lecture se clôt ; la connexion ne reste pas prise pendant la lecture du corps.
    await db.rollback()
    try:
        corps = await request.json()
    except (ValueError, RecursionError):
        corps = None
    try:
        donnees = agent_etat.valider(corps)
    except agent_etat.CorpsRefuse as exc:
        return _refus(422, str(exc))
    etat_id = await agent_etat.ecrire(db, jeton_id, donnees, agent_ordres._maintenant())
    if etat_id is None:
        await db.rollback()
        return _refus_jeton()
    # Lot « Piloter les missions : le socle » : la liste d'une instance que l'état ne porte plus s'efface.
    await agent_missions.effacer_hors(db, jeton_id, [i["cle"] for i in donnees["instances"]])
    await db.commit()
    return JSONResponse({"id": etat_id})


# --- La liste des missions --------------------------------------------------------------
# Lot « Piloter les missions : le socle » : la liste des missions d'une instance, au début de chaque passage de l'agent et
# dès qu'elle change.


@router.post("/missions")
async def recevoir_les_missions(request: Request, db: AsyncSession = Depends(get_db)):
    """Corps du contrat `{"format": 1, "instance", "en_cours", "tronquee", "missions": [{"id", "nom"}]}` (64 Kio au plus :
    413) ; remplace la liste de cette instance et rend `200 {"ok": true}`. `401` d'abord (jeton, aussi quand il est révoqué
    pendant la lecture du corps), `422` pour un corps hors du contrat. Ni l'état ni le pilotage du serveur ne se lisent
    ici : la liste peut arriver avant eux. Rien au journal du Centre, aucun nom de mission dans les logs."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    # Motif « A3 » : la transaction de lecture se clôt ; la connexion ne reste pas prise pendant la lecture du corps.
    await db.rollback()
    try:
        corps = await request.json()
    except (ValueError, RecursionError):
        corps = None
    try:
        donnees = agent_missions.valider(corps)
    except agent_etat.CorpsRefuse as exc:
        return _refus(422, str(exc))
    if not await agent_missions.ecrire(db, jeton_id, donnees, agent_ordres._maintenant()):
        await db.rollback()
        return _refus_jeton()
    await db.commit()
    return JSONResponse({"ok": True})


# --- Le rapport de diagnostic ---------------------------------------------------------
# Lot « Le diagnostic de l'agent » : le rapport texte que l'agent envoie, par l'ordre `diagnostic` ou depuis son assistant.


@router.post("/diagnostic")
async def recevoir_un_diagnostic(request: Request, db: AsyncSession = Depends(get_db)):
    """Corps texte (`PLAFOND_DIAGNOSTIC` : 256 Kio au plus, 413) ; rend `200 {"id"}`. `401` d'abord (jeton, aussi quand il
    est révoqué pendant la lecture du corps), `422` pour un corps vide ou fait de seuls blancs. Le corps se lit en octets
    (`agent_rapport.texte_du_corps`) : le `Content-Type` et `X-RR-Agent-Ordre` ne sont pas lus. Rien au journal du Centre,
    aucun contenu dans les logs."""
    jeton_id = await _jeton_accepte(db, request.headers.get("authorization"))
    if jeton_id is None:
        return _refus_jeton()
    # Motif « A3 » : la transaction de lecture se clôt ; la connexion ne reste pas prise pendant la lecture du corps.
    await db.rollback()
    octets = await request.body()
    texte = agent_rapport.texte_du_corps(octets)
    if texte is None:
        return _refus(422, "Rapport vide.")
    ident = await agent_rapport.ecrire(
        db, jeton_id, texte, len(octets),
        agent_rapport.origine_annoncee(request.headers.get("x-rr-agent-origine")),
        agent_rapport.version_annoncee(request.headers.get("x-rr-agent-version")),
        agent_ordres._maintenant(),
    )
    if ident is None:
        await db.rollback()
        return _refus_jeton()
    await db.commit()
    return JSONResponse({"id": ident})


# --- La lecture par le Débrief ----------------------------------------------------------
# Lot « Le moteur du Débrief lit le journal du serveur DCS » (`rr-v1.1.0+13`, R6) : chaque reçu
# `en_attente` est lu par le moteur du Débrief (`engine.ingest_rrlog`, sous `_verrou_depot`),
# juste après sa réception et une fois au démarrage, avant le recalcul des sessions périmées.
# `etat` : `en_attente` -> `ingere` (avec `session_id`) ou `refuse` (avec `raison`). Un reçu
# déjà lu ne se relit jamais.


async def _doit_attendre(db: AsyncSession, recu: AgentRrlog, maintenant: datetime) -> bool:
    """Lot `rr-v1.2.0+5` (règle 4) : vrai si la partie n >= 2 `recu` attend sa précédente -- celle de
    même `enregistrement` et de `partie` n - 1 n'est pas encore lue (aucune ligne au registre, ou une
    ligne `en_attente`) et la réception date de moins de `ATTENTE_PARTIE_S`. Une précédente lue
    (`ingere`) ou refusée (`refuse`) : elle n'attend pas. Une partie 1, ou un fichier sans
    `enregistrement` (v2 à v4) : jamais."""
    if recu.enregistrement is None or recu.partie is None or recu.partie < 2:
        return False
    precedentes = list(
        (
            await db.execute(
                select(AgentRrlog).where(
                    AgentRrlog.enregistrement == recu.enregistrement,
                    AgentRrlog.partie == recu.partie - 1,
                )
            )
        ).scalars().all()
    )
    etats = {p.etat for p in precedentes if p.id != recu.id}
    if "ingere" in etats or (etats and "en_attente" not in etats):
        return False
    recu_le = recu.recu_le if recu.recu_le.tzinfo is not None else recu.recu_le.replace(tzinfo=timezone.utc)
    return (maintenant - recu_le).total_seconds() < ATTENTE_PARTIE_S


async def lire_les_recus(fabrique=None) -> tuple[int, int, int]:
    """Lit, un par un, les reçus `en_attente` (du plus ancien au plus récent), chacun dans sa
    propre session de base. Une erreur autre qu'un refus est annulée, journalisée, et laisse le
    reçu `en_attente`. Rend `(lus, refuses, echecs)`.
    Lot `rr-v1.2.0+5` : une partie n >= 2 dont la précédente n'est pas lue reste `en_attente`
    (`_doit_attendre`) ; la passe repasse sur les parties en attente tant qu'un reçu a été lu dans
    le passage (la précédente vient peut-être de l'être)."""
    fabrique = fabrique or AsyncSessionLocal
    async with fabrique() as db:
        ids = [
            i for (i,) in (
                await db.execute(
                    select(AgentRrlog.id)
                    .where(AgentRrlog.etat == "en_attente")
                    .order_by(AgentRrlog.recu_le, AgentRrlog.id)
                )
            ).all()
        ]
    lus = refuses = echecs = 0
    en_attente: list[int] = []
    while ids:
        en_attente = []
        lu_dans_le_passage = False
        maintenant = datetime.now(timezone.utc)
        for recu_id in ids:
            try:
                # Le test d'attente a sa propre session de base, fermée avant la lecture : sous le verrou de
                # dépôt, `ingest_rrlog` ne voit pas un objet chargé avant lui.
                async with fabrique() as db_attente:
                    recu = await db_attente.get(AgentRrlog, recu_id)
                    attendre = recu is not None and await _doit_attendre(db_attente, recu, maintenant)
            except Exception as exc:
                echecs += 1
                logger.warning("Agent : lecture du reçu %s en échec : %r", recu_id, exc)
                continue
            if attendre:
                en_attente.append(recu_id)
                continue
            async with fabrique() as db:
                try:
                    etat = await debrief_engine.ingest_rrlog(db, recu_id)
                except Exception as exc:
                    await db.rollback()
                    echecs += 1
                    logger.warning("Agent : lecture du reçu %s en échec : %r", recu_id, exc)
                    continue
            if etat == "ingere":
                lus += 1
                lu_dans_le_passage = True
            elif etat == "refuse":
                refuses += 1
                lu_dans_le_passage = True
        ids = en_attente if lu_dans_le_passage else []
    if en_attente:
        await _reprogrammer_la_lecture(fabrique, en_attente)
    return lus, refuses, echecs


# Lot `rr-v1.2.0+5` : le réveil de l'attente. Une partie orpheline n'est lue qu'à la prochaine passe ;
# sans réveil, la dernière partie d'une soirée resterait invisible jusqu'à la réception suivante.
_REVEIL: "asyncio.Task | None" = None
_MARGE_REVEIL_S = 60


async def _reprogrammer_la_lecture(fabrique, en_attente: list[int]) -> None:
    """Demande un réveil à la plus proche échéance (`recu_le + ATTENTE_PARTIE_S`, plus une minute)."""
    async with fabrique() as db:
        recus = [await db.get(AgentRrlog, i) for i in en_attente]
    echeances = [
        (r.recu_le if r.recu_le.tzinfo is not None else r.recu_le.replace(tzinfo=timezone.utc)).timestamp()
        + ATTENTE_PARTIE_S
        for r in recus
        if r is not None and r.etat == "en_attente"
    ]
    if echeances:
        delai = max(1.0, min(echeances) - datetime.now(timezone.utc).timestamp()) + _MARGE_REVEIL_S
        _programmer_reveil(delai)


def _programmer_reveil(delai_s: float) -> None:
    """Une seule reprogrammation en cours à la fois : une passe lancée entre-temps par une réception ne
    l'empêche pas et n'en crée pas une seconde."""
    global _REVEIL
    if _REVEIL is not None and not _REVEIL.done():
        return
    _REVEIL = taches.lancer(_reveiller_apres(delai_s))


async def _reveiller_apres(delai_s: float) -> None:
    global _REVEIL
    await asyncio.sleep(delai_s)
    _REVEIL = None
    await _lire_en_tache()


async def _lire_en_tache() -> None:
    try:
        lus, refuses, echecs = await lire_les_recus()
        logger.info("Agent : %d reçu(s) lu(s), %d refusé(s), %d en échec", lus, refuses, echecs)
    except Exception:
        logger.exception("Agent : la lecture des reçus a échoué")


def _lancer_la_lecture() -> None:
    """R6 : la lecture des reçus en attente, en tâche de fond."""
    taches.lancer(_lire_en_tache())
