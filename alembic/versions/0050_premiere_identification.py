"""Lot « La première identification d'un pilote » (v1.1.0+17) : l'ordre des sources, la
contradiction, les noms DCS du membre.

1. `profile_dcs_alias.libelle` (`Text`, nullable) : le nom tel que saisi ou observé, pour
   l'affichage ; `alias_segment` reste la clé (minuscules). Les lignes existantes : nul.
2. `profile_dcs_ucid` : la contrainte d'`origine` admet `debrief` (le compte DCS libre
   retenu par un `debrief.log`).
3. Une table, `ucid_contradiction_gardee` : la contradiction qu'un administrateur a gardée
   (l'`ucid`, le profil du déposant, le profil lié), unique sur les trois.

Les modèles les déclarent : `alembic check` reste propre.

Réversible : la descente efface les lignes `debrief` avant de remettre l'ancienne
contrainte, retire la table et la colonne.

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0050'
down_revision: Union[str, None] = '0049'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('profile_dcs_alias', sa.Column('libelle', sa.Text(), nullable=True))
    op.drop_constraint('ck_profile_dcs_ucid_origine', 'profile_dcs_ucid', type_='check')
    op.create_check_constraint(
        'ck_profile_dcs_ucid_origine',
        'profile_dcs_ucid',
        "origine IN ('alias','identifier','oublie','debrief')",
    )
    op.create_table(
        'ucid_contradiction_gardee',
        sa.Column('id', sa.Integer(), sa.Identity(), nullable=False),
        sa.Column('ucid', sa.Text(), nullable=False),
        sa.Column('profile_id_depose', sa.BigInteger(), nullable=False),
        sa.Column('profile_id_lie', sa.BigInteger(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(['profile_id_depose'], ['profiles.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['profile_id_lie'], ['profiles.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'ucid', 'profile_id_depose', 'profile_id_lie',
            name='uq_ucid_contradiction_gardee',
        ),
    )


def downgrade() -> None:
    op.drop_table('ucid_contradiction_gardee')
    op.execute("DELETE FROM profile_dcs_ucid WHERE origine = 'debrief'")
    op.drop_constraint('ck_profile_dcs_ucid_origine', 'profile_dcs_ucid', type_='check')
    op.create_check_constraint(
        'ck_profile_dcs_ucid_origine',
        'profile_dcs_ucid',
        "origine IN ('alias','identifier','oublie')",
    )
    op.drop_column('profile_dcs_alias', 'libelle')
