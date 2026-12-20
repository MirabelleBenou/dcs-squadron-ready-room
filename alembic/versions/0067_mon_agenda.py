"""Lot « Mon agenda » (rr-v1.3.0+63) : le flux iCalendar personnel d'un pilote.

Trois colonnes à `profiles` : `agenda_empreinte` (texte, nul admis : l'empreinte sha256 hexadécimale du jeton de
l'adresse secrète `/agenda/{jeton}.ics` -- le jeton en clair ne s'écrit jamais), `agenda_le` (date avec fuseau, nulle
admise : la création de l'adresse en cours) et `agenda_peut_etre` (booléen non nul, `false` par défaut : le flux porte
aussi les réponses « Peut-être »). L'index `ix_profiles_agenda_empreinte` est UNIQUE : la route publique cherche le
profil par égalité sur cette colonne ; plusieurs lignes nulles y cohabitent.

Le modèle `Profile` les déclare : `alembic check` reste propre.

Additive : aucun profil existant n'a d'adresse (`agenda_empreinte` nul), la case vaut `false`. Réversible : la descente
retire l'index puis les trois colonnes.

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-20
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0067'
down_revision: Union[str, None] = '0066'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('profiles', sa.Column('agenda_empreinte', sa.Text(), nullable=True))
    op.add_column('profiles', sa.Column('agenda_le', sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        'profiles',
        sa.Column('agenda_peut_etre', sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.create_index('ix_profiles_agenda_empreinte', 'profiles', ['agenda_empreinte'], unique=True)


def downgrade() -> None:
    op.drop_index('ix_profiles_agenda_empreinte', table_name='profiles')
    op.drop_column('profiles', 'agenda_peut_etre')
    op.drop_column('profiles', 'agenda_le')
    op.drop_column('profiles', 'agenda_empreinte')
