import asyncio

import pytest


def _make_automation(user, rrule: str = "FREQ=DAILY"):
    from open_webui.models.automations import (
        AutomationData,
        AutomationForm,
        Automations,
    )

    return Automations.insert(
        user.id,
        AutomationForm(
            name="Daily digest",
            data=AutomationData(
                prompt="Summarise the news", model_id="test-model", rrule=rrule
            ),
        ),
        next_run_at=None,
    )


def _reply_of(chat_id: str) -> dict:
    from open_webui.models.chats import Chats

    history = Chats.get_chat_by_id(chat_id).chat["history"]
    return history["messages"][history["currentId"]]


def _execute(main, automation):
    """Run the automation and capture what is on record the moment it returns."""
    from open_webui.models.automations import AutomationRuns
    from open_webui.utils.automations import execute_automation

    async def run():
        await execute_automation(main.app, automation)
        latest = AutomationRuns.get_latest(automation.id)
        reply = _reply_of(latest.chat_id) if latest and latest.chat_id else None
        return latest, reply

    return asyncio.run(run())


def test_run_is_recorded_after_the_reply_is_written(
    webui_main, make_user, fake_chat_pipeline
):
    fake_chat_pipeline["reply"] = "Here is today's digest."
    automation = _make_automation(make_user("admin"))

    run, reply = _execute(webui_main, automation)

    assert run.status == "success"
    assert reply["content"] == "Here is today's digest."


def test_failed_reply_is_recorded_as_an_error(
    webui_main, make_user, fake_chat_pipeline
):
    fake_chat_pipeline["raise"] = "upstream model unavailable"
    automation = _make_automation(make_user("admin"))

    run, reply = _execute(webui_main, automation)

    assert run.status == "error"
    assert "upstream model unavailable" in run.error
    # The chat is kept on the run so the failure can be opened from the history.
    assert run.chat_id
    assert reply["error"]["content"] == "upstream model unavailable"


def test_run_carries_a_short_lived_token_for_its_owner(
    webui_main, make_user, fake_chat_pipeline
):
    """Connections set to forward the user's session read it from request.state.token."""
    import time

    from open_webui.utils.auth import decode_token

    owner = make_user("admin")
    automation = _make_automation(owner)

    run, _ = _execute(webui_main, automation)

    assert run.status == "success"
    (request,) = fake_chat_pipeline["requests"]
    assert request.state.token.scheme == "Bearer"
    claims = decode_token(request.state.token.credentials)
    assert claims["id"] == owner.id
    assert 0 < claims["exp"] - time.time() <= 3600


def _set_automations_permission(main, monkeypatch, allowed: bool) -> None:
    import copy

    permissions = copy.deepcopy(main.app.state.config.USER_PERMISSIONS)
    permissions.setdefault("features", {})["automations"] = allowed
    monkeypatch.setattr(main.app.state.config, "USER_PERMISSIONS", permissions)


@pytest.mark.parametrize("role", ["pending", "disabled"])
def test_owner_without_an_active_account_cannot_run(
    webui_main, make_user, fake_chat_pipeline, role
):
    automation = _make_automation(make_user(role))

    run, _ = _execute(webui_main, automation)

    assert run.status == "error"
    assert run.error == "Owner no longer permitted to run automations"
    assert run.chat_id is None
    assert fake_chat_pipeline["calls"] == 0


def test_owner_who_lost_the_permission_cannot_run(
    webui_main, make_user, fake_chat_pipeline, monkeypatch
):
    _set_automations_permission(webui_main, monkeypatch, False)
    automation = _make_automation(make_user("user"))

    run, _ = _execute(webui_main, automation)

    assert run.status == "error"
    assert run.error == "Owner no longer permitted to run automations"
    assert fake_chat_pipeline["calls"] == 0


def test_owner_with_the_permission_still_runs(
    webui_main, make_user, fake_chat_pipeline, monkeypatch
):
    _set_automations_permission(webui_main, monkeypatch, True)
    # Model access is a separate check; it is not what this test is about.
    monkeypatch.setattr(webui_main, "BYPASS_MODEL_ACCESS_CONTROL", True)
    automation = _make_automation(make_user("user"))

    run, reply = _execute(webui_main, automation)

    assert run.status == "success"
    assert reply["content"] == "FAKE REPLY"


def _poll_worker_once(main, automation_id):
    """Let the worker loop do its first poll, then report what it did."""
    from open_webui.models.automations import AutomationRuns, Automations
    from open_webui.utils import automations

    async def run():
        worker = asyncio.create_task(automations.automation_worker_loop(main.app))
        await asyncio.sleep(0.2)
        worker.cancel()
        await asyncio.gather(*automations._running_runs, return_exceptions=True)

    asyncio.run(run())
    return Automations.get_by_id(automation_id), AutomationRuns.get_latest(automation_id)


def _make_due(automation):
    from open_webui.internal.db import get_db
    from open_webui.models.automations import Automation

    with get_db() as db:
        db.get(Automation, automation.id).next_run_at = 1
        db.commit()


def test_worker_runs_due_automations(webui_main, make_user, fake_chat_pipeline):
    automation = _make_automation(make_user("admin"))
    _make_due(automation)

    claimed, run = _poll_worker_once(webui_main, automation.id)

    assert claimed.last_run_at is not None
    assert run.status == "success"


def test_worker_leaves_due_automations_alone_while_the_feature_is_off(
    webui_main, make_user, fake_chat_pipeline, monkeypatch
):
    monkeypatch.setattr(webui_main.app.state.config, "ENABLE_AUTOMATIONS", False)
    automation = _make_automation(make_user("admin"))
    _make_due(automation)

    claimed, run = _poll_worker_once(webui_main, automation.id)

    assert claimed.last_run_at is None
    assert claimed.next_run_at == 1
    assert run is None
    assert fake_chat_pipeline["calls"] == 0


def test_api_is_closed_while_the_feature_is_off(webui_main, make_user, monkeypatch):
    from types import SimpleNamespace

    from fastapi import HTTPException
    from open_webui.routers.automations import check_automations_permission

    request = SimpleNamespace(app=webui_main.app)
    admin = make_user("admin")

    check_automations_permission(request, admin)

    monkeypatch.setattr(webui_main.app.state.config, "ENABLE_AUTOMATIONS", False)
    with pytest.raises(HTTPException) as denied:
        check_automations_permission(request, admin)
    assert denied.value.status_code == 403


def test_background_runs_stay_referenced_until_they_finish(
    webui_main, make_user, fake_chat_pipeline
):
    from open_webui.models.automations import AutomationRuns
    from open_webui.utils import automations

    automation = _make_automation(make_user("admin"))

    async def run():
        task = automations.start_automation_run(webui_main.app, automation)
        held_while_running = task in automations._running_runs
        await task
        await asyncio.sleep(0)
        return held_while_running, task in automations._running_runs

    held_while_running, held_afterwards = asyncio.run(run())

    assert held_while_running is True
    assert held_afterwards is False
    assert AutomationRuns.get_latest(automation.id).status == "success"


def test_shutdown_stops_running_automations_and_records_them(
    webui_main, make_user, fake_chat_pipeline
):
    from open_webui.models.automations import AutomationRuns
    from open_webui.utils import automations

    fake_chat_pipeline["delay"] = 30
    automation = _make_automation(make_user("admin"))

    async def run():
        task = automations.start_automation_run(webui_main.app, automation)
        for _ in range(100):
            if fake_chat_pipeline["calls"]:
                break
            await asyncio.sleep(0.02)
        await automations.stop_running_automations(timeout=3)
        return task

    task = asyncio.run(run())

    assert task.cancelled()
    run_record = AutomationRuns.get_latest(automation.id)
    assert run_record.status == "error"
    assert run_record.chat_id


def test_lifespan_keeps_the_workers_referenced_and_cancels_them_on_shutdown(
    webui_main,
):
    app = webui_main.app

    async def run():
        async with webui_main.lifespan(app):
            workers = [
                app.state.automation_worker_task,
                app.state.calendar_alert_worker_task,
            ]
            await asyncio.sleep(0.05)
            running = [not worker.done() for worker in workers]
        await asyncio.sleep(0.05)
        return running, [worker.cancelled() for worker in workers]

    running, cancelled = asyncio.run(run())

    assert running == [True, True]
    assert cancelled == [True, True]


def test_stopped_run_is_recorded_as_an_error(
    webui_main, make_user, fake_chat_pipeline
):
    """Stopping the automation's chat mid-reply must not be logged as a success."""
    from open_webui.models.automations import AutomationRuns
    from open_webui.tasks import item_tasks, stop_item_tasks
    from open_webui.utils.automations import execute_automation

    fake_chat_pipeline["delay"] = 5
    automation = _make_automation(make_user("admin"))

    async def run():
        known = set(item_tasks)
        execution = asyncio.create_task(execute_automation(webui_main.app, automation))
        for _ in range(100):
            started = set(item_tasks) - known
            if started and fake_chat_pipeline["calls"]:
                break
            await asyncio.sleep(0.02)
        (chat_id,) = started
        await stop_item_tasks(None, chat_id)
        await asyncio.wait_for(execution, timeout=3)
        return AutomationRuns.get_latest(automation.id), chat_id

    run_record, chat_id = asyncio.run(run())

    assert run_record.status == "error"
    assert run_record.chat_id == chat_id
