"""Lot « L'état du serveur DCS » (rr-v2.0.1+1) : le dernier état des instances que l'agent du serveur DCS a envoyé.

`agent_etat` : une ligne par jeton (`jeton_id`, clé primaire et clé étrangère `agent_jeton.id`, `ON DELETE CASCADE`),
le dernier état reçu, jamais d'historique. `etat_id` : l'identifiant rendu à l'agent, qu'il renvoie en en-tête pour dire
que rien n'a changé ; `recu_le` : l'envoi du corps ; `vu_le` : le dernier signe (envoi ou en-tête) ; `releve_le` :
l'heure de l'agent ; `version` : celle de l'agent (nul admis) ; `instances` : la liste, normalisée. La table naît vide.

Le modèle la déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la table.

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0068'
down_revision: Union[str, None] = '0067'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'agent_etat',
        sa.Column('jeton_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('etat_id', sa.String(length=64), nullable=False),
        sa.Column('recu_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('vu_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('releve_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('version', sa.String(length=32), nullable=True),
        sa.Column('instances', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(['jeton_id'], ['agent_jeton.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('jeton_id'),
    )


def downgrade() -> None:
    op.drop_table('agent_etat')
