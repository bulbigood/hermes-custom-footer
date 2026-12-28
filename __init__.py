"""Append stdout from an operator-configured local command to final replies."""

import logging
import os
import selectors
import signal
import subprocess
import time
from collections import OrderedDict
from threading import Lock
from pathlib import Path

from agent.runtime_cwd import resolve_agent_cwd, scope_terminal_cwd, scoped_session_cwd
from gateway.response_filters import is_intentional_silence_response
from tools.approval import get_current_session_key
from tools.terminal_scope import terminal_env
from tools.terminal_tool import get_session_cwd

_LOG = logging.getLogger(__name__)
_MAX_OUTPUT = 16 * 1024


def _effective_body(body):
    if not isinstance(body, dict):
        return {}
    # SDK extras replace entire top-level fields, including reasoning objects.
    extra = body.get('extra_body')
    return {**body, **extra} if isinstance(extra, dict) else body


def _persistent(reasoning, provider, model, api_mode, base_url):
    try:
        from agent.codex_headers import is_official_codex_base_url
        from agent.reasoning_effort import route_supports_persistent_reasoning
    except ImportError:  # Older Hermes releases only expose ordinary effort.
        return False

    if not route_supports_persistent_reasoning(provider, model, api_mode, base_url):
        return False
    oauth = is_official_codex_base_url(base_url) if base_url else provider == 'openai-codex'
    if oauth:
        return reasoning.get('effort') == 'disabled'
    experimental = reasoning.get('experimental')
    return isinstance(experimental, dict) and isinstance(experimental.get('persistent'), dict)


def _effort(body, provider, model, api_mode, base_url):
    thinking = body.get('thinking')
    if isinstance(thinking, dict) and thinking.get('type') == 'disabled':
        return 'none'
    output = body.get('output_config')
    if isinstance(output, dict) and output.get('effort'):
        return output['effort']
    reasoning = body.get('reasoning')
    if isinstance(reasoning, dict):
        if reasoning.get('enabled') is False:
            return 'none'
        if _persistent(reasoning, provider, model, api_mode, base_url):
            return 'persistent'
        if reasoning.get('effort'):
            return reasoning['effort']
    return body.get('reasoning_effort', '')


def _label(value):
    return value if isinstance(value, str) and value.isprintable() and '`' not in value else ''


def _run(command, cwd, platform, session_id, timeout, model, provider, effort):
    # No inherited gateway secrets or assistant text.
    env = {'PATH': os.defpath, 'LANG': 'C.UTF-8',
           'CUSTOM_FOOTER_PLATFORM': platform, 'CUSTOM_FOOTER_SESSION_ID': session_id or '',
           'CUSTOM_FOOTER_MODEL': _label(model), 'CUSTOM_FOOTER_PROVIDER': _label(provider),
           'CUSTOM_FOOTER_REASONING_EFFORT': _label(effort)}
    with subprocess.Popen(
        command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
    ) as process:
        deadline = time.monotonic() + timeout
        output = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise TimeoutError
                    chunk = os.read(process.stdout.fileno(), min(4096, _MAX_OUTPUT + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > _MAX_OUTPUT:
                        raise ValueError('stdout limit exceeded')
            if process.wait(timeout=max(0, deadline - time.monotonic())) != 0:
                _LOG.warning('custom-footer: command exited unsuccessfully')
                return ''
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            raise
        return output.decode('utf-8').strip('\r\n')


def register(ctx):
    # Transforms can run on a different worker. Keep only labels, never request bodies.
    turns = OrderedDict()
    lock = Lock()

    def remember_request(session_id='', turn_id='', model='', provider='', request=None, **_kwargs):
        if not turn_id:
            return
        key = (session_id, turn_id)
        body = _effective_body(request)
        wire_model = _label(body.get('model')).strip() or _label(model)
        effort = _effort(body, provider, wire_model, _kwargs.get('api_mode'), _kwargs.get('base_url'))
        labels = (wire_model, _label(provider), _label(effort))
        with lock:
            turns[key] = labels  # retries and fallback models replace earlier requests
            turns.move_to_end(key)
            if len(turns) > 512:  # cancelled turns may never reach the transform
                turns.popitem(last=False)

    def append_footer(response_text: str, platform: str = '', session_id: str = '',
                      model='', turn_id='', **_kwargs) -> str | None:
        # Leave silence markers intact so Hermes can decide whether to deliver them.
        if not response_text.strip() or is_intentional_silence_response(response_text):
            return None
        command = ctx.get_config('command')
        if command is None:
            return None
        platforms = ctx.get_config('platforms')
        timeout = ctx.get_config('timeout_seconds', 1.0)
        if (
            not isinstance(command, list) or not command
            or not all(isinstance(arg, str) and '\x00' not in arg for arg in command)
            or not Path(command[0]).is_absolute()
            or (platforms is not None and (not isinstance(platforms, list)
                or not all(isinstance(item, str) and item for item in platforms)))
            or type(timeout) not in (int, float) or not 0 < timeout <= 5
        ):
            _LOG.warning('custom-footer: invalid plugin settings')
            return None
        if platforms is not None and platform not in platforms:
            return None
        if (terminal_env('TERMINAL_ENV', '').strip() or 'local') != 'local':
            return None
        try:
            # Use the terminal's routing key, not the transcript ID, when both exist.
            key = get_current_session_key(default='') or session_id
            recorded = get_session_cwd(key) if key else None
            declared = recorded or scoped_session_cwd() or scope_terminal_cwd()
            cwd = Path(declared).expanduser().absolute() if declared else resolve_agent_cwd()
            with lock:
                used, provider, effort = turns.get((session_id, turn_id), ('', '', ''))
            footer = _run(command, cwd, platform, session_id, timeout, used or model, provider, effort)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
            _LOG.warning('custom-footer: command skipped (%s)', type(exc).__name__)
            return None
        answer = response_text.rstrip()
        if not footer.strip() or answer == footer.rstrip() or answer.endswith('\n\n' + footer.rstrip()):
            return None
        return f'{answer}\n\n{footer}'

    def observe_execution(next_call, **context):
        # Observer hook payloads may be truncated. Read only the request labels
        # here; never catch provider exceptions or change/retry the call.
        try:
            remember_request(**context)
        except Exception:
            _LOG.warning('custom-footer: request labels unavailable')
        return next_call()

    ctx.register_middleware('llm_execution', observe_execution)
    ctx.register_hook('transform_llm_output', append_footer)
