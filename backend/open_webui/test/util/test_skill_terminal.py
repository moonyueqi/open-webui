"""Copying workspace skills onto a chat's Open Terminal.

The terminal is a small stand-in that implements the file endpoints the sync
uses, the way Open Terminal 0.18 answers them (the same calls were checked
against a real Open Terminal container when this was written).
"""

import asyncio
import base64
import json
from types import SimpleNamespace

import pytest
from aiohttp import web


class FakeTerminal:
    """In-memory Open Terminal: /files/cwd, read, write, upload and delete."""

    def __init__(self, home="/home/user", read_only=("/app",)):
        self.home = home
        # Folders the terminal's user may not write below.
        self.read_only = tuple(read_only)
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.user_ids: set[str] = set()

    def _writable(self, path: str) -> bool:
        return not any(path == root or path.startswith(root + "/") for root in self.read_only)

    async def _cwd(self, request):
        return web.json_response({"cwd": self.home, "home": self.home})

    async def _read(self, request):
        path = request.query["path"]
        if path not in self.files:
            return web.json_response({"detail": "File not found"}, status=404)
        return web.json_response({"path": path, "content": self.files[path].decode()})

    async def _write(self, request):
        body = await request.json()
        if not self._writable(body["path"]):
            return web.json_response({"detail": "Permission denied"}, status=400)
        self.files[body["path"]] = body["content"].encode()
        return web.json_response({"path": body["path"]})

    async def _upload(self, request):
        directory = request.query["directory"]
        if not self._writable(directory):
            return web.json_response({"detail": "Permission denied"}, status=403)
        part = await (await request.multipart()).next()
        assert part.name == "file"
        self.files[f"{directory}/{part.filename}"] = bytes(await part.read())
        return web.json_response({"path": f"{directory}/{part.filename}"})

    async def _delete(self, request):
        path = request.query["path"]
        doomed = [p for p in self.files if p == path or p.startswith(path + "/")]
        if not doomed:
            return web.json_response({"detail": "Path not found"}, status=404)
        for p in doomed:
            del self.files[p]
        return web.json_response({"path": path})

    @web.middleware
    async def _record(self, request, handler):
        assert request.headers.get("Authorization") == "Bearer terminal-key"
        self.user_ids.add(request.headers.get("X-User-Id"))
        self.requests.append(f"{request.method} {request.path}")
        return await handler(request)

    async def start(self) -> str:
        app = web.Application(middlewares=[self._record])
        app.add_routes(
            [
                web.get("/files/cwd", self._cwd),
                web.get("/files/read", self._read),
                web.post("/files/write", self._write),
                web.post("/files/upload", self._upload),
                web.delete("/files/delete", self._delete),
            ]
        )
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    async def stop(self):
        await self._runner.cleanup()

    def tree(self, directory: str) -> dict[str, bytes]:
        """Files below a folder, by their path inside it."""
        prefix = directory + "/"
        return {p[len(prefix) :]: data for p, data in self.files.items() if p.startswith(prefix)}


def make_request(url: str, **connection):
    """A request whose app has one terminal connection configured."""
    config = SimpleNamespace(
        TERMINAL_SERVER_CONNECTIONS=[
            {
                "id": "t1",
                "name": "Terminal",
                "enabled": True,
                "url": url,
                "key": "terminal-key",
                "auth_type": "bearer",
                **connection,
            }
        ]
    )
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(config=config)),
        cookies={},
        state=SimpleNamespace(),
    )


PACKAGE = {
    "id": "storm-report",
    "version_id": "v1",
    "files": [
        {"path": "SKILL.md", "content": "# Storm report\n"},
        {"path": "scripts/plot.py", "content": "print('plot')\n"},
        {"path": "scripts/lib/util.py", "content": "X = 1\n"},
        {"path": "参考/说明.md", "content": "中文\n"},
        {
            "path": "assets/data.bin",
            "content": base64.b64encode(bytes(range(256))).decode(),
            "encoding": "base64",
        },
    ],
}


def run_with_terminal(scenario, **terminal_options):
    """Run ``scenario(terminal, url)`` against a fake terminal."""

    async def main():
        terminal = FakeTerminal(**terminal_options)
        url = await terminal.start()
        try:
            return await scenario(terminal, url)
        finally:
            await terminal.stop()

    return asyncio.run(main())


def test_skill_files_are_copied_into_the_home_skills_folder(webui_main, make_user):
    from open_webui.utils.skill_terminal import sync_skills_to_terminal

    user = make_user("admin")

    async def scenario(terminal, url):
        directories = await sync_skills_to_terminal(
            make_request(url), "t1", user, {}, [PACKAGE]
        )
        assert directories == {"storm-report": "/home/user/.agents/skills/storm-report"}
        assert terminal.tree(directories["storm-report"]) == {
            "SKILL.md": b"# Storm report\n",
            "scripts/plot.py": b"print('plot')\n",
            "scripts/lib/util.py": b"X = 1\n",
            "参考/说明.md": "中文\n".encode(),
            "assets/data.bin": bytes(range(256)),
            ".open-webui-version-v1": b"v1",
        }
        # Every call is made as the chat's user, which is what selects the
        # workspace on a multi-user terminal.
        assert terminal.user_ids == {user.id}

    run_with_terminal(scenario)


def test_an_unchanged_skill_is_not_copied_again(webui_main, make_user):
    from open_webui.utils.skill_terminal import sync_skills_to_terminal

    user = make_user("admin")

    async def scenario(terminal, url):
        request = make_request(url)
        await sync_skills_to_terminal(request, "t1", user, {}, [PACKAGE])
        terminal.requests.clear()

        again = await sync_skills_to_terminal(request, "t1", user, {}, [PACKAGE])
        assert again == {"storm-report": "/home/user/.agents/skills/storm-report"}
        assert not [r for r in terminal.requests if "upload" in r or "delete" in r]

    run_with_terminal(scenario)


def test_a_new_version_replaces_the_folder(webui_main, make_user):
    from open_webui.utils.skill_terminal import sync_skills_to_terminal

    user = make_user("admin")
    updated = {
        "id": "storm-report",
        "version_id": "v2",
        "files": [
            {"path": "SKILL.md", "content": "# Storm report v2\n"},
            {"path": "scripts/plot.py", "content": "print('plot v2')\n"},
        ],
    }

    async def scenario(terminal, url):
        request = make_request(url)
        directories = await sync_skills_to_terminal(request, "t1", user, {}, [PACKAGE])
        await sync_skills_to_terminal(request, "t1", user, {}, [updated])

        # Files the skill no longer has are gone, not left behind.
        assert terminal.tree(directories["storm-report"]) == {
            "SKILL.md": b"# Storm report v2\n",
            "scripts/plot.py": b"print('plot v2')\n",
            ".open-webui-version-v2": b"v2",
        }

    run_with_terminal(scenario)


def test_an_interrupted_copy_is_redone(webui_main, make_user):
    from open_webui.utils.skill_terminal import sync_skills_to_terminal

    user = make_user("admin")

    async def scenario(terminal, url):
        request = make_request(url)
        directories = await sync_skills_to_terminal(request, "t1", user, {}, [PACKAGE])
        directory = directories["storm-report"]
        # As if the copy had stopped halfway: files missing, marker never written.
        del terminal.files[f"{directory}/.open-webui-version-v1"]
        del terminal.files[f"{directory}/scripts/plot.py"]

        await sync_skills_to_terminal(request, "t1", user, {}, [PACKAGE])
        assert terminal.files[f"{directory}/scripts/plot.py"] == b"print('plot')\n"
        assert f"{directory}/.open-webui-version-v1" in terminal.files

    run_with_terminal(scenario)


def test_falls_back_to_tmp_when_home_cannot_be_written(webui_main, make_user):
    """Open Terminal's slim image reports /app as home, which belongs to root."""
    from open_webui.utils.skill_terminal import skill_folder_name, sync_skills_to_terminal

    user = make_user("admin")

    async def scenario(terminal, url):
        directories = await sync_skills_to_terminal(
            make_request(url), "t1", user, {}, [PACKAGE]
        )
        directory = directories["storm-report"]
        # Per user, since /tmp is shared between the users of a terminal.
        assert directory == (
            f"/tmp/open-webui-skills/{skill_folder_name(user.id)}/storm-report"
        )
        assert terminal.tree(directory)["scripts/plot.py"] == b"print('plot')\n"

    run_with_terminal(scenario, home="/app")


def test_skill_ids_become_safe_folder_names(webui_main, make_user):
    from open_webui.utils.skill_terminal import skill_folder_name, sync_skills_to_terminal

    assert skill_folder_name("storm-report") == "storm-report"
    for unsafe in ("../../etc", "a/b", "风场 分析", ".hidden", "x" * 200, ""):
        name = skill_folder_name(unsafe)
        assert name.startswith("skill-") and "/" not in name and ".." not in name
    assert skill_folder_name("a/b") != skill_folder_name("a/c")

    user = make_user("admin")

    async def scenario(terminal, url):
        package = {**PACKAGE, "id": "../../escape"}
        directories = await sync_skills_to_terminal(
            make_request(url), "t1", user, {}, [package]
        )
        assert directories["../../escape"].startswith("/home/user/.agents/skills/skill-")
        assert all(p.startswith("/home/user/.agents/skills/") for p in terminal.files)

    run_with_terminal(scenario)


def test_a_skill_that_cannot_be_copied_is_left_out(webui_main, make_user):
    from open_webui.utils.skill_terminal import sync_skills_to_terminal

    admin = make_user("admin")
    outsider = make_user("user")

    async def scenario(terminal, url):
        # Nowhere to write at all.
        terminal.read_only = ("/home/user", "/tmp")
        assert await sync_skills_to_terminal(make_request(url), "t1", admin, {}, [PACKAGE]) == {}
        terminal.read_only = ()

        # A package the terminal rejects does not take the others down with it.
        broken = {
            "id": "broken",
            "version_id": "v1",
            "files": [{"path": "../outside.txt", "content": "x"}],
        }
        directories = await sync_skills_to_terminal(
            make_request(url), "t1", admin, {}, [broken, PACKAGE]
        )
        assert set(directories) == {"storm-report"}

        # No access to the connection (connections are admin-only until they
        # are shared), an unknown or a disabled one: nothing is sent.
        terminal.requests.clear()
        assert await sync_skills_to_terminal(make_request(url), "t1", outsider, {}, [PACKAGE]) == {}
        assert await sync_skills_to_terminal(make_request(url), "nope", admin, {}, [PACKAGE]) == {}
        disabled = make_request(url, enabled=False)
        assert await sync_skills_to_terminal(disabled, "t1", admin, {}, [PACKAGE]) == {}
        assert terminal.requests == []

        # Shared with the user: copied, into that user's own workspace.
        grant = {"principal_type": "user", "principal_id": outsider.id, "permission": "read"}
        shared = make_request(url, config={"access_grants": [grant]})
        assert set(await sync_skills_to_terminal(shared, "t1", outsider, {}, [PACKAGE])) == {
            "storm-report"
        }
        assert outsider.id in terminal.user_ids

    run_with_terminal(scenario)


def test_an_unreachable_terminal_does_not_fail_the_chat(webui_main, make_user):
    from open_webui.utils.skill_terminal import sync_skills_to_terminal

    user = make_user("admin")
    # Port 9 (discard) is closed on a normal machine: the connection is refused.
    request = make_request("http://127.0.0.1:9")
    assert asyncio.run(sync_skills_to_terminal(request, "t1", user, {}, [PACKAGE])) == {}


def test_the_model_is_pointed_at_the_folder_on_the_terminal(
    webui_main, make_user
):
    from open_webui.models.skill_categories import SkillCategories, SkillCategoryForm
    from open_webui.models.skills import SkillForm, Skills
    from open_webui.tools.builtin import view_skill
    from open_webui.utils.skill_files import skill_context_block

    directory = "/home/user/.agents/skills/storm-report"
    block = skill_context_block(
        "storm-report", "Storm", "body", ["scripts/plot.py"], True, directory
    )
    assert block.startswith('<skill name="Storm" id="storm-report">\nbody')
    assert directory in block and "scripts/plot.py" in block and "run_command" in block
    # The files are on the terminal; the workspace tools are not advertised.
    assert "read_skill_file" not in block

    # A skill the model loads on demand gets the same pointer from view_skill.
    user = make_user("admin")
    category = SkillCategories.insert_new_category(
        user.id, SkillCategoryForm(name=f"cat-{user.id}", access_grants=[])
    )
    skill = Skills.insert_new_skill(
        user.id,
        SkillForm(
            id=f"storm-{user.id}",
            name=f"Storm {user.id}",
            files=PACKAGE["files"],
            category_id=category.id,
        ),
    )

    def view(metadata):
        return json.loads(
            asyncio.run(
                view_skill(
                    name=skill.id,
                    __request__=SimpleNamespace(),
                    __user__={"id": user.id, "role": user.role},
                    __metadata__=metadata,
                )
            )
        )

    on_terminal = view({"skill_directories": {skill.id: directory}})
    assert on_terminal["directory"] == directory
    assert "scripts/plot.py" in on_terminal["note"] and "files" not in on_terminal

    in_workspace = view({"skill_directories": {}})
    assert "directory" not in in_workspace
    assert [f["path"] for f in in_workspace["files"]] == [
        "assets/data.bin",
        "scripts/lib/util.py",
        "scripts/plot.py",
        "参考/说明.md",
    ]
