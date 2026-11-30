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

from sqlalchemy import select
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
