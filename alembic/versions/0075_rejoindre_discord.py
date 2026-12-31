"""Lot « Rejoindre une escadrille depuis Discord », premier lot : « Libre ».

`squadron` gagne `entree_discord` (texte, non nul, `fermee` par défaut), contrainte `ck_squadron_entree_discord` :
`fermee` ou `libre`. Les escadrilles existantes sont fermées.

Le modèle la déclare : `alembic check` reste propre.

Réversible : la descente retire la contrainte, puis la colonne.

Revision ID: 0075
Revises: 0074
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0075'
down_revision: Union[str, None] = '0074'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('squadron', sa.Column('entree_discord', sa.Text(), server_default='fermee', nullable=False))
    op.create_check_constraint('ck_squadron_entree_discord', 'squadron', "entree_discord IN ('fermee', 'libre')")


def downgrade() -> None:
    op.drop_constraint('ck_squadron_entree_discord', 'squadron', type_='check')
    op.drop_column('squadron', 'entree_discord')
