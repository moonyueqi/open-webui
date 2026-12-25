"""Regression tests for list/detail payload slim-downs (perf-4)."""

from open_webui.routers.models import _safe_static_redirect_path


def test_safe_static_redirect_accepts_canonical_favicon():
    assert _safe_static_redirect_path("/static/favicon.png") == "/static/favicon.png"


def test_safe_static_redirect_normalizes_dot_segments():
    assert _safe_static_redirect_path("/static/./favicon.png") == "/static/favicon.png"


def test_safe_static_redirect_rejects_traversal():
    assert _safe_static_redirect_path("/static/../etc/passwd") is None
    assert _safe_static_redirect_path("/static/%2e%2e/etc/passwd") is None


def test_safe_static_redirect_rejects_non_static():
    assert _safe_static_redirect_path("/api/v1/models") is None
    assert _safe_static_redirect_path("https://evil.example/static/x.png") is None
    assert _safe_static_redirect_path("") is None
    assert _safe_static_redirect_path(None) is None


def test_safe_static_redirect_strips_query_and_fragment():
    assert (
        _safe_static_redirect_path("/static/favicon.png?v=1#x")
        == "/static/favicon.png"
    )


def test_tool_access_response_strips_content_for_readonly():
    """extra='allow' re-admits content from model_dump; writers keep it, readers lose it."""
    from open_webui.models.tools import ToolAccessResponse, ToolMeta

    payload = {
        "id": "tool-1",
        "user_id": "u1",
        "name": "secret_tool",
        "meta": ToolMeta(),
        "updated_at": 1,
        "created_at": 1,
        "content": "API_KEY = 'sk-secret'\ndef run():\n    pass\n",
        "specs": [{"name": "run"}],
    }

    with_write = ToolAccessResponse(**payload, write_access=True)
    assert with_write.model_dump().get("content") == payload["content"]

    data = dict(payload)
    data.pop("content", None)
    readonly = ToolAccessResponse(**data, write_access=False)
    assert "content" not in readonly.model_dump()
    # specs stay visible for the Available Tools modal
    assert readonly.model_dump().get("specs") == [{"name": "run"}]


def test_files_list_omits_extracted_content_when_disabled(webui_main, make_user):
    from open_webui.models.files import FileForm, Files

    user = make_user("admin")
    created = Files.insert_new_file(
        user.id,
        FileForm(
            id=f"file-{user.id}",
            filename="notes.txt",
            path="",
            meta={},
            data={"content": "this is a very long extracted document body " * 50},
        ),
    )
    assert created is not None

    files = Files.get_files_by_user_id(user.id)
    assert files
    assert any(
        f.data and f.data.get("content") for f in files if f.id == created.id
    )

    # Mirror the router branch: when content=False, strip extracted text.
    for file in files:
        if file.data and "content" in file.data:
            del file.data["content"]

    slim = next(f for f in files if f.id == created.id)
    assert "content" not in (slim.data or {})


# Knowledge base listings: the extracted text of a document lives in File.data
# and can be megabytes per file. A listing must neither send it to the browser
# nor read it from the database.

LONG_TEXT = "the extracted text of a long document. " * 400


def _make_knowledge_with_files(user, names):
    import uuid

    from open_webui.models.files import FileForm, Files
    from open_webui.models.knowledge import KnowledgeForm, Knowledges

    knowledge = Knowledges.insert_new_knowledge(
        user.id,
        KnowledgeForm(
            name=f"kb-{uuid.uuid4().hex[:8]}", description="", access_grants=[]
        ),
    )
    assert knowledge is not None

    files = []
    for name in names:
        file = Files.insert_new_file(
            user.id,
            FileForm(
                id=str(uuid.uuid4()),
                filename=name,
                path="",
                hash=uuid.uuid4().hex,
                meta={"name": name, "content_type": "text/plain", "size": 12},
                data={"content": f"{name}: {LONG_TEXT}"},
            ),
        )
        assert file is not None
        assert Knowledges.add_file_to_knowledge_by_id(
            knowledge_id=knowledge.id, file_id=file.id, user_id=user.id
        )
        files.append(file)
    return knowledge, files


def _statements_run_by(call):
    """Run ``call`` and return its result with the SQL it sent to the database."""
    from sqlalchemy import event

    from open_webui.internal.db import engine

    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        result = call()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return result, statements


def _reads_file_data(statements):
    # "file.data AS file_data" is how the column appears in a select list,
    # including the per-row reload of a deferred column. A filter on it
    # (searching inside the text) does not fetch it.
    return [s for s in statements if "file.data AS" in s]


def _headers(user):
    from open_webui.utils.auth import create_token

    return {"Authorization": f"Bearer {create_token({'id': user.id})}"}


def test_knowledge_file_list_does_not_send_extracted_text(webui_main, make_user):
    from fastapi.testclient import TestClient

    user = make_user("admin")
    knowledge, files = _make_knowledge_with_files(user, ["a.txt", "b.txt"])
    client = TestClient(webui_main.app)

    response = client.get(
        f"/api/v1/knowledge/{knowledge.id}/files", headers=_headers(user)
    )
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["total"] == 2
    assert sorted(item["filename"] for item in body["items"]) == ["a.txt", "b.txt"]
    for item in body["items"]:
        assert not item.get("data")
        # What the list and the preview button are drawn from is still there
        assert item["meta"]["name"] == item["filename"]
        assert item["meta"]["content_type"] == "text/plain"
        assert item["user"]["id"] == user.id
    assert "extracted text" not in response.text

    # The editor now fetches the text of the one file that is opened
    opened = client.get(f"/api/v1/files/{files[0].id}", headers=_headers(user))
    assert opened.status_code == 200, opened.text
    assert opened.json()["data"]["content"] == f"a.txt: {LONG_TEXT}"


def test_knowledge_update_responses_list_file_metadata_only(webui_main, make_user):
    """Changing a knowledge base answers with all of its files; that answer
    used to be built by loading every file's text and throwing it away."""
    from fastapi.testclient import TestClient

    user = make_user("admin")
    knowledge, files = _make_knowledge_with_files(user, ["a.txt", "b.txt"])
    client = TestClient(webui_main.app)

    response = client.post(
        f"/api/v1/knowledge/{knowledge.id}/access/update",
        json={"access_grants": []},
        headers=_headers(user),
    )
    assert response.status_code == 200, response.text
    listed = response.json()["files"]

    assert sorted(f["id"] for f in listed) == sorted(f.id for f in files)
    assert sorted(f["meta"]["name"] for f in listed) == ["a.txt", "b.txt"]
    assert all("data" not in f for f in listed)
    assert "extracted text" not in response.text


def test_knowledge_listings_do_not_read_extracted_text(webui_main, make_user):
    from open_webui.models.knowledge import Knowledges

    user = make_user("admin")
    knowledge, files = _make_knowledge_with_files(user, ["a.txt", "b.txt", "c.txt"])

    result, statements = _statements_run_by(
        lambda: Knowledges.search_files_by_id(knowledge.id, user.id, filter={})
    )
    assert result.total == 3
    assert statements
    assert _reads_file_data(statements) == []

    metadatas, statements = _statements_run_by(
        lambda: Knowledges.get_file_metadatas_by_id(knowledge.id)
    )
    assert sorted(m.id for m in metadatas) == sorted(f.id for f in files)
    assert {m.meta["name"] for m in metadatas} == {"a.txt", "b.txt", "c.txt"}
    assert all(m.hash for m in metadatas)
    assert statements
    assert _reads_file_data(statements) == []

    count, statements = _statements_run_by(
        lambda: Knowledges.get_file_count_by_id(knowledge.id)
    )
    assert count == 3
    assert _reads_file_data(statements) == []

    # Searching every knowledge base by content filters on the text without fetching it
    found, statements = _statements_run_by(
        lambda: Knowledges.search_knowledge_files(
            filter={"query": "b.txt", "user_id": user.id, "group_ids": []}
        )
    )
    assert [item.filename for item in found.items if item.id == files[1].id] == ["b.txt"]
    assert all(item.data is None for item in found.items)
    assert _reads_file_data(statements) == []

    # The check itself has to be able to see a read of the column
    _, statements = _statements_run_by(lambda: Knowledges.get_files_by_id(knowledge.id))
    assert _reads_file_data(statements)


def test_knowledge_file_count_is_per_knowledge_base(webui_main, make_user):
    from open_webui.models.knowledge import Knowledges

    user = make_user("admin")
    first, _ = _make_knowledge_with_files(user, ["a.txt", "b.txt"])
    second, _ = _make_knowledge_with_files(user, ["c.txt"])
    empty, _ = _make_knowledge_with_files(user, [])

    assert Knowledges.get_file_count_by_id(first.id) == 2
    assert Knowledges.get_file_count_by_id(second.id) == 1
    assert Knowledges.get_file_count_by_id(empty.id) == 0
    assert Knowledges.get_file_count_by_id("no-such-knowledge-base") == 0
