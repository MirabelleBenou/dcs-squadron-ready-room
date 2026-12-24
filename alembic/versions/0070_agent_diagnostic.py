"""Lot « Le diagnostic de l'agent » : l'ordre `diagnostic`, les rapports et les types annoncés.

`agent_ordre` : la contrainte `ck_agent_ordre_type` admet `diagnostic`.

`agent_jeton.ordres_annonces` (nul admis) : les types d'ordre que ce jeton a annoncés à son dernier appel du canal
(`X-RR-Agent-Ordres`). Les jetons existants repartent à nul : le bouton attend leur prochain appel.

`agent_rapport` : un rapport de diagnostic reçu (`POST /api/agent/diagnostic`). `id` est un uuid en texte ; `serveur_id`, le
serveur auquel il appartient (`agent_serveur.id`) ; `recu_le` ; `origine` (`ordre`, `assistant` ou nul, contrainte
`ck_agent_rapport_origine`) ; `version` (32 au plus, nul admis) ; `taille` (les octets reçus) ; `contenu` (le texte).
`ix_agent_rapport_serveur_recu_le` sert la liste du Centre et la purge aux 5 plus récents d'un serveur. La table naît vide.

Le modèle les déclare : `alembic check` reste propre.

Réversible : la descente efface d'abord les ordres `diagnostic`, que l'ancienne contrainte refuse, puis retire la table et la
colonne.

Revision ID: 0070
Revises: 0069
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0070'
down_revision: Union[str, None] = '0069'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TYPES = "type IN ('rrlog', 'agent-maj', 'agent-version', 'diagnostic')"
_TYPES_AVANT = "type IN ('rrlog', 'agent-maj', 'agent-version')"


def upgrade() -> None:
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES)
    op.add_column('agent_jeton', sa.Column('ordres_annonces', sa.Text(), nullable=True))
    op.create_table(
        'agent_rapport',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('serveur_id', sa.BigInteger(), nullable=False),
        sa.Column('recu_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('origine', sa.String(length=16), nullable=True),
        sa.Column('version', sa.String(length=32), nullable=True),
        sa.Column('taille', sa.Integer(), nullable=False),
        sa.Column('contenu', sa.Text(), nullable=False),
        sa.CheckConstraint("origine IN ('ordre', 'assistant')", name='ck_agent_rapport_origine'),
        sa.ForeignKeyConstraint(['serveur_id'], ['agent_serveur.id'], name='agent_rapport_serveur_id_fkey'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_agent_rapport_serveur_recu_le', 'agent_rapport', ['serveur_id', 'recu_le'])


def downgrade() -> None:
    op.drop_index('ix_agent_rapport_serveur_recu_le', table_name='agent_rapport')
    op.drop_table('agent_rapport')
    op.drop_column('agent_jeton', 'ordres_annonces')
    op.execute("DELETE FROM agent_ordre WHERE type = 'diagnostic'")
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES_AVANT)
