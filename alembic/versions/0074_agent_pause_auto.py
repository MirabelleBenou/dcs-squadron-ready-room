"""Lot « La pause automatique » : l'ordre `pause-auto`.

`agent_ordre` : la contrainte `ck_agent_ordre_type` admet `pause-auto` ; la table gagne `regle` (la règle que porte cet
ordre, nulle admise), contrainte `ck_agent_ordre_regle` : `dcs`, `jamais`, `sans-joueur` ou `chargement`. Les ordres
existants l'ont à nul.

Le modèle les déclare : `alembic check` reste propre.

Réversible : la descente efface d'abord les ordres `pause-auto`, que l'ancienne contrainte refuse, puis retire la colonne.

Revision ID: 0074
Revises: 0073
Create Date: 2026-12-31
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0074'
down_revision: Union[str, None] = '0073'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TYPES_AVANT = (
    "type IN ('rrlog', 'agent-maj', 'agent-version', 'diagnostic', 'mission-charger', 'mission-relancer', "
    "'mission-pause', 'mission-reprendre', 'mission-arreter', 'mission-annuler'"
)
_TYPES = _TYPES_AVANT + ", 'pause-auto')"


def upgrade() -> None:
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES)
    op.add_column('agent_ordre', sa.Column('regle', sa.String(length=16), nullable=True))
    op.create_check_constraint(
        'ck_agent_ordre_regle', 'agent_ordre', "regle IN ('dcs', 'jamais', 'sans-joueur', 'chargement')"
    )


def downgrade() -> None:
    op.execute("DELETE FROM agent_ordre WHERE type = 'pause-auto'")
    op.drop_constraint('ck_agent_ordre_regle', 'agent_ordre', type_='check')
    op.drop_column('agent_ordre', 'regle')
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES_AVANT + ")")
