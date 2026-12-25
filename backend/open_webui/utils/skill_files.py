"""Portable skill packages: a skill is SKILL.md plus optional supporting files.

Ported from upstream open-webui (``utils/skill_files.py``). A skill's files are
stored as a JSON list on the skill row, each entry being
``{"path", "content"[, "encoding": "base64"]}``. Paths are virtual: packages
are never extracted to disk and nothing in them is executed by the server.

Differences from upstream:
- sync, and without the admin-configurable content limits (constants only);
- error messages are in Chinese, like the rest of the common-branch backend;
- ZIP import tolerates Windows/macOS archives (GBK file names, backslashes,
  ``__MACOSX`` / ``.DS_Store`` entries);
- grep returns plain matching lines via the existing ``knowledge_fs`` matcher.
"""

import asyncio
import base64
import binascii
import difflib
import io
import json
import re
import stat
import zipfile
from pathlib import PurePosixPath
from typing import Literal, Optional
from urllib.parse import quote, unquote, urljoin, urlsplit

import aiohttp
import yaml
from pydantic import BaseModel, ConfigDict

ROOT_FILE = "SKILL.md"

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_SKILL_BYTES = 50 * 1024 * 1024
MAX_IMPORT_BYTES = 200 * 1024 * 1024
MAX_FILES = 1000
MAX_ARCHIVE_ENTRIES = 10000
MAX_DIFF_LINES = 5000

# Limits for what a single tool call hands back to the model.
SKILL_CONTENT_MAX_CHARS = 20_000
SKILL_MANIFEST_MAX_ENTRIES = 50
SKILL_MANIFEST_MAX_CHARS = 5_000
SKILL_GREP_MAX_RESULTS = 30
SKILL_GREP_LINE_MAX_CHARS = 240


class SkillFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    content: str
    encoding: Optional[Literal["base64"]] = None


class SkillFileOperation(BaseModel):
    op: Literal["put", "move", "delete"]
    path: str
    content: Optional[str] = None
    encoding: Optional[Literal["base64"]] = None
    destination: Optional[str] = None


####################
# Paths and bytes
####################


def validate_path(path: str) -> str:
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or "\x00" in path
        or ":" in path
    ):
        raise ValueError(f"文件路径必须是相对路径，且不能包含反斜杠或冒号：{path}")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError(f"文件路径无效：{path}")
    return path


def file_bytes(file: dict) -> bytes:
    if file.get("encoding") == "base64":
        try:
            return base64.b64decode(file["content"], validate=True)
        except (binascii.Error, ValueError):
            raise ValueError(f"文件不是有效的 base64 编码：{file.get('path')}")
    return file["content"].encode("utf-8")


def encode_file(path: str, data: bytes) -> dict:
    """Store text as text and anything else as base64."""
    try:
        content = data.decode("utf-8")
        if "\x00" in content:
            raise UnicodeError()
        return {"path": path, "content": content}
    except UnicodeError:
        return {
            "path": path,
            "content": base64.b64encode(data).decode("ascii"),
            "encoding": "base64",
        }


def file_summaries(files: list[dict]) -> list[dict]:
    return [
        {"path": f["path"], "size": len(file_bytes(f)), "encoding": f.get("encoding")}
        for f in files
    ]


def supporting_paths(files: list[dict]) -> list[str]:
    return [f["path"] for f in files if f["path"] != ROOT_FILE]


def root_content(files: list[dict]) -> str:
    return next(f["content"] for f in files if f["path"] == ROOT_FILE)


####################
# Validation and edits
####################


def validate_files(
    files: list[dict], previous: Optional[list[dict]] = None
) -> list[dict]:
    """Validate a complete file list and return it sorted by path.

    ``previous`` is the list being replaced: a skill that is already over a
    limit stays editable as long as the edit does not make it worse.
    """
    result, paths, total = [], set(), 0
    previous_by_path = {f["path"]: f for f in (previous or [])}

    if len(files) > max(MAX_FILES, len(previous_by_path)):
        raise ValueError(f"一个技能最多包含 {MAX_FILES} 个文件")

    for item in files:
        file = SkillFile.model_validate(item).model_dump(exclude_none=True)
        path = validate_path(file["path"])
        if path in paths:
            raise ValueError(f"文件重复：{path}")
        paths.add(path)

        size = len(file_bytes(file))
        old_size = (
            len(file_bytes(previous_by_path[path])) if path in previous_by_path else 0
        )
        if size > max(MAX_FILE_BYTES, old_size):
            raise ValueError(f"单个文件不能超过 10 MiB：{path}")
        total += size
        result.append(file)

    previous_total = sum(len(file_bytes(f)) for f in previous_by_path.values())
    if total > max(MAX_SKILL_BYTES, previous_total):
        raise ValueError("技能的文件总大小不能超过 50 MiB")

    for path in paths:
        if any(
            str(parent) in paths
            for parent in PurePosixPath(path).parents
            if str(parent) != "."
        ):
            raise ValueError(f"同一路径不能既是文件又是目录：{path}")

    root = next((f for f in result if f["path"] == ROOT_FILE), None)
    if root is None or root.get("encoding"):
        raise ValueError("技能根目录下必须有 UTF-8 文本格式的 SKILL.md")

    return sorted(result, key=lambda f: f["path"])


def apply_operations(files: list[dict], operations: list[dict]) -> list[dict]:
    """Apply put / move / delete operations; a path may name a file or a folder."""
    result = {f["path"]: dict(f) for f in files}

    for raw in operations:
        operation = SkillFileOperation.model_validate(raw)
        path = validate_path(operation.path)

        if operation.op == "put":
            if operation.content is None:
                raise ValueError("put 操作必须提供 content")
            result[path] = {"path": path, "content": operation.content}
            if operation.encoding:
                result[path]["encoding"] = operation.encoding
            continue

        if path == ROOT_FILE:
            raise ValueError("SKILL.md 不能被移动或删除")
        matched = [p for p in result if p == path or p.startswith(path + "/")]
        if not matched:
            raise ValueError(f"未找到文件或目录：{path}")

        if operation.op == "move":
            destination = validate_path(operation.destination or "")
            if destination.startswith(path + "/"):
                raise ValueError("不能把目录移动到它自己的子目录中")
            moved = {destination + p[len(path) :]: result[p] for p in matched}
            if any(p in result and p not in matched for p in moved):
                raise ValueError("移动的目标位置已存在同名文件")
            for p in matched:
                del result[p]
            result.update({p: {**f, "path": p} for p, f in moved.items()})
        else:
            for p in matched:
                del result[p]

    return validate_files(list(result.values()), files)


def frontmatter(content: str) -> dict:
    match = re.match(
        r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", content, re.DOTALL
    )
    if not match:
        return {}
    try:
        value = yaml.safe_load(match.group(1))
        return value if isinstance(value, dict) else {}
    except yaml.YAMLError:
        return {}


####################
# What the model sees
####################


def skill_content_page(
    content: str, offset: int = 0, max_chars: int = SKILL_CONTENT_MAX_CHARS
) -> dict:
    offset = max(0, offset)
    end = offset + min(SKILL_CONTENT_MAX_CHARS, max(1, max_chars))
    return {
        "content": content[offset:end],
        "next_offset": end if end < len(content) else None,
    }


def bounded_skill_manifest(
    entries: list, field: str = "files", max_chars: int = SKILL_MANIFEST_MAX_CHARS
) -> dict:
    """Cap a file listing so a skill with hundreds of files cannot flood the context."""
    bounded, size = [], 2  # the JSON array brackets
    for entry in entries[:SKILL_MANIFEST_MAX_ENTRIES]:
        entry_size = len(json.dumps(entry, ensure_ascii=False)) + (2 if bounded else 0)
        if size + entry_size > max_chars:
            break
        bounded.append(entry)
        size += entry_size

    result = {field: bounded}
    if len(bounded) < len(entries):
        result["notice"] = (
            f"{len(entries) - len(bounded)} more supporting files omitted; "
            "use grep_skill_files to locate them."
        )
    return result


def terminal_skill_hint(directory: str, resources: list[str]) -> str:
    """What to tell the model about a skill whose files are on the chat's terminal."""
    listing = bounded_skill_manifest(resources)
    hint = (
        f"本技能的全部文件已放在终端的目录 {directory} 中"
        "（说明里提到的技能目录和相对路径都以它为准）。"
        "请用终端工具直接读取其中的文件、运行其中的脚本（例如 run_command）。"
        "不要修改该目录里的文件；工作中产生的文件请写到当前工作目录。\n"
        "目录内的附属文件：\n" + "\n".join(listing["files"])
    )
    if listing.get("notice"):
        hint += "\n" + listing["notice"]
    return hint


def skill_context_block(
    skill_id: str,
    name: str,
    content: str,
    resources: list[str],
    tools_enabled: bool,
    directory: Optional[str] = None,
) -> str:
    """The system-message block for a skill the user attached to the chat.

    A skill that is only SKILL.md renders exactly as before multi-file skills.
    Otherwise the model is told where the supporting files are: in ``directory``
    on the chat's terminal when they were copied there, else behind the skill
    tools, or out of reach when those tools are not available to it.
    """
    if not resources:
        return f'<skill name="{name}">\n{content}\n</skill>'

    if directory:
        hint = "\n\n" + terminal_skill_hint(directory, resources)
    elif tools_enabled:
        listing = bounded_skill_manifest(resources)
        hint = (
            "\n\n本技能的附属文件（需要时调用 read_skill_file 读取、"
            f'调用 grep_skill_files 检索，skill 参数填 "{skill_id}"）：\n'
            + "\n".join(listing["files"])
        )
        if listing.get("notice"):
            hint += "\n" + listing["notice"]
    else:
        hint = (
            "\n\n本技能还带有附属文件，但当前模型未启用原生函数调用与内置工具，"
            "无法读取这些文件。"
        )

    return f'<skill name="{name}" id="{skill_id}">\n{content}{hint}\n</skill>'


def grep_skill_content(
    files: list[dict],
    pattern: str,
    case_insensitive: bool = True,
    max_results: int = 10,
) -> dict:
    """Matching lines across a skill's text files, SKILL.md first."""
    from open_webui.tools.knowledge_fs import build_matcher

    matches, error = build_matcher(pattern, case_insensitive)
    if error:
        raise ValueError(error)

    max_results = min(SKILL_GREP_MAX_RESULTS, max(1, max_results))
    results, total = [], 0

    for file in sorted(files, key=lambda f: (f["path"] != ROOT_FILE, f["path"])):
        if file.get("encoding"):
            continue
        for number, line in enumerate(file["content"].splitlines(), 1):
            if not matches(line):
                continue
            total += 1
            if len(results) < max_results:
                results.append(
                    {
                        "path": file["path"],
                        "line": number,
                        "text": line.strip()[:SKILL_GREP_LINE_MAX_CHARS],
                    }
                )

    return {
        "matches": results,
        "total_matches": total,
        "truncated": total > len(results),
    }


def unified_text_diff(old: str, new: str, fromfile: str, tofile: str) -> list[str]:
    # splitlines copes with a missing final newline and with CRLF.
    old_lines, new_lines = old.splitlines(), new.splitlines()
    if max(len(old_lines), len(new_lines)) > MAX_DIFF_LINES:
        raise ValueError(f"单个版本超过 {MAX_DIFF_LINES} 行，无法对比")
    return list(
        difflib.unified_diff(
            old_lines, new_lines, fromfile=fromfile, tofile=tofile, lineterm=""
        )
    )


####################
# Import / export
####################


def _archive_entry_name(info: zipfile.ZipInfo) -> str:
    """File name of a ZIP entry, repairing names written without the UTF-8 flag.

    Python decodes such names as cp437. Windows Explorer on a Chinese system
    writes them in GBK, and some tools write UTF-8 without setting the flag.
    """
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            raw = name.encode("cp437")
        except UnicodeEncodeError:
            raw = None
        if raw is not None and not raw.isascii():
            for encoding in ("utf-8", "gbk"):
                try:
                    name = raw.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue
    return name.replace("\\", "/")


def is_clutter(path: str) -> bool:
    """Files the operating system or git puts into folders and archives on its own."""
    parts = path.split("/")
    return (
        parts[0] == "__MACOSX"
        or ".git" in parts[:-1]
        or parts[-1] in (".DS_Store", "Thumbs.db", "desktop.ini")
    )


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")


def parse_import(
    data: bytes,
    filename: str,
    *,
    discover_skills: bool = False,
    directory: Optional[str] = None,
) -> list[dict]:
    """Turn an uploaded JSON / ZIP / .skill / Markdown file into skill packages.

    ``discover_skills`` accepts archives that hold other files besides skills
    (a whole repository); ``directory`` narrows such an archive to one folder
    below its single top-level folder.
    """
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError("导入内容不能超过 200 MiB")

    lowered = filename.lower()
    if lowered.endswith(".json"):
        try:
            value = json.loads(data)
        except ValueError:
            raise ValueError(f"不是有效的 JSON 文件：{filename}")
        packages = value if isinstance(value, list) else [value]
    elif lowered.endswith((".zip", ".skill")):
        packages = _packages_from_archive(data, discover_skills, directory)
    elif lowered.endswith(".md"):
        packages = [{"files": [encode_file(ROOT_FILE, data)]}]
    else:
        raise ValueError("仅支持导入 JSON、ZIP、.skill 或 Markdown 文件")

    total = 0
    result = []
    for package in packages:
        if not isinstance(package, dict):
            raise ValueError("导入的每个技能都必须是一个对象")

        if "files" in package:
            if not isinstance(package["files"], list):
                raise ValueError("技能的 files 必须是文件列表")
            files = validate_files(package["files"])
        else:
            content = package.get("content", "")
            if not isinstance(content, str):
                raise ValueError("技能的 content 必须是文本")
            files = validate_files([{"path": ROOT_FILE, "content": content}])

        total += sum(len(file_bytes(f)) for f in files)
        if total > MAX_IMPORT_BYTES:
            raise ValueError("导入内容解码后不能超过 200 MiB")

        fm = frontmatter(root_content(files))
        name = str(package.get("name") or fm.get("name") or "导入的技能")
        skill_id = package.get("id") or _slug(str(fm.get("name") or name))
        description = package.get("description")
        if description is None:
            description = fm.get("description", "")

        result.append(
            {
                "id": str(skill_id or "imported-skill"),
                "name": name,
                "description": str(description or ""),
                "meta": package.get("meta") or {},
                **(
                    {"is_active": bool(package["is_active"])}
                    if "is_active" in package
                    else {}
                ),
                "files": files,
            }
        )
    return result


def _packages_from_archive(
    data: bytes, discover_skills: bool, directory: Optional[str]
) -> list[dict]:
    entries: dict[str, bytes] = {}
    links: list[str] = []
    total = 0

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in archive.infolist():
            path = _archive_entry_name(info).rstrip("/")
            if not path or is_clutter(path):
                continue
            path = validate_path(path)

            mode = info.external_attr >> 16
            special = stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
            if special and not discover_skills:
                raise ValueError("压缩包中不能包含符号链接或特殊文件")
            if info.is_dir():
                continue

            if directory is not None:
                path = path.partition("/")[2]
                if not path or not path.startswith(directory):
                    continue
            if special:
                links.append(path)
                continue
            if path in entries:
                raise ValueError(f"压缩包中存在重复路径：{path}")

            total += info.file_size
            if (
                info.file_size > MAX_FILE_BYTES
                or total > MAX_IMPORT_BYTES
                or len(entries) >= MAX_ARCHIVE_ENTRIES
            ):
                raise ValueError("压缩包超出导入限制（单个文件 10 MiB，总计 200 MiB）")
            if info.flag_bits & 1:
                raise ValueError("不支持加密的压缩包")
            try:
                entries[path] = archive.read(info)
            except NotImplementedError:
                raise ValueError("压缩包使用了不支持的压缩方式")

    roots = (
        [""]
        if ROOT_FILE in entries
        else sorted(
            p[: -len(ROOT_FILE)] for p in entries if p.endswith("/" + ROOT_FILE)
        )
    )
    if not roots:
        raise ValueError("压缩包中没有找到 SKILL.md")
    # A skill nested inside another skill belongs to the outer one.
    roots = [
        root
        for root in roots
        if not any(root != parent and root.startswith(parent) for parent in roots)
    ]
    if any(path.startswith(root) for path in links for root in roots):
        raise ValueError("压缩包中不能包含符号链接或特殊文件")
    if not discover_skills and any(
        not any(p.startswith(root) for root in roots) for p in entries
    ):
        raise ValueError("压缩包中存在不属于任何技能目录的文件")

    return [
        {
            "files": [
                encode_file(p[len(root) :], value)
                for p, value in entries.items()
                if p.startswith(root)
            ]
        }
        for root in roots
    ]


def zip_export(packages: list[dict]) -> bytes:
    """One folder per skill, named after its frontmatter name when that is a slug."""
    output, roots = io.BytesIO(), set()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for package in packages:
            name = frontmatter(root_content(package["files"])).get("name")
            root = (
                name
                if isinstance(name, str)
                and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name)
                else package["id"]
            )
            validate_path(root)
            if root in roots:
                raise ValueError(f"所选技能的导出目录名重复：{root}")
            roots.add(root)
            for file in package["files"]:
                archive.writestr(
                    root + "/" + validate_path(file["path"]), file_bytes(file)
                )
    return output.getvalue()


def skill_import_source(url: str) -> tuple[str, Optional[str]]:
    """Resolve a URL to a download URL, plus the folder to keep for GitHub links."""
    url = url.strip()
    parsed = urlsplit(url)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise ValueError("请使用不含账号密码的 HTTP(S) 链接")
    if parsed.hostname.lower() != "github.com":
        return url, None

    parts = parsed.path.strip("/").split("/")
    if len(parts) < 2 or any(
        not re.fullmatch(r"[\w.-]+", part) or part in (".", "..") for part in parts[:2]
    ):
        raise ValueError("GitHub 仓库链接无效")
    owner, repo = parts[:2]
    repo = repo.removesuffix(".git")
    if not repo:
        raise ValueError("GitHub 仓库链接无效")

    ref, directory = "HEAD", ""
    if len(parts) > 2:
        if parts[2] in ("archive", "releases", "raw"):
            return url, None
        if len(parts) < 4 or parts[2] not in ("tree", "blob"):
            raise ValueError("请使用 GitHub 仓库、技能文件夹或 SKILL.md 的链接")
        # A branch name containing "/" has to be URL-encoded in the link.
        ref = validate_path(unquote(parts[3]))
        path = "/".join(unquote(part) for part in parts[4:])
        if parts[2] == "blob":
            if not path or path.split("/")[-1] != ROOT_FILE:
                raise ValueError("请选择 SKILL.md 文件或技能所在的文件夹")
            path = path.removesuffix(ROOT_FILE).rstrip("/")
        directory = validate_path(path) + "/" if path else ""

    return (
        f"https://codeload.github.com/{owner}/{repo}/zip/{quote(ref, safe='')}",
        directory,
    )


async def load_skill_from_url(url: str) -> list[dict]:
    from open_webui.retrieval.web.utils import validate_url

    url, directory = skill_import_source(url)
    try:
        async with (
            asyncio.timeout(60),
            aiohttp.ClientSession(trust_env=True) as session,
        ):
            for _ in range(6):
                target = urlsplit(url)
                if target.username or target.password:
                    raise ValueError("请使用不含账号密码的链接")
                # Redirects are followed by hand so every hop is validated.
                await asyncio.to_thread(validate_url, url)
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        url = urljoin(url, response.headers.get("Location", ""))
                        continue
                    if response.status != 200:
                        raise ValueError("下载技能失败，请确认链接可以访问")
                    content_type = response.content_type
                    if content_type == "text/html":
                        raise ValueError(
                            "该链接返回的是网页，请使用技能文件或 ZIP/.skill 的下载链接"
                        )

                    data = bytearray()
                    async for chunk in response.content.iter_chunked(64 * 1024):
                        data.extend(chunk)
                        if len(data) > MAX_IMPORT_BYTES:
                            raise ValueError("导入内容不能超过 200 MiB")

                    filename = {
                        "application/json": "skills.json",
                        "text/markdown": ROOT_FILE,
                    }.get(content_type, unquote(urlsplit(url).path))
                    if data.startswith(b"PK"):
                        filename = "skills.zip"
                    return await asyncio.to_thread(
                        parse_import,
                        bytes(data),
                        filename,
                        discover_skills=True,
                        directory=directory,
                    )
            raise ValueError("下载技能时重定向次数过多")
    except (TimeoutError, aiohttp.ClientError):
        raise ValueError("下载技能失败，请稍后重试")
