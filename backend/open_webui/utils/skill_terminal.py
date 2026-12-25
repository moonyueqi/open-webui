"""Put workspace skills onto the chat's terminal, so their scripts can run there.

Workspace skills live in the database and can only be read. When a chat has an
Open Terminal attached, the files of the skills in play are copied into the
terminal user's skill folder (``~/.agents/skills/<skill>/``), where the model
can run them with the terminal's own tools. Nothing is executed by Open WebUI.

The copy is keyed by skill version: a marker file named after the version is
written last, so a folder is reused until the skill is saved again and a copy
that was interrupted is redone.

This is specific to the common branch. Upstream keeps the two kinds of skill
apart (workspace skills are read-only text, terminal skills are put on the
machine by hand).
"""

import asyncio
import hashlib
import json
import logging
import ntpath
import posixpath
import re
from typing import Optional

import aiohttp

from open_webui.utils.skill_files import file_bytes, validate_path

log = logging.getLogger(__name__)

# One of the folders Open Terminal looks for skills in, relative to the home directory.
SKILLS_DIR = ".agents/skills"
# Where skills go when that folder cannot be written. Open Terminal reports the
# directory it was started in as "home" in single-user mode, and in its slim
# image that is /app, which belongs to root.
FALLBACK_DIR = "/tmp/open-webui-skills"
MARKER_PREFIX = ".open-webui-version-"

SYNC_TIMEOUT_SECONDS = 120
REQUEST_TIMEOUT_SECONDS = 30
# The sync runs before every reply of a chat with a terminal attached; a
# terminal that is down must not hold the reply up for long.
CONNECT_TIMEOUT_SECONDS = 5
UPLOAD_CONCURRENCY = 8

# Two chats of one user syncing the same skill at once would delete each
# other's uploads; one sync per (terminal, user, skill) at a time.
_locks: dict[tuple, asyncio.Lock] = {}


def skill_folder_name(skill_id: str) -> str:
    """A folder name for the skill that is safe as a single path segment.

    Skill ids are not restricted to a slug, so anything else is replaced by a
    stable name derived from the id.
    """
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", skill_id) and len(skill_id) <= 100:
        return skill_id
    return "skill-" + hashlib.sha1(skill_id.encode("utf-8")).hexdigest()[:12]


def _join(base: str, *parts: str) -> str:
    """Join onto a path reported by the terminal, which may be a Windows machine."""
    if base.startswith("/"):
        return posixpath.join(base, *parts)
    return ntpath.join(base, *(part.replace("/", "\\") for part in parts))


class _Terminal:
    """The few file endpoints of Open Terminal the sync needs."""

    def __init__(
        self, session: aiohttp.ClientSession, url: str, headers: dict, cookies: dict, ssl
    ):
        self.session = session
        self.url = url.rstrip("/")
        self.options = {"headers": headers, "cookies": cookies, "ssl": ssl}
        # Uploads are multipart; aiohttp sets their content type itself.
        self.upload_options = {
            **self.options,
            "headers": {
                key: value for key, value in headers.items() if key.lower() != "content-type"
            },
        }

    async def home(self) -> Optional[str]:
        async with self.session.get(f"{self.url}/files/cwd", **self.options) as response:
            if response.status != 200:
                return None
            data = await response.json()
            home = data.get("home") if isinstance(data, dict) else None
            return home if isinstance(home, str) and home else None

    async def is_file(self, path: str) -> bool:
        async with self.session.get(
            f"{self.url}/files/read", params={"path": path}, **self.options
        ) as response:
            return response.status == 200

    async def delete(self, path: str) -> None:
        async with self.session.delete(
            f"{self.url}/files/delete", params={"path": path}, **self.options
        ) as response:
            if response.status not in (200, 404):
                raise RuntimeError(f"delete {path}: HTTP {response.status}")

    async def upload(self, directory: str, name: str, data: bytes) -> None:
        # Unquoted, or aiohttp percent-encodes a non-ASCII file name and the
        # terminal saves the file under the encoded name.
        form = aiohttp.FormData(quote_fields=False)
        form.add_field("file", data, filename=name, content_type="application/octet-stream")
        async with self.session.post(
            f"{self.url}/files/upload",
            params={"directory": directory},
            data=form,
            **self.upload_options,
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"upload {name}: HTTP {response.status}")

    async def write(self, path: str, content: str) -> None:
        async with self.session.post(
            f"{self.url}/files/write", json={"path": path, "content": content}, **self.options
        ) as response:
            if response.status != 200:
                raise RuntimeError(f"write {path}: HTTP {response.status}")


async def _skills_base(terminal: _Terminal, home: str, user_id: str) -> Optional[str]:
    """The folder on the terminal that skills can be copied into, or None."""
    candidates = [_join(home, SKILLS_DIR)]
    if home.startswith("/"):
        # Per user: in multi-user mode /tmp is shared between the workspaces.
        candidates.append(posixpath.join(FALLBACK_DIR, skill_folder_name(user_id)))

    for base in candidates:
        try:
            await terminal.write(
                _join(base, ".open-webui"),
                "Skills in this folder are copied here by Open WebUI and replaced "
                "whenever they change there.\n",
            )
            return base
        except RuntimeError:
            continue
    return None


def _version_key(package: dict) -> str:
    """What identifies the content of a skill package on the terminal."""
    if package.get("version_id"):
        return package["version_id"]
    # A row without a version (see models.skills._skill_files): go by content.
    digest = hashlib.sha1(json.dumps(package["files"], sort_keys=True).encode("utf-8"))
    return "content-" + digest.hexdigest()[:16]


async def _sync_skill(terminal: _Terminal, base: str, package: dict) -> str:
    """Make the terminal's copy of one skill match the package; returns its folder."""
    files = package["files"]
    version_id = _version_key(package)
    directory = _join(base, skill_folder_name(package["id"]))
    marker = _join(directory, MARKER_PREFIX + version_id)

    if await terminal.is_file(marker):
        return directory

    # Another version (or an interrupted copy) is there: start from nothing, so
    # files removed from the skill do not linger.
    await terminal.delete(directory)

    limit = asyncio.Semaphore(UPLOAD_CONCURRENCY)

    async def upload(file: dict) -> None:
        path = validate_path(file["path"])
        folder, _, name = path.rpartition("/")
        async with limit:
            await terminal.upload(
                _join(directory, folder) if folder else directory, name, file_bytes(file)
            )

    await asyncio.gather(*(upload(file) for file in files))
    await terminal.write(marker, version_id)
    return directory


async def sync_skills_to_terminal(
    request, terminal_id: str, user, extra_params: dict, packages: list[dict]
) -> dict[str, str]:
    """Copy skill packages to the terminal and return ``{skill_id: folder}``.

    A package is ``{"id", "version_id", "files"}``. A skill that could not be
    copied (terminal unreachable, no access, ...) is simply left out: the chat
    goes on and the model can still read that skill's files from the workspace.
    """
    from open_webui.env import AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL
    from open_webui.utils.tools import get_terminal_connection

    if not packages:
        return {}

    resolved = get_terminal_connection(request, terminal_id, user, extra_params)
    if resolved is None:
        return {}
    connection, headers, cookies = resolved
    if not connection.get("enabled", True) or not connection.get("url"):
        return {}

    directories: dict[str, str] = {}
    try:
        async with asyncio.timeout(SYNC_TIMEOUT_SECONDS):
            async with aiohttp.ClientSession(
                trust_env=True,
                timeout=aiohttp.ClientTimeout(
                    total=REQUEST_TIMEOUT_SECONDS, connect=CONNECT_TIMEOUT_SECONDS
                ),
            ) as session:
                terminal = _Terminal(
                    session,
                    connection["url"],
                    headers,
                    cookies,
                    AIOHTTP_CLIENT_SESSION_TOOL_SERVER_SSL,
                )
                home = await terminal.home()
                base = await _skills_base(terminal, home, user.id) if home else None
                if not base:
                    log.warning(
                        f"Terminal {terminal_id} has no folder skills can be copied to"
                    )
                    return {}

                for package in packages:
                    lock = _locks.setdefault(
                        (terminal_id, user.id, package["id"]), asyncio.Lock()
                    )
                    try:
                        async with lock:
                            directories[package["id"]] = await _sync_skill(
                                terminal, base, package
                            )
                    except (RuntimeError, ValueError, aiohttp.ClientError) as e:
                        log.warning(
                            f"Could not copy skill {package['id']} to terminal {terminal_id}: {e}"
                        )
    except (TimeoutError, aiohttp.ClientError) as e:
        log.warning(f"Skill sync to terminal {terminal_id} stopped: {type(e).__name__}: {e}")

    return directories
