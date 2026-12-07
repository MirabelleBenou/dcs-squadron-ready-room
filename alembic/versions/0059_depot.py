"""Lot « Le dépôt par occurrence » (rr-v1.2.0+12) : la table des travaux partagés à une mission.

Une table, `depot` : une ligne par fichier que le membre d'une occurrence de mission donne aux
inscrits de cette occurrence. Elle ne porte que les métadonnées -- le contenu vit sur disque,
compressé (`DEPOT_STORAGE_DIR`), jamais en base. `event_id` : suppression en cascade avec
l'évènement ; `profile_id` : le déposant (sans cascade, comme les réponses) ; `kind` : la nature du
dépôt, `travail` seule pour l'instant (`ck_depot_kind`, un CHECK et non un type énuméré : un lot
futur l'élargit sans toucher un type Postgres) ; `nom`, `format`, `taille`, `sha256` : ce que la
route de dépôt a lu et compté. Deux index : `ix_depot_event_occ` pour la liste d'une occurrence, et
l'index unique partiel `ux_depot_travail_pilote`, un seul `travail` par pilote et par occurrence.
Le modèle la déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la table, ses index et ses contraintes avec elle ; elle ne
touche pas aux fichiers du volume `depots`.

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0059'
down_revision: Union[str, None] = '0058'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'depot',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('event_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('occ_date', sa.Date(), nullable=False),
        sa.Column('profile_id', sa.BigInteger(), nullable=False),
        sa.Column('kind', sa.Text(), nullable=False),
        sa.Column('nom', sa.Text(), nullable=False),
        sa.Column('format', sa.Text(), nullable=False),
        sa.Column('taille', sa.Integer(), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("kind IN ('travail')", name='ck_depot_kind'),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['profile_id'], ['profiles.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_depot_event_occ', 'depot', ['event_id', 'occ_date'], unique=False)
    op.create_index(
        'ux_depot_travail_pilote', 'depot', ['event_id', 'occ_date', 'profile_id'],
        unique=True, postgresql_where=sa.text("kind = 'travail'"),
    )


def downgrade() -> None:
    op.drop_index('ux_depot_travail_pilote', table_name='depot', postgresql_where=sa.text("kind = 'travail'"))
    op.drop_index('ix_depot_event_occ', table_name='depot')
    op.drop_table('depot')
