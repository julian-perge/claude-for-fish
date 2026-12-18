"""Run the scripts of the workflows against a fake gh."""

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
BOT = "claude-for-fish-updater[bot]"

# Keeps the pull requests in a file, and gives the --jq filters of the workflow to the real jq.
FAKE_GH = f"""#!{sys.executable}
import json
import os
import subprocess
import sys
from pathlib import Path

argv = sys.argv[1:]
state = Path(os.environ["FAKE_GH_STATE"])
pulls = json.loads(state.read_text())
if argv[:3] == ["api", "--method", "GET"]:
    pulls = [pull for pull in pulls if pull["state"] == "open"]
    jq = ["jq", "-r", argv[argv.index("--jq") + 1]]
    sys.exit(subprocess.run(jq, input=json.dumps(pulls), text=True).returncode)
if argv[:3] == ["api", "--method", "PATCH"]:
    number, change = argv[3].rpartition("/")[2], {{"edited": True}}
elif argv[:2] == ["pr", "merge"]:
    number, change = argv[2], {{"auto_merge": True}}
elif argv[:2] == ["pr", "close"]:
    number, change = argv[2], {{"state": "closed", "comment": argv[argv.index("--comment") + 1]}}
elif argv[:2] == ["pr", "create"]:
    if any(pull["state"] == "open" for pull in pulls):
        sys.exit("a pull request for this branch already exists")
    number, change = "99", {{}}
    pulls.append({{"number": 99, "state": "open", "user": {{"login": {BOT!r}}}}})
    print(number)
elif argv[:2] == ["auth", "setup-git"]:
    sys.exit()
else:
    print(42)
    sys.exit()
for pull in pulls:
    if str(pull["number"]) == number:
        pull.update(change)
state.write_text(json.dumps(pulls))
"""


def step(workflow: str, name: str) -> str:
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    (block,) = re.findall(
        rf"^      - name: {re.escape(name)}\n((?:        .*\n|\n)+)", text, re.MULTILINE
    )
    return block


def script(workflow: str, name: str) -> str:
    return textwrap.dedent(step(workflow, name).partition("run: |\n")[2])


def executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class Runner:
    """A clone of a bare remote, with the fake gh on PATH."""

    def __init__(self, path: Path) -> None:
        self.checkout = path / "checkout"
        self.output = path / "output"
        self.state = path / "pulls.json"
        self.env = {
            **os.environ,
            "PATH": f"{path}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH_STATE": str(self.state),
            "GIT_CONFIG_GLOBAL": str(path / "gitconfig"),
            "GITHUB_OUTPUT": str(self.output),
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_REPOSITORY_OWNER": "owner",
            "RUNNER_TEMP": str(path),
            "FILE": "claude.fish",
            "BRANCH": "update-completions",
            "BOT": BOT,
            "TITLE": "feat: update",
        }
        executable(path / "gh", FAKE_GH)
        executable(path / "claude", "#!/bin/sh\necho '2.1.353 (Claude Code)'\n")
        (path / "notes.md").write_text("notes", encoding="utf-8")
        self.output.touch()
        self.run(
            "git config --global user.name a; git config --global user.email a@example.com\n"
            f"git init -q --bare '{path}/remote'; git clone -q '{path}/remote' '{self.checkout}'",
            path,
        )
        # The stand-in shows its arguments. A run of it changes the completions only on request.
        executable(
            self.checkout / "generate.py",
            '#!/bin/sh\necho "$@"\n[ -z "$CHANGE" ] || echo "$CHANGE" > claude.fish\n',
        )
        self.run("echo old > claude.fish; git add .; git commit -qm first", self.checkout)

    def run(self, text: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-e", "-c", text],
            cwd=cwd,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def step(self, name: str, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run(script("update.yml", name), self.checkout, **env)

    def open_pull(self, author: str) -> None:
        pull = {"number": 7, "state": "open", "user": {"login": author}}
        self.state.write_text(json.dumps([pull]), encoding="utf-8")

    def pulls(self) -> list[dict[str, object]]:
        return json.loads(self.state.read_text(encoding="utf-8"))


@pytest.fixture
def runner(tmp_path: Path) -> Runner:
    made = Runner(tmp_path)
    made.state.write_text("[]", encoding="utf-8")
    return made


GENERATE = "Generate the completions"
OPEN = "Open the PR and let it merge itself"
CLOSE = "Close an update PR that is no longer needed"


@pytest.mark.parametrize(("value", "passed"), [("true", True), ("false", False), ("", False)])
def test_allow_removal_reaches_the_generator(runner: Runner, value: str, passed: bool) -> None:
    done = runner.step(GENERATE, ALLOW_REMOVAL=value)
    assert done.returncode == 0, done.stderr
    assert ("--allow-removal" in done.stdout) is passed
    assert "ALLOW_REMOVAL: ${{ inputs.allow_removal }}" in step("update.yml", GENERATE)


@pytest.mark.parametrize(("change", "expected"), [("", "changed=false"), ("new", "changed=true")])
def test_generate_step_says_if_something_changed(
    runner: Runner, change: str, expected: str
) -> None:
    done = runner.step(GENERATE, CHANGE=change)
    assert done.returncode == 0, done.stderr
    assert expected in runner.output.read_text(encoding="utf-8").splitlines()


def test_update_reuses_the_open_pr_of_the_bot(runner: Runner) -> None:
    runner.open_pull(BOT)
    (runner.checkout / "claude.fish").write_text("new\n", encoding="utf-8")
    done = runner.step(OPEN)
    assert done.returncode == 0, done.stderr
    (pull,) = runner.pulls()
    assert (pull["number"], pull["edited"], pull["auto_merge"]) == (7, True, True)


def test_update_leaves_the_pr_of_someone_else_alone(runner: Runner) -> None:
    runner.open_pull("visitor")
    before = runner.pulls()
    (runner.checkout / "claude.fish").write_text("new\n", encoding="utf-8")
    assert runner.step(OPEN).returncode != 0
    assert runner.pulls() == before


def test_no_change_closes_the_open_pr_of_the_bot(runner: Runner) -> None:
    runner.open_pull(BOT)
    done = runner.step(CLOSE)
    assert done.returncode == 0, done.stderr
    (pull,) = runner.pulls()
    assert pull["state"] == "closed"
    assert "2.1.353" in str(pull["comment"])


@pytest.mark.parametrize("author", ["visitor", None])
def test_no_change_closes_nothing_else(runner: Runner, author: str | None) -> None:
    if author:
        runner.open_pull(author)
    before = runner.pulls()
    done = runner.step(CLOSE)
    assert done.returncode == 0, done.stderr
    assert runner.pulls() == before


def test_close_step_runs_without_the_app_token() -> None:
    block = step("update.yml", CLOSE)
    assert "if: steps.generate.outputs.changed == 'false'" in block
    assert "GH_TOKEN: ${{ github.token }}" in block


def test_release_takes_main_also_in_a_rerun() -> None:
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    checkout = text.partition("actions/checkout@")[2].partition("- uses:")[0]
    assert re.search(r"^          ref: main$", checkout, re.MULTILINE)
