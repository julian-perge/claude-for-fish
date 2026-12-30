---
name: update-claude-completions
description: Use when the Update workflow of this repo fails, `generate update` ends with an error, or the fish completions miss a command or flag that `claude --help` shows, and after a change of `update.yml` or of a check in `generator/`. Repairs the generator after a change in the Claude Code help format. Normal updates need no one.
---

# Repair the generator after a help format change

The Update workflow regenerates `completions/claude.fish` every day. It fails, and leaves the file alone, when a help page is missing or does not parse, or when more than 5% of the commands and flags are gone. Do not edit `completions/claude.fish` by hand.

Run `claude` only with `--version`, or with `--help` as the last argument. Other forms start a session, also `claude help mcp` and `claude completion`.

1. Read the error of the failed run. It names the help page.
   `gh run list --workflow update.yml --limit 5`, then `gh run view <id> --log-failed`
2. Install the same Claude Code version in a temporary folder, and reproduce the error. The log of the install step shows the version (`gh run view <id> --log`).
   ```sh
   tmp=$(mktemp -d)
   npm install --prefix "$tmp" @anthropic-ai/claude-code@<version>
   cp completions/claude.fish "$tmp/claude.fish"
   PATH="$tmp/node_modules/.bin:$PATH" blood run -- update "$tmp/claude.fish"
   ```
   If it works now, start the workflow again with `gh workflow run update.yml` and stop here.
   If commands and flags are gone and the help pages show that Claude Code removed them, run `gh workflow run update.yml -f allow_removal=true` and stop here.
3. Capture the page that failed as a fixture, with `_` between the words of the command and `root.txt` for `claude --help`.
   `PATH="$tmp/node_modules/.bin:$PATH" claude mcp add --help > generator/fixtures/mcp_add.txt`
4. Add the page to `fixtures` in `generator/stage_tests.blood`, and a test to `generator/help_tests.blood` or `generator/update_tests.blood` that fails with it. If a check is wrong because a page is valid but new in shape, test that page too.
5. Fix `generator/help.blood`. Keep `check_headings` and `check_complete` strict: without them, a broken page removes completions silently.
6. Run `blood check`, `blood lint` and `blood test`, then step 2 again. Compare the result with `diff completions/claude.fish "$tmp/claude.fish"`. Only changes that Claude Code made may show.
7. Check it in fish.
   `fish --no-config -c 'source $argv[1]; complete -C "claude --permission-mode "' "$tmp/claude.fish"`
8. Open a PR with the fix, the fixture and the test. Leave `completions/claude.fish` out. After the merge, run `gh workflow run update.yml`, which opens the update PR.

## Prove a change of the update job

The workflow tests use a fake `gh`. After a change of `update.yml` or of a check in `generator/`, also prove it on GitHub. The job always checks out `main`, so merge a change of the generator first.

1. Make a throwaway branch from `main`. In its `update.yml`, add a step before "Generate the completions" that puts a `claude` wrapper first on `PATH`. The wrapper prints nothing for `mcp --help` and passes every other call on.
2. Run `gh workflow run update.yml --ref <branch>`. It must fail at "Generate the completions", with `main` and the list of PRs unchanged.
3. Run `gh workflow run update.yml` with nothing new. It must pass without a PR or a release.
4. Delete the branch.
