"""Lot « Supprimer un partage » (rr-v1.2.0+14) : les messages que « Prévenir la mission » a postés.

Une table, `depot_message` : une ligne par message que le bot a posté sur Discord pour un travail
partagé (`depot`), avec son salon et son identifiant, pour l'effacer quand le travail est retiré ou
purgé. `depot_id` : suppression en cascade avec le travail (l'application lit les paires avant de
supprimer le travail) ; `salon_id` et `message_id` : les identifiants Discord, en texte ; `created_at` :
l'heure de PostgreSQL à l'insertion. Un travail peut avoir plusieurs messages. Un index,
`ix_depot_message_depot`, pour les lire par travail. Le modèle la déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire l'index puis la table ; elle ne touche à aucun message Discord
(ceux déjà postés restent, sans ligne : l'application ne les connaissait pas avant ce lot).

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0060'
down_revision: Union[str, None] = '0059'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'depot_message',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('depot_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('salon_id', sa.Text(), nullable=False),
        sa.Column('message_id', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['depot_id'], ['depot.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_depot_message_depot', 'depot_message', ['depot_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_depot_message_depot', table_name='depot_message')
    op.drop_table('depot_message')
