"""Immutable snapshots of a skill, one row per saved version.

Ported from upstream open-webui (``models/skill_history.py``), on the sync
session used by the rest of the common branch.
"""

import time
import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import JSON, BigInteger, Column, Text, update
from sqlalchemy.orm import Session

from open_webui.internal.db import Base, get_db_context

HISTORY_PAGE_SIZE = 20


class SkillHistory(Base):
    __tablename__ = "skill_history"

    id = Column(Text, primary_key=True)
    skill_id = Column(Text, nullable=False, index=True)
    parent_id = Column(Text, nullable=True)
    # {name, description, meta, content, data: {files}} as it was at this version.
    snapshot = Column(JSON, nullable=False)
    user_id = Column(Text, nullable=False)
    commit_message = Column(Text, nullable=True)
    created_at = Column(BigInteger, nullable=False)


class SkillHistoryModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    skill_id: str
    parent_id: Optional[str] = None
    snapshot: dict
    user_id: str
    commit_message: Optional[str] = None
    created_at: int


class SkillHistoryResponse(BaseModel):
    id: str
    skill_id: str
    parent_id: Optional[str] = None
    user_id: str
    commit_message: Optional[str] = None
    created_at: int
    user: Optional[dict] = None


class SkillHistoryTable:
    def new_entry(
        self,
        skill_id: str,
        snapshot: dict,
        user_id: str,
        parent_id: Optional[str] = None,
        commit_message: Optional[str] = None,
    ) -> SkillHistory:
        """An unsaved entry; the caller adds it in the same transaction as the skill."""
        return SkillHistory(
            id=str(uuid.uuid4()),
            skill_id=skill_id,
            snapshot=snapshot,
            user_id=user_id,
            parent_id=parent_id,
            commit_message=commit_message or None,
            created_at=int(time.time()),
        )

    def get_history_by_id(
        self, skill_id: str, history_id: str, db: Optional[Session] = None
    ) -> Optional[SkillHistoryModel]:
        with get_db_context(db) as db:
            entry = (
                db.query(SkillHistory)
                .filter_by(id=history_id, skill_id=skill_id)
                .first()
            )
            return SkillHistoryModel.model_validate(entry) if entry else None

    def get_history_by_skill_id(
        self, skill_id: str, page: int = 1, db: Optional[Session] = None
    ) -> list[SkillHistoryResponse]:
        from open_webui.models.users import User

        with get_db_context(db) as db:
            # Snapshots hold every file of the version, so they are left out here.
            rows = (
                db.query(
                    SkillHistory.id,
                    SkillHistory.skill_id,
                    SkillHistory.parent_id,
                    SkillHistory.user_id,
                    SkillHistory.commit_message,
                    SkillHistory.created_at,
                    User.name.label("author_name"),
                )
                .outerjoin(User, User.id == SkillHistory.user_id)
                .filter(SkillHistory.skill_id == skill_id)
                .order_by(SkillHistory.created_at.desc(), SkillHistory.id.desc())
                .offset((max(1, page) - 1) * HISTORY_PAGE_SIZE)
                .limit(HISTORY_PAGE_SIZE)
                .all()
            )
            return [
                SkillHistoryResponse(
                    id=row.id,
                    skill_id=row.skill_id,
                    parent_id=row.parent_id,
                    user_id=row.user_id,
                    commit_message=row.commit_message,
                    created_at=row.created_at,
                    user={"name": row.author_name} if row.author_name else None,
                )
                for row in rows
            ]

    def delete_history_entry(
        self, skill_id: str, history_id: str, db: Optional[Session] = None
    ) -> bool:
        """Delete one version; its children are relinked to its parent.

        Raises ValueError for the version the skill currently points at.
        """
        from open_webui.models.skills import Skill

        with get_db_context(db) as db:
            try:
                # Take the write lock first, so the current version cannot be
                # switched to this entry between the check and the delete.
                db.execute(
                    update(Skill)
                    .where(Skill.id == skill_id)
                    .values(version_id=Skill.version_id)
                )
                skill = db.get(Skill, skill_id, populate_existing=True)
                if not skill:
                    db.rollback()
                    return False
                if skill.version_id == history_id:
                    raise ValueError("不能删除当前正在使用的版本")

                entry = (
                    db.query(SkillHistory)
                    .filter_by(id=history_id, skill_id=skill_id)
                    .first()
                )
                if not entry:
                    db.rollback()
                    return False

                db.query(SkillHistory).filter_by(
                    skill_id=skill_id, parent_id=history_id
                ).update({"parent_id": entry.parent_id}, synchronize_session=False)
                db.delete(entry)
                db.commit()
                return True
            except Exception:
                db.rollback()
                raise

    def delete_history_by_skill_ids(self, skill_ids: list[str], db: Session) -> None:
        """Drop all versions of the given skills; the caller commits."""
        if skill_ids:
            db.query(SkillHistory).filter(SkillHistory.skill_id.in_(skill_ids)).delete(
                synchronize_session=False
            )


SkillHistories = SkillHistoryTable()
