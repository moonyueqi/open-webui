"""Knowledge base directories: nested folders inside a knowledge base.

Exercised through the HTTP routes against the real app, so routing, access
checks and the sync model layer are all covered together.
"""

import uuid

import pytest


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
def make_knowledge():
    from open_webui.models.knowledge import KnowledgeForm, Knowledges

    def _make(user, access_grants=None):
        knowledge = Knowledges.insert_new_knowledge(
            user.id,
            KnowledgeForm(
                name=f"kb-{uuid.uuid4().hex[:8]}",
                description="",
                access_grants=access_grants or [],
            ),
        )
        assert knowledge is not None
        return knowledge

    return _make


@pytest.fixture()
def make_file():
    from open_webui.models.files import FileForm, Files
    from open_webui.models.knowledge import Knowledges

    def _make(user, knowledge, name, directory_id=None):
        file = Files.insert_new_file(
            user.id,
            FileForm(
                id=str(uuid.uuid4()),
                filename=name,
                path="",
                hash=uuid.uuid4().hex,
                meta={"name": name},
                data={"content": f"content of {name}"},
            ),
        )
        assert file is not None
        link = Knowledges.add_file_to_knowledge_by_id(
            knowledge_id=knowledge.id,
            file_id=file.id,
            user_id=user.id,
            directory_id=directory_id,
        )
        assert link is not None
        assert link.directory_id == directory_id
        return file

    return _make


@pytest.fixture()
def fake_vector_db(monkeypatch):
    """Record vector deletions instead of touching a real vector store."""
    import open_webui.routers.knowledge as knowledge_router

    class FakeVectorDB:
        def __init__(self):
            self.deleted = []
            self.deleted_collections = []

        def delete(self, collection_name, ids=None, filter=None):
            self.deleted.append((collection_name, filter))

        def has_collection(self, collection_name):
            return True

        def delete_collection(self, collection_name):
            self.deleted_collections.append(collection_name)

    fake = FakeVectorDB()
    monkeypatch.setattr(knowledge_router, "VECTOR_DB_CLIENT", fake)
    return fake


def create_dir(client, headers, knowledge_id, name, parent_id=None):
    body = {"name": name}
    if parent_id:
        body["parent_id"] = parent_id
    return client.post(
        f"/api/v1/knowledge/{knowledge_id}/dirs/create", json=body, headers=headers
    )


def list_files(client, headers, knowledge_id, **params):
    response = client.get(
        f"/api/v1/knowledge/{knowledge_id}/files", params=params, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def names(items, key="name"):
    return sorted(item[key] for item in items)


def test_listing_is_scoped_to_one_level_with_breadcrumbs(
    client, auth, make_user, make_knowledge, make_file
):
    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)

    docs = create_dir(client, headers, kb.id, "docs").json()
    guides = create_dir(client, headers, kb.id, "guides", parent_id=docs["id"]).json()
    assert docs["parent_id"] is None
    assert guides["parent_id"] == docs["id"]

    make_file(user, kb, "root.txt")
    make_file(user, kb, "in-docs.txt", directory_id=docs["id"])
    make_file(user, kb, "in-guides.txt", directory_id=guides["id"])

    # An empty directory_id means the root level
    root = list_files(client, headers, kb.id, directory_id="")
    assert names(root["items"], "filename") == ["root.txt"]
    assert names(root["directories"]) == ["docs"]
    assert root["breadcrumbs"] == []
    assert root["total"] == 1

    level1 = list_files(client, headers, kb.id, directory_id=docs["id"])
    assert names(level1["items"], "filename") == ["in-docs.txt"]
    assert names(level1["directories"]) == ["guides"]
    assert [crumb["name"] for crumb in level1["breadcrumbs"]] == ["docs"]

    level2 = list_files(client, headers, kb.id, directory_id=guides["id"])
    assert names(level2["items"], "filename") == ["in-guides.txt"]
    assert level2["directories"] == []
    assert [crumb["name"] for crumb in level2["breadcrumbs"]] == ["docs", "guides"]


def test_listing_without_directory_id_spans_every_directory(
    client, auth, make_user, make_knowledge, make_file
):
    """Callers that predate directories (chat input, built-in tools) omit the parameter."""
    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)

    docs = create_dir(client, headers, kb.id, "docs").json()
    guides = create_dir(client, headers, kb.id, "guides", parent_id=docs["id"]).json()
    make_file(user, kb, "root.txt")
    make_file(user, kb, "deep.txt", directory_id=guides["id"])

    everything = list_files(client, headers, kb.id)
    assert names(everything["items"], "filename") == ["deep.txt", "root.txt"]
    assert everything["total"] == 2
    paths = {item["filename"]: item["directory_path"] for item in everything["items"]}
    assert paths == {"root.txt": "", "deep.txt": "docs/guides"}

    # A search finds files wherever they sit
    found = list_files(client, headers, kb.id, query="deep")
    assert names(found["items"], "filename") == ["deep.txt"]
    assert found["items"][0]["directory_id"] == guides["id"]

    from open_webui.models.knowledge import Knowledges

    # The model-level call used by the built-in tool keeps returning every file
    result = Knowledges.search_files_by_id(kb.id, user.id, filter={"query": None})
    assert result.total == 2


def test_sibling_names_must_be_unique_and_valid(
    client, auth, make_user, make_knowledge
):
    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)

    docs = create_dir(client, headers, kb.id, "  docs  ")
    assert docs.status_code == 200
    assert docs.json()["name"] == "docs"

    # Root level, where the database constraint alone would not catch it
    assert create_dir(client, headers, kb.id, "docs").status_code == 400
    assert create_dir(client, headers, kb.id, "DOCS").status_code == 400

    # The same name is fine under another parent
    nested = create_dir(client, headers, kb.id, "docs", parent_id=docs.json()["id"])
    assert nested.status_code == 200
    again = create_dir(client, headers, kb.id, "docs", parent_id=docs.json()["id"])
    assert again.status_code == 400

    for bad in ["", "   ", "a/b", "a\\b", "x" * 256]:
        assert create_dir(client, headers, kb.id, bad).status_code == 400, bad

    listing = list_files(client, headers, kb.id, directory_id="")
    assert names(listing["directories"]) == ["docs"]


def test_rename_directory(client, auth, make_user, make_knowledge):
    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)

    a = create_dir(client, headers, kb.id, "a").json()
    create_dir(client, headers, kb.id, "b")

    renamed = client.post(
        f"/api/v1/knowledge/{kb.id}/dirs/{a['id']}/update",
        json={"name": "c"},
        headers=headers,
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "c"
    # A rename leaves the parent alone
    assert renamed.json()["parent_id"] is None

    taken = client.post(
        f"/api/v1/knowledge/{kb.id}/dirs/{a['id']}/update",
        json={"name": "b"},
        headers=headers,
    )
    assert taken.status_code == 400

    # Renaming to its own name (or only changing case) is not a conflict
    same = client.post(
        f"/api/v1/knowledge/{kb.id}/dirs/{a['id']}/update",
        json={"name": "C"},
        headers=headers,
    )
    assert same.status_code == 200
    assert same.json()["name"] == "C"


def test_move_directory_rejects_cycles_and_conflicts(
    client, auth, make_user, make_knowledge
):
    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)
    other_kb = make_knowledge(user)

    a = create_dir(client, headers, kb.id, "a").json()
    b = create_dir(client, headers, kb.id, "b", parent_id=a["id"]).json()
    c = create_dir(client, headers, kb.id, "c", parent_id=b["id"]).json()
    foreign = create_dir(client, headers, other_kb.id, "foreign").json()

    def move(dir_id, parent_id):
        return client.post(
            f"/api/v1/knowledge/{kb.id}/dirs/{dir_id}/update",
            json={"parent_id": parent_id},
            headers=headers,
        )

    # Into itself, or into something below it
    assert move(a["id"], a["id"]).status_code == 400
    assert move(a["id"], c["id"]).status_code == 400
    # Into a directory of another knowledge base
    assert move(a["id"], foreign["id"]).status_code == 404
    # A directory of another knowledge base cannot be addressed through this one
    assert move(foreign["id"], None).status_code == 404

    # c moves up to the root
    moved = move(c["id"], None)
    assert moved.status_code == 200
    assert moved.json()["parent_id"] is None
    assert moved.json()["name"] == "c"

    # The former ancestor can now go below it
    assert move(a["id"], c["id"]).status_code == 200
    listing = list_files(client, headers, kb.id, directory_id=b["id"])
    assert [crumb["name"] for crumb in listing["breadcrumbs"]] == ["c", "a", "b"]

    # A move is refused when the destination already has that name
    create_dir(client, headers, kb.id, "b")
    assert move(b["id"], None).status_code == 400


def test_move_file_between_directories(
    client, auth, make_user, make_knowledge, make_file
):
    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)
    other_kb = make_knowledge(user)

    docs = create_dir(client, headers, kb.id, "docs").json()
    foreign = create_dir(client, headers, other_kb.id, "foreign").json()
    file = make_file(user, kb, "a.txt")
    stranger = make_file(user, other_kb, "b.txt")

    def move(file_id, directory_id):
        return client.post(
            f"/api/v1/knowledge/{kb.id}/file/move",
            json={"file_id": file_id, "directory_id": directory_id},
            headers=headers,
        )

    assert move(file.id, docs["id"]).status_code == 200
    assert list_files(client, headers, kb.id, directory_id="")["items"] == []
    inside = list_files(client, headers, kb.id, directory_id=docs["id"])
    assert names(inside["items"], "filename") == ["a.txt"]

    # Back to the root
    assert move(file.id, None).status_code == 200
    root = list_files(client, headers, kb.id, directory_id="")
    assert names(root["items"], "filename") == ["a.txt"]

    # Neither a foreign directory nor a foreign file is accepted
    assert move(file.id, foreign["id"]).status_code == 404
    assert move(stranger.id, docs["id"]).status_code == 404


def test_delete_directory_can_keep_its_files(
    client, auth, make_user, make_knowledge, make_file, fake_vector_db
):
    from open_webui.models.files import Files

    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)

    top = create_dir(client, headers, kb.id, "top").json()
    mid = create_dir(client, headers, kb.id, "mid", parent_id=top["id"]).json()
    low = create_dir(client, headers, kb.id, "low", parent_id=mid["id"]).json()
    in_mid = make_file(user, kb, "in-mid.txt", directory_id=mid["id"])
    in_low = make_file(user, kb, "in-low.txt", directory_id=low["id"])

    response = client.delete(
        f"/api/v1/knowledge/{kb.id}/dirs/{mid['id']}/delete",
        params={"move_files": "true"},
        headers=headers,
    )
    assert response.status_code == 200

    # Files from the whole subtree land in the deleted directory's parent
    parent = list_files(client, headers, kb.id, directory_id=top["id"])
    assert names(parent["items"], "filename") == ["in-low.txt", "in-mid.txt"]
    assert parent["directories"] == []

    # Nothing was removed from the search index or from storage
    assert fake_vector_db.deleted == []
    assert Files.get_file_by_id(in_mid.id) is not None
    assert Files.get_file_by_id(in_low.id) is not None

    from open_webui.models.knowledge import Knowledges

    assert [d.name for d in Knowledges.get_all_directories(kb.id)] == ["top"]


def test_delete_directory_with_its_contents(
    client, auth, make_user, make_knowledge, make_file, fake_vector_db
):
    from open_webui.models.files import Files
    from open_webui.models.knowledge import Knowledges

    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)
    other_kb = make_knowledge(user)

    top = create_dir(client, headers, kb.id, "top").json()
    low = create_dir(client, headers, kb.id, "low", parent_id=top["id"]).json()
    keep = make_file(user, kb, "keep.txt")
    in_top = make_file(user, kb, "in-top.txt", directory_id=top["id"])
    in_low = make_file(user, kb, "in-low.txt", directory_id=low["id"])

    # A file another knowledge base also holds must survive there
    shared = make_file(user, kb, "shared.txt", directory_id=low["id"])
    assert Knowledges.add_file_to_knowledge_by_id(other_kb.id, shared.id, user.id)

    response = client.delete(
        f"/api/v1/knowledge/{kb.id}/dirs/{top['id']}/delete",
        params={"move_files": "false"},
        headers=headers,
    )
    assert response.status_code == 200

    remaining = list_files(client, headers, kb.id)
    assert names(remaining["items"], "filename") == ["keep.txt"]
    assert Knowledges.get_all_directories(kb.id) == []

    # Their text leaves this knowledge base's search index, so it is no longer retrieved
    removed_by_file_id = {
        filter["file_id"]
        for collection, filter in fake_vector_db.deleted
        if collection == kb.id and "file_id" in filter
    }
    assert removed_by_file_id == {in_top.id, in_low.id, shared.id}
    assert all(collection == kb.id for collection, _ in fake_vector_db.deleted)

    assert Files.get_file_by_id(in_top.id) is None
    assert Files.get_file_by_id(in_low.id) is None
    assert Files.get_file_by_id(keep.id) is not None

    # The shared file is only unlinked from this knowledge base
    assert Files.get_file_by_id(shared.id) is not None
    assert Knowledges.has_file(other_kb.id, shared.id)
    assert not Knowledges.has_file(kb.id, shared.id)
    assert f"file-{shared.id}" not in fake_vector_db.deleted_collections
    assert f"file-{in_top.id}" in fake_vector_db.deleted_collections


def test_directories_need_write_access(
    client, auth, make_user, make_knowledge, make_file
):
    owner = make_user("user")
    reader = make_user("user")
    outsider = make_user("user")
    kb = make_knowledge(
        owner,
        access_grants=[
            {"principal_type": "user", "principal_id": reader.id, "permission": "read"}
        ],
    )

    docs = create_dir(client, auth(owner), kb.id, "docs")
    assert docs.status_code == 200
    docs = docs.json()
    file = make_file(owner, kb, "a.txt")

    # A reader can browse the tree but not change it
    listing = list_files(client, auth(reader), kb.id, directory_id="")
    assert names(listing["directories"]) == ["docs"]

    for user in (reader, outsider):
        headers = auth(user)
        assert create_dir(client, headers, kb.id, "nope").status_code == 403
        assert (
            client.post(
                f"/api/v1/knowledge/{kb.id}/dirs/{docs['id']}/update",
                json={"name": "renamed"},
                headers=headers,
            ).status_code
            == 403
        )
        assert (
            client.delete(
                f"/api/v1/knowledge/{kb.id}/dirs/{docs['id']}/delete", headers=headers
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/knowledge/{kb.id}/file/move",
                json={"file_id": file.id, "directory_id": docs["id"]},
                headers=headers,
            ).status_code
            == 403
        )

    assert create_dir(client, auth(owner), "missing-kb", "x").status_code == 404
    assert names(
        list_files(client, auth(owner), kb.id, directory_id="")["directories"]
    ) == ["docs"]


def test_adding_a_file_checks_the_target_directory(
    client, auth, make_user, make_knowledge, make_file
):
    user = make_user("admin")
    headers = auth(user)
    kb = make_knowledge(user)
    other_kb = make_knowledge(user)
    foreign = create_dir(client, headers, other_kb.id, "foreign").json()
    file = make_file(user, other_kb, "a.txt")

    # Refused before any processing happens
    response = client.post(
        f"/api/v1/knowledge/{kb.id}/file/add",
        json={"file_id": file.id, "directory_id": foreign["id"]},
        headers=headers,
    )
    assert response.status_code == 404

    batch = client.post(
        f"/api/v1/knowledge/{kb.id}/files/batch/add",
        json=[{"file_id": file.id, "directory_id": foreign["id"]}],
        headers=headers,
    )
    assert batch.status_code == 404

    from open_webui.models.knowledge import Knowledges

    assert not Knowledges.has_file(kb.id, file.id)


def test_reset_and_delete_remove_the_directory_tree(
    client, auth, make_user, make_knowledge, make_file, fake_vector_db
):
    from open_webui.internal.db import get_db
    from open_webui.models.knowledge import KnowledgeDirectory, Knowledges

    user = make_user("admin")
    headers = auth(user)

    def directory_count(knowledge_id):
        with get_db() as db:
            return (
                db.query(KnowledgeDirectory)
                .filter_by(knowledge_id=knowledge_id)
                .count()
            )

    kb = make_knowledge(user)
    docs = create_dir(client, headers, kb.id, "docs").json()
    create_dir(client, headers, kb.id, "deep", parent_id=docs["id"])
    make_file(user, kb, "a.txt", directory_id=docs["id"])
    assert directory_count(kb.id) == 2

    assert Knowledges.reset_knowledge_by_id(kb.id) is not None
    assert directory_count(kb.id) == 0
    assert list_files(client, headers, kb.id)["total"] == 0

    create_dir(client, headers, kb.id, "again")
    assert directory_count(kb.id) == 1
    assert Knowledges.delete_knowledge_by_id(kb.id) is True
    # Removed explicitly: SQLite does not enforce the ON DELETE CASCADE here
    assert directory_count(kb.id) == 0
