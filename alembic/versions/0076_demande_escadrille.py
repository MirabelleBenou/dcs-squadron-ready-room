"""Lot « Rejoindre une escadrille depuis Discord », second lot : « Sur validation du chef ou adjoint ».

`ck_squadron_entree_discord` admet `validation` en plus de `fermee` et `libre`. Table neuve `demande_escadrille`
(les demandes d'entrée), avec l'index unique partiel qui n'admet qu'une demande en attente par personne et par
escadrille. Aucune donnée existante ne bouge.

Le modèle déclare tout : `alembic check` reste propre.

Réversible : la descente referme les escadrilles `validation`, remet la contrainte d'avant et retire la table.

Revision ID: 0076
Revises: 0075
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0076'
down_revision: Union[str, None] = '0075'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint('ck_squadron_entree_discord', 'squadron', type_='check')
    op.create_check_constraint(
        'ck_squadron_entree_discord', 'squadron', "entree_discord IN ('fermee', 'libre', 'validation')")
    op.create_table(
        'demande_escadrille',
        sa.Column('id', sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column('profile_id', sa.BigInteger(), nullable=False),
        sa.Column('nom', sa.Text(), nullable=False),
        sa.Column('langue', sa.Text(), nullable=False),
        sa.Column('squadron_id', sa.Integer(), nullable=False),
        sa.Column('statut', sa.Text(), nullable=False),
        sa.Column('demandee_le', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('repondue_le', sa.DateTime(timezone=True), nullable=True),
        sa.Column('repondue_par', sa.BigInteger(), nullable=True),
        sa.Column('messages', postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.CheckConstraint("statut IN ('attente', 'acceptee', 'refusee', 'annulee', 'close')",
                           name='ck_demande_escadrille_statut'),
        sa.ForeignKeyConstraint(['squadron_id'], ['squadron.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'ux_demande_escadrille_attente', 'demande_escadrille', ['profile_id', 'squadron_id'], unique=True,
        postgresql_where=sa.text("statut = 'attente'"))


def downgrade() -> None:
    op.drop_table('demande_escadrille')
    op.execute("UPDATE squadron SET entree_discord = 'fermee' WHERE entree_discord = 'validation'")
    op.drop_constraint('ck_squadron_entree_discord', 'squadron', type_='check')
    op.create_check_constraint('ck_squadron_entree_discord', 'squadron', "entree_discord IN ('fermee', 'libre')")
