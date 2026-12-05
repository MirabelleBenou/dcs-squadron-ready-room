"""Lot « Le vol multiplace » (rr-v1.2.0+2) : l'équipage d'un vol.

Une table, `debrief_flight_equipage` : une ligne par équipier d'un vol -- un membre de
l'équipage à un siège autre que celui du pilote (`siege` >= 2). `flight_id` : suppression en
cascade avec le vol ; `profile_id` : le membre rattaché, nul s'il n'est pas reconnu ; `nom` :
le nom DCS vu ; `ucid` : jamais servi par l'API ; `t_debut`, `t_fin` : sa fenêtre à bord ;
`source` : `debrief` ou `rrlog` ; `stats` : ses statistiques. Le pilote reste dans
`debrief_flight` : aucune colonne existante ne change. Le moteur réécrit ces lignes à chaque
recalcul de la session. Le modèle la déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la table ; le prochain recalcul de chaque session
la remplit de nouveau.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0056'
down_revision: Union[str, None] = '0055'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'debrief_flight_equipage',
        sa.Column('id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('flight_id', postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column('siege', sa.Integer(), nullable=False),
        sa.Column('profile_id', sa.BigInteger(), nullable=True),
        sa.Column('nom', sa.Text(), nullable=True),
        sa.Column('ucid', sa.Text(), nullable=True),
        sa.Column('t_debut', sa.Float(), nullable=False),
        sa.Column('t_fin', sa.Float(), nullable=False),
        sa.Column('source', sa.Text(), nullable=False),
        sa.Column('stats', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint('siege >= 2', name='ck_debrief_flight_equipage_siege'),
        sa.CheckConstraint(
            "source IN ('debrief','rrlog')", name='ck_debrief_flight_equipage_source'
        ),
        sa.ForeignKeyConstraint(['flight_id'], ['debrief_flight.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['profile_id'], ['profiles.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ix_debrief_flight_equipage_flight_id', 'debrief_flight_equipage', ['flight_id'],
        unique=False,
    )
    op.create_index(
        'ix_debrief_flight_equipage_profile_id', 'debrief_flight_equipage', ['profile_id'],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index('ix_debrief_flight_equipage_profile_id', table_name='debrief_flight_equipage')
    op.drop_index('ix_debrief_flight_equipage_flight_id', table_name='debrief_flight_equipage')
    op.drop_table('debrief_flight_equipage')
