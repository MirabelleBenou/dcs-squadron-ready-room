"""Lot « L'état chez Discord » : ce que Discord a accepté ou refusé, et le réessai.

Deux sujets : `commande` (la déclaration de `/readyroom`, notée par `connexion_secours`) et `messages` (l'envoi des
messages du planning, noté par `discord_rsvp.reproject_occurrence`). Les séances refusées sont gardées en paires
`(évènement, date)`, chacune avec son compte de refus. Tout vit en mémoire (l'App tourne en un seul processus) : un redémarrage réessaie tout.

Tant qu'un sujet essayable est refusé, `boucle` rejoue un `passage` toutes les dix minutes ; le bouton « Réessayer » de
Configuration joue le même `passage`, sous le même verrou."""
from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

import httpx

from app.config import settings
from app.db import AsyncSessionLocal

logger = logging.getLogger(__name__)

PERIODE = timedelta(minutes=10)
SUJETS = ("commande", "messages")


def _vierge() -> dict:
    return {"etat": "inconnu", "statut": None, "code": None, "le": None}


_etats: dict[str, dict] = {sujet: _vierge() for sujet in SUJETS}
_attente: set[tuple[UUID, date]] = set()
_essais: dict[tuple[UUID, date], int] = {}    # les refus de chaque séance en attente : `passage` prend la moins essayée
_acceptes = 0                             # les envois acceptés : `passage` y lit si sa séance est passée
_prochain: Optional[datetime] = None      # le prochain passage de `boucle` ; `None` quand elle ne tourne pas
_VERROU = asyncio.Lock()                  # la boucle et le bouton : jamais deux passages à la fois


def essayable(sujet: str) -> bool:
    """Vrai quand les réglages permettent de parler à Discord de ce sujet (jamais en mode démo)."""
    if sujet == "commande":
        return bool(settings.bot_token_present and settings.DISCORD_PUBLIC_KEY)
    return settings.rsvp_bot_ready


def actualiser() -> None:
    """Un sujet qui n'est plus essayable revient à `inconnu` ; ses séances en attente s'effacent."""
    for sujet in SUJETS:
        if not essayable(sujet):
            _etats[sujet] = _vierge()
    if not essayable("messages"):
        _attente.clear()
        _essais.clear()


def _code(reponse: httpx.Response) -> Optional[int]:
    """Le code d'erreur que Discord met dans le corps d'un refus, ou `None`. Ne lève jamais."""
    try:
        code = reponse.json().get("code")
    except Exception:
        return None
    return code if isinstance(code, int) else None


def _noter(sujet: str, accepte: bool, reponse: Optional[httpx.Response]) -> None:
    _etats[sujet] = {
        "etat": "accepte" if accepte else "refuse",
        "statut": None if reponse is None else reponse.status_code,
        "code": None if accepte or reponse is None else _code(reponse),
        "le": datetime.now(timezone.utc),
    }


def noter_commande(reponse: Optional[httpx.Response]) -> None:
    """La réponse de Discord à la déclaration de `/readyroom` ; `None` : pas de réponse."""
    if essayable("commande"):
        _noter("commande", reponse is not None and reponse.status_code in (200, 201), reponse)


def retirer_seance(event_id: UUID, occ_date: date) -> None:
    """La séance sort de l'attente quand sa projection commence : seul un nouveau refus l'y remet."""
    _attente.discard((event_id, occ_date))


def noter_message(event_id: UUID, occ_date: date, accepte: bool, reponse: Optional[httpx.Response]) -> None:
    """L'envoi d'un message du planning. Un envoi accepté ne rend `messages` à `accepte` que si plus aucune séance
    n'attend ; tant qu'il en reste, le dernier refus reste dit, à l'heure de ce dernier essai."""
    global _acceptes
    if not essayable("messages"):
        return
    paire = (event_id, occ_date)
    if not accepte:
        _attente.add(paire)
        _essais[paire] = _essais.get(paire, 0) + 1
        _noter("messages", False, reponse)
        return
    _acceptes += 1
    _attente.discard(paire)
    _essais.pop(paire, None)
    if _attente:
        _etats["messages"]["le"] = datetime.now(timezone.utc)
    else:
        _noter("messages", True, reponse)


def conclure_seance(event_id: UUID, occ_date: date) -> None:
    """Après une projection : une séance qui n'est pas revenue dans l'attente perd son compte ; plus rien n'attend sans
    qu'un envoi ait réussi (séance passée, annulée ou hors horizon), `messages` revient à `inconnu`."""
    if (event_id, occ_date) not in _attente:
        _essais.pop((event_id, occ_date), None)
    if not _attente and _etats["messages"]["etat"] == "refuse":
        _etats["messages"] = _vierge()


def _heure(instant: Optional[datetime]) -> Optional[str]:
    return None if instant is None else instant.replace(microsecond=0).isoformat()


def instantane() -> dict:
    """L'état servi à Configuration : aucun appel à Discord, ni jeton, ni salon, ni texte de Discord."""
    actualiser()
    rendu = {}
    for sujet in SUJETS:
        e = _etats[sujet]
        rendu[sujet] = {
            "essayable": essayable(sujet),
            "etat": e["etat"],
            "statut": e["statut"],
            "code": e["code"],
            "le": _heure(e["le"]),
            "prochain": _heure(_prochain) if e["etat"] == "refuse" else None,
        }
    rendu["messages"]["en_attente"] = len(_attente)
    return rendu


async def passage() -> None:
    """Un essai de ce qui est refusé : la commande, puis une seule séance, la moins essayée et, à égalité, la plus
    proche. La séance s'essaie sous le verrou de la réconciliation (jamais deux envois de la même séance) ; ce verrou,
    qui n'est pas réentrant, se rend avant la réconciliation, qu'une réussite joue une fois : elle poste le reste et
    remet l'ordre. Ne lève jamais."""
    from app import connexion_secours, discord_rsvp      # ces deux modules importent celui-ci

    async with _VERROU:
        actualiser()
        rejouer = False
        try:
            if _etats["commande"]["etat"] == "refuse":
                await connexion_secours.enregistrer_commande()
                rejouer = _etats["commande"]["etat"] == "accepte"
        except Exception:
            logger.exception("Réessai Discord : erreur non bloquante sur la commande")
        try:
            async with discord_rsvp._VERROU_RECONCILIATION:
                if _etats["messages"]["etat"] == "refuse" and _attente:
                    event_id, occ_date = min(
                        _attente, key=lambda paire: (_essais.get(paire, 0), paire[1], str(paire[0])))
                    avant = _acceptes
                    async with AsyncSessionLocal() as db:
                        await discord_rsvp.reproject_occurrence(db, event_id, occ_date)
                    rejouer = rejouer or _acceptes > avant
        except Exception:
            logger.exception("Réessai Discord : erreur non bloquante sur les messages")
        try:
            if rejouer and essayable("messages"):
                async with AsyncSessionLocal() as db:
                    await discord_rsvp.reconcile_discord_surface(db)
        except Exception:
            logger.exception("Réessai Discord : erreur non bloquante à la réconciliation")


async def boucle() -> None:
    """Tâche de fond lancée par le lifespan : sans fin, un passage toutes les dix minutes ; le démarrage a déjà fait
    ses propres essais."""
    global _prochain
    try:
        while True:
            _prochain = datetime.now(timezone.utc) + PERIODE
            await asyncio.sleep(PERIODE.total_seconds())
            _prochain = datetime.now(timezone.utc) + PERIODE
            try:
                await passage()
            except Exception:
                logger.exception("Réessai Discord : erreur non bloquante")
    finally:
        _prochain = None
