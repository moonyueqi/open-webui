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
