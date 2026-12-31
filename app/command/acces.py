"""Lot « Polish du Centre » -- le diagnostic d'accès : pour un membre, chacun
des dix droits de l'écran Droits, s'il l'a et ce qui le lui ouvre.

`diagnostic` est PURE et ne fait que rejouer, dans le même ordre, les chemins
des vrais résolveurs (`app/capabilities.py`, `app/auth.py`, `app/relances.py`),
qui ne se touchent pas : elle lit un `etat` que `lire_etat` relève en base une
seule fois par appel. L'équivalence avec les résolveurs est un critère du lot
(contrôle de bout en bout, profil par profil, droit par droit)."""
from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import _app_access_role_ids, acces_serveur_ouvert
from app.capabilities import _amis_role_ids, _roles_amies
from app.config import settings
from app.models import AccountCapability, Profile, RoleCapability, Squadron, SquadronMembership
from app.squadron import _resolve_squadron_ids

# Les dix droits de l'écran Droits, dans l'ordre où l'écran les dit (rr-v1.3.0+61 : « Piloter l'agent », après l'Escadre).
DROITS = (
    "app.access",
    "command.access",
    "debrief.access",
    "agent.pilot",
    "event.create",
    "event.edit_any",
    "session.edit",
    "campaign.manage",
    "campaign.delete",
    "relances.destinataire",
)


def diagnostic(pid: int, roles: list[str], archive: bool, etat: dict) -> list[dict]:
    """Pour le profil `pid`, de rôles `roles` (ceux qu'il porte, `roles_snapshot`),
    `archive` s'il est archivé : `[{"cle", "accorde", "source"}]` dans l'ordre de
    `DROITS`. Pure. `source` est le PREMIER chemin qui ouvre le droit, ou `None` ;
    `accorde` vaut `source is not None`. « Rôle » veut dire le premier rôle de
    `sorted(roles)` qui ouvre le droit.

    `etat` : `admins` (ensemble de textes) · `app_roles` (le résolveur
    `_app_access_role_ids`) · `roles_par_droit` (droit -> ensemble de
    rôles, `role_capabilities`) · `comptes_par_droit` (droit -> ensemble de
    profils, `account_capability`) · `adjoint_de` (la désignation de l'escadrille
    où le profil est adjoint ouvert, ou `None`).

    Lot « rr-socle-proprete » (v1.0111) : plus de repli `.env` -- la base fait
    autorité ; muette, l'accès et la création d'évènements ne s'ouvrent à personne
    (hors administrateur).

    Lot « L'accès de tout le serveur » : `serveur` (l'option allumée), `amis`, `amies` et
    `escadrilles` (les rôles des escadrilles actives de l'escadre) ; absents : éteinte. La source
    `serveur` ne se dit que si aucun autre chemin n'ouvre le droit : l'entrée et le module Escadre
    pour une fiche non archivée (ou un porteur d'un rôle de la porte, pour l'Escadre), la création
    d'évènements de même, sauf ami et pilote d'escadrille amie."""
    admin = str(pid) in {str(a) for a in etat["admins"]}
    portes = sorted(str(r) for r in roles)

    def un_role(ouverts) -> Optional[str]:
        ouverts = {str(r) for r in ouverts}
        return next((r for r in portes if r in ouverts), None)

    def role_par_droit(droit: str) -> Optional[str]:
        return un_role(etat["roles_par_droit"].get(droit, ()))

    def compte(droit: str) -> bool:
        return str(pid) in {str(p) for p in etat["comptes_par_droit"].get(droit, ())}

    ouvert = bool(etat.get("serveur"))

    def pilote_amie() -> bool:
        return (
            un_role(etat.get("amies", ())) is not None
            and un_role(etat["app_roles"]) is None
            and un_role(etat.get("escadrilles", ())) is None
        )

    def source(droit: str) -> Optional[dict]:
        if droit == "relances.destinataire":
            # Pas d'administrateur : l'administrateur ne reçoit pas les MP de relance
            # par son seul statut ; un archivé n'est jamais destinataire.
            if archive:
                return None
            r = role_par_droit(droit)
            if r is not None:
                return {"type": "role", "role_id": r}
            return {"type": "compte"} if compte(droit) else None
        if admin:
            return {"type": "admin"}
        if droit == "app.access":
            r = un_role(etat["app_roles"])
            if r is None:
                return {"type": "serveur"} if ouvert and not archive else None
            return {"type": "role", "role_id": r}
        if droit == "command.access":
            r = role_par_droit(droit)
            if r is not None:
                return {"type": "role", "role_id": r}
            if etat["adjoint_de"] is not None:
                return {"type": "adjoint", "escadrille": etat["adjoint_de"]}
            return None
        if droit == "event.create":
            # La base fait autorité SEULE ; muette, personne (hors administrateur).
            r = role_par_droit(droit)
            if r is not None:
                return {"type": "role", "role_id": r}
            if compte(droit):
                return {"type": "compte"}
            if ouvert and not archive and un_role(etat.get("amis", ())) is None and not pilote_amie():
                return {"type": "serveur"}
            return None
        r = role_par_droit(droit)
        if r is not None:
            return {"type": "role", "role_id": r}
        if droit == "debrief.access" and ouvert and (not archive or un_role(etat["app_roles"]) is not None):
            return {"type": "serveur"}
        return None

    out = []
    for droit in DROITS:
        s = source(droit)
        out.append({"cle": droit, "accorde": s is not None, "source": s})
    return out


async def lire_etat(db: AsyncSession, pid: int) -> dict:
    """L'`etat` de `diagnostic`, relevé en base -- une fois par appel, par les
    mêmes lectures que les résolveurs."""
    app_roles = await _app_access_role_ids(db)
    roles_par_droit: dict[str, set] = {}
    for role_id, capability in (
        await db.execute(
            select(RoleCapability.role_id, RoleCapability.capability).where(
                RoleCapability.capability.in_(DROITS)
            )
        )
    ).all():
        roles_par_droit.setdefault(capability, set()).add(str(role_id))
    comptes_par_droit: dict[str, set] = {}
    for profile_id, capability in (
        await db.execute(
            select(AccountCapability.profile_id, AccountCapability.capability).where(
                AccountCapability.capability.in_(DROITS)
            )
        )
    ).all():
        comptes_par_droit.setdefault(capability, set()).add(profile_id)
    adjoint_de = (
        await db.execute(
            select(Squadron.designation)
            .join(SquadronMembership, SquadronMembership.squadron_id == Squadron.id)
            .where(
                SquadronMembership.profile_id == pid,
                SquadronMembership.role == "deputy",
                SquadronMembership.ended_at.is_(None),
                # Lot « Le Centre côté serveur » : l'adjoint suit le statut de son escadrille.
                Squadron.status == "actif",
            )
            .order_by(Squadron.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    ouvert = await acces_serveur_ouvert(db)
    escadrilles: set = set()
    if ouvert:
        escadrilles = {
            str(r)
            for r in (
                await db.execute(
                    select(Squadron.discord_role_id).where(
                        Squadron.status == "actif",
                        Squadron.amie.is_(False),
                        Squadron.discord_role_id.is_not(None),
                    )
                )
            ).scalars().all()
        }
    return {
        "serveur": ouvert,
        "amis": await _amis_role_ids(db) if ouvert else set(),
        "amies": await _roles_amies(db) if ouvert else set(),
        "escadrilles": escadrilles,
        "admins": settings.admin_ids_set,
        "app_roles": set(app_roles),
        "roles_par_droit": roles_par_droit,
        "comptes_par_droit": comptes_par_droit,
        "adjoint_de": adjoint_de,
    }


# Lot « rr-diag-garde-free-agent » : ce qui garde la fiche d'un membre sans escadrille.
def gardes(pid: int, roles, admins, porte, amis, amies, ouvert: bool = False) -> list[dict]:
    """TOUT ce qui garde la fiche du profil `pid` à l'appel : `{"type": "admin"}`,
    puis, pour chaque rôle de `sorted(roles)`, une seule entrée `{"type", "role_id"}`
    par le premier cas vrai -- `acces` (`porte`), `ami` (`amis`), `amie` (`amies`).
    Pure ; liste vide = rien ne la garde (même verdict que `appel.peut_entrer`). Lot « L'accès de
    tout le serveur » : option allumée (`ouvert`) et rien d'autre, `{"type": "serveur"}` -- l'appel
    garde la fiche d'un membre du serveur."""
    out: list[dict] = []
    if str(pid) in {str(a) for a in admins}:
        out.append({"type": "admin"})
    for r in sorted(str(r) for r in roles):
        if r in porte:
            out.append({"type": "acces", "role_id": r})
        elif r in amis:
            out.append({"type": "ami", "role_id": r})
        elif r in amies:
            out.append({"type": "amie", "role_id": r})
    if ouvert and not out:
        out.append({"type": "serveur"})
    return out


async def lire_gardes(db: AsyncSession, profil: Profile, roles: list[str]) -> Optional[list[dict]]:
    """Les `gardes` du profil, s'il est Free Agent : `None` s'il est archivé ou a au
    moins une appartenance ouverte, quelle que soit l'escadrille. Lot
    « rr-diag-free-agent-retouche » : `None` aussi quand ses rôles le rattachent à
    une escadrille -- l'appel y rangera la fiche. Les rôles qui gardent sont
    relevés par les trois lectures de l'appel."""
    if profil.archived_at is not None:
        return None
    ouverte = (
        await db.execute(
            select(SquadronMembership.profile_id)
            .where(
                SquadronMembership.profile_id == profil.id,
                SquadronMembership.ended_at.is_(None),
            )
            .limit(1)
        )
    ).first()
    if ouverte is not None:
        return None
    if await _resolve_squadron_ids(db, set(roles)):
        return None
    return gardes(
        profil.id,
        roles,
        settings.admin_ids_set,
        await _app_access_role_ids(db),
        await _amis_role_ids(db),
        await _roles_amies(db),
        await acces_serveur_ouvert(db),
    )
