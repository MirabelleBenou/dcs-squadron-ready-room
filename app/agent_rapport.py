"""Lot « Le diagnostic de l'agent » -- tout ce que les rapports de diagnostic de l'agent du serveur DCS
portent hors des routes : ce que l'App garde d'un envoi (`POST /api/agent/diagnostic`), son écriture et la purge, et ce que
lit le Centre (`GET /api/command/agent`, clé `rapports`).

Un rapport est un texte, fabriqué par l'agent. Il appartient au serveur, pas au jeton : il survit à un jeton remplacé et
s'efface avec le serveur retiré. Son contenu ne s'écrit ni dans un log ni au journal du Centre. L'heure est celle de
`agent_ordres._maintenant`, que les routes passent.
"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_ordres import _iso
from app.models import AgentJeton, AgentRapport

GARDER = 5              # les rapports gardés par serveur : les plus récents
VERSION_MAX = 32        # la version annoncée, tronquée au-delà
ORIGINES = ("ordre", "assistant")


def texte_du_corps(octets: bytes) -> str | None:
    """Le corps reçu, en texte rangeable : UTF-8, un octet illisible remplacé, `NUL` retiré ; `None` s'il est vide ou fait de
    seuls blancs. Jamais de refus pour un autre motif."""
    from app.agent import _nettoye      # local : `app.agent` importe ce module

    texte = _nettoye(octets.decode("utf-8", "replace"))
    return texte if texte.strip() else None


def origine_annoncee(en_tete: str | None) -> str | None:
    """`X-RR-Agent-Origine` : `ordre` ou `assistant` ; absent ou autre, nul."""
    return en_tete if en_tete in ORIGINES else None


def version_annoncee(en_tete: str | None) -> str | None:
    """`X-RR-Agent-Version`, nettoyée et tronquée à `VERSION_MAX` ; absente ou vide, nul."""
    from app.agent import _nettoye      # local : `app.agent` importe ce module

    if en_tete is None:
        return None
    return _nettoye(en_tete).strip()[:VERSION_MAX] or None


async def ecrire(
    db: AsyncSession, jeton_id: int, texte: str, taille: int, origine: str | None, version: str | None,
    maintenant: datetime,
) -> str | None:
    """Range un rapport pour le serveur de ce jeton et purge au-delà des `GARDER` plus récents de ce serveur ; rend son
    identifiant, ou `None`, rien d'écrit, si le jeton n'est plus actif. Le jeton se relit verrouillé (`FOR UPDATE`) jusqu'à la
    fin de la transaction : une révocation concurrente attend, et deux envois du même jeton se rangent l'un après l'autre.
    Sans commit : l'appelant le fait."""
    serveur_id = (
        await db.execute(
            select(AgentJeton.serveur_id)
            .where(AgentJeton.id == jeton_id, AgentJeton.revoque_le.is_(None))
            .with_for_update()
        )
    ).scalars().first()
    if serveur_id is None:
        return None
    ident = str(uuid.uuid4())
    db.add(AgentRapport(
        id=ident, serveur_id=serveur_id, recu_le=maintenant, origine=origine, version=version, taille=taille,
        contenu=texte,
    ))
    await db.flush()
    await purger(db, serveur_id)
    return ident


async def purger(db: AsyncSession, serveur_id: int) -> None:
    """Au-delà des `GARDER` rapports les plus récents de ce serveur, les plus anciens s'effacent (dans la transaction de
    l'appelant)."""
    gardes = (
        select(AgentRapport.id)
        .where(AgentRapport.serveur_id == serveur_id)
        .order_by(AgentRapport.recu_le.desc(), AgentRapport.id.desc())
        .limit(GARDER)
    )
    await db.execute(
        delete(AgentRapport)
        .where(AgentRapport.serveur_id == serveur_id, AgentRapport.id.not_in(gardes))
        .execution_options(synchronize_session=False)
    )


async def effacer_du_serveur(db: AsyncSession, serveur_id: int) -> None:
    """Un serveur retiré : ses rapports s'effacent, dans la transaction de l'appelant."""
    await db.execute(
        delete(AgentRapport)
        .where(AgentRapport.serveur_id == serveur_id)
        .execution_options(synchronize_session=False)
    )


async def vue(db: AsyncSession, serveurs: list) -> list[dict]:
    """La clé `rapports` de `GET /api/command/agent` : les rapports des serveurs de `serveurs` (les non retirés), du plus
    récent au plus ancien, sans le contenu, qui n'est pas chargé."""
    noms = {s.id: {"id": s.id, "nom": s.nom} for s in serveurs}
    if not noms:
        return []
    lignes = (
        await db.execute(
            select(
                AgentRapport.id, AgentRapport.serveur_id, AgentRapport.recu_le, AgentRapport.origine,
                AgentRapport.version, AgentRapport.taille,
            )
            .where(AgentRapport.serveur_id.in_(list(noms)))
            .order_by(AgentRapport.recu_le.desc(), AgentRapport.id.desc())
        )
    ).all()
    return [
        {
            "id": r.id, "recu_le": _iso(r.recu_le), "origine": r.origine, "version": r.version, "taille": r.taille,
            "serveur": noms[r.serveur_id],
        }
        for r in lignes
    ]
