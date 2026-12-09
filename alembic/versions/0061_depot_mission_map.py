"""Lot « Le partage de Mission Map, côté serveur » (rr-v1.2.0+17) : deux `kind` neufs au dépôt par occurrence.

La table `depot` (migration 0059) ne change pas de forme : seul son CHECK `ck_depot_kind` s'élargit, de
`kind IN ('travail')` à `kind IN ('travail', 'paquet', 'calque')`. Un `paquet` est un paquet de vol de Mission
Plan, un `calque` un jeu de calques dessinés, que les inscrits d'une occurrence partagent pour Mission Map ; un
pilote peut en déposer plusieurs (l'index unique partiel `ux_depot_travail_pilote` ne vise que `kind = 'travail'`
et reste tel quel). Le modèle suit : `alembic check` reste propre.

Additive. Réversible : la descente efface d'abord les lignes `paquet` et `calque` (leurs fichiers deviennent
orphelins sur le volume `depots` : la purge quotidienne les efface), puis remet l'ancien CHECK.

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0061'
down_revision: Union[str, None] = '0060'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint('ck_depot_kind', 'depot', type_='check')
    op.create_check_constraint('ck_depot_kind', 'depot', "kind IN ('travail', 'paquet', 'calque')")


def downgrade() -> None:
    op.execute("DELETE FROM depot WHERE kind IN ('paquet', 'calque')")
    op.drop_constraint('ck_depot_kind', 'depot', type_='check')
    op.create_check_constraint('ck_depot_kind', 'depot', "kind IN ('travail')")
