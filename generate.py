#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.15"
# ///
"""Generate the fish completions for the claude CLI from its own --help pages."""

import argparse
import re
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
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
# Values in prose, such as "(local, user, or project)" or "scope: user (default), project".
VALUE = r"[a-z][a-z0-9-]*(?: \(default\))?"
VALUE_LIST = re.compile(rf"(?:\(|: )({VALUE}(?:(?:, or |, | \| ){VALUE})+)(?=[.;)]| \(|$)")
VALUE_SEPARATOR = re.compile(r"(?: \(default\))?(?:, or |, | \| |$)")
USAGE_FLAG = re.compile(r"(?<![\w-])--?[A-Za-z][\w-]*(?: <[^>]+>[^\s\]]*)?")
VERSION = re.compile(r"\d+\.\d+\.\d+")
STAMP = re.compile(r"# claude (\d+\.\d+\.\d+)")
FISH_TOKEN = re.compile(r"'((?:[^'\\]|\\.)*)'|(\S+)")
MARKDOWN_SPECIAL = re.compile(r"\S*[<>@#\[\]\\]\S*")
DEFAULT = re.compile(r"\((?:default|choices):.*?\)")
DIRECTORY_ARGS = {"directory", "directories", "dir"}
DIRECTORY_FLAGS = {"--cwd"}
FILE_ARGS = {"path", "file", "files", "configs", "file-or-json", "json-or-file", "specs"}
FILE_FLAGS = {"--mcp-config", "--marketplace"}


class GenerateError(Exception):
    """The help or the file is not what the generator expects, so nothing may be written."""


@dataclass
class Option:
    short: list[str]
    long: list[str]
    arg: str | None
    description: str
    optional: bool = False
    many: bool = False

    @property
    def flags(self) -> list[str]:
        return [f"-{name}" for name in self.short] + [f"--{name}" for name in self.long]

    @property
    def values(self) -> list[str]:
        match = CHOICES.search(self.description)
        if match:
            return QUOTED.findall(match.group(1).split(", default")[0])
        match = VALUE_LIST.search(self.description)
        return [value for value in VALUE_SEPARATOR.split(match.group(1)) if value] if match else []


@dataclass
class Command:
    path: list[str]
    description: str
    options: list[Option] = field(default_factory=list)
    children: list[Command] = field(default_factory=list)
    names: list[str] = field(default_factory=list)

    @property
    def line(self) -> str:
        return " ".join(["claude", *self.path])


FLAGS_MISSING_FROM_HELP = {("mcp", "list"): [Option([], ["json"], None, "Output as JSON")]}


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
    optional = many = False
    match = re.search(r"\s([<\[].*[>\]])$", left)
    if match:
        optional = match.group(1).startswith("[")
        many = "..." in match.group(1)
        arg = match.group(1).strip("<>[]").rstrip(".")
        left = left[: match.start()]
    flags = [flag.strip() for flag in left.split(",")]
    if not all(FLAG.fullmatch(flag) for flag in flags):
        raise GenerateError(f"cannot read the option `{row}`")
    long = [flag[2:] for flag in flags if flag.startswith("--")]
    short = [flag[1:] for flag in flags if not flag.startswith("--")]
    return Option(short, long, arg, right, optional, many)


def parse_options(found: dict[str, list[str]]) -> list[Option]:
    """Read the Options list, or a short page such as that of `claude rm`, which has no headings.

    A short page has its flags in the usage line, and may describe them in the rows below it.
    """
    if "Options" in found:
        rows = entries(found["Options"])
    else:
        usage, *text = found["Usage"]
        rows = [(left, right) for left, right in entries(text) if OPTION_ROW.match(left)]
        described = {word.rstrip(",") for left, _ in rows for word in left.split()}
        rows += [
            (flag, "") for flag in USAGE_FLAG.findall(usage) if flag.split()[0] not in described
        ]
    return [parse_option(left, right) for left, right in rows if left.startswith("-")]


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
    name = command.line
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


def build(path: list[str], description: str, names: list[str], timeout: float) -> Command:
    command = Command(path, description, names=names)
    text = help_text(path, timeout)
    parsed = sections(text)
    try:
        check_headings(parsed)
        command.options = parse_options(parsed)
        listed = {flag for option in command.options for flag in option.flags}
        command.options += [
            option
            for option in FLAGS_MISSING_FROM_HELP.get(tuple(path), [])
            if listed.isdisjoint(option.flags)
        ]
        children = parse_commands(parsed.get("Commands", []))
    except GenerateError as error:
        raise GenerateError(f"`{command.line} --help`: {error}") from None
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(build, [*path, name], desc, names, timeout)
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


HELPER = """\
# Check that the words before the cursor name the claude command in $argv, such as `mcp add`.
# With --no-argument, check also that the next word can be a subcommand of it.
function __claude_for_fish_at
    set -l command claude
    set -l next command
    for word in (commandline -opc)[2..]
        switch $word
            case --
                set next argument
                break
            case '-*'
                set next command
                switch "$command $word"
                    # These flags take one value.
                    case {one}
                        set next value
                    # These flags take all words up to the next flag.
                    case {many}
                        set next values
                end
            case '*'
                if test $next = value
                    set next command
                else if test $next = command
                    switch "$command $word"
                        case {commands}
                            set command "$command $word"
{aliases}
                        case '*'
                            set next argument
                            break
                    end
                end
        end
    end
    if test "$argv[1]" = --no-argument
        test $next = command; or return 1
        set -e argv[1]
    end
    test "$command" = (string join ' ' claude $argv)
end
"""
AT = "__claude_for_fish_at"


def case_words(groups: list[tuple[str, list[str]]], indent: int) -> str:
    """Write fish words such as 'claude mcp '{add,get}, with one or more lines for each prefix."""
    words = []
    for prefix, names in groups:
        lines = textwrap.wrap(" ".join(names), 80 - len(prefix), break_on_hyphens=False)
        for line in lines:
            first, *others = line.split()
            words.append(
                f"'{prefix} '{{{','.join([first, *others])}}}" if others else f"'{prefix} {first}'"
            )
    return (" \\\n" + " " * indent).join(words) or "''"


def value_flags(command: Command, many: bool) -> list[str]:
    options = [option for option in command.options if option.arg and option.many is many]
    return [flag for option in options for flag in option.flags]


def helper(root: Command) -> str:
    parents = [root]
    for command in parents:
        parents += [child for child in command.children if child.children]
    # A value matters only before a subcommand, so the flags of the other commands are not here.
    one = [(command.line, value_flags(command, False)) for command in parents]
    many = [(command.line, value_flags(command, True)) for command in parents]
    names = [(command.line, [child.names[0] for child in command.children]) for command in parents]
    aliases = [
        f"{' ' * 24}case {case_words([(command.line, child.names[1:])], 29)}\n"
        f"{' ' * 28}set command '{child.line}'"
        for command in parents
        for child in command.children
        if child.names[1:]
    ]
    return HELPER.format(
        one=case_words(one, 25),
        many=case_words(many, 25),
        commands=case_words(names, 29),
        aliases="\n".join(aliases),
    )


def option_lines(command: Command) -> list[str]:
    guard = quote(" ".join([AT, *command.path]))
    lines = []
    for option in command.options:
        is_help = option.long == ["help"]
        if option.long == ["version"] or (is_help and command.path):
            continue
        parts = ["complete -c claude" if is_help else f"complete -c claude -n {guard}"]
        parts += [f"-s {name}" for name in option.short]
        parts += [f"-l {name}" for name in option.long]
        flags = set(option.flags)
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
    guard = quote(" ".join([AT, "--no-argument", *command.path]))
    for child in command.children:
        # One line holds all names of a command, so `notes` can tell an alias from another command.
        names = quote(" ".join(child.names)) if child.names[1:] else child.names[0]
        line = f"complete -c claude -f -n {guard} -a {names}"
        if child.description:
            line += f" -d {quote(clean(child.description))}"
        lines += [line, *render(child)]
    return lines


def installed_version(timeout: float) -> str:
    tokens = run_claude(["--version"], timeout).split(maxsplit=1)
    if not tokens or not VERSION.fullmatch(tokens[0]):
        raise GenerateError("`claude --version` did not report a valid version")
    return tokens[0]


def check_removed(old: str, new: str) -> None:
    """Refuse to drop many entries at once. A help page that ends early looks like that."""
    after = read_entries(new)
    before = align(read_entries(old), after)
    gone = unmatched(before, after)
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
    root = build([], "", [], timeout)
    body = "\n".join([helper(root), *render(root)]) + "\n"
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
    partial.replace(file)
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


def guarded_path(guard: str) -> tuple[str, ...]:
    helper_name, *path = guard.split() or [""]
    if helper_name == AT:
        return tuple(word for word in path if word != "--no-argument")
    # The files up to v2.1.352 have the guards of fish, and each names the aliases of a command.
    return tuple(
        part.split()[1]
        for part in guard.split("; and ")
        if part.startswith("__fish_seen_subcommand_from ")
    )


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
        path = guarded_path(guard)
        if flags:
            values = [] if argument.startswith("(") else argument.split()
            found.append(Entry(path, flags, description, values, guard))
            continue
        last = found[-1] if found else None
        # The old files have the aliases of a command in lines that differ only in the name.
        if (
            last
            and not guard.startswith(AT)
            and description
            and not last.is_flag
            and (last.guard, last.description) == (guard, description)
        ):
            last.names.append(argument)
        else:
            found.append(Entry(path, argument.split(), description, [], guard))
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


def align(old: list[Entry], new: list[Entry]) -> list[Entry]:
    """Use the command names of the new entries in the old paths.

    If a command and its alias changed places, its flags and subcommands then still match.
    """
    main_names = {
        (entry.path, name): entry.names[0]
        for entry in new
        if not entry.is_flag
        for name in entry.names
    }
    paths: dict[tuple[str, ...], tuple[str, ...]] = {}
    aligned = []
    for entry in old:
        path = paths.get(entry.path, entry.path)
        aligned.append(replace(entry, path=path))
        if not entry.is_flag:
            first = entry.names[0]
            main_name = next(
                (main_names[path, n] for n in entry.names if (path, n) in main_names), first
            )
            paths[*entry.path, first] = (*path, main_name)
    return aligned


def unmatched(candidates: list[Entry], others: list[Entry]) -> list[Entry]:
    known = {(other.path, name) for other in others for name in other.names}
    return [
        entry
        for entry in candidates
        if not any((entry.path, name) in known for name in entry.names)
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
    old = align(read_entries(old_file.read_text(encoding="utf-8")), new)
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
