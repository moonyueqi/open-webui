import logging
import time
from typing import Optional

from sqlalchemy.orm import Session, deferred
from open_webui.internal.db import Base, get_db, get_db_context
from open_webui.models.users import Users, UserResponse
from open_webui.models.groups import Groups
from open_webui.models.access_grants import AccessGrantModel, AccessGrants
from open_webui.models.skill_history import SkillHistories, SkillHistory
from open_webui.utils.skill_files import (
    ROOT_FILE,
    SkillFile,
    SkillFileOperation,
    apply_operations,
    root_content,
    validate_files,
)

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, BigInteger, Boolean, Column, String, Text, func, update

log = logging.getLogger(__name__)

####################
# Skills DB Schema
####################


class Skill(Base):
    __tablename__ = "skill"

    id = Column(String, primary_key=True, unique=True)
    user_id = Column(String)
    name = Column(Text, unique=True)
    description = Column(Text, nullable=True)
    # Text of SKILL.md, kept in its own column so lists and the chat pipeline
    # never have to load the whole package.
    content = Column(Text)
    # {"files": [{path, content[, encoding]}]}, SKILL.md included. Deferred: a
    # package can be tens of MiB and only the file endpoints need it.
    data = deferred(Column(JSON, nullable=True))
    # The skill_history row this state was saved as; also the token for
    # optimistic concurrency when saving.
    version_id = Column(Text, nullable=True)
    meta = Column(JSON)
    is_active = Column(Boolean, default=True)
    category_id = Column(Text, nullable=True)

    updated_at = Column(BigInteger)
    created_at = Column(BigInteger)


class SkillMeta(BaseModel):
    tags: Optional[list[str]] = []


class SkillModel(BaseModel):
    id: str
    user_id: str
    name: str
    description: Optional[str] = None
    content: str
    version_id: Optional[str] = None
    meta: SkillMeta
    is_active: bool = True
    category_id: Optional[str] = None
    access_grants: list[AccessGrantModel] = Field(default_factory=list)

    updated_at: int  # timestamp in epoch
    created_at: int  # timestamp in epoch

    model_config = ConfigDict(from_attributes=True)


####################
# Forms
####################


class SkillUserModel(SkillModel):
    user: Optional[UserResponse] = None


class SkillResponse(BaseModel):
    id: str
    user_id: str
    name: str
    description: Optional[str] = None
    version_id: Optional[str] = None
    meta: SkillMeta
    is_active: bool = True
    category_id: Optional[str] = None
    access_grants: list[AccessGrantModel] = Field(default_factory=list)
    updated_at: int  # timestamp in epoch
    created_at: int  # timestamp in epoch


class SkillUserResponse(SkillResponse):
    user: Optional[UserResponse] = None

    model_config = ConfigDict(extra="allow")


class SkillAccessResponse(SkillUserResponse):
    write_access: Optional[bool] = False


class SkillData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[SkillFile]


class SkillForm(BaseModel):
    """Create/update payload.

    The files of a skill can be given in one of three ways: ``content`` alone
    (just SKILL.md, the pre-multi-file shape), a complete ``files`` / ``data``
    list, or, on update, ``operations`` applied to the stored files. Any update
    that touches files must carry ``expected_version_id``.
    """

    id: str
    name: str
    description: Optional[str] = None
    content: Optional[str] = None
    files: Optional[list[SkillFile]] = None
    data: Optional[SkillData] = None
    operations: Optional[list[SkillFileOperation]] = None
    expected_version_id: Optional[str] = None
    commit_message: Optional[str] = None
    meta: SkillMeta = SkillMeta()
    is_active: bool = True
    category_id: Optional[str] = None
    access_grants: Optional[list[dict]] = None


class SkillListResponse(BaseModel):
    items: list[SkillUserResponse] = []
    total: int = 0


class SkillAccessListResponse(BaseModel):
    items: list[SkillAccessResponse] = []
    total: int = 0


class SkillVersionConflict(Exception):
    """The skill was saved by someone else since the caller last read it."""

    def __init__(self, current_version_id: Optional[str] = None):
        super().__init__("技能已被更新，请重新加载后再保存")
        self.current_version_id = current_version_id


class SkillVersionNotFound(Exception):
    def __init__(self):
        super().__init__("未找到该技能版本")


def _skill_files(skill: Skill) -> list[dict]:
    """Files of a skill row.

    A row written by code that predates multi-file skills (another instance
    still on the old version during an upgrade) has no ``data``; it is one
    SKILL.md.
    """
    data = skill.data
    if data and data.get("files"):
        return data["files"]
    return [{"path": ROOT_FILE, "content": skill.content or ""}]


def _skill_snapshot(skill: Skill) -> dict:
    return {
        "name": skill.name,
        "description": skill.description,
        "content": skill.content,
        "data": {"files": _skill_files(skill)},
        "meta": SkillMeta.model_validate(skill.meta or {}).model_dump(),
    }


class SkillsTable:
    def _get_access_grants(
        self, skill_id: str, db: Optional[Session] = None
    ) -> list[AccessGrantModel]:
        return AccessGrants.get_grants_by_resource("skill", skill_id, db=db)

    def _to_skill_model(
        self,
        skill: Skill,
        access_grants: Optional[list[AccessGrantModel]] = None,
        db: Optional[Session] = None,
    ) -> SkillModel:
        skill_data = SkillModel.model_validate(skill).model_dump(
            exclude={"access_grants"}
        )
        skill_data["access_grants"] = (
            access_grants
            if access_grants is not None
            else self._get_access_grants(skill_data["id"], db=db)
        )
        return SkillModel.model_validate(skill_data)

    def insert_new_skill(
        self,
        user_id: str,
        form_data: SkillForm,
        db: Optional[Session] = None,
    ) -> Optional[SkillModel]:
        """Create a skill and its first version. Raises ValueError for invalid files."""
        if form_data.data is not None and form_data.files is not None:
            raise ValueError("data 与 files 只能提供其中一个")
        if form_data.data is not None:
            files = [f.model_dump(exclude_none=True) for f in form_data.data.files]
        elif form_data.files is not None:
            files = [f.model_dump(exclude_none=True) for f in form_data.files]
        else:
            files = [{"path": ROOT_FILE, "content": form_data.content or ""}]
        files = validate_files(files)

        snapshot = {
            "name": form_data.name,
            "description": form_data.description,
            "content": root_content(files),
            "data": {"files": files},
            "meta": form_data.meta.model_dump(),
        }
        entry = SkillHistories.new_entry(
            form_data.id, snapshot, user_id, commit_message=form_data.commit_message
        )

        with get_db_context(db) as db:
            try:
                now = int(time.time())
                result = Skill(
                    id=form_data.id,
                    user_id=user_id,
                    name=snapshot["name"],
                    description=snapshot["description"],
                    content=snapshot["content"],
                    data=snapshot["data"],
                    meta=snapshot["meta"],
                    is_active=form_data.is_active,
                    category_id=form_data.category_id,
                    version_id=entry.id,
                    updated_at=now,
                    created_at=now,
                )
                db.add_all([result, entry])
                db.commit()
                db.refresh(result)
                AccessGrants.set_access_grants(
                    "skill", result.id, form_data.access_grants, db=db
                )
                return self._to_skill_model(result, db=db)
            except Exception as e:
                log.exception(f"Error creating a new skill: {e}")
                db.rollback()
                return None

    def get_skill_by_id(
        self, id: str, db: Optional[Session] = None
    ) -> Optional[SkillModel]:
        try:
            with get_db_context(db) as db:
                skill = db.get(Skill, id)
                return self._to_skill_model(skill, db=db) if skill else None
        except Exception:
            return None

    def get_skill_by_name(
        self, name: str, db: Optional[Session] = None
    ) -> Optional[SkillModel]:
        try:
            with get_db_context(db) as db:
                skill = db.query(Skill).filter_by(name=name).first()
                return self._to_skill_model(skill, db=db) if skill else None
        except Exception:
            return None

    def get_skills(
        self, ids: Optional[list[str]] = None, db: Optional[Session] = None
    ) -> list[SkillUserModel]:
        """Every skill, or only those in ``ids`` when given."""
        with get_db_context(db) as db:
            query = db.query(Skill)
            if ids is not None:
                query = query.filter(Skill.id.in_(ids))
            all_skills = query.order_by(Skill.updated_at.desc()).all()

            user_ids = list(set(skill.user_id for skill in all_skills))
            skill_ids = [skill.id for skill in all_skills]

            users = Users.get_users_by_user_ids(user_ids, db=db) if user_ids else []
            users_dict = {user.id: user for user in users}
            grants_map = AccessGrants.get_grants_by_resources("skill", skill_ids, db=db)

            skills = []
            for skill in all_skills:
                user = users_dict.get(skill.user_id)
                skills.append(
                    SkillUserModel.model_validate(
                        {
                            **self._to_skill_model(
                                skill,
                                access_grants=grants_map.get(skill.id, []),
                                db=db,
                            ).model_dump(),
                            "user": user.model_dump() if user else None,
                        }
                    )
                )
            return skills

    def get_skills_by_user_id(
        self,
        user_id: str,
        permission: str = "write",
        ids: Optional[list[str]] = None,
        db: Optional[Session] = None,
    ) -> list[SkillUserModel]:
        """Skills the user may use with ``permission``. Pass ``ids`` to check
        just those: a chat turn needs a handful of skills, not every skill on
        the instance loaded in full and access-checked one by one."""
        skills = self.get_skills(ids=ids, db=db)
        user_group_ids = {
            group.id for group in Groups.get_groups_by_member_id(user_id, db=db)
        }

        return [
            skill
            for skill in skills
            if skill.user_id == user_id
            or AccessGrants.has_access(
                user_id=user_id,
                resource_type="skill",
                resource_id=skill.id,
                permission=permission,
                user_group_ids=user_group_ids,
                db=db,
            )
        ]

    def search_skills(
        self,
        user_id: str,
        filter: dict = {},
        skip: int = 0,
        limit: int = 30,
        db: Optional[Session] = None,
    ) -> SkillListResponse:
        try:
            with get_db_context(db) as db:
                from open_webui.models.users import User, UserModel

                # Join with User table for user filtering
                query = db.query(Skill, User).outerjoin(User, User.id == Skill.user_id)

                if filter:
                    query_key = filter.get("query")
                    if query_key:
                        query = query.filter(
                            Skill.name.ilike(f"%{query_key}%")
                        )

                    category_id = filter.get("category_id")
                    if category_id:
                        query = query.filter(Skill.category_id == category_id)

                    view_option = filter.get("view_option")
                    if view_option == "created":
                        query = query.filter(Skill.user_id == user_id)
                    elif view_option == "shared":
                        query = query.filter(Skill.user_id != user_id)

                    # When scoping by category, skip per-skill access filtering
                    # because access is fully inherited from the category and
                    # the caller is expected to verify category access upstream.
                    if not filter.get("skip_access_filter"):
                        query = AccessGrants.has_permission_filter(
                            db=db,
                            query=query,
                            DocumentModel=Skill,
                            filter=filter,
                            resource_type="skill",
                            permission="read",
                        )

                query = query.order_by(Skill.updated_at.desc())

                # Count BEFORE pagination
                total = query.count()

                if skip:
                    query = query.offset(skip)
                if limit:
                    query = query.limit(limit)

                items = query.all()

                skill_ids = [skill.id for skill, _ in items]
                grants_map = AccessGrants.get_grants_by_resources(
                    "skill", skill_ids, db=db
                )

                skills = []
                for skill, user in items:
                    skills.append(
                        SkillUserResponse(
                            **self._to_skill_model(
                                skill,
                                access_grants=grants_map.get(skill.id, []),
                                db=db,
                            ).model_dump(),
                            user=(
                                UserResponse(
                                    **UserModel.model_validate(user).model_dump()
                                )
                                if user
                                else None
                            ),
                        )
                    )

                return SkillListResponse(items=skills, total=total)
        except Exception as e:
            log.exception(f"Error searching skills: {e}")
            return SkillListResponse(items=[], total=0)

    def get_skill_snapshot(
        self,
        id: str,
        version_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> Optional[dict]:
        """``{name, description, content, data: {files}, meta}`` of one version.

        Without ``version_id`` (or with the current one) this is the live skill.
        Returns None when the skill or the version does not exist.
        """
        with get_db_context(db) as db:
            skill = db.get(Skill, id)
            if not skill:
                return None
            if not version_id or version_id == skill.version_id:
                return _skill_snapshot(skill)

            entry = (
                db.query(SkillHistory).filter_by(id=version_id, skill_id=id).first()
            )
            return entry.snapshot if entry else None

    def get_skill_files(
        self, id: str, db: Optional[Session] = None
    ) -> Optional[list[dict]]:
        """The current files of a skill, or None when it does not exist."""
        with get_db_context(db) as db:
            skill = db.get(Skill, id)
            return _skill_files(skill) if skill else None

    def update_skill_by_id(
        self,
        id: str,
        updated: dict,
        db: Optional[Session] = None,
        user_id: Optional[str] = None,
    ) -> Optional[SkillModel]:
        """Update a skill; a change to its name, description, meta or files is
        saved as a new version.

        ``updated`` holds SkillForm fields; absent keys are left as they are.
        Raises ValueError for invalid input and SkillVersionConflict when
        ``expected_version_id`` is stale. Returns None when the skill is gone.
        """
        access_grants = updated.pop("access_grants", None)

        with get_db_context(db) as db:
            try:
                skill = db.get(Skill, id, populate_existing=True)
                if not skill:
                    return None

                current_version_id = skill.version_id
                expected = updated.get("expected_version_id")
                if expected is not None and expected != current_version_id:
                    raise SkillVersionConflict(current_version_id)

                file_keys = [
                    key
                    for key in ("files", "data", "operations")
                    if updated.get(key) is not None
                ]
                if len(file_keys) > 1:
                    raise ValueError("data、files、operations 只能提供其中一个")
                # A row without a version (see _skill_files) has nothing to expect.
                if file_keys and expected is None and current_version_id is not None:
                    raise ValueError("更新技能文件时必须提供 expected_version_id")

                old = _skill_snapshot(skill)
                old_files = old["data"]["files"]

                if updated.get("data") is not None:
                    files = updated["data"]["files"]
                elif updated.get("files") is not None:
                    files = updated["files"]
                else:
                    files = old_files
                if updated.get("operations") is not None:
                    files = apply_operations(files, updated["operations"])
                if updated.get("content") is not None:
                    files = [f for f in files if f["path"] != ROOT_FILE] + [
                        {"path": ROOT_FILE, "content": updated["content"]}
                    ]
                files = validate_files(files, old_files)

                snapshot = {
                    key: updated.get(key, old[key])
                    for key in ("name", "description", "meta")
                }
                snapshot["meta"] = SkillMeta.model_validate(
                    snapshot["meta"] or {}
                ).model_dump()
                snapshot["data"] = {"files": files}
                snapshot["content"] = root_content(files)

                values = {"updated_at": int(time.time())}
                if updated.get("is_active") is not None:
                    values["is_active"] = updated["is_active"]
                if updated.get("category_id"):
                    values["category_id"] = updated["category_id"]

                if snapshot != old:
                    entry = SkillHistories.new_entry(
                        id,
                        snapshot,
                        user_id or skill.user_id,
                        current_version_id,
                        updated.get("commit_message"),
                    )
                    # History is listed by whole-second save time, so keep
                    # saves made within the same second in order.
                    latest = (
                        db.query(func.max(SkillHistory.created_at))
                        .filter_by(skill_id=id)
                        .scalar()
                    )
                    if latest is not None:
                        entry.created_at = max(entry.created_at, latest + 1)
                    db.add(entry)
                    values.update(snapshot, version_id=entry.id)

                # Guarded by the version read above: a concurrent save makes
                # this match no row instead of silently overwriting it.
                matched = (
                    db.query(Skill)
                    .filter(Skill.id == id, Skill.version_id == current_version_id)
                    .update(values, synchronize_session=False)
                )
                if matched != 1:
                    raise SkillVersionConflict()

                db.commit()
                # The bulk update bypassed the identity map; drop what is loaded
                # (the deferred file list too) before reading the row back.
                db.expire(skill)
                db.refresh(skill)
                if access_grants is not None:
                    AccessGrants.set_access_grants("skill", id, access_grants, db=db)
                return self._to_skill_model(skill, db=db)
            except Exception:
                db.rollback()
                raise

    def update_skill_version(
        self,
        id: str,
        version_id: str,
        expected_version_id: str,
        db: Optional[Session] = None,
    ) -> Optional[SkillModel]:
        """Make an existing version the current one, without creating a new version.

        Raises SkillVersionConflict / SkillVersionNotFound. Returns None when
        the skill is gone.
        """
        with get_db_context(db) as db:
            try:
                # Take the write lock before reading the target version, so it
                # cannot be deleted while it is being promoted.
                db.execute(
                    update(Skill)
                    .where(Skill.id == id)
                    .values(version_id=Skill.version_id)
                )
                skill = db.get(Skill, id, populate_existing=True)
                if not skill:
                    db.rollback()
                    return None
                if expected_version_id != skill.version_id:
                    raise SkillVersionConflict(skill.version_id)

                entry = (
                    db.query(SkillHistory).filter_by(id=version_id, skill_id=id).first()
                )
                if not entry:
                    raise SkillVersionNotFound()

                snapshot = entry.snapshot
                db.query(Skill).filter(Skill.id == id).update(
                    {
                        **{
                            key: snapshot.get(key)
                            for key in ("name", "description", "content", "data", "meta")
                        },
                        "version_id": version_id,
                        "updated_at": int(time.time()),
                    },
                    synchronize_session=False,
                )
                db.commit()
                db.expire(skill)
                db.refresh(skill)
                return self._to_skill_model(skill, db=db)
            except Exception:
                db.rollback()
                raise

    def toggle_skill_by_id(
        self, id: str, db: Optional[Session] = None
    ) -> Optional[SkillModel]:
        with get_db_context(db) as db:
            try:
                skill = db.query(Skill).filter_by(id=id).first()
                if not skill:
                    return None

                skill.is_active = not skill.is_active
                skill.updated_at = int(time.time())
                db.commit()
                db.refresh(skill)

                return self._to_skill_model(skill, db=db)
            except Exception:
                return None

    def delete_skill_by_id(self, id: str, db: Optional[Session] = None) -> bool:
        try:
            with get_db_context(db) as db:
                AccessGrants.revoke_all_access("skill", id, db=db)
                SkillHistories.delete_history_by_skill_ids([id], db)
                db.query(Skill).filter_by(id=id).delete()
                db.commit()

                return True
        except Exception:
            return False


Skills = SkillsTable()
