"""Lot « Piloter les missions : le socle » -- tout ce que le pilotage des missions porte hors des routes : la liste des
missions que l'agent envoie (`POST /api/agent/missions` : validation, écriture, effacements).

Les listes appartiennent au jeton, comme l'état : une ligne par jeton et par instance (`agent_missions`), effacée quand le
jeton est remplacé ou révoqué, quand le canal dit que le serveur ne se pilote pas, et quand l'état ne porte plus
l'instance. Toute transaction qui les touche verrouille le jeton d'abord et les listes ensuite, jamais l'inverse.

Aucun nom de mission dans les logs. L'heure est celle de `agent_ordres._maintenant`, que les routes passent.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app import agent_etat
from app.models import AgentJeton, AgentMissions

FORMAT = 1
MISSIONS_MAX = 100
NOM_MAX = 100               # le nom d'une mission, coupé au-delà

_FORME_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def _sans_controle(texte: str) -> str:
    """Sans caractère de contrôle (catégorie Unicode `C*` : `NUL`, sauts de ligne et demi-substituts compris)."""
    return "".join(c for c in texte if not unicodedata.category(c).startswith("C"))


def _identifiant(valeur) -> bool:
    return isinstance(valeur, str) and _FORME_ID.fullmatch(valeur) is not None


# --- La liste des missions : la validation ----------------------------------------------------------------------------------


def valider(corps) -> dict:
    """Le corps du contrat, normalisé : `{"instance", "en_cours", "tronquee", "missions"}` ; `agent_etat.CorpsRefuse`
    sinon. Une clé inconnue s'ignore."""
    refus = agent_etat.CorpsRefuse
    if not isinstance(corps, dict):
        raise refus("Corps illisible.")
    if type(corps.get("format")) is not int or corps["format"] != FORMAT:
        raise refus("Format inconnu.")
    instance = corps.get("instance")
    if not agent_etat.cle_valide(instance):
        raise refus("Clé d'instance refusée.")
    tronquee = corps.get("tronquee")
    if type(tronquee) is not bool:
        raise refus("Liste des missions refusée.")
    brutes = corps.get("missions")
    if not isinstance(brutes, list) or len(brutes) > MISSIONS_MAX:
        raise refus("Liste des missions refusée.")
    missions, vues = [], set()
    for brute in brutes:
        if not isinstance(brute, dict):
            raise refus("Mission illisible.")
        ident, nom = brute.get("id"), brute.get("nom")
        if not _identifiant(ident) or ident in vues:
            raise refus("Identifiant de mission refusé.")
        vues.add(ident)
        nom = _sans_controle(nom)[:NOM_MAX] if isinstance(nom, str) else ""
        if not nom.strip():
            raise refus("Nom de mission refusé.")
        missions.append({"id": ident, "nom": nom})
    en_cours = corps.get("en_cours")
    if en_cours is not None and not _identifiant(en_cours):
        raise refus("Mission en cours refusée.")
    if en_cours not in vues:        # absent de la liste envoyée
        en_cours = None
    return {"instance": instance, "en_cours": en_cours, "tronquee": tronquee, "missions": missions}


# --- La liste des missions : la base ----------------------------------------------------------------------------------------


async def lire(db: AsyncSession, jeton_id: int, instance: str) -> AgentMissions | None:
    """La liste d'une instance de ce jeton, ou `None`."""
    return (
        await db.execute(
            select(AgentMissions).where(AgentMissions.jeton_id == jeton_id, AgentMissions.instance == instance)
        )
    ).scalars().first()


async def ecrire(db: AsyncSession, jeton_id: int, donnees: dict, maintenant: datetime) -> bool:
    """Remplace la liste de cette instance ; faux, rien d'écrit, si le jeton n'est plus actif. Le jeton se relit verrouillé
    (`FOR UPDATE`) jusqu'à la fin de la transaction : une révocation concurrente attend, puis efface la liste. `recu_le`
    avance à chaque envoi, `change_le` seulement si le contenu change. Sans commit : l'appelant le fait."""
    actif = (
        await db.execute(
            select(AgentJeton.id)
            .where(AgentJeton.id == jeton_id, AgentJeton.revoque_le.is_(None))
            .with_for_update()
        )
    ).scalars().first()
    if actif is None:
        return False
    ancienne = await lire(db, jeton_id, donnees["instance"])
    contenu = {cle: donnees[cle] for cle in ("en_cours", "tronquee", "missions")}
    change_le = maintenant
    if ancienne is not None and all(getattr(ancienne, cle) == valeur for cle, valeur in contenu.items()):
        change_le = ancienne.change_le
    valeurs = {"recu_le": maintenant, "change_le": change_le, **contenu}
    await db.execute(
        pg_insert(AgentMissions)
        .values(jeton_id=jeton_id, instance=donnees["instance"], **valeurs)
        .on_conflict_do_update(index_elements=[AgentMissions.jeton_id, AgentMissions.instance], set_=valeurs)
    )
    return True


async def effacer_des_revoques(db: AsyncSession) -> None:
    """Un jeton remplacé ou révoqué : les listes des jetons révoqués s'effacent, dans la transaction de l'appelant, après
    la révocation."""
    revoques = select(AgentJeton.id).where(AgentJeton.revoque_le.is_not(None))
    await db.execute(
        delete(AgentMissions).where(AgentMissions.jeton_id.in_(revoques)).execution_options(synchronize_session=False)
    )


async def effacer_du_jeton(db: AsyncSession, jeton_id: int) -> None:
    """Toutes les listes de ce jeton (son serveur ne se pilote pas). Sans commit."""
    await db.execute(
        delete(AgentMissions).where(AgentMissions.jeton_id == jeton_id).execution_options(synchronize_session=False)
    )


async def effacer_hors(db: AsyncSession, jeton_id: int, instances: list[str]) -> None:
    """Les listes des instances de ce jeton que `instances` (l'état reçu) ne porte plus. Sans commit."""
    await db.execute(
        delete(AgentMissions)
        .where(AgentMissions.jeton_id == jeton_id, AgentMissions.instance.not_in(instances))
        .execution_options(synchronize_session=False)
    )
