"""Lot « La Ready Room pilote la mise à jour de l'agent du serveur DCS » (rr-v1.3.0+12) : ce que le serveur annonce,
ce que la Ready Room lui impose, et la version qu'elle désigne.

`agent_jeton` : huit colonnes nullables, sans défaut -- l'annonce de l'agent à son dernier appel
(`annonce_version`, `annonce_mode`, `annonce_pilotage`, `annonce_etat`, `annonce_detail`, `annonce_le`) et ce que la Ready
Room demande pour CE jeton (`mode_impose`, `maintenant_le`). Un jeton neuf repart à vide.

`agent_version_designee` : la version de l'agent que la Ready Room désigne, une pour toute la Ready Room. Une ligne au
plus (`id = 1`, contrainte `ck_agent_version_designee_unique`) : `version`, `sha256` (lu sur la release officielle),
`designee_le` (l'heure de PostgreSQL) et `designee_par` (l'identifiant du compte, texte, sans clé étrangère). La table
naît vide : rien n'est désigné.

Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la table et les huit colonnes.

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0063'
down_revision: Union[str, None] = '0062'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('agent_jeton', sa.Column('annonce_version', sa.Text(), nullable=True))
    op.add_column('agent_jeton', sa.Column('annonce_mode', sa.Text(), nullable=True))
    op.add_column('agent_jeton', sa.Column('annonce_pilotage', sa.Boolean(), nullable=True))
    op.add_column('agent_jeton', sa.Column('annonce_etat', sa.Text(), nullable=True))
    op.add_column('agent_jeton', sa.Column('annonce_detail', sa.Text(), nullable=True))
    op.add_column('agent_jeton', sa.Column('annonce_le', sa.DateTime(timezone=True), nullable=True))
    op.add_column('agent_jeton', sa.Column('mode_impose', sa.Text(), nullable=True))
    op.add_column('agent_jeton', sa.Column('maintenant_le', sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        'agent_version_designee',
        sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('version', sa.Text(), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column(
            'designee_le',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column('designee_par', sa.Text(), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_agent_version_designee_unique'),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_table('agent_version_designee')
    op.drop_column('agent_jeton', 'maintenant_le')
    op.drop_column('agent_jeton', 'mode_impose')
    op.drop_column('agent_jeton', 'annonce_le')
    op.drop_column('agent_jeton', 'annonce_detail')
    op.drop_column('agent_jeton', 'annonce_etat')
    op.drop_column('agent_jeton', 'annonce_pilotage')
    op.drop_column('agent_jeton', 'annonce_mode')
    op.drop_column('agent_jeton', 'annonce_version')
