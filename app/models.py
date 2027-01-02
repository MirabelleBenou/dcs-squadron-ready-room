"""Modèle de données Postgres — cf. SPEC_TECHNIQUE_READY_ROOM_Planification_v1 §3.

Toutes les tables/enums de la spec sont créées dès la migration 0001, même si
ce Lot 1 n'utilise en pratique que `profiles`.
"""
import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.db import Base

# --- Enums --------------------------------------------------------------

EventType = SAEnum(
    "entrainement", "mission", "jeulibre", "campagne", name="event_type"
)
RsvpState = SAEnum("present", "maybe", "absent", name="rsvp_state")
OverrideStatus = SAEnum("cancelled", "modified", name="override_status")
# Lot 2.2b -- DEUX valeurs seulement : "fermé" est un synonyme de "en
# sommeil" (arbitrage du porteur du 11 août, cf. brief §3). Ne pas en
# ajouter une troisième, même "pour plus tard".
SquadronStatus = SAEnum("actif", "sommeil", name="squadron_status")
# Phase 3, lot 3.1 -- TROIS valeurs, pas plus : la hiérarchie de
# l'attribution des rôles (lot 3.2) en dépend. Cf. spec Socle v1.1 §3.2.
MembershipRole = SAEnum("leader", "deputy", "member", name="membership_role")
# Lot « Les relances » (R6) -- l'issue d'un MP de relance. `echec` ne vaut pas
# « prévenu » : la passe suivante réessaie.
RelanceStatut = SAEnum("envoye", "refuse", "echec", name="relance_statut")
# Lot « La connexion de secours » (R325) -- d'où vient un lien d'entrée : la
# commande `/readyroom` dans Discord, ou un administrateur au Centre.
LoginLinkSource = SAEnum("discord", "admin", name="login_link_source")


# --- Tables ---------------------------------------------------------------


class Profile(Base):
    """Un profil par membre Discord."""

    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)  # Discord user id
    username: Mapped[str] = mapped_column(Text, nullable=False)
    global_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    avatar_hash: Mapped[str | None] = mapped_column(Text, nullable=True)
    locale: Mapped[str] = mapped_column(Text, nullable=False, default="fr")
    tz: Mapped[str] = mapped_column(Text, nullable=False, default="Europe/Paris")
    # Escadrille resolue au login (cf. SPEC Escadrilles A3, migration 0002).
    squadron: Mapped[str | None] = mapped_column(Text, nullable=True)
    roles_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # v0.36 : horodatage de derniere visite (tag "NOUVEAU"), mis a jour par
    # POST /api/seen ; distinct de last_login_at (auth).
    last_seen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Lot « L'appel » (R184) : la date à laquelle l'appel a trouvé le profil
    # hors de l'effectif ; NULL tant qu'il y figure. Archiver, c'est dater.
    archived_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Lot « Les cartes DCS de chaque pilote » (v1.0085, R640) : les cartes que
    # le pilote déclare posséder, dans l'ordre de `CARTES_DCS`. NULL = non
    # déclaré ; [] = déclaré sans carte. `cartes_dcs_le` date la déclaration.
    cartes_dcs: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    cartes_dcs_le: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Lot « Les escadrilles amies » (migration 0054) : l'escadrille amie d'un pilote qui
    # s'inscrit par le bot ; NULL pour tout autre profil. Un pilote d'amie n'a jamais
    # d'appartenance (`SquadronMembership`) ; `squadron` reste « Free Agent ».
    escadrille_amie_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("squadron.id", ondelete="SET NULL"), nullable=True
    )

    # Lot « Mon agenda » (migration 0067, `rr-v1.3.0+63`) : l'adresse secrète du flux iCalendar du pilote
    # (`GET /agenda/{jeton}.ics`). Seule l'empreinte (sha256 hexadécimal) du jeton se garde, jamais le jeton ;
    # NULL : aucune adresse. `agenda_le` date sa création ; `agenda_peut_etre` : le flux porte aussi les
    # réponses « Peut-être » (la case reste quand l'adresse est effacée).
    agenda_empreinte: Mapped[str | None] = mapped_column(
        Text, nullable=True, unique=True, index=True
    )
    agenda_le: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    agenda_peut_etre: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    events_created: Mapped[list["Event"]] = relationship(back_populates="creator")


class Event(Base):
    """Définition d'un événement (unique ou série récurrente)."""

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_start_at", "start_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    type: Mapped[str] = mapped_column(EventType, nullable=False)
    game_label: Mapped[str | None] = mapped_column(Text, nullable=True)
    # v0.23 : map fermee (mission/entrainement) -- mutuellement exclusive
    # avec game_label (jeu libre), exclusivite geree cote app/events.py.
    map_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    recurrence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    created_by: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
    # Lot « L'évènement privé » (migration 0053) : caché aux rôles amis et à l'invité, pour
    # toute la série ; annoncé au Salon des réponses privées s'il est réglé.
    prive: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    creator: Mapped["Profile"] = relationship(back_populates="events_created")


class EventEscadrilleAmie(Base):
    """Lot « Les escadrilles amies » (migration 0054) : une escadrille amie qu'un évènement
    privé admet. Aucune ligne : le privé n'admet aucune amie (R1094 ③)."""

    __tablename__ = "event_escadrille_amie"

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), primary_key=True
    )
    squadron_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("squadron.id", ondelete="CASCADE"), primary_key=True
    )


class OccurrenceOverride(Base):
    """Exception (annulation/modification) d'une occurrence d'une série."""

    __tablename__ = "occurrence_overrides"
    __table_args__ = (
        UniqueConstraint("event_id", "occ_date", name="uq_override_event_occdate"),
        Index("ix_overrides_event_occdate", "event_id", "occ_date"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id"), nullable=False
    )
    occ_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(OverrideStatus, nullable=False)
    patch: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class Presence(Base):
    """RSVP — un par (membre × occurrence)."""

    __tablename__ = "presences"
    __table_args__ = (
        UniqueConstraint(
            "event_id", "occ_date", "profile_id", name="uq_presence_event_occ_profile"
        ),
        Index("ix_presences_event_occdate", "event_id", "occ_date"),
        Index("ix_presences_profile_id", "profile_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id"), nullable=False
    )
    occ_date: Mapped[date] = mapped_column(Date, nullable=False)
    profile_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False
    )
    state: Mapped[str] = mapped_column(RsvpState, nullable=False)
    # Preferences RSVP (cf. SPEC Escadrilles/RSVP B.2, migration 0002) :
    # facultatives, restreintes en API aux evenements mission/entrainement.
    aircraft: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    mission_types: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Lot 2b-1 -- ordre d'inscription reel (dette (2)), distinct de
    # updated_at (qui bouge a chaque changement d'etat). Backfillee =
    # updated_at a la migration 0009 pour les lignes preexistantes.
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class OccurrenceMessage(Base):
    """Message Discord (bot RSVP) actif pour une occurrence -- Phase 2b,
    Lot 2b-1. Une ligne par occurrence ayant un message pose. Pas de
    `closed_at` (D7 : fin de vie = suppression de la ligne, pas de
    cloture conservee) -- cf. BRIEF_SONNET_ReadyRoom_Lot2b-1 §2/§7d."""

    __tablename__ = "occurrence_messages"

    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"),
        primary_key=True,
    )
    occ_date: Mapped[date] = mapped_column(Date, primary_key=True)
    channel_id: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[str] = mapped_column(Text, nullable=False)
    posted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DiscordDigestMessage(Base):
    """Singleton (id=1 toujours) du message digest Discord courant --
    Extension 2a.1 (édition en direct + remplacement). Cf. SPEC/BRIEF
    BRIEF_SONNET_ReadyRoom_v0.22 §1. `pending_delete` = file de retry des
    suppressions échouées (jamais perdues)."""

    __tablename__ = "discord_digest_message"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_delete: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    week_monday: Mapped[date | None] = mapped_column(Date, nullable=True)
    window_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class Wing(Base):
    """L'escadre (Lot 2.2b, cf. brief §3) -- une seule ligne, semée depuis
    `WING_TAG`. N'existe que pour que `name_strip_tokens` (cf. app/squadron.py)
    lise une seule source (la base) au lieu d'être à cheval entre la base et
    le `.env`."""

    __tablename__ = "wing"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    designation: Mapped[str] = mapped_column(Text, nullable=False)
    tag: Mapped[str] = mapped_column(Text, nullable=False)
    # Lot « L'écran Escadre du Centre » (migration 0033) : l'identité de
    # l'escadre. Toutes nullables -- une ligne recréée depuis `WING_TAG`
    # (reconcile_squadrons_from_env) les a NULL et tout replie proprement.
    full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    period: Mapped[str | None] = mapped_column(Text, nullable=True)
    sigle: Mapped[str | None] = mapped_column(Text, nullable=True)
    emblem_sha: Mapped[str | None] = mapped_column(Text, nullable=True)


class Squadron(Base):
    """Une escadrille (Lot 2.2b, cf. brief §3). Elle se saisit à l'écran
    Escadrilles du Centre (elle se semait depuis le `.env` jusqu'au v1.0105) ;
    le statut `sommeil` est celui d'une escadrille sans rôle Discord
    (`discord_role_id` NULL), qui n'est donc jamais résolue, cf. brief §5.

    `id` est un entier auto-incrémenté (Identity), pas un UUID comme le
    reste de l'application : la résolution (§5) exige la PREMIÈRE
    correspondance "dans l'ordre de la table", et un entier croissant est le
    seul moyen simple de garantir cet ordre de façon déterministe --
    `created_at` ne le pourrait pas (plusieurs lignes semées dans la même
    transaction de migration partagent le même `now()` Postgres).

    Lot 3.2e, volet ① -- au plus UNE escadrille ACTIVE par
    `discord_role_id`, garanti en base (index unique partiel, migration
    0016) : deux escadrilles peuvent partager un rôle si l'une des deux
    est en sommeil (`discord_role_id` y est de toute façon NULL).

    Lot 3.2e, volet ② -- `crest_sha` (migration 0017) : sha256 du PNG
    normalisé effectivement stocké sur le volume `crests` (cf.
    app/crests.py), `NULL` = aucun écusson posé. Une escadrille en sommeil
    garde son écusson (délibéré, cf. brief §2 point 4) : contrairement à
    `discord_role_id`, rien ici ne s'efface à l'endormissement.

    Lot « L'appareil de l'escadrille » -- `aircraft` (migration 0026) :
    la liste ordonnée des appareils que l'escadrille déclare au Centre
    (« Mi-24P », « Mi-8 »), quatre au plus, normalisée par
    `app.command.api._normalize_aircraft`. `NULL` = rien de déclaré.
    Une escadrille en sommeil garde ses appareils, comme son écusson.

    Lot « L'identité de l'escadrille » (R189, migration 0028) -- l'identité
    tient en trois champs : `designation`, l'identifiant (« ALPHA-11 »), qui
    est AUSSI le préfixe retiré des pseudos (`squadron.get_name_strip_tokens`) ;
    `callsign`, le callsign radio (« Kodiak »), ex-`tag`, facultatif ;
    `full_name`, le nom complet (« Alpha Eleven Squadron »),
    facultatif.

    Lot « La config d'escadre de Mission Plan fabriquée par le Centre »
    (migration 0044) -- `liveries`, `default_liveries` et `nickname` : ses livrées
    et son surnom."""

    __tablename__ = "squadron"
    __table_args__ = (
        Index(
            "ux_squadron_discord_role_id_actif",
            "discord_role_id",
            unique=True,
            postgresql_where=text(
                "discord_role_id IS NOT NULL AND status = 'actif'"
            ),
        ),
        CheckConstraint("entree_discord IN ('fermee', 'libre', 'validation')", name="ck_squadron_entree_discord"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    designation: Mapped[str] = mapped_column(Text, nullable=False)
    callsign: Mapped[str | None] = mapped_column(Text, nullable=True)
    full_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(SquadronStatus, nullable=False)
    discord_role_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    wing_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("wing.id"), nullable=False
    )
    crest_sha: Mapped[str | None] = mapped_column(Text, nullable=True)
    aircraft: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Lot « La config d'escadre de Mission Plan fabriquée par le Centre »
    # (migration 0044) : les livrées de l'escadrille -- une liste de
    # {"name", "aircraft", "jeu"} -- et sa livrée par défaut par appareil
    # ({appareil: nom}). NULL = rien de déclaré ; les appareils s'écrivent comme
    # `aircraft`.
    liveries: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    default_liveries: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    nickname: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Lot « Les escadrilles amies » (migration 0054, R1091) : une escadrille amie est hors de
    # l'escadre (ORBAT, effectif, bilans) ; ses pilotes s'inscrivent par le bot, sans portail et
    # sans appartenance (`Profile.escadrille_amie_id`).
    amie: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Lot « Un membre peut appartenir à plusieurs escadrilles » (migration 0062) : une escadrille
    # de réserve. Elle compte comme une escadrille active (un membre y a une appartenance), mais
    # un membre qui n'a que des escadrilles de réserve n'est ni relancé ni compté par l'appel.
    # Jamais ensemble avec `amie` (refusé par le Centre).
    reserve: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Lot « Rejoindre une escadrille depuis Discord » (migration 0075) : `libre`, chacun prend et rend
    # lui-même son rôle depuis Discord (`app/rejoindre.py`) ; `fermee`, rien ne s'y prend.
    # Second lot (migration 0076) : `validation`, le rôle n'est donné qu'à l'acceptation d'une demande
    # (`app/demandes.py`).
    entree_discord: Mapped[str] = mapped_column(
        Text, nullable=False, default="fermee", server_default="fermee"
    )


class DemandeEscadrille(Base):
    """Lot « Sur validation du chef ou adjoint » (migration 0076) : une demande d'entrée dans une escadrille
    `validation`, faite depuis Discord (`app/demandes.py`). `profile_id` est l'identifiant Discord de qui demande,
    sans clé étrangère : cette personne n'a souvent pas de fiche, et une demande n'en crée pas. `nom` est son nom
    sur le serveur au moment de la demande ; `messages`, les messages privés envoyés
    (`{"a", "salon", "message"}`). Au plus une demande en attente par personne et par escadrille (index partiel).
    `repondue_le` date toute sortie de l'attente ; `repondue_par` est nul quand personne n'a répondu (annulée par
    la personne, ou close parce que l'escadrille a changé d'entrée)."""

    __tablename__ = "demande_escadrille"
    __table_args__ = (
        CheckConstraint(
            "statut IN ('attente', 'acceptee', 'refusee', 'annulee', 'close')", name="ck_demande_escadrille_statut"
        ),
        Index(
            "ux_demande_escadrille_attente", "profile_id", "squadron_id", unique=True,
            postgresql_where=text("statut = 'attente'"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    profile_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    nom: Mapped[str] = mapped_column(Text, nullable=False)
    langue: Mapped[str] = mapped_column(Text, nullable=False)
    squadron_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("squadron.id", ondelete="CASCADE"), nullable=False
    )
    statut: Mapped[str] = mapped_column(Text, nullable=False)
    demandee_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    repondue_le: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    repondue_par: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    messages: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), nullable=False, default=list
    )


class SquadronMembership(Base):
    """Appartenance datée d'un profil à une escadrille (Lot 2.2b, cf. brief
    §3/§5). Au plus UNE appartenance ouverte (`ended_at IS NULL`) par
    profil ET par escadrille -- garanti par un index unique PARTIEL, en base
    et non seulement dans le code. Lot « Un membre peut appartenir à
    plusieurs escadrilles » (migration 0062) : un profil peut avoir
    plusieurs appartenances ouvertes, sur des escadrilles différentes."""

    __tablename__ = "squadron_membership"
    __table_args__ = (
        Index(
            "ux_squadron_membership_open_per_profile_squadron",
            "profile_id",
            "squadron_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
        # Lot 3.2d, Volet 1 -- au plus UN `leader` et UN `deputy` OUVERTS par
        # escadrille, garanti en base et non seulement au niveau applicatif
        # (idiome exact de `ux_squadron_membership_open_per_profile_squadron`
        # ci-dessus, migration 0014). C'est cette contrainte que le geste
        # atomique de désignation (abaisser puis promouvoir, `db.flush()`
        # entre les deux) doit respecter sans jamais la heurter.
        Index(
            "ux_squadron_leader_per_squadron",
            "squadron_id",
            unique=True,
            postgresql_where=text("role = 'leader' AND ended_at IS NULL"),
        ),
        Index(
            "ux_squadron_deputy_per_squadron",
            "squadron_id",
            unique=True,
            postgresql_where=text("role = 'deputy' AND ended_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    profile_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False
    )
    squadron_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("squadron.id"), nullable=False
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Phase 3, lot 3.1 -- rang de rattachement (cf. spec Socle v1.1 §3.2,
    # can_admin_squadron()). Défaut 'member' : reprise des lignes
    # existantes, aucune source pour en déduire autre chose. À la
    # réouverture d'une appartenance, app/squadron.py reporte le rôle de la
    # plus récente appartenance close sur la même escadrille (spec §9).
    role: Mapped[str] = mapped_column(
        MembershipRole, nullable=False, server_default="member"
    )
    # Lot 3.2d, Volet 1 (migration 0014) -- traçabilité de qui a posé ce
    # rang et quand. NULL signifie « écrit par le système » : c'est
    # exactement le cas d'un rang REPORTÉ par `sync_squadron_membership()`
    # (app/squadron.py:120-140) à la réouverture d'une appartenance sur la
    # même escadrille -- aucun agissant humain n'est à l'origine de ce
    # report. Même sémantique que `AccountCapability.granted_by` ci-dessous.
    # Nullable : les lignes existantes et les reports système n'en portent
    # pas.
    role_granted_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=True
    )
    role_granted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class RoleCapability(Base):
    """Permissions pilotées par la donnée (extensibilité — vide au Lot 1).

    La portée par escadrille a été écartée par arbitrage (phase 3, lot 3.1,
    cf. spec Socle v1.1 §0 arbitrage n°1) : la portée est une appartenance,
    pas une capacité."""

    __tablename__ = "role_capabilities"
    __table_args__ = (
        PrimaryKeyConstraint("role_id", "capability", name="role_capabilities_pkey"),
    )

    role_id: Mapped[str] = mapped_column(Text)
    capability: Mapped[str] = mapped_column(Text)


class AccountCapability(Base):
    """Octroi nominatif d'une capacité à un compte, indépendamment de ses
    rôles Discord (Phase 3, lot 3.1, cf. spec Socle v1.1 §3.1).

    Lot 3.2d, Volet 1 (§5.6) -- CONSERVÉE et RÉAFFECTÉE : la capacité admise
    en v1 était `command.access` (résolution désormais assurée par
    `has_command_access()`, cf. `app/capabilities.py`, qui ne la consulte
    plus) ; elle porte désormais `event.create`, les éditeurs nominatifs du
    planning (cf. brief §5.4/§6.3, écran Droits, bloc 3).

    Aucune colonne de portée : c'est la conséquence directe de l'arbitrage
    n°1 (la portée est une appartenance, pas une capacité). Aucune
    contrainte `CHECK` sur `capability` : la restriction à `event.create`
    est portée par la spec et par l'écran Droits, pas par la base -- une
    contrainte figerait la table au premier ajout de capacité.

    Lot « Correctif des relances nominatives » (migration 0032) : elle porte
    aussi `relances.destinataire`, les comptes choisis par leur nom pour
    recevoir les MP de relance (la table `profile_capabilities` du `v1.0019`,
    qui la doublait, est reprise ici puis retirée).

    Table naît vide, aucun semis -- `ADMIN_IDS` assure l'amorçage."""

    __tablename__ = "account_capability"

    profile_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), primary_key=True
    )
    capability: Mapped[str] = mapped_column(Text, primary_key=True)
    granted_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=True
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CommandJournal(Base):
    """Lot « Polish du Centre » (migration 0036) -- le journal des modifications
    du Centre de Commandement. Une ligne par écriture du Centre qui a changé
    quelque chose : `par_id` l'agissant, `action` le geste (`squadron.edit`,
    `rights.app_access`, …), `objet` ce qu'il touche (nul quand le geste n'en a
    pas), `lignes` le détail -- l'avant et l'après, une liste JSON écrite par
    `app.command.journal.ecarts`. Elle se lit à l'écran Archives, pour un
    administrateur seul ; aucune route ne la modifie ni ne l'efface.

    `fait_le` prend l'heure de PostgreSQL à l'écriture."""

    __tablename__ = "command_journal"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    fait_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    par_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False
    )
    action: Mapped[str] = mapped_column(Text, nullable=False)
    objet: Mapped[str | None] = mapped_column(Text, nullable=True)
    lignes: Mapped[list] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb"), nullable=False, default=list
    )


class AgentServeur(Base):
    """Lot « Plusieurs serveurs DCS » (migration 0069) -- un serveur DCS de l'escadre : son agent, son jeton, la version
    que la Ready Room lui désigne et sa file d'ordres. Un serveur ne s'efface jamais : `retire_le` le retire, ses fichiers
    reçus et ses ordres gardent son nom. `nom` est unique, sans casse, parmi les serveurs non retirés (l'index tient la
    course). Un seul serveur fournit le calque Battleground (`fournit_calque`, index unique)."""

    __tablename__ = "agent_serveur"
    __table_args__ = (
        Index("uq_agent_serveur_nom", text("lower(nom)"), unique=True, postgresql_where=text("retire_le IS NULL")),
        Index("uq_agent_serveur_calque", "fournit_calque", unique=True, postgresql_where=text("fournit_calque")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    nom: Mapped[str] = mapped_column(String(40), nullable=False)
    cree_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    cree_par: Mapped[str | None] = mapped_column(Text, nullable=True)
    retire_le: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fournit_calque: Mapped[bool] = mapped_column(Boolean, server_default=false(), nullable=False)


class AgentJeton(Base):
    """Lot « La réception du .rrlog de l'agent » (v1.0089, migration 0043) -- le jeton
    de l'agent du serveur DCS. 32 octets aléatoires, préfixés (voir `app.agent`) ; SEULE
    l'empreinte (sha256 hexadécimal, unique) est gardée, le jeton en clair ne
    vit que dans la réponse de l'émission. Lot « Plusieurs serveurs DCS » (migration 0069) : un seul jeton actif
    (`revoque_le` nul) PAR SERVEUR (`serveur_id`, index unique) : émettre révoque l'actif de ce serveur dans la même
    transaction. `emis_par` est l'identifiant du compte (texte, sans clé étrangère)."""

    __tablename__ = "agent_jeton"
    __table_args__ = (
        Index("uq_agent_jeton_actif", "serveur_id", unique=True, postgresql_where=text("revoque_le IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    serveur_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("agent_serveur.id"), nullable=False)
    # Lot « Plusieurs serveurs DCS » : ce que dit l'en-tête `X-RR-Agent-Pilotage-Serveur` du canal des ordres ; nul : l'agent
    # ne le dit pas (antérieur à la 1.9.0).
    pilotage_serveur: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    empreinte: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    emis_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    emis_par: Mapped[str] = mapped_column(Text, nullable=False)
    revoque_le: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    dernier_envoi_le: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Lot « La Ready Room pilote la mise à jour de l'agent du serveur DCS » (rr-v1.3.0+12, migration 0063) --
    # l'annonce de l'agent à son dernier appel (`GET /api/agent/version`) : sa version, son mode, la case
    # « laisser la Ready Room piloter », l'état de sa mise à jour, le détail d'un échec ou d'une mise à jour manuelle
    # (200 caractères au plus), et l'heure de l'appel. Toutes nulles : un jeton neuf repart à vide (il ne reprend que le
    # `mode_impose` du jeton qu'il remplace).
    annonce_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    annonce_mode: Mapped[str | None] = mapped_column(Text, nullable=True)
    annonce_pilotage: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    annonce_etat: Mapped[str | None] = mapped_column(Text, nullable=True)
    annonce_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    annonce_le: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Ce que la Ready Room demande pour ce jeton : le mode imposé (nul : le choix du serveur) et la demande
    # « maintenant » (nulle : aucune ; elle retombe quand l'agent annonce la version désignée installée).
    mode_impose: Mapped[str | None] = mapped_column(Text, nullable=True)
    maintenant_le: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Lot « Les ordres à l'agent » (rr-v1.3.0+60, migration 0066) -- le dernier appel du canal des ordres
    # (`GET /api/agent/ordres`) par ce jeton : la pastille « à l'écoute » du Centre s'en lit. Nulle : jamais appelé.
    ordres_appel_le: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Lot « Le diagnostic de l'agent » (migration 0070) : les types d'ordre que ce jeton a annoncés à son dernier appel du
    # canal (`X-RR-Agent-Ordres`), ceux de la Ready Room seuls, séparés par des virgules. Nul : en-tête absent.
    ordres_annonces: Mapped[str | None] = mapped_column(Text, nullable=True)


class AgentVersionDesignee(Base):
    """Lot « La Ready Room pilote la mise à jour de l'agent du serveur DCS » (rr-v1.3.0+12, migration 0063) --
    la version de l'agent que la Ready Room désigne. Lot « Plusieurs serveurs DCS » (migration 0069) : une par serveur,
    `id` est l'identifiant du serveur (clé étrangère `agent_serveur.id`). `sha256` est celui que GitHub porte pour l'asset
    de cette release (jamais celui que le navigateur envoie) ; `designee_par` est l'identifiant du compte (texte,
    sans clé étrangère). Sans ligne, rien n'est désigné : l'agent ne fait rien.

    `designee_le` prend l'heure de PostgreSQL à l'écriture."""

    __tablename__ = "agent_version_designee"

    id: Mapped[int] = mapped_column(Integer, ForeignKey("agent_serveur.id"), primary_key=True, autoincrement=False)
    version: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    designee_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    designee_par: Mapped[str] = mapped_column(Text, nullable=False)


class AgentOrdre(Base):
    """Lot « Les ordres à l'agent » (rr-v1.3.0+60, migration 0066) -- un ordre que la Ready Room pose à l'agent du serveur
    DCS, que l'agent vient chercher (`GET /api/agent/ordres`) puis dont il rend le résultat (`POST /api/agent/ordres/{id}`).
    `id` : un uuid en texte (1 à 64 caractères `[A-Za-z0-9-]`, le contrat de l'agent). `type` : `rrlog`, `agent-maj`,
    `agent-version` ou `diagnostic` ; `etat` : `pose` (en attente), `remis` (l'agent l'a récupéré), puis `fait`, `refuse` ou `echec` (le
    résultat de l'agent). « Expiré » (posé depuis 15 min, jamais récupéré) et « sans réponse » (récupéré depuis 10 min, sans
    résultat) ne s'écrivent pas : ils se calculent à la lecture (`app.agent_ordres.etat_affiche`). `par_id` (nul admis) et
    `par_nom` : qui a posé l'ordre, `source` : d'où (`centre` ou `discord`). `detail` (200 caractères au plus) et `version` :
    ce que l'agent rend. Aucune clé étrangère vers un compte : un compte retiré ne retire pas son ordre. Les 200 plus récents
    se gardent. Lot « Plusieurs serveurs DCS » : `serveur_id`, le serveur à qui l'ordre est destiné, seul à le recevoir.
    Lot « Piloter les missions : le socle » (migration 0071) : six types `mission-…` de plus et, pour eux seuls, les colonnes
    qui suivent `version` (nulles pour les autres ordres) : l'instance visée, la mission à charger, la mission vue à la pose,
    le préavis, l'ordre qu'une annulation vise et l'`etape` qu'annonce l'agent (`preavis` ou `chargement`) tant que l'ordre
    est `remis`. Un ordre de mission expire au bout de 2 min.
    Lot « La pause automatique » (migration 0074) : le type `pause-auto`, l'instance visée et `regle` (`dcs`, `jamais`,
    `sans-joueur` ou `chargement` ; nulle pour les autres ordres) ; il expire aussi au bout de 2 min.
    Lot « rr-v2.0.1+47 » (migration 0078) : les types `mission-deposer` et `mission-supprimer`, l'étape `telechargement`, et
    pour un dépôt seul `octets`, `sha256` et `remplacer` (l'identifiant de la mission remplacée, nul sans remplacement).
    Lot « rr-v2.0.1+48 » (migration 0079) : les types `machine-arreter` et `machine-annuler`, les étapes `fermeture` et
    `envoi`, et pour un arrêt de la machine `joueurs_vus` (le nombre de joueurs affiché à la confirmation)."""

    __tablename__ = "agent_ordre"
    __table_args__ = (
        CheckConstraint(
            "type IN ('rrlog', 'agent-maj', 'agent-version', 'diagnostic', 'mission-charger', 'mission-relancer', "
            "'mission-pause', 'mission-reprendre', 'mission-arreter', 'mission-annuler', 'pause-auto', 'mission-deposer', "
            "'mission-supprimer', 'machine-arreter', 'machine-annuler')",
            name="ck_agent_ordre_type",
        ),
        CheckConstraint("regle IN ('dcs', 'jamais', 'sans-joueur', 'chargement')", name="ck_agent_ordre_regle"),
        CheckConstraint("preavis_s IN (0, 60, 300)", name="ck_agent_ordre_preavis_s"),
        CheckConstraint("etape IN ('preavis', 'chargement', 'telechargement', 'fermeture', 'envoi')", name="ck_agent_ordre_etape"),
        CheckConstraint("etat IN ('pose', 'remis', 'fait', 'refuse', 'echec')", name="ck_agent_ordre_etat"),
        CheckConstraint("source IN ('centre', 'discord')", name="ck_agent_ordre_source"),
        Index("ix_agent_ordre_emis_le", "emis_le"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    serveur_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("agent_serveur.id"), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    etat: Mapped[str] = mapped_column(String(16), nullable=False)
    emis_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    par_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    par_nom: Mapped[str] = mapped_column(String(100), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    remis_le: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rendu_le: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    detail: Mapped[str | None] = mapped_column(String(200), nullable=True)
    version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Lot « Piloter les missions : le socle » : ce qui suit ne vaut que pour les ordres de mission.
    instance: Mapped[str | None] = mapped_column(String(64), nullable=True)
    instance_nom: Mapped[str | None] = mapped_column(String(100), nullable=True)
    mission: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mission_nom: Mapped[str | None] = mapped_column(String(100), nullable=True)
    attendue: Mapped[str | None] = mapped_column(String(100), nullable=True)
    attendue_depuis: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    preavis_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preavis_texte: Mapped[str | None] = mapped_column(String(200), nullable=True)
    annule: Mapped[str | None] = mapped_column(String(64), nullable=True)
    etape: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Lot « La pause automatique » : la règle que porte un `pause-auto`.
    regle: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Lot « rr-v2.0.1+47 » : le fichier d'un `mission-deposer`, et la mission qu'il remplace.
    octets: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    remplacer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Lot « rr-v2.0.1+48 » : les joueurs que la personne voyait en confirmant un `machine-arreter`.
    joueurs_vus: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AgentMissions(Base):
    """Lot « Piloter les missions : le socle » (migration 0071) -- la liste des missions d'une instance du serveur DCS, telle
    que l'agent l'envoie à `POST /api/agent/missions` : une ligne par jeton et par instance, la dernière liste, jamais
    d'historique. `recu_le` : le dernier envoi ; `change_le` : le dernier envoi qui a changé le contenu ; `en_cours` :
    l'identifiant de la mission chargée ; `tronquee` : la liste du serveur est plus longue ; `missions` : `[{"id", "nom"}]`,
    jamais un chemin. Les listes appartiennent au jeton, comme l'état. Lot « rr-v2.0.1+47 » : `gestionnaire`,
    `dcsserverbot` quand ce bot tient la liste, nul sinon."""

    __tablename__ = "agent_missions"

    jeton_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_jeton.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    instance: Mapped[str] = mapped_column(String(64), primary_key=True)
    recu_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    change_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    en_cours: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tronquee: Mapped[bool] = mapped_column(Boolean, nullable=False)
    missions: Mapped[list] = mapped_column(JSONB, nullable=False)
    gestionnaire: Mapped[str | None] = mapped_column(String(32), nullable=True)      # lot « rr-v2.0.1+47 »


class AgentRapport(Base):
    """Lot « Le diagnostic de l'agent » (migration 0070) -- un rapport de diagnostic que l'agent du serveur DCS a envoyé à
    `POST /api/agent/diagnostic`. Il appartient au serveur (`serveur_id`), pas au jeton : il survit à un jeton remplacé et
    s'efface avec le serveur retiré ; les 5 plus récents d'un serveur se gardent. `id` : un uuid en texte ; `origine` :
    `ordre`, `assistant` ou nul ; `taille` : les octets reçus ; `contenu` : le texte, toujours montré comme du texte."""

    __tablename__ = "agent_rapport"
    __table_args__ = (
        CheckConstraint("origine IN ('ordre', 'assistant')", name="ck_agent_rapport_origine"),
        Index("ix_agent_rapport_serveur_recu_le", "serveur_id", "recu_le"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    serveur_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("agent_serveur.id"), nullable=False)
    recu_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    origine: Mapped[str | None] = mapped_column(String(16), nullable=True)
    version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    taille: Mapped[int] = mapped_column(Integer, nullable=False)
    contenu: Mapped[str] = mapped_column(Text, nullable=False)


class AgentEtat(Base):
    """Lot « L'état du serveur DCS » (rr-v2.0.1+1, migration 0068) -- le dernier état des instances que l'agent du serveur
    DCS a envoyé à `POST /api/agent/etat` : une ligne par jeton, le dernier état, jamais d'historique. `etat_id` : rendu à
    l'agent, qu'il renvoie en en-tête du canal des ordres pour dire que rien n'a changé. `recu_le` : l'envoi du corps ;
    `vu_le` : le dernier signe (envoi ou en-tête) ; `releve_le` : l'heure de l'agent. `instances` : la liste normalisée
    (`cle`, `nom`, `etat`, `depuis`, `mission`, `joueurs`), aucun nom de joueur."""

    __tablename__ = "agent_etat"

    jeton_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_jeton.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    etat_id: Mapped[str] = mapped_column(String(64), nullable=False)
    recu_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    vu_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    releve_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    instances: Mapped[list] = mapped_column(JSONB, nullable=False)


class AgentCalque(Base):
    """Lot « Le calque Battleground » (rr-v1.3.0+20, migration 0064) -- le dernier calque de dessins de Battleground
    que l'agent du serveur DCS a envoyé à `POST /api/agent/battleground` : une ligne au plus (`id = 1`, garanti par
    la contrainte `ck_agent_calque_unique`), le dernier calque reçu, jamais d'historique. `contenu` est le JSON
    non compressé tel que reçu (`dcs-layers-v1`, un seul calque), `sha256` son empreinte ; `jeton_id` le jeton du
    dernier envoi accepté (sans `ON DELETE`, comme `agent_rrlog`) ; `serveur` et `objets` sont lus dans le corps
    à la réception, `ignores` est annoncé par l'agent. `recu_le` est l'heure du dernier envoi accepté, `change_le`
    celle du dernier envoi qui a changé le contenu."""

    __tablename__ = "agent_calque"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_agent_calque_unique"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    jeton_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_jeton.id"), nullable=False
    )
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    contenu: Mapped[str] = mapped_column(Text, nullable=False)
    serveur: Mapped[str] = mapped_column(Text, nullable=False)
    objets: Mapped[int] = mapped_column(Integer, nullable=False)
    ignores: Mapped[int] = mapped_column(Integer, nullable=False)
    recu_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    change_le: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentRrlog(Base):
    """Lot « La réception du .rrlog de l'agent » (v1.0089, migration 0043) -- le
    registre des fichiers reçus de l'agent, sans session : une ligne par
    `.rrlog` (sha256 du fichier décompressé, unique). Le corps gzip reçu est
    rangé sous `DEBRIEF_STORAGE_DIR/_agent/<sha256>.rrlog.gz` (`chemin`, relatif).
    Les champs de la ligne `H` sont nullables. `etat` vaut `en_attente` ;
    `session_id` reste vide (sans clé étrangère) jusqu'à la lecture par le Débrief."""

    __tablename__ = "agent_rrlog"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    fichier: Mapped[str] = mapped_column(Text, nullable=False)
    chemin: Mapped[str] = mapped_column(Text, nullable=False)
    taille_gz: Mapped[int] = mapped_column(BigInteger, nullable=False)
    taille: Mapped[int] = mapped_column(BigInteger, nullable=False)
    recu_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    jeton_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("agent_jeton.id"), nullable=False
    )
    format: Mapped[int | None] = mapped_column(Integer, nullable=True)
    agent_version: Mapped[str | None] = mapped_column(Text, nullable=True)
    mission: Mapped[str | None] = mapped_column(Text, nullable=True)
    theatre: Mapped[str | None] = mapped_column(Text, nullable=True)
    date_mission: Mapped[str | None] = mapped_column(Text, nullable=True)
    depart_reel: Mapped[str | None] = mapped_column(Text, nullable=True)
    etat: Mapped[str] = mapped_column(Text, nullable=False)
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    # Lot « Le moteur du Débrief lit le journal du serveur DCS » (migration 0048) : la
    # raison d'un refus (`etat` `refuse`) -- `version` ou `lecture` ; vide sinon.
    raison: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Lot « Les parties d'un enregistrement coupé complètent la session » (migration 0058) : la ligne
    # `H` du format v5 -- `enregistrement` (le même pour toutes les parties) et `partie` (1, 2, 3…),
    # écrits à la réception ; `fin_raison` (`fin` ou `partie`) et `fin_cause` (`vide`, `duree`) de la
    # ligne `F`, écrits à la lecture par le Débrief. Vides : un fichier d'avant la v5, ou sans `F`.
    enregistrement: Mapped[str | None] = mapped_column(Text, nullable=True)
    partie: Mapped[int | None] = mapped_column(Integer, nullable=True)
    fin_raison: Mapped[str | None] = mapped_column(Text, nullable=True)
    fin_cause: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index("ix_agent_rrlog_recu_le", "recu_le"),
        Index("ix_agent_rrlog_enregistrement", "enregistrement"),
    )


class SauvegardeAutoReglage(Base):
    """Lot « Les sauvegardes automatiques » (migration 0037) -- le réglage de
    la sauvegarde automatique : une ligne au plus (`id = 1`, garanti par la
    contrainte `ck_sauvegarde_auto_reglage_unique`). `intervalle_h` est la
    fréquence en heures (`0` : désactivée), `garder` le nombre d'automatiques
    gardées. Sans ligne, le réglage est le défaut de `app/sauvegardes_auto.py`
    (24 h, 7). Un administrateur l'écrit à l'écran Archives.

    `modifie_le` prend l'heure de PostgreSQL à l'écriture."""

    __tablename__ = "sauvegarde_auto_reglage"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_sauvegarde_auto_reglage_unique"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    intervalle_h: Mapped[int] = mapped_column(Integer, nullable=False)
    garder: Mapped[int] = mapped_column(Integer, nullable=False)
    modifie_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RelanceEnvoi(Base):
    """Lot « Les relances » (R6, migration 0030) -- un MP de relance noté :
    `destinataire_id` a reçu (ou n'a pas pu recevoir) un MP qui signalait
    `pilote_id` comme n'ayant plus répondu au planning. Une ligne par couple
    (destinataire, pilote signalé dans ce MP), `statut` celui du MP. Sert à
    ne signaler un pilote qu'une fois à chacun (`app/relances.py`, R4).

    `envoye_le` se pose en Python (`datetime.now(timezone.utc)`), jamais par
    un défaut SQL : le banc fige l'heure de Python, alors que celle de
    PostgreSQL avance."""

    __tablename__ = "relance_envois"
    __table_args__ = (
        Index("ix_relance_envois_dest_pilote", "destinataire_id", "pilote_id"),
    )

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    destinataire_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False
    )
    # Lot « rr-socle-proprete » (migration 0046) : indexée, la colonne se lit en filtre.
    pilote_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False, index=True
    )
    envoye_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    statut: Mapped[str] = mapped_column(RelanceStatut, nullable=False)


class LoginLink(Base):
    """Lot « La connexion de secours » (R325, migration 0038) -- un lien
    d'entrée à usage unique. `token_hash` est le SHA-256 hexadécimal du jeton :
    le jeton lui-même n'est jamais stocké. `source` dit d'où vient le lien
    (`discord` : la commande `/readyroom`, 5 minutes ; `admin` : le Centre,
    24 heures) ; `created_by` est l'administrateur émetteur (nul pour
    `discord`). `expires_at` et `used_at` se posent en Python
    (`app/connexion_secours.py`) : une seule horloge pour émettre et consommer."""

    __tablename__ = "login_links"

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    profile_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source: Mapped[str] = mapped_column(LoginLinkSource, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("profiles.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Invitation(Base):
    """Lot « L'accès invité » (v1.0070, migration 0041) -- une personne hors du
    serveur Discord de l'escadre, autorisée par son identifiant Discord à
    voir la Ready Room en lecture seule. `discord_id` est la clé primaire,
    SANS clé étrangère : l'invité n'a pas de profil, son identité ne vit que
    dans sa session et dans cette table. `invite_par` est l'administrateur qui
    a invité (une prolongation ne le change pas). Une invitation est active
    quand `revoque_le` est nul et `jusqua` postérieur à maintenant
    (`app.auth.invitation_active`)."""

    __tablename__ = "invitations"

    discord_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False
    )
    nom: Mapped[str] = mapped_column(Text, nullable=False)
    username: Mapped[str] = mapped_column(Text, nullable=False)
    invite_par: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False
    )
    cree_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    jusqua: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoque_le: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    derniere_entree: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Reglage(Base):
    """Lot « rr-env-epure » (v1.0105, migration 0045) -- un réglage de l'application gardé
    en base, qui n'est plus lu du `.env`. `cle` est le nom du réglage (`app/reglages.py`
    en tient les définitions) ; `valeur` son texte -- le jeton Fernet d'un secret, jamais le
    clair ; `maj_le` l'heure de PostgreSQL à l'écriture, `maj_par` l'agissant (nul pour une
    reprise du `.env`). Une ligne de plus, `_reprise`, marque la reprise unique du premier
    démarrage (sa valeur : l'instant ISO de la reprise). Aucune ligne pour un réglage
    vide : il vaut son défaut."""

    __tablename__ = "reglage"

    cle: Mapped[str] = mapped_column(Text, primary_key=True)
    valeur: Mapped[str] = mapped_column(Text, nullable=False)
    maj_le: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    maj_par: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=True
    )


class Depot(Base):
    """Lot « Le dépôt par occurrence » (rr-v1.2.0+12, migration 0059) -- un fichier que le membre
    d'une occurrence de mission donne aux inscrits de cette occurrence. La table ne porte que les
    métadonnées : le contenu vit sur disque, compressé (`app/depots.py`, `DEPOT_STORAGE_DIR`),
    jamais en base. `kind` : la nature du dépôt (`travail`, le fichier de travail de Mission Plan ;
    lot « Le partage de Mission Map, côté serveur » (rr-v1.2.0+17, migration 0061) : `paquet`, un paquet de vol, et
    `calque`, un jeu de calques, plusieurs par pilote ; lot « Le briefing PDF d'un évènement », migration 0072 :
    `briefing`, le PDF du Briefing Generator, un par pilote ; lot « Préparer dans Mission Generator », migration 0077 :
    `mission`, le `.miz` qu'un responsable remet à l'évènement, lu par les seuls responsables, un par responsable) ;
    `nom` : le nom que le déposant
    donne à son travail ; `format` : l'identifiant de format lu dans le fichier ; `taille` : les
    octets reçus ; `sha256` : leur empreinte. Un seul `travail` par pilote et par occurrence
    (`ux_depot_travail_pilote`), un seul `briefing` de même (`ux_depot_briefing_pilote`), une seule `mission`
    (`ux_depot_mission_pilote`) ; autant de `paquet` et de
    `calque` que le plafond de l'occurrence en admet. La ligne tombe avec l'évènement (`ON DELETE CASCADE`) ; son
    fichier, que la cascade ne voit pas, est effacé par la purge quotidienne."""

    __tablename__ = "depot"
    __table_args__ = (
        CheckConstraint("kind IN ('travail', 'paquet', 'calque', 'briefing', 'mission')", name="ck_depot_kind"),
        Index("ix_depot_event_occ", "event_id", "occ_date"),
        Index(
            "ux_depot_travail_pilote",
            "event_id",
            "occ_date",
            "profile_id",
            unique=True,
            postgresql_where=text("kind = 'travail'"),
        ),
        Index(
            "ux_depot_briefing_pilote",
            "event_id",
            "occ_date",
            "profile_id",
            unique=True,
            postgresql_where=text("kind = 'briefing'"),
        ),
        Index(
            "ux_depot_mission_pilote",
            "event_id",
            "occ_date",
            "profile_id",
            unique=True,
            postgresql_where=text("kind = 'mission'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("events.id", ondelete="CASCADE"), nullable=False
    )
    occ_date: Mapped[date] = mapped_column(Date, nullable=False)
    profile_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("profiles.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    nom: Mapped[str] = mapped_column(Text, nullable=False)
    format: Mapped[str] = mapped_column(Text, nullable=False)
    taille: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class DepotMessage(Base):
    """Lot « Supprimer un partage » (rr-v1.2.0+14, migration 0060) -- un message que « Poster sur Discord »
    a posté sur Discord pour un travail partagé (`Depot`) : le salon et l'identifiant du message, gardés pour
    l'effacer quand le travail est retiré (par le déposant ou un responsable) ou purgé 30 jours après la
    mission. Un travail peut avoir plusieurs messages (un envoi par quart d'heure, dans des salons
    différents) ; un remplacement du travail garde son `id`, donc ses messages. La ligne tombe avec le
    travail (`ON DELETE CASCADE`) : l'appelant en lit les paires `(salon_id, message_id)` AVANT de
    supprimer le travail."""

    __tablename__ = "depot_message"
    __table_args__ = (Index("ix_depot_message_depot", "depot_id"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    depot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("depot.id", ondelete="CASCADE"), nullable=False
    )
    salon_id: Mapped[str] = mapped_column(Text, nullable=False)
    message_id: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
