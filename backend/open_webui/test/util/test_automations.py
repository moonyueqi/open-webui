import asyncio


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
