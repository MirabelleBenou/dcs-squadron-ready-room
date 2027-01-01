"""Lot « Préparer dans Mission Generator » : un `kind` de plus au dépôt par occurrence.

`depot` ne change pas de forme : son CHECK `ck_depot_kind` admet `mission` en plus de `travail`, `paquet`, `calque` et
`briefing`, et l'index unique partiel `ux_depot_mission_pilote` (`event_id`, `occ_date`, `profile_id`,
`kind = 'mission'`) tient la règle « une mission par responsable et par occurrence ». Les index existants restent
tels quels. Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente efface d'abord les lignes `mission` (leurs fichiers `.miz` deviennent orphelins sur
le volume `depots` : la purge d'une version antérieure ne les reconnaît pas, ils s'effacent à la main), retire
l'index, puis remet l'ancien CHECK.

Revision ID: 0077
Revises: 0076
Create Date: 2027-01-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0077'
down_revision: Union[str, None] = '0076'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint('ck_depot_kind', 'depot', type_='check')
    op.create_check_constraint('ck_depot_kind', 'depot', "kind IN ('travail', 'paquet', 'calque', 'briefing', 'mission')")
    op.create_index(
        'ux_depot_mission_pilote', 'depot', ['event_id', 'occ_date', 'profile_id'],
        unique=True, postgresql_where=sa.text("kind = 'mission'"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM depot WHERE kind = 'mission'")
    op.drop_index('ux_depot_mission_pilote', table_name='depot', postgresql_where=sa.text("kind = 'mission'"))
    op.drop_constraint('ck_depot_kind', 'depot', type_='check')
    op.create_check_constraint('ck_depot_kind', 'depot', "kind IN ('travail', 'paquet', 'calque', 'briefing')")
