#!/usr/bin/env python3
"""KubePulse cluster guard: a Claude Code PreToolUse hook.

Contract: docs/specs/cluster-guard.md. Python 3.8+, standard library only.

The hook reads the PreToolUse JSON on stdin. A Bash or PowerShell command is
allowed (exit 0) unless it would change a Kubernetes cluster whose effective
context is not a sandbox listed in .claude/sandbox-contexts. A blocked command
exits 2 with the reasons on stderr.

This is a seatbelt against accidents, not a sandbox. Scripts are opaque to it,
so every mutating script also calls require_sandbox_context (testbed/lib.sh).
"""

from __future__ import annotations

import base64
import binascii
import fnmatch
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

# --------------------------------------------------------------------------
# Policy constants
# --------------------------------------------------------------------------

DEFAULT_SANDBOX_PATTERNS = ["kind-kubepulse-*"]
KIND_NAME_PATTERN = "kubepulse-*"
SANDBOX_CONTAINER_PATTERN = "kubepulse-*"
PROTECTED_NAMESPACES = frozenset({"kube-system", "kube-public", "kube-node-lease", "default"})
NAMESPACE_KINDS = frozenset({"ns", "namespace", "namespaces", "project", "projects"})

# Environment variables that decide which cluster a tool talks to.
SENSITIVE_VARS = ("KUBECONFIG", "HELM_KUBECONTEXT", "HELM_KUBEAPISERVER", "KIND_CLUSTER_NAME")

CLUSTER_TOOLS = frozenset({"kubectl", "oc", "helm", "kind", "calicoctl", "kubectx"})
TOOL_MENTION_RE = re.compile(
    r"(?i)(?<![\w.-])(?:kubectl|oc|helm|kind|calicoctl|kubectx)(?:\.exe)?(?![\w.-])"
)

KUBECTL_READ_ONLY = frozenset({
    "get", "describe", "logs", "top", "explain", "api-resources", "api-versions",
    "version", "config", "diff", "wait", "events", "port-forward", "cluster-info",
    "completion", "kustomize", "options", "help", "plugin",
})
KUBECTL_READ_ONLY_PAIRS = frozenset({
    ("rollout", "status"), ("rollout", "history"), ("auth", "can-i"),
    ("auth", "whoami"), ("apply", "view-last-applied"),
})
OC_READ_ONLY = frozenset({"whoami", "status", "projects"})
OC_CONTEXT_SWITCHERS = frozenset({"login", "logout", "project"})
KUBECTL_VALUE_FLAGS = frozenset({
    "--context", "--kubeconfig", "--cluster", "--user", "-n", "--namespace", "-s",
    "--server", "--token", "--as", "--as-group", "--as-uid", "--certificate-authority",
    "--client-certificate", "--client-key", "--cache-dir", "--request-timeout",
    "--tls-server-name", "--log-file", "--log-dir", "-v", "--v", "--vmodule",
    "--profile", "--profile-output", "--password", "--username", "-o", "--output",
    "-l", "--selector", "-f", "--filename", "-c", "--container", "--type",
    "--field-selector", "--sort-by", "--template", "-L", "--label-columns", "--for",
    "--timeout", "--grace-period", "--cascade", "--overrides", "--image", "-k",
    "--kustomize", "--field-manager", "--subresource", "-p", "--patch",
})

HELM_READ_ONLY = frozenset({
    "template", "lint", "show", "inspect", "list", "ls", "status", "get", "history",
    "hist", "repo", "search", "diff", "version", "env", "help", "completion", "create",
    "package", "dependency", "dep", "dependencies", "pull", "fetch", "verify", "plugin",
    "registry",
})
HELM_VALUE_FLAGS = frozenset({
    "--kube-context", "--kubeconfig", "-n", "--namespace", "--kube-apiserver",
    "--kube-token", "--kube-as-user", "--kube-as-group", "--kube-ca-file",
    "--registry-config", "--repository-cache", "--repository-config", "--burst-limit",
    "--qps", "--kube-tls-server-name", "-f", "--values", "--set", "--set-string",
    "--set-file", "--set-json", "--set-literal", "--version", "--timeout", "-o",
    "--output", "--repo", "--description", "--post-renderer", "--post-renderer-args",
    "--username", "--password", "--cert-file", "--key-file", "--ca-file", "--max",
    "--revision", "--name-template", "--history-max",
})

KIND_READ_ONLY = frozenset({"get", "export", "build", "version", "completion", "help"})
KIND_VALUE_FLAGS = frozenset({
    "--name", "-n", "--kubeconfig", "--config", "--image", "--wait", "--retain",
    "--loglevel", "-v", "--verbosity",
})

CALICOCTL_READ_ONLY = frozenset({"get", "version", "convert", "help"})
CALICOCTL_READ_ONLY_PAIRS = frozenset({("node", "status"), ("ipam", "show")})
CALICOCTL_VALUE_FLAGS = frozenset({
    "--context", "--config", "-c", "-f", "--filename", "-o", "--output", "-n",
    "--namespace", "-l", "--log-level",
})

POSIX_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "ash", "mksh"})
POWERSHELLS = frozenset({"powershell", "pwsh"})
BASH_RESERVED_SKIP = frozenset({
    "if", "then", "else", "elif", "fi", "do", "done", "while", "until", "!", "{", "}",
    "esac", "coproc",
})
BASH_HEADER_WORDS = frozenset({"for", "select", "case"})

ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(\+?)=(.*)$", re.S)
PS_ENV_ASSIGN_RE = re.compile(r"(?i)^\$env:([A-Za-z_][A-Za-z0-9_]*)(?:\s*=(.*))?$", re.S)
PS_ENV_PATH_RE = re.compile(r"(?i)^env:[\\/]?([A-Za-z_][A-Za-z0-9_]*)$")
UNKNOWN = "\x00unknown"
MAX_DEPTH = 12

# Rule 18: only the user widens the allowlist. The variable is honoured from the hook's own
# environment (and by testbed/lib.sh from the script's), so a command must never set it.
SANDBOX_ENV_VAR = "KUBEPULSE_SANDBOX_CONTEXTS"
SANDBOX_VAR_SET_RE = re.compile(
    r"(?i)"
    # NAME=, NAME+=, ${NAME:=…}, ${NAME=…} (inline, export, env, declare, local, cmd `set`)
    r"(?<![$\w])KUBEPULSE_SANDBOX_CONTEXTS(?:\+|:)?=(?!=)"
    # PowerShell $env:NAME = …, ${env:NAME} += …
    r"|\$\{?env:KUBEPULSE_SANDBOX_CONTEXTS\}?\s*\+?=(?!=)"
    # builtins that set or export a named variable: export NAME, read NAME, setx NAME …
    r"|\b(?:export|declare|typeset|local|readonly|read|mapfile|readarray|setx)\b[^\n;&|]*?"
    r"(?<![$\w:{])KUBEPULSE_SANDBOX_CONTEXTS\b"
    r"|\bprintf\b[^\n;&|]*?-v\s*['\"]?KUBEPULSE_SANDBOX_CONTEXTS\b"
    # PowerShell providers and .NET
    r"|\b(?:set-item|si|new-item|ni|set-variable|sv|new-variable|nv)\b[^\n;|]*?\bKUBEPULSE_SANDBOX_CONTEXTS\b"
    r"|SetEnvironmentVariable\s*\(\s*['\"]KUBEPULSE_SANDBOX_CONTEXTS\b"
)
# The allowlist file, or a glob that could reach it.
ALLOWLIST_FILE_RE = re.compile(
    r"(?i)sandbox-cont|\.claude[\\/]+[^\s'\"]*[*?\[]|sandbox[^\s'\"]*[*?\[]"
)
# Commands that only read a file they name (rule 18). Wrappers such as sudo are not readers.
ALLOWLIST_READERS = frozenset({
    "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep", "wc", "ls", "stat", "file",
    "diff", "cmp", "md5sum", "sha1sum", "sha256sum", "sha512sum", "get-content", "gc", "type",
    "select-string", "sls", "test-path", "get-item", "gi", "get-childitem", "gci", "dir",
    "get-filehash", "findstr",
})
GIT_ALLOWLIST_SUBCOMMANDS = frozenset({
    "add", "blame", "check-ignore", "commit", "diff", "grep", "log", "ls-files", "show", "status",
})
GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})

BLOCK_FOOTER = (
    "Do not work around this guard: no bash -c, eval or PowerShell wrappers, no scripts "
    "written to get past it, no context switching. Stop and ask the user. Only the user "
    "edits .claude/sandbox-contexts (docs/specs/cluster-guard.md)."
)


class ParseError(ValueError):
    """The command could not be tokenised."""


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------


@dataclass
class Word:
    text: str
    dollar: bool = False  # contains an expansion that was not single-quoted
    quoted: bool = False


@dataclass
class Segment:
    words: List[Word] = field(default_factory=list)
    substitutions: List[str] = field(default_factory=list)
    heredocs: List[str] = field(default_factory=list)
    redirects: List[str] = field(default_factory=list)  # output redirection targets (rule 18)
    piped: bool = False  # stdin comes from a pipe


def _scan_paren(s: str, i: int, dialect: str) -> Tuple[str, int]:
    """s[i] == '('. Return (body, index after the matching ')')."""
    depth = 0
    j = i
    n = len(s)
    while j < n:
        ch = s[j]
        if ch == "\\" and dialect == "bash":
            j += 2
            continue
        if ch == "`" and dialect == "powershell":
            j += 2
            continue
        if ch == "'" and dialect in ("bash", "powershell"):
            k = s.find("'", j + 1)
            if k < 0:
                raise ParseError("unterminated single quote")
            j = k + 1
            continue
        if ch == '"':
            k = j + 1
            while k < n and s[k] != '"':
                if s[k] in ("\\" if dialect == "bash" else "`"):
                    k += 1
                k += 1
            if k >= n:
                raise ParseError("unterminated double quote")
            j = k + 1
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return s[i + 1 : j], j + 1
        j += 1
    raise ParseError("unbalanced parenthesis")


def _scan_backtick(s: str, i: int) -> Tuple[str, int]:
    """s[i] == '`' (bash). Return (body, index after the closing backtick)."""
    j = i + 1
    out: List[str] = []
    while j < len(s):
        ch = s[j]
        if ch == "\\" and j + 1 < len(s):
            out.append(s[j + 1] if s[j + 1] in "`\\$" else ch + s[j + 1])
            j += 2
            continue
        if ch == "`":
            return "".join(out), j + 1
        out.append(ch)
        j += 1
    raise ParseError("unterminated backtick")


class Lexer:
    """Split a command into segments of words, per shell dialect.

    Dialects: "bash" (POSIX shells), "powershell" and "cmd". Command and
    process substitution bodies are collected for recursive analysis; heredoc
    bodies are kept apart from the words; comments are dropped.
    """

    def __init__(self, text: str, dialect: str) -> None:
        self.s = text
        self.n = len(text)
        self.i = 0
        self.d = dialect
        self.segments: List[Segment] = []
        self.seg = Segment()
        self.buf: List[str] = []
        self.in_word = False
        self.dollar = False
        self.quoted = False
        self.expect_target = False
        self.target_is_herestring = False
        self.target_is_output = False
        self.pending_heredocs: List[Tuple[str, bool, Segment]] = []

    # -- word and segment boundaries
    def _end_word(self) -> None:
        if self.in_word:
            word = Word("".join(self.buf), self.dollar, self.quoted)
            if self.expect_target:
                if self.target_is_herestring:  # `cmd <<< "text"` feeds text to stdin
                    self.seg.heredocs.append(word.text)
                elif self.target_is_output:
                    self.seg.redirects.append(word.text)
                self.expect_target = False
                self.target_is_herestring = False
                self.target_is_output = False
            else:
                self.seg.words.append(word)
        self.buf = []
        self.in_word = False
        self.dollar = False
        self.quoted = False

    def _end_segment(self, sep: str) -> None:
        self._end_word()
        self.expect_target = False
        self.target_is_herestring = False
        self.target_is_output = False
        self.segments.append(self.seg)
        self.seg = Segment(piped=sep in ("|", "|&"))

    def _add(self, text: str, *, quoted: bool = False, dollar: bool = False) -> None:
        self.buf.append(text)
        self.in_word = True
        self.quoted = self.quoted or quoted
        self.dollar = self.dollar or dollar

    # -- main loop
    def run(self) -> List[Segment]:
        while self.i < self.n:
            self._step()
        self._end_segment("")
        return [g for g in self.segments if g.words or g.substitutions or g.heredocs]

    def _peek(self, k: int = 1) -> str:
        j = self.i + k
        return self.s[j] if j < self.n else ""

    def _step(self) -> None:
        s, d = self.s, self.d
        c = s[self.i]
        nxt = self._peek()

        if c in " \t\r":
            self._end_word()
            self.i += 1
        elif c == "\n":
            self._end_segment("\n")
            self.i += 1
            self._read_heredocs()
        elif c == "#" and not self.in_word and d != "cmd":
            while self.i < self.n and s[self.i] != "\n":
                self.i += 1
        elif d == "powershell" and c == "<" and nxt == "#":
            end = s.find("#>", self.i + 2)
            if end < 0:
                raise ParseError("unterminated block comment")
            self.i = end + 2
        elif d == "powershell" and c == "@" and nxt in ("'", '"') and not self.in_word and self._herestring():
            pass
        elif c == "\\" and d == "bash":
            if nxt == "\n":
                self.i += 2
            elif nxt:
                self._add(nxt, quoted=True)
                self.i += 2
            else:
                self._add("\\")
                self.i += 1
        elif c == "`" and d == "powershell":
            if nxt == "\n":
                self.i += 2
            elif nxt:
                self._add(nxt, quoted=True)
                self.i += 2
            else:
                self.i += 1
        elif c == "^" and d == "cmd":
            if nxt == "\n":
                self.i += 2
            elif nxt:
                self._add(nxt, quoted=True)
                self.i += 2
            else:
                self.i += 1
        elif c == "'" and d == "bash":
            end = s.find("'", self.i + 1)
            if end < 0:
                raise ParseError("unterminated single quote")
            self._add(s[self.i + 1 : end], quoted=True)
            self.i = end + 1
        elif c == "'" and d == "powershell":
            self._ps_single_quote()
        elif c == '"':
            self._double_quote()
        elif c == "`" and d == "bash":
            body, end = _scan_backtick(s, self.i)
            self.seg.substitutions.append(body)
            self._add(s[self.i : end], dollar=True)
            self.i = end
        elif c == "$" and nxt == "{" and d == "powershell":
            end = s.find("}", self.i + 2)
            if end < 0:
                raise ParseError("unterminated ${...} variable")
            self._add(s[self.i : end + 1], dollar=True)
            self.i = end + 1
        elif c == "$" and nxt == "(" and d in ("bash", "powershell"):
            body, end = _scan_paren(s, self.i + 1, d)
            self.seg.substitutions.append(body)
            self._add(s[self.i : end], dollar=True)
            self.i = end
        elif c == "$" and d in ("bash", "powershell"):
            self._add("$", dollar=True)
            self.i += 1
        elif c in "<>" and nxt == "(" and d == "bash" and not self.in_word:
            body, end = _scan_paren(s, self.i + 1, d)
            self.seg.substitutions.append(body)
            self._add(s[self.i : end], dollar=True)
            self.i = end
        elif c in "<>":
            self._redirection()
        elif c == "&":
            if nxt == "&":
                self._end_segment("&&")
                self.i += 2
            elif nxt == ">" and d == "bash":
                self._end_word()
                self.i += 2
                if self._peek(0) == ">":
                    self.i += 1
                self.expect_target = True
                self.target_is_output = True
            else:
                self._end_segment("&")
                self.i += 1
        elif c == "|":
            if nxt == "|":
                self._end_segment("||")
                self.i += 2
            elif nxt == "&" and d == "bash":
                self._end_segment("|&")
                self.i += 2
            else:
                self._end_segment("|")
                self.i += 1
        elif c == ";":
            self._end_segment(";")
            self.i += 1
        elif c in "()":
            self._end_segment(c)
            self.i += 1
        elif c in "{}" and d == "powershell":
            self._end_segment(c)
            self.i += 1
        else:
            self._add(c)
            self.i += 1

    def _ps_single_quote(self) -> None:
        s = self.s
        j = self.i + 1
        out: List[str] = []
        while True:
            if j >= self.n:
                raise ParseError("unterminated single quote")
            if s[j] == "'":
                if j + 1 < self.n and s[j + 1] == "'":
                    out.append("'")
                    j += 2
                    continue
                break
            out.append(s[j])
            j += 1
        self._add("".join(out), quoted=True)
        self.i = j + 1

    def _double_quote(self) -> None:
        s, d = self.s, self.d
        j = self.i + 1
        out: List[str] = []
        dollar = False
        while True:
            if j >= self.n:
                raise ParseError("unterminated double quote")
            ch = s[j]
            if ch == '"':
                if d in ("powershell", "cmd") and j + 1 < self.n and s[j + 1] == '"':
                    out.append('"')
                    j += 2
                    continue
                break
            if d == "bash" and ch == "\\" and j + 1 < self.n and s[j + 1] in '"\\$`\n':
                if s[j + 1] != "\n":
                    out.append(s[j + 1])
                j += 2
                continue
            if d == "powershell" and ch == "`" and j + 1 < self.n:
                out.append(s[j + 1])
                j += 2
                continue
            if d in ("bash", "powershell") and ch == "$" and j + 1 < self.n and s[j + 1] == "(":
                body, end = _scan_paren(s, j + 1, d)
                self.seg.substitutions.append(body)
                out.append(s[j:end])
                dollar = True
                j = end
                continue
            if d == "bash" and ch == "`":
                body, end = _scan_backtick(s, j)
                self.seg.substitutions.append(body)
                out.append(s[j:end])
                dollar = True
                j = end
                continue
            if ch == "$" and d in ("bash", "powershell"):
                dollar = True
            out.append(ch)
            j += 1
        self._add("".join(out), quoted=True, dollar=dollar)
        self.i = j + 1

    def _herestring(self) -> bool:
        """PowerShell @' ... '@ or @" ... "@ starting at self.i. True if consumed."""
        s = self.s
        quote = s[self.i + 1]
        eol = s.find("\n", self.i + 2)
        if eol < 0 or s[self.i + 2 : eol].strip():
            return False
        close = s.find("\n" + quote + "@", eol)
        if close < 0:
            raise ParseError("unterminated here-string")
        body = s[eol + 1 : close].rstrip("\r")
        dollar = False
        if quote == '"':
            k = body.find("$(")
            while k >= 0:
                sub, end = _scan_paren(body, k + 1, "powershell")
                self.seg.substitutions.append(sub)
                dollar = True
                k = body.find("$(", end)
        self._add(body, quoted=True, dollar=dollar)
        self.i = close + 3
        return True

    def _redirection(self) -> None:
        s, d = self.s, self.d
        current = "".join(self.buf)
        if self.in_word and not self.quoted and (current.isdigit() or (d == "powershell" and current == "*")):
            self.buf, self.in_word, self.dollar, self.quoted = [], False, False, False
        else:
            self._end_word()
        if d == "bash" and s.startswith("<<<", self.i):
            self.i += 3
            self.expect_target = True
            self.target_is_herestring = True
            return
        if d == "bash" and s.startswith("<<", self.i):
            strip = s.startswith("<<-", self.i)
            self.i += 3 if strip else 2
            while self.i < self.n and s[self.i] in " \t":
                self.i += 1
            delim: List[str] = []
            while self.i < self.n and s[self.i] not in " \t\n;&|()<>":
                if s[self.i] not in "'\"\\":
                    delim.append(s[self.i])
                self.i += 1
            self.pending_heredocs.append(("".join(delim), strip, self.seg))
            return
        self.target_is_output = s[self.i] == ">"
        self.i += 1  # the first < or >
        if self.i < self.n and s[self.i] in "<>":
            self.i += 1
        if self.i < self.n and s[self.i] == "|":
            self.i += 1
        if self.i < self.n and s[self.i] == "&":
            self.i += 1
            k = self.i
            while k < self.n and (s[k].isdigit() or s[k] == "-"):
                k += 1
            if k > self.i:
                self.i = k
                return
        self.expect_target = True

    def _read_heredocs(self) -> None:
        for delim, strip, seg in self.pending_heredocs:
            lines: List[str] = []
            while self.i < self.n:
                eol = self.s.find("\n", self.i)
                line = self.s[self.i : eol if eol >= 0 else self.n]
                self.i = eol + 1 if eol >= 0 else self.n
                check = line.rstrip("\r")
                if strip:
                    check = check.lstrip("\t")
                if check == delim:
                    break
                lines.append(line)
            seg.heredocs.append("\n".join(lines))
        self.pending_heredocs = []


def lex(text: str, dialect: str) -> List[Segment]:
    return Lexer(text, dialect).run()


# --------------------------------------------------------------------------
# Shell state and kubeconfig resolution
# --------------------------------------------------------------------------


@dataclass
class State:
    env: Dict[str, str]
    shell_vars: Dict[str, str]
    cwd: Optional[str]
    overrides: Dict[str, str]  # kubeconfig key -> context switched to earlier (shared)
    remote: Optional[str] = None
    trusted_sandbox: bool = False

    def child(self) -> "State":
        return State(
            env=dict(self.env),
            shell_vars=dict(self.shell_vars),
            cwd=self.cwd,
            overrides=self.overrides,
            remote=self.remote,
            trusted_sandbox=self.trusted_sandbox,
        )

    def mark_unknown(self) -> None:
        """The environment may have changed in a way the guard cannot follow."""
        for var in SENSITIVE_VARS:
            self.env[var] = UNKNOWN
            self.shell_vars.pop(var, None)


@dataclass
class Target:
    context: Optional[str]  # None = unknown
    how: str
    sandbox: bool = False  # trusted without a pattern check (kind node container)


def _native_path(p: str) -> str:
    if os.name == "nt":
        m = re.match(r"^/([a-zA-Z])(/.*)?$", p)
        if m:
            return m.group(1).upper() + ":" + (m.group(2) or "/")
    return p


def split_kubeconfig(value: str) -> List[str]:
    if os.name == "nt":
        parts: List[str] = []
        for chunk in value.split(";"):
            if re.match(r"^[A-Za-z]:[\\/]", chunk) or ":" not in chunk:
                parts.append(chunk)
            else:
                parts.extend(chunk.split(":"))
    else:
        parts = value.split(":")
    return [_native_path(p) for p in parts if p]


_CURRENT_CONTEXT_RE = re.compile(r"""(?m)^current-context:[ \t]*["']?([^"'#\r\n]*?)["']?[ \t]*(?:#.*)?$""")


def read_current_context(paths: List[str]) -> Optional[str]:
    for p in paths:
        try:
            text = Path(p).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        value: Optional[str] = None
        if text.lstrip().startswith("{"):
            try:
                data = json.loads(text)
                if isinstance(data, dict) and isinstance(data.get("current-context"), str):
                    value = data["current-context"]
            except ValueError:
                value = None
        else:
            m = _CURRENT_CONTEXT_RE.search(text)
            value = m.group(1).strip() if m else None
        if value:
            return value
    return None


def tool_name(text: str) -> str:
    name = re.split(r"[\\/]", text)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------


@dataclass
class Decision:
    allowed: bool
    reasons: List[str]
    patterns: List[str]

    def message(self) -> str:
        lines = ["KubePulse cluster guard blocked this command:"]
        lines += ["- " + r for r in self.reasons]
        lines.append("Sandbox contexts allowed for changes: " + ", ".join(self.patterns) + ".")
        lines.append(BLOCK_FOOTER)
        return "\n".join(lines)


class Analyzer:
    def __init__(self, env: Mapping[str, str], project_dir: str) -> None:
        self.base_env = dict(env)
        self.reasons: List[str] = []
        self.patterns = load_sandbox_patterns(project_dir, env)
        self.home = _native_path(
            env.get("HOME") or env.get("USERPROFILE") or str(Path.home())
        )
        self._profile_vars: Optional[frozenset] = None

    # -- helpers
    def block(self, reason: str) -> None:
        if reason not in self.reasons:
            self.reasons.append(reason)

    def is_sandbox(self, context: str) -> bool:
        return any(fnmatch.fnmatchcase(context, p) for p in self.patterns)

    def profile_vars(self) -> frozenset:
        """Sensitive variables that a shell profile sets (the hook cannot see their values)."""
        if self._profile_vars is None:
            found = set()
            names = (
                ".bashrc", ".bash_profile", ".bash_login", ".profile", ".zshrc", ".zprofile",
                ".zshenv", "Documents/WindowsPowerShell/Microsoft.PowerShell_profile.ps1",
                "Documents/WindowsPowerShell/profile.ps1",
                "Documents/PowerShell/Microsoft.PowerShell_profile.ps1",
                "Documents/PowerShell/profile.ps1",
            )
            for name in names:
                try:
                    text = (Path(self.home) / name).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for var in SENSITIVE_VARS:
                    if re.search(r"(?i)(\b%s\s*=|env:%s\b)" % (var, var), text):
                        found.add(var)
            self._profile_vars = frozenset(found)
        return self._profile_vars

    def lookup(
        self, name: str, inline: Mapping[str, str], state: State, *, exported_only: bool = False
    ) -> Optional[str]:
        """Find a variable. Shell (unexported) variables count only for $-expansion in the command."""
        scopes = (inline, state.env) if exported_only else (inline, state.shell_vars, state.env)
        for scope in scopes:
            if name in scope:
                return scope[name]
        if os.name == "nt":
            for scope in scopes:
                for key, value in scope.items():
                    if key.upper() == name.upper():
                        return value
        return None

    def expand(self, word: Word, inline: Mapping[str, str], state: State) -> Optional[str]:
        """Expand $VAR, ${VAR}, $env:VAR and a leading ~. None if unresolvable."""
        text = word.text
        if word.dollar:
            if "$(" in text or "`" in text:
                return None
            unresolved = []

            def repl(m: "re.Match[str]") -> str:
                name = m.group(1) or m.group(2) or m.group(3) or m.group(4)
                value = self.lookup(name, inline, state)
                if value is None or value == UNKNOWN:
                    unresolved.append(name)
                    return ""
                return value

            text = re.sub(
                r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)(?![:\w])|(?i:\$env:)([A-Za-z_]\w*)|\$\{(?i:env:)(\w+)\}",
                repl,
                text,
            )
            if unresolved or "$" in text:
                return None
        if text == "~" or text.startswith("~/") or text.startswith("~\\"):
            text = self.home + text[1:]
        return text

    def assignment(self, word: Word, inline: Mapping[str, str], state: State) -> Tuple[str, str]:
        """Parse NAME=value (or NAME+=value, which is treated as unknown)."""
        m = ASSIGN_RE.match(word.text)
        assert m is not None
        if m.group(2):
            return m.group(1), UNKNOWN
        value = self.expand(Word(m.group(3), word.dollar), inline, state)
        return m.group(1), UNKNOWN if value is None else value

    def var(self, name: str, inline: Mapping[str, str], state: State) -> Optional[str]:
        """Value of a sensitive variable as the tool will see it; UNKNOWN if uncertain."""
        if name in inline:
            return inline[name]
        value = self.lookup(name, {}, state, exported_only=True)
        if value is None and name in self.profile_vars():
            return UNKNOWN
        return value

    # -- kubeconfig and context
    def kubeconfig_paths(
        self, state: State, inline: Mapping[str, str], flag: Optional[Word]
    ) -> Tuple[Optional[List[str]], str]:
        if flag is not None:
            value = self.expand(flag, inline, state)
            if value is None:
                return None, "the --kubeconfig value uses an unresolved variable"
            source = "--kubeconfig " + value
        else:
            env_value = self.var("KUBECONFIG", inline, state)
            if env_value == UNKNOWN:
                return None, "KUBECONFIG may have been changed in a way the guard cannot follow"
            if env_value:
                value, source = env_value, "KUBECONFIG=" + env_value
            else:
                value = str(Path(self.home) / ".kube" / "config")
                source = "the default kubeconfig"
        paths = []
        for p in split_kubeconfig(value):
            if not os.path.isabs(p):
                if state.cwd is None:
                    return None, "a relative kubeconfig path after an unknown cd"
                p = os.path.join(state.cwd, p)
            paths.append(os.path.normcase(os.path.normpath(p)))
        return paths, source

    def target(
        self,
        state: State,
        inline: Mapping[str, str],
        *,
        context_flag: Optional[Word] = None,
        kubeconfig_flag: Optional[Word] = None,
        server_override: Optional[str] = None,
        helm: bool = False,
    ) -> Target:
        if state.trusted_sandbox:
            return Target(None, "inside a kubepulse-* kind node container", sandbox=True)
        if state.remote:
            return Target(None, "it runs on another host (%s), whose context is unknown" % state.remote)
        if server_override:
            return Target(None, "%s overrides the cluster of the context" % server_override)
        if context_flag is not None:
            value = self.expand(context_flag, inline, state)
            if value is None:
                return Target(None, "the context flag uses an unresolved variable")
            if value:
                return Target(value, "explicit context flag")
        if helm:
            if self.var("HELM_KUBEAPISERVER", inline, state):
                return Target(None, "HELM_KUBEAPISERVER overrides the cluster of the context")
            value = self.var("HELM_KUBECONTEXT", inline, state)
            if value == UNKNOWN:
                return Target(None, "HELM_KUBECONTEXT may have been changed in a way the guard cannot follow")
            if value:
                return Target(value, "HELM_KUBECONTEXT")
        paths, source = self.kubeconfig_paths(state, inline, kubeconfig_flag)
        if paths is None:
            return Target(None, source)
        key = "|".join(paths)
        if key in state.overrides:
            switched = state.overrides[key]
            if switched == UNKNOWN:
                return Target(None, "an earlier part of this command switched the context")
            return Target(switched, "context switched earlier in this command")
        current = read_current_context(paths)
        if not current:
            return Target(None, "no current context in %s" % source)
        return Target(current, "current context of %s" % source)

    def set_override(self, state: State, inline: Mapping[str, str], flag: Optional[Word], context: str) -> None:
        paths, _ = self.kubeconfig_paths(state, inline, flag)
        if paths is not None:
            state.overrides["|".join(paths)] = context

    def require_sandbox(self, target: Target, display: str) -> None:
        if target.sandbox:
            return
        if target.context is None:
            self.block("`%s` would change a cluster, but its target context is unknown: %s." % (display, target.how))
        elif not self.is_sandbox(target.context):
            self.block(
                "`%s` would change cluster state in context %r (%s), which is not a sandbox."
                % (display, target.context, target.how)
            )

    # -- entry points
    def analyze_text(self, text: str, dialect: str, state: State, depth: int = 0) -> None:
        if depth > MAX_DEPTH:
            self.block("the command nests too deeply to analyse")
            return
        if SANDBOX_VAR_SET_RE.search(text):
            self.block(
                "the command sets %s, which widens the sandbox allowlist; only the user sets it, "
                "in the environment Claude Code starts with" % SANDBOX_ENV_VAR
            )
        try:
            segments = lex(text, dialect)
        except ParseError as exc:
            if TOOL_MENTION_RE.search(text) or ALLOWLIST_FILE_RE.search(text):
                self.block("the command names a cluster tool or the allowlist but could not be parsed (%s)" % exc)
            return
        if ALLOWLIST_FILE_RE.search(text):
            for seg in segments:
                self._protect_allowlist_file(seg)
        for seg in segments:
            for body in seg.substitutions:
                self.analyze_text(body, dialect, state.child(), depth + 1)
            self.analyze_segment(seg, dialect, state, text, depth)

    def _protect_allowlist_file(self, seg: Segment) -> None:
        """Rule 18: a segment that names .claude/sandbox-contexts may only read it."""
        reason = "only the user edits .claude/sandbox-contexts; read it with the Read tool"
        if any(ALLOWLIST_FILE_RE.search(t) for t in seg.redirects):
            self.block("the command redirects output into .claude/sandbox-contexts; " + reason)
            return
        texts = [w.text for w in seg.words]
        if not any(ALLOWLIST_FILE_RE.search(t) for t in texts + seg.heredocs):
            return
        while texts and ASSIGN_RE.match(texts[0]):
            if ALLOWLIST_FILE_RE.search(texts[0]):
                self.block("the command stores the allowlist path in a variable; " + reason)
                return
            texts.pop(0)
        if not texts:
            return
        name = tool_name(texts[0])
        if name in ALLOWLIST_READERS:
            return
        if name == "git":
            args = texts[1:]
            while args and args[0].startswith("-"):
                args = args[2:] if args[0] in GIT_VALUE_OPTIONS else args[1:]
            if (args and args[0] in GIT_ALLOWLIST_SUBCOMMANDS
                    and not any(t.startswith("--output") for t in args)):
                return
        self.block("`%s` names .claude/sandbox-contexts and is not a plain reader; %s" % (texts[0], reason))

    def analyze_segment(self, seg: Segment, dialect: str, state: State, raw: str, depth: int) -> None:
        words = list(seg.words)
        if not words:
            return
        if dialect == "powershell" and self._powershell_statement(words, seg, state, raw, depth):
            return
        if dialect == "bash":
            assigns: Dict[str, str] = {}
            while words and ASSIGN_RE.match(words[0].text):
                name, value = self.assignment(words[0], assigns, state)
                assigns[name] = value
                words.pop(0)
            if not words:
                for name, value in assigns.items():
                    state.shell_vars[name] = value
                    if name in state.env:
                        state.env[name] = value
                    elif name in SENSITIVE_VARS:
                        state.env[name] = UNKNOWN
                return
            self.run_words(words, assigns, state, dialect, seg, raw, depth)
            return
        self.run_words(words, {}, state, dialect, seg, raw, depth)

    def _powershell_statement(self, words: List[Word], seg: Segment, state: State, raw: str, depth: int) -> bool:
        """Handle PowerShell assignments. True if the segment is fully handled."""
        first = words[0].text
        while re.match(r"^\[[\w.\[\]]+\]$", first) and len(words) > 1:  # type casts
            words.pop(0)
            first = words[0].text
        m = PS_ENV_ASSIGN_RE.match(first)
        if m and (m.group(2) is not None or (len(words) > 1 and words[1].text == "=")):
            name = m.group(1).upper()
            if m.group(2) is not None and m.group(2) != "":
                rest = [Word(m.group(2), words[0].dollar, words[0].quoted)] + words[1:]
            else:
                rest = words[2:] if m.group(2) is None else words[1:]
            if len(rest) == 1:
                value = self.expand(rest[0], {}, state)
                state.env[name] = UNKNOWN if value is None else value
            else:
                if name in SENSITIVE_VARS:
                    state.env[name] = UNKNOWN
                if rest:
                    self.run_words(rest, {}, state, "powershell", seg, raw, depth)
            return True
        if first.startswith("$") and len(words) > 1 and re.match(r"^[-+*/%]?=$", words[1].text):
            if len(words) > 2:
                self.run_words(words[2:], {}, state, "powershell", seg, raw, depth)
            return True
        return False

    # -- one simple command
    def run_words(
        self,
        words: List[Word],
        inline: Dict[str, str],
        state: State,
        dialect: str,
        seg: Segment,
        raw: str,
        depth: int,
    ) -> None:
        if depth > MAX_DEPTH:
            self.block("the command nests too deeply to analyse")
            return
        inline = dict(inline)
        words = list(words)
        sudo_reset = False
        while words:
            text = words[0].text
            name = tool_name(text)
            if dialect == "bash" and text in BASH_HEADER_WORDS:
                return
            if dialect == "bash" and text in BASH_RESERVED_SKIP:
                words.pop(0)
                continue
            if dialect == "bash" and text == "function":
                words = words[2:]
                if words and words[0].text in ("{", "()"):
                    words.pop(0)
                continue
            if dialect == "bash" and text == "time":
                words.pop(0)
                if words and words[0].text == "-p":
                    words.pop(0)
                continue
            if dialect == "powershell" and text in (".", "&"):
                words.pop(0)
                if text == "." and words and tool_name(words[0].text) not in CLUSTER_TOOLS:
                    state.mark_unknown()  # dot-sourcing a script may change the environment
                    return
                continue
            if name in ("sudo", "doas"):
                words, preserve = _strip_sudo(words)
                sudo_reset = sudo_reset or not preserve
                continue
            if name == "env":
                words = self._strip_env(words, inline, state)
                continue
            if name in ("nohup", "builtin", "unbuffer", "caffeinate"):
                words.pop(0)
                continue
            if name == "command":
                words.pop(0)
                if words and words[0].text in ("-v", "-V"):
                    return
                while words and words[0].text == "-p":
                    words.pop(0)
                continue
            if name == "exec" and dialect == "bash":
                words = _skip_options(words[1:], value_opts={"-a"})
                continue
            if name == "timeout":
                rest = _skip_options(words[1:], value_opts={"-s", "-k", "--signal", "--kill-after"})
                words = rest[1:]  # drop the duration
                continue
            if name == "nice":
                rest = words[1:]
                if rest and re.match(r"^-\d+$", rest[0].text):
                    rest = rest[1:]
                words = _skip_options(rest, value_opts={"-n", "--adjustment"})
                continue
            if name == "stdbuf":
                words = _skip_options(words[1:], value_opts={"-i", "-o", "-e", "--input", "--output", "--error"})
                continue
            if name == "xargs":
                words = _skip_options(
                    words[1:],
                    value_opts={"-I", "-n", "-P", "-L", "-s", "-d", "-E", "-a", "--max-args",
                                "--max-procs", "--delimiter", "--arg-file", "--max-lines",
                                "--max-chars", "--eof", "--replace"},
                )
                continue
            if name == "watch":
                rest = _skip_options(words[1:], value_opts={"-n", "--interval", "-q", "--equexit"})
                exec_mode = any(w.text in ("-x", "--exec") for w in words[1:])
                if not exec_mode and rest:
                    self.analyze_text(" ".join(w.text for w in rest), "bash", state.child(), depth + 1)
                    return
                words = rest
                continue
            break
        if not words:
            return

        if sudo_reset:
            state = state.child()
            for var in SENSITIVE_VARS:
                state.env.pop(var, None)
                inline.pop(var, None)
            state.env["KUBECONFIG"] = UNKNOWN

        cmd = tool_name(words[0].text)
        display = " ".join(w.text for w in words)
        if len(display) > 160:
            display = display[:157] + "..."

        # A command word built from a substitution (`$(which kubectl) delete ...`).
        if words[0].dollar and TOOL_MENTION_RE.search(words[0].text):
            self.block("`%s` runs a cluster tool through a substitution the guard cannot resolve" % display)
            return

        if cmd in ("kubectl", "oc"):
            self.kubectl(words, inline, state, cmd, display)
        elif cmd == "helm":
            self.helm(words, inline, state, display)
        elif cmd == "kind":
            self.kind(words, inline, state, display)
        elif cmd == "calicoctl":
            self.calicoctl(words[1:], inline, state, display, context_flag=None, kubeconfig_flag=None)
        elif cmd == "kubectx":
            self.kubectx(words, inline, state)
        elif cmd in POSIX_SHELLS:
            self.posix_shell(words, state, seg, raw, depth)
        elif cmd in POWERSHELLS:
            self.powershell(words, state, seg, raw, depth)
        elif cmd == "cmd":
            self.cmd_exe(words, state, depth)
        elif cmd == "eval" and dialect == "bash":
            self.analyze_text(" ".join(w.text for w in words[1:]), "bash", state, depth + 1)
        elif cmd in ("source", ".") and dialect == "bash":
            state.mark_unknown()
        elif cmd in ("invoke-expression", "iex"):
            if len(words) > 1:
                self.analyze_text(" ".join(w.text for w in words[1:]), "powershell", state, depth + 1)
            elif seg.piped and TOOL_MENTION_RE.search(raw):
                self.block("text that names a cluster tool is piped into Invoke-Expression")
        elif cmd in ("start-process", "saps", "start") and dialect == "powershell":
            self.start_process(words, state, depth)
        elif cmd == "ssh":
            self.ssh(words, state, seg, depth)
        elif cmd == "multipass" and len(words) > 2 and words[1].text == "exec":
            rest = words[3:]
            if rest and rest[0].text == "--":
                rest = rest[1:]
            self.remote_words(rest, "multipass exec %s" % words[2].text, state, seg, depth)
        elif cmd == "limactl" and len(words) > 2 and words[1].text == "shell":
            self.remote_words(_skip_options(words[2:], value_opts={"--workdir", "--shell"})[1:],
                              "limactl shell", state, seg, depth)
        elif cmd == "vagrant" and len(words) > 1 and words[1].text == "ssh":
            for i, w in enumerate(words):
                if w.text in ("-c", "--command") and i + 1 < len(words):
                    child = state.child()
                    child.remote = "vagrant ssh"
                    self.analyze_text(words[i + 1].text, "bash", child, depth + 1)
        elif cmd in ("docker", "podman", "nerdctl"):
            self.container_exec(words, state, seg, depth)
        elif cmd == "find":
            self.find_exec(words, inline, state, dialect, seg, raw, depth)
        elif cmd in ("cd", "pushd", "set-location", "sl", "chdir"):
            self.change_dir(words, inline, state)
        elif cmd == "export" and dialect == "bash":
            self.export(words, state)
        elif cmd == "unset" and dialect == "bash":
            for w in words[1:]:
                state.env.pop(w.text, None)
                state.shell_vars.pop(w.text, None)
        elif cmd in ("remove-item", "ri", "rm", "del", "erase", "rd", "rmdir") and dialect == "powershell":
            for w in words[1:]:
                m = PS_ENV_PATH_RE.match(w.text)
                if m:
                    state.env.pop(m.group(1).upper(), None)
        elif cmd in ("set-item", "si", "new-item", "ni") and dialect == "powershell":
            self._sensitive_catch_all(words, state)
        else:
            self._sensitive_catch_all(words, state)

    def _sensitive_catch_all(self, words: List[Word], state: State) -> None:
        """A sensitive variable set in a form the guard does not model becomes unknown."""
        for w in words:
            for var in SENSITIVE_VARS:
                if re.search(r"(?i)(?<![$\w:{])%s\b" % var, w.text):
                    state.env[var] = UNKNOWN

    # -- environment-changing builtins
    def _strip_env(self, words: List[Word], inline: Dict[str, str], state: State) -> List[Word]:
        rest = words[1:]
        while rest:
            t = rest[0].text
            if t in ("-i", "--ignore-environment", "-"):
                for var in SENSITIVE_VARS:
                    inline[var] = ""
                rest = rest[1:]
            elif t in ("-u", "--unset") and len(rest) > 1:
                inline[rest[1].text] = ""
                rest = rest[2:]
            elif t.startswith("--unset="):
                inline[t.split("=", 1)[1]] = ""
                rest = rest[1:]
            elif t in ("-C", "--chdir") and len(rest) > 1:
                rest = rest[2:]
            elif t in ("-S", "--split-string") and len(rest) > 1:
                return [Word(x) for x in rest[1].text.split()] + rest[2:]
            elif t.startswith("-") and not ASSIGN_RE.match(t):
                rest = rest[1:]
            elif ASSIGN_RE.match(t):
                name, value = self.assignment(rest[0], inline, state)
                inline[name] = value
                rest = rest[1:]
            else:
                break
        return rest

    def export(self, words: List[Word], state: State) -> None:
        for w in words[1:]:
            if w.text.startswith("-"):
                continue
            if ASSIGN_RE.match(w.text):
                name, value = self.assignment(w, {}, state)
                state.env[name] = value
                state.shell_vars[name] = value
            elif w.text in state.shell_vars:
                state.env[w.text] = state.shell_vars[w.text]

    def change_dir(self, words: List[Word], inline: Mapping[str, str], state: State) -> None:
        args = [w for w in words[1:] if not w.text.startswith("-") or w.text == "-"]
        if not args:
            state.cwd = self.home
            return
        target = self.expand(args[0], inline, state)
        if target is None or target == "-" or state.cwd is None:
            state.cwd = None
            return
        target = _native_path(target)
        state.cwd = target if os.path.isabs(target) else os.path.join(state.cwd, target)

    # -- cluster tools
    def kubectl(self, words: List[Word], inline: Dict[str, str], state: State, tool: str, display: str) -> None:
        args = words[1:]
        context_flag: Optional[Word] = None
        kubeconfig_flag: Optional[Word] = None
        server_override: Optional[str] = None
        positionals: List[Word] = []
        flags: List[str] = []
        sub_index = 0
        i = 0
        while i < len(args):
            a = args[i].text
            if a == "--":
                break
            if a.startswith("-") and len(a) > 1:
                flags.append(a)
                name, eq, value = a.partition("=")
                value_word: Optional[Word] = None
                if eq:
                    value_word = Word(value, args[i].dollar)
                elif name in KUBECTL_VALUE_FLAGS and i + 1 < len(args):
                    value_word = args[i + 1]
                    i += 1
                if name == "--context":
                    context_flag = value_word
                elif name == "--kubeconfig":
                    kubeconfig_flag = value_word
                elif name in ("--server", "--cluster") or (name.startswith("-s") and not name.startswith("--")):
                    server_override = name
                i += 1
                continue
            positionals.append(args[i])
            if len(positionals) == 1:
                sub_index = i
            i += 1

        sub = positionals[0].text if positionals else ""
        sub2 = positionals[1].text if len(positionals) > 1 else ""
        if not sub or "--help" in flags or "-h" in flags:
            return
        if sub == "config":
            if sub2 in ("use-context", "use") and len(positionals) > 2:
                value = self.expand(positionals[2], inline, state)
                self.set_override(state, inline, kubeconfig_flag, UNKNOWN if value is None else value)
            elif sub2 == "set" and len(positionals) > 3 and positionals[2].text == "current-context":
                value = self.expand(positionals[3], inline, state)
                self.set_override(state, inline, kubeconfig_flag, UNKNOWN if value is None else value)
            return
        if sub == "ctx":  # kubectx as a kubectl plugin
            self.kubectx([words[0]] + positionals[1:], inline, state, kubeconfig_flag)
            return
        if tool == "oc" and sub in OC_CONTEXT_SWITCHERS:
            if sub != "project" or sub2:
                self.set_override(state, inline, kubeconfig_flag, UNKNOWN)
            return
        if sub == "calico":
            rest = args[sub_index + 1 :]
            self.calicoctl(rest, inline, state, display, context_flag=context_flag,
                           kubeconfig_flag=kubeconfig_flag, server_override=server_override)
            return
        dry = _is_dry_run(args)
        read_only = (
            sub in KUBECTL_READ_ONLY
            or (sub, sub2) in KUBECTL_READ_ONLY_PAIRS
            or (tool == "oc" and sub in OC_READ_ONLY)
            or dry
        )
        if sub == "delete" and not dry:
            self._protected_namespaces(positionals[1:], flags, display)
        if read_only:
            return
        target = self.target(state, inline, context_flag=context_flag, kubeconfig_flag=kubeconfig_flag,
                             server_override=server_override)
        self.require_sandbox(target, display)

    def _protected_namespaces(self, positionals: List[Word], flags: List[str], display: str) -> None:
        if not positionals:
            return
        first = positionals[0].text.lower()
        kinds = first.split(",")
        names: List[str] = []
        for p in positionals:
            kind, slash, name = p.text.lower().partition("/")
            if slash and kind in NAMESPACE_KINDS:
                names.append(name)
        if any(k in NAMESPACE_KINDS for k in kinds):
            if "--all" in flags or "-A" in flags or "--all-namespaces" in flags:
                self.block("`%s` would delete every namespace, including protected ones" % display)
            names += [p.text for p in positionals[1:]]
        for name in names:
            if name in PROTECTED_NAMESPACES:
                self.block("`%s` deletes the protected namespace %r (blocked everywhere, sandboxes included)"
                           % (display, name))

    def helm(self, words: List[Word], inline: Dict[str, str], state: State, display: str) -> None:
        args = words[1:]
        context_flag: Optional[Word] = None
        kubeconfig_flag: Optional[Word] = None
        server_override: Optional[str] = None
        positionals: List[Word] = []
        flags: List[str] = []
        i = 0
        while i < len(args):
            a = args[i].text
            if a == "--":
                positionals.extend(args[i + 1 :])
                break
            if a.startswith("-") and len(a) > 1:
                flags.append(a)
                name, eq, value = a.partition("=")
                value_word: Optional[Word] = None
                if eq:
                    value_word = Word(value, args[i].dollar)
                elif name in HELM_VALUE_FLAGS and i + 1 < len(args):
                    value_word = args[i + 1]
                    i += 1
                if name == "--kube-context":
                    context_flag = value_word
                elif name == "--kubeconfig":
                    kubeconfig_flag = value_word
                elif name == "--kube-apiserver":
                    server_override = name
                i += 1
                continue
            positionals.append(args[i])
            i += 1
        sub = positionals[0].text if positionals else ""
        if not sub or "--help" in flags or "-h" in flags:
            return
        if sub in HELM_READ_ONLY or _is_dry_run(args):
            return
        target = self.target(state, inline, context_flag=context_flag, kubeconfig_flag=kubeconfig_flag,
                             server_override=server_override, helm=True)
        self.require_sandbox(target, display)

    def kind(self, words: List[Word], inline: Dict[str, str], state: State, display: str) -> None:
        args = words[1:]
        name_flag: Optional[Word] = None
        kubeconfig_flag: Optional[Word] = None
        positionals: List[Word] = []
        flags: List[str] = []
        i = 0
        while i < len(args):
            a = args[i].text
            if a.startswith("-") and len(a) > 1:
                flags.append(a)
                fname, eq, value = a.partition("=")
                value_word: Optional[Word] = None
                if eq:
                    value_word = Word(value, args[i].dollar)
                elif fname in KIND_VALUE_FLAGS and i + 1 < len(args):
                    value_word = args[i + 1]
                    i += 1
                if fname in ("--name", "-n"):
                    name_flag = value_word
                elif fname == "--kubeconfig":
                    kubeconfig_flag = value_word
                i += 1
                continue
            positionals.append(args[i])
            i += 1
        sub = positionals[0].text if positionals else ""
        obj = positionals[1].text if len(positionals) > 1 else ""
        if not sub or "--help" in flags or "-h" in flags:
            return

        def cluster_name() -> Optional[str]:
            if name_flag is not None:
                return self.expand(name_flag, inline, state)
            value = self.var("KIND_CLUSTER_NAME", inline, state)
            if value == UNKNOWN:
                return None
            return value or "kind"

        if sub in KIND_READ_ONLY:
            if sub == "export" and obj == "kubeconfig":
                name = cluster_name()
                self.set_override(state, inline, kubeconfig_flag, UNKNOWN if name is None else "kind-" + name)
            return
        if sub == "delete" and obj == "clusters":
            if "--all" in flags or "-A" in flags:
                self.block("`%s` deletes every kind cluster" % display)
                return
            for p in positionals[2:]:
                value = self.expand(p, inline, state)
                if value is None or not fnmatch.fnmatchcase(value, KIND_NAME_PATTERN):
                    self.block("`%s` deletes kind cluster %r, which is not named %s"
                               % (display, value or p.text, KIND_NAME_PATTERN))
            self.set_override(state, inline, kubeconfig_flag, UNKNOWN)
            return
        name = cluster_name()
        if name is None:
            self.block("`%s`: the kind cluster name uses an unresolved variable" % display)
        elif not fnmatch.fnmatchcase(name, KIND_NAME_PATTERN):
            self.block("`%s` acts on kind cluster %r; only clusters named %s are allowed"
                       % (display, name, KIND_NAME_PATTERN))
        if sub == "create" and name is not None:
            self.set_override(state, inline, kubeconfig_flag, "kind-" + name)
        elif sub == "delete":
            self.set_override(state, inline, kubeconfig_flag, UNKNOWN)

    def calicoctl(
        self,
        args: List[Word],
        inline: Dict[str, str],
        state: State,
        display: str,
        *,
        context_flag: Optional[Word],
        kubeconfig_flag: Optional[Word],
        server_override: Optional[str] = None,
    ) -> None:
        positionals: List[Word] = []
        flags: List[str] = []
        config_file = False
        i = 0
        while i < len(args):
            a = args[i].text
            if a.startswith("-") and len(a) > 1:
                flags.append(a)
                name, eq, value = a.partition("=")
                value_word: Optional[Word] = None
                if eq:
                    value_word = Word(value, args[i].dollar)
                elif name in CALICOCTL_VALUE_FLAGS and i + 1 < len(args):
                    value_word = args[i + 1]
                    i += 1
                if name == "--context":
                    context_flag = value_word
                elif name in ("--config", "-c"):
                    config_file = True
                i += 1
                continue
            positionals.append(args[i])
            i += 1
        sub = positionals[0].text if positionals else ""
        sub2 = positionals[1].text if len(positionals) > 1 else ""
        if not sub or "--help" in flags or "-h" in flags:
            return
        if sub in CALICOCTL_READ_ONLY or (sub, sub2) in CALICOCTL_READ_ONLY_PAIRS:
            return
        if config_file and context_flag is None:
            target = Target(None, "calicoctl reads its datastore from a --config file")
            if state.trusted_sandbox:
                target = Target(None, "kind node container", sandbox=True)
        else:
            target = self.target(state, inline, context_flag=context_flag, kubeconfig_flag=kubeconfig_flag,
                                 server_override=server_override)
        self.require_sandbox(target, display)

    def kubectx(self, words: List[Word], inline: Dict[str, str], state: State,
                kubeconfig_flag: Optional[Word] = None) -> None:
        args = [w for w in words[1:]]
        if not args:
            return
        first = args[0].text
        if first in ("-", "-u", "--unset"):
            self.set_override(state, inline, kubeconfig_flag, UNKNOWN)
            return
        if first.startswith("-"):
            return
        if "=" in first:  # rename NEW=OLD
            return
        value = self.expand(args[0], inline, state)
        self.set_override(state, inline, kubeconfig_flag, UNKNOWN if value is None else value)

    # -- nested interpreters
    def posix_shell(self, words: List[Word], state: State, seg: Segment, raw: str, depth: int) -> None:
        args = words[1:]
        i = 0
        while i < len(args):
            a = args[i].text
            if a in ("--rcfile", "--init-file", "-o", "-O", "+O", "+o") and i + 1 < len(args):
                i += 2
                continue
            if a.startswith("--"):
                i += 1
                continue
            if a.startswith("-") and len(a) > 1:
                if "c" in a[1:]:
                    j = i + 1
                    while j < len(args) and args[j].text.startswith("-") and len(args[j].text) > 1:
                        j += 1
                    if j < len(args):
                        self.analyze_text(args[j].text, "bash", state.child(), depth + 1)
                    return
                i += 1
                continue
            return  # a script file: opaque to the guard
        # No -c and no script: the shell reads stdin.
        for body in seg.heredocs:
            self.analyze_text(body, "bash", state.child(), depth + 1)
        if seg.piped and TOOL_MENTION_RE.search(raw):
            self.block("text that names a cluster tool is piped into a shell (%s)" % tool_name(words[0].text))

    def powershell(self, words: List[Word], state: State, seg: Segment, raw: str, depth: int) -> None:
        args = words[1:]
        value_opts = ("-executionpolicy", "-windowstyle", "-version", "-psconsolefile",
                      "-configurationname", "-workingdirectory", "-outputformat", "-inputformat",
                      "-settingsfile", "-ex", "-ep", "-wd", "-w", "-of", "-if")
        i = 0
        while i < len(args):
            a = args[i].text
            low = a.lower()
            if low in ("-c", "-cmd", "-com") or (len(low) >= 3 and "-command".startswith(low)):
                text = " ".join(w.text for w in args[i + 1 :])
                if text.strip() == "-":
                    break
                self.analyze_text(text, "powershell", state.child(), depth + 1)
                return
            if low in ("-e", "-ec", "-enc") or (len(low) >= 4 and "-encodedcommand".startswith(low)):
                if i + 1 >= len(args):
                    return
                try:
                    decoded = base64.b64decode(args[i + 1].text, validate=True).decode("utf-16-le")
                except (binascii.Error, UnicodeDecodeError, ValueError):
                    self.block("an -EncodedCommand payload could not be decoded for inspection")
                    return
                self.analyze_text(decoded, "powershell", state.child(), depth + 1)
                return
            if low in ("-f", "-file") or (len(low) >= 3 and "-file".startswith(low)):
                return  # a script file: opaque to the guard
            if any(low == opt or (len(low) >= 4 and opt.startswith(low)) for opt in value_opts):
                i += 2
                continue
            if low.startswith("-"):
                i += 1
                continue
            # A positional argument: a command for Windows PowerShell, a file for pwsh.
            self.analyze_text(" ".join(w.text for w in args[i:]), "powershell", state.child(), depth + 1)
            return
        if seg.piped and TOOL_MENTION_RE.search(raw):
            self.block("text that names a cluster tool is piped into PowerShell")

    def cmd_exe(self, words: List[Word], state: State, depth: int) -> None:
        args = words[1:]
        for i, w in enumerate(args):
            if w.text.lower() in ("/c", "/k", "/r"):
                self.analyze_text(" ".join(x.text for x in args[i + 1 :]), "cmd", state.child(), depth + 1)
                return

    def start_process(self, words: List[Word], state: State, depth: int) -> None:
        file_path: Optional[str] = None
        arg_list: List[str] = []
        positionals: List[str] = []
        args = words[1:]
        i = 0
        while i < len(args):
            low = args[i].text.lower()
            if low in ("-filepath", "-file", "-path", "-fi", "-pa", "-fp") and i + 1 < len(args):
                file_path = args[i + 1].text
                i += 2
                continue
            if low in ("-argumentlist", "-args", "-arguments", "-ar", "-arg") and i + 1 < len(args):
                arg_list.append(args[i + 1].text)
                i += 2
                continue
            if low.startswith("-"):
                i += 1
                continue
            positionals.append(args[i].text)
            i += 1
        if file_path is None and positionals:
            file_path = positionals.pop(0)
        if not arg_list and positionals:
            arg_list = positionals[:1]
        if file_path is None:
            return
        text = file_path + " " + " ".join(a.replace(",", " ") for a in arg_list)
        if TOOL_MENTION_RE.search(text) or tool_name(file_path) in POSIX_SHELLS | POWERSHELLS | {"cmd"}:
            self.analyze_text(text, "powershell", state.child(), depth + 1)

    def ssh(self, words: List[Word], state: State, seg: Segment, depth: int) -> None:
        value_letters = set("BbcDEeFIiJLlmOopQRSWw")
        args = words[1:]
        i = 0
        host: Optional[str] = None
        while i < len(args):
            a = args[i].text
            if a == "--":
                i += 1
                break
            if a.startswith("-") and len(a) > 1:
                if len(a) == 2 and a[1] in value_letters:
                    i += 2
                    continue
                if len(a) > 2 and a[-1] in value_letters and all(ch not in value_letters for ch in a[1:-1]):
                    i += 2
                    continue
                i += 1
                continue
            break
        if i < len(args):
            host = args[i].text
            i += 1
        rest = args[i:]
        label = "ssh %s" % (host or "?")
        child = state.child()
        child.remote = label
        child.trusted_sandbox = False
        if rest:
            self.analyze_text(" ".join(w.text for w in rest), "bash", child, depth + 1)
        for body in seg.heredocs:
            self.analyze_text(body, "bash", child, depth + 1)

    def remote_words(self, rest: List[Word], label: str, state: State, seg: Segment, depth: int) -> None:
        child = state.child()
        child.remote = label
        child.trusted_sandbox = False
        if rest:
            self.run_words(rest, {}, child, "bash", Segment(heredocs=seg.heredocs), " ".join(w.text for w in rest),
                           depth + 1)

    def container_exec(self, words: List[Word], state: State, seg: Segment, depth: int) -> None:
        args = words[1:]
        if args and args[0].text == "container":
            args = args[1:]
        if not args or args[0].text != "exec":
            return
        value_opts = {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir", "--detach-keys"}
        rest = _skip_options(args[1:], value_opts=value_opts)
        if not rest:
            return
        container = rest[0].text
        command = rest[1:]
        if not command:
            return
        child = state.child()
        if fnmatch.fnmatchcase(container, SANDBOX_CONTAINER_PATTERN) and not state.remote:
            child.trusted_sandbox = True
        else:
            child.remote = "container %s" % container
        self.run_words(command, {}, child, "bash", Segment(heredocs=seg.heredocs),
                       " ".join(w.text for w in command), depth + 1)

    def find_exec(self, words: List[Word], inline: Dict[str, str], state: State, dialect: str,
                  seg: Segment, raw: str, depth: int) -> None:
        i = 1
        while i < len(words):
            if words[i].text in ("-exec", "-execdir", "-ok", "-okdir"):
                j = i + 1
                while j < len(words) and words[j].text not in (";", "+"):
                    j += 1
                if j > i + 1:
                    self.run_words(words[i + 1 : j], dict(inline), state.child(), dialect, seg, raw, depth + 1)
                i = j
            i += 1


def _skip_options(words: List[Word], value_opts: set) -> List[Word]:
    """Drop leading options; options in value_opts consume the next word."""
    i = 0
    while i < len(words):
        t = words[i].text
        if t == "--":
            return words[i + 1 :]
        if not t.startswith("-") or len(t) == 1:
            break
        name = t.split("=", 1)[0]
        if "=" not in t and name in value_opts:
            i += 2
        else:
            i += 1
    return words[i:]


def _strip_sudo(words: List[Word]) -> Tuple[List[Word], bool]:
    """Drop sudo/doas and its options. Returns (rest, preserves_environment)."""
    value_opts = {"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "-T", "-R", "--user",
                  "--group", "--host", "--prompt", "--close-from", "--other-user", "--role",
                  "--type", "--chdir", "--command-timeout", "--chroot"}
    preserve = False
    rest = words[1:]
    i = 0
    while i < len(rest):
        t = rest[i].text
        if t == "--":
            i += 1
            break
        if not t.startswith("-") or len(t) == 1:
            break
        if t in ("-E",) or t.startswith("--preserve-env"):
            preserve = True
        name = t.split("=", 1)[0]
        i += 2 if ("=" not in t and name in value_opts) else 1
    return rest[i:], preserve


def _is_dry_run(args: List[Word]) -> bool:
    texts = [w.text for w in args]
    dry: Optional[bool] = None
    for idx, t in enumerate(texts):
        if t == "--":
            break
        if t == "--dry-run":
            nxt = texts[idx + 1] if idx + 1 < len(texts) else ""
            dry = nxt.lower() not in ("none", "false")
        elif t.startswith("--dry-run="):
            dry = t.split("=", 1)[1].lower() not in ("none", "false", "")
    return bool(dry)


def load_sandbox_patterns(project_dir: str, env: Mapping[str, str]) -> List[str]:
    patterns: List[str] = []
    try:
        text = (Path(project_dir) / ".claude" / "sandbox-contexts").read_text(encoding="utf-8")
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                patterns.append(line)
    except OSError:
        pass
    extra = env.get("KUBEPULSE_SANDBOX_CONTEXTS", "")
    patterns += [p.strip() for p in extra.split(",") if p.strip()]
    return patterns or list(DEFAULT_SANDBOX_PATTERNS)


DIALECT_BY_TOOL = {"Bash": "bash", "PowerShell": "powershell"}


def evaluate(
    command: str,
    *,
    tool: str = "Bash",
    env: Optional[Mapping[str, str]] = None,
    cwd: Optional[str] = None,
    project_dir: Optional[str] = None,
) -> Decision:
    """Decide whether `command`, run by `tool`, may execute."""
    env = dict(os.environ if env is None else env)
    project_dir = project_dir or str(Path(__file__).resolve().parents[2])
    analyzer = Analyzer(env, project_dir)
    dialect = DIALECT_BY_TOOL.get(tool)
    if dialect is None:
        return Decision(True, [], analyzer.patterns)
    state = State(env=dict(env), shell_vars={}, cwd=_native_path(cwd or os.getcwd()), overrides={})
    analyzer.analyze_text(command, dialect, state)
    return Decision(not analyzer.reasons, analyzer.reasons, analyzer.patterns)


def main() -> int:
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        print("KubePulse cluster guard: the hook input was not a JSON object; failing closed.\n"
              + BLOCK_FOOTER, file=sys.stderr)
        return 2
    tool = payload.get("tool_name")
    if tool not in DIALECT_BY_TOOL:
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return 0
    cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else None
    try:
        decision = evaluate(command, tool=tool, env=os.environ, cwd=cwd,
                            project_dir=os.environ.get("CLAUDE_PROJECT_DIR") or None)
    except Exception as exc:  # noqa: BLE001 - an internal error must not fail open
        if (TOOL_MENTION_RE.search(command) or ALLOWLIST_FILE_RE.search(command)
                or SANDBOX_ENV_VAR.lower() in command.lower()):
            print("KubePulse cluster guard: internal error (%s: %s) on a command that names a "
                  "cluster tool or the allowlist; failing closed.\n%s" % (type(exc).__name__, exc, BLOCK_FOOTER),
                  file=sys.stderr)
            return 2
        return 0
    if decision.allowed:
        return 0
    print(decision.message(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
