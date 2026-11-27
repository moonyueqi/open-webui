import asyncio

from starlette.requests import Request


def _parent_request(app) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/chat/completions",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 0),
            "server": ("127.0.0.1", 80),
            "scheme": "http",
            "app": app,
        }
    )


def _delegate(main, user, task="Summarise the report", parent_request=None):
    from open_webui.utils import subagents

    return asyncio.run(
        subagents.delegate(
            task,
            "",
            request=parent_request or _parent_request(main.app),
            user_data=user.model_dump(),
            metadata={"model": {"id": "test-model"}, "session_id": "parent-session"},
            parent_chat_id="parent-chat",
            parent_message_id="parent-message",
        )
    )


def test_delegate_waits_for_the_subagent_reply(
    webui_main, make_user, fake_chat_pipeline
):
    """The sub-agent's reply is written after a delay; delegate must return it."""
    fake_chat_pipeline["reply"] = "The report covers three topics."

    result = _delegate(webui_main, make_user("admin"))

    assert result == "The report covers three topics."
    assert fake_chat_pipeline["calls"] == 1


def test_subagent_runs_with_its_parents_credentials(
    webui_main, make_user, fake_chat_pipeline
):
    """Connections set to forward the user's session read it from request.state.token."""
    from fastapi.security import HTTPAuthorizationCredentials

    parent_request = _parent_request(webui_main.app)
    parent_request.state.token = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials="parent-session-token"
    )

    _delegate(webui_main, make_user("admin"), parent_request=parent_request)

    (child_request,) = fake_chat_pipeline["requests"]
    assert child_request is not parent_request
    assert child_request.state.token.credentials == "parent-session-token"


def test_subagent_of_a_request_without_credentials_has_none(
    webui_main, make_user, fake_chat_pipeline
):
    _delegate(webui_main, make_user("admin"))

    (child_request,) = fake_chat_pipeline["requests"]
    assert child_request.state.token is None


def test_ordinary_chat_requests_still_run_in_the_background(
    webui_main, make_user, fake_chat_pipeline
):
    """Only sub-agent runs wait inline; a browser request returns a task id at once."""
    from open_webui.models.chats import ChatForm, Chats
    from open_webui.tasks import tasks

    user = make_user("admin")
    chat = Chats.insert_new_chat(
        user.id,
        ChatForm(
            chat={
                "title": "Ordinary chat",
                "history": {
                    "currentId": "assistant-1",
                    "messages": {
                        "assistant-1": {
                            "id": "assistant-1",
                            "role": "assistant",
                            "content": "",
                        }
                    },
                },
            }
        ),
    )

    async def run():
        response = await webui_main.chat_completion(
            _parent_request(webui_main.app),
            {
                "model": "test-model",
                "messages": [{"role": "user", "content": "hi"}],
                "chat_id": chat.id,
                "id": "assistant-1",
                "session_id": "browser-session",
            },
            user=user,
        )
        early = Chats.get_message_by_id_and_message_id(chat.id, "assistant-1")
        await tasks[response["task_id"]]
        late = Chats.get_message_by_id_and_message_id(chat.id, "assistant-1")
        return response, early, late

    response, early, late = asyncio.run(run())

    assert response["status"] is True
    assert early["content"] == ""
    assert late["content"] == "FAKE REPLY"


def test_delegate_reports_a_failed_subagent_run(
    webui_main, make_user, fake_chat_pipeline
):
    """A failure inside the sub-agent run comes back as an error, not as empty output."""
    fake_chat_pipeline["raise"] = "upstream model unavailable"

    result = _delegate(webui_main, make_user("admin"))

    assert result == "Error: upstream model unavailable"
