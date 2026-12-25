import json
import logging
import time
from typing import Optional
import uuid

from sqlalchemy.orm import Session, defer
from open_webui.internal.db import Base, JSONField, get_db, get_db_context

from open_webui.models.files import (
    File,
    FileModel,
    FileMetadataResponse,
    FileModelResponse,
)
from open_webui.models.groups import Groups
from open_webui.models.users import User, UserModel, Users, UserResponse
from open_webui.models.access_grants import AccessGrantModel, AccessGrants


from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKey,
    Index,
    String,
    Text,
    JSON,
    UniqueConstraint,
    cast,
    func,
    or_,
)

log = logging.getLogger(__name__)

####################
# Knowledge DB Schema
####################


class Knowledge(Base):
    __tablename__ = "knowledge"

    id = Column(Text, unique=True, primary_key=True)
    user_id = Column(Text)

    name = Column(Text)
    description = Column(Text)

    meta = Column(JSON, nullable=True)

    created_at = Column(BigInteger)
    updated_at = Column(BigInteger)


class KnowledgeDirectory(Base):
    __tablename__ = "knowledge_directory"

    id = Column(Text, unique=True, primary_key=True)
    knowledge_id = Column(
        Text, ForeignKey("knowledge.id", ondelete="CASCADE"), nullable=False
    )
    parent_id = Column(
        Text, ForeignKey("knowledge_directory.id", ondelete="CASCADE"), nullable=True
    )
    name = Column(Text, nullable=False)
    user_id = Column(Text, nullable=False)

    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "knowledge_id",
            "parent_id",
            "name",
            name="uq_knowledge_directory_knowledge_parent_name",
        ),
        Index("ix_knowledge_directory_knowledge_id", "knowledge_id"),
        Index("ix_knowledge_directory_parent_id", "parent_id"),
    )


class KnowledgeModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    user_id: str

    name: str
    description: str

    meta: Optional[dict] = None

    access_grants: list[AccessGrantModel] = Field(default_factory=list)

    created_at: int  # timestamp in epoch
    updated_at: int  # timestamp in epoch


class KnowledgeFile(Base):
    __tablename__ = "knowledge_file"

    id = Column(Text, unique=True, primary_key=True)

    knowledge_id = Column(
        Text, ForeignKey("knowledge.id", ondelete="CASCADE"), nullable=False
    )
    file_id = Column(Text, ForeignKey("file.id", ondelete="CASCADE"), nullable=False)
    directory_id = Column(
        Text, ForeignKey("knowledge_directory.id", ondelete="SET NULL"), nullable=True
    )
    user_id = Column(Text, nullable=False)

    created_at = Column(BigInteger, nullable=False)
    updated_at = Column(BigInteger, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "knowledge_id", "file_id", name="uq_knowledge_file_knowledge_file"
        ),
        Index("ix_knowledge_file_directory_id", "directory_id"),
    )


class KnowledgeFileModel(BaseModel):
    id: str
    knowledge_id: str
    file_id: str
    directory_id: Optional[str] = None
    user_id: str

    created_at: int  # timestamp in epoch
    updated_at: int  # timestamp in epoch

    model_config = ConfigDict(from_attributes=True)


class KnowledgeDirectoryModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    knowledge_id: str
    parent_id: Optional[str] = None
    name: str
    user_id: str

    created_at: int  # timestamp in epoch
    updated_at: int  # timestamp in epoch


class KnowledgeDirectoryForm(BaseModel):
    name: str
    parent_id: Optional[str] = None


####################
# Forms
####################
class KnowledgeUserModel(KnowledgeModel):
    user: Optional[UserResponse] = None


class KnowledgeResponse(KnowledgeModel):
    files: Optional[list[FileMetadataResponse | dict]] = None


class KnowledgeUserResponse(KnowledgeUserModel):
    pass


class KnowledgeForm(BaseModel):
    name: str
    description: str
    access_grants: Optional[list[dict]] = None


class FileUserResponse(FileModelResponse):
    user: Optional[UserResponse] = None
    # Where the file sits inside its knowledge base (None / "" = root level).
    directory_id: Optional[str] = None
    directory_path: Optional[str] = None


class KnowledgeListResponse(BaseModel):
    items: list[KnowledgeUserModel]
    total: int


class KnowledgeFileListResponse(BaseModel):
    items: list[FileUserResponse]
    directories: list[KnowledgeDirectoryModel] = Field(default_factory=list)
    breadcrumbs: list[KnowledgeDirectoryModel] = Field(default_factory=list)
    total: int


def _file_listing_fields(file: File) -> dict:
    """File fields for a listing. File.data holds the full extracted text of
    the document, so listings load the row with defer(File.data) and must not
    touch that attribute here (doing so would fetch it again, row by row)."""
    return {
        "id": file.id,
        "user_id": file.user_id,
        "hash": file.hash,
        "filename": file.filename,
        "path": file.path,
        "meta": file.meta,
        "created_at": file.created_at,
        "updated_at": file.updated_at,
    }


class KnowledgeTable:
    def _get_access_grants(
        self, knowledge_id: str, db: Optional[Session] = None
    ) -> list[AccessGrantModel]:
        return AccessGrants.get_grants_by_resource("knowledge", knowledge_id, db=db)

    def _to_knowledge_model(
        self,
        knowledge: Knowledge,
        access_grants: Optional[list[AccessGrantModel]] = None,
        db: Optional[Session] = None,
    ) -> KnowledgeModel:
        knowledge_data = KnowledgeModel.model_validate(knowledge).model_dump(
            exclude={"access_grants"}
        )
        knowledge_data["access_grants"] = (
            access_grants
            if access_grants is not None
            else self._get_access_grants(knowledge_data["id"], db=db)
        )
        return KnowledgeModel.model_validate(knowledge_data)

    def insert_new_knowledge(
        self, user_id: str, form_data: KnowledgeForm, db: Optional[Session] = None
    ) -> Optional[KnowledgeModel]:
        with get_db_context(db) as db:
            knowledge = KnowledgeModel(
                **{
                    **form_data.model_dump(exclude={"access_grants"}),
                    "id": str(uuid.uuid4()),
                    "user_id": user_id,
                    "created_at": int(time.time()),
                    "updated_at": int(time.time()),
                    "access_grants": [],
                }
            )

            try:
                result = Knowledge(**knowledge.model_dump(exclude={"access_grants"}))
                db.add(result)
                db.commit()
                db.refresh(result)
                AccessGrants.set_access_grants(
                    "knowledge", result.id, form_data.access_grants, db=db
                )
                if result:
                    return self._to_knowledge_model(result, db=db)
                else:
                    return None
            except Exception:
                return None

    def get_knowledge_bases(
        self, skip: int = 0, limit: int = 30, db: Optional[Session] = None
    ) -> list[KnowledgeUserModel]:
        with get_db_context(db) as db:
            all_knowledge = (
                db.query(Knowledge).order_by(Knowledge.updated_at.desc()).all()
            )
            user_ids = list(set(knowledge.user_id for knowledge in all_knowledge))
            knowledge_ids = [knowledge.id for knowledge in all_knowledge]

            users = Users.get_users_by_user_ids(user_ids, db=db) if user_ids else []
            users_dict = {user.id: user for user in users}
            grants_map = AccessGrants.get_grants_by_resources(
                "knowledge", knowledge_ids, db=db
            )

            knowledge_bases = []
            for knowledge in all_knowledge:
                user = users_dict.get(knowledge.user_id)
                knowledge_bases.append(
                    KnowledgeUserModel.model_validate(
                        {
                            **self._to_knowledge_model(
                                knowledge,
                                access_grants=grants_map.get(knowledge.id, []),
                                db=db,
                            ).model_dump(),
                            "user": user.model_dump() if user else None,
                        }
                    )
                )
            return knowledge_bases

    def search_knowledge_bases(
        self,
        user_id: str,
        filter: dict,
        skip: int = 0,
        limit: int = 30,
        db: Optional[Session] = None,
    ) -> KnowledgeListResponse:
        try:
            with get_db_context(db) as db:
                query = db.query(Knowledge, User).outerjoin(
                    User, User.id == Knowledge.user_id
                )

                if filter:
                    query_key = filter.get("query")
                    if query_key:
                        query = query.filter(
                            Knowledge.name.ilike(f"%{query_key}%")
                        )

                    view_option = filter.get("view_option")
                    if view_option == "created":
                        query = query.filter(Knowledge.user_id == user_id)
                    elif view_option == "shared":
                        query = query.filter(Knowledge.user_id != user_id)

                    query = AccessGrants.has_permission_filter(
                        db=db,
                        query=query,
                        DocumentModel=Knowledge,
                        filter=filter,
                        resource_type="knowledge",
                        permission="read",
                    )

                query = query.order_by(Knowledge.updated_at.desc(), Knowledge.id.asc())

                total = query.count()
                if skip:
                    query = query.offset(skip)
                if limit:
                    query = query.limit(limit)

                items = query.all()

                knowledge_ids = [kb.id for kb, _ in items]
                grants_map = AccessGrants.get_grants_by_resources(
                    "knowledge", knowledge_ids, db=db
                )

                knowledge_bases = []
                for knowledge_base, user in items:
                    knowledge_bases.append(
                        KnowledgeUserModel.model_validate(
                            {
                                **self._to_knowledge_model(
                                    knowledge_base,
                                    access_grants=grants_map.get(knowledge_base.id, []),
                                    db=db,
                                ).model_dump(),
                                "user": (
                                    UserModel.model_validate(user).model_dump()
                                    if user
                                    else None
                                ),
                            }
                        )
                    )

                return KnowledgeListResponse(items=knowledge_bases, total=total)
        except Exception as e:
            print(e)
            return KnowledgeListResponse(items=[], total=0)

    def search_knowledge_files(
        self, filter: dict, skip: int = 0, limit: int = 30, db: Optional[Session] = None
    ) -> KnowledgeFileListResponse:
        """
        Scalable version: search files across all knowledge bases the user has
        READ access to, without loading all KBs or using large IN() lists.
        """
        try:
            with get_db_context(db) as db:
                # Base query: join Knowledge → KnowledgeFile → File
                # File.data (the extracted text) is left out of the listing and
                # of the count that wraps this query; the content search below
                # filters on it without fetching it.
                query = (
                    db.query(File, User, Knowledge)
                    .options(defer(File.data))
                    .join(KnowledgeFile, File.id == KnowledgeFile.file_id)
                    .join(Knowledge, KnowledgeFile.knowledge_id == Knowledge.id)
                    .outerjoin(User, User.id == KnowledgeFile.user_id)
                )

                # Apply access-control directly to the joined query
                # This makes the database handle filtering, even with 10k+ KBs
                query = AccessGrants.has_permission_filter(
                    db=db,
                    query=query,
                    DocumentModel=Knowledge,
                    filter=filter,
                    resource_type="knowledge",
                    permission="read",
                )

                # Apply filename and content search
                if filter:
                    q = filter.get("query")
                    if q:
                        like = f"%{q}%"
                        query = query.filter(
                            or_(
                                File.filename.ilike(like),
                                cast(File.data["content"], String).ilike(like),
                            )
                        )

                # Order by file changes
                query = query.order_by(File.updated_at.desc(), File.id.asc())

                # Count before pagination. Query.count() would wrap the whole
                # select, File.data included, in a subquery.
                total = query.with_entities(func.count()).order_by(None).scalar()

                if skip:
                    query = query.offset(skip)
                if limit:
                    query = query.limit(limit)

                rows = query.all()

                items = []
                for file, user, knowledge in rows:
                    items.append(
                        FileUserResponse(
                            **_file_listing_fields(file),
                            user=(
                                UserResponse(
                                    **UserModel.model_validate(user).model_dump()
                                )
                                if user
                                else None
                            ),
                            collection=self._to_knowledge_model(
                                knowledge, db=db
                            ).model_dump(),
                        )
                    )

                return KnowledgeFileListResponse(items=items, total=total)

        except Exception as e:
            print("search_knowledge_files error:", e)
            return KnowledgeFileListResponse(items=[], total=0)

    def check_access_by_user_id(
        self, id, user_id, permission="write", db: Optional[Session] = None
    ) -> bool:
        knowledge = self.get_knowledge_by_id(id, db=db)
        if not knowledge:
            return False
        if knowledge.user_id == user_id:
            return True
        user_group_ids = {
            group.id for group in Groups.get_groups_by_member_id(user_id, db=db)
        }
        return AccessGrants.has_access(
            user_id=user_id,
            resource_type="knowledge",
            resource_id=knowledge.id,
            permission=permission,
            user_group_ids=user_group_ids,
            db=db,
        )

    def get_knowledge_bases_by_user_id(
        self, user_id: str, permission: str = "write", db: Optional[Session] = None
    ) -> list[KnowledgeUserModel]:
        knowledge_bases = self.get_knowledge_bases(db=db)
        user_group_ids = {
            group.id for group in Groups.get_groups_by_member_id(user_id, db=db)
        }
        return [
            knowledge_base
            for knowledge_base in knowledge_bases
            if knowledge_base.user_id == user_id
            or AccessGrants.has_access(
                user_id=user_id,
                resource_type="knowledge",
                resource_id=knowledge_base.id,
                permission=permission,
                user_group_ids=user_group_ids,
                db=db,
            )
        ]

    def get_knowledge_by_user_id_and_name(
        self, user_id: str, name: str, db: Optional[Session] = None
    ) -> Optional[KnowledgeModel]:
        try:
            with get_db_context(db) as db:
                knowledge = (
                    db.query(Knowledge)
                    .filter_by(user_id=user_id, name=name)
                    .first()
                )
                return self._to_knowledge_model(knowledge, db=db) if knowledge else None
        except Exception:
            return None

    def get_knowledge_by_id(
        self, id: str, db: Optional[Session] = None
    ) -> Optional[KnowledgeModel]:
        try:
            with get_db_context(db) as db:
                knowledge = db.query(Knowledge).filter_by(id=id).first()
                return self._to_knowledge_model(knowledge, db=db) if knowledge else None
        except Exception:
            return None

    def get_knowledge_by_id_and_user_id(
        self, id: str, user_id: str, db: Optional[Session] = None
    ) -> Optional[KnowledgeModel]:
        knowledge = self.get_knowledge_by_id(id, db=db)
        if not knowledge:
            return None

        if knowledge.user_id == user_id:
            return knowledge

        user_group_ids = {
            group.id for group in Groups.get_groups_by_member_id(user_id, db=db)
        }
        if AccessGrants.has_access(
            user_id=user_id,
            resource_type="knowledge",
            resource_id=knowledge.id,
            permission="write",
            user_group_ids=user_group_ids,
            db=db,
        ):
            return knowledge
        return None

    def get_knowledges_by_file_id(
        self, file_id: str, db: Optional[Session] = None
    ) -> list[KnowledgeModel]:
        try:
            with get_db_context(db) as db:
                knowledges = (
                    db.query(Knowledge)
                    .join(KnowledgeFile, Knowledge.id == KnowledgeFile.knowledge_id)
                    .filter(KnowledgeFile.file_id == file_id)
                    .all()
                )
                knowledge_ids = [k.id for k in knowledges]
                grants_map = AccessGrants.get_grants_by_resources(
                    "knowledge", knowledge_ids, db=db
                )
                return [
                    self._to_knowledge_model(
                        knowledge,
                        access_grants=grants_map.get(knowledge.id, []),
                        db=db,
                    )
                    for knowledge in knowledges
                ]
        except Exception:
            return []

    def search_files_by_id(
        self,
        knowledge_id: str,
        user_id: str,
        filter: dict,
        skip: int = 0,
        limit: int = 30,
        db: Optional[Session] = None,
    ) -> KnowledgeFileListResponse:
        try:
            with get_db_context(db) as db:
                # File.data (the extracted text) is left out of the listing and
                # of the count that wraps this query.
                query = (
                    db.query(File, User, KnowledgeFile.directory_id)
                    .options(defer(File.data))
                    .join(KnowledgeFile, File.id == KnowledgeFile.file_id)
                    .outerjoin(User, User.id == KnowledgeFile.user_id)
                    .filter(KnowledgeFile.knowledge_id == knowledge_id)
                )

                # Omit directory_id to include every directory; supply it to
                # restrict the listing to one level.
                directory_id = filter.get("directory_id") if filter else None
                if directory_id:
                    query = query.filter(KnowledgeFile.directory_id == directory_id)
                elif filter and "directory_id" in filter:
                    # A supplied but falsy directory_id selects root-level files only.
                    query = query.filter(KnowledgeFile.directory_id.is_(None))

                # Default sort: updated_at descending
                primary_sort = File.updated_at.desc()

                if filter:
                    query_key = filter.get("query")
                    if query_key:
                        query = query.filter(or_(File.filename.ilike(f"%{query_key}%")))

                    view_option = filter.get("view_option")
                    if view_option == "created":
                        query = query.filter(KnowledgeFile.user_id == user_id)
                    elif view_option == "shared":
                        query = query.filter(KnowledgeFile.user_id != user_id)

                    order_by = filter.get("order_by")
                    direction = filter.get("direction")
                    is_asc = direction == "asc"

                    if order_by == "name":
                        primary_sort = (
                            File.filename.asc() if is_asc else File.filename.desc()
                        )
                    elif order_by == "created_at":
                        primary_sort = (
                            File.created_at.asc() if is_asc else File.created_at.desc()
                        )
                    elif order_by == "updated_at":
                        primary_sort = (
                            File.updated_at.asc() if is_asc else File.updated_at.desc()
                        )

                # Apply sort with secondary key for deterministic pagination
                query = query.order_by(primary_sort, File.id.asc())

                # Count BEFORE pagination. Query.count() would wrap the whole
                # select, File.data included, in a subquery.
                total = query.with_entities(func.count()).order_by(None).scalar()

                if skip:
                    query = query.offset(skip)
                if limit:
                    query = query.limit(limit)

                items = query.all()

                directories = {
                    directory.id: directory
                    for directory in self.get_all_directories(knowledge_id, db=db)
                }
                paths = {}

                def directory_path(directory_id):
                    if directory_id not in paths:
                        names, seen = [], set()
                        current = directory_id
                        while current in directories and current not in seen:
                            seen.add(current)
                            directory = directories[current]
                            names.append(directory.name)
                            current = directory.parent_id
                        paths[directory_id] = "/".join(reversed(names))
                    return paths[directory_id]

                files = []
                for file, user, file_directory_id in items:
                    files.append(
                        FileUserResponse(
                            **_file_listing_fields(file),
                            user=(
                                UserResponse(
                                    **UserModel.model_validate(user).model_dump()
                                )
                                if user
                                else None
                            ),
                            directory_id=file_directory_id,
                            directory_path=directory_path(file_directory_id),
                        )
                    )

                return KnowledgeFileListResponse(
                    items=files,
                    directories=self.get_directories(
                        knowledge_id, parent_id=directory_id, db=db
                    ),
                    breadcrumbs=self.get_directory_breadcrumbs(
                        knowledge_id, directory_id, db=db
                    ),
                    total=total,
                )
        except Exception as e:
            print(e)
            return KnowledgeFileListResponse(items=[], total=0)

    def has_file_with_name_in_knowledge(
        self,
        knowledge_id: str,
        filename: str,
        exclude_file_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> bool:
        """Return True if the knowledge base already contains a file with the
        given filename (case-insensitive). Optionally exclude a specific file id
        (used when renaming a file to itself's new name)."""
        try:
            with get_db_context(db) as db:
                query = (
                    db.query(File.id)
                    .join(KnowledgeFile, File.id == KnowledgeFile.file_id)
                    .filter(KnowledgeFile.knowledge_id == knowledge_id)
                    .filter(File.filename.ilike(filename))
                )
                if exclude_file_id:
                    query = query.filter(File.id != exclude_file_id)
                return db.query(query.exists()).scalar() or False
        except Exception as e:
            log.exception(f"Error checking duplicate filename in knowledge: {e}")
            return False

    def get_files_by_id(
        self, knowledge_id: str, db: Optional[Session] = None
    ) -> list[FileModel]:
        try:
            with get_db_context(db) as db:
                files = (
                    db.query(File)
                    .join(KnowledgeFile, File.id == KnowledgeFile.file_id)
                    .filter(KnowledgeFile.knowledge_id == knowledge_id)
                    .all()
                )
                return [FileModel.model_validate(file) for file in files]
        except Exception:
            return []

    def get_file_count_by_id(
        self, knowledge_id: str, db: Optional[Session] = None
    ) -> int:
        """Number of files in a knowledge base, without loading any of them."""
        try:
            with get_db_context(db) as db:
                return (
                    db.query(func.count(KnowledgeFile.file_id))
                    .join(File, File.id == KnowledgeFile.file_id)
                    .filter(KnowledgeFile.knowledge_id == knowledge_id)
                    .scalar()
                    or 0
                )
        except Exception:
            return 0

    def get_file_metadatas_by_id(
        self, knowledge_id: str, db: Optional[Session] = None
    ) -> list[FileMetadataResponse]:
        """Column-only listing: File.data holds each file's full extracted
        text, which a metadata view must never load."""
        try:
            with get_db_context(db) as db:
                rows = (
                    db.query(
                        File.id,
                        File.hash,
                        File.meta,
                        File.created_at,
                        File.updated_at,
                    )
                    .join(KnowledgeFile, File.id == KnowledgeFile.file_id)
                    .filter(KnowledgeFile.knowledge_id == knowledge_id)
                    .all()
                )
                return [
                    FileMetadataResponse(
                        id=row.id,
                        hash=row.hash,
                        meta=row.meta,
                        created_at=row.created_at,
                        updated_at=row.updated_at,
                    )
                    for row in rows
                ]
        except Exception:
            return []

    def add_file_to_knowledge_by_id(
        self,
        knowledge_id: str,
        file_id: str,
        user_id: str,
        directory_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> Optional[KnowledgeFileModel]:
        with get_db_context(db) as db:
            knowledge_file = KnowledgeFileModel(
                **{
                    "id": str(uuid.uuid4()),
                    "knowledge_id": knowledge_id,
                    "file_id": file_id,
                    "directory_id": directory_id,
                    "user_id": user_id,
                    "created_at": int(time.time()),
                    "updated_at": int(time.time()),
                }
            )

            try:
                result = KnowledgeFile(**knowledge_file.model_dump())
                db.add(result)
                db.commit()
                db.refresh(result)
                if result:
                    return KnowledgeFileModel.model_validate(result)
                else:
                    return None
            except Exception:
                return None

    def has_file(
        self, knowledge_id: str, file_id: str, db: Optional[Session] = None
    ) -> bool:
        """Check whether a file belongs to a knowledge base."""
        try:
            with get_db_context(db) as db:
                return (
                    db.query(KnowledgeFile)
                    .filter_by(knowledge_id=knowledge_id, file_id=file_id)
                    .first()
                    is not None
                )
        except Exception:
            return False

    def remove_file_from_knowledge_by_id(
        self, knowledge_id: str, file_id: str, db: Optional[Session] = None
    ) -> bool:
        try:
            with get_db_context(db) as db:
                db.query(KnowledgeFile).filter_by(
                    knowledge_id=knowledge_id, file_id=file_id
                ).delete()
                db.commit()
                return True
        except Exception:
            return False

    def reset_knowledge_by_id(
        self, id: str, db: Optional[Session] = None
    ) -> Optional[KnowledgeModel]:
        try:
            with get_db_context(db) as db:
                # Delete all knowledge_file entries for this knowledge_id
                db.query(KnowledgeFile).filter_by(knowledge_id=id).delete()
                # The directory tree goes with the files it organised
                db.query(KnowledgeDirectory).filter_by(knowledge_id=id).delete()
                db.commit()

                # Update the knowledge entry's updated_at timestamp
                db.query(Knowledge).filter_by(id=id).update(
                    {
                        "updated_at": int(time.time()),
                    }
                )
                db.commit()

                return self.get_knowledge_by_id(id=id, db=db)
        except Exception as e:
            log.exception(e)
            return None

    def update_knowledge_by_id(
        self,
        id: str,
        form_data: KnowledgeForm,
        overwrite: bool = False,
        db: Optional[Session] = None,
    ) -> Optional[KnowledgeModel]:
        try:
            with get_db_context(db) as db:
                knowledge = self.get_knowledge_by_id(id=id, db=db)
                db.query(Knowledge).filter_by(id=id).update(
                    {
                        **form_data.model_dump(exclude={"access_grants"}),
                        "updated_at": int(time.time()),
                    }
                )
                db.commit()
                if form_data.access_grants is not None:
                    AccessGrants.set_access_grants(
                        "knowledge", id, form_data.access_grants, db=db
                    )
                return self.get_knowledge_by_id(id=id, db=db)
        except Exception as e:
            log.exception(e)
            return None

    def update_knowledge_data_by_id(
        self, id: str, data: dict, db: Optional[Session] = None
    ) -> Optional[KnowledgeModel]:
        try:
            with get_db_context(db) as db:
                knowledge = self.get_knowledge_by_id(id=id, db=db)
                db.query(Knowledge).filter_by(id=id).update(
                    {
                        "data": data,
                        "updated_at": int(time.time()),
                    }
                )
                db.commit()
                return self.get_knowledge_by_id(id=id, db=db)
        except Exception as e:
            log.exception(e)
            return None

    def delete_knowledge_by_id(self, id: str, db: Optional[Session] = None) -> bool:
        try:
            with get_db_context(db) as db:
                AccessGrants.revoke_all_access("knowledge", id, db=db)
                # Removed explicitly: SQLite does not enforce ON DELETE CASCADE here.
                db.query(KnowledgeDirectory).filter_by(knowledge_id=id).delete()
                db.query(Knowledge).filter_by(id=id).delete()
                db.commit()
                return True
        except Exception:
            return False

    def delete_all_knowledge(self, db: Optional[Session] = None) -> bool:
        with get_db_context(db) as db:
            try:
                knowledge_ids = [row[0] for row in db.query(Knowledge.id).all()]
                for knowledge_id in knowledge_ids:
                    AccessGrants.revoke_all_access("knowledge", knowledge_id, db=db)
                db.query(KnowledgeDirectory).delete()
                db.query(Knowledge).delete()
                db.commit()

                return True
            except Exception:
                return False

    # Directory CRUD

    def create_directory(
        self,
        knowledge_id: str,
        name: str,
        user_id: str,
        parent_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> Optional[KnowledgeDirectoryModel]:
        with get_db_context(db) as db:
            try:
                now = int(time.time())
                directory = KnowledgeDirectory(
                    id=str(uuid.uuid4()),
                    knowledge_id=knowledge_id,
                    parent_id=parent_id,
                    name=name,
                    user_id=user_id,
                    created_at=now,
                    updated_at=now,
                )
                db.add(directory)
                db.commit()
                db.refresh(directory)
                return KnowledgeDirectoryModel.model_validate(directory)
            except Exception as e:
                log.exception(e)
                return None

    def has_directory_with_name(
        self,
        knowledge_id: str,
        parent_id: Optional[str],
        name: str,
        exclude_directory_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> bool:
        """Return True if a sibling directory already uses this name (case-insensitive).

        The unique constraint cannot be relied on for this: NULL parent_ids
        compare as distinct, so it never fires for root-level directories.
        """
        with get_db_context(db) as db:
            query = db.query(KnowledgeDirectory.id).filter(
                KnowledgeDirectory.knowledge_id == knowledge_id,
                func.lower(KnowledgeDirectory.name) == name.lower(),
            )
            if parent_id:
                query = query.filter(KnowledgeDirectory.parent_id == parent_id)
            else:
                query = query.filter(KnowledgeDirectory.parent_id.is_(None))
            if exclude_directory_id:
                query = query.filter(KnowledgeDirectory.id != exclude_directory_id)
            return query.first() is not None

    def get_directories(
        self,
        knowledge_id: str,
        parent_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> list[KnowledgeDirectoryModel]:
        """List directories at a given level (parent_id=None for root)."""
        with get_db_context(db) as db:
            query = db.query(KnowledgeDirectory).filter(
                KnowledgeDirectory.knowledge_id == knowledge_id
            )
            if parent_id:
                query = query.filter(KnowledgeDirectory.parent_id == parent_id)
            else:
                query = query.filter(KnowledgeDirectory.parent_id.is_(None))

            directories = query.order_by(KnowledgeDirectory.name.asc()).all()
            return [KnowledgeDirectoryModel.model_validate(d) for d in directories]

    def get_all_directories(
        self,
        knowledge_id: str,
        db: Optional[Session] = None,
    ) -> list[KnowledgeDirectoryModel]:
        """Get ALL directories for a KB (no parent filter). Used for path building."""
        with get_db_context(db) as db:
            directories = (
                db.query(KnowledgeDirectory)
                .filter(KnowledgeDirectory.knowledge_id == knowledge_id)
                .order_by(KnowledgeDirectory.name.asc())
                .all()
            )
            return [KnowledgeDirectoryModel.model_validate(d) for d in directories]

    def get_directory_by_id(
        self, directory_id: str, db: Optional[Session] = None
    ) -> Optional[KnowledgeDirectoryModel]:
        with get_db_context(db) as db:
            directory = db.query(KnowledgeDirectory).filter_by(id=directory_id).first()
            return (
                KnowledgeDirectoryModel.model_validate(directory) if directory else None
            )

    def get_directory_breadcrumbs(
        self,
        knowledge_id: str,
        directory_id: Optional[str],
        db: Optional[Session] = None,
    ) -> list[KnowledgeDirectoryModel]:
        """Walk up the parent chain to build breadcrumbs (root first)."""
        if not directory_id:
            return []

        with get_db_context(db) as db:
            breadcrumbs = []
            current_id = directory_id
            seen = set()

            while current_id and current_id not in seen:
                seen.add(current_id)
                # Scoped by knowledge base so a caller-supplied id cannot walk another one's tree.
                directory = (
                    db.query(KnowledgeDirectory)
                    .filter_by(id=current_id, knowledge_id=knowledge_id)
                    .first()
                )
                if not directory:
                    break
                breadcrumbs.append(KnowledgeDirectoryModel.model_validate(directory))
                current_id = directory.parent_id

            breadcrumbs.reverse()  # root first
            return breadcrumbs

    def _get_directory_subtree_ids(self, directory_id: str, db: Session) -> list[str]:
        """Ids of a directory and every directory below it."""
        directory_ids = [directory_id]
        seen = {directory_id}
        for parent_id in directory_ids:
            rows = db.query(KnowledgeDirectory.id).filter_by(parent_id=parent_id).all()
            for (child_id,) in rows:
                if child_id not in seen:
                    seen.add(child_id)
                    directory_ids.append(child_id)
        return directory_ids

    def _is_directory_in_subtree(
        self, directory_id: str, ancestor_id: str, db: Session
    ) -> bool:
        current = directory_id
        seen = set()
        while current and current not in seen:
            if current == ancestor_id:
                return True
            seen.add(current)
            row = db.query(KnowledgeDirectory.parent_id).filter_by(id=current).first()
            current = row[0] if row else None
        return False

    def is_directory_in_subtree(
        self,
        directory_id: str,
        ancestor_id: str,
        db: Optional[Session] = None,
    ) -> bool:
        """Whether directory_id is ancestor_id itself or sits anywhere below it."""
        with get_db_context(db) as db:
            return self._is_directory_in_subtree(directory_id, ancestor_id, db)

    def update_directory(
        self,
        directory_id: str,
        name: Optional[str] = None,
        parent_id: Optional[str] = "__unset__",
        db: Optional[Session] = None,
    ) -> Optional[KnowledgeDirectoryModel]:
        """Rename and/or move a directory in one transaction.

        parent_id='__unset__' leaves the parent alone, None moves the directory
        to the root. Returns None when the directory is missing or the move
        would put it inside itself.
        """
        with get_db_context(db) as db:
            try:
                directory = (
                    db.query(KnowledgeDirectory).filter_by(id=directory_id).first()
                )
                if not directory:
                    return None

                values = {}

                if parent_id != "__unset__":
                    new_parent_id = parent_id or None
                    if new_parent_id:
                        # Lock the knowledge base so concurrent moves cannot both pass the cycle check
                        db.query(Knowledge).filter_by(
                            id=directory.knowledge_id
                        ).update(
                            {"updated_at": Knowledge.updated_at},
                            synchronize_session=False,
                        )
                        if self._is_directory_in_subtree(
                            new_parent_id, directory_id, db
                        ):
                            db.rollback()
                            return None  # Would create a cycle
                    values["parent_id"] = new_parent_id

                if name is not None:
                    values["name"] = name

                if values:
                    values["updated_at"] = int(time.time())
                    db.query(KnowledgeDirectory).filter_by(id=directory_id).update(
                        values, synchronize_session=False
                    )
                db.commit()

                return self.get_directory_by_id(directory_id, db=db)
            except Exception as e:
                log.exception(e)
                db.rollback()
                return None

    def delete_directory(
        self,
        directory_id: str,
        move_files_to_parent: bool = True,
        db: Optional[Session] = None,
    ) -> bool:
        """
        Delete a directory and every directory below it.
        - If move_files_to_parent=True: contained files move to the parent dir (or root)
        - If move_files_to_parent=False: contained files are removed from the knowledge base
        """
        with get_db_context(db) as db:
            try:
                directory = (
                    db.query(KnowledgeDirectory).filter_by(id=directory_id).first()
                )
                if not directory:
                    return False

                directory_ids = self._get_directory_subtree_ids(directory_id, db)
                files = db.query(KnowledgeFile).filter(
                    KnowledgeFile.knowledge_id == directory.knowledge_id,
                    KnowledgeFile.directory_id.in_(directory_ids),
                )

                if move_files_to_parent:
                    files.update(
                        {"directory_id": directory.parent_id},
                        synchronize_session=False,
                    )
                else:
                    files.delete(synchronize_session=False)

                # Subdirectories are removed explicitly rather than through
                # ON DELETE CASCADE, which SQLite does not enforce here.
                db.query(KnowledgeDirectory).filter(
                    KnowledgeDirectory.id.in_(directory_ids)
                ).delete(synchronize_session=False)
                db.commit()
                return True
            except Exception as e:
                log.exception(e)
                db.rollback()
                return False

    def get_files_by_id_and_directory_id(
        self,
        knowledge_id: str,
        directory_id: str,
        db: Optional[Session] = None,
    ) -> list[FileModel]:
        """Get all files in a directory and its subdirectories."""
        with get_db_context(db) as db:
            directory_ids = self._get_directory_subtree_ids(directory_id, db)
            files = (
                db.query(File)
                .join(KnowledgeFile, File.id == KnowledgeFile.file_id)
                .filter(KnowledgeFile.knowledge_id == knowledge_id)
                .filter(KnowledgeFile.directory_id.in_(directory_ids))
                .all()
            )
            return [FileModel.model_validate(file) for file in files]

    def move_file_to_directory(
        self,
        knowledge_id: str,
        file_id: str,
        directory_id: Optional[str] = None,
        db: Optional[Session] = None,
    ) -> bool:
        """Move a file to a different directory within the same KB."""
        with get_db_context(db) as db:
            try:
                db.query(KnowledgeFile).filter_by(
                    knowledge_id=knowledge_id, file_id=file_id
                ).update(
                    {"directory_id": directory_id, "updated_at": int(time.time())},
                    synchronize_session=False,
                )
                db.commit()
                return True
            except Exception as e:
                log.exception(e)
                db.rollback()
                return False


Knowledges = KnowledgeTable()
