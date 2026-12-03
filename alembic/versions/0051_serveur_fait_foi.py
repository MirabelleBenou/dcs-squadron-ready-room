"""Lot « Le bloc Sources quand le journal du serveur DCS fait foi » (v1.1.0+18) : l'indicateur
de la session.

`debrief_session.serveur_fait_foi` (`Boolean`, NOT NULL, défaut `false`) : la session a un
`.rrlog` qui fait foi (`rrlog.fait_foi`). Le moteur le pose à chaque recalcul
(`engine.recompute_session`) ; la lecture d'une session ne lit que la colonne. Les sessions
existantes prennent leur valeur au recalcul du démarrage (`ENGINE_REVISION` change avec ce
lot).

Le modèle la déclare : `alembic check` reste propre.

Réversible : la descente retire la colonne.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0051'
down_revision: Union[str, None] = '0050'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'debrief_session',
        sa.Column('serveur_fait_foi', sa.Boolean(), server_default=sa.text('false'), nullable=False),
    )


def downgrade() -> None:
    op.drop_column('debrief_session', 'serveur_fait_foi')
