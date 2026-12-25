"""Add group_member user_id index

Revision ID: 1ce6ade7d93b
Revises: d6a8c3f912ab

Ported from upstream open-webui ("perf: index group_member on (user_id,
group_id)", #27822). The upstream down_revision pointed to f0bd01a18a3d,
which is not present on the common branch; this change only adds an index to
group_member, so it is rebased onto the common branch head d6a8c3f912ab. The
revision id and the index are kept identical to upstream.

Working out which groups a user belongs to happens on nearly every request
(access checks for models, tools, knowledge, ...). The table's
(group_id, user_id) unique constraint cannot serve a lookup by user_id, so
without this index each of those lookups scans every membership.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "1ce6ade7d93b"
down_revision: Union[str, None] = "d6a8c3f912ab"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("group_member")}

    if "ix_group_member_user_id_group_id" not in existing_indexes:
        op.create_index(
            "ix_group_member_user_id_group_id", "group_member", ["user_id", "group_id"]
        )


def downgrade() -> None:
    op.drop_index("ix_group_member_user_id_group_id", table_name="group_member")
