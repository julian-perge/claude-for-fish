# Claude Code for fish

Tab completion for every command and flag of the `claude` CLI in [fish], updated each day from the help of the newest Claude Code.

[![Tests](https://github.com/julian-perge/claude-for-fish/actions/workflows/test.yml/badge.svg)](https://github.com/julian-perge/claude-for-fish/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/julian-perge/claude-for-fish?label=Claude%20Code)](https://github.com/julian-perge/claude-for-fish/releases/latest)

```console
$ claude plugin list --<Tab>
--available  (Include available plugins from marketplaces (requires --json))
--data-size  (Measure each installed plugin's saved data directory, or only the named...)
--help       (Display help for command)
--json       (Output as JSON)

$ claude --permission-mode <Tab>
acceptEdits  auto  bypassPermissions  dontAsk  manual  plan
```

fish 4.10 comes with completions for 6 of the `claude` commands. This plugin replaces them, and completes all 19 commands of Claude Code 2.1.353 with their subcommands.

## Install

You need fish and [fisher].

```fish
fisher install julian-perge/claude-for-fish
```

Press Tab after `claude ` to try it. Run `fisher update` to get newer completions.

If you have your own `~/.config/fish/completions/claude.fish`, delete it before you install, because fisher does not overwrite it.

## What completes

- **Commands**, their subcommands and their aliases, such as `claude plugin marketplace add`.
- **Flags** that the command takes, with a short description. `claude mcp list --<Tab>` also offers `--json`, which works but is missing from the help of Claude Code.
- **Values** of a flag when the help lists them, such as `--effort` and `--output-format`.
- **Files and directories** for flags that take a path.

`--model` has no values, because `claude --help` does not list them. Names from your own setup, such as MCP servers, plugins and sessions, do not complete.

## Updates and releases

| Workflow | When | What it does |
|---|---|---|
| [Update](.github/workflows/update.yml) | daily | Installs the newest Claude Code and runs the generator. If a completion changed, it opens a pull request that merges itself after the tests pass. |
| [Tests](.github/workflows/test.yml) | pull requests and `main` | Runs the tests, installs the plugin with fisher, and refuses an update pull request that changes a file besides `completions/claude.fish`. |
| [Release](.github/workflows/release.yml) | after a merge, and daily | Publishes a release if the version in the completions has none. |

Line 1 of `completions/claude.fish` is the Claude Code version that last changed the completions. A newer Claude Code with the same commands and flags makes no pull request and no release.

A fix of the generator can change the completions of a version that already has a release. `fisher update` brings that change at once, and the notes of the next release list it.

The update stops with an error and changes nothing when it cannot read a help page. It also stops when more than 5% of the commands and flags in `completions/claude.fish` are gone from the help. If Claude Code really removed them, run `gh workflow run update.yml -f allow_removal=true`. The [update-claude-completions](.agents/skills/update-claude-completions/SKILL.md) skill describes the repair.

GitHub turns off the daily jobs of a public repo after 60 days without activity. To turn one on again, run `gh workflow enable update.yml`.

<details>
<summary>The GitHub App that opens the update pull requests</summary>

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

</details>

## Development

The generator is a [Blood] program in `generator/`. You need [Blood 0.0.30](https://github.com/anomalyco/blood/releases/tag/v0.0.30), fish, git and [jq]. The tests use a fake `claude` and a fake `gh`, so they need neither Claude Code nor GitHub.

```fish
git clone https://github.com/julian-perge/claude-for-fish
cd claude-for-fish
blood check
blood lint
blood test
```

To compare the committed completions with those of your installed Claude Code, write yours to a new file:

```fish
blood run -- update /tmp/claude.fish
diff completions/claude.fish /tmp/claude.fish
```

Do not edit `completions/claude.fish` by hand, because the daily update overwrites it. When a flag works but the help leaves it out, add it to `FLAGS_MISSING_FROM_HELP` in `generator/walk.blood`. For a missing or wrong completion, [open an issue](https://github.com/julian-perge/claude-for-fish/issues) with the command line and what Tab showed.

[Blood]: https://github.com/anomalyco/blood
[fish]: https://fishshell.com
[fisher]: https://github.com/jorgebucaran/fisher
[jq]: https://jqlang.org
