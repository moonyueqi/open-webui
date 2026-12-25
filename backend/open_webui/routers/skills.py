import json
import logging
import mimetypes
import zipfile
from typing import Optional
from urllib.parse import quote

from open_webui.models.groups import Groups
from pydantic import BaseModel, HttpUrl

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import Response
from sqlalchemy.orm import Session

from open_webui.internal.db import get_session
from open_webui.models.skills import (
    SkillForm,
    SkillModel,
    SkillResponse,
    SkillUserResponse,
    SkillAccessResponse,
    SkillAccessListResponse,
    SkillVersionConflict,
    SkillVersionNotFound,
    Skills,
)
from open_webui.models.access_grants import AccessGrants
from open_webui.models.skill_categories import SkillCategories
from open_webui.models.skill_history import SkillHistories
from open_webui.utils.auth import get_admin_user, get_verified_user
from open_webui.utils.access_control import require_permission
from open_webui.utils.skill_files import (
    MAX_ARCHIVE_ENTRIES,
    MAX_IMPORT_BYTES,
    ROOT_FILE,
    encode_file,
    file_bytes,
    file_summaries,
    is_clutter,
    load_skill_from_url,
    parse_import,
    unified_text_diff,
    validate_path,
    zip_export,
)

from open_webui.config import BYPASS_ADMIN_ACCESS_CONTROL
from open_webui.constants import ERROR_MESSAGES

log = logging.getLogger(__name__)

PAGE_ITEM_COUNT = 30

VERSION_NOT_FOUND = "未找到该技能版本，它可能已被删除。"

router = APIRouter()


def has_skill_access(
    user,
    skill,
    permission: str,
    db: Optional[Session],
    user_group_ids: Optional[set] = None,
) -> bool:
    """Check whether a user has the given permission on a skill.

    Access is primarily inherited from the parent skill category. A user is
    granted access if they are the owner of the skill, an admin, or have the
    corresponding access_grant on the skill's parent category.

    As a fallback (mainly for skills left without a category_id, e.g. right
    after upgrading before the backfill migration has run), we also honor
    any legacy skill-level access_grant (resource_type="skill") that predates
    the category feature.
    """
    if user.role == "admin":
        return True
    if skill.user_id == user.id:
        return True
    if getattr(skill, "category_id", None) and AccessGrants.has_access(
        user_id=user.id,
        resource_type="skill_category",
        resource_id=skill.category_id,
        permission=permission,
        user_group_ids=user_group_ids,
        db=db,
    ):
        return True
    if AccessGrants.has_access(
        user_id=user.id,
        resource_type="skill",
        resource_id=skill.id,
        permission=permission,
        user_group_ids=user_group_ids,
        db=db,
    ):
        return True
    return False


def authorized_skill(
    id: str, user, permission: str = "read", db: Optional[Session] = None
) -> SkillModel:
    """The skill, or 404 / 401 when it is missing or out of the user's reach.

    ``user`` only needs ``id`` and ``role``, so the builtin skill tools can call
    this with the user dict they are given.
    """
    skill = Skills.get_skill_by_id(id, db=db)
    if not skill:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )
    if not has_skill_access(user, skill, permission, db):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=(
                ERROR_MESSAGES.ACCESS_PROHIBITED
                if permission == "read"
                else ERROR_MESSAGES.UNAUTHORIZED
            ),
        )
    return skill


def _snapshot_or_404(id: str, version_id: Optional[str], db: Session) -> dict:
    snapshot = Skills.get_skill_snapshot(id, version_id, db=db)
    if snapshot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=VERSION_NOT_FOUND
        )
    return snapshot


def _readable_skills(user, db: Session) -> list:
    if user.role == "admin" and BYPASS_ADMIN_ACCESS_CONTROL:
        return Skills.get_skills(db=db)

    user_group_ids = {
        group.id for group in Groups.get_groups_by_member_id(user.id, db=db)
    }
    return [
        skill
        for skill in Skills.get_skills(db=db)
        if has_skill_access(
            user, skill, "read", db, user_group_ids=user_group_ids
        )
    ]


def _require_category_write_access(category_id: Optional[str], user, db: Session):
    """A category is required: skills inherit access from their category."""
    if not category_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请先选择一个分类。",
        )

    category = SkillCategories.get_category_by_id(category_id, db=db)
    if not category:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.NOT_FOUND,
        )

    if (
        user.role != "admin"
        and category.user_id != user.id
        and not AccessGrants.has_access(
            user_id=user.id,
            resource_type="skill_category",
            resource_id=category.id,
            permission="write",
            db=db,
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=ERROR_MESSAGES.ACCESS_PROHIBITED,
        )


def _version_conflict(error: SkillVersionConflict) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "version_conflict",
            "message": str(error),
            "current_version_id": error.current_version_id,
        },
    )


############################
# GetSkills
############################


@router.get("/", response_model=list[SkillUserResponse])
async def get_skills(
    request: Request,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    return _readable_skills(user, db)


############################
# GetSkillList
############################


@router.get("/list", response_model=SkillAccessListResponse)
async def get_skill_list(
    query: Optional[str] = None,
    view_option: Optional[str] = None,
    page: Optional[int] = 1,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    limit = PAGE_ITEM_COUNT

    page = max(1, page)
    skip = (page - 1) * limit

    filter = {}
    if query:
        filter["query"] = query
    if view_option:
        filter["view_option"] = view_option

    # Skill list is now category-first; the legacy "all skills" listing
    # delegates write_access to the parent category access grants.
    groups = Groups.get_groups_by_member_id(user.id, db=db)
    user_group_ids = {group.id for group in groups}

    if not (user.role == "admin" and BYPASS_ADMIN_ACCESS_CONTROL):
        if groups:
            filter["group_ids"] = [group.id for group in groups]

        filter["user_id"] = user.id

    result = Skills.search_skills(user.id, filter=filter, skip=skip, limit=limit, db=db)

    # Batch-fetch writable categories so write access inherited from the
    # parent category is respected in the list view.
    category_ids = list(
        {skill.category_id for skill in result.items if skill.category_id}
    )
    writable_category_ids = (
        AccessGrants.get_accessible_resource_ids(
            user_id=user.id,
            resource_type="skill_category",
            resource_ids=category_ids,
            permission="write",
            user_group_ids=user_group_ids,
            db=db,
        )
        if category_ids
        else set()
    )

    return SkillAccessListResponse(
        items=[
            SkillAccessResponse(
                **skill.model_dump(),
                write_access=(
                    (user.role == "admin" and BYPASS_ADMIN_ACCESS_CONTROL)
                    or user.id == skill.user_id
                    or (
                        skill.category_id
                        and skill.category_id in writable_category_ids
                    )
                ),
            )
            for skill in result.items
        ],
        total=result.total,
    )


############################
# ExportSkills
############################


@router.get("/export")
async def export_skills(
    request: Request,
    format: str = "json",
    ids: Optional[list[str]] = Query(None),
    version_id: Optional[str] = None,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    """Export skills as packages.

    ``format`` is ``json`` (a package, or a list of them), ``zip`` (one folder
    per skill) or ``skill`` (a ZIP holding a single skill). Without ``ids``
    every skill the user can read is exported.
    """
    require_permission(user, "workspace.skills", request, db=db)

    if format not in ("json", "zip", "skill"):
        raise HTTPException(400, "导出格式只能是 json、zip 或 skill")
    if version_id and (not ids or len(ids) != 1):
        raise HTTPException(400, "导出历史版本时只能选择一个技能")
    if format == "skill" and (not ids or len(ids) != 1):
        raise HTTPException(400, "导出为 .skill 时只能选择一个技能")

    skills = (
        [authorized_skill(id, user, db=db) for id in ids]
        if ids is not None
        else _readable_skills(user, db)
    )

    packages = []
    for skill in skills:
        snapshot = _snapshot_or_404(skill.id, version_id, db)
        packages.append(
            {
                "id": skill.id,
                "name": snapshot["name"],
                "description": snapshot["description"],
                "meta": snapshot["meta"],
                "files": snapshot["data"]["files"],
                "is_active": skill.is_active,
            }
        )

    if format == "json":
        return packages[0] if ids and len(ids) == 1 else packages

    try:
        archive = zip_export(packages)
    except ValueError as e:
        raise HTTPException(400, str(e))

    filename = f"{skills[0].id}.skill" if format == "skill" else "skills.zip"
    return Response(
        archive,
        media_type="application/zip",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(filename, safe="")
        },
    )


############################
# CreateNewSkill
############################


@router.post("/create", response_model=Optional[SkillResponse])
async def create_new_skill(
    request: Request,
    form_data: SkillForm,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    require_permission(user, "workspace.skills", request, db=db)

    _require_category_write_access(form_data.category_id, user, db)

    form_data.id = form_data.id.lower().replace(" ", "-")

    # Skills no longer carry their own access grants — access is inherited
    # from the parent category. Always clear any payload to be safe.
    form_data.access_grants = []

    existing = Skills.get_skill_by_id(form_data.id, db=db)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.ID_TAKEN,
        )

    existing_by_name = Skills.get_skill_by_name(form_data.name, db=db)
    if existing_by_name is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.SKILL_NAME_TAKEN,
        )

    try:
        skill = Skills.insert_new_skill(user.id, form_data, db=db)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(str(e)),
        )

    if not skill:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT("创建技能失败"),
        )
    return skill


############################
# GetSkillById
############################


@router.get("/id/{id}", response_model=Optional[SkillAccessResponse])
async def get_skill_by_id(
    id: str, user=Depends(get_verified_user), db: Session = Depends(get_session)
):
    skill = authorized_skill(id, user, db=db)
    return SkillAccessResponse(
        **skill.model_dump(),
        write_access=(
            (user.role == "admin" and BYPASS_ADMIN_ACCESS_CONTROL)
            or has_skill_access(user, skill, "write", db)
        ),
    )


############################
# UpdateSkillById
############################


@router.post("/id/{id}/update", response_model=Optional[SkillModel])
async def update_skill_by_id(
    request: Request,
    id: str,
    form_data: SkillForm,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    skill = authorized_skill(id, user, "write", db)

    # If the caller wants to move the skill to another category, verify they
    # also have write permission on the destination category.
    new_category_id = form_data.category_id
    if new_category_id and new_category_id != skill.category_id:
        _require_category_write_access(new_category_id, user, db)

    existing_by_name = Skills.get_skill_by_name(form_data.name, db=db)
    if existing_by_name is not None and existing_by_name.id != id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.SKILL_NAME_TAKEN,
        )

    # Skills no longer carry independent access grants; always drop the
    # field from the update payload so callers cannot bypass the
    # category-inherited model. Fields the caller left out stay unchanged.
    updated = form_data.model_dump(exclude={"id", "access_grants"}, exclude_unset=True)

    try:
        skill = Skills.update_skill_by_id(id, updated, db=db, user_id=user.id)
    except SkillVersionConflict as e:
        raise _version_conflict(e)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT(str(e)),
        )

    if not skill:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT("更新技能失败"),
        )
    return skill


############################
# ToggleSkillById
############################


@router.post("/id/{id}/toggle", response_model=Optional[SkillModel])
async def toggle_skill_by_id(
    id: str, user=Depends(get_verified_user), db: Session = Depends(get_session)
):
    authorized_skill(id, user, "write", db)

    skill = Skills.toggle_skill_by_id(id, db=db)
    if not skill:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=ERROR_MESSAGES.DEFAULT("切换技能状态失败"),
        )
    return skill


############################
# DeleteSkillById
############################


@router.delete("/id/{id}/delete", response_model=bool)
async def delete_skill_by_id(
    request: Request,
    id: str,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    authorized_skill(id, user, "write", db)

    result = Skills.delete_skill_by_id(id, db=db)
    return result


############################
# Skill files
############################


@router.get("/id/{id}/files")
async def get_skill_files(
    id: str,
    version_id: Optional[str] = None,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    """Paths and sizes of a version's files (the current version by default)."""
    skill = authorized_skill(id, user, db=db)
    snapshot = _snapshot_or_404(id, version_id, db)
    return {
        "version_id": version_id or skill.version_id,
        "files": file_summaries(snapshot["data"]["files"]),
    }


@router.get("/id/{id}/files/content")
async def get_skill_file(
    id: str,
    path: str,
    version_id: Optional[str] = None,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    authorized_skill(id, user, db=db)
    snapshot = _snapshot_or_404(id, version_id, db)
    file = next((f for f in snapshot["data"]["files"] if f["path"] == path), None)
    if not file:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "未找到该文件")

    # Skill files are user content: always a download, never rendered by the
    # browser in this origin.
    return Response(
        file_bytes(file),
        media_type=mimetypes.guess_type(path)[0] or "application/octet-stream",
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(path.rsplit("/", 1)[-1], safe=""),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


############################
# Skill history
############################


@router.get("/id/{id}/history")
async def get_skill_history(
    id: str,
    page: int = 1,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    authorized_skill(id, user, db=db)
    return SkillHistories.get_history_by_skill_id(id, page, db=db)


@router.get("/id/{id}/history/diff")
async def diff_skill_history(
    id: str,
    from_id: str,
    to_id: str,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    """What changed between two versions: metadata fields and the list of files."""
    authorized_skill(id, user, db=db)
    before = _snapshot_or_404(id, from_id, db)
    after = _snapshot_or_404(id, to_id, db)

    a, b = (
        {f["path"]: f for f in snapshot["data"]["files"]}
        for snapshot in (before, after)
    )
    return {
        "metadata": {
            key: {"before": before.get(key), "after": after.get(key)}
            for key in ("name", "description", "meta")
            if before.get(key) != after.get(key)
        },
        "files": [
            {
                "path": path,
                "status": (
                    "added"
                    if path not in a
                    else "deleted" if path not in b else "modified"
                ),
                "binary": bool(
                    a.get(path, {}).get("encoding") or b.get(path, {}).get("encoding")
                ),
            }
            for path in sorted(a.keys() | b.keys())
            if a.get(path) != b.get(path)
        ],
    }


@router.get("/id/{id}/history/diff/file")
async def diff_skill_file(
    id: str,
    from_id: str,
    to_id: str,
    path: str,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    authorized_skill(id, user, db=db)
    files = [
        next(
            (
                f
                for f in _snapshot_or_404(id, version, db)["data"]["files"]
                if f["path"] == path
            ),
            None,
        )
        for version in (from_id, to_id)
    ]
    if not any(files):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "未找到该文件")
    if any(f and f.get("encoding") for f in files):
        return {"binary": True}

    before, after = ((file or {}).get("content", "") for file in files)
    try:
        diff = "\n".join(
            unified_text_diff(
                before, after, f"{from_id[:7]}/{path}", f"{to_id[:7]}/{path}"
            )
        )
    except ValueError as e:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, str(e))
    return {
        "binary": False,
        "diff": diff,
        "line_endings_only": not diff and before != after,
    }


@router.get("/id/{id}/history/{history_id}")
async def get_skill_history_entry(
    id: str,
    history_id: str,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    authorized_skill(id, user, db=db)
    entry = SkillHistories.get_history_by_id(id, history_id, db=db)
    if not entry:
        raise HTTPException(status.HTTP_404_NOT_FOUND, VERSION_NOT_FOUND)

    snapshot = entry.snapshot
    return {
        **entry.model_dump(exclude={"snapshot"}),
        "snapshot": {
            **{key: value for key, value in snapshot.items() if key != "data"},
            "data": {"files": file_summaries(snapshot["data"]["files"])},
        },
    }


@router.delete("/id/{id}/history/{history_id}", response_model=bool)
async def delete_skill_history_entry(
    id: str,
    history_id: str,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    authorized_skill(id, user, "write", db)
    try:
        deleted = SkillHistories.delete_history_entry(id, history_id, db=db)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    if not deleted:
        raise HTTPException(status.HTTP_404_NOT_FOUND, VERSION_NOT_FOUND)
    return True


class SkillVersionUpdateForm(BaseModel):
    version_id: str
    expected_version_id: str


@router.post("/id/{id}/update/version", response_model=Optional[SkillModel])
async def set_skill_version(
    id: str,
    form_data: SkillVersionUpdateForm,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    """Switch the skill back (or forward) to one of its saved versions."""
    authorized_skill(id, user, "write", db)
    try:
        skill = Skills.update_skill_version(
            id, form_data.version_id, form_data.expected_version_id, db=db
        )
    except SkillVersionConflict as e:
        raise _version_conflict(e)
    except SkillVersionNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, VERSION_NOT_FOUND)

    if not skill:
        raise HTTPException(status.HTTP_404_NOT_FOUND, ERROR_MESSAGES.NOT_FOUND)
    return skill


############################
# CloneSkill
############################


class CloneSkillForm(BaseModel):
    id: str
    name: str
    version_id: Optional[str] = None
    # Defaults to the category of the skill being cloned.
    category_id: Optional[str] = None


@router.post("/id/{id}/clone", response_model=Optional[SkillResponse])
async def clone_skill(
    id: str,
    request: Request,
    form_data: CloneSkillForm,
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    skill = authorized_skill(id, user, db=db)
    snapshot = _snapshot_or_404(id, form_data.version_id, db)

    return await create_new_skill(
        request,
        SkillForm(
            id=form_data.id,
            name=form_data.name,
            description=snapshot["description"],
            meta=snapshot["meta"],
            files=snapshot["data"]["files"],
            is_active=skill.is_active,
            category_id=form_data.category_id or skill.category_id,
        ),
        user,
        db,
    )


############################
# Import
############################


async def read_import(files: list[UploadFile]) -> list[dict]:
    """Parse uploaded files into skill packages.

    A file whose name contains a path separator was picked through a folder
    upload; such files are grouped into skills by the SKILL.md above them.
    """
    packages, folder_files, total = [], [], 0
    try:
        if len(files) > MAX_ARCHIVE_ENTRIES:
            raise ValueError("上传的文件数量过多")

        for file in files:
            data = await file.read(MAX_IMPORT_BYTES - total + 1)
            total += len(data)
            if total > MAX_IMPORT_BYTES:
                raise ValueError("导入内容不能超过 200 MiB")

            filename = (file.filename or "").replace("\\", "/")
            if "/" in filename:
                if not is_clutter(filename):
                    folder_files.append(encode_file(validate_path(filename), data))
            else:
                packages.extend(parse_import(data, filename))

        if folder_files:
            roots = sorted(
                f["path"][: -len(ROOT_FILE)]
                for f in folder_files
                if f["path"].endswith("/" + ROOT_FILE)
            )
            # A skill nested inside another skill belongs to the outer one.
            roots = [
                root
                for root in roots
                if not any(
                    root != parent and root.startswith(parent) for parent in roots
                )
            ]
            if not roots:
                raise ValueError("所选文件夹中没有找到 SKILL.md")
            if any(
                not any(f["path"].startswith(root) for root in roots)
                for f in folder_files
            ):
                raise ValueError("所选文件夹中存在不属于任何技能目录的文件")

            for root in roots:
                package = {
                    "files": [
                        {**f, "path": f["path"][len(root) :]}
                        for f in folder_files
                        if f["path"].startswith(root)
                    ]
                }
                packages.extend(
                    parse_import(json.dumps(package).encode(), "skill.json")
                )

        if (
            sum(len(file_bytes(f)) for p in packages for f in p["files"])
            > MAX_IMPORT_BYTES
        ):
            raise ValueError("导入内容解码后不能超过 200 MiB")
        return packages
    except zipfile.BadZipFile:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "压缩包无效或已损坏")
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))


class LoadUrlForm(BaseModel):
    url: HttpUrl


@router.post("/load/url")
async def load_skill_by_url(
    form_data: LoadUrlForm,
    user=Depends(get_admin_user),
):
    """Download skill packages from a URL (a file, an archive, or a GitHub
    repository / folder) for the import preview. Nothing is saved here."""
    try:
        return await load_skill_from_url(str(form_data.url))
    except zipfile.BadZipFile:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "压缩包无效或已损坏")
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))


@router.post("/import/preview")
async def preview_skill_import(
    request: Request,
    files: list[UploadFile] = File(...),
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    """What an import would contain, and which skills clash with existing ones."""
    require_permission(user, "workspace.skills", request, db=db)

    packages = await read_import(files)
    results = []
    for index, package in enumerate(packages):
        existing = Skills.get_skill_by_id(package["id"], db=db)
        writable = bool(
            existing and has_skill_access(user, existing, "write", db)
        )
        results.append(
            {
                "index": index,
                **{key: value for key, value in package.items() if key != "files"},
                "files": file_summaries(package["files"]),
                "id_taken": existing is not None,
                "name_taken": Skills.get_skill_by_name(package["name"], db=db)
                is not None,
                "can_replace": writable,
                "expected_version_id": existing.version_id if writable else None,
            }
        )
    return results


@router.post("/import")
async def import_skills(
    request: Request,
    files: list[UploadFile] = File(...),
    decisions: str = Form(...),
    category_id: str = Form(...),
    user=Depends(get_verified_user),
    db: Session = Depends(get_session),
):
    """Save the packages of an upload, one decision per package, in order.

    A decision is ``{action, id, name, expected_version_id}`` with action
    ``create`` / ``copy`` (new skill in ``category_id``), ``replace`` (new
    version of an existing skill, which keeps its category) or ``skip``.
    """
    require_permission(user, "workspace.skills", request, db=db)
    _require_category_write_access(category_id, user, db)

    packages = await read_import(files)
    try:
        choices = json.loads(decisions)
    except ValueError:
        choices = None
    if (
        not isinstance(choices, list)
        or len(choices) != len(packages)
        or any(not isinstance(choice, dict) for choice in choices)
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "每个待导入的技能都需要一个处理方式"
        )

    results = []
    for package, choice in zip(packages, choices):
        try:
            action = choice.get("action", "skip")
            if action == "skip":
                results.append({"status": "skipped", "id": package["id"]})
                continue

            data = {
                **package,
                "id": choice.get("id") or package["id"],
                "name": choice.get("name") or package["name"],
            }
            if action == "replace":
                if not choice.get("expected_version_id"):
                    raise HTTPException(
                        status.HTTP_400_BAD_REQUEST, "覆盖技能时必须提供当前版本号"
                    )
                result = await update_skill_by_id(
                    request,
                    data["id"],
                    SkillForm(
                        **data, expected_version_id=choice["expected_version_id"]
                    ),
                    user,
                    db,
                )
            elif action in ("create", "copy"):
                result = await create_new_skill(
                    request, SkillForm(**data, category_id=category_id), user, db
                )
            else:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "未知的导入处理方式")
            results.append({"status": "saved", "id": result.id})
        except (HTTPException, ValueError) as e:
            detail = e.detail if isinstance(e, HTTPException) else str(e)
            if isinstance(detail, dict):
                detail = detail.get("message") or json.dumps(detail, ensure_ascii=False)
            results.append({"status": "error", "id": package["id"], "error": detail})
    return results
