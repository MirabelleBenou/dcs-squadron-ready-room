"""Lot « Le joueur du serveur DCS lié à son pilote par son ucid » (v1.1.0+15) : le
compte DCS d'un membre.

Une table, `profile_dcs_ucid` : l'`ucid` d'un joueur du serveur DCS (unique, écrit en
minuscules) lié à un profil, avec son `origine` -- `alias` (posée par le moteur, d'après un
nom retenu), `identifier` (le geste d'un administrateur) ou `oublie` (une liaison oubliée ou
déliée : gardée, elle ne rattache plus rien et le moteur ne la repose pas). `profile_id` :
suppression en cascade, comme `profile_dcs_alias`.

Une colonne, `debrief_flight.ucid` (`Text`, nullable, indexée) : l'`ucid` du joueur d'un
vol, lu dans les lignes `J` des `.rrlog` de sa session. Les modèles les déclarent :
`alembic check` reste propre.

Additive. Réversible : la descente retire la colonne et la table.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0049'
down_revision: Union[str, None] = '0048'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'profile_dcs_ucid',
        sa.Column('id', sa.Integer(), sa.Identity(), nullable=False),
        sa.Column('ucid', sa.Text(), nullable=False),
        sa.Column('profile_id', sa.BigInteger(), nullable=False),
        sa.Column('origine', sa.Text(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.CheckConstraint(
            "origine IN ('alias','identifier','oublie')", name='ck_profile_dcs_ucid_origine'
        ),
        sa.ForeignKeyConstraint(['profile_id'], ['profiles.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('ucid', name='uq_profile_dcs_ucid_ucid'),
    )
    op.create_index(
        'ix_profile_dcs_ucid_profile_id', 'profile_dcs_ucid', ['profile_id'], unique=False
    )
    op.add_column('debrief_flight', sa.Column('ucid', sa.Text(), nullable=True))
    op.create_index('ix_debrief_flight_ucid', 'debrief_flight', ['ucid'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_debrief_flight_ucid', table_name='debrief_flight')
    op.drop_column('debrief_flight', 'ucid')
    op.drop_index('ix_profile_dcs_ucid_profile_id', table_name='profile_dcs_ucid')
    op.drop_table('profile_dcs_ucid')
