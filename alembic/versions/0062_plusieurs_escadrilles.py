"""Lot « Un membre peut appartenir à plusieurs escadrilles » (v1.3.0+5) : une appartenance ouverte
par escadrille (et non plus par profil), et l'escadrille de réserve.

`ux_squadron_membership_open_per_profile` (unique partiel sur `profile_id`, `ended_at IS NULL`,
migration 0011) est retiré ; l'index unique partiel `ux_squadron_membership_open_per_profile_squadron`
(`profile_id`, `squadron_id`, `ended_at IS NULL`) le remplace : une seule appartenance ouverte par
profil ET par escadrille. Les index `ux_squadron_leader_per_squadron` et
`ux_squadron_deputy_per_squadron` (0014) sont par escadrille : ils restent.

`squadron.reserve` (booléen, non nul, `false` par défaut côté serveur) : l'escadrille est une
escadrille de réserve.

Aucune donnée ne change à la montée : chaque appartenance d'aujourd'hui reste valide.

Réversible, sans jamais supprimer de donnée : la descente REFUSE (message clair) si un profil porte
deux appartenances ouvertes ou plus ; sinon elle remet l'index d'origine et retire la colonne.

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-13
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0062'
down_revision: Union[str, None] = '0061'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index('ux_squadron_membership_open_per_profile', table_name='squadron_membership')
    op.create_index(
        'ux_squadron_membership_open_per_profile_squadron',
        'squadron_membership',
        ['profile_id', 'squadron_id'],
        unique=True,
        postgresql_where=sa.text('ended_at IS NULL'),
    )
    op.add_column(
        'squadron',
        sa.Column('reserve', sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    doubles = op.get_bind().execute(
        sa.text(
            'SELECT profile_id, count(*) FROM squadron_membership '
            'WHERE ended_at IS NULL GROUP BY profile_id HAVING count(*) > 1 ORDER BY profile_id'
        )
    ).all()
    if doubles:
        profils = ', '.join(str(p) for p, _n in doubles[:10]) + (' …' if len(doubles) > 10 else '')
        raise RuntimeError(
            f"Descente refusée : {len(doubles)} profil(s) portent plusieurs appartenances "
            f"ouvertes à des escadrilles (profils : {profils}). Le schéma d'avant n'admet qu'une "
            "appartenance ouverte par profil ; aucune donnée n'est supprimée. Ferme les "
            "appartenances en trop, puis recommence."
        )
    op.drop_column('squadron', 'reserve')
    op.drop_index('ux_squadron_membership_open_per_profile_squadron', table_name='squadron_membership')
    op.create_index(
        'ux_squadron_membership_open_per_profile',
        'squadron_membership',
        ['profile_id'],
        unique=True,
        postgresql_where=sa.text('ended_at IS NULL'),
    )
