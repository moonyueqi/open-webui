"""
Automation utilities.

RRULE helpers, worker loop, and execution logic.
Follows the utils/<feature>.py pattern (cf. utils/channels.py, utils/task.py).

Environment:
    AUTOMATION_POLL_INTERVAL  – seconds between polls (default: 10)
"""

import asyncio
import logging
import os
import random
import time
from datetime import datetime, timedelta
from typing import Optional
from uuid import uuid4
from zoneinfo import ZoneInfo

from dateutil.rrule import rruleset, rrulestr
from fastapi import Request
from fastapi.security import HTTPAuthorizationCredentials
from starlette.datastructures import Headers

from open_webui.models.automations import Automations, AutomationRuns, AutomationModel
from open_webui.models.chats import ChatForm, Chats
from open_webui.models.users import Users
from open_webui.utils.access_control import has_permission
from open_webui.utils.auth import create_token
from open_webui.utils.task import prompt_template
from open_webui.internal.db import get_db

log = logging.getLogger(__name__)

AUTOMATION_POLL_INTERVAL = int(os.getenv('AUTOMATION_POLL_INTERVAL', '10'))
AUTOMATION_TOKEN_LIFETIME = timedelta(hours=1)


####################
# RRULE Helpers
####################


_FAST_INTERVAL_UNITS = {
    'MINUTELY': 'minutes',
    'HOURLY': 'hours',
}

# The clock grid MINUTELY/HOURLY rules are aligned to. DAILY (and lower
# frequencies) are intentionally excluded: they have no fixed epoch here
# (dateutil defaults DTSTART to "now" at parse time when omitted), so
# re-anchoring them could change their effective time-of-day. They also have
# few enough occurrences since 2000 that dateutil's walk is already fast.
_INTERVAL_EPOCH = datetime(2000, 1, 1, 0, 0, 0)


def _now(tz: str = None) -> datetime:
    """Naive wall-clock "now" in the user's timezone (server-local without one)."""
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None) if tz else datetime.now()


def _parse_rule(s: str, now: Optional[datetime] = None):
    """Parse RRULE with clock-aligned DTSTART for sub-daily frequencies.

    MINUTELY/HOURLY rules are aligned to a grid that starts at a fixed epoch
    (2000-01-01 00:00) so intervals snap to clock boundaries (e.g. every
    5min = :00, :05, :10).

    dateutil finds the next occurrence by walking every occurrence from
    DTSTART, which from the epoch itself takes seconds (millions of steps for
    a minutely rule). The rule is therefore anchored at the last grid point at
    or before ``now``: the occurrences from there on are identical, and the
    walk is a handful of steps. ``now`` must be the same reference the caller
    then searches from.
    """
    raw = s.replace('RRULE:', '')
    parts = dict(p.split('=', 1) for p in raw.split(';') if '=' in p)
    freq = parts.get('FREQ', '')
    unit = _FAST_INTERVAL_UNITS.get(freq)

    if unit is None:
        return require_positive_interval(rrulestr(s, ignoretz=True))

    dtstart = _INTERVAL_EPOCH
    # COUNT is counted from DTSTART, so a rule using it keeps the epoch anchor
    # (and its existing behaviour); COUNT also bounds how far the walk can go.
    if 'COUNT' not in parts:
        try:
            interval = int(parts.get('INTERVAL', '1'))
        except ValueError:
            interval = 0  # let dateutil report the malformed INTERVAL
        anchor = now or datetime.now()
        if interval > 0 and anchor > _INTERVAL_EPOCH:
            step = timedelta(**{unit: interval})
            dtstart = _INTERVAL_EPOCH + ((anchor - _INTERVAL_EPOCH) // step) * step

    return require_positive_interval(rrulestr(s, dtstart=dtstart, ignoretz=True))


def require_positive_interval(parsed):
    """Reject INTERVAL=0 (or negative) before anything iterates the rule.

    dateutil accepts such a rule but never advances past its first occurrence,
    so asking it for the next one loops forever and takes the server with it.
    """
    rules = parsed._rrule if isinstance(parsed, rruleset) else [parsed]
    if any(rule._interval < 1 for rule in rules):
        raise ValueError('INTERVAL must be a positive integer')
    return parsed


def validate_rrule(s: str, tz: str = None) -> None:
    """Raise ValueError if the RRULE is malformed or exhausted.

    Pass the user's ``tz`` so "exhausted" is judged against the same clock the
    schedule is later run on (see next_run_ns).
    """
    now = _now(tz)
    try:
        rule = _parse_rule(s, now)
    except Exception as e:
        raise ValueError(f'Invalid RRULE: {e}')
    if rule.after(now) is None:
        raise ValueError('RRULE has no future occurrences')


def _fast_interval_after(s: str, now: datetime) -> Optional[datetime]:
    """Closed-form "next occurrence after now" for plain FREQ;INTERVAL rules.

    dateutil's rrule computes .after() by walking every occurrence from
    DTSTART forward. For a bare "every N minutes/hours" rule anchored at a
    fixed epoch (see _parse_rule), that walk gets longer every year (e.g.
    MINUTELY has ~13M+ occurrences to skip past by 2026), which is the
    root cause of automation scheduling taking seconds. Rules using only
    FREQ/INTERVAL have a simple arithmetic next-occurrence, so we
    special-case them here and fall back to dateutil for anything with
    BYDAY/BYHOUR/COUNT/UNTIL/etc.
    """
    raw = s.replace('RRULE:', '')
    parts = dict(p.split('=', 1) for p in raw.split(';') if '=' in p)
    freq = parts.get('FREQ', '')
    unit = _FAST_INTERVAL_UNITS.get(freq)
    if unit is None:
        return None
    if set(parts.keys()) - {'FREQ', 'INTERVAL'}:
        # Has COUNT/UNTIL/BYDAY/BYHOUR/etc — needs real RRULE semantics.
        return None

    try:
        interval = int(parts.get('INTERVAL', '1'))
    except ValueError:
        return None
    if interval <= 0:
        return None

    step = timedelta(**{unit: interval})
    dtstart = _INTERVAL_EPOCH

    if now < dtstart:
        return dtstart

    steps = (now - dtstart) // step + 1
    return dtstart + steps * step


def next_run_ns(s: str, tz: str = None) -> Optional[int]:
    """Next occurrence as epoch nanoseconds, respecting user timezone.

    The anchor is "now" in the user's timezone (or server-local time
    when no tz is given). It is critical that callers pass ``tz`` —
    omitting it causes the RRULE wall-clock match to run against the
    server's local clock, which silently breaks rules with multiple
    same-day occurrences (e.g. BYHOUR=9,14) whenever the server tz
    differs from the user's.
    """
    now_naive = _now(tz)

    dt = _fast_interval_after(s, now_naive)
    if dt is None:
        dt = _parse_rule(s, now_naive).after(now_naive)
    if dt is None:
        return None
    if tz:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return int(dt.timestamp() * 1_000_000_000)


def next_n_runs_ns(s: str, n: int = 5, tz: str = None) -> list[int]:
    """Compute next N occurrences for UI preview.

    Starts from "now" on the user's clock, like next_run_ns, so the preview
    matches what will actually run when the server is in another timezone.
    """
    result = []
    dt = _now(tz)

    fast_next = _fast_interval_after(s, dt)
    if fast_next is not None:
        # Arithmetic fast path handles the whole preview list too — no
        # need to fall back to dateutil's occurrence walk per step.
        for _ in range(n):
            if tz:
                dt_tz = fast_next.replace(tzinfo=ZoneInfo(tz))
                result.append(int(dt_tz.timestamp() * 1_000_000_000))
            else:
                result.append(int(fast_next.timestamp() * 1_000_000_000))
            fast_next = _fast_interval_after(s, fast_next)
        return result

    rule = _parse_rule(s, dt)
    for _ in range(n):
        dt = rule.after(dt)
        if not dt:
            break
        if tz:
            dt_tz = dt.replace(tzinfo=ZoneInfo(tz))
            result.append(int(dt_tz.timestamp() * 1_000_000_000))
        else:
            result.append(int(dt.timestamp() * 1_000_000_000))
    return result


def rrule_interval_seconds(s: str) -> Optional[int]:
    """Approximate interval between recurrences in seconds.

    Returns None for one-shot (COUNT=1) schedules or rules
    with fewer than two future occurrences.
    """
    now = datetime.now()
    rule = _parse_rule(s, now)
    first = rule.after(now)
    if first is None:
        return None
    second = rule.after(first)
    if second is None:
        return None
    return int((second - first).total_seconds())


############################
# Worker Loop
############################


async def automation_worker_loop(app) -> None:
    """Poll for due automations, claim, fire-and-forget execute.

    Runs on every instance. Poll interval is configurable via
    AUTOMATION_POLL_INTERVAL env var (default: 10 seconds).
    """
    log.info(f'Automation worker started (poll interval: {AUTOMATION_POLL_INTERVAL}s)')
    while True:
        try:
            # Nothing is claimed while the feature is switched off; whatever
            # came due in the meantime runs once it is switched back on.
            batch = []
            if app.state.config.ENABLE_AUTOMATIONS:
                with get_db() as db:
                    batch = Automations.claim_due(int(time.time_ns()), limit=10, db=db)
            if batch:
                log.info(f'Claimed {len(batch)} due automation(s)')
            for automation in batch:
                start_automation_run(app, automation)
        except Exception:
            log.exception('Automation worker error')

        # Jitter to spread load across instances
        await asyncio.sleep(AUTOMATION_POLL_INTERVAL + random.uniform(0, 2))


# The event loop only holds weak references to tasks, so a run nobody else
# references can be garbage-collected in the middle of its reply.
_running_runs: set[asyncio.Task] = set()


def start_automation_run(app, automation: AutomationModel) -> asyncio.Task:
    """Run an automation in the background and keep it referenced until it ends."""
    task = asyncio.create_task(execute_automation(app, automation))
    _running_runs.add(task)
    task.add_done_callback(_running_runs.discard)
    return task


async def stop_running_automations(timeout: float = 5.0) -> None:
    """Cancel in-flight runs at shutdown and let them record that they were stopped."""
    running = list(_running_runs)
    for task in running:
        task.cancel()
    if running:
        await asyncio.wait(running, timeout=timeout)


##########################
# Execute
####################


def _build_request(app, token: Optional[str] = None) -> Request:
    """Build a minimal ASGI Request for chat_completion.

    Mirrors the mock-request pattern used in main.py lifespan
    (model pre-fetch, tool server init) for consistency.

    ``token`` stands in for the session token a browser request would carry:
    model connections and tool servers set to forward the user's session read
    it from ``request.state.token``.
    """
    scope = {
        'type': 'http',
        'asgi': {'version': '3.0', 'spec_version': '2.0'},
        'method': 'POST',
        'path': '/api/v1/automations/internal',
        'query_string': b'',
        'headers': Headers({}).raw,
        'client': ('127.0.0.1', 0),
        'server': ('127.0.0.1', 80),
        'scheme': 'http',
        'app': app,
    }
    request = Request(scope)
    # Ensure request.state is initialized with required attributes
    request.state.token = (
        HTTPAuthorizationCredentials(scheme='Bearer', credentials=token) if token else None
    )
    request.state.enable_api_keys = False
    # Have chat_completion return only once the reply is finished, so the run
    # can be recorded with its real outcome.
    request.state.await_completion = True
    return request


def _resolve_model_tool_ids(app, model_id: str) -> list[str]:
    """Read model-attached tool_ids from model config.

    The frontend does this in Chat.svelte (model.info.meta.toolIds).
    The backend never auto-resolves them, so we must do it explicitly.
    """
    models = getattr(app.state, 'MODELS', {})
    model = models.get(model_id, {})
    tool_ids = model.get('info', {}).get('meta', {}).get('toolIds', [])
    return list(tool_ids) if tool_ids else []


def _resolve_model_features(app, model_id: str) -> dict:
    """Read model default features from model config.

    The frontend does this in Chat.svelte (model.info.meta.defaultFeatureIds
    + model.info.meta.capabilities). Enables features like web_search,
    code_interpreter, image_generation when the model has them as defaults
    AND the capability is enabled AND the admin has enabled the feature.
    """
    models = getattr(app.state, 'MODELS', {})
    model = models.get(model_id, {})
    meta = model.get('info', {}).get('meta', {})

    default_feature_ids = meta.get('defaultFeatureIds', [])
    if not default_feature_ids:
        return {}

    capabilities = meta.get('capabilities', {})
    config = app.state.config
    features = {}

    # code_interpreter is excluded: it requires the frontend event emitter
    # and does not work in headless backend execution.
    feature_checks = {
        'web_search': getattr(config, 'ENABLE_WEB_SEARCH', False),
        'image_generation': getattr(config, 'ENABLE_IMAGE_GENERATION', False),
    }

    for feature_id in default_feature_ids:
        if feature_id in feature_checks:
            # Feature must be: in defaultFeatureIds + capability enabled + admin enabled
            if capabilities.get(feature_id) and feature_checks[feature_id]:
                features[feature_id] = True

    return features


def _resolve_model_filter_ids(app, model_id: str) -> list[str]:
    """Read model default filter_ids from model config."""
    models = getattr(app.state, 'MODELS', {})
    model = models.get(model_id, {})
    filter_ids = model.get('info', {}).get('meta', {}).get('defaultFilterIds', [])
    return list(filter_ids) if filter_ids else []


def _resolve_model_skill_ids(app, model_id: str) -> list[str]:
    """Read model-attached skillIds from model config.

    Mirrors the chat path in middleware where model.info.meta.skillIds
    is merged with the request-provided skill_ids.
    """
    models = getattr(app.state, 'MODELS', {})
    model = models.get(model_id, {})
    skill_ids = model.get('info', {}).get('meta', {}).get('skillIds', [])
    return list(skill_ids) if skill_ids else []


async def _set_terminal_cwd(app, server_id: str, user, cwd: str, chat_id: str) -> None:
    """Set the working directory on a terminal server via the proxy.

    Routes through the open-webui terminal proxy endpoint so that
    auth headers, orchestrator policy routing, and X-User-Id are
    handled correctly — same path the frontend uses.
    """
    import aiohttp

    connections = getattr(getattr(app, 'state', None), 'config', None)
    if connections is None:
        return
    connections = getattr(connections, 'TERMINAL_SERVER_CONNECTIONS', None) or []
    connection = next((c for c in connections if c.get('id') == server_id), None)
    if connection is None:
        log.warning(f'Terminal server {server_id} not found for CWD set')
        return

    base_url = (connection.get('url') or '').rstrip('/')
    if not base_url:
        return

    # Build target URL — route through orchestrator policy if configured
    policy_id = connection.get('policy_id')
    if connection.get('server_type') == 'orchestrator' and policy_id:
        target_url = f'{base_url}/p/{policy_id}/files/cwd'
    else:
        target_url = f'{base_url}/files/cwd'

    headers = {'Content-Type': 'application/json', 'X-User-Id': user.id}
    if chat_id:
        headers['X-Session-Id'] = chat_id

    auth_type = connection.get('auth_type', 'bearer')
    if auth_type == 'bearer':
        headers['Authorization'] = f'Bearer {connection.get("key", "")}'

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.post(
                target_url,
                json={'path': cwd},
                headers=headers,
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    log.warning(f'Failed to set terminal CWD to {cwd}: HTTP {resp.status} — {body[:200]}')
    except Exception as e:
        log.warning(f'Failed to set terminal CWD: {e}')


async def execute_automation(app, automation: AutomationModel) -> None:
    """Execute an automation through the full chat completion pipeline.

    Creates a real chat, then calls chat_completion exactly like the frontend:
    session_id + chat_id + message_id → async task → pipeline handles everything
    (filters, model params, knowledge/RAG, tools, DB saves, webhooks).

    Unlike the frontend it waits for the reply to finish, so the run is
    recorded as a success only if the reply was actually produced.
    """
    chat_id = None
    try:
        user = Users.get_user_by_id(automation.user_id)
        if not user:
            _record_run(automation.id, 'error', error='User not found')
            return

        # The owner was allowed to create this automation, but that was then:
        # an account that has since been demoted, deactivated or lost the
        # permission must not keep running it.
        if user.role not in ('user', 'admin') or (
            user.role != 'admin'
            and not has_permission(user.id, 'features.automations', app.state.config.USER_PERMISSIONS)
        ):
            await _finish_run(automation, 'error', error='Owner no longer permitted to run automations')
            return

        prompt = prompt_template(automation.data['prompt'], user)
        model_id = automation.data['model_id']
        terminal_config = automation.data.get('terminal')

        # Generate proper UUIDs for messages (same as frontend)
        user_msg_id = str(uuid4())
        assistant_msg_id = str(uuid4())

        # Create the chat with user message (same structure as frontend)
        chat = Chats.insert_new_chat(
            automation.user_id,
            ChatForm(
                chat={
                    'title': automation.name,
                    'models': [model_id],
                    'history': {
                        'currentId': assistant_msg_id,
                        'messages': {
                            user_msg_id: {
                                'id': user_msg_id,
                                'parentId': None,
                                'role': 'user',
                                'content': prompt,
                                'childrenIds': [assistant_msg_id],
                                'timestamp': int(time.time()),
                                'models': [model_id],
                            },
                            assistant_msg_id: {
                                'id': assistant_msg_id,
                                'parentId': user_msg_id,
                                'role': 'assistant',
                                'content': '',
                                'done': False,
                                'model': model_id,
                                'childrenIds': [],
                                'timestamp': int(time.time()),
                            },
                        },
                    },
                    'messages': [
                        {'role': 'user', 'content': prompt},
                    ],
                    'meta': {'automation_id': automation.id},
                }
            ),
        )

        if not chat:
            _record_run(automation.id, 'error', error='Failed to create chat')
            return

        chat_id = chat.id

        # Notify frontend to refresh chat list
        from open_webui.socket.main import sio

        await sio.emit(
            'events',
            {
                'chat_id': chat.id,
                'message_id': user_msg_id,
                'data': {'type': 'chat:list'},
            },
            room=f'user:{automation.user_id}',
        )

        # Resolve model defaults (frontend does this, backend doesn't)
        # Then merge with user-selected tool_ids / skill_ids from the
        # automation form so a task can use tools/skills regardless of
        # the model's defaults.
        def _merge(*lists):
            seen = set()
            out = []
            for lst in lists:
                for v in lst or []:
                    if v and v not in seen:
                        seen.add(v)
                        out.append(v)
            return out

        tool_ids = _merge(
            _resolve_model_tool_ids(app, model_id),
            automation.data.get('tool_ids') or [],
        )
        skill_ids = _merge(
            _resolve_model_skill_ids(app, model_id),
            automation.data.get('skill_ids') or [],
        )

        features = _resolve_model_features(app, model_id)
        filter_ids = _resolve_model_filter_ids(app, model_id)

        # If a terminal is linked, set the CWD before building the payload
        terminal_id = None
        if terminal_config and terminal_config.get('server_id'):
            terminal_id = terminal_config['server_id']
            cwd = terminal_config.get('cwd')
            if cwd:
                await _set_terminal_cwd(app, terminal_id, user, cwd, chat.id)

        # Build the same payload the frontend sends to /api/chat/completions
        form_data = {
            'model': model_id,
            'messages': [{'role': 'user', 'content': prompt}],
            'stream': True,
            'chat_id': chat.id,
            'id': assistant_msg_id,
            'parent_id': user_msg_id,
            'session_id': f'automation:{automation.id}',
            'background_tasks': {},
        }

        # Mirror the chat input behavior: when "Deep Thinking" is off (the
        # default for automations), explicitly disable reasoning so models
        # that think by default (e.g. Qwen3) don't burn the response budget
        # on hidden thoughts and produce no visible reply.
        # See src/lib/components/chat/Chat.svelte (params merge with
        # `reasoning_effort: 'none', think: false`).
        deep_thinking = bool(automation.data.get('deep_thinking', False))
        if not deep_thinking:
            form_data['params'] = {
                **(form_data.get('params') or {}),
                'reasoning_effort': 'none',
                'think': False,
            }

        if tool_ids:
            form_data['tool_ids'] = tool_ids
        if skill_ids:
            form_data['skill_ids'] = skill_ids
        if features:
            form_data['features'] = features
        if filter_ids:
            form_data['filter_ids'] = filter_ids
        if terminal_id:
            form_data['terminal_id'] = terminal_id

        # Call the full chat completion pipeline (same as POST /api/chat/completions).
        # The handler reference is stored on app.state to avoid circular imports.
        # There is no browser session behind a scheduled run, so it gets a
        # token of its own, valid only for about as long as a run can last.
        token = create_token(
            data={'id': user.id, 'typ': 'automation'},
            expires_delta=AUTOMATION_TOKEN_LIFETIME,
        )
        request = _build_request(app, token=token)
        await app.state.CHAT_COMPLETION_HANDLER(request, form_data, user=user)

        # The pipeline reports a failed reply by writing the error onto the
        # message rather than raising, so read it back before calling it a success.
        reply = Chats.get_message_by_id_and_message_id(chat.id, assistant_msg_id)
        if not reply:
            raise ValueError('Automation reply no longer exists')
        reply_error = reply.get('error')
        if reply_error:
            detail = reply_error.get('content') if isinstance(reply_error, dict) else reply_error
            raise ValueError(str(detail))

        await _finish_run(automation, 'success', chat_id=chat_id)

    except asyncio.CancelledError:
        log.warning(f'Automation {automation.id} was stopped before its reply finished')
        await _finish_run(automation, 'error', chat_id=chat_id, error='Automation run was stopped')
        # A stop requested from the chat only cancels the reply; a cancellation
        # of this task itself (e.g. shutdown) has to keep propagating.
        current = asyncio.current_task()
        if current and current.cancelling():
            raise
    except Exception as e:
        log.exception(f'Automation {automation.id} failed')
        await _finish_run(automation, 'error', chat_id=chat_id, error=str(e)[:4000])


####################
# Internals
####################


async def _finish_run(
    automation: AutomationModel,
    status: str,
    chat_id: str = None,
    error: str = None,
) -> None:
    """Record the run, then tell the owner's open pages about it.

    The record is written first because the pages react to the event by
    re-reading the latest run.
    """
    _record_run(automation.id, status, chat_id=chat_id, error=error)

    try:
        from open_webui.socket.main import sio

        await sio.emit(
            'automation:result',
            {
                'automation_id': automation.id,
                'name': automation.name,
                'chat_id': chat_id,
                'status': status,
            },
            room=f'user:{automation.user_id}',
        )
    except Exception:
        log.debug(f'Failed to notify about automation {automation.id}', exc_info=True)


def _record_run(
    automation_id: str,
    status: str,
    chat_id: str = None,
    error: str = None,
):
    """Insert a run record into automation_run."""
    with get_db() as db:
        AutomationRuns.insert(automation_id, status, chat_id=chat_id, error=error, db=db)
