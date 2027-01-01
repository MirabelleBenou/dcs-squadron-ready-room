"""Lot « rr-v2.0.1+47 » : déposer un `.miz` sur le serveur DCS, et en supprimer un.

`agent_ordre` : la contrainte `ck_agent_ordre_type` admet `mission-deposer` et `mission-supprimer` ; `ck_agent_ordre_etape`
admet `telechargement` ; la table gagne `octets`, `sha256` et `remplacer`, nuls admis (le fichier d'un dépôt et la mission
qu'il remplace). `agent_missions` gagne `gestionnaire`, nul admis. Les lignes existantes les ont à nul.

Le modèle les déclare : `alembic check` reste propre.

Réversible : la descente efface d'abord les ordres des deux types, que l'ancienne contrainte refuse, puis retire les
colonnes.

Revision ID: 0078
Revises: 0077
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0078'
down_revision: Union[str, None] = '0077'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TYPES_AVANT = (
    "type IN ('rrlog', 'agent-maj', 'agent-version', 'diagnostic', 'mission-charger', 'mission-relancer', "
    "'mission-pause', 'mission-reprendre', 'mission-arreter', 'mission-annuler', 'pause-auto'"
)
_TYPES = _TYPES_AVANT + ", 'mission-deposer', 'mission-supprimer')"
_ETAPES_AVANT = "etape IN ('preavis', 'chargement'"


def upgrade() -> None:
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES)
    op.drop_constraint('ck_agent_ordre_etape', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_etape', 'agent_ordre', _ETAPES_AVANT + ", 'telechargement')")
    op.add_column('agent_ordre', sa.Column('octets', sa.BigInteger(), nullable=True))
    op.add_column('agent_ordre', sa.Column('sha256', sa.String(length=64), nullable=True))
    op.add_column('agent_ordre', sa.Column('remplacer', sa.String(length=64), nullable=True))
    op.add_column('agent_missions', sa.Column('gestionnaire', sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM agent_ordre WHERE type IN ('mission-deposer', 'mission-supprimer')")
    op.drop_column('agent_missions', 'gestionnaire')
    op.drop_column('agent_ordre', 'remplacer')
    op.drop_column('agent_ordre', 'sha256')
    op.drop_column('agent_ordre', 'octets')
    op.drop_constraint('ck_agent_ordre_etape', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_etape', 'agent_ordre', _ETAPES_AVANT + ")")
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES_AVANT + ")")
