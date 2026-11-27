"""Shared fixtures for tests that need the real FastAPI app.

The app is imported against a throw-away data directory so a test run can
never read or write the developer's real database. The environment has to be
prepared before `open_webui.env` is imported for the first time, which is why
this happens at conftest import time rather than inside a fixture.
"""

import os
import sys
import tempfile
import time
import uuid

import pytest

_ISOLATED_DATA_DIR = None

if "open_webui.env" not in sys.modules:
    _ISOLATED_DATA_DIR = tempfile.mkdtemp(prefix="owui-test-")
    _posix_dir = _ISOLATED_DATA_DIR.replace("\\", "/")
    os.environ["DATA_DIR"] = _ISOLATED_DATA_DIR
    os.environ["DATABASE_URL"] = f"sqlite:///{_posix_dir}/webui.db"
    os.environ["WEBUI_SECRET_KEY"] = "test-secret"
    # Keep the import offline and quiet: no model downloads, no provider calls.
    os.environ["OFFLINE_MODE"] = "true"
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["RAG_EMBEDDING_ENGINE"] = "openai"
    os.environ["ENABLE_OLLAMA_API"] = "false"
    os.environ["ENABLE_OPENAI_API"] = "false"
    os.environ["ENABLE_VERSION_UPDATE_CHECK"] = "false"
    os.environ["ANONYMIZED_TELEMETRY"] = "false"
    os.environ["SCARF_NO_ANALYTICS"] = "true"
    os.environ["DO_NOT_TRACK"] = "true"
    os.environ.pop("REDIS_URL", None)
    os.environ.pop("WEBSOCKET_REDIS_URL", None)


@pytest.fixture(scope="session")
def webui_main():
    """The `open_webui.main` module, bound to the isolated data directory."""
    if _ISOLATED_DATA_DIR is None:
        pytest.skip("open_webui was imported before the isolated test environment")

    import open_webui.env as env

    if os.path.normcase(os.path.abspath(str(env.DATA_DIR))) != os.path.normcase(
        os.path.abspath(_ISOLATED_DATA_DIR)
    ):
        pytest.skip("open_webui is not bound to the isolated test data directory")

    import open_webui.main as main

    return main


@pytest.fixture()
def make_user(webui_main):
    """Create a throw-away user row and return its model."""
    from open_webui.models.users import Users

    def _make(role: str = "user"):
        user_id = f"test-{uuid.uuid4().hex[:12]}"
        return Users.insert_new_user(
            id=user_id,
            name=f"Test {role}",
            email=f"{user_id}@example.com",
            role=role,
        )

    return _make


@pytest.fixture()
def fake_chat_pipeline(webui_main, monkeypatch):
    """Replace the model call with a slow fake that writes a reply to the chat.

    Everything around it — `chat_completion`, its dispatch and `process_chat` —
    stays real, so tests exercise how callers wait for a reply to be finished.
    Mutate the returned dict to change the reply, the delay or to force a failure;
    `requests` collects the request each run was made with.
    """
    from open_webui.models.chats import Chats

    main = webui_main
    state = {
        "reply": "FAKE REPLY",
        "delay": 0.3,
        "raise": None,
        "calls": 0,
        "requests": [],
    }

    async def fake_process_chat_payload(request, form_data, user, metadata, model):
        state["requests"].append(request)
        return form_data, metadata, []

    async def fake_chat_completion_handler(request, form_data, user):
        return {"fake": True}

    def fake_build_chat_response_context(
        request, form_data, user, model, metadata, tasks, events
    ):
        return {"metadata": metadata}

    async def fake_process_chat_response(response, ctx):
        import asyncio

        state["calls"] += 1
        await asyncio.sleep(state["delay"])
        if state["raise"]:
            raise RuntimeError(state["raise"])
        metadata = ctx["metadata"]
        Chats.upsert_message_to_chat_by_id_and_message_id(
            metadata["chat_id"],
            metadata["message_id"],
            {"content": state["reply"], "timestamp": int(time.time())},
        )
        return None

    monkeypatch.setattr(main, "process_chat_payload", fake_process_chat_payload)
    monkeypatch.setattr(main, "chat_completion_handler", fake_chat_completion_handler)
    monkeypatch.setattr(
        main, "build_chat_response_context", fake_build_chat_response_context
    )
    monkeypatch.setattr(main, "process_chat_response", fake_process_chat_response)
    monkeypatch.setattr(
        main.app.state,
        "MODELS",
        {"test-model": {"id": "test-model", "name": "Test Model", "owned_by": "test"}},
    )
    return state
