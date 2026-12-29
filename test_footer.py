import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import __init__ as plugin
from agent.runtime_cwd import set_session_cwd, reset_session_cwd
from tools.approval_context import reset_current_session_key, set_current_session_key
from tools.terminal_tool import clear_session_cwd, record_session_cwd

class FooterTest(unittest.TestCase):
    class Context:
        def __init__(self, **settings):
            self.settings = settings
            self.hooks = {}

        def get_config(self, key, default=None):
            return self.settings.get(key, default)

        def register_middleware(self, name, callback):
            self.middleware = {name: callback}

        def observe(self, **context):
            return self.middleware['llm_execution'](next_call=lambda: None, **context)

        def register_hook(self, name, callback):
            self.name, self.callback = name, callback
            self.hooks[name] = callback

    def hook(self, code=None, *args, **settings):
        if code is not None:
            settings['command'] = [sys.executable, '-c', code, *args]
        ctx = self.Context(**settings)
        plugin.register(ctx)
        self.assertEqual(ctx.name, 'transform_llm_output')
        return ctx.callback

    def test_session_footer_command(self):
        script = str(Path(__file__).resolve().with_name('session_footer.py'))
        callback = self.hook(command=[sys.executable, script])
        sid = '20260101_120000_abc123'
        self.assertEqual(callback('Answer', 'cli', sid), f'Answer\n\n::: Session info :::\n{sid}')
        answer = callback('Answer', 'telegram', sid)
        self.assertEqual(answer, f'Answer\n\n::: Session info :::\n`{sid}`')
        self.assertIsNone(callback(answer, 'telegram', sid))
        self.assertIsNone(callback('Answer', 'telegram', ''))
        self.assertIsNone(self.hook()('Answer', 'telegram', sid))

    def test_model_and_effort_per_turn(self):
        ctx = self.Context(command=[sys.executable, str(Path(__file__).with_name('session_footer.py'))])
        plugin.register(ctx)
        remember = ctx.observe
        finish = ctx.hooks['transform_llm_output']
        remember(session_id='s', turn_id='a', provider='other', model='first',
                 request={'reasoning_effort': 'low'})
        remember(session_id='s', turn_id='a', provider='openai-codex', model='gpt-6.3-astra',
                 request={'reasoning': {'effort': 'medium'}})
        remember(session_id='s', turn_id='b', provider='p', model='p/m',
                 request={'extra_body': {'reasoning_effort': 'high'}})
        for platform in ('telegram', 'cli', 'local', 'desktop', 'discord'):
            with self.subTest(platform=platform):
                sid = '`s`' if platform == 'telegram' else 's'
                answer = finish('Answer', platform, 's', turn_id='a')
                self.assertEqual(answer, f'Answer\n\n::: Session info :::\nopenai-codex/gpt-6.3-astra (medium)\n{sid}')
                self.assertIsNone(finish(answer, platform, 's', turn_id='a'))
        self.assertEqual(finish('Answer', 'cli', 's', turn_id='b'),
                         'Answer\n\n::: Session info :::\np/m (high)\ns')
        self.assertIn('m (unknown)', finish('Answer', 'cli', 'other', model='m', turn_id='a'))
        self.assertEqual(plugin._effort({'reasoning': {'enabled': False}}, '', '', '', ''), 'none')
        self.assertEqual(plugin._effective_body(None), {})

    def test_large_request_keeps_labels_and_calls_provider_once(self):
        from agent.api_request_hooks import ApiRequestHooksMixin
        from unittest.mock import Mock

        ctx = self.Context(command=[sys.executable, str(Path(__file__).with_name('session_footer.py'))])
        plugin.register(ctx)
        observe = ctx.middleware['llm_execution']
        request = {'input': [{'role': 'user', 'content': 'x' * 1200}] * 50,
                   'model': 'gpt-6.3-astra', 'reasoning': {'effort': 'medium'}}
        with patch.dict('os.environ', HERMES_PLUGIN_PAYLOAD_MAX_CHARS='50000'):
            preview = ApiRequestHooksMixin()._api_request_payload_for_hook(request)
        self.assertTrue(preview['_truncated'])
        call = Mock(return_value=object())
        context = dict(session_id='s', turn_id='t', provider='openai-codex', request=request)
        result = observe(next_call=call, **context)
        call.assert_called_once_with()
        self.assertIs(result, call.return_value)
        self.assertEqual(ctx.callback('Answer', 'telegram', 's', turn_id='t'),
                         'Answer\n\n::: Session info :::\nopenai-codex/gpt-6.3-astra (medium)\n`s`')
        failure = Mock(side_effect=RuntimeError('provider failed'))
        with self.assertRaisesRegex(RuntimeError, 'provider failed'):
            observe(next_call=failure, **context)
        failure.assert_called_once_with()

    def test_without_persistent_helper(self):
        from types import ModuleType

        ctx = self.Context(command=[sys.executable, str(Path(__file__).with_name('session_footer.py'))])
        plugin.register(ctx)
        with patch.dict(sys.modules, {'agent.reasoning_effort': ModuleType('agent.reasoning_effort')}):
            ctx.observe(session_id='s', turn_id='t', model='default', provider='openai-codex',
                                         request={'model': 'gpt-5.4', 'reasoning': {'effort': 'medium'}})
            self.assertEqual(ctx.callback('Answer', 'telegram', 's', model='default', turn_id='t'),
                             'Answer\n\n::: Session info :::\nopenai-codex/gpt-5.4 (medium)\n`s`')

    def test_effective_sdk_labels(self):
        from agent import reasoning_effort
        has_persistent = hasattr(reasoning_effort, 'route_supports_persistent_reasoning')
        ctx = self.Context(command=[sys.executable, str(Path(__file__).with_name('session_footer.py'))])
        plugin.register(ctx)
        astra = 'gpt-6.3-astra'
        disabled = {'effort': 'disabled'}
        persistent = {'experimental': {'persistent': {'deadline': '24h'}}}
        for provider, url, model, reasoning, extra, expected in (
            ('openai-codex', '', astra, {'effort': 'medium'},
             {'model': 'gpt-5.4', 'reasoning': {'effort': 'high'}}, 'gpt-5.4 (high)'),
            ('openai', '', astra, {'effort': 'medium'}, {'reasoning': {}}, astra + ' (unknown)'),
            ('openai-codex', '', astra, disabled, {}, astra + ' (persistent)'),
            ('openai', 'https://api.openai.com/v1', astra, persistent, {}, astra + ' (persistent)'),
            ('openai', '', astra, disabled, {}, astra + ' (disabled)'),
            ('openai-codex', 'https://example.org', astra, disabled, {}, astra + ' (disabled)'),
            ('openai-codex', '', 'other', disabled, {}, 'other (disabled)'),
        ):
            with self.subTest(provider=provider, url=url, expected=expected):
                if not has_persistent and expected.endswith(' (persistent)'):
                    expected = astra + (' (disabled)' if reasoning == disabled else ' (unknown)')
                body = {'model': model, 'reasoning': reasoning, 'extra_body': extra}
                ctx.observe(session_id='s', turn_id='t', provider=provider,
                                             api_mode='codex_responses', base_url=url, request=body)
                self.assertIn('/' + expected + '\n', ctx.callback('A', 'cli', 's', turn_id='t'))

    def test_request_overrides_and_anthropic_effort(self):
        ctx = self.Context(command=[sys.executable, str(Path(__file__).with_name('session_footer.py'))])
        plugin.register(ctx)
        for provider, body, expected in (
            ('openai-codex', {'model': 'gpt-5.4', 'reasoning': {'effort': 'medium'}}, 'openai-codex/gpt-5.4 (medium)'),
            ('anthropic', {'output_config': {'effort': 'medium'}}, 'anthropic/default (medium)'),
            ('anthropic', {'thinking': {'type': 'disabled'}}, 'anthropic/default (none)'),
            ('anthropic', {'thinking': {'budget_tokens': 1024}}, 'anthropic/default (unknown)'),
            ('p', None, 'p/default (unknown)'),
            ('p', {'model': 'bad\nlabel'}, 'p/default (unknown)'),
        ):
            with self.subTest(body=body):
                ctx.observe(session_id='s', turn_id='t', model='default',
                                             provider=provider, request=body)
                answer = ctx.callback('Answer', 'cli', 's', turn_id='t')
                self.assertEqual(answer, f'Answer\n\n::: Session info :::\n{expected}\ns')

    def test_any_command_receives_transcript_id_not_routing_key(self):
        callback = self.hook('import os; print(os.environ["CUSTOM_FOOTER_SESSION_ID"])')
        with patch.object(plugin, 'get_current_session_key', return_value='routing-key'):
            self.assertEqual(callback('Answer', 'cli', 'transcript'), 'Answer\n\ntranscript')

    def test_command_uses_session_cwd_and_literal_args(self):
        callback = self.hook(
            'import os,sys; print(os.getcwd()); print(sys.argv[1]); '
            'print(os.environ["CUSTOM_FOOTER_PLATFORM"]); print(repr(sys.stdin.read()))',
            'space; $(literal)',
        )
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp).resolve()
            tok = set_session_cwd(str(p))
            try:
                answer = callback(response_text='Answer', platform='telegram')
                self.assertEqual(answer, f"Answer\n\n{p}\nspace; $(literal)\ntelegram\n''")
                self.assertIsNone(callback(response_text=answer, platform='telegram'))
            finally:
                reset_session_cwd(tok)

    def test_platform_filter_and_blank_answer(self):
        callback = self.hook('print("footer")', platforms=['telegram'])
        self.assertIsNone(callback(response_text='Answer', platform='cli'))
        self.assertIsNone(callback(response_text=' ', platform='telegram'))
        self.assertEqual(callback(response_text='Answer', platform='telegram'), 'Answer\n\nfooter')

    def test_exact_silence_markers_skip_footer_command(self):
        callback = self.hook('print("footer")')
        for response in ('[SILENT]', 'NO_REPLY', '  .no_reply.\n', 'no   reply', '[静默]'):
            with self.subTest(response=response), patch.object(plugin, '_run', return_value='footer') as run:
                self.assertIsNone(callback(response_text=response, platform='telegram'))
                run.assert_not_called()

    def test_silence_lookalikes_and_failure_text_keep_footer(self):
        callback = self.hook('print("footer")')
        for response in (
            'The NO_REPLY marker is reserved.',
            '[SILENT] is a control token.',
            '(empty)',
            "The model didn't produce a reply this time, even after retries. "
            'Send `continue` to try again, or switch models with /model.',
        ):
            with self.subTest(response=response):
                self.assertEqual(callback(response_text=response, platform='telegram'), f'{response}\n\nfooter')

    def test_footer_follows_recorded_cwd_for_current_terminal_session(self):
        script = str(Path(__file__).with_name('git_footer.py').resolve())
        callback = self.hook(command=[sys.executable, script], timeout_seconds=2)
        with tempfile.TemporaryDirectory() as tmp:
            start = Path(tmp).resolve()
            project = start / 'project'
            subprocess.run(['/usr/bin/git', 'init', '-q', '-b', 'main', str(project)], check=True)
            cwd_token = set_session_cwd(str(start))
            key = 'footer-test:terminal-session'
            transcript_id = 'footer-test:transcript'
            session_token = set_current_session_key(key)
            try:
                record_session_cwd(key, str(project))
                record_session_cwd(transcript_id, str(start))
                answer = callback(response_text='Answer', platform='telegram', session_id=transcript_id)
                self.assertEqual(answer, 'Answer\n\n```text\n'
                                 f'{project}\nBranch: main\nPushed: unknown (no upstream)\n```')

                other_token = set_current_session_key('footer-test:other-session')
                try:
                    self.assertEqual(callback(response_text='Answer', session_id='footer-test:other-transcript'),
                                     f'Answer\n\n```text\n{start}\n```')
                finally:
                    reset_current_session_key(other_token)
            finally:
                clear_session_cwd(key)
                clear_session_cwd(transcript_id)
                reset_current_session_key(session_token)
                reset_session_cwd(cwd_token)

    def test_nonlocal_backend_skips_footer_even_with_recorded_cwd(self):
        callback = self.hook('print("footer")')
        key = 'footer-test:remote-session'
        token = set_current_session_key(key)
        try:
            record_session_cwd(key, str(Path.cwd()))
            for backend in ('ssh', 'docker'):
                with self.subTest(backend=backend), patch.object(plugin, 'terminal_env', return_value=backend):
                    self.assertIsNone(callback(response_text='Answer', platform='telegram'))
        finally:
            clear_session_cwd(key)
            reset_current_session_key(token)

    def test_bundled_git_command_formats_git_and_non_git_directories(self):
        script = str(Path(__file__).with_name('git_footer.py').resolve())
        callback = self.hook(command=[sys.executable, script], timeout_seconds=2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            token = set_session_cwd(str(path))
            try:
                self.assertEqual(callback(response_text='Answer'), f'Answer\n\n```text\n{path}\n```')
                subprocess.run(['/usr/bin/git', 'init', '-q', '-b', 'main', str(path)], check=True)
                (path / 'untracked').touch()
                self.assertEqual(callback(response_text='Answer'),
                                 f'Answer\n\n```text\n{path}\nBranch: main\nWorktree: dirty | Pushed: unknown (no upstream)\n```')
            finally:
                reset_session_cwd(token)

    def test_git_footer_shows_only_dirty_or_unpushed_status(self):
        script = str(Path(__file__).with_name('git_footer.py').resolve())
        callback = self.hook(command=[sys.executable, script], timeout_seconds=2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()

            def git(*args):
                subprocess.run(['/usr/bin/git', '-c', 'user.name=Footer Test', '-c',
                                'user.email=footer@example.invalid', '-c', 'commit.gpgsign=false',
                                '-c', 'core.hooksPath=/dev/null', *args], cwd=path, check=True)

            git('init', '-q', '-b', 'main')
            git('commit', '-q', '--allow-empty', '-m', 'Initial')
            git('branch', 'upstream')
            git('branch', '-q', '--set-upstream-to=upstream')
            token = set_session_cwd(str(path))
            try:
                prefix = f'Answer\n\n```text\n{path}\nBranch: main\n'
                self.assertEqual(callback(response_text='Answer'), prefix + '```')
                (path / 'untracked').touch()
                self.assertEqual(callback(response_text='Answer'), prefix + 'Worktree: dirty\n```')
                git('commit', '-q', '--allow-empty', '-m', 'Local change')
                self.assertEqual(callback(response_text='Answer'),
                                 prefix + 'Worktree: dirty | Pushed: no (1 commits)\n```')
                (path / 'untracked').unlink()
                self.assertEqual(callback(response_text='Answer'), prefix + 'Pushed: no (1 commits)\n```')
            finally:
                reset_session_cwd(token)

    def test_git_footer_shows_detached_commit_and_only_exact_remote_branch_tips(self):
        script = Path(__file__).with_name('git_footer.py').resolve()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            repo, worktree = path / 'repo', path / 'worktree'

            def git(*args):
                return subprocess.check_output(
                    ['/usr/bin/git', '-C', str(repo), '-c', 'user.name=Footer Test',
                     '-c', 'user.email=footer@example.invalid', '-c', 'commit.gpgsign=false',
                     '-c', 'core.hooksPath=/dev/null', *args], text=True,
                ).strip()

            repo.mkdir()
            git('init', '-q', '-b', 'main')
            git('commit', '-q', '--allow-empty', '-m', 'Initial')
            oid = git('rev-parse', 'HEAD')
            git('worktree', 'add', '-q', '--detach', str(worktree), oid)
            git('tag', 'release', oid)
            git('branch', 'local-match', oid)
            git('commit', '-q', '--allow-empty', '-m', 'Later')
            git('update-ref', 'refs/remotes/origin/later', git('rev-parse', 'HEAD'))
            for ref, suffix in (
                (None, ''),
                ('refs/remotes/origin/main', ' — origin/main'),
                ('refs/remotes/another/main', ' — origin/main (1 more)'),
                ('refs/remotes/origin/release/next', ' — origin/main (2 more)'),
            ):
                with self.subTest(ref=ref):
                    if ref:
                        git('update-ref', ref, oid)
                    if ref == 'refs/remotes/origin/main':
                        git('symbolic-ref', 'refs/remotes/origin/HEAD', ref)
                    footer = subprocess.check_output([sys.executable, str(script)], cwd=worktree, text=True)
                    self.assertEqual(footer.splitlines(), ['```text', str(worktree),
                                     f'Branch: (detached) {oid[:8]}{suffix}', '```'])

            (worktree / 'untracked').touch()
            footer = subprocess.check_output([sys.executable, str(script)], cwd=worktree, text=True)
            self.assertEqual(footer.splitlines()[3:], ['Worktree: dirty', '```'])

    def test_missing_or_failed_command_leaves_answer_unchanged(self):
        for callback in (self.hook(), self.hook('pass'), self.hook('print("oops"); raise SystemExit(2)'),
                         self.hook('import time; time.sleep(10)', timeout_seconds=0.05),
                         self.hook('print("x" * 100000)'), self.hook(command='echo unsafe')):
            with self.subTest(callback=callback):
                self.assertIsNone(callback(response_text='Answer', platform='telegram'))

if __name__ == '__main__':
    unittest.main()
