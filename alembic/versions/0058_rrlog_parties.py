"""Lot « Les parties d'un enregistrement coupé complètent la session » (rr-v1.2.0+5) : le registre des
reçus de l'agent connaît l'enregistrement, la partie et la façon dont elle se ferme.

`agent_rrlog` : quatre colonnes nullables -- `enregistrement` (texte, indexé : `ix_agent_rrlog_enregistrement`),
`partie` (entier), `fin_raison` (texte : `fin` ou `partie`), `fin_cause` (texte : `vide` ou `duree`). Les deux
premières viennent de la ligne `H` du format v5 (écrites à la réception), les deux autres de la ligne `F` (écrites à la
lecture par le Débrief).

`debrief_upload` : la contrainte `ck_debrief_upload_rattachement` (migration 0039) accepte aussi `'partie'` -- la
provenance d'une partie qui complète la session de la partie précédente. La descente remet `'titre'` aux lignes
`'partie'`, puis recrée l'ancienne contrainte.

Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente rend la contrainte d'avant et retire les quatre colonnes.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0058'
down_revision: Union[str, None] = '0057'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CONTRAINTE = 'ck_debrief_upload_rattachement'


def upgrade() -> None:
    op.add_column('agent_rrlog', sa.Column('enregistrement', sa.Text(), nullable=True))
    op.add_column('agent_rrlog', sa.Column('partie', sa.Integer(), nullable=True))
    op.add_column('agent_rrlog', sa.Column('fin_raison', sa.Text(), nullable=True))
    op.add_column('agent_rrlog', sa.Column('fin_cause', sa.Text(), nullable=True))
    op.create_index('ix_agent_rrlog_enregistrement', 'agent_rrlog', ['enregistrement'])
    op.drop_constraint(_CONTRAINTE, 'debrief_upload', type_='check')
    op.create_check_constraint(
        _CONTRAINTE, 'debrief_upload',
        "rattachement IN ('titre','contenu','manuel','partie')",
    )


def downgrade() -> None:
    op.drop_constraint(_CONTRAINTE, 'debrief_upload', type_='check')
    op.execute("UPDATE debrief_upload SET rattachement = 'titre' WHERE rattachement = 'partie'")
    op.create_check_constraint(
        _CONTRAINTE, 'debrief_upload',
        "rattachement IN ('titre','contenu','manuel')",
    )
    op.drop_index('ix_agent_rrlog_enregistrement', table_name='agent_rrlog')
    op.drop_column('agent_rrlog', 'fin_cause')
    op.drop_column('agent_rrlog', 'fin_raison')
    op.drop_column('agent_rrlog', 'partie')
    op.drop_column('agent_rrlog', 'enregistrement')
