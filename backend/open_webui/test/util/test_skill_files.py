"""Multi-file skills: a skill is SKILL.md plus supporting files, with versions.

The package helpers are tested directly; storage, versioning, access checks,
import/export and the model-facing tools are exercised through the HTTP routes
and tool functions against the real app.
"""

import asyncio
import base64
import importlib.util
import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest


SKILL_MD = "---\nname: storm-report\ndescription: Write a storm report.\n---\n# Storm report\n"


# ---------------------------------------------------------------------------
# Package helpers
# ---------------------------------------------------------------------------


def test_validate_files_requires_a_text_skill_md_and_sorts_by_path():
    from open_webui.utils.skill_files import validate_files

    files = validate_files(
        [
            {"path": "scripts/run.py", "content": "print(1)"},
            {"path": "SKILL.md", "content": "# hi"},
        ]
    )
    assert [f["path"] for f in files] == ["SKILL.md", "scripts/run.py"]

    with pytest.raises(ValueError):
        validate_files([{"path": "notes.md", "content": "no root file"}])
    with pytest.raises(ValueError):
        validate_files(
            [{"path": "SKILL.md", "content": "aGk=", "encoding": "base64"}]
        )


@pytest.mark.parametrize(
    "path", ["/abs.md", "../up.md", "a//b.md", "a\\b.md", "c:drive.md", "a/./b.md", ""]
)
def test_validate_files_rejects_unsafe_paths(path):
    from open_webui.utils.skill_files import validate_files

    with pytest.raises(ValueError):
        validate_files(
            [{"path": "SKILL.md", "content": ""}, {"path": path, "content": ""}]
        )


def test_validate_files_rejects_duplicates_and_file_directory_clashes():
    from open_webui.utils.skill_files import validate_files

    root = {"path": "SKILL.md", "content": ""}
    with pytest.raises(ValueError):
        validate_files([root, {"path": "a.md", "content": "1"}, {"path": "a.md", "content": "2"}])
    with pytest.raises(ValueError):
        validate_files([root, {"path": "docs", "content": ""}, {"path": "docs/a.md", "content": ""}])
    with pytest.raises(ValueError):
        validate_files([root, {"path": "bad.bin", "content": "not base64!", "encoding": "base64"}])


def test_validate_files_enforces_the_size_limit_only_for_growth(monkeypatch):
    import open_webui.utils.skill_files as skill_files

    monkeypatch.setattr(skill_files, "MAX_FILE_BYTES", 10)
    root = {"path": "SKILL.md", "content": ""}
    big = {"path": "big.txt", "content": "x" * 20}

    with pytest.raises(ValueError):
        skill_files.validate_files([root, big])
    # A file that was already over the limit can be kept or shrunk, not grown.
    assert skill_files.validate_files([root, big], previous=[root, big])
    with pytest.raises(ValueError):
        skill_files.validate_files(
            [root, {"path": "big.txt", "content": "x" * 21}], previous=[root, big]
        )


def test_apply_operations_put_move_and_delete():
    from open_webui.utils.skill_files import apply_operations

    files = [
        {"path": "SKILL.md", "content": "v1"},
        {"path": "scripts/a.py", "content": "a"},
        {"path": "scripts/lib/b.py", "content": "b"},
        {"path": "old.txt", "content": "old"},
    ]
    result = apply_operations(
        files,
        [
            {"op": "put", "path": "SKILL.md", "content": "v2"},
            {"op": "put", "path": "refs/new.md", "content": "new"},
            {"op": "move", "path": "scripts", "destination": "tools"},
            {"op": "delete", "path": "old.txt"},
        ],
    )
    assert {f["path"]: f["content"] for f in result} == {
        "SKILL.md": "v2",
        "refs/new.md": "new",
        "tools/a.py": "a",
        "tools/lib/b.py": "b",
    }
    # The input list is left untouched.
    assert files[0]["content"] == "v1"


def test_apply_operations_protects_skill_md_and_existing_files():
    from open_webui.utils.skill_files import apply_operations

    files = [
        {"path": "SKILL.md", "content": ""},
        {"path": "a.txt", "content": "a"},
        {"path": "b.txt", "content": "b"},
        {"path": "dir/c.txt", "content": "c"},
    ]
    for operation in (
        {"op": "delete", "path": "SKILL.md"},
        {"op": "move", "path": "SKILL.md", "destination": "README.md"},
        {"op": "move", "path": "a.txt", "destination": "b.txt"},
        {"op": "move", "path": "dir", "destination": "dir/inner"},
        {"op": "delete", "path": "missing.txt"},
        {"op": "put", "path": "x.txt"},
    ):
        with pytest.raises(ValueError):
            apply_operations(files, [operation])


def make_zip(entries: dict) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return output.getvalue()


def test_parse_import_reads_every_skill_folder_of_an_archive():
    from open_webui.utils.skill_files import parse_import

    packages = parse_import(
        make_zip(
            {
                "storm-report/SKILL.md": SKILL_MD,
                "storm-report/scripts/plot.py": "print('plot')",
                "storm-report/assets/logo.png": b"\x89PNG\x00\x01",
                "other/SKILL.md": "# Other",
                "__MACOSX/storm-report/._SKILL.md": "clutter",
                "storm-report/.DS_Store": "clutter",
            }
        ),
        "skills.zip",
    )

    assert [p["id"] for p in packages] == ["imported-skill", "storm-report"]
    storm = packages[1]
    assert storm["name"] == "storm-report"
    assert storm["description"] == "Write a storm report."
    assert [f["path"] for f in storm["files"]] == [
        "SKILL.md",
        "assets/logo.png",
        "scripts/plot.py",
    ]
    logo = storm["files"][1]
    assert logo["encoding"] == "base64"
    assert base64.b64decode(logo["content"]) == b"\x89PNG\x00\x01"


def test_parse_import_rejects_archives_that_are_not_skills():
    from open_webui.utils.skill_files import parse_import

    with pytest.raises(ValueError):
        parse_import(make_zip({"readme.txt": "no skill here"}), "a.zip")
    with pytest.raises(ValueError):
        parse_import(
            make_zip({"skill/SKILL.md": "# ok", "stray.txt": "outside"}), "a.zip"
        )
    with pytest.raises(ValueError):
        parse_import(b"plain text", "notes.txt")
    with pytest.raises(ValueError):
        parse_import(b"{not json", "skills.json")


def test_parse_import_repairs_gbk_file_names_from_windows_archives():
    from open_webui.utils.skill_files import parse_import

    # Windows Explorer on a Chinese system stores names in GBK without the
    # UTF-8 flag; Python then reads them back as cp437.
    class GbkNamedEntry(zipfile.ZipInfo):
        def _encodeFilenameFlags(self):
            return self.filename.encode("gbk"), self.flag_bits

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("skill/SKILL.md", "# ok")
        archive.writestr(GbkNamedEntry("skill/参考资料.md"), "资料")

    with zipfile.ZipFile(io.BytesIO(output.getvalue())) as archive:
        assert "skill/参考资料.md" not in archive.namelist()

    [package] = parse_import(output.getvalue(), "skill.zip")
    assert [f["path"] for f in package["files"]] == ["SKILL.md", "参考资料.md"]


def test_parse_import_accepts_markdown_and_both_json_shapes():
    from open_webui.utils.skill_files import parse_import

    [from_md] = parse_import(SKILL_MD.encode(), "anything.md")
    assert from_md["id"] == "storm-report"
    assert from_md["files"] == [{"path": "SKILL.md", "content": SKILL_MD}]

    # The export of a version before multi-file skills: content only.
    legacy = [{"id": "old", "name": "Old", "content": "# old", "is_active": False}]
    [from_legacy] = parse_import(json.dumps(legacy).encode(), "skills.json")
    assert from_legacy["id"] == "old"
    assert from_legacy["is_active"] is False
    assert from_legacy["files"] == [{"path": "SKILL.md", "content": "# old"}]

    package = {
        "id": "pkg",
        "name": "Pkg",
        "files": [
            {"path": "SKILL.md", "content": "# pkg"},
            {"path": "a/b.txt", "content": "b"},
        ],
    }
    [from_package] = parse_import(json.dumps(package).encode(), "skill.json")
    assert [f["path"] for f in from_package["files"]] == ["SKILL.md", "a/b.txt"]


def test_zip_export_round_trips_through_parse_import():
    from open_webui.utils.skill_files import parse_import, zip_export

    packages = [
        {
            "id": "one",
            "files": [
                {"path": "SKILL.md", "content": SKILL_MD},
                {
                    "path": "data.bin",
                    "content": base64.b64encode(b"\x00\x01\x02").decode(),
                    "encoding": "base64",
                },
            ],
        },
        {"id": "two", "files": [{"path": "SKILL.md", "content": "# two"}]},
    ]
    archive = zip_export(packages)

    with zipfile.ZipFile(io.BytesIO(archive)) as opened:
        # The first skill is filed under its frontmatter name, the second under its id.
        assert sorted(opened.namelist()) == [
            "storm-report/SKILL.md",
            "storm-report/data.bin",
            "two/SKILL.md",
        ]

    imported = parse_import(archive, "skills.zip")
    assert [p["files"] for p in imported] == [p["files"] for p in packages]


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://github.com/acme/skills",
            ("https://codeload.github.com/acme/skills/zip/HEAD", ""),
        ),
        (
            "https://github.com/acme/skills/tree/main/skills/storm",
            ("https://codeload.github.com/acme/skills/zip/main", "skills/storm/"),
        ),
        (
            "https://github.com/acme/skills/blob/v1.0/storm/SKILL.md",
            ("https://codeload.github.com/acme/skills/zip/v1.0", "storm/"),
        ),
        ("https://example.com/storm.skill", ("https://example.com/storm.skill", None)),
    ],
)
def test_skill_import_source_resolves_github_links(url, expected):
    from open_webui.utils.skill_files import skill_import_source

    assert skill_import_source(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/a.zip",
        "https://user:pass@example.com/a.zip",
        "https://github.com/acme",
        "https://github.com/acme/skills/blob/main/README.md",
        "https://github.com/acme/skills/issues/1",
    ],
)
def test_skill_import_source_rejects_unusable_links(url):
    from open_webui.utils.skill_files import skill_import_source

    with pytest.raises(ValueError):
        skill_import_source(url)


def test_skill_context_block_only_changes_for_skills_with_supporting_files():
    from open_webui.utils.skill_files import skill_context_block

    plain = skill_context_block("s1", "Skill", "body", [], True)
    assert plain == '<skill name="Skill">\nbody\n</skill>'

    with_tools = skill_context_block("s1", "Skill", "body", ["scripts/a.py"], True)
    assert with_tools.startswith('<skill name="Skill" id="s1">\nbody')
    assert "scripts/a.py" in with_tools and "read_skill_file" in with_tools

    without_tools = skill_context_block("s1", "Skill", "body", ["scripts/a.py"], False)
    assert "scripts/a.py" not in without_tools
    assert "read_skill_file" not in without_tools


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------


def test_migration_turns_existing_skills_into_single_file_packages(tmp_path):
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = (
        Path(__file__).resolve().parents[2]
        / "migrations"
        / "versions"
        / "d6a8c3f912ab_add_skill_history.py"
    )
    spec = importlib.util.spec_from_file_location("skill_history_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    engine = sa.create_engine(f"sqlite:///{(tmp_path / 'm.db').as_posix()}")
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE skill (id VARCHAR PRIMARY KEY, user_id VARCHAR, name TEXT,"
                " description TEXT, content TEXT, meta JSON, is_active BOOLEAN,"
                " category_id TEXT, updated_at BIGINT, created_at BIGINT)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO skill VALUES ('old', 'u1', 'Old', 'desc', '# old body',"
                " :meta, 1, 'c1', 1700000000, 1600000000)"
            ),
            {"meta": json.dumps({"tags": ["a"]})},
        )
        with Operations.context(MigrationContext.configure(connection)):
            migration.upgrade()

        skill = connection.execute(sa.text("SELECT * FROM skill")).mappings().one()
        entry = (
            connection.execute(sa.text("SELECT * FROM skill_history")).mappings().one()
        )

    files = [{"path": "SKILL.md", "content": "# old body"}]
    assert skill["content"] == "# old body"
    assert skill["category_id"] == "c1"
    assert json.loads(skill["data"]) == {"files": files}
    assert skill["version_id"] == entry["id"]
    assert entry["skill_id"] == "old"
    assert entry["user_id"] == "u1"
    assert entry["created_at"] == 1700000000
    assert json.loads(entry["snapshot"]) == {
        "name": "Old",
        "description": "desc",
        "meta": {"tags": ["a"]},
        "content": "# old body",
        "data": {"files": files},
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(webui_main):
    from fastapi.testclient import TestClient

    # No context manager: the lifespan (background workers) is not needed here.
    return TestClient(webui_main.app)


@pytest.fixture()
def auth():
    from open_webui.utils.auth import create_token

    def _auth(user):
        return {"Authorization": f"Bearer {create_token({'id': user.id})}"}

    return _auth


@pytest.fixture()
def make_category(webui_main):
    from open_webui.models.skill_categories import SkillCategories, SkillCategoryForm

    def _make(user, access_grants=None):
        category = SkillCategories.insert_new_category(
            user.id,
            SkillCategoryForm(
                name=f"cat-{uuid.uuid4().hex[:8]}", access_grants=access_grants or []
            ),
        )
        assert category is not None
        return category

    return _make


def unique_id() -> str:
    return f"skill-{uuid.uuid4().hex[:10]}"


def create_skill(client, headers, category, **fields):
    skill_id = fields.pop("id", None) or unique_id()
    body = {
        "id": skill_id,
        "name": fields.pop("name", None) or f"Skill {skill_id}",
        "description": "desc",
        "category_id": category.id,
        **fields,
    }
    if "content" not in body and "files" not in body:
        body["content"] = "# v1"
    response = client.post("/api/v1/skills/create", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def get_files(client, headers, skill_id, version_id=None):
    params = {"version_id": version_id} if version_id else {}
    response = client.get(
        f"/api/v1/skills/id/{skill_id}/files", params=params, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def get_file(client, headers, skill_id, path, version_id=None):
    params = {"path": path}
    if version_id:
        params["version_id"] = version_id
    return client.get(
        f"/api/v1/skills/id/{skill_id}/files/content", params=params, headers=headers
    )


def get_history(client, headers, skill_id):
    response = client.get(f"/api/v1/skills/id/{skill_id}/history", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def update_skill(client, headers, skill, **fields):
    return client.post(
        f"/api/v1/skills/id/{skill['id']}/update",
        json={"id": skill["id"], "name": skill["name"], **fields},
        headers=headers,
    )


def test_a_content_only_skill_is_a_package_with_one_file(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    skill = create_skill(client, headers, make_category(user), content="# hello")

    assert skill["version_id"]
    files = get_files(client, headers, skill["id"])
    assert files == {
        "version_id": skill["version_id"],
        "files": [{"path": "SKILL.md", "size": 7, "encoding": None}],
    }
    assert get_file(client, headers, skill["id"], "SKILL.md").text == "# hello"

    history = get_history(client, headers, skill["id"])
    assert [entry["id"] for entry in history] == [skill["version_id"]]
    assert history[0]["user"] == {"name": user.name}

    detail = client.get(f"/api/v1/skills/id/{skill['id']}", headers=headers).json()
    assert detail["content"] == "# hello"
    assert detail["version_id"] == skill["version_id"]
    assert detail["write_access"] is True


def test_create_with_files_keeps_text_and_binary_content(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    binary = bytes(range(256))
    skill = create_skill(
        client,
        headers,
        make_category(user),
        files=[
            {"path": "SKILL.md", "content": SKILL_MD},
            {"path": "scripts/plot.py", "content": "print('中文')\n"},
            {
                "path": "assets/data.bin",
                "content": base64.b64encode(binary).decode(),
                "encoding": "base64",
            },
        ],
    )

    files = get_files(client, headers, skill["id"])["files"]
    assert [(f["path"], f["size"], f["encoding"]) for f in files] == [
        ("SKILL.md", len(SKILL_MD.encode()), None),
        ("assets/data.bin", 256, "base64"),
        ("scripts/plot.py", len("print('中文')\n".encode()), None),
    ]

    script = get_file(client, headers, skill["id"], "scripts/plot.py")
    assert script.content.decode() == "print('中文')\n"
    # User content is always served as a download.
    assert script.headers["content-disposition"].startswith("attachment")
    assert script.headers["x-content-type-options"] == "nosniff"
    assert get_file(client, headers, skill["id"], "assets/data.bin").content == binary
    assert get_file(client, headers, skill["id"], "nope.txt").status_code == 404

    # SKILL.md stays available as plain content for the chat pipeline.
    detail = client.get(f"/api/v1/skills/id/{skill['id']}", headers=headers).json()
    assert detail["content"] == SKILL_MD


def test_create_rejects_invalid_packages(client, auth, make_user, make_category):
    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)

    for files in (
        [{"path": "notes.md", "content": "no SKILL.md"}],
        [{"path": "SKILL.md", "content": ""}, {"path": "../x", "content": ""}],
    ):
        response = client.post(
            "/api/v1/skills/create",
            json={
                "id": unique_id(),
                "name": f"n-{uuid.uuid4().hex[:6]}",
                "category_id": category.id,
                "files": files,
            },
            headers=headers,
        )
        assert response.status_code == 400, response.text


def test_saving_file_operations_creates_a_new_version(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    skill = create_skill(
        client,
        headers,
        make_category(user),
        files=[
            {"path": "SKILL.md", "content": "# v1"},
            {"path": "scripts/a.py", "content": "a"},
            {"path": "old.txt", "content": "old"},
        ],
    )
    first_version = skill["version_id"]

    response = update_skill(
        client,
        headers,
        skill,
        expected_version_id=first_version,
        commit_message="restructure",
        operations=[
            {"op": "put", "path": "SKILL.md", "content": "# v2"},
            {"op": "put", "path": "refs/guide.md", "content": "guide"},
            {"op": "delete", "path": "old.txt"},
        ],
    )
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["version_id"] != first_version
    assert updated["content"] == "# v2"

    assert [f["path"] for f in get_files(client, headers, skill["id"])["files"]] == [
        "SKILL.md",
        "refs/guide.md",
        "scripts/a.py",
    ]
    # The first version is still readable, untouched.
    assert [
        f["path"] for f in get_files(client, headers, skill["id"], first_version)["files"]
    ] == ["SKILL.md", "old.txt", "scripts/a.py"]
    assert get_file(client, headers, skill["id"], "SKILL.md", first_version).text == "# v1"

    history = get_history(client, headers, skill["id"])
    assert [(entry["id"], entry["commit_message"]) for entry in history] == [
        (updated["version_id"], "restructure"),
        (first_version, None),
    ]
    assert history[0]["parent_id"] == first_version


def test_a_stale_save_is_refused_instead_of_overwriting(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    skill = create_skill(client, headers, make_category(user))
    stale = skill["version_id"]

    first = update_skill(
        client,
        headers,
        skill,
        expected_version_id=stale,
        operations=[{"op": "put", "path": "SKILL.md", "content": "# first writer"}],
    )
    assert first.status_code == 200, first.text

    second = update_skill(
        client,
        headers,
        skill,
        expected_version_id=stale,
        operations=[{"op": "put", "path": "SKILL.md", "content": "# second writer"}],
    )
    assert second.status_code == 409
    detail = second.json()["detail"]
    assert detail["code"] == "version_conflict"
    assert detail["current_version_id"] == first.json()["version_id"]
    assert get_file(client, headers, skill["id"], "SKILL.md").text == "# first writer"

    # File edits must say which version they were made against.
    unguarded = update_skill(
        client,
        headers,
        skill,
        operations=[{"op": "put", "path": "SKILL.md", "content": "# blind"}],
    )
    assert unguarded.status_code == 400


def test_content_only_update_keeps_supporting_files(
    client, auth, make_user, make_category
):
    """The request shape used before multi-file skills still works."""
    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)
    skill = create_skill(
        client,
        headers,
        category,
        files=[
            {"path": "SKILL.md", "content": "# v1"},
            {"path": "scripts/a.py", "content": "a"},
        ],
    )

    response = update_skill(
        client,
        headers,
        skill,
        description="desc",
        content="# edited",
        is_active=True,
        meta={"tags": []},
        category_id=category.id,
    )
    assert response.status_code == 200, response.text
    assert response.json()["content"] == "# edited"
    assert get_file(client, headers, skill["id"], "SKILL.md").text == "# edited"
    assert get_file(client, headers, skill["id"], "scripts/a.py").text == "a"
    assert len(get_history(client, headers, skill["id"])) == 2


def test_saving_without_changes_does_not_add_a_version(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    skill = create_skill(client, headers, make_category(user), content="# same")

    response = update_skill(
        client,
        headers,
        skill,
        description="desc",
        expected_version_id=skill["version_id"],
        operations=[],
    )
    assert response.status_code == 200, response.text
    assert response.json()["version_id"] == skill["version_id"]
    assert len(get_history(client, headers, skill["id"])) == 1

    # Turning a skill off is not a new version either, and survives later saves.
    off = update_skill(client, headers, skill, is_active=False)
    assert off.json()["is_active"] is False
    assert off.json()["version_id"] == skill["version_id"]
    renamed = update_skill(
        client, headers, {**skill, "name": skill["name"] + " renamed"}
    )
    assert renamed.json()["is_active"] is False
    assert renamed.json()["version_id"] != skill["version_id"]


def make_two_versions(client, headers, category):
    skill = create_skill(
        client,
        headers,
        category,
        files=[
            {"path": "SKILL.md", "content": "line one\nline two\n"},
            {"path": "gone.txt", "content": "gone"},
        ],
    )
    response = update_skill(
        client,
        headers,
        {**skill, "name": skill["name"] + " v2"},
        expected_version_id=skill["version_id"],
        operations=[
            {"op": "put", "path": "SKILL.md", "content": "line one\nline 2\n"},
            {"op": "put", "path": "new.txt", "content": "new"},
            {"op": "delete", "path": "gone.txt"},
        ],
    )
    assert response.status_code == 200, response.text
    return skill, response.json()


def test_switching_back_to_an_earlier_version(client, auth, make_user, make_category):
    user = make_user("admin")
    headers = auth(user)
    first, second = make_two_versions(client, headers, make_category(user))
    url = f"/api/v1/skills/id/{first['id']}/update/version"

    stale = client.post(
        url,
        json={"version_id": first["version_id"], "expected_version_id": "not-current"},
        headers=headers,
    )
    assert stale.status_code == 409
    missing = client.post(
        url,
        json={"version_id": "nope", "expected_version_id": second["version_id"]},
        headers=headers,
    )
    assert missing.status_code == 404

    response = client.post(
        url,
        json={
            "version_id": first["version_id"],
            "expected_version_id": second["version_id"],
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    restored = response.json()
    assert restored["version_id"] == first["version_id"]
    assert restored["name"] == first["name"]
    assert restored["content"] == "line one\nline two\n"
    assert [f["path"] for f in get_files(client, headers, first["id"])["files"]] == [
        "SKILL.md",
        "gone.txt",
    ]
    # Switching versions moves the pointer; it does not write a new version.
    assert len(get_history(client, headers, first["id"])) == 2


def test_comparing_two_versions(client, auth, make_user, make_category):
    user = make_user("admin")
    headers = auth(user)
    first, second = make_two_versions(client, headers, make_category(user))
    params = {"from_id": first["version_id"], "to_id": second["version_id"]}
    base = f"/api/v1/skills/id/{first['id']}/history/diff"

    diff = client.get(base, params=params, headers=headers).json()
    assert diff["metadata"] == {
        "name": {"before": first["name"], "after": second["name"]}
    }
    assert diff["files"] == [
        {"path": "SKILL.md", "status": "modified", "binary": False},
        {"path": "gone.txt", "status": "deleted", "binary": False},
        {"path": "new.txt", "status": "added", "binary": False},
    ]

    file_diff = client.get(
        f"{base}/file", params={**params, "path": "SKILL.md"}, headers=headers
    ).json()
    assert file_diff["binary"] is False
    assert "-line two" in file_diff["diff"] and "+line 2" in file_diff["diff"]

    missing = client.get(
        f"{base}/file", params={**params, "path": "never.txt"}, headers=headers
    )
    assert missing.status_code == 404

    entry = client.get(
        f"/api/v1/skills/id/{first['id']}/history/{first['version_id']}",
        headers=headers,
    ).json()
    assert entry["snapshot"]["name"] == first["name"]
    # File contents are left out of the entry; only the listing is returned.
    assert entry["snapshot"]["data"]["files"] == [
        {"path": "SKILL.md", "size": 18, "encoding": None},
        {"path": "gone.txt", "size": 4, "encoding": None},
    ]


def test_deleting_a_version_relinks_its_children(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    first, second = make_two_versions(client, headers, make_category(user))
    third = update_skill(
        client,
        headers,
        second,
        expected_version_id=second["version_id"],
        operations=[{"op": "put", "path": "SKILL.md", "content": "third"}],
    ).json()
    base = f"/api/v1/skills/id/{first['id']}/history"

    current = client.delete(f"{base}/{third['version_id']}", headers=headers)
    assert current.status_code == 400

    middle = client.delete(f"{base}/{second['version_id']}", headers=headers)
    assert middle.status_code == 200 and middle.json() is True
    assert client.delete(f"{base}/{second['version_id']}", headers=headers).status_code == 404

    history = get_history(client, headers, first["id"])
    assert [(entry["id"], entry["parent_id"]) for entry in history] == [
        (third["version_id"], first["version_id"]),
        (first["version_id"], None),
    ]


def test_clone_copies_the_package_into_the_same_category(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)
    first, second = make_two_versions(client, headers, category)
    clone_id = unique_id()

    response = client.post(
        f"/api/v1/skills/id/{first['id']}/clone",
        json={"id": clone_id, "name": f"Clone {clone_id}"},
        headers=headers,
    )
    assert response.status_code == 200, response.text
    clone = response.json()
    assert clone["category_id"] == category.id
    assert [f["path"] for f in get_files(client, headers, clone_id)["files"]] == [
        "SKILL.md",
        "new.txt",
    ]
    assert len(get_history(client, headers, clone_id)) == 1

    # An earlier version can be cloned too.
    old_clone_id = unique_id()
    response = client.post(
        f"/api/v1/skills/id/{first['id']}/clone",
        json={
            "id": old_clone_id,
            "name": f"Clone {old_clone_id}",
            "version_id": first["version_id"],
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert [f["path"] for f in get_files(client, headers, old_clone_id)["files"]] == [
        "SKILL.md",
        "gone.txt",
    ]


def test_file_access_follows_the_category(client, auth, make_user, make_category):
    owner = make_user("user")
    reader = make_user("user")
    outsider = make_user("user")
    category = make_category(
        owner,
        access_grants=[
            {"principal_type": "user", "principal_id": reader.id, "permission": "read"}
        ],
    )
    skill = create_skill(
        client,
        auth(owner),
        category,
        files=[
            {"path": "SKILL.md", "content": "# v1"},
            {"path": "scripts/a.py", "content": "a"},
        ],
    )
    base = f"/api/v1/skills/id/{skill['id']}"
    version = {"version_id": skill["version_id"], "expected_version_id": skill["version_id"]}

    for path in ("/files", "/files/content?path=SKILL.md", "/history"):
        assert client.get(base + path, headers=auth(reader)).status_code == 200
        assert client.get(base + path, headers=auth(outsider)).status_code == 401

    for user in (reader, outsider):
        headers = auth(user)
        blocked = update_skill(
            client,
            headers,
            skill,
            expected_version_id=skill["version_id"],
            operations=[{"op": "put", "path": "SKILL.md", "content": "# hacked"}],
        )
        assert blocked.status_code == 401
        assert client.post(base + "/update/version", json=version, headers=headers).status_code == 401
        assert (
            client.delete(f"{base}/history/{skill['version_id']}", headers=headers).status_code
            == 401
        )
        # Cloning writes into the category, which neither of them may do.
        clone = client.post(
            base + "/clone",
            json={"id": unique_id(), "name": f"c-{uuid.uuid4().hex[:6]}"},
            headers=headers,
        )
        assert clone.status_code == 401

    assert get_file(client, auth(owner), skill["id"], "SKILL.md").text == "# v1"


def test_listings_do_not_carry_the_file_contents(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)
    skill = create_skill(
        client,
        headers,
        category,
        files=[
            {"path": "SKILL.md", "content": "# v1"},
            {"path": "big.txt", "content": "UNIQUE-PAYLOAD-" * 100},
        ],
    )

    for url in (
        "/api/v1/skills/",
        "/api/v1/skills/list",
        f"/api/v1/skill-categories/{category.id}/skills",
        f"/api/v1/skills/id/{skill['id']}",
    ):
        response = client.get(url, headers=headers)
        assert response.status_code == 200, response.text
        assert skill["id"] in response.text
        assert "UNIQUE-PAYLOAD" not in response.text


def test_a_skill_row_without_package_columns_still_works(
    client, auth, make_user, make_category
):
    """A row written by an instance that predates multi-file skills (content
    only, no version) reads as one SKILL.md and gets its first version on save."""
    from open_webui.internal.db import get_db
    from open_webui.models.skills import Skill

    user = make_user("admin")
    headers = auth(user)
    skill = create_skill(client, headers, make_category(user), content="# legacy")
    with get_db() as db:
        db.query(Skill).filter_by(id=skill["id"]).update(
            {"data": None, "version_id": None}
        )
        db.commit()

    files = get_files(client, headers, skill["id"])
    assert files == {
        "version_id": None,
        "files": [{"path": "SKILL.md", "size": 8, "encoding": None}],
    }
    assert get_file(client, headers, skill["id"], "SKILL.md").text == "# legacy"

    response = update_skill(
        client,
        headers,
        skill,
        operations=[{"op": "put", "path": "notes.txt", "content": "notes"}],
    )
    assert response.status_code == 200, response.text
    assert response.json()["version_id"]
    assert [f["path"] for f in get_files(client, headers, skill["id"])["files"]] == [
        "SKILL.md",
        "notes.txt",
    ]


def test_deleting_a_skill_or_its_category_removes_the_versions(
    client, auth, make_user, make_category
):
    from open_webui.internal.db import get_db
    from open_webui.models.skill_history import SkillHistory

    def version_count(skill_id):
        with get_db() as db:
            return db.query(SkillHistory).filter_by(skill_id=skill_id).count()

    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)
    first, _ = make_two_versions(client, headers, category)
    other = create_skill(client, headers, category)
    assert version_count(first["id"]) == 2

    deleted = client.delete(f"/api/v1/skills/id/{first['id']}/delete", headers=headers)
    assert deleted.status_code == 200 and deleted.json() is True
    assert version_count(first["id"]) == 0

    deleted = client.delete(
        f"/api/v1/skill-categories/{category.id}/delete", headers=headers
    )
    assert deleted.status_code == 200, deleted.text
    assert version_count(other["id"]) == 0


# ---------------------------------------------------------------------------
# Import / export
# ---------------------------------------------------------------------------


def export(client, headers, **params):
    return client.get("/api/v1/skills/export", params=params, headers=headers)


def upload(files: dict):
    return [("files", (name, content)) for name, content in files.items()]


def test_export_formats(client, auth, make_user, make_category):
    user = make_user("admin")
    headers = auth(user)
    first, second = make_two_versions(client, headers, make_category(user))
    skill_id = first["id"]

    package = export(client, headers, format="json", ids=skill_id).json()
    assert package["id"] == skill_id
    assert package["name"] == second["name"]
    assert [f["path"] for f in package["files"]] == ["SKILL.md", "new.txt"]

    old = export(
        client, headers, format="json", ids=skill_id, version_id=first["version_id"]
    ).json()
    assert [f["path"] for f in old["files"]] == ["SKILL.md", "gone.txt"]

    for format in ("skill", "zip"):
        response = export(client, headers, format=format, ids=skill_id)
        assert response.status_code == 200, response.text
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            assert sorted(archive.namelist()) == [
                f"{skill_id}/SKILL.md",
                f"{skill_id}/new.txt",
            ]

    everything = export(client, headers, format="json").json()
    assert skill_id in [p["id"] for p in everything]

    assert export(client, headers, format="skill").status_code == 400
    assert export(client, headers, format="tar", ids=skill_id).status_code == 400
    assert export(client, headers, version_id=first["version_id"]).status_code == 400


def test_import_archive_creates_skills_in_the_chosen_category(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)
    slug = unique_id()
    archive = make_zip(
        {
            f"{slug}/SKILL.md": f"---\nname: {slug}\ndescription: Imported.\n---\n# body\n",
            f"{slug}/scripts/run.py": "print('run')",
            f"{slug}/assets/pixel.bin": b"\x00\xff",
        }
    )

    preview = client.post(
        "/api/v1/skills/import/preview",
        files=upload({"bundle.zip": archive}),
        headers=headers,
    )
    assert preview.status_code == 200, preview.text
    [item] = preview.json()
    assert item["id"] == slug and item["description"] == "Imported."
    assert item["id_taken"] is False and item["can_replace"] is False
    assert [f["path"] for f in item["files"]] == [
        "SKILL.md",
        "assets/pixel.bin",
        "scripts/run.py",
    ]

    response = client.post(
        "/api/v1/skills/import",
        files=upload({"bundle.zip": archive}),
        data={
            "decisions": json.dumps([{"action": "create", "id": slug, "name": slug}]),
            "category_id": category.id,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    assert response.json() == [{"status": "saved", "id": slug}]

    detail = client.get(f"/api/v1/skills/id/{slug}", headers=headers).json()
    assert detail["category_id"] == category.id
    assert detail["description"] == "Imported."
    assert get_file(client, headers, slug, "scripts/run.py").text == "print('run')"
    assert get_file(client, headers, slug, "assets/pixel.bin").content == b"\x00\xff"


def test_import_can_replace_copy_or_skip_an_existing_skill(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)
    other_category = make_category(user)
    existing = create_skill(client, headers, category, content="# original")
    package = {
        "id": existing["id"],
        "name": existing["name"],
        "files": [
            {"path": "SKILL.md", "content": "# replaced"},
            {"path": "extra.txt", "content": "extra"},
        ],
    }
    bundle = {"skills.json": json.dumps([package, package, package])}

    preview = client.post(
        "/api/v1/skills/import/preview", files=upload(bundle), headers=headers
    ).json()
    assert preview[0]["id_taken"] and preview[0]["name_taken"]
    assert preview[0]["can_replace"] is True
    assert preview[0]["expected_version_id"] == existing["version_id"]

    copy_id = unique_id()
    response = client.post(
        "/api/v1/skills/import",
        files=upload(bundle),
        data={
            "decisions": json.dumps(
                [
                    {
                        "action": "replace",
                        "id": existing["id"],
                        "name": existing["name"],
                        "expected_version_id": existing["version_id"],
                    },
                    {"action": "copy", "id": copy_id, "name": f"Copy {copy_id}"},
                    # Same id and name as the existing skill: refused, not overwritten.
                    {"action": "create"},
                ]
            ),
            "category_id": other_category.id,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.text
    results = response.json()
    assert [r["status"] for r in results] == ["saved", "saved", "error"]
    assert results[2]["error"]

    replaced = client.get(f"/api/v1/skills/id/{existing['id']}", headers=headers).json()
    assert replaced["content"] == "# replaced"
    # Replacing saves a new version and leaves the skill where it was.
    assert replaced["category_id"] == category.id
    assert len(get_history(client, headers, existing["id"])) == 2

    copy = client.get(f"/api/v1/skills/id/{copy_id}", headers=headers).json()
    assert copy["category_id"] == other_category.id
    assert get_file(client, headers, copy_id, "extra.txt").text == "extra"


def test_import_folder_upload_groups_files_by_skill(
    client, auth, make_user, make_category
):
    user = make_user("admin")
    headers = auth(user)
    category = make_category(user)
    one, two = unique_id(), unique_id()
    folder = {
        f"picked/{one}/SKILL.md": f"---\nname: {one}\n---\n# one",
        f"picked/{one}/scripts/a.py": "a",
        f"picked/{one}/.DS_Store": "clutter",
        # A folder cloned from git carries its repository along.
        f"picked/{one}/.git/config": "[core]",
        f"picked/.git/HEAD": "ref: refs/heads/main",
        f"picked/{two}/SKILL.md": f"---\nname: {two}\n---\n# two",
    }

    preview = client.post(
        "/api/v1/skills/import/preview", files=upload(folder), headers=headers
    )
    assert preview.status_code == 200, preview.text
    assert {
        item["id"]: [f["path"] for f in item["files"]] for item in preview.json()
    } == {one: ["SKILL.md", "scripts/a.py"], two: ["SKILL.md"]}

    stray = {**folder, "picked/readme.txt": "not part of a skill"}
    assert (
        client.post(
            "/api/v1/skills/import/preview", files=upload(stray), headers=headers
        ).status_code
        == 400
    )


def test_import_needs_write_access_to_the_category_and_one_decision_each(
    client, auth, make_user, make_category
):
    owner = make_user("user")
    reader = make_user("user")
    category = make_category(
        owner,
        access_grants=[
            {"principal_type": "user", "principal_id": reader.id, "permission": "read"}
        ],
    )
    slug = unique_id()
    bundle = {"SKILL.md": f"---\nname: {slug}\n---\n# body"}
    decisions = json.dumps([{"action": "create"}])

    blocked = client.post(
        "/api/v1/skills/import",
        files=upload(bundle),
        data={"decisions": decisions, "category_id": category.id},
        headers=auth(reader),
    )
    assert blocked.status_code == 401

    mismatched = client.post(
        "/api/v1/skills/import",
        files=upload(bundle),
        data={"decisions": "[]", "category_id": category.id},
        headers=auth(owner),
    )
    assert mismatched.status_code == 400

    broken = client.post(
        "/api/v1/skills/import/preview",
        files=upload({"broken.zip": b"PK not really a zip"}),
        headers=auth(owner),
    )
    assert broken.status_code == 400

    saved = client.post(
        "/api/v1/skills/import",
        files=upload(bundle),
        data={"decisions": decisions, "category_id": category.id},
        headers=auth(owner),
    )
    assert saved.json() == [{"status": "saved", "id": slug}]


def test_loading_from_a_url_is_admin_only(client, auth, make_user):
    response = client.post(
        "/api/v1/skills/load/url",
        json={"url": "https://example.com/a.skill"},
        headers=auth(make_user("user")),
    )
    assert response.status_code == 401


# ---------------------------------------------------------------------------
# Model-facing tools
# ---------------------------------------------------------------------------


def call(tool, user, **arguments):
    from types import SimpleNamespace

    result = asyncio.run(
        tool(
            **arguments,
            __request__=SimpleNamespace(),
            __user__={"id": user.id, "role": user.role},
        )
    )
    return json.loads(result)


def test_skill_tools_expose_supporting_files(client, auth, make_user, make_category):
    from open_webui.tools.builtin import grep_skill_files, read_skill_file, view_skill

    owner = make_user("user")
    outsider = make_user("user")
    long_text = "0123456789" * 3000
    skill = create_skill(
        client,
        auth(owner),
        make_category(owner),
        files=[
            {"path": "SKILL.md", "content": "# Storm\nRun scripts/plot.py for the chart.\n"},
            {"path": "scripts/plot.py", "content": "import sys\nprint('Radar chart')\n"},
            {"path": "references/long.txt", "content": long_text},
            {"path": "assets/logo.bin", "content": "AAEC", "encoding": "base64"},
        ],
    )

    # By name, as listed in <available_skills>, and by id.
    for reference in (skill["name"], skill["id"]):
        viewed = call(view_skill, owner, name=reference)
        assert viewed["id"] == skill["id"]
        assert viewed["content"].startswith("# Storm")
        assert viewed["files"] == [
            {"path": "assets/logo.bin", "size": 3, "binary": True},
            {"path": "references/long.txt", "size": 30000},
            {"path": "scripts/plot.py", "size": 32},
        ]

    script = call(read_skill_file, owner, skill=skill["id"], path="scripts/plot.py")
    assert script == {
        "path": "scripts/plot.py",
        "content": "import sys\nprint('Radar chart')\n",
        "next_offset": None,
    }

    # Long files are paged, and a single call never returns more than the cap.
    page = call(read_skill_file, owner, skill=skill["id"], path="references/long.txt")
    assert len(page["content"]) == 10000 and page["next_offset"] == 10000
    rest = call(
        read_skill_file,
        owner,
        skill=skill["id"],
        path="references/long.txt",
        offset=10000,
        max_chars=999999,
    )
    assert len(rest["content"]) == 20000 and rest["next_offset"] is None

    binary = call(read_skill_file, owner, skill=skill["id"], path="assets/logo.bin")
    assert binary["size"] == 3 and "error" in binary
    assert "error" in call(read_skill_file, owner, skill=skill["id"], path="nope.py")

    found = call(grep_skill_files, owner, skill=skill["id"], pattern="radar")
    assert found == {
        "matches": [{"path": "scripts/plot.py", "line": 2, "text": "print('Radar chart')"}],
        "total_matches": 1,
        "truncated": False,
    }
    in_root = call(grep_skill_files, owner, skill=skill["id"], pattern="plot", path="SKILL.md")
    assert [m["path"] for m in in_root["matches"]] == ["SKILL.md"]
    exact = call(
        grep_skill_files, owner, skill=skill["id"], pattern="radar", case_insensitive=False
    )
    assert exact["total_matches"] == 0

    for tool, arguments in (
        (view_skill, {"name": skill["id"]}),
        (read_skill_file, {"skill": skill["id"], "path": "scripts/plot.py"}),
        (grep_skill_files, {"skill": skill["id"], "pattern": "radar"}),
    ):
        assert call(tool, outsider, **arguments) == {"error": "Access denied"}


def test_file_tools_are_offered_only_for_skills_with_supporting_files(
    webui_main, client, auth, make_user, make_category
):
    from types import SimpleNamespace

    from open_webui.utils.tools import get_builtin_tools

    user = make_user("admin")
    skill = create_skill(
        client,
        auth(user),
        make_category(user),
        files=[
            {"path": "SKILL.md", "content": "# s"},
            {"path": "scripts/a.py", "content": "print('a')"},
        ],
    )
    request = SimpleNamespace(app=webui_main.app, state=SimpleNamespace())

    def skill_tools(**extra_params):
        tools = get_builtin_tools(
            request, {"__user__": {"id": user.id, "role": user.role}, **extra_params}
        )
        return {name: tool for name, tool in tools.items() if "skill" in name}

    assert skill_tools() == {}
    # Model-attached skills that are listed by name only: load on demand.
    assert set(skill_tools(__skill_ids__=[skill["id"]])) == {"view_skill"}

    tools = skill_tools(__skill_file_ids__=[skill["id"]])
    assert set(tools) == {"read_skill_file", "grep_skill_files"}

    spec = tools["read_skill_file"]["spec"]
    assert set(spec["parameters"]["properties"]) == {"skill", "path", "offset", "max_chars"}
    assert spec["parameters"]["required"] == ["skill", "path"]
    assert set(tools["grep_skill_files"]["spec"]["parameters"]["required"]) == {
        "skill",
        "pattern",
    }

    # Called the way the chat pipeline calls a tool.
    result = asyncio.run(
        tools["read_skill_file"]["callable"](skill=skill["id"], path="scripts/a.py")
    )
    assert json.loads(result)["content"] == "print('a')"


def test_view_skill_lists_no_files_for_a_single_file_skill(
    client, auth, make_user, make_category
):
    from open_webui.tools.builtin import view_skill

    user = make_user("admin")
    skill = create_skill(client, auth(user), make_category(user), content="# solo")

    assert call(view_skill, user, name=skill["name"]) == {
        "id": skill["id"],
        "name": skill["name"],
        "content": "# solo",
    }

    client.post(f"/api/v1/skills/id/{skill['id']}/toggle", headers=auth(user))
    assert "not found" in call(view_skill, user, name=skill["name"])["error"]
