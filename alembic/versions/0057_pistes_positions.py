"""Lot « Le moteur des pistes et des positions » (rr-v1.2.0+3) : les positions des évènements
et le résumé des pistes d'une séance.

`debrief_event` : six colonnes `Float`, nul permis, sans index -- `initiator_x`, `initiator_y`,
`initiator_alt`, `target_x`, `target_y`, `target_alt` (x nord, y = z DCS comme
`debrief_graveyard`, altitude ; m), tirées du `.rrlog` par le moteur.
`debrief_session.pistes` (JSONB, nul permis, sans défaut) : le résumé du fichier des pistes de
la séance, posé par le moteur à chaque recalcul ; NULL sans `.rrlog` parmi les sources.

Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire les sept colonnes ; le prochain recalcul de chaque
séance les repose (l'empreinte du moteur change avec ce lot).

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0057'
down_revision: Union[str, None] = '0056'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_POSITIONS = ('initiator_x', 'initiator_y', 'initiator_alt', 'target_x', 'target_y', 'target_alt')


def upgrade() -> None:
    for nom in _POSITIONS:
        op.add_column('debrief_event', sa.Column(nom, sa.Float(), nullable=True))
    op.add_column(
        'debrief_session',
        sa.Column('pistes', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column('debrief_session', 'pistes')
    for nom in reversed(_POSITIONS):
        op.drop_column('debrief_event', nom)
