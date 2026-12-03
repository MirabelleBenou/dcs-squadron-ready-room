"""Lot « Les salons de planning » (v1.1.0+20) : les salons déclarés à la Configuration du Centre,
et le salon de chaque évènement.

`salon_planning` : `channel_id` (texte, clé primaire), `nom` (texte, non nul : le nom du salon
lu sur le serveur Discord à la déclaration), `ajoute_par` (`bigint`, nul, clé étrangère
`profiles.id`), `ajoute_le` (`timestamptz`, non nul, `now()` par défaut). Le Salon des réponses
(`DISCORD_NOTIFY_CHANNEL_ID`) n'y figure jamais : il reste un réglage.

`events.salon_id` (texte, nul) : le salon où le bot poste l'évènement, pour toute la série ; nul,
le Salon des réponses. Un salon retiré de la liste renvoie ses évènements au Salon des réponses
sans que la colonne soit réécrite (`discord_rsvp.salon_de`).

Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente retire la colonne, puis la table.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0052'
down_revision: Union[str, None] = '0051'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'salon_planning',
        sa.Column('channel_id', sa.Text(), nullable=False),
        sa.Column('nom', sa.Text(), nullable=False),
        sa.Column('ajoute_par', sa.BigInteger(), nullable=True),
        sa.Column(
            'ajoute_le', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False
        ),
        sa.ForeignKeyConstraint(['ajoute_par'], ['profiles.id']),
        sa.PrimaryKeyConstraint('channel_id'),
    )
    op.add_column('events', sa.Column('salon_id', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('events', 'salon_id')
    op.drop_table('salon_planning')
