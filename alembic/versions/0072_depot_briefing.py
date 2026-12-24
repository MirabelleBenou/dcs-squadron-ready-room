"""Lot « Le briefing PDF d'un évènement » : un `kind` de plus au dépôt par occurrence.

`depot` ne change pas de forme : son CHECK `ck_depot_kind` admet `briefing` en plus de `travail`, `paquet` et
`calque`, et l'index unique partiel `ux_depot_briefing_pilote` (`event_id`, `occ_date`, `profile_id`,
`kind = 'briefing'`) tient la règle « un briefing par pilote et par occurrence ». `ux_depot_travail_pilote` reste
tel quel. Le modèle les déclare : `alembic check` reste propre.

Additive. Réversible : la descente efface d'abord les lignes `briefing` (leurs fichiers deviennent orphelins sur
le volume `depots` : la purge quotidienne les efface), retire l'index, puis remet l'ancien CHECK. Elle emporte
aussi les lignes `depot_message` des briefings : les PDF déjà postés restent sur Discord et s'effacent à la main.

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-24
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# revision identifiers, used by Alembic.
revision: str = '0072'
down_revision: Union[str, None] = '0071'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint('ck_depot_kind', 'depot', type_='check')
    op.create_check_constraint('ck_depot_kind', 'depot', "kind IN ('travail', 'paquet', 'calque', 'briefing')")
    op.create_index(
        'ux_depot_briefing_pilote', 'depot', ['event_id', 'occ_date', 'profile_id'],
        unique=True, postgresql_where=sa.text("kind = 'briefing'"),
    )


def downgrade() -> None:
    op.execute("DELETE FROM depot WHERE kind = 'briefing'")
    op.drop_index('ux_depot_briefing_pilote', table_name='depot', postgresql_where=sa.text("kind = 'briefing'"))
    op.drop_constraint('ck_depot_kind', 'depot', type_='check')
    op.create_check_constraint('ck_depot_kind', 'depot', "kind IN ('travail', 'paquet', 'calque')")
