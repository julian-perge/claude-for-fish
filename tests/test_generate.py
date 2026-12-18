import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "generate.py"
INSTALLED = ROOT / "completions" / "claude.fish"
FIXTURES = Path(__file__).parent / "fixtures"

# Like the real CLI, the fake has help only behind "--help". Anything else would start a session.
FAKE_CLAUDE = f"""#!{sys.executable}
import json
import os
import sys
import time
from pathlib import Path

argv = sys.argv[1:]
if log := os.environ.get("FAKE_CLAUDE_LOG"):
    with Path(log).open("a") as stream:
        stream.write(" ".join(argv) + "\\n")
if argv == ["--version"]:
    print(os.environ.get("FAKE_CLAUDE_VERSION", "2.1.347 (Claude Code)"))
    sys.exit()
if argv[-1:] != ["--help"]:
    sys.exit("a prompt would start a session")
words = argv[:-1]
name = " ".join(words) or "root"
if name == os.environ.get("FAKE_CLAUDE_HANGS"):
    time.sleep(30)
if name == os.environ.get("FAKE_CLAUDE_FAILS"):
    sys.exit(1)
pages = json.loads(os.environ.get("FAKE_CLAUDE_PAGES", "{{}}"))
fixture = Path({str(FIXTURES)!r}) / ("_".join(words or ["root"]) + ".txt")
if name in pages:
    print(pages[name])
elif fixture.exists():
    print(fixture.read_text())
else:
    print(f"Usage: claude {{name}} [options]\\n\\nOptions:\\n  -h, --help  Display help")
"""

ROOT_PAGE = """Usage: claude [options] [command]

Options:
  --example  {description}

Commands:
  doctor  Check the installation
"""


@pytest.fixture(scope="module")
def fake_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    bin_dir = tmp_path_factory.mktemp("bin")
    fake = bin_dir / "claude"
    fake.write_text(FAKE_CLAUDE, encoding="utf-8")
    fake.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}


def run(*args: str | Path, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, SCRIPT, *args], capture_output=True, text=True, env=env, check=False
    )


def generate(target: Path, env: dict[str, str]) -> str:
    done = run("update", target, env=env)
    assert done.returncode == 0, done.stderr
    return target.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def generated(fake_env: dict[str, str], tmp_path_factory: pytest.TempPathFactory) -> str:
    return generate(tmp_path_factory.mktemp("out") / "new" / "claude.fish", fake_env)


def lines_with(text: str, *needles: str) -> list[str]:
    return [line for line in text.splitlines() if all(needle in line for needle in needles)]


def test_top_level_subcommands(generated: str) -> None:
    for name in ("mcp", "plugin", "plugins", "auth", "doctor", "update", "upgrade"):
        assert lines_with(generated, "__fish_use_subcommand", f"-a {name} ")


def test_nested_subcommands_are_guarded_by_parent(generated: str) -> None:
    (line,) = lines_with(generated, "-a add-json")
    assert "__fish_seen_subcommand_from mcp" in line
    assert "not __fish_seen_subcommand_from" in line


def test_prose_in_commands_block_is_not_a_subcommand(generated: str) -> None:
    assert not lines_with(generated, "-a Examples")


@pytest.mark.parametrize(
    ("flag", "values"),
    [
        ("permission-mode", "acceptEdits auto bypassPermissions manual dontAsk plan"),
        ("effort", "low medium high xhigh max"),
        ("output-format", "text json stream-json"),
        ("input-format", "text stream-json"),
        ("permission-prompts", "host none"),
        ("setting-sources", "user project local"),
    ],
)
def test_value_lists(generated: str, flag: str, values: str) -> None:
    (line,) = lines_with(generated, f"-l {flag} ")
    assert f"-x -a '{values}'" in line


@pytest.mark.parametrize(
    ("flag", "completion"),
    [
        ("add-dir", "__fish_complete_directories"),
        ("settings", "-r -F"),
        ("mcp-config", "-r -F"),
    ],
)
def test_path_flags(generated: str, flag: str, completion: str) -> None:
    (line,) = lines_with(generated, f"-l {flag} ")
    assert completion in line


@pytest.mark.parametrize(
    ("needle", "expected"),
    [
        ("-a marketplace", "__fish_seen_subcommand_from plugin plugins"),
        ("-l print ", "-s p"),
        ("-l allowedTools ", "-l allowed-tools"),
    ],
)
def test_aliases_share_one_entry(generated: str, needle: str, expected: str) -> None:
    (line,) = lines_with(generated, needle)
    assert expected in line


def test_optional_argument_does_not_require_value(generated: str) -> None:
    (line,) = lines_with(generated, "-l debug ")
    assert "-x" not in line


def test_description_has_no_choices_text(generated: str) -> None:
    (line,) = lines_with(generated, "-l permission-mode ")
    assert "choices" not in line


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("a" * 70 + ",;: " + "b" * 10, "a" * 70 + "..."),
        ("a" * 39 + " " + "b" * 45, "a" * 39 + " " + "b" * 37 + "..."),
        ("a" * 77 + " " + "b" * 10, "a" * 77 + "..."),
    ],
)
def test_truncated_description(
    fake_env: dict[str, str], tmp_path: Path, description: str, expected: str
) -> None:
    pages = {"root": ROOT_PAGE.format(description=description)}
    text = generate(tmp_path / "claude.fish", {**fake_env, "FAKE_CLAUDE_PAGES": json.dumps(pages)})
    (line,) = lines_with(text, "-l example ")
    assert line.endswith(f"-d '{expected}'")


def test_only_asks_for_help_and_version(fake_env: dict[str, str], tmp_path: Path) -> None:
    log = tmp_path / "argv"
    generate(tmp_path / "claude.fish", {**fake_env, "FAKE_CLAUDE_LOG": str(log)})
    calls = log.read_text(encoding="utf-8").splitlines()
    assert "mcp add --help" in calls
    assert [call for call in calls if call != "--version" and not call.endswith("--help")] == []


def test_command_with_a_short_page_and_no_options(fake_env: dict[str, str], tmp_path: Path) -> None:
    pages = {"doctor": "Usage: claude doctor <id>\n\n  Stop a background session."}
    text = generate(tmp_path / "claude.fish", {**fake_env, "FAKE_CLAUDE_PAGES": json.dumps(pages)})
    assert lines_with(text, "-a doctor ")


def broken(name: str, page: str) -> dict[str, str]:
    return {"FAKE_CLAUDE_PAGES": json.dumps({name: page})}


def fixture(name: str) -> str:
    return (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")


def cut_before(name: str, row: str) -> str:
    """Return a fixture page that ends early, before the line that starts with the row."""
    page = fixture(name)
    return page[: page.index(f"\n  {row}")]


MCP_ADD = "Usage: claude mcp add [options]\n\n{heading}\n{rows}\n\nOptions:\n  -h, --help  Help"


@pytest.mark.parametrize(
    ("settings", "message"),
    [
        (broken("mcp", ""), "claude mcp --help"),
        (broken("mcp add", ""), "claude mcp add --help"),
        (broken("mcp", "Usage: claude [options] [command]\n\nOptions:\n  -h, --help"), "mcp"),
        (broken("mcp add", "Usage: claude mcp add-json [options]\n\nOptions:\n  -h"), "mcp add"),
        (broken("mcp add", "Usage: claude mcp add [options]\n\nFlags:\n  --env"), "`Flags:`"),
        (
            broken("mcp add", MCP_ADD.format(heading="Server Options:", rows="  -s, --scope <s>")),
            "`claude mcp add --help`: cannot read `-s, --scope <s>`",
        ),
        (
            broken("mcp", fixture("mcp").replace("\n  list ", "\n\nMore commands:\n  list ")),
            "`claude mcp --help`: cannot read `list`",
        ),
        (
            broken("mcp", fixture("mcp").replace("\n  list ", "\n  List ")),
            "`claude mcp --help`: cannot read the command `List`",
        ),
        (
            broken("mcp add", fixture("mcp_add").replace("--scope <scope>", "--scope=<scope>")),
            "`claude mcp add --help`: cannot read the option `-s, --scope=<scope>`",
        ),
        (broken("mcp add", "Usage: claude mcp add\n\nOptions:\n\tenv"), "no options"),
        (broken("mcp", "Usage: claude mcp [command]\n\nOptions:\n  -h, --help"), "no commands"),
        (broken("root", "Usage: claude\n\nCommands:\n  doctor  Check"), "no options"),
        (broken("root", "Usage: claude\n\nOptions:\n  --example  Text"), "no commands"),
        (broken("root", "Usage: claude\n"), "no options"),
        ({"FAKE_CLAUDE_FAILS": "mcp"}, "exit code 1"),
        ({"FAKE_CLAUDE_HANGS": "mcp"}, "did not finish"),
        ({"FAKE_CLAUDE_VERSION": ""}, "version"),
        ({"FAKE_CLAUDE_VERSION": "Claude Code"}, "version"),
    ],
)
def test_failure_leaves_the_file_alone(
    fake_env: dict[str, str], tmp_path: Path, settings: dict[str, str], message: str
) -> None:
    target = tmp_path / "claude.fish"
    target.write_text("# claude 2.1.346\nold completions\n", encoding="utf-8")
    done = run("update", target, "--timeout", "5", env={**fake_env, **settings})
    assert done.returncode != 0
    assert message in done.stderr
    assert target.read_text(encoding="utf-8") == "# claude 2.1.346\nold completions\n"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(
    ("page", "missing"),
    [
        (cut_before("root", "mcp  "), "`claude mcp`"),
        (re.sub(r"\n  mcp  .*", "", fixture("root")), "`claude mcp add --scope`"),
    ],
)
def test_update_refuses_to_drop_many_entries(
    generated: str, fake_env: dict[str, str], tmp_path: Path, page: str, missing: str
) -> None:
    target = tmp_path / "claude.fish"
    target.write_text(generated, encoding="utf-8")
    env = {**fake_env, **broken("root", page)}
    done = run("update", target, env=env)
    assert done.returncode != 0
    assert missing in done.stderr
    assert "more" in done.stderr
    assert "--allow-removal" in done.stderr
    assert len(done.stderr) < 1000
    assert target.read_text(encoding="utf-8") == generated
    done = run("update", target, "--allow-removal", env=env)
    assert done.returncode == 0, done.stderr
    assert not lines_with(target.read_text(encoding="utf-8"), "-a mcp ")


def test_update_drops_a_single_flag(
    generated: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "claude.fish"
    target.write_text(generated, encoding="utf-8")
    page = cut_before("mcp_add", "--web")
    text = generate(target, {**fake_env, **broken("mcp add", page)})
    assert lines_with(generated, "-l web ")
    assert not lines_with(text, "-l web ")


def test_examples_are_not_an_unknown_command_list(generated: str) -> None:
    assert "\nExamples:\n" in fixture("mcp_add")
    assert lines_with(generated, "-l transport ")


def test_walk_reads_every_level(fake_env: dict[str, str], tmp_path: Path) -> None:
    path = ["plugin", "marketplace", "add", "git", "deeper"]
    pages = {
        " ".join(path[:depth]): f"Usage: claude {' '.join(path[:depth])} [options] [command]\n\n"
        f"Options:\n  -h, --help  Help\n\nCommands:\n  {path[depth]}  Go on"
        for depth in range(2, len(path))
    }
    pages[" ".join(path)] = f"Usage: claude {' '.join(path)}\n\nOptions:\n  --branch  Branch"
    env = {**fake_env, "FAKE_CLAUDE_PAGES": json.dumps(pages)}
    assert lines_with(generate(tmp_path / "claude.fish", env), "-l branch ")


def test_new_version_alone_writes_nothing(
    generated: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "claude.fish"
    target.write_text(generated, encoding="utf-8")
    assert generate(target, {**fake_env, "FAKE_CLAUDE_VERSION": "2.1.999"}) == generated


def test_changed_completion_updates_the_stamp(
    generated: str, fake_env: dict[str, str], tmp_path: Path
) -> None:
    target = tmp_path / "claude.fish"
    target.write_text(generated.replace("-l effort ", "-l exertion "), encoding="utf-8")
    text = generate(target, {**fake_env, "FAKE_CLAUDE_VERSION": "2.1.999"})
    assert text == generated.replace("# claude 2.1.347\n", "# claude 2.1.999\n")


def test_version(tmp_path: Path) -> None:
    file = tmp_path / "claude.fish"
    file.write_text("# claude 2.1.347\ncomplete -c claude\n", encoding="utf-8")
    done = run("version", file)
    assert (done.returncode, done.stdout) == (0, "2.1.347\n")


@pytest.mark.parametrize(
    "line",
    ["", "complete -c claude", "# claude", "# claude 2.1", "# claude 2.1.347; id", "#2.1.347"],
)
def test_version_refuses_a_malformed_stamp(tmp_path: Path, line: str) -> None:
    file = tmp_path / "claude.fish"
    file.write_text(f"{line}\ncomplete -c claude\n", encoding="utf-8")
    done = run("version", file)
    assert done.returncode != 0
    assert done.stdout == ""


PLUGIN = "__fish_seen_subcommand_from plugin plugins"
EVAL = f"{PLUGIN}; and __fish_seen_subcommand_from eval"


def flag(rest: str, guard: str = "") -> str:
    return "complete -c claude " + (f"-n '{guard}' " if guard else "") + rest


def subcommand(name: str, description: str, guard: str) -> str:
    return f"complete -c claude -f -n '{guard}' -a {name} -d '{description}'"


BASE = [
    flag("-s p -l print -d 'Print the response'"),
    flag("-l effort -x -a 'low high' -d 'Effort level'"),
    subcommand("plugin", "Manage plugins", "__fish_use_subcommand"),
    subcommand("plugins", "Manage plugins", "__fish_use_subcommand"),
]
EVALS = [
    subcommand("eval", "Run the evals", f"{PLUGIN}; and not __fish_seen_subcommand_from eval"),
    flag("-l json -d 'Print JSON'", EVAL),
]


def notes(tmp_path: Path, new: list[str], old: list[str] | None = None) -> str:
    files = []
    for version, lines in (("2.1.352", new), ("2.1.347", old)):
        if lines is not None:
            files.append(tmp_path / f"{version}.fish")
            files[-1].write_text("\n".join([f"# claude {version}", *lines, ""]), encoding="utf-8")
    done = run("notes", *files)
    assert done.returncode == 0, done.stderr
    assert "2.1.352" in done.stdout
    assert "complete -c" not in done.stdout
    return done.stdout


def test_notes_for_added_entries(tmp_path: Path) -> None:
    text = notes(tmp_path, BASE + EVALS, BASE)
    assert "## Added" in text
    assert "- `claude plugin eval`: Run the evals" in text
    assert "- `claude plugin eval --json`: Print JSON" in text
    assert "## Removed" not in text
    assert "## Changed" not in text


def test_notes_for_a_removed_command_leave_out_its_flags(tmp_path: Path) -> None:
    text = notes(tmp_path, BASE, BASE + EVALS)
    assert "## Removed\n\n- `claude plugin eval`: Run the evals\n" in text
    assert "--json" not in text
    assert "## Added" not in text


def test_notes_for_a_removed_flag(tmp_path: Path) -> None:
    text = notes(tmp_path, BASE[1:], BASE)
    assert "## Removed\n\n- `claude --print` (or `-p`): Print the response\n" in text


def test_notes_for_a_reworded_command_name_its_aliases_once(tmp_path: Path) -> None:
    new = [line.replace("Manage plugins", "Manage all plugins") for line in BASE]
    text = notes(tmp_path, new, BASE)
    assert text.count("Manage all plugins") == 1
    assert '- `claude plugin` (or `plugins`): now described as "Manage all plugins"' in text
    assert "## Added" not in text
    assert "## Removed" not in text


def test_notes_for_changed_values_and_names(tmp_path: Path) -> None:
    new = [
        flag("-l print -d 'Print the response'"),
        flag("-l effort -x -a 'high max' -d 'Effort level'"),
        *BASE[2:],
    ]
    text = notes(tmp_path, new, BASE)
    assert "- `claude --print`: removed name `-p`" in text
    assert "- `claude --effort`: new value `max`; removed value `low`" in text


def test_notes_put_mentions_and_tags_in_code(tmp_path: Path) -> None:
    new = [*BASE, flag("-l from -x -d 'Use plugin@marketplace or <id> of `claude agents`'")]
    assert "Use `plugin@marketplace` or `<id>` of claude agents\n" in notes(tmp_path, new, BASE)


def test_notes_for_a_change_without_words(tmp_path: Path) -> None:
    new = [BASE[0], BASE[1], BASE[3], BASE[2]]
    assert "No command or flag was added, removed or reworded." in notes(tmp_path, new, BASE)


def test_notes_for_the_first_release(tmp_path: Path) -> None:
    text = notes(tmp_path, BASE + EVALS)
    assert "First release" in text
    assert "2 commands and 3 flags" in text


def fish_errors(path: Path) -> str:
    return subprocess.run(
        ["fish", "--no-config", "-n", path], capture_output=True, text=True, check=False
    ).stderr


@pytest.mark.skipif(shutil.which("fish") is None, reason="fish is not installed")
def test_files_parse_in_fish(generated: str, tmp_path: Path) -> None:
    path = tmp_path / "claude.fish"
    path.write_text(generated, encoding="utf-8")
    assert fish_errors(path) == ""
    assert fish_errors(INSTALLED) == ""
