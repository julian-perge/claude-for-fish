#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# ///
"""Generate the fish completions for the claude CLI from its own --help pages."""

import argparse
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

# The help may drop this share of the entries between two updates. More looks like a broken page.
MAX_REMOVED = 0.05
SHOWN_REMOVED = 10
SKIPPED_COMMANDS = {"help"}
COMMAND_NAME = re.compile(r"[a-z][a-z0-9_-]*")
COMMAND_ROW = re.compile(r"[\w-]+(?:\|[\w-]+)*(?: (?:<[^>]+>|\[[^\]]+\]))*")
OPTION_ROW = re.compile(r"--?[A-Za-z]")
FLAG = re.compile(r"-[A-Za-z0-9]|--[A-Za-z0-9][A-Za-z0-9-]*")
HEADING = re.compile(r"(\S.*):\s*")
KNOWN_HEADINGS = {"Arguments", "Options", "Commands"}
CHOICES = re.compile(r"\(choices:\s*(.*?)\)")
QUOTED = re.compile(r'"([^"]*)"')
TRAILING_PARENTHETICAL = re.compile(r"\(([^()]*)\)$")
VALUE_NAME = re.compile(r"[a-z][a-z0-9-]*")
VERSION = re.compile(r"\d+\.\d+\.\d+")
STAMP = re.compile(r"# claude (\d+\.\d+\.\d+)")
FISH_TOKEN = re.compile(r"'((?:[^'\\]|\\.)*)'|(\S+)")
MARKDOWN_SPECIAL = re.compile(r"\S*[<>@#\[\]\\]\S*")
DEFAULT = re.compile(r"\((?:default|choices):.*?\)")
DIRECTORY_ARGS = {"directory", "directories", "dir", "path"}
FILE_ARGS = {"file", "files", "configs", "file-or-json", "specs"}
FILE_FLAGS = {"--settings", "--mcp-config", "--debug-file"}
DIRECTORY_FLAGS = {"--add-dir", "--plugin-dir", "--cwd", "--eval-dir"}


class GenerateError(Exception):
    """The help or the file is not what the generator expects, so nothing may be written."""


@dataclass
class Option:
    short: list[str]
    long: list[str]
    arg: str | None
    description: str
    optional: bool = False

    @property
    def values(self) -> list[str]:
        match = CHOICES.search(self.description)
        if match:
            return QUOTED.findall(match.group(1).split(", default")[0])
        match = TRAILING_PARENTHETICAL.search(self.description.rstrip(".,;:!? "))
        if match and self.arg:
            values = [item.strip() for item in match.group(1).split(",")]
            if len(values) >= 2 and all(VALUE_NAME.fullmatch(value) for value in values):
                return values
        return []


@dataclass
class Command:
    path: list[str]
    description: str
    options: list[Option] = field(default_factory=list)
    children: list[Command] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    chain: list[list[str]] = field(default_factory=list)


def run_claude(argv: list[str], timeout: float) -> str:
    name = " ".join(["claude", *argv])
    try:
        done = subprocess.run(
            ["claude", *argv],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise GenerateError(f"`{name}` did not finish in {timeout:g} seconds") from None
    except OSError as error:
        raise GenerateError(f"`{name}` did not start: {error}") from None
    if done.returncode:
        raise GenerateError(f"`{name}` ended with exit code {done.returncode}")
    return done.stdout


def help_text(path: list[str], timeout: float) -> str:
    # Only "--help" is safe. "claude help mcp" is a prompt to claude and starts a session.
    name = " ".join(["claude", *path])
    text = run_claude([*path, "--help"], timeout)
    if not re.match(rf"Usage: {re.escape(name)}(?=[\s|]|$)", text):
        raise GenerateError(f"`{name} --help` did not start with `Usage: {name}`")
    return text


def sections(text: str) -> dict[str, list[str]]:
    """Split a page at its headings. The lines above the first heading are under "Usage"."""
    found: dict[str, list[str]] = {}
    current = "Usage"
    for line in text.splitlines():
        if heading := HEADING.fullmatch(line):
            current = heading.group(1)
            found.setdefault(current, [])
        else:
            found.setdefault(current, []).append(line)
    return found


def entries(lines: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for raw in lines:
        if not raw.strip():
            continue
        indent = len(raw) - len(raw.lstrip())
        if indent == 2:
            left, _, right = raw.strip().partition("  ")
            out.append((left.strip(), right.strip()))
        elif out:
            left, right = out[-1]
            out[-1] = (left, f"{right} {raw.strip()}".strip())
    return out


def parse_option(left: str, right: str) -> Option:
    row = left
    arg = None
    optional = False
    match = re.search(r"\s(<[^>]+>|\[[^\]]+\])\s*$", left)
    if match:
        optional = match.group(1).startswith("[")
        arg = match.group(1).strip("<>[]").rstrip(".")
        left = left[: match.start()]
    flags = [flag.strip() for flag in left.split(",")]
    if not all(FLAG.fullmatch(flag) for flag in flags):
        raise GenerateError(f"cannot read the option `{row}`")
    long = [flag[2:] for flag in flags if flag.startswith("--")]
    short = [flag[1:] for flag in flags if not flag.startswith("--")]
    return Option(short, long, arg, right, optional)


def check_headings(found: dict[str, list[str]]) -> None:
    """Refuse options or commands under a heading that the parser does not read."""
    for heading in found.keys() - KNOWN_HEADINGS - {"Usage"}:
        for left, right in entries(found[heading]):
            if OPTION_ROW.match(left) or (
                right and COMMAND_ROW.fullmatch(left) and COMMAND_NAME.match(left)
            ):
                raise GenerateError(f"cannot read `{left}` under the unknown heading `{heading}:`")


def check_page(command: Command, text: str, found: dict[str, list[str]]) -> None:
    """Refuse a page that announces options or commands that the parser did not find.

    Some commands, such as `claude stop`, have a short page with no options and no headers.
    """
    name = " ".join(["claude", *command.path])
    usage = text.splitlines()[0]
    root = not command.path
    if not command.options and (root or "[options]" in usage or KNOWN_HEADINGS & found.keys()):
        raise GenerateError(f"no options found in `{name} --help`")
    if not command.children and (root or "[command]" in usage or "Commands" in found):
        raise GenerateError(f"no commands found in `{name} --help`")


def parse_commands(lines: list[str]) -> list[tuple[str, str, list[str]]]:
    found = []
    for left, right in entries(lines):
        names = left.split()[0].split("|")
        if not all(COMMAND_NAME.fullmatch(name) for name in names):
            raise GenerateError(f"cannot read the command `{left}`")
        if names[0] not in SKIPPED_COMMANDS:
            found.append((names[0], right, names))
    return found


def build(
    path: list[str], description: str, names: list[str], chain: list[list[str]], timeout: float
) -> Command:
    command = Command(path, description, names=names, chain=chain)
    text = help_text(path, timeout)
    parsed = sections(text)
    try:
        check_headings(parsed)
        command.options = [
            parse_option(left, right)
            for left, right in entries(parsed.get("Options", []))
            if left.startswith("-")
        ]
        children = parse_commands(parsed.get("Commands", []))
    except GenerateError as error:
        raise GenerateError(f"`{' '.join(['claude', *path])} --help`: {error}") from None
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(build, [*path, name], desc, names, [*chain, names], timeout)
            for name, desc, names in children
        ]
        command.children = [future.result() for future in futures]
    check_page(command, text, parsed)
    return command


def clean(description: str) -> str:
    text = DEFAULT.sub("", re.sub(r"\s+", " ", description)).strip()
    text = re.sub(r"\s*:\s*$", "", text)
    if len(text) > 80:
        cut = text.rfind(" ", 40, 78)
        text = text[: 77 if cut == -1 else cut].rstrip(" ,;:") + "..."
    return text


def quote(text: str) -> str:
    return "'" + text.replace("\\", "\\\\").replace("'", "\\'") + "'"


def seen(chain: list[list[str]]) -> list[str]:
    return [f"__fish_seen_subcommand_from {' '.join(names)}" for names in chain]


def condition(command: Command) -> str:
    if not command.chain:
        return "__fish_use_subcommand"
    parts = seen(command.chain)
    names = [name for child in command.children for name in child.names]
    if names:
        parts.append(f"not __fish_seen_subcommand_from {' '.join(names)}")
    return "; and ".join(parts)


def option_lines(command: Command) -> list[str]:
    guard = f" -n {quote('; and '.join(seen(command.chain)))}" if command.chain else ""
    lines = []
    for option in command.options:
        if option.long in (["help"], ["version"]):
            continue
        parts = ["complete -c claude" + guard]
        parts += [f"-s {name}" for name in option.short]
        parts += [f"-l {name}" for name in option.long]
        flags = {f"--{name}" for name in option.long}
        if option.arg and not option.optional:
            if option.values:
                parts.append(f"-x -a {quote(' '.join(option.values))}")
            elif flags & DIRECTORY_FLAGS or option.arg in DIRECTORY_ARGS:
                parts.append("-r -f -a '(__fish_complete_directories)'")
            elif flags & FILE_FLAGS or option.arg in FILE_ARGS:
                parts.append("-r -F")
            else:
                parts.append("-x")
        if option.description:
            parts.append(f"-d {quote(clean(option.description))}")
        lines.append(" ".join(parts))
    return lines


def render(command: Command) -> list[str]:
    lines = option_lines(command)
    for child in command.children:
        guard = condition(command)
        for name in child.names:
            line = f"complete -c claude -f -n {quote(guard)} -a {name}"
            if child.description:
                line += f" -d {quote(clean(child.description))}"
            lines.append(line)
        lines += render(child)
    return lines


def installed_version(timeout: float) -> str:
    tokens = run_claude(["--version"], timeout).split(maxsplit=1)
    if not tokens or not VERSION.fullmatch(tokens[0]):
        raise GenerateError("`claude --version` did not report a valid version")
    return tokens[0]


def check_removed(old: str, new: str) -> None:
    """Refuse to drop many entries at once. A help page that ends early looks like that."""
    before = read_entries(old)
    gone = unmatched(before, read_entries(new))
    if len(gone) <= MAX_REMOVED * len(before):
        return
    shown = ", ".join(f"`{entry.command_line}`" for entry in gone[:SHOWN_REMOVED])
    more = f" and {len(gone) - SHOWN_REMOVED} more" if len(gone) > SHOWN_REMOVED else ""
    raise GenerateError(
        f"{len(gone)} of {len(before)} commands and flags are gone from the help: {shown}{more}."
        " If Claude Code really removed them, use --allow-removal"
    )


def update(file: Path, timeout: float, allow_removal: bool) -> None:
    """Rewrite the file only when a completion changed, not for a new version alone."""
    version = installed_version(timeout)
    body = "\n".join(render(build([], "", [], [], timeout))) + "\n"
    if file.exists():
        old = file.read_text(encoding="utf-8")
        if old.partition("\n")[2] == body:
            print(f"{file} already has the completions of Claude Code {version}")
            return
        if not allow_removal:
            check_removed(old, body)
    file.parent.mkdir(parents=True, exist_ok=True)
    partial = file.with_name(file.name + ".partial")
    partial.write_text(f"# claude {version}\n{body}", encoding="utf-8")
    os.replace(partial, file)
    print(f"{file} now has the completions of Claude Code {version}")


def stamped_version(file: Path) -> str:
    first_line = file.read_text(encoding="utf-8").partition("\n")[0]
    match = STAMP.fullmatch(first_line)
    if not match:
        raise GenerateError(f"line 1 of {file} is not `# claude X.Y.Z`")
    return match.group(1)


@dataclass
class Entry:
    """A command or a flag, read back from a completion file."""

    path: tuple[str, ...]
    names: list[str]
    description: str
    values: list[str]
    guard: str

    @property
    def is_flag(self) -> bool:
        return self.names[0].startswith("-")

    @property
    def lead(self) -> str:
        return next((name for name in self.names if name.startswith("--")), self.names[0])

    @property
    def command_line(self) -> str:
        return " ".join(["claude", *self.path, self.lead])

    @property
    def label(self) -> str:
        others = code([name for name in self.names if name != self.lead])
        return code([self.command_line]) + (f" (or {others})" if others else "")


def code(words: list[str]) -> str:
    return ", ".join(f"`{word}`" for word in words)


def read_entries(text: str) -> list[Entry]:
    found: list[Entry] = []
    for line in text.splitlines():
        if not line.startswith("complete -c claude "):
            continue
        flags: list[str] = []
        fields = {"-n": "", "-a": "", "-d": ""}
        tokens = iter(
            re.sub(r"\\(.)", r"\1", match[1]) if match[1] is not None else match[2]
            for match in FISH_TOKEN.finditer(line)
        )
        for token in tokens:
            if token == "-s":
                flags.append("-" + next(tokens))
            elif token == "-l":
                flags.append("--" + next(tokens))
            elif token in fields:
                fields[token] = next(tokens)
        guard, argument, description = fields["-n"], fields["-a"], fields["-d"]
        path = tuple(
            part.split()[1]
            for part in guard.split("; and ")
            if part.startswith("__fish_seen_subcommand_from ")
        )
        if flags:
            values = [] if argument.startswith("(") else argument.split()
            found.append(Entry(path, flags, description, values, guard))
            continue
        last = found[-1] if found else None
        # The generator writes the aliases of a command as lines that differ only in the name.
        if (
            last
            and description
            and not last.is_flag
            and (last.guard, last.description) == (guard, description)
        ):
            last.names.append(argument)
        else:
            found.append(Entry(path, [argument], description, [], guard))
    return found


def markdown(description: str) -> str:
    """Put words such as `<id>` or `name@host` in code, so GitHub shows them and pings nobody."""
    return MARKDOWN_SPECIAL.sub(lambda match: f"`{match[0]}`", description.replace("`", ""))


def describe(entry: Entry) -> str:
    return f"- {entry.label}" + (f": {markdown(entry.description)}" if entry.description else "")


def describe_change(old: Entry, new: Entry) -> str:
    parts = []
    for word, before, after in (("name", old.names, new.names), ("value", old.values, new.values)):
        if gained := [item for item in after if item not in before]:
            parts.append(f"new {word} {code(gained)}")
        if lost := [item for item in before if item not in after]:
            parts.append(f"removed {word} {code(lost)}")
    if old.description != new.description:
        parts.append(f'now described as "{markdown(new.description)}"')
    return f"- {new.label}: {'; '.join(parts)}" if parts else ""


def unmatched(entries: list[Entry], others: list[Entry]) -> list[Entry]:
    known = {(other.path, name) for other in others for name in other.names}
    return [
        entry for entry in entries if not any((entry.path, name) in known for name in entry.names)
    ]


def notes(new_file: Path, old_file: Path | None) -> str:
    version = stamped_version(new_file)
    new = read_entries(new_file.read_text(encoding="utf-8"))
    if old_file is None:
        flags = sum(entry.is_flag for entry in new)
        return (
            f"First release. It completes the {len(new) - flags} commands and {flags} flags"
            f" of Claude Code {version}.\n"
        )
    old = read_entries(old_file.read_text(encoding="utf-8"))
    removed = unmatched(old, new)
    gone = {(*entry.path, name) for entry in removed if not entry.is_flag for name in entry.names}
    before = {(entry.path, name): entry for entry in old for name in entry.names}
    pairs = []
    for entry in new:
        match = next(
            (before[entry.path, n] for n in entry.names if (entry.path, n) in before), None
        )
        if match:
            pairs.append((match, entry))
    groups = {
        "Added": [describe(entry) for entry in unmatched(new, old)],
        # A removed command stands for all its flags and subcommands.
        "Removed": [
            describe(entry)
            for entry in removed
            if not any(entry.path[:depth] in gone for depth in range(1, len(entry.path) + 1))
        ],
        "Changed": [line for pair in pairs if (line := describe_change(*pair))],
    }
    blocks = [f"Completions for Claude Code {version}."]
    blocks += [f"## {title}\n\n" + "\n".join(lines) for title, lines in groups.items() if lines]
    if len(blocks) == 1:
        blocks.append("No command or flag was added, removed or reworded.")
    return "\n\n".join(blocks) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("update", help="rewrite FILE if the completions changed")
    sub.add_argument("file", type=Path, metavar="FILE")
    sub.add_argument("--timeout", type=float, default=60, help="seconds for each claude call")
    sub.add_argument(
        "--allow-removal",
        action="store_true",
        help="accept that many commands and flags are gone from the help",
    )
    sub = commands.add_parser("version", help="print the Claude Code version in line 1 of FILE")
    sub.add_argument("file", type=Path, metavar="FILE")
    sub = commands.add_parser("notes", help="print release notes for NEW in Markdown")
    sub.add_argument("new", type=Path, metavar="NEW")
    sub.add_argument(
        "old", type=Path, metavar="OLD", nargs="?", help="leave out for a first release"
    )
    args = parser.parse_args()
    try:
        match args.command:
            case "update":
                update(args.file, args.timeout, args.allow_removal)
            case "version":
                print(stamped_version(args.file))
            case "notes":
                sys.stdout.write(notes(args.new, args.old))
    except (GenerateError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
