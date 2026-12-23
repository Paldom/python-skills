"""Reading a shell command well enough to know which programs it runs. Used by guard_bash.py.

Commands are lexed (shlex), split on `;`, `&&`, `||`, `|`, `&` and newlines, unwrapped through
sudo/env/time/nohup/timeout/xargs, backticks, `eval` and one level of `bash -c '...'`. Heredoc
bodies are data unless a shell reads them. Not a shell: aliases and variables stay unknown.
Stdlib only.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator

OPERATORS = {";", "&&", "||", "|", "&", ";;"}


GROUPING = {"(", ")", "{", "}", "((", "))"}


WRAPPERS = {"sudo", "command", "nohup", "time", "env", "doas"}


# Wrappers that take positional arguments before the real command (`timeout 5 git push`).
PASS_THROUGH = {"timeout", "nice", "ionice", "stdbuf", "xargs", "caffeinate"}


XARGS_VALUE_FLAGS = {"-I", "-J", "-L", "-n", "-P", "-s", "-a", "-d", "-E", "-R", "-S"}


WRAPPER_ARG_RE = re.compile(r"^(-.*|\d+(\.\d+)?[smhd]?)$")


ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


# Shell keywords that can stand in front of a command inside one segment.
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "(", "exec"}


WRAPPER_VALUE_FLAGS = {"-u", "-g", "--user", "--group"}


GIT_VALUE_OPTS = {"-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path"}


SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}


def lex(command: str) -> list[str]:
    # Backticks are command substitution: treat them as separators. Inside quotes the
    # replacement stays inside the quoted token, so `echo "a`b`"` is still one word.
    lx = shlex.shlex(command.replace("`", " ; "), posix=True, punctuation_chars=True)
    lx.whitespace_split = True
    try:
        return list(lx)
    except ValueError:
        return command.split()


def segments(toks: list[str]) -> list[list[str]]:
    out: list[list[str]] = [[]]
    for t in toks:
        if t in OPERATORS or t in GROUPING or (t and set(t) <= set(";&|(){}")):
            if out[-1]:
                out.append([])
        else:
            out[-1].append(t)
    return [s for s in out if s]


def skip_while(toks: list[str], i: int, more) -> int:
    while i < len(toks) and more(toks[i]):
        i += 1
    return i


def skip_flags(toks: list[str], i: int, with_value: set[str], also=lambda t: False) -> int:
    """Past the options at `i`; an option in `with_value` takes the next word along."""
    while i < len(toks) and (toks[i].startswith("-") or also(toks[i])):
        i += 2 if toks[i] in with_value else 1
    return i


def skip_wrapper(toks: list[str], i: int) -> int:
    """The index after the keyword, wrapper or assignment at `i`; `i` when there is none."""
    word = toks[i]
    base = word.rsplit("/", 1)[-1]
    if word in KEYWORDS or ASSIGNMENT_RE.match(word):  # also `SKIP=hook git commit`
        return i + 1
    if base in WRAPPERS:
        env = base == "env"
        return skip_flags(toks, i + 1, WRAPPER_VALUE_FLAGS, lambda t: env and "=" in t)
    if base == "xargs":
        # Its own options and their values (`-n 1`, `-a file`); what follows is the command
        # it runs. `{}` never gets here: segments() splits on it.
        return skip_flags(toks, i + 1, XARGS_VALUE_FLAGS)
    if base in PASS_THROUGH:
        return skip_while(toks, i + 1, WRAPPER_ARG_RE.match)
    return i


def strip_wrappers(toks: list[str]) -> list[str]:
    i = 0
    while i < len(toks):
        after = skip_wrapper(toks, i)
        if after == i:
            break
        i = after
    return toks[i:]


def leading_assignments(toks: list[str]) -> list[str]:
    """VAR=value words before the command (after wrappers)."""
    out = []
    for t in toks:
        if t.rsplit("/", 1)[-1] in WRAPPERS or t.startswith("-"):
            continue
        if ASSIGNMENT_RE.match(t):
            out.append(t)
        else:
            break
    return out


def git_call(toks: list[str]):
    """(subcommand, args, git_options) if this segment is a git call, else (None, [], [])."""
    toks = strip_wrappers(toks)
    if toks[:2] == ["uv", "run"]:
        toks = strip_wrappers(toks[skip_flags(toks, 2, set()) :])
    if not toks or toks[0].rsplit("/", 1)[-1] != "git":
        return None, [], []
    j, opts = 1, []
    while j < len(toks) and toks[j].startswith("-"):
        if toks[j] in GIT_VALUE_OPTS and j + 1 < len(toks):
            opts.append(f"{toks[j]} {toks[j + 1]}")
            j += 2
        else:
            opts.append(toks[j])
            j += 1
    if j >= len(toks):
        return None, [], opts
    return toks[j], toks[j + 1 :], opts


def nested_command(inner: list[str]) -> list[str]:
    """The lines another shell would run: `bash -c '...'` (one level) or `eval "..."`."""
    if inner[0] == "eval":
        return [" ".join(inner[1:])]
    if inner[0].rsplit("/", 1)[-1] in SHELLS:
        for index, flag in enumerate(inner[1:-1], 2):
            if re.match(r"^-[a-zA-Z]+$", flag) and "c" in flag:
                return inner[index].splitlines()
    return []


def reads_script(line: str) -> bool:
    """True when a shell on this line reads its script from stdin (`bash <<'EOF'`).

    `bash -c 'cat' <<'EOF'` runs its own command; the heredoc is that command's data.
    """
    # Only the command the redirection belongs to: `cat <<'EOF' && bash x` is cat's.
    heads = [strip_wrappers(seg) for seg in segments(lex(line)) if any("<<" in t for t in seg)]
    return any(
        h
        and h[0].rsplit("/", 1)[-1] in SHELLS
        and not any(re.match(r"^-[a-zA-Z]*c[a-zA-Z]*$", t) for t in h[1:])
        # A first operand is a script file, unless `-s` says stdin.
        and (
            any(re.match(r"^-[a-zA-Z]*s[a-zA-Z]*$", t) for t in h[1:])
            or h[1:2] in ([], ["-"])
            or h[1].startswith(("-", "<", "+"))
        )
        for h in heads
    )


def without_quotes(line: str) -> str:
    """The line with quoted words blanked, except a heredoc's own delimiter, and no comment.

    A `<<` or `#` inside quotes is text (`echo "x <<'EOF' # y"`).
    """
    bare = re.sub(
        r"""(<<-?\s*)?("(?:\\.|[^"\\])*"|'[^']*')""",
        lambda m: m.group(0) if m.group(1) else "_",
        line,
    )
    return re.sub(r"(^|\s)#.*$", "", bare)


class Heredoc:
    """An open heredoc: its body is text, not commands - unless a shell reads it."""

    # <<EOF, <<-EOF, <<'END DOC', <<"EOF", <<\\EOF - but not a <<< here-string.
    OPENING = re.compile(r"""(?<!<)<<(?!<)(-?)\s*(?:'([^']+)'|"([^"]+)"|(\\?)([\w.-]+))""")

    def __init__(self, opening: re.Match) -> None:
        tabs, single, double, escaped, plain = opening.groups()
        self.end = single or double or plain
        self.tabs, self.quoted = bool(tabs), bool(single or double or escaped)

    def closes(self, line: str) -> bool:
        return (line.lstrip("\t") if self.tabs else line) == self.end


def live_lines(command: str) -> Iterator[str]:
    """The lines a shell would run, without heredoc bodies."""
    # A backslash-newline continues the line: join first, or `git \\<newline>commit` hides.
    command = re.sub(r"\\\r?\n", " ", command)
    heredoc: Heredoc | None = None
    for line in command.splitlines():
        if heredoc is None:
            yield line
            bare = without_quotes(line)
            opened = Heredoc.OPENING.search(bare)
            if opened and not reads_script(bare):
                heredoc = Heredoc(opened)
        elif heredoc.closes(line):
            heredoc = None
        elif not heredoc.quoted:  # in an unquoted one (<<EOF) the substitutions still run
            runs = re.findall(r"`([^`]*)`|\$\(([^)]*)\)", line)
            yield " ; ".join(a or b for a, b in runs)


def all_segments(command: str) -> Iterator[list[str]]:
    for line in live_lines(command):
        # Substitutions run inside double quotes too: check each one on its own
        # (single-quoted text is literal, so drop it first).
        live = re.sub(r"'[^']*'", "", line)
        inner = [a or b for a, b in re.findall(r"`([^`]*)`|\$\(([^()]*)\)", live)]
        for text in [line, *inner]:
            yield from segments(lex(text))


def plain_parts(command: str) -> list[list[str]]:
    """The words of each simple command, for commands that are not nested in another shell.

    Heredoc bodies, comments, substitutions and redirections are left out; quoted text is one
    word with its real value (a path with spaces, a commit message of many lines).
    """
    text = re.sub(r"\\\r?\n", " ", command)
    text = re.sub(
        r"""<<-?\s*(['"]?)([\w.-]+)\1([^\n]*)\n.*?(\n\s*\2(?![\w.-])|\Z)""",
        r"\3 ",
        text,
        flags=re.S,
    )
    quoted: list[str] = []

    def keep(match: re.Match) -> str:
        quoted.append(re.sub(r"\\(.)", r"\1", match.group(0)[1:-1]))
        return f"\0{len(quoted) - 1}\0"

    text = re.sub(r""""(?:\\.|[^"\\])*"|'[^']*'""", keep, text)
    text = re.sub(r"\$\([^()]*\)|`[^`]*`", "_", text)
    text = re.sub(r"(^|\s)#[^\n]*", " ", text)
    text = re.sub(r"\d?>>?\s*(&\d|&?[^\s;&|]+)", " ", text)
    words = [part.split() for part in re.split(r"[;&|\n()]+", text)]
    value = lambda m: quoted[int(m.group(1))]  # noqa: E731 - used once, on the next line
    return [[re.sub("\0(\\d+)\0", value, word) for word in part] for part in words if part]
