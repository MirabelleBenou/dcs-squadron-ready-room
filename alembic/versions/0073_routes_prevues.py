"""Lot « La route prévue » : les routes gardées après l'effacement des travaux, et le choix à la main d'un vol.

`route_gardee` : une ligne par dépôt `travail` effacé par la purge dont le jour a une séance (ses routes seules).
`depot_id` en clé primaire, sans clé étrangère : le dépôt n'existe plus. La ligne tombe avec l'évènement.
`route_choix` : une ligne par (séance, objet) dont la route a été choisie à la main ; `cle` nulle : aucune route.
La ligne tombe avec la séance.

Additive. Réversible : la descente retire les deux tables, avec les routes et les choix qu'elles portent.

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-25
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0073'
down_revision: Union[str, None] = '0072'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'route_gardee',
        sa.Column('depot_id', postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('event_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('events.id', ondelete='CASCADE'), nullable=False),
        sa.Column('occ_date', sa.Date(), nullable=False),
        sa.Column('profile_id', sa.BigInteger(), sa.ForeignKey('profiles.id'), nullable=False),
        sa.Column('depose_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('routes', postgresql.JSONB(), nullable=False),
    )
    op.create_index('ix_route_gardee_occ_date', 'route_gardee', ['occ_date'])
    op.create_table(
        'route_choix',
        sa.Column('session_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('debrief_session.id', ondelete='CASCADE'), primary_key=True, nullable=False),
        sa.Column('object_id', sa.Text(), primary_key=True, nullable=False),
        sa.Column('cle', sa.Text(), nullable=True),
        sa.Column('profile_id', sa.BigInteger(), sa.ForeignKey('profiles.id'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('route_choix')
    op.drop_index('ix_route_gardee_occ_date', table_name='route_gardee')
    op.drop_table('route_gardee')
