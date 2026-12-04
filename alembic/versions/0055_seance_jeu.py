"""Lot « La météo et le théâtre de la mission tirés du journal du serveur DCS » (v1.1.0+33) :
la séance garde la mission en jeu d'un `.rrlog`.

`debrief_session.jeu` (JSONB, nul permis, sans défaut) : `{"theatre", "date", "meteo"}` --
le théâtre et la date de la mission (ligne `H`) et sa météo (ligne `M`), posés par le moteur à
chaque recalcul ; NULL pour une séance sans `.rrlog` ou sans rien à dire. L'heure en jeu reste
`horloge_mission_s`.

Le modèle le déclare : `alembic check` reste propre.

Réversible : la descente retire la colonne ; le prochain recalcul de chaque séance la repose.

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0055'
down_revision: Union[str, None] = '0054'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        'debrief_session',
        sa.Column('jeu', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('debrief_session', 'jeu')
