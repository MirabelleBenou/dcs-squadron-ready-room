"""Lot « Les ordres à l'agent » (rr-v1.3.0+60) : le canal d'ordres de l'agent du serveur DCS.

`agent_ordre` : un ordre que la Ready Room pose à l'agent (`rrlog`, `agent-maj` ou `agent-version`). `id` est un uuid en
texte (le contrat de l'agent : 1 à 64 caractères `[A-Za-z0-9-]`). `etat` : `pose`, `remis` (l'agent l'a récupéré), puis
`fait`, `refuse` ou `echec` (le résultat qu'il rend) ; « expiré » et « sans réponse » se calculent à la lecture et ne
s'écrivent pas. `emis_le`, `par_id` (nul admis), `par_nom` et `source` (`centre` ou `discord`) disent qui l'a posé, quand et
d'où ; `remis_le` et `rendu_le` (nuls admis) les deux temps de l'agent ; `detail` (200 caractères au plus) et `version`
(32 au plus) ce qu'il rend. Aucune clé étrangère. Les contraintes `ck_agent_ordre_type`, `ck_agent_ordre_etat` et
`ck_agent_ordre_source` bornent les trois colonnes ; `ix_agent_ordre_emis_le` sert la liste du Centre, le canal de l'agent et
la purge. La table naît vide.

`agent_jeton.ordres_appel_le` : le dernier appel du canal des ordres par ce jeton (la pastille « à l'écoute » du Centre).
Nulle admise : les jetons existants n'ont jamais appelé le canal.

Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la colonne et la table.

Revision ID: 0066
Revises: 0065
Create Date: 2026-12-19
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0066'
down_revision: Union[str, None] = '0065'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'agent_ordre',
        sa.Column('id', sa.String(length=64), nullable=False),
        sa.Column('type', sa.String(length=32), nullable=False),
        sa.Column('etat', sa.String(length=16), nullable=False),
        sa.Column('emis_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('par_id', sa.String(length=64), nullable=True),
        sa.Column('par_nom', sa.String(length=100), nullable=False),
        sa.Column('source', sa.String(length=16), nullable=False),
        sa.Column('remis_le', sa.DateTime(timezone=True), nullable=True),
        sa.Column('rendu_le', sa.DateTime(timezone=True), nullable=True),
        sa.Column('detail', sa.String(length=200), nullable=True),
        sa.Column('version', sa.String(length=32), nullable=True),
        sa.CheckConstraint("type IN ('rrlog', 'agent-maj', 'agent-version')", name='ck_agent_ordre_type'),
        sa.CheckConstraint("etat IN ('pose', 'remis', 'fait', 'refuse', 'echec')", name='ck_agent_ordre_etat'),
        sa.CheckConstraint("source IN ('centre', 'discord')", name='ck_agent_ordre_source'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_agent_ordre_emis_le', 'agent_ordre', ['emis_le'])
    op.add_column('agent_jeton', sa.Column('ordres_appel_le', sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column('agent_jeton', 'ordres_appel_le')
    op.drop_index('ix_agent_ordre_emis_le', table_name='agent_ordre')
    op.drop_table('agent_ordre')
