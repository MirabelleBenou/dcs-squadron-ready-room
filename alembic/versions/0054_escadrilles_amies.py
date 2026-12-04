"""Lot « Les escadrilles amies » (v1.1.0+29) : une escadrille marquée « amie », ses pilotes,
et les amies qu'un évènement privé admet.

`squadron.amie` (booléen, non nul, `false` par défaut côté serveur) : la ligne de l'écran
Escadrilles du Centre est une escadrille amie -- hors de l'escadre (ORBAT, effectif, bilans).

`profiles.escadrille_amie_id` (entier, nul permis, clé étrangère `squadron.id`, `ON DELETE SET
NULL`) : l'escadrille amie d'un pilote qui s'inscrit par le bot ; NULL pour tout autre profil.
Un pilote d'amie n'a jamais d'appartenance (`squadron_membership`).

`event_escadrille_amie` : les escadrilles amies qu'un évènement privé admet (clé primaire
`event_id` + `squadron_id`, les deux en `ON DELETE CASCADE`).

Le modèle le déclare : `alembic check` reste propre.

Réversible : la descente retire la table, puis les deux colonnes. Sur le code de `RR-V1.1.0+28`,
les escadrilles amies redeviennent des escadrilles de l'escadre et leurs pilotes des profils
sans escadrille.

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0054'
down_revision: Union[str, None] = '0053'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'squadron',
        sa.Column('amie', sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        'profiles',
        sa.Column('escadrille_amie_id', sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        'profiles_escadrille_amie_id_fkey',
        'profiles',
        'squadron',
        ['escadrille_amie_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.create_table(
        'event_escadrille_amie',
        sa.Column('event_id', sa.UUID(), nullable=False),
        sa.Column('squadron_id', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['event_id'], ['events.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['squadron_id'], ['squadron.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('event_id', 'squadron_id'),
    )


def downgrade() -> None:
    op.drop_table('event_escadrille_amie')
    op.drop_constraint('profiles_escadrille_amie_id_fkey', 'profiles', type_='foreignkey')
    op.drop_column('profiles', 'escadrille_amie_id')
    op.drop_column('squadron', 'amie')
