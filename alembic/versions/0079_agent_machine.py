"""Lot « rr-v2.0.1+48 » : arrêter la machine du serveur DCS.

`agent_ordre` : la contrainte `ck_agent_ordre_type` admet `machine-arreter` et `machine-annuler` ; `ck_agent_ordre_etape`
admet `fermeture` et `envoi` ; la table gagne `joueurs_vus` (le nombre de joueurs affiché à la confirmation), nul admis.
Les lignes existantes l'ont à nul.

Le modèle les déclare : `alembic check` reste propre.

Réversible : la descente efface d'abord les ordres des deux types, que l'ancienne contrainte refuse, puis retire la
colonne.

Revision ID: 0079
Revises: 0078
Create Date: 2027-01-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0079'
down_revision: Union[str, None] = '0078'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TYPES_AVANT = (
    "type IN ('rrlog', 'agent-maj', 'agent-version', 'diagnostic', 'mission-charger', 'mission-relancer', "
    "'mission-pause', 'mission-reprendre', 'mission-arreter', 'mission-annuler', 'pause-auto', 'mission-deposer', "
    "'mission-supprimer'"
)
_TYPES = _TYPES_AVANT + ", 'machine-arreter', 'machine-annuler')"
_ETAPES_AVANT = "etape IN ('preavis', 'chargement', 'telechargement'"


def upgrade() -> None:
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES)
    op.drop_constraint('ck_agent_ordre_etape', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_etape', 'agent_ordre', _ETAPES_AVANT + ", 'fermeture', 'envoi')")
    op.add_column('agent_ordre', sa.Column('joueurs_vus', sa.Integer(), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM agent_ordre WHERE type IN ('machine-arreter', 'machine-annuler')")
    op.drop_column('agent_ordre', 'joueurs_vus')
    op.drop_constraint('ck_agent_ordre_etape', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_etape', 'agent_ordre', _ETAPES_AVANT + ")")
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES_AVANT + ")")
