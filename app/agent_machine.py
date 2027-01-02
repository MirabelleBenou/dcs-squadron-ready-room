"""Lot « rr-v2.0.1+48 » -- arrêter la machine du serveur DCS depuis la Ready Room : les règles de `machine-arreter` et de
`machine-annuler` (ce que leur pose vérifie et écrit), le contrôle qu'appelle chaque pose d'un autre ordre tant qu'un arrêt
court, la règle « éteint », la ligne de journal du résultat et ce que le Centre ajoute à l'état de chaque serveur.

Les deux ordres visent le serveur entier, sans instance. Leur droit est `capabilities.peut_gerer_missions`, que la route
vérifie. Leurs types, ce que l'agent en lit et leurs étapes sont dans `agent_ordres`. L'heure est celle de
`agent_ordres._maintenant`, que les appelants passent.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import agent_etat, agent_ordres
from app.command import journal
from app.models import AgentEtat, AgentJeton, AgentOrdre, Profile

JOUEURS_VUS_MAX = 1000
# Après son `fait`, un appel de l'agent venu moins de ce temps après le résultat (une requête déjà partie) ne ramène pas
# l'écran à la normale.
SILENCE = timedelta(minutes=2)
DETAIL_EN_COURS = "Un arrêt de la machine est en cours."
DETAIL_ETEINTE = "Machine éteinte."
# Après le préavis, l'arrêt ne s'annule plus.
_SANS_RETOUR = ("fermeture", "envoi")


def _refus(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


# --- Le corps de la requête -------------------------------------------------------------------------------------------------


def lire_le_preavis(valeur) -> int:
    """`preavis_s` d'un `machine-arreter` : l'entier 0, 60 ou 300 ; `422` sinon."""
    from app.agent_missions import PREAVIS      # local : `agent_missions` importe ce module

    if type(valeur) is not int or valeur not in PREAVIS:
        raise _refus(422, "Préavis refusé.")
    return valeur


def lire_les_joueurs_vus(valeur) -> int:
    """`joueurs_vus` : le total affiché à la confirmation, un entier de 0 à 1000 (un booléen n'en est pas un) ; `422`
    sinon."""
    if type(valeur) is not int or not 0 <= valeur <= JOUEURS_VUS_MAX:
        raise _refus(422, "Nombre de joueurs refusé.")
    return valeur


# --- Pendant qu'un arrêt court ------------------------------------------------------------------------------------------------


async def arret_en_cours(db: AsyncSession, serveur_id: int, maintenant: datetime) -> AgentOrdre | None:
    """Le `machine-arreter` actif (état affiché `pose` ou `remis`) de ce serveur, ou `None`."""
    actifs = await agent_ordres.actifs_de_mission(
        db, maintenant, serveur_id, types=(agent_ordres.TYPE_ARRETER_MACHINE,)
    )
    return actifs[-1] if actifs else None


async def refuser_si_arret(db: AsyncSession, serveur_id: int, maintenant: datetime) -> None:
    """Le contrôle qu'appelle chaque pose d'un autre ordre de ce serveur : `409` tant qu'un arrêt court. L'appelant tient
    `verrouiller_emission`."""
    if await arret_en_cours(db, serveur_id, maintenant) is not None:
        raise _refus(409, DETAIL_EN_COURS)


# --- « Éteint » -------------------------------------------------------------------------------------------------------------


async def derniers_arrets(db: AsyncSession) -> dict[int, AgentOrdre]:
    """Le dernier `machine-arreter` de chaque serveur, quel que soit son état. Une seule requête ; un ordre que la purge
    de la file a emporté ne se retrouve pas."""
    lignes = (await db.execute(
        select(AgentOrdre)
        .where(AgentOrdre.type.in_((agent_ordres.TYPE_ARRETER_MACHINE,)))
        .order_by(AgentOrdre.emis_le.desc(), AgentOrdre.id.desc())
        .limit(agent_ordres.GARDER)
    )).scalars().all()
    derniers: dict[int, AgentOrdre] = {}
    for ordre in lignes:        # du plus récent au plus ancien : le premier de chaque serveur
        derniers.setdefault(ordre.serveur_id, ordre)
    return derniers


def est_eteinte(arret: AgentOrdre | None, jeton: AgentJeton | None, vu_le: datetime | None) -> bool:
    """La machine est éteinte : le dernier `machine-arreter` est `fait`, le jeton actif a été émis avant ce résultat, et
    aucun signe de l'agent (canal, `.rrlog`, annonce de version, état : `vu_le`) ne le dépasse de 2 min ou plus. Pure."""
    if arret is None or arret.etat != "fait" or arret.rendu_le is None or jeton is None:
        return False
    rendu_le = agent_ordres._aware(arret.rendu_le)
    if agent_ordres._aware(jeton.emis_le) >= rendu_le:
        return False
    signes = (jeton.ordres_appel_le, jeton.dernier_envoi_le, jeton.annonce_le, vu_le)
    return all(agent_ordres._aware(s) - rendu_le < SILENCE for s in signes if s is not None)


async def refuser_si_eteinte(db: AsyncSession, jeton: AgentJeton, etat: AgentEtat | None) -> None:
    """`409` « Machine éteinte. » ; `etat` : le dernier état de ce jeton, ou `None`."""
    arret = (await derniers_arrets(db)).get(jeton.serveur_id)
    if est_eteinte(arret, jeton, etat.vu_le if etat is not None else None):
        raise _refus(409, DETAIL_ETEINTE)


# --- La pose -----------------------------------------------------------------------------------------------------------------


async def preparer(
    db: AsyncSession, jeton: AgentJeton | None, *, preavis_s: int, joueurs_vus: int, demandee, maintenant: datetime
) -> dict:
    """Vérifie, dans l'ordre, qu'un `machine-arreter` peut se poser (le premier refus arrête), et rend les colonnes à
    écrire. Ni `pilotable`, ni l'état d'une instance, ni un `pause-auto` en attente, ni un ordre d'entretien ne
    l'empêchent. L'appelant tient `verrouiller_emission`."""
    from app import agent_missions      # local : `agent_missions` importe ce module

    agent_missions.verifier_le_jeton(jeton, agent_ordres.TYPE_ARRETER_MACHINE)
    etat = (await db.execute(select(AgentEtat).where(AgentEtat.jeton_id == jeton.id))).scalars().first()
    # L'arrêt en cours se lit avant « éteinte » (comme `agent_missions._instance_recue`) : un résultat qui arrive entre les
    # deux lectures se voit à la seconde.
    await refuser_si_arret(db, jeton.serveur_id, maintenant)
    await refuser_si_eteinte(db, jeton, etat)
    if etat is None or agent_etat.injoignable(etat, maintenant):
        raise _refus(409, "Serveur injoignable.")
    occupants = await agent_ordres.actifs_de_mission(
        db, maintenant, jeton.serveur_id, types=(*agent_ordres.TYPES_OCCUPANTS, agent_ordres.TYPE_DEPOSER)
    )
    if occupants:
        raise _refus(409, "Un ordre est déjà en cours sur ce serveur.")
    # Un joueur que l'écran n'avait pas vu : sans lui, rien ne le préviendrait. Un compte inconnu vaut 0.
    if not joueurs_vus and not preavis_s and any((i.get("joueurs") or 0) > 0 for i in etat.instances):
        raise _refus(409, "Des joueurs sont connectés.")
    return {
        "preavis_s": preavis_s,
        "preavis_texte": agent_missions.texte_du_preavis(agent_ordres.TYPE_ARRETER_MACHINE, preavis_s, demandee, None),
        "joueurs_vus": joueurs_vus,
    }


async def annuler(
    db: AsyncSession, serveur_id: int | None, jeton: AgentJeton | None, annule, maintenant: datetime
) -> tuple[AgentOrdre, dict | None]:
    """L'annulation de l'arrêt `annule` de ce serveur, aux règles d'`agent_missions.annuler`. Encore `pose` : l'App
    l'annule seule et rend `(visé, None)`. Remis, actif, avec un préavis, avant la fermeture de DCS : rend
    `(visé, colonnes du machine-annuler à poser)`. Sinon un refus. Sans commit ni signal ; l'appelant tient
    `verrouiller_emission`."""
    from app import agent_missions      # local : `agent_missions` importe ce module

    vise = None
    if serveur_id is not None and agent_missions._identifiant(annule):
        vise = await agent_ordres.ordre_du_serveur(db, annule, serveur_id)
    if vise is None or vise.type != agent_ordres.TYPE_ARRETER_MACHINE:
        raise _refus(404, "Ordre inconnu.")
    if agent_ordres.etat_affiche(vise, maintenant) == "pose":
        if await agent_ordres.annuler_le_pose(db, vise.id, maintenant, serveur_id=serveur_id):
            return vise, None
        # L'agent l'a pris entre la lecture et l'écriture : on le relit.
        vise = await agent_ordres.ordre_du_serveur(db, vise.id, serveur_id)
    if not (
        vise is not None and agent_ordres.etat_affiche(vise, maintenant) == "remis" and vise.preavis_s
        and vise.etape not in _SANS_RETOUR
    ):
        raise _refus(409, "Rien à annuler.")
    agent_missions.verifier_le_jeton(jeton, agent_ordres.TYPE_ANNULER_MACHINE)
    actifs = await agent_ordres.actifs_de_mission(
        db, maintenant, serveur_id, types=(agent_ordres.TYPE_ANNULER_MACHINE,)
    )
    if any(o.annule == vise.id for o in actifs):
        raise _refus(409, "Annulation déjà demandée.")
    return vise, {"annule": vise.id}


# --- Le journal ---------------------------------------------------------------------------------------------------------------


def precisions_du_journal(preavis_s: int, joueurs_vus: int) -> tuple[str, str]:
    """Ce que l'objet d'`agent.ordre.pose` ajoute au type d'un `machine-arreter`."""
    preavis = f"préavis {preavis_s // 60} min" if preavis_s else "sans préavis"
    return preavis, f"{joueurs_vus} joueur{'s' if joueurs_vus > 1 else ''}"


async def consigner_le_resultat(db: AsyncSession, ordre_id: str, serveur_id: int) -> None:
    """`agent.machine.rendu`, au nom de l'auteur du `machine-arreter` si son profil existe encore, dans la transaction
    du résultat, qui vient d'écrire l'ordre ; tout autre ordre n'écrit rien. Sans commit."""
    ordre = await agent_ordres.ordre_du_serveur(db, ordre_id, serveur_id)
    if ordre is None or ordre.type != agent_ordres.TYPE_ARRETER_MACHINE or not (ordre.par_id or "").isdigit():
        return
    if await db.get(Profile, int(ordre.par_id)) is None:
        return
    from app.agent import objet_du_geste, serveurs      # local : `app.agent` importe ce module

    serveur = next((s for s in await serveurs(db) if s.id == serveur_id), None)
    objet = " · ".join(p for p in (ordre.etat, ordre.detail) if p)
    journal.consigner(
        db, {"id": ordre.par_id}, "agent.machine.rendu", objet=await objet_du_geste(db, serveur, objet), toujours=True
    )


# --- Ce que lit le Centre ---------------------------------------------------------------------------------------------------


async def completer_l_etat(db: AsyncSession, etat: dict, jetons: dict[int, AgentJeton], actifs: list) -> dict:
    """Ajoute à chaque serveur de la vue `etat` (`agent_etat.vue`) `machine_ordre`, l'arrêt actif (nul sinon), et
    `eteint` (`{"le", "par"}`, nul sinon) ; éteint, son `etat` devient « eteint » et `comptes` est nul, ses instances
    restent celles du dernier état. `actifs` : les ordres actifs, du plus ancien au plus récent. Une requête, quel que
    soit le nombre de serveurs. Le Centre seul : Discord lit `agent_etat.vue`."""
    arrets = await derniers_arrets(db)
    en_cours = {o.serveur_id: o for o in actifs if o.type == agent_ordres.TYPE_ARRETER_MACHINE}
    annules = {o.annule for o in actifs if o.type == agent_ordres.TYPE_ANNULER_MACHINE}
    for serveur in etat["serveurs"]:
        o = en_cours.get(serveur["id"])
        serveur["machine_ordre"] = None if o is None else {
            "id": o.id,
            "etape": o.etape,
            "preavis_s": o.preavis_s,
            "emis_le": agent_ordres._iso(o.emis_le),
            "remis_le": agent_ordres._iso(o.remis_le),
            "annulation": o.id in annules,
        }
        serveur["eteint"] = None
        arret = arrets.get(serveur["id"])
        vu_le = datetime.fromisoformat(serveur["vu_le"]) if serveur["vu_le"] else None
        if est_eteinte(arret, jetons.get(serveur["id"]), vu_le):
            serveur["etat"] = "eteint"
            serveur["comptes"] = None
            serveur["eteint"] = {"le": agent_ordres._iso(agent_ordres._aware(arret.rendu_le)), "par": arret.par_nom}
    return etat
