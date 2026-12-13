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
"""
from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import _app_access_role_ids
from app.config import settings
from app.models import Profile, Squadron, SquadronMembership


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


async def hors_effectif(db: AsyncSession) -> set[int]:
    """Les identifiants des profils non archivés hors effectif. Deux requêtes
    (les profils non archivés avec leur photo de rôles ; les appartenances
    ouvertes à une escadrille active), plus celle de la porte, en cache."""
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
    signale (`GET /command/members`, `deux_actives`). Une requête."""
    return set((await db.execute(
        select(SquadronMembership.profile_id)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(
            SquadronMembership.ended_at.is_(None),
            Squadron.status == "actif",
            Squadron.reserve.is_(False),
        )
        .group_by(SquadronMembership.profile_id)
        .having(func.count() >= 2)
    )).scalars().all())
