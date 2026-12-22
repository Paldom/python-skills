#!/usr/bin/env python3
"""PreToolUse hook (matcher: Bash): enforce the owner-only git policy before it runs.

AGENTS.md: never `git commit` or `git push` — every change stays in the working
tree for the owner to review. A rule in prose is a wish; this hook is the contract.
Exit 2 blocks the tool call and feeds stderr back to Claude. Deny only the
deterministic, unambiguous case (a git commit/push in command position, also
inside `bash -c '...'`, `eval`, backticks and behind sudo/env/time/timeout/xargs
wrappers); everything else passes
through to the normal permission flow.

Scope honesty: this guards the *agent's* Bash tool as a convenience. It is not a
security boundary — humans and other processes are not covered, and the
server-side `main` ruleset (force-push and required checks) is the real gate.
"""

from __future__ import annotations

import json
import re
import shlex
import sys

OWNER_ONLY = {"commit", "push"}
OPERATORS = {";", "&&", "||", "|", "&", ";;"}
GROUPING = {"(", ")", "{", "}", "((", "))"}
WRAPPERS = {"sudo", "command", "nohup", "time", "env", "doas"}
# Wrappers that take positional arguments before the real command (`timeout 5 git push`).
PASS_THROUGH = {"timeout", "nice", "ionice", "stdbuf", "xargs", "caffeinate"}
XARGS_VALUE_FLAGS = {"-I", "-J", "-L", "-n", "-P", "-s", "-a", "-d", "-E", "-R", "-S"}
WRAPPER_ARG_RE = re.compile(r"^(-.*|\d+(\.\d+)?[smhd]?)$")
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


def strip_wrappers(toks: list[str]) -> list[str]:
    i = 0
    while i < len(toks):
        t = toks[i]
        base = t.rsplit("/", 1)[-1]
        if t in KEYWORDS:
            i += 1
            continue
        if base in WRAPPERS:
            i += 1
            # consume the wrapper's own flags (sudo -E, env -i, sudo -u user ...)
            while i < len(toks) and (toks[i].startswith("-") or (base == "env" and "=" in toks[i])):
                i += 2 if toks[i] in WRAPPER_VALUE_FLAGS else 1
            continue
        if base in PASS_THROUGH:
            i += 1
            if base == "xargs":
                # Skip xargs' own options and their values (`-n 1`, `-a file`); what follows
                # is the command it runs. `{}` never gets here: segments() splits on it.
                while i < len(toks) and toks[i].startswith("-"):
                    i += 2 if toks[i] in XARGS_VALUE_FLAGS else 1
                continue
            while i < len(toks) and WRAPPER_ARG_RE.match(toks[i]):
                i += 1
            continue
        if "=" in t and not t.startswith("-") and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            i += 1  # leading VAR=value assignment
            continue
        break
    return toks[i:]


def git_subcommand(toks: list[str]) -> str | None:
    """Return git's subcommand if this segment is a git call, else None."""
    toks = strip_wrappers(toks)
    if not toks or toks[0].rsplit("/", 1)[-1] != "git":
        return None
    j = 1
    while j < len(toks) and toks[j].startswith("-"):
        j += 2 if toks[j] in GIT_VALUE_OPTS else 1
    return toks[j] if j < len(toks) else None


def check_segment(toks: list[str]) -> str | None:
    # One level of `bash -c '...'` unwrapping (also -lc, -xec, etc.).
    inner = strip_wrappers(toks)
    if inner and inner[0].rsplit("/", 1)[-1] in SHELLS:
        for idx in range(1, len(inner)):
            t = inner[idx]
            if re.match(r"^-[a-zA-Z]+$", t) and "c" in t and idx + 1 < len(inner):
                for seg in segments(lex(inner[idx + 1])):
                    verdict = check_segment(seg)
                    if verdict:
                        return verdict
                break
    if inner and inner[0] == "eval":  # `eval "git push"`: the argument is the command
        for seg in segments(lex(" ".join(inner[1:]))):
            verdict = check_segment(seg)
            if verdict:
                return verdict
    sub = git_subcommand(toks)
    if sub in OWNER_ONLY:
        return (
            f"Blocked: `git {sub}` is owner-only in this repo (AGENTS.md). Leave the "
            "change in the working tree, run `make check`, and report what changed — "
            "the owner reviews and commits."
        )
    return None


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


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0  # unparseable event: never block on our own bug
    command = (payload.get("tool_input") or {}).get("command") or ""
    if not command:
        return 0
    # A newline separates commands exactly like `;` — lex line by line so a
    # multi-line script cannot hide `git push` behind an innocent first line.
    # A backslash-newline continues the line: join first, or `git \<newline>commit` hides.
    command = re.sub(r"\\\r?\n", " ", command)
    heredoc_end, heredoc_quoted, heredoc_tabs = None, False, False
    for line in command.splitlines():
        # A heredoc body is text, not commands - unless a shell reads it. In an unquoted
        # one (<<EOF) the substitutions still run, so those are checked.
        if heredoc_end is not None:
            if (line.lstrip("\t") if heredoc_tabs else line) == heredoc_end:
                heredoc_end = None
                continue
            if heredoc_quoted:
                continue
            runs = re.findall(r"`([^`]*)`|\$\(([^)]*)\)", line)
            line = " ; ".join(a or b for a, b in runs)
        # A `<<` or `#` inside quotes is text (`echo "x <<'EOF' # y"`): blank out quoted
        # words first, except a heredoc's own delimiter, then drop the comment.
        bare = re.sub(
            r"""(<<-?\s*)?("(?:\\.|[^"\\])*"|'[^']*')""",
            lambda m: m.group(0) if m.group(1) else "_",
            line,
        )
        bare = re.sub(r"(^|\s)#.*$", "", bare)
        # <<EOF, <<-EOF, <<'END DOC', <<"EOF", <<\\EOF - but not a <<< here-string.
        opened = re.search(r"""(?<!<)<<(?!<)(-?)\s*(?:'([^']+)'|"([^"]+)"|(\\?)([\w.-]+))""", bare)
        if opened and heredoc_end is None and not reads_script(bare):
            tabs, single, double, escaped, plain = opened.groups()
            heredoc_end = single or double or plain
            heredoc_tabs, heredoc_quoted = bool(tabs), bool(single or double or escaped)
        # Substitutions run inside double quotes too: check each one on its own
        # (single-quoted text is literal, so drop it first).
        live = re.sub(r"'[^']*'", "", line)
        inner_cmds = [a or b for a, b in re.findall(r"`([^`]*)`|\$\(([^()]*)\)", live)]
        for seg in [s for cmd in [line, *inner_cmds] for s in segments(lex(cmd))]:
            verdict = check_segment(seg)
            if verdict:
                sys.stderr.write(verdict + "\n")
                return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
