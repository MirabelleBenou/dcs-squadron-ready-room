"""Lot « Plusieurs serveurs DCS » (rr-agents-plusieurs-jetons) : le modèle -- chaque serveur DCS a son agent, son jeton, sa
version désignée et sa file d'ordres.

`agent_serveur` : un serveur DCS (`nom`, `cree_le`, `cree_par`, `retire_le`, `fournit_calque`). Deux index uniques partiels :
`uq_agent_serveur_nom` (le nom, sans casse, parmi les serveurs non retirés) et `uq_agent_serveur_calque` (un seul serveur
fournit le calque Battleground).

`agent_jeton` : `serveur_id` (non nul, `agent_serveur.id`), `pilotage_serveur` (nul admis), et `uq_agent_jeton_actif` : un
seul jeton actif par serveur. `agent_ordre` : `serveur_id` (non nul). `agent_version_designee` : `id` devient l'identifiant du
serveur (la contrainte `id = 1` part, une clé étrangère vient). `agent_calque` ne bouge pas.

Reprise des données : s'il existe un jeton (même révoqué), un ordre ou une version désignée, un serveur « Serveur DCS » est
créé avec `id = 1` (la séquence avance : le suivant prend 2), il fournit le calque, tous les jetons et tous les ordres lui
reviennent ; de plusieurs jetons actifs, seul le plus récent le reste. Sinon, aucun serveur. Aucune ligne ne s'efface.

Le modèle les déclare : `alembic check` reste propre.

Réversible : la descente rend le schéma de 0068. À plusieurs serveurs, elle garde les jetons ; seul le plus récent reste
actif, seule la désignation du plus petit serveur reste, ramenée à `id = 1`.

Revision ID: 0069
Revises: 0068
Create Date: 2026-12-23
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0069'
down_revision: Union[str, None] = '0068'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# De plusieurs jetons actifs, seul le plus récent le reste (à la montée comme à la descente).
_UN_SEUL_JETON_ACTIF = """
    UPDATE agent_jeton SET revoque_le = now()
    WHERE revoque_le IS NULL
      AND id <> (SELECT id FROM agent_jeton WHERE revoque_le IS NULL ORDER BY emis_le DESC, id DESC LIMIT 1)
"""


def upgrade() -> None:
    op.create_table(
        'agent_serveur',
        sa.Column('id', sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column('nom', sa.String(length=40), nullable=False),
        sa.Column('cree_le', sa.DateTime(timezone=True), nullable=False),
        sa.Column('cree_par', sa.Text(), nullable=True),
        sa.Column('retire_le', sa.DateTime(timezone=True), nullable=True),
        sa.Column('fournit_calque', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'uq_agent_serveur_nom', 'agent_serveur', [sa.text('lower(nom)')], unique=True,
        postgresql_where=sa.text('retire_le IS NULL'),
    )
    op.create_index(
        'uq_agent_serveur_calque', 'agent_serveur', ['fournit_calque'], unique=True,
        postgresql_where=sa.text('fournit_calque'),
    )
    op.add_column('agent_jeton', sa.Column('serveur_id', sa.BigInteger(), nullable=True))
    op.add_column('agent_jeton', sa.Column('pilotage_serveur', sa.Boolean(), nullable=True))
    op.add_column('agent_ordre', sa.Column('serveur_id', sa.BigInteger(), nullable=True))

    # La reprise : le serveur d'aujourd'hui, s'il a laissé une trace.
    op.execute("""
        INSERT INTO agent_serveur (id, nom, cree_le, fournit_calque)
        SELECT 1, 'Serveur DCS', now(), true
        WHERE EXISTS (SELECT 1 FROM agent_jeton)
           OR EXISTS (SELECT 1 FROM agent_ordre)
           OR EXISTS (SELECT 1 FROM agent_version_designee)
    """)
    op.execute("""
        SELECT setval(pg_get_serial_sequence('agent_serveur', 'id'), id) FROM agent_serveur
    """)
    op.execute("UPDATE agent_jeton SET serveur_id = 1")
    op.execute("UPDATE agent_ordre SET serveur_id = 1")
    op.execute(_UN_SEUL_JETON_ACTIF)

    op.alter_column('agent_jeton', 'serveur_id', nullable=False)
    op.alter_column('agent_ordre', 'serveur_id', nullable=False)
    op.create_foreign_key('agent_jeton_serveur_id_fkey', 'agent_jeton', 'agent_serveur', ['serveur_id'], ['id'])
    op.create_foreign_key('agent_ordre_serveur_id_fkey', 'agent_ordre', 'agent_serveur', ['serveur_id'], ['id'])
    op.create_index(
        'uq_agent_jeton_actif', 'agent_jeton', ['serveur_id'], unique=True,
        postgresql_where=sa.text('revoque_le IS NULL'),
    )
    op.drop_constraint('ck_agent_version_designee_unique', 'agent_version_designee', type_='check')
    op.create_foreign_key(
        'agent_version_designee_id_fkey', 'agent_version_designee', 'agent_serveur', ['id'], ['id'],
    )


def downgrade() -> None:
    op.drop_constraint('agent_version_designee_id_fkey', 'agent_version_designee', type_='foreignkey')
    op.execute("DELETE FROM agent_version_designee WHERE id <> (SELECT min(id) FROM agent_version_designee)")
    op.execute("UPDATE agent_version_designee SET id = 1")
    op.create_check_constraint('ck_agent_version_designee_unique', 'agent_version_designee', 'id = 1')
    op.drop_index('uq_agent_jeton_actif', table_name='agent_jeton')
    op.execute(_UN_SEUL_JETON_ACTIF)
    op.drop_constraint('agent_ordre_serveur_id_fkey', 'agent_ordre', type_='foreignkey')
    op.drop_constraint('agent_jeton_serveur_id_fkey', 'agent_jeton', type_='foreignkey')
    op.drop_column('agent_ordre', 'serveur_id')
    op.drop_column('agent_jeton', 'pilotage_serveur')
    op.drop_column('agent_jeton', 'serveur_id')
    op.drop_index('uq_agent_serveur_calque', table_name='agent_serveur')
    op.drop_index('uq_agent_serveur_nom', table_name='agent_serveur')
    op.drop_table('agent_serveur')
