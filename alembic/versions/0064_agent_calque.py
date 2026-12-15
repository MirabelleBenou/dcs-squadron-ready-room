"""Lot « Le calque Battleground » (rr-v1.3.0+20) : le dernier calque de dessins de Battleground que l'agent du serveur
DCS a envoyé.

`agent_calque` : une ligne au plus (`id = 1`, contrainte `ck_agent_calque_unique`), le dernier calque reçu, jamais
d'historique. `jeton_id` (clé étrangère `agent_jeton.id`, sans `ON DELETE`) : le jeton du dernier envoi accepté ;
`sha256` et `contenu` : le JSON non compressé, tel que reçu, et son empreinte ; `serveur`, `objets`, `ignores` ;
`recu_le` (le dernier envoi accepté) et `change_le` (le dernier envoi qui a changé le contenu). La table naît vide.

Le modèle la déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la table.

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0064'
down_revision: Union[str, None] = '0063'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'agent_calque',
        sa.Column('id', sa.Integer(), autoincrement=False, nullable=False),
        sa.Column('jeton_id', sa.BigInteger(), nullable=False),
        sa.Column('sha256', sa.Text(), nullable=False),
        sa.Column('contenu', sa.Text(), nullable=False),
        sa.Column('serveur', sa.Text(), nullable=False),
        sa.Column('objets', sa.Integer(), nullable=False),
        sa.Column('ignores', sa.Integer(), nullable=False),
        sa.Column('recu_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('change_le', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_agent_calque_unique'),
        sa.ForeignKeyConstraint(['jeton_id'], ['agent_jeton.id']),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_table('agent_calque')
