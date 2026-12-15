"""Lot « Le garde-fou du rattachement » (rr-v1.3.0+22) : la trace de ce que « Rattacher » pose sur les liens d'identité.

`profile_dcs_alias.pose_par_rattachement` : vrai quand la ligne (le nom retenu) a été insérée par un rattachement à la
main (`POST .../identify`). `profile_dcs_ucid.pose_par_rattachement` : vrai quand le rattachement a posé ou remplacé la
ligne (le compte DCS) ; `profile_id_avant` (clé étrangère `profiles.id`, `ON DELETE SET NULL`) et `origine_avant` : le
membre et l'origine de la ligne avant ce geste, nuls s'il n'y en avait pas -- de quoi rendre le compte à son ancien
membre au détachement. `ck_profile_dcs_ucid_origine_avant` borne `origine_avant` aux origines de la table.

Les lignes existantes prennent `false` et `NULL` : aucune trace n'est inventée pour le passé.

Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire les colonnes et la contrainte.

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0065'
down_revision: Union[str, None] = '0064'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'profile_dcs_alias',
        sa.Column('pose_par_rattachement', sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        'profile_dcs_ucid',
        sa.Column('pose_par_rattachement', sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        'profile_dcs_ucid',
        sa.Column('profile_id_avant', sa.BigInteger(), sa.ForeignKey('profiles.id', ondelete='SET NULL'), nullable=True),
    )
    op.add_column('profile_dcs_ucid', sa.Column('origine_avant', sa.Text(), nullable=True))
    op.create_check_constraint(
        'ck_profile_dcs_ucid_origine_avant', 'profile_dcs_ucid',
        "origine_avant IS NULL OR origine_avant IN ('alias','identifier','oublie','debrief')",
    )


def downgrade() -> None:
    op.drop_constraint('ck_profile_dcs_ucid_origine_avant', 'profile_dcs_ucid', type_='check')
    op.drop_column('profile_dcs_ucid', 'origine_avant')
    op.drop_column('profile_dcs_ucid', 'profile_id_avant')
    op.drop_column('profile_dcs_ucid', 'pose_par_rattachement')
    op.drop_column('profile_dcs_alias', 'pose_par_rattachement')
