"""L'administrateur hors effectif (lot « rr-admin-hors-effectif », change R183 ;
au registre en R1004).

La règle : un profil NON archivé est HORS EFFECTIF quand les trois conditions
tiennent -- il est administrateur de l'application (`ADMIN_IDS` ou nommé), il
n'a aucune appartenance ouverte à une escadrille active, et sa photo de rôles
(`roles_snapshot`) ne croise aucun rôle d'Accès à l'application. Tout autre
profil non archivé est dans l'effectif, comme avant (une escadrille active,
sinon Free Agent).

Un tel administrateur garde son accès (la porte et `appliquer_roles` ne
changent pas) ; il ne paraît simplement dans aucune liste de l'effectif --
membres, hebdo, ordre de bataille, relances -- et n'est pas archivé : il
n'entre pas aux Archives. Un rôle d'accès ou d'escadrille reçu plus tard le
fait entrer. Aucune colonne, aucune migration : la règle se lit.

Lot « rr-acces-premiere-connexion » : option « tout le serveur Discord » allumée, est aussi HORS
EFFECTIF la fiche JAMAIS VENUE -- sans rôle (`sans_role`) et pas venue (`venues` : ni connexion, ni
réponse à un évènement). On masque seulement : la fiche, son accès et les Archives ne changent pas.
"""
from __future__ import annotations

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.auth import _app_access_role_ids, acces_serveur_ouvert
from app.capabilities import _amis_role_ids, _roles_amies
from app.config import settings
from app.models import Presence, Profile, Squadron, SquadronMembership


def est_hors_effectif(
    profile_id: int,
    roles_snapshot,
    en_escadrille: bool,
    porte: set[str],
    admins: set[str],
) -> bool:
    """Pure. Vrai quand le profil est administrateur, hors de toute escadrille
    active, et sans rôle d'Accès à l'application dans sa photo de rôles."""
    if str(profile_id) not in admins or en_escadrille:
        return False
    roles = {str(r) for r in (roles_snapshot or [])}
    return not (roles & porte)


async def fiches_amies(db: AsyncSession) -> set[int]:
    """Lot « Les escadrilles amies » (R1094 ②) : les identifiants des fiches d'un pilote
    d'escadrille amie (`Profile.escadrille_amie_id`). Elles ne sont ni à l'effectif de l'Escadre
    ni à l'annuaire du Centre ; elles paraissent à la Planche, au Tableau hebdo et au choix du
    pilote d'un bordereau, sous le nom de leur amie. Une requête."""
    return set((await db.execute(
        select(Profile.id).where(Profile.escadrille_amie_id.is_not(None))
    )).scalars().all())


async def sans_role(db: AsyncSession) -> set[int]:
    """Lot « rr-acces-premiere-connexion » : les identifiants des fiches SANS RÔLE -- non archivée,
    ni administrateur, ni rôle de la porte, ni rôle ami, ni rôle d'une escadrille amie, sans
    escadrille amie, sans appartenance ouverte à une escadrille active de l'escadre (réserve
    comprise). Elles ne tiennent qu'à l'option « tout le serveur Discord »."""
    gardent = await _app_access_role_ids(db) | await _amis_role_ids(db) | await _roles_amies(db)
    en_escadrille = set((await db.execute(
        select(SquadronMembership.profile_id)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(SquadronMembership.ended_at.is_(None), Squadron.status == "actif", Squadron.amie.is_(False))
    )).scalars().all())
    profils = (await db.execute(
        select(Profile.id, Profile.roles_snapshot, Profile.escadrille_amie_id).where(Profile.archived_at.is_(None))
    )).all()
    return {
        pid
        for pid, roles, amie in profils
        if str(pid) not in settings.admin_ids_set
        and pid not in en_escadrille
        and amie is None
        and not ({str(r) for r in (roles or [])} & gardent)
    }


async def venues(db: AsyncSession) -> set[int]:
    """Lot « rr-acces-premiere-connexion » : les identifiants des fiches VENUES -- connectées au
    moins une fois (`last_login_at`), ou au moins une réponse à un évènement à leur nom, quel que
    soit l'état (une réponse retirée supprime sa ligne). Une requête."""
    return set((await db.execute(
        select(Profile.id).where(
            or_(Profile.last_login_at.is_not(None), Profile.id.in_(select(Presence.profile_id)))
        )
    )).scalars().all())


async def sans_role_jamais_venus(db: AsyncSession) -> set[int]:
    """Lot « rr-acces-premiere-connexion » : les fiches sans rôle et pas venues, que l'option soit
    allumée ou éteinte (le compte rendu de l'appel en a besoin à l'extinction)."""
    return await sans_role(db) - await venues(db)


async def jamais_venus(db: AsyncSession) -> set[int]:
    """Lot « rr-acces-premiere-connexion » : les fiches JAMAIS VENUES. Vide quand l'option « tout
    le serveur Discord » est éteinte, sans aucune autre requête que la lecture de l'option."""
    if not await acces_serveur_ouvert(db):
        return set()
    return await sans_role_jamais_venus(db)


async def _administrateurs_dehors(db: AsyncSession) -> set[int]:
    """La part des administrateurs de `hors_effectif`. Deux requêtes (les profils non archivés avec
    leur photo de rôles ; les appartenances ouvertes à une escadrille active), plus celle de la
    porte, en cache ; aucune sans administrateur."""
    admins = settings.admin_ids_set
    if not admins:
        return set()
    porte = await _app_access_role_ids(db)
    profils = (await db.execute(
        select(Profile.id, Profile.roles_snapshot).where(Profile.archived_at.is_(None))
    )).all()
    en_escadrille = set((await db.execute(
        select(SquadronMembership.profile_id)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(SquadronMembership.ended_at.is_(None), Squadron.status == "actif")
    )).scalars().all())
    return {
        pid for pid, snapshot in profils
        if est_hors_effectif(pid, snapshot, pid in en_escadrille, porte, admins)
    }


async def hors_effectif(db: AsyncSession) -> set[int]:
    """Les identifiants des profils non archivés hors effectif : les administrateurs hors effectif
    (`est_hors_effectif`), et les fiches jamais venues (`jamais_venus`, lot
    « rr-acces-premiere-connexion » : option « tout le serveur Discord » allumée seulement)."""
    return await _administrateurs_dehors(db) | await jamais_venus(db)


async def reserve_seule(db: AsyncSession) -> set[int]:
    """Lot « Un membre peut appartenir à plusieurs escadrilles » : les
    identifiants des profils dont TOUTES les appartenances ouvertes sont sur des escadrilles
    actives de réserve, et qui en ont au moins une. Un tel membre entre au portail, répond, vole,
    a son Dossier ; il n'est ni candidat aux relances, ni compté par l'appel. Une requête."""
    return set((await db.execute(
        select(SquadronMembership.profile_id)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(SquadronMembership.ended_at.is_(None))
        .group_by(SquadronMembership.profile_id)
        .having(func.bool_and((Squadron.status == "actif") & Squadron.reserve.is_(True)))
    )).scalars().all())


async def deux_actives(db: AsyncSession) -> set[int]:
    """Lot « Un membre peut appartenir à plusieurs escadrilles » : les identifiants
    des profils qui ont au moins DEUX appartenances ouvertes sur des escadrilles actives qui ne
    sont pas de réserve -- l'App garde les deux et n'a pas de principale pour eux ; le Centre les
    signale (`GET /command/members`, `deux_actives`). Une requête.

    Lot « Rejoindre une escadrille depuis Discord » : dès qu'une escadrille est ouverte à Discord
    (`entree_discord` : `libre` ou `validation`), l'escadre admet plusieurs actives -- plus rien à signaler."""
    autre = aliased(Squadron)
    return set((await db.execute(
        select(SquadronMembership.profile_id)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(
            SquadronMembership.ended_at.is_(None),
            Squadron.status == "actif",
            Squadron.reserve.is_(False),
            ~select(autre.id).where(
                or_(autre.entree_discord == "libre", autre.entree_discord == "validation")
            ).exists(),
        )
        .group_by(SquadronMembership.profile_id)
        .having(func.count() >= 2)
    )).scalars().all())
