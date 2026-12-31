"""Escadrille : résolution + appartenance datée, lecture base de
`name_strip_tokens` — Lot 2.2b (couche d'entités partagée, phase 2).

Ce module remplace, pour la partie DYNAMIQUE (lecture/écriture), ce qui
vivait avant comme un simple aller-retour de chaîne dans `Profile.squadron`
et une property statique de `Settings`. Quatre points d'entrée :

- `sync_squadron_membership()` — clôt/ouvre les appartenances d'un profil
  (cf. brief §5 ; une par escadrille dont il porte le rôle, depuis le lot
  « Un membre peut appartenir à plusieurs escadrilles ») et renvoie le nom à
  mettre en cache sur `Profile.squadron` / la session (les désignations
  jointes par « · »). Appelée par `appliquer_roles()` — TOUJOURS après l'upsert
  du profil (la FK `squadron_membership.profile_id` l'impose). C'est
  l'UNIQUE point d'écriture de `Profile.squadron` (cf. brief §6) : la
  fonction upsert du profil elle-même n'écrit plus ce champ.

- `appliquer_roles()` — lot « L'appel » : la fonction UNIQUE qui applique
  les rôles Discord d'un profil — photo des rôles, appartenance, date
  d'archive. Appelée par la connexion (`app/auth.py`), le clic RSVP
  (`app/discord_rsvp.py`) et l'appel (`app/appel.py`).

- `get_name_strip_tokens()` — le préfixe de l'escadre et l'identifiant de
  TOUTES les escadrilles (actives et en sommeil), lus en base. Remplace l'ancienne property
  `Settings.name_strip_tokens` (qui n'avait pas accès à la base) ; même
  contrat exact (dédup insensible à la casse, tri par longueur
  décroissante) — cf. brief §7, porte P4.

- `reconcile_squadrons_from_env()` — réconciliation "au démarrage" (cf.
  brief G3, cadrage CC §4) : depuis le lot « rr-socle-proprete » (v1.0111),
  seulement le filet de la ligne `wing` (recréée depuis `WING_TAG` si sa
  table est muette) ; les escadrilles vivent en base. Appelée en tâche de
  fond non bloquante depuis le lifespan de `app/main.py`, sur le même
  modèle que `discord_rsvp.reconcile_discord_surface()`.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Profile, Squadron, SquadronMembership, Wing

logger = logging.getLogger(__name__)

FREE_AGENT = "Free Agent"


# Lot « Un membre peut appartenir à plusieurs escadrilles » : le séparateur des désignations
# jointes, dans `Profile.squadron` (cache d'affichage), la session et la case de l'appel.
SEP_ESCADRILLES = " · "


# Lot « Rejoindre une escadrille depuis Discord » : un geste d'un même pilote à la fois, et l'instant du dernier
# rôle que le bot lui a écrit -- pour que l'appel, qui lit tous les membres avant d'appliquer, ne défasse pas un
# geste fait pendant qu'il lisait. En mémoire (l'App tient en un processus) ; un verrou disparaît avec son dernier
# porteur, une écriture de plus d'une heure s'efface.
_verrous: WeakValueDictionary = WeakValueDictionary()
_ecritures_de_role: dict[int, float] = {}
_DUREE_ECRITURE_S = 3600.0


def verrou_personne(profile_id: int) -> asyncio.Lock:
    """Le verrou du pilote : le même pour tous tant que quelqu'un le tient ou l'attend."""
    verrou = _verrous.get(profile_id)
    if verrou is None:
        verrou = _verrous[profile_id] = asyncio.Lock()
    return verrou


def noter_ecriture_role(profile_id: int) -> None:
    maintenant = time.monotonic()
    for pid, instant in list(_ecritures_de_role.items()):
        if maintenant - instant > _DUREE_ECRITURE_S:
            del _ecritures_de_role[pid]
    _ecritures_de_role[profile_id] = maintenant


def role_ecrit_depuis(profile_id: int, debut: float) -> bool:
    """Le bot a-t-il écrit un rôle de ce pilote depuis `debut` (`time.monotonic`) ?"""
    instant = _ecritures_de_role.get(profile_id)
    return instant is not None and instant >= debut


def joindre_escadrilles(designations: list[str]) -> str | None:
    """Lot « Un membre peut appartenir à plusieurs escadrilles » : les désignations jointes par
    « · », dans l'ordre reçu (celui des ids) ; `None` s'il n'y en a aucune. Pure."""
    return SEP_ESCADRILLES.join(designations) if designations else None


async def _resolve_squadron_ids(
    db: AsyncSession, member_role_ids: set[str]
) -> list[int]:
    """Lot « Un membre peut appartenir à plusieurs escadrilles » : les ids de TOUTES les
    escadrilles ACTIVES et non amies dont le rôle Discord de rattachement figure dans
    `member_role_ids`, dans l'ordre de la table (`Squadron.id` croissant = ordre de semis, cf.
    docstring du modèle) -- jamais l'ordre des rôles du membre. Une escadrille de réserve est une
    escadrille active : elle est résolue comme les autres. Les escadrilles en sommeil n'ont pas
    de rôle Discord (`discord_role_id IS NULL`) : la clause `IS NOT NULL` les exclut déjà, mais on
    le documente explicitement -- elles ne sont JAMAIS résolues. Liste vide : aucune escadrille.

    Remplace `_resolve_squadron_id`, qui ne retenait que la première (sans rien dire)."""
    result = await db.execute(
        select(Squadron.id, Squadron.discord_role_id)
        .where(
            Squadron.status == "actif",
            Squadron.discord_role_id.is_not(None),
            # Lot « Les escadrilles amies » (R1091) : une escadrille amie est hors de
            # l'escadre, elle ne place jamais un profil dans l'organigramme.
            Squadron.amie.is_(False),
        )
        .order_by(Squadron.id.asc())
    )
    return [
        squadron_id
        for squadron_id, discord_role_id in result.all()
        if discord_role_id in member_role_ids
    ]


async def designations_ouvertes(db: AsyncSession, profile_ids) -> dict[int, list[str]]:
    """Lot « Un membre peut appartenir à plusieurs escadrilles » : `profile_id` -> les
    désignations de ses appartenances OUVERTES, dans l'ordre des ids d'escadrille ; aucune entrée
    pour un profil sans appartenance ouverte. UNE requête pour tous les profils -- la lecture des
    listes (planification, sessions) range un membre sous CHACUNE de ses escadrilles, jamais par
    la chaîne en cache `Profile.squadron`."""
    ids = {int(pid) for pid in profile_ids if pid}
    if not ids:
        return {}
    out: dict[int, list[str]] = {}
    for pid, designation in (await db.execute(
        select(SquadronMembership.profile_id, Squadron.designation)
        .join(Squadron, Squadron.id == SquadronMembership.squadron_id)
        .where(SquadronMembership.profile_id.in_(ids), SquadronMembership.ended_at.is_(None))
        .order_by(Squadron.id.asc())
    )).all():
        out.setdefault(pid, []).append(designation)
    return out


async def _resolve_escadrille_amie_id(
    db: AsyncSession, member_role_ids: set[str]
) -> int | None:
    """Lot « Les escadrilles amies » (R1094) : l'id de la PREMIÈRE escadrille ACTIVE ET AMIE
    (`Squadron.id` croissant) dont le rôle Discord figure dans `member_role_ids`. Sœur de
    `_resolve_squadron_id`, qui ignore les amies. Seule : l'escadre prime (R1094 ⑤), c'est
    l'appelant qui décide."""
    result = await db.execute(
        select(Squadron.id, Squadron.discord_role_id)
        .where(
            Squadron.status == "actif",
            Squadron.discord_role_id.is_not(None),
            Squadron.amie.is_(True),
        )
        .order_by(Squadron.id.asc())
    )
    for squadron_id, discord_role_id in result.all():
        if discord_role_id in member_role_ids:
            return squadron_id
    return None


async def _amie_hors_escadre(
    db: AsyncSession,
    member_role_ids: set[str],
    profile_id: int | None,
    porte: set[str] | None = None,
) -> int | None:
    """Lot « Les escadrilles amies » (R1094 ⑤) : l'escadrille amie d'un membre que
    l'escadre ne réclame pas. None -- l'escadre prime aussi par la porte -- si le profil est
    administrateur, ou si ses rôles croisent la porte (`_app_access_role_ids` ; `porte`, quand
    l'appelant l'a déjà lue) : un porteur de l'accès au portail n'est jamais pilote d'amie, le
    portail et le bot disent la même chose."""
    if profile_id is not None and str(profile_id) in settings.admin_ids_set:
        return None
    if porte is None:
        # Import local : `app.auth` importe ce module.
        from app.auth import _app_access_role_ids

        porte = await _app_access_role_ids(db)
    if member_role_ids & porte:
        return None
    return await _resolve_escadrille_amie_id(db, member_role_ids)


async def amie_du_membre(
    db: AsyncSession,
    member_role_ids: set[str],
    profile_id: int | None = None,
    porte: set[str] | None = None,
) -> int | None:
    """Lot « Les escadrilles amies » (R1094 ⑤) : l'escadrille amie d'un membre, ou None --
    None s'il se résout à une escadrille de l'escadre, s'il passe la porte du portail ou s'il
    est administrateur (l'escadre prime). Une seule règle pour la synchro de la fiche
    (`sync_squadron_membership`) et pour le clic du bot."""
    if await _resolve_squadron_ids(db, member_role_ids):
        return None
    return await _amie_hors_escadre(db, member_role_ids, profile_id, porte)


async def sync_squadron_membership(
    db: AsyncSession, profile_id: int, member_role_ids: set[str]
) -> str:
    """Clôt/ouvre les appartenances escadrille du profil (cf. brief §5) et
    renvoie le nom à mettre en cache (`Profile.squadron`, session). DOIT
    être appelée APRÈS l'upsert du profil (FK). Reste appelable SANS
    requête ni session (cf. brief G4) : ne dépend que de `db` et des ids
    déjà résolus par l'appelant (`appliquer_roles`, pour la connexion, le
    clic RSVP et l'appel).

    Lot « Un membre peut appartenir à plusieurs escadrilles » -- une appartenance par escadrille
    dont le membre porte le rôle (`_resolve_squadron_ids`, toutes à égalité) :
    - une appartenance ouverte dont l'escadrille est dans la liste -> ne rien faire (`started_at`
      et le rang ne sont jamais réécrits) ;
    - une appartenance ouverte dont l'escadrille n'y est plus -> close, à maintenant, elle seule ;
    - une escadrille de la liste sans appartenance ouverte -> en ouvre une ;
    - plus aucune escadrille -> toutes closes sans rouvrir (Free Agent, historique conservé).
    Le nom en cache est la suite des désignations des appartenances ouvertes, jointes par « · »
    dans l'ordre des ids (« Free Agent » si aucune, comme avant)."""
    resolved_ids = await _resolve_squadron_ids(db, member_role_ids)

    open_memberships = (
        await db.execute(
            select(SquadronMembership).where(
                SquadronMembership.profile_id == profile_id,
                SquadronMembership.ended_at.is_(None),
            )
        )
    ).scalars().all()

    now = datetime.now(timezone.utc)

    a_clore = [m for m in open_memberships if m.squadron_id not in resolved_ids]
    for membership in a_clore:
        membership.ended_at = now
    if a_clore:
        await db.flush()  # clôtures envoyées avant les ouvertures -- aucune ligne ouverte en double pour (profil, escadrille)

    deja_ouvertes = {m.squadron_id for m in open_memberships if m.squadron_id in resolved_ids}
    for resolved_id in resolved_ids:
        if resolved_id in deja_ouvertes:
            continue  # identique -> ne rien faire, ne pas réécrire started_at ni le rang
        # Phase 3, lot 3.1 (spec Socle v1.1 §9) -- si le profil a déjà
        # porté une appartenance CLOSE sur la MÊME escadrille, le role
        # de la plus récente (ended_at maximal) est reporté. Sinon,
        # 'member'. Neutralise la perte silencieuse de commandement
        # qu'un incident de résolution Discord provoquerait sinon (clôture
        # puis réouverture sur la même escadrille, role qui repartirait à
        # 'member'). Un rattachement à une AUTRE escadrille repart bien
        # à 'member' : le SELECT ci-dessous filtre sur squadron_id == resolved_id,
        # c'est-à-dire cette escadrille, sur laquelle le profil n'a
        # aucune appartenance close -- le fallback `or "member"` joue donc
        # systématiquement dans ce cas. (Lot « plusieurs escadrilles » : la règle
        # est la même, escadrille par escadrille.)
        reported_role = (
            await db.execute(
                select(SquadronMembership.role)
                .where(
                    SquadronMembership.profile_id == profile_id,
                    SquadronMembership.squadron_id == resolved_id,
                    SquadronMembership.ended_at.is_not(None),
                )
                .order_by(SquadronMembership.ended_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none() or "member"
        # Lot « Rejoindre une escadrille depuis Discord » : le poste reporté peut avoir été repris entre-temps
        # (un seul chef et un seul adjoint ouverts par escadrille, en base) -- on revient alors membre.
        if reported_role in ("leader", "deputy"):
            tenu = (
                await db.execute(
                    select(SquadronMembership.profile_id)
                    .where(
                        SquadronMembership.squadron_id == resolved_id,
                        SquadronMembership.role == reported_role,
                        SquadronMembership.ended_at.is_(None),
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if tenu is not None:
                reported_role = "member"
        db.add(
            SquadronMembership(
                profile_id=profile_id,
                squadron_id=resolved_id,
                started_at=now,
                ended_at=None,
                role=reported_role,
            )
        )

    if resolved_ids:
        designations = [(await db.get(Squadron, i)).designation for i in resolved_ids]   # dans l'ordre des ids
        squadron_name = joindre_escadrilles(designations)
    else:
        squadron_name = FREE_AGENT

    profile = await db.get(Profile, profile_id)
    profile.squadron = squadron_name  # seul point d'écriture (cf. brief §6)
    # Lot « Les escadrilles amies » (R1094 ⑤) : l'amie n'est posée que si aucune escadrille de
    # l'escadre ne se résout ; jamais d'appartenance, `squadron` reste « Free Agent ».
    profile.escadrille_amie_id = (
        await _amie_hors_escadre(db, member_role_ids, profile_id) if not resolved_ids else None
    )
    await db.commit()
    return squadron_name


async def appliquer_roles(
    db: AsyncSession, profile_id: int, member_role_ids: set[str], peut_entrer: bool
) -> str:
    """Lot « L'appel » (R183, R184) -- la fonction UNIQUE qui applique les
    rôles Discord d'un profil : photo des rôles (`roles_snapshot`, que
    `auth.get_current_user` lit désormais), appartenance
    (`sync_squadron_membership`, inchangée) et date d'archive. Renvoie le nom
    à mettre en cache, comme `sync_squadron_membership`. DOIT être appelée
    APRÈS l'upsert du profil (FK).

    Appelée par la connexion OAuth et par le clic RSVP avec
    `peut_entrer=True` -- ils ne laissent passer que qui passe la porte, ils
    ne peuvent donc que désarchiver -- et par l'appel (`app/appel.py`), seul
    à archiver. La règle : une escadrille active, sinon le droit de connexion
    (Free Agent), sinon hors de l'effectif. `archived_at` porte la date de la
    sortie, gardée telle quelle tant que le profil reste dehors, effacée à
    son retour."""
    profile = await db.get(Profile, profile_id)
    profile.roles_snapshot = sorted(member_role_ids)
    squadron_name = await sync_squadron_membership(db, profile_id, member_role_ids)
    dehors = squadron_name == FREE_AGENT and not peut_entrer
    if dehors and profile.archived_at is None:
        profile.archived_at = datetime.now(timezone.utc)
    elif not dehors and profile.archived_at is not None:
        profile.archived_at = None
    await db.commit()
    return squadron_name


async def get_name_strip_tokens(db: AsyncSession) -> list[str]:
    """Préfixes retirables des noms affichés -- wing + TOUTES les
    escadrilles (actives ET en sommeil), lues en base (cf. brief §7).

    Contrat vérifiable, IDENTIQUE élément par élément à l'ancien
    `Settings.name_strip_tokens` sur la même configuration (porte P4) :
    dédup insensible à la casse, puis tri par longueur décroissante.
    L'ordre de concaténation (wing, puis TOUTES les escadrilles triées par
    `Squadron.id`) reproduit exactement l'ancien ordre `WING_TAG` +
    `squadron_roles_map.values()` (ordre du dict JSON = ordre de semis
    ligne par ligne à la migration) + `dormant_squadron_names_list` (les
    escadrilles en sommeil sont semées APRÈS les actives, donc leurs `id`
    sont plus grands -- `ORDER BY id` retombe exactement sur cette
    séquence).

    Lot « L'identité de l'escadrille » (R189) : le préfixe d'une escadrille
    est son identifiant (`designation`). L'ancien indicatif, qui le valait
    pour chaque escadrille, est devenu le callsign radio -- aucun nom
    affiché ne change au passage."""
    toks: list[str] = []

    wing_tag = (
        await db.execute(select(Wing.tag).order_by(Wing.id.asc()).limit(1))
    ).scalar_one_or_none()
    if wing_tag and wing_tag.strip():
        toks.append(wing_tag.strip())

    identifiants = (
        await db.execute(select(Squadron.designation).order_by(Squadron.id.asc()))
    ).scalars().all()
    toks += [t.strip() for t in identifiants if t and t.strip()]

    seen: set[str] = set()
    uniq = [t for t in toks if not (t.casefold() in seen or seen.add(t.casefold()))]
    return sorted(uniq, key=len, reverse=True)


async def reconcile_squadrons_from_env(db: AsyncSession) -> None:
    """Réconciliation "au démarrage" (cf. brief G3, cadrage CC §4). Lot
    « rr-socle-proprete » (v1.0111) : ne garde que le filet de la ligne `wing`
    -- ligne recréée SEULEMENT si sa table est muette, depuis `WING_TAG`. Le
    semis des escadrilles depuis `SQUADRON_ROLES` et `DORMANT_SQUADRON_NAMES`
    est retiré : ces variables ne sont plus lues depuis le v1.0105, les
    escadrilles vivent en base (écran Escadrilles du Centre). Non bloquante,
    jamais fatale (cf. `_startup_reconcile_discord_surface` dans
    `app/main.py`, même modèle)."""
    wing_row = (
        await db.execute(select(Wing).order_by(Wing.id.asc()).limit(1))
    ).scalar_one_or_none()
    if wing_row is None:
        # Ne devrait pas arriver après la migration 0011 (G2 : le semis
        # n'est pas optionnel) -- filet défensif seulement. Commit isolé et
        # immédiat.
        wing_tag = (settings.WING_TAG or "").strip() or "Ready Room"
        wing_row = Wing(designation=wing_tag, tag=wing_tag)
        db.add(wing_row)
        await db.commit()
        await db.refresh(wing_row)
        logger.warning(
            "Réconciliation escadrille : table wing vide au démarrage, "
            "ligne recréée depuis WING_TAG -- ne devrait survenir qu'après "
            "une base restaurée sans son historique."
        )
    else:
        await db.rollback()
