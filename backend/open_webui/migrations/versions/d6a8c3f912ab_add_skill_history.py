"""add skill_history table and multi-file skill columns

Revision ID: d6a8c3f912ab
Revises: 3c9b0ca343fd

Ported from upstream open-webui ("Add immutable multi-file skill snapshots,
preserving existing instruction bytes"). The upstream down_revision pointed to
b8e4f0a3c752, which is not present on the common branch; this change only
touches the skill tables, so it is rebased onto the common branch head
3c9b0ca343fd. The revision id and the schema are kept identical to upstream.

Every existing skill becomes a one-file package (its content as SKILL.md) and
gets an initial history entry, so nothing changes for skills created before
this migration.
"""

import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d6a8c3f912ab"
down_revision: Union[str, None] = "3c9b0ca343fd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("skill", sa.Column("version_id", sa.Text(), nullable=True))
    op.add_column("skill", sa.Column("data", sa.JSON(), nullable=True))

    history = op.create_table(
        "skill_history",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("skill_id", sa.Text(), nullable=False),
        sa.Column("parent_id", sa.Text(), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("commit_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_skill_history_skill_id", "skill_history", ["skill_id"])

    connection = op.get_bind()
    skill = sa.Table("skill", sa.MetaData(), autoload_with=connection)
    for row in connection.execute(sa.select(skill)).mappings().all():
        version_id = str(uuid.uuid4())
        content = row["content"] or ""
        data = {"files": [{"path": "SKILL.md", "content": content}]}
        connection.execute(
            history.insert().values(
                id=version_id,
                skill_id=row["id"],
                parent_id=None,
                user_id=row["user_id"] or "",
                commit_message=None,
                created_at=row["updated_at"] or 0,
                snapshot={
                    "name": row["name"],
                    "description": row["description"],
                    "meta": row["meta"] or {},
                    "content": content,
                    "data": data,
                },
            )
        )
        connection.execute(
            skill.update()
            .where(skill.c.id == row["id"])
            .values(version_id=version_id, data=data)
        )


def downgrade() -> None:
    op.drop_index("ix_skill_history_skill_id", table_name="skill_history")
    op.drop_table("skill_history")
    with op.batch_alter_table("skill") as batch:
        batch.drop_column("version_id")
        batch.drop_column("data")
