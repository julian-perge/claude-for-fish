# Claude Code for fish

Tab completion for the `claude` command in [fish]. A daily job reads the help of the newest Claude Code and updates the completions here.

[![Tests](https://github.com/julian-perge/claude-for-fish/actions/workflows/test.yml/badge.svg)](https://github.com/julian-perge/claude-for-fish/actions/workflows/test.yml)

```console
$ claude --permission-mode <Tab>
acceptEdits  auto  bypassPermissions  dontAsk  manual  plan

$ claude mcp a<Tab>
add  (Add an MCP server)  add-from-claude-desktop  (Import MCP servers from Claude Desktop...)  ...
```

## Install

You need fish and [fisher].

```fish
fisher install julian-perge/claude-for-fish
```

Run `fisher update` to get newer completions. If you have your own `~/.config/fish/completions/claude.fish`, delete it before you install, because fisher does not overwrite it.

## What completes

- The commands, their subcommands and their aliases, such as `claude plugin marketplace add`.
- The flags of each command, with a short description. `FLAGS_MISSING_FROM_HELP` in `generate.py` lists the flags that work but that the help omits, such as `claude mcp list --json`.
- The values of a flag when the help lists them, such as `--effort` and `--output-format`.
- Files and directories for flags that take a path.

`--model` has no values, because `claude --help` does not list them.

## Updates and releases

| Workflow | When | What it does |
|---|---|---|
| [Update](.github/workflows/update.yml) | daily | Installs the newest Claude Code and runs `generate.py`. If a completion changed, it opens a pull request that merges itself after the tests pass. |
| [Tests](.github/workflows/test.yml) | pull requests and `main` | Runs the tests, installs the plugin with fisher, and refuses an update pull request that changes any other file. |
| [Release](.github/workflows/release.yml) | after a merge, and daily | Publishes a release if the version in the completions has none. |

Line 1 of `completions/claude.fish` is the Claude Code version that last changed the completions. A newer Claude Code with the same commands and flags makes no pull request and no release.

A fix of the generator for a Claude Code version that already has a release reaches users through `fisher update`, and shows up in the notes of the next release.

The update stops with an error, and changes nothing, when a help page is missing or does not parse, or when more than 5% of the commands and flags are gone. If Claude Code really removed them, run `gh workflow run update.yml -f allow_removal=true`. The [update-claude-completions](.agents/skills/update-claude-completions/SKILL.md) skill describes the repair.

GitHub turns off the daily jobs of a public repo after 60 days without activity. To turn one on again, run `gh workflow enable update.yml`.

## Run the tests

You need [uv] and [jq]. The tests use a fake `claude` and a fake `gh`, so they do not need Claude Code or GitHub.

```fish
uv run pytest
```

To generate the completions from your installed Claude Code, run `./generate.py update completions/claude.fish`.

## The updater app

The private GitHub App `claude-for-fish-updater` opens the update pull requests. It is installed on this repo only, with read and write access to contents and pull requests. GitHub starts no workflows for changes that a workflow makes with its own token, so the tests and the release would not run without the app.

| Value | Where |
|---|---|
| Client ID | Actions variable `UPDATER_CLIENT_ID` |
| Private key | Actions secret `UPDATER_PRIVATE_KEY` |

To replace the key:

1. Open the settings of the app on GitHub, and under **Private keys** select **Generate a private key**.
2. Save the downloaded key as the secret: `gh secret set UPDATER_PRIVATE_KEY --repo julian-perge/claude-for-fish < key.pem`
3. Delete the downloaded file, and delete the old key in the app settings.

If a key leaked, delete it in the app settings first. The client ID does not change.

[fish]: https://fishshell.com
[fisher]: https://github.com/jorgebucaran/fisher
[jq]: https://jqlang.org
[uv]: https://docs.astral.sh/uv/
