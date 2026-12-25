"""Loading selected skills on demand (ENABLE_SKILL_LAZY_LOADING).

Runs the real `process_chat_payload` and looks at what the model would be
sent: which skills arrive in full, which are only listed, and whether the
tool for reading a listed skill is offered.
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

PICKED_BODY = "PICKED-SKILL-BODY: always answer in rhyming couplets."
ATTACHED_BODY = "ATTACHED-SKILL-BODY: cite the station id for every reading."


@pytest.fixture()
def lazy_loading(webui_main):
    """Set the admin switch for one test and put it back afterwards."""
    config = webui_main.app.state.config
    original = config.ENABLE_SKILL_LAZY_LOADING

    def _set(value: bool):
        config.ENABLE_SKILL_LAZY_LOADING = value

    yield _set
    config.ENABLE_SKILL_LAZY_LOADING = original


def make_skill(user, name, description, content):
    from open_webui.models.skills import SkillForm, Skills

    skill = Skills.insert_new_skill(
        user.id,
        SkillForm(
            id=f"skill-{uuid.uuid4().hex[:10]}",
            name=name,
            description=description,
            content=content,
        ),
    )
    assert skill is not None
    return skill


def run_payload(webui_main, user, picked, attached, function_calling="native"):
    """What a chat turn with one picked and one model-attached skill sends."""
    from open_webui.utils.middleware import process_chat_payload

    request = SimpleNamespace(
        app=webui_main.app,
        state=SimpleNamespace(),
        cookies={},
        headers={},
        query_params={},
    )
    model = {
        "id": "test-model",
        "name": "Test Model",
        "owned_by": "test",
        "info": {"meta": {"skillIds": [attached.id]}},
    }
    metadata = {
        "user_id": user.id,
        "chat_id": None,
        "message_id": None,
        "session_id": None,
        "params": {"function_calling": function_calling},
        "files": [],
    }
    form_data = {
        "model": "test-model",
        "messages": [{"role": "user", "content": "What is the forecast?"}],
        "skill_ids": [picked.id],
    }

    form_data, metadata, _ = asyncio.run(
        process_chat_payload(request, form_data, user, metadata, model)
    )

    system = "\n".join(
        message["content"]
        for message in form_data["messages"]
        if message["role"] == "system" and isinstance(message["content"], str)
    )
    tool_names = {
        tool.get("function", {}).get("name") for tool in form_data.get("tools") or []
    }
    return system, tool_names, metadata


def section(text, tag):
    # The last one: the base system prompt mentions these tags by name too
    start, end = text.rfind(f"<{tag}>\n"), text.rfind(f"</{tag}>")
    return text[start:end] if start != -1 and end > start else ""


@pytest.fixture()
def skills(webui_main, make_user, monkeypatch):
    monkeypatch.setattr(
        webui_main.app.state,
        "MODELS",
        {"test-model": {"id": "test-model", "name": "Test Model", "owned_by": "test"}},
    )
    user = make_user("admin")
    # Skill names are unique across the instance
    suffix = uuid.uuid4().hex[:6]
    picked = make_skill(user, f"rhymes-{suffix}", "Answer in verse", PICKED_BODY)
    attached = make_skill(
        user, f"stations-{suffix}", "Station conventions", ATTACHED_BODY
    )
    return user, picked, attached


def test_picked_skills_are_sent_in_full_by_default(webui_main, skills, lazy_loading):
    user, picked, attached = skills
    lazy_loading(False)

    system, tool_names, metadata = run_payload(webui_main, user, picked, attached)

    assert PICKED_BODY in system
    assert "<selected_skills>" not in system
    # The model-attached skill is listed, as before, and can be read on demand
    assert ATTACHED_BODY not in system
    assert f"<name>{attached.name}</name>" in section(system, "available_skills")
    assert "view_skill" in tool_names
    assert metadata["skill_ids"] == [picked.id]


def test_picked_skills_are_only_listed_when_loading_on_demand(
    webui_main, skills, lazy_loading
):
    user, picked, attached = skills
    lazy_loading(True)

    system, tool_names, metadata = run_payload(webui_main, user, picked, attached)

    assert PICKED_BODY not in system
    assert ATTACHED_BODY not in system

    selected = section(system, "selected_skills")
    assert f"<name>{picked.name}</name>" in selected
    assert "<description>Answer in verse</description>" in selected
    # The model is told how to get the instructions it was not sent
    assert "view_skill" in selected
    assert attached.name not in selected

    assert f"<name>{attached.name}</name>" in section(system, "available_skills")
    assert picked.name not in section(system, "available_skills")

    assert "view_skill" in tool_names
    # The chat's own selection is unchanged; only how it reaches the model differs
    assert metadata["skill_ids"] == [picked.id]


def test_the_listed_skill_can_then_be_read(webui_main, skills, lazy_loading):
    """The other half of loading on demand: view_skill returns what was left out."""
    import json

    from open_webui.tools.builtin import view_skill

    user, picked, _ = skills
    result = json.loads(
        asyncio.run(
            view_skill(
                picked.name,
                __request__=SimpleNamespace(app=webui_main.app),
                __user__={"id": user.id, "role": user.role},
                __metadata__={},
            )
        )
    )
    assert result["id"] == picked.id
    assert result["content"] == PICKED_BODY


def test_without_the_skill_tools_picked_skills_are_still_sent_in_full(
    webui_main, skills, lazy_loading
):
    """Nothing could read a listed skill without native function calling, so
    the switch must not leave the model without the instructions."""
    user, picked, attached = skills
    lazy_loading(True)

    system, tool_names, _ = run_payload(
        webui_main, user, picked, attached, function_calling="default"
    )

    assert PICKED_BODY in system
    assert "<selected_skills>" not in system
    assert "view_skill" not in tool_names


def test_only_the_skills_of_the_turn_are_loaded(webui_main, skills, lazy_loading):
    """A turn that uses two skills must not load every skill on the instance."""
    from open_webui.models.skills import Skills

    user, picked, attached = skills
    for index in range(5):
        make_skill(user, f"unrelated-{uuid.uuid4().hex[:6]}", "", "UNRELATED " * 200)

    loaded = Skills.get_skills_by_user_id(user.id, "read", ids=[picked.id, attached.id])
    assert sorted(skill.id for skill in loaded) == sorted([picked.id, attached.id])
    assert {skill.content for skill in loaded} == {PICKED_BODY, ATTACHED_BODY}

    # Without ids it is still every skill the user can read
    everything = Skills.get_skills_by_user_id(user.id, "read")
    assert len(everything) >= 7
    assert Skills.get_skills_by_user_id(user.id, "read", ids=[]) == []


def test_another_users_private_skill_is_not_loaded(webui_main, make_user, lazy_loading):
    from open_webui.models.skills import Skills

    owner = make_user("user")
    other = make_user("user")
    private = make_skill(owner, f"private-{uuid.uuid4().hex[:6]}", "", "PRIVATE-BODY")

    assert [s.id for s in Skills.get_skills_by_user_id(owner.id, "read", ids=[private.id])] == [
        private.id
    ]
    assert Skills.get_skills_by_user_id(other.id, "read", ids=[private.id]) == []
