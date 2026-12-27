"""Lot « La version de l'agent, instance par instance » -- les règles que le Centre et Discord lisent : le
passage de l'agent, la situation du serveur face à la version désignée, le délai annoncé et la version qui tourne dans
chaque instance.

Des fonctions pures, et une seule lecture de la base (`lire`). Les versions se comparent en nombres, sans le préfixe
`RRA-V`. L'heure est celle que passe l'appelant (`agent_ordres._maintenant`).
"""
from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import agent_etat, agent_ordres
from app.models import AgentEtat, AgentJeton, AgentOrdre, AgentVersionDesignee

PREFIXE = "RRA-V"
PROCHE = timedelta(minutes=10)     # sous ce délai depuis son dernier appel, l'agent repasse dans les 5 minutes


def nue(version: str | None) -> str | None:
    """La version sans le préfixe `RRA-V`."""
    return version.removeprefix(PREFIXE) if version else version


def triplet(version: str | None) -> tuple[int, ...]:
    """`(1, 10, 0)` pour `RRA-V1.10.0` ou `1.10.0` ; vide pour une version absente ou illisible."""
    try:
        return tuple(int(n) for n in nue(version or "").split("."))
    except ValueError:
        return ()


def passage(appel: datetime | None, maintenant: datetime) -> str | None:
    """Le passage de l'agent, d'après son dernier appel du canal : `ecoute` (60 s au plus), `proche` (moins de 10 min),
    `loin` ; nul s'il n'a jamais appelé."""
    if appel is None:
        return None
    age = maintenant - agent_ordres._aware(appel)
    if age <= agent_ordres.ECOUTE:
        return "ecoute"
    return "proche" if age < PROCHE else "loin"


def situation(jeton: AgentJeton | None, designee: AgentVersionDesignee | None) -> str:
    """La situation du serveur face à la version désignée : la première règle qui s'applique."""
    if jeton is None or jeton.annonce_le is None:
        return "muet"
    if designee is None:
        return "sans-designee"
    annoncee, voulue = triplet(jeton.annonce_version), triplet(designee.version)
    if annoncee == voulue:
        return "a-jour"
    if voulue < annoncee:
        return "plus-ancienne"
    # Un échec ou une mise à jour manuelle ne valent que s'ils suivent la désignation et la demande « maintenant ».
    annonce_le = agent_ordres._aware(jeton.annonce_le)
    if (
        jeton.annonce_etat in ("echec", "manuelle")
        and annonce_le > agent_ordres._aware(designee.designee_le)
        and (jeton.maintenant_le is None or annonce_le > agent_ordres._aware(jeton.maintenant_le))
    ):
        return jeton.annonce_etat
    if jeton.annonce_pilotage is not True:
        return "assistant"
    if jeton.maintenant_le is not None:
        return "en-cours"
    return "programmee" if jeton.mode_impose == "automatique" else "a-lancer"


def delai(code: str, passage_: str | None, ordre_actif: bool) -> str | None:
    """Le délai annoncé, pour `en-cours` et `programmee` seuls : `passage`, `5min` ou `heure`."""
    if code not in ("en-cours", "programmee"):
        return None
    if passage_ in ("loin", None):
        return "passage"
    return "5min" if code == "en-cours" and ordre_actif else "heure"


def instance(brute: dict, designee: str | None) -> dict:
    """Une instance de l'état reçu : `{nom, version, code, cible}` ; `version` est celle qui tourne (`agent_service`)."""
    service, pose, attend = brute.get("agent_service"), brute.get("agent_pose"), brute.get("agent_attend")
    if attend and pose:
        code, cible = attend, pose
    elif not service or not pose:
        code, cible = "inconnue", None
    elif triplet(designee) > triplet(pose):
        code, cible = "a-venir", nue(designee)
    else:
        code, cible = "a-jour", None
    return {"nom": brute.get("nom") or brute["cle"], "version": service, "code": code, "cible": cible}


def instances(brutes: list[dict], designee: str | None) -> list[dict] | None:
    """Les instances, dans l'ordre de la vue d'état ; nul quand aucune ne porte les clés de version."""
    if not any("agent_service" in b for b in brutes):
        return None
    return [instance(b, designee) for b in agent_etat.ordonner(brutes)]


async def ordres_de_maj(db: AsyncSession, serveur_id: int, maintenant: datetime) -> list[str]:
    """Les états affichés (`pose`, `remis`) des ordres `agent-maj` actifs de ce serveur."""
    ordres = (
        await db.execute(
            select(AgentOrdre).where(
                AgentOrdre.serveur_id == serveur_id, AgentOrdre.type == "agent-maj",
                AgentOrdre.etat.in_(("pose", "remis")),
            )
        )
    ).scalars().all()
    return [etat for etat in (agent_ordres.etat_affiche(o, maintenant) for o in ordres) if etat in ("pose", "remis")]


async def lire(
    db: AsyncSession, jeton: AgentJeton | None, designee: AgentVersionDesignee | None, maintenant: datetime
) -> dict:
    """Ce que disent d'un serveur son jeton actif, sa version désignée et son dernier état : `{situation, delai, instances,
    instances_vu_le, passage}`. `instances_vu_le` : l'heure du dernier état, seulement quand le serveur est injoignable."""
    code = situation(jeton, designee)
    passage_ = passage(jeton.ordres_appel_le, maintenant) if jeton is not None else None
    ligne = None
    if jeton is not None:
        ligne = (await db.execute(select(AgentEtat).where(AgentEtat.jeton_id == jeton.id))).scalars().first()
    actif = False
    if code == "en-cours" and passage_ in ("ecoute", "proche"):
        actif = bool(await ordres_de_maj(db, jeton.serveur_id, maintenant))
    muet = ligne is not None and agent_etat.injoignable(ligne, maintenant)
    return {
        "situation": code,
        "delai": delai(code, passage_, actif),
        "instances": instances(ligne.instances, designee.version if designee else None) if ligne is not None else None,
        "instances_vu_le": agent_ordres._iso(agent_ordres._aware(ligne.vu_le)) if muet else None,
        "passage": passage_,
    }
