"""Lot « Le moteur du Débrief lit le journal du serveur DCS » (v1.1.0+13) : la raison
d'un refus.

Une colonne de `agent_rrlog` : `raison`, `Text`, nullable, sans index -- le code d'un
`.rrlog` que le Débrief refuse de lire (`etat` `refuse`) : `version` (version de la ligne
`H` hors 2 à 4) ou `lecture` (fichier illisible). Vide pour un reçu en attente ou lu. Le
modèle la déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la colonne.

Revision ID: 0048
Revises: 0047
Create Date: 2026-11-30
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0048'
down_revision: Union[str, None] = '0047'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('agent_rrlog', sa.Column('raison', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('agent_rrlog', 'raison')
