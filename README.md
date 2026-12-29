# Hermes Custom Footer

See which model answered, copy the session ID, or check the current Git branch without asking Hermes for another update. The plugin appends the output of a local command to final replies only, never to progress updates or notifications.

Here's the bundled [session footer](session_footer.py) in Telegram.

![Telegram reply showing the provider, model, reasoning effort and session ID under Session info](docs/images/telegram-session-footer.jpg)

You can also use the [Git footer](#git-footer) or [your own command](#custom-command). No changes to Hermes or its messaging adapters are needed.

## Quick start

You need Linux, Hermes Agent **0.21.5 or later**, and the **local** terminal backend. The session footer uses Python 3. Windows and remote backends such as SSH and Docker aren't supported.

### 1. Install the plugin

```sh
hermes plugins install bulbigood/hermes-custom-footer --no-enable
```

This installs the plugin from Git without enabling it. If `custom-footer` is already installed, inspect it and back up your configuration before replacing anything. For a named profile, use `hermes --profile NAME` instead of `hermes` throughout.

### 2. Choose the session footer

Installing the plugin alone adds nothing to replies. The recommended [example configuration](config.example.yaml) runs `session_footer.py`. To find the two absolute paths you need, run:

```sh
command -v python3
config=$(hermes config path)
printf '%s\n' "${config%/*}/plugins/custom-footer/session_footer.py"
```

In the file reported by `hermes config path`, merge the following settings into `plugins.entries`. Replace the two paths with the output above, in order. Don't overwrite other plugin entries.

```yaml
plugins:
  entries:
    custom-footer:
      settings:
        command:
          - /absolute/path/to/python3
          - /absolute/path/to/hermes-home/plugins/custom-footer/session_footer.py
        timeout_seconds: 2.0
        platforms: [telegram]
```

This example limits the footer to Telegram. Remove `platforms` to use it on all platforms that run the hook, as in the bundled configuration.

> [!WARNING]
> Review the plugin and the command before enabling them. Commands run with your Hermes user's permissions, not in a sandbox. Everyone in the chat can see the footer, and Hermes saves it in session history. Never print secrets. Even session IDs, directory paths and branch names may be private.

### 3. Enable and verify

```sh
hermes plugins enable custom-footer
```

Restart the gateway serving that profile, then send `Hi` in Telegram. Look for `::: Session info :::` below the final reply. On Telegram, only the ID is formatted as inline code. If you're using the CLI instead, remove the Telegram restriction and start a fresh Hermes process.

## Git footer

Use [git_footer.py](git_footer.py) instead of the session footer to see where Hermes is working. In a Git repository, it also shows the branch and flags uncommitted changes or commits ahead of the locally known upstream. Outside a repository, it shows just the directory.

![Telegram reply showing the working directory, main branch and a dirty worktree](docs/images/telegram-footer.jpg)

Requires Python 3.9+ and Git. After installing the plugin, run these commands from the root of a trusted clone of this repository:

```sh
./configure-git-footer.sh
hermes plugins enable custom-footer
```

The [helper](configure-git-footer.sh) replaces only `command` and `timeout_seconds` in the installed plugin's settings. Any `platforms` restriction still applies. For a named profile, run `./configure-git-footer.sh --profile NAME` and `hermes --profile NAME plugins enable custom-footer`. Restart the gateway or start a fresh CLI process.

<details>
<summary>How Git status and detached HEAD are reported</summary>

The script doesn't fetch. `Pushed: no` means the branch is ahead of its locally known upstream, not necessarily the live remote. Without an upstream, push status is unknown.

For a detached HEAD, the footer shows the first eight characters of the commit ID, for example `Branch: (detached) 4e259d70`. If remote-tracking branches point directly to that commit, it shows one and counts the rest: `Branch: (detached) 4e259d70 — origin/main (2 more)`. It prefers `origin/*`, then sorts by ref name. Symbolic aliases such as `origin/HEAD` don't count.

</details>

## Custom command

For a shorter Git footer, replace `command` under `plugins.entries.custom-footer.settings` with the following line. Adjust the executable path to match `command -v git`.

```yaml
command: [/usr/bin/git, status, --short, --branch]
```

Unlike the bundled Git footer, this lists changed filenames. Outside a Git repository, the command exits with an error and Hermes sends the reply without a footer.

### Settings

| Setting | Meaning |
| --- | --- |
| `command` | A list of strings: an absolute executable path followed by literal arguments. No shell expansion. Omit it to disable output. |
| `platforms` | Allowed platform names. Omit for all platforms; `[]` matches none. |
| `timeout_seconds` | Maximum runtime in seconds, greater than zero and at most `5`. Defaults to `1.0`. |

### What the command receives

The command runs in the local terminal's last recorded directory for this session, so it follows `cd`. Otherwise it uses the configured session directory or Hermes's usual fallback. Standard input is empty. The plugin passes neither the reply nor the request body to the command.

| Environment variable | Value |
| --- | --- |
| `CUSTOM_FOOTER_PLATFORM` | Platform name, such as `telegram` |
| `CUSTOM_FOOTER_SESSION_ID` | Agent transcript ID, not the terminal routing key; empty if unavailable |
| `CUSTOM_FOOTER_PROVIDER` | Provider name as supplied by Hermes |
| `CUSTOM_FOOTER_MODEL` | Model used for the reply |
| `CUSTOM_FOOTER_REASONING_EFFORT` | Reported reasoning effort, such as `medium` |
| `PATH` | Python's `os.defpath`, not your interactive shell's search path |
| `LANG` | `C.UTF-8` |

Print up to **16 KiB** of UTF-8 text to standard output and exit successfully. The plugin skips empty output, invalid UTF-8, oversized output, timeouts and nonzero exits. It leaves intentionally silent replies alone and doesn't process individual message chunks.

## Troubleshooting

- **No footer at all?** Run `hermes plugins doctor custom-footer` in the same profile as the gateway. Check that the plugin is enabled, both paths in the session command exist, and `platforms` includes your chat. Restart the gateway after changes. On a non-local backend, Hermes skips the command rather than running it on the host.
- **Only the session ID and heading appear?** Hermes didn't supply a model. Missing reasoning effort appears as `unknown`. A missing or invalid session ID suppresses the entire session footer.
- **Your command works in a shell but not in Hermes?** Check the working directory, minimal environment and timeout above. Shell syntax such as pipes and `$HOME` isn't expanded.

## Development

From the root of a trusted clone with a commit, you can install the local version instead of the GitHub version:

```sh
hermes plugins install "file://$(pwd -P)" --no-enable
```

To validate the plugin and run the tests, use a Python environment with Hermes's dependencies and point `PYTHONPATH` at a Hermes source checkout:

```sh
hermes plugins doctor . --ci
PYTHONPATH=/absolute/path/to/hermes-agent python3 -m unittest -v
```

### Hermes API compatibility

The plugin uses internal APIs because `ctx.session_cwd()` alone doesn't expose terminal directory changes or identify the effective backend. Hermes Agent 0.21.5 (`v2026.9.24`) introduced the required `agent.runtime_cwd.scoped_session_cwd`.

The `llm_execution` middleware reads labels from the last provider request before observer payloads can be truncated. It stores only labels keyed by session and turn and passes the request through unchanged. If execution metadata is missing, the final output hook supplies the fallback model.

## License

[MIT](LICENSE)
