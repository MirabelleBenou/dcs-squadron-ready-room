"""Lot « Piloter les missions : le socle » : les ordres de mission et la liste des missions.

`agent_ordre` : la contrainte `ck_agent_ordre_type` admet les six ordres de mission (`mission-charger`,
`mission-relancer`, `mission-pause`, `mission-reprendre`, `mission-arreter`, `mission-annuler`). `ck_agent_ordre_etat` ne
bouge pas : « en cours » n'est pas un état, c'est une étape d'un ordre `remis`. La table gagne, toutes nulles admises :
`instance` et `instance_nom` (l'instance visée), `mission` (l'identifiant à charger) et `mission_nom`, `attendue` et
`attendue_depuis` (la mission vue à la pose), `preavis_s` (0, 60 ou 300, contrainte `ck_agent_ordre_preavis_s`) et
`preavis_texte`, `annule` (l'identifiant de l'ordre visé), `etape` (`preavis` ou `chargement`, contrainte
`ck_agent_ordre_etape`). Les ordres existants les ont à nul.

`agent_missions` : la liste des missions d'une instance, telle que l'agent l'envoie (`POST /api/agent/missions`), une
ligne par jeton et par instance (clé primaire `jeton_id`, `instance` ; `jeton_id` clé étrangère `agent_jeton.id`,
`ON DELETE CASCADE`). La table naît vide.

Le modèle les déclare : `alembic check` reste propre.

Réversible : la descente efface d'abord les ordres des six types, que l'ancienne contrainte refuse, puis retire la table
et les colonnes.

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '0071'
down_revision: Union[str, None] = '0070'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_TYPES_MISSION = (
    "'mission-charger', 'mission-relancer', 'mission-pause', 'mission-reprendre', 'mission-arreter', 'mission-annuler'"
)
_TYPES = "type IN ('rrlog', 'agent-maj', 'agent-version', 'diagnostic', " + _TYPES_MISSION + ")"
_TYPES_AVANT = "type IN ('rrlog', 'agent-maj', 'agent-version', 'diagnostic')"

_COLONNES = (
    ('instance', sa.String(length=64)),
    ('instance_nom', sa.String(length=100)),
    ('mission', sa.String(length=64)),
    ('mission_nom', sa.String(length=100)),
    ('attendue', sa.String(length=100)),
    ('attendue_depuis', sa.DateTime(timezone=True)),
    ('preavis_s', sa.Integer()),
    ('preavis_texte', sa.String(length=200)),
    ('annule', sa.String(length=64)),
    ('etape', sa.String(length=16)),
)


def upgrade() -> None:
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES)
    for nom, type_ in _COLONNES:
        op.add_column('agent_ordre', sa.Column(nom, type_, nullable=True))
    op.create_check_constraint('ck_agent_ordre_preavis_s', 'agent_ordre', "preavis_s IN (0, 60, 300)")
    op.create_check_constraint('ck_agent_ordre_etape', 'agent_ordre', "etape IN ('preavis', 'chargement')")
    op.create_table(
        'agent_missions',
        sa.Column('jeton_id', sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column('instance', sa.String(length=64), nullable=False),
        sa.Column('recu_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('change_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('en_cours', sa.String(length=64), nullable=True),
        sa.Column('tronquee', sa.Boolean(), nullable=False),
        sa.Column('missions', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(['jeton_id'], ['agent_jeton.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('jeton_id', 'instance'),
    )


def downgrade() -> None:
    op.execute("DELETE FROM agent_ordre WHERE type IN (" + _TYPES_MISSION + ")")
    op.drop_table('agent_missions')
    op.drop_constraint('ck_agent_ordre_etape', 'agent_ordre', type_='check')
    op.drop_constraint('ck_agent_ordre_preavis_s', 'agent_ordre', type_='check')
    for nom, _ in reversed(_COLONNES):
        op.drop_column('agent_ordre', nom)
    op.drop_constraint('ck_agent_ordre_type', 'agent_ordre', type_='check')
    op.create_check_constraint('ck_agent_ordre_type', 'agent_ordre', _TYPES_AVANT)
