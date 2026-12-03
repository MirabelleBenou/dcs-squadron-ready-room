"""Lot « L'évènement privé » (v1.1.0+21) : retire la liste des salons de `RR-V1.1.0+20` ;
ajoute la case privée.

`salon_planning` et `events.salon_id` (migration `0052`) s'en vont : le bot poste un évènement
au Salon des réponses (`DISCORD_NOTIFY_CHANNEL_ID`), ou, s'il est privé, au Salon des réponses
privées (`DISCORD_PRIVATE_CHANNEL_ID`) quand ce réglage est posé (`discord_rsvp.salon_voulu`).

`events.prive` (booléen, non nul, `false` par défaut côté serveur) : l'évènement est caché aux
porteurs des rôles amis (capacité `planif.ami`) et à l'invité, pour toute la série ; un
administrateur le voit toujours.

Le modèle le déclare : `alembic check` reste propre.

Réversible : la descente retire la colonne, puis recrée `events.salon_id` et `salon_planning`
au schéma de `0052`, vides. La descente retire `events.prive` : sur le code de `RR-V1.1.0+20`,
les évènements privés redeviennent publics.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0053'
down_revision: Union[str, None] = '0052'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table('salon_planning')
    op.drop_column('events', 'salon_id')
    op.add_column(
        'events',
        sa.Column('prive', sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column('events', 'prive')
    op.add_column('events', sa.Column('salon_id', sa.Text(), nullable=True))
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
