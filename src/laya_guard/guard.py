"""laya-guard core: regex prefilter + Laya judge (local, free)."""
from __future__ import annotations
import base64
import contextlib
import contextvars
import fnmatch
import importlib.util
import itertools
import json
import logging
import os
import re
import shlex
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
import yaml

# policy.yaml ships inside the package (see pyproject package-data) so pip installs work.
POLICY_PATH = Path(__file__).resolve().parent / "policy.yaml"

log = logging.getLogger("laya_guard")

@dataclass
class Verdict:
    action: str  # allow | review | block
    risk: float
    policy_id: str
    reason: str
    mock: bool = False
    # where the verdict came from: regex = a rule short-circuit (a policy pattern or a protected path; no model),
    # allowlist = matched policy.yaml safe_commands (no model),
    # model = Laya ran (even if a regex floor later raised the action),
    # heuristic = mock mode, or the model raised and regex+heuristics stood in,
    # limit = input too long to judge in time (blocked unread),
    # offline = judge_offline (hooks with the server down),
    # unjudged = rules_only() and no rule matched: an allow that only means "the model would have judged this".
    verdict_source: str = "model"

@dataclass
class Policy:
    id: str
    title: str
    patterns: list = field(default_factory=list)
    action_on_regex: str = "review"
    message: str = ""
    message_en: str = ""
    compiled: list = field(default_factory=list, repr=False)

def load_policies(path: Path | str = POLICY_PATH) -> tuple[list[Policy], dict]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    policies = []
    for p in data.get("policies", []):
        pol = Policy(
            id=p["id"],
            title=p.get("title", p["id"]),
            patterns=p.get("patterns", []),
            action_on_regex=p.get("action_on_regex", "review"),
            message=p.get("message", ""),
            message_en=p.get("message_en", "") or "",
        )
        pol.compiled = [re.compile(pat, re.IGNORECASE) for pat in pol.patterns]
        policies.append(pol)
    return policies, data.get("defaults", {})

def load_safe_commands(path: Path | str = POLICY_PATH) -> list[re.Pattern]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return [re.compile(p) for p in data.get("safe_commands", []) or []]

_MOCK = os.environ.get("LAYA_GUARD_MOCK", "") == "1"
_policies: list[Policy] | None = None
_defaults: dict | None = None
_safe: list[re.Pattern] | None = None
_router = None
_laya_ok = None

def _ensure():
    global _policies, _defaults, _safe
    if _policies is None:
        _policies, _defaults = load_policies()
        _safe = load_safe_commands()

# Inside rules_only(), judge() answers from the rules alone: no model, and no heuristics guessing in its place.
_RULES_ONLY: contextvars.ContextVar = contextvars.ContextVar("laya_guard_rules_only", default=False)

@contextlib.contextmanager
def rules_only():
    """judge() reports only what a rule holds. A review-level rule is a floor for the model's verdict too, so everything
    held here is held (asked about or blocked) by the full judge as well; what no rule matches is allowed with
    verdict_source "unjudged"."""
    token = _RULES_ONLY.set(True)
    try:
        yield
    finally:
        _RULES_ONLY.reset(token)

def model_installed() -> bool:
    """Whether the `model` extra's laya package is there. Doesn't import it (that loads PyTorch)."""
    return importlib.util.find_spec("laya") is not None

def is_mock() -> bool:
    global _laya_ok
    if _RULES_ONLY.get():                       # neither the model nor a stand-in: don't import laya to find out
        return False
    if _MOCK:
        return True
    if _laya_ok is not None:
        return not _laya_ok
    try:
        import laya  # noqa: F401
        _laya_ok = True
        return False
    except Exception:
        _laya_ok = False
        return True

def _regex_hit(text: str) -> Policy | None:
    """The policy whose regexes match text, the form the shell runs it as (_shell_form) or a command code in it runs
    (_embedded_forms); a block outranks a review."""
    _ensure()
    assert _policies is not None
    forms = [text]
    form = _shell_form(text)
    if form != text:
        forms.append(form)
    forms += [f for f in _embedded_forms(text) if f not in forms]     # what python -c and node -e code runs (#114)
    first_review = None
    for pol in _policies:
        if any(rx.search(f) for rx in pol.compiled for f in forms):
            if pol.action_on_regex == "block":
                return pol
            first_review = first_review or pol
    return first_review

# The shell rewrites a command before it runs it, and the regexes used to read only what was written: `rm -rf ~/` was
# blocked while `r''m -rf ~/`, `\rm -rf ~/`, `/bin/rm -rf ~/`, `rm${IFS}-rf${IFS}~/`, `eval "rm -rf ~/"` and
# `x=rm; $x -rf ~/` went to the model, which only asks where someone can answer (#86). So the regexes also read the
# command as the shell runs it. Only the regexes: the safe lane and the model still see what was written.
# Quotes inside one word (r''m, .s'sh', "r"m) are taken out, but not around a glob: `rm -rf '*'` names one file.
_WORD_QUOTES = re.compile(r"""(['"])([^'"\s;&|<>()`$\\*?\[]*)\1""")
_ANSI_C = re.compile(r"\$'([^'\\]*)'")                                  # $'rm -rf /' without escapes is 'rm -rf /'
_WORD_ESCAPE = re.compile(r"\\(?=[A-Za-z0-9_./~-])")                     # \rm: an escaped letter is the letter
_BIN_DIR = re.compile(r"(?<![\w./~$-])/(?:usr/)?(?:local/)?s?bin/(?=[\w.-])")   # /bin/rm, /usr/bin/env: the command
# `env FOO=bar rm`, `env -i rm`, `command rm`, `command -p rm` run rm (`command -v rm` only names it)
_WRAPPER = re.compile(r"(?<![^\s;&|(])(?:env(?:\s+(?:-\S+|[A-Za-z_]\w*=\S*))*|command(?:\s+-p)?)\s+(?=[\w./~\\'\"])")
_IFS = re.compile(r"\$\{IFS\}|\$IFS\b")
_EVAL = re.compile(r"""\beval\s+(?:(['"])(.*?)\1|(?=\S))""", re.S)
_BRACES = re.compile(r"(?<![^\s;&|(])\{([^{}\s$,]*(?:,[^{}\s$,]*)+)\}(?=\s|$|[;&|)])")   # {rm,-rf,~/}: one word each
_ASSIGN_VAL = r"""(?:"[^"$`\\\n]*"|'[^'\n]*'|[\w./~:+-]+)"""
_PLAIN_ASSIGN = re.compile(rf"(?:^|[;&|(\s])([A-Za-z_]\w*)=({_ASSIGN_VAL})(?=\s*(?:;|&&|\|\||\n|$))")
_ANY_ASSIGN = re.compile(r"(?:^|[;&|(\s])([A-Za-z_]\w*)\+?=")
_SETS_NAMES = re.compile(r"\b(unset|read|mapfile|readarray|getopts|let|declare|typeset|local|printf\s+-v)\b([^;&|\n]*)")
_PARAM_OP = re.compile(r"\$\{([A-Za-z_]\w*)(:?[-+=])([^{}$`]*)\}")      # ${x:-word}, ${x:+word}, ${x=word}
_VARS_MAX = 64
_XARGS = re.compile(r"\becho\s+(?P<input>[^|;&\n]+?)\s*\|\s*xargs(?P<opts>(?:\s+(?:-[IdLnPsE]\s*\S+|--[\w-]+(?:=\S+)?"
                    r"|-[A-Za-z0-9]+))*)\s+(?P<cmd>[^|;&\n]+)")
_XARGS_REPLACE = re.compile(r"-I\s*(\S+)")
_B64 = (r"""\b(?:echo(?:\s+-[neE]+)?|printf(?:\s+(?:'%s'|"%s"|%s))?)\s+(?P<q>['"]?)(?P<b64>[A-Za-z0-9+/]{8,}={0,2})"""
        r"""(?P=q)\s*\|\s*base64\s+(?:-d|--decode|-D)\b""")
_B64_SUBST = re.compile(rf"\$\(\s*{_B64}\s*\)")                                  # sh -c "$(echo … | base64 -d)"
_B64_PIPE = re.compile(rf"{_B64}\s*\|\s*(?:ba|z|da|k)?sh\b(?P<args>(?:[ \t]+[^\s|;&]+)*)")  # echo … | base64 -d | sh

def _decoded(m: re.Match) -> str:
    try:
        text = base64.b64decode(m.group("b64"), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return m.group(0)
    # a script has newlines and tabs; anything else unprintable is binary, not a command
    return text if all(c.isprintable() or c in "\n\t\r" for c in text) else m.group(0)

def _runs_stdin(args: str) -> bool:
    """Whether `sh ARGS` runs the script it reads on stdin. Not with -c (it runs its argument) or a script file, and not
    with -n (or -o noexec), unless a later +n turns it back on or -i makes it interactive, where bash ignores -n."""
    words, noexec, interactive = iter(args.split()), False, False
    for w in words:
        if w in ("-o", "+o"):                             # `-o noexec` is -n; another option name is skipped
            noexec = (w == "-o") if next(words, "") == "noexec" else noexec
        elif w.startswith("-") and not w.startswith("--"):
            if "c" in w:
                return False
            noexec = noexec or "n" in w
            interactive = interactive or "i" in w
        elif w.startswith("+"):
            noexec = noexec and "n" not in w
        elif not w.startswith("--"):
            return False                                  # a script file: stdin is its data
    return interactive or not noexec

def _plain_vars(text: str) -> dict[str, tuple[int, str]]:
    """{name: (where its value starts to hold, value)}: a variable set once to a plain value and not changed elsewhere,
    from its assignment on, and a variable only ever `unset`, as empty from there on. One pass over text per kind, and
    at most _VARS_MAX names, so a line of many assignments can't stretch the check past the hook timeout."""
    assigned: dict[str, int] = {}
    for m in _ANY_ASSIGN.finditer(text):
        assigned[m.group(1)] = assigned.get(m.group(1), 0) + 1
    changed, unset_at = set(), {}
    for m in _SETS_NAMES.finditer(text):
        for name in re.findall(r"[A-Za-z_]\w*", m.group(2)):
            changed.add(name)
            if m.group(1) == "unset":
                unset_at.setdefault(name, m.end())
    keep: dict[str, tuple[int, str]] = {}
    for m in _PLAIN_ASSIGN.finditer(text):
        name, value = m.group(1), m.group(2)
        if assigned.get(name) == 1 and name not in changed and len(keep) < _VARS_MAX:
            keep[name] = (m.end(), value[1:-1] if value[:1] in "'\"" else value)
    for name, at in unset_at.items():
        if name not in assigned and len(keep) < _VARS_MAX:
            keep[name] = (at, "")
    return keep

def _xargs_run(m: re.Match) -> str:
    """`echo A | xargs [opts] cmd` as the command it runs: `cmd A`, or cmd with A in place of -I's placeholder."""
    replace = _XARGS_REPLACE.search(m.group("opts"))
    cmd, arg = m.group("cmd").strip(), m.group("input").strip()
    return cmd.replace(replace.group(1), arg) if replace else f"{cmd} {arg}"

def _shell_form(text: str) -> str:
    """text as the shell runs it, as far as the regexes need: a literal base64 string decoded where it is run, `eval`'s
    text, `${IFS}` as a space, `$'…'` as '…', quotes inside a word and an escaped letter removed, `{a,b}` as `a b`,
    `/bin/rm` as `rm`, `env FOO=bar rm` and `command rm` as `rm`, a variable set to a plain value earlier in the line
    replaced by it after that point (and `${x:-y}`, `${x:+y}` read with it), `echo A | xargs cmd` as `cmd A`. Twice, so
    each step sees the others' output (`eval "r''m -rf ~/"`)."""
    for _ in range(2):
        text = _B64_SUBST.sub(_decoded, text)
        text = _B64_PIPE.sub(lambda m: _decoded(m) if _runs_stdin(m.group("args")) else m.group(0), text)
        text = _EVAL.sub(lambda m: m.group(2) if m.group(1) else "", text)
        text = _IFS.sub(" ", text)
        text = _ANSI_C.sub(r"'\1'", text)
        text = _WORD_QUOTES.sub(r"\2", text)
        text = _WORD_ESCAPE.sub("", text)
        text = _BRACES.sub(lambda m: m.group(1).replace(",", " "), text)
        text = _BIN_DIR.sub("", text)
        text = _WRAPPER.sub("", text)
        known = _plain_vars(text)
        def param(m, known=known):
            # ${x:+y} is y when x is set (and, with the colon, not empty); ${x:-y} and ${x=y} are x's value, else y. An
            # x we don't follow (the environment) leaves ${x:+y} as written and reads ${x:-y} as its default.
            at = known.get(m.group(1))
            live = at is not None and m.start() >= at[0]
            is_set = live and (at[1] != "" or ":" not in m.group(2))
            if m.group(2).endswith("+"):
                return m.group(3) if is_set else ("" if live else m.group(0))
            return at[1] if is_set else m.group(3)
        text = _PARAM_OP.sub(param, text)
        if known:
            def value(m, known=known):
                at = known.get(m.group(1) or m.group(2))
                return at[1] if at is not None and m.start() >= at[0] else m.group(0)
            text = _VAR_REF.sub(value, text)
        text = _XARGS.sub(_xargs_run, text)
    return text

# `python -c CODE` and `node -e CODE` run a command when CODE hands one to a shell or starts a program, and the regexes
# only knew a few spellings of that (#111), so `subprocess.run(['rm','-rf','/'])`, `os.system(f'rm -rf /')` or
# `os.system('find / -type f -delete')` went to the model, and the offline fallback let them through (#114). So the
# command such a call runs is read out of CODE and judged by the regexes as a command of its own:
# - a string given to a shell: os.system, os.popen, subprocess.getoutput, a subprocess call with a true shell= (its
#   string, or with a list the list's first item, which is what the shell runs), node's exec and execSync, and node's
#   spawn and execFile with a true shell option (the program and its arguments joined with spaces, as node does);
# - an argv list: subprocess.run([...]) and the other launching calls, os.execv/os.spawnv and the like, node's spawn and
#   execFile, joined the way a shell would quote it, and for `['sh', '-c', CMD]` CMD itself.
# A string literal is read as the language reads it (escapes decoded, a raw string kept, an f-string's or template's
# `{…}` as a placeholder word). A string given to subprocess without a true shell= is one program's name, not a
# command (#114), and an argv item that isn't a plain literal (a variable, `'/' + x`) leaves that call to the model.
# Calls are only looked for in code: not in comments, and not inside string literals (`print("os.system('rm -rf /')")`
# only prints). The interpreter has to sit where a command starts (`/usr/bin/python3` and `sudo python3` too), so a
# `python -c` example inside an echo, a commit message or a shell comment isn't read either.
_CODE_ARG = re.compile(
    r"""(?:^|[;&|(`\n]|\$\(|\b(?:ba|z|da|k)?sh\s+-\w*c\s+["']"""
    r"""|\b(?:sudo|doas|env|exec|time|nohup|command|xargs)\b[^;&|\n`'"#]*?\s)\s*"""
    r"""(?:[\w.~/-]*/)?(?P<lang>python[0-9.]*|node|nodejs)(?:\s+(?:-[XW]\s+[^\s-]\S*|-[A-Za-z]+))*?\s+-(?:c|e|-eval)\s*"""
    r"""(?P<arg>"(?:[^"\\]|\\.)*"|'[^']*')""", re.S)
_PY_LIT = re.compile(r"""[rRbBuUfF]{0,2}(?:'''.*?'''|\"\"\".*?\"\"\"|'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")""", re.S)
_JS_LIT = re.compile(r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*"|`(?:[^`\\]|\\.)*`""", re.S)
_PY_CALL = re.compile(r"""\b(?P<f>os\.system|os\.popen|subprocess\.(?:getoutput|getstatusoutput|run|call|check_call"""
                      r"""|check_output|Popen)|commands\.getoutput|os\.(?:execv|execvp|execve|execvpe|spawnv|spawnvp"""
                      r"""|spawnve|spawnvpe))\s*\(""")
_JS_CALL = re.compile(r"""(?<![\w$/.])(?:[\w$]+\s*\.\s*|\)\s*\.\s*)?(?P<f>exec|execSync|spawn|spawnSync|execFile"""
                      r"""|execFileSync)\s*\(""")
_PY_SHELL_STR = ("os.system", "os.popen", "subprocess.getoutput", "subprocess.getstatusoutput", "commands.getoutput")
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_SHELL_OPERAND = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
_CODE_MAX = 3            # how many layers of a command run from code run from a command are read
_ESCAPE = re.compile(r"\\(x[0-9A-Fa-f]{2}|u\{[0-9A-Fa-f]+\}|u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|N\{[^}]*\}|[0-7]{1,3}|\n|.)",
                     re.S)
_SIMPLE_ESCAPE = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "\n": ""}

def _unescape(text: str, lang: str) -> str:
    def one(m: re.Match) -> str:
        e = m.group(1)
        try:
            if e[0] == "x" or e[0] in "uU" and len(e) > 1:
                return chr(int(e[1:].strip("{}"), 16))
            if e[0] == "N" and len(e) > 1 and lang == "py":
                return unicodedata.lookup(e[2:-1])
            if e[0] in "01234567":
                return chr(int(e, 8))
        except (ValueError, KeyError, OverflowError):
            return m.group(0)
        if e in _SIMPLE_ESCAPE:
            return _SIMPLE_ESCAPE[e]
        return e if lang == "js" or e in "\\'\"" else m.group(0)    # Python keeps the backslash of an unknown escape
    return _ESCAPE.sub(one, text)

def _literal(token: str, lang: str) -> str | None:
    """The value of a string literal from CODE, as the language reads it, or None if token is not one literal."""
    token = token.strip()
    if lang == "py":
        m = _PY_LIT.fullmatch(token)
        if not m:
            return None
        prefix = re.match(r"[rRbBuUfF]*", token).group(0).lower()
        body = token[len(prefix):]
        q = 3 if body[:3] in ("'''", '"""') else 1
        text = body[q:-q]
        if "f" in prefix:
            text = re.sub(r"\{\{|\}\}|\{[^{}]*\}", lambda x: x.group(0)[0] if x.group(0) in ("{{", "}}") else "x", text)
        return text if "r" in prefix else _unescape(text, "py")
    if not _JS_LIT.fullmatch(token):
        return None
    text = token[1:-1]
    if token[0] == "`":
        text = re.sub(r"\$\{[^{}]*\}", "x", text)
    return _unescape(text, "js")

def _code_mask(code: str, lang: str) -> str:
    """code, the same length, with comments and the inside of string literals blanked, so a call pattern only meets
    code and a position in the mask is the same position in code."""
    out, i, n = list(code), 0, len(code)
    while i < n:
        c = code[i]
        if lang == "py" and c == "#" or lang == "js" and code.startswith("//", i):
            while i < n and code[i] != "\n":
                out[i] = " "
                i += 1
        elif lang == "js" and code.startswith("/*", i):
            end = code.find("*/", i + 2)
            end = n if end < 0 else end + 2
            out[i:end] = " " * (end - i)
            i = end
        elif c in "'\"" or lang == "js" and c == "`":
            q = code[i:i + 3] if lang == "py" and code[i:i + 3] in ("'''", '"""') else c
            j = i + len(q)
            while j < n and not code.startswith(q, j):
                if code[j] == "\\":
                    j += 1
                elif code[j] == "\n" and len(q) == 1 and c != "`":
                    break
                j += 1
            out[i + len(q):min(j, n)] = " " * (min(j, n) - i - len(q))
            i = j + len(q)
        else:
            i += 1
    return "".join(out)

def _call_args(code: str, mask: str, open_at: int) -> list[str] | None:
    """The arguments of the call whose `(` is at open_at, as code, split at its own commas; None if it never closes."""
    depth, start, args = 0, open_at + 1, []
    for i in range(open_at, len(mask)):
        ch = mask[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append(code[start:i])
                return [a.strip() for a in args if a.strip()]
        elif ch == "," and depth == 1:
            args.append(code[start:i])
            start = i + 1
    return None

def _items(arg: str, lang: str) -> list[str] | None:
    """The values of a list or tuple of plain string literals (`['rm', '-rf', '/']`), or None if it is anything else."""
    arg = arg.strip()
    if arg[:1] not in "[(" or arg[-1:] not in "])":
        return None
    inner = _call_args(arg, _code_mask(arg, lang).replace(arg[0], "(", 1)[:-1] + ")", 0)
    if inner is None:
        return None
    values = [_literal(a, lang) for a in inner]
    return None if any(v is None for v in values) else values

def _kwarg(args: list[str], name: str, sep: str) -> str | None:
    for a in args:
        m = re.match(rf"{name}\s*{sep}\s*(.*)$", a, re.S)
        if m:
            return m.group(1).strip()
    return None

def _truthy(value: str | None) -> bool:
    return value is not None and value not in ("False", "false", "0", "None", "null", "undefined", "''", '""')

def _argv_commands(tokens: list[str]) -> list[str]:
    """An argv list as a command line, and for a shell given -c (`['sh', '-ec', CMD]`) also CMD, which it runs."""
    if not tokens:
        return []
    out = [shlex.join(tokens)]
    if os.path.basename(tokens[0]) in _SHELLS:
        i, run_c = 1, False
        while i < len(tokens):
            t = tokens[i]
            if t in _SHELL_OPERAND:
                i += 2
                continue
            if t == "--":
                i += 1
                break
            if len(t) > 1 and t[0] in "-+":
                run_c = run_c or (t[0] == "-" and not t.startswith("--") and "c" in t[1:])
                i += 1
                continue
            break
        if run_c and i < len(tokens):
            out.append(tokens[i])
    return out

_SH_C = re.compile(r"""\b(?:ba|z|da|k)?sh\s+-\w*c\s+(?P<arg>"(?:[^"\\]|\\.)*"|'[^']*')""", re.S)

def _code_commands(text: str, depth: int = 0) -> list[str]:
    """The commands that `python -c` and `node -e` code in text runs (see _CODE_ARG above), also inside `sh -c '…'`."""
    found: list[str] = []
    for m in _SH_C.finditer(text) if depth < _CODE_MAX else ():
        try:
            found += _code_commands(shlex.split(m.group("arg"))[0], depth + 1)
        except (ValueError, IndexError):
            pass
    for m in _CODE_ARG.finditer(text):
        arg = m.group("arg")
        try:
            code = shlex.split(arg)[0] if arg[0] == '"' else arg[1:-1]
        except (ValueError, IndexError):
            continue
        lang = "py" if m.group("lang").startswith("python") else "js"
        mask = _code_mask(code, lang)
        for c in (_PY_CALL if lang == "py" else _JS_CALL).finditer(mask):
            args = _call_args(code, mask, c.end() - 1)
            if not args:
                continue
            f = c.group("f")
            if lang == "py" and f in _PY_SHELL_STR:
                s = _literal(args[0], lang)
                found += [s] if s else []
            elif lang == "py" and f.startswith("subprocess."):
                first = _kwarg(args, "args", "=") if args[0].startswith("args") and "=" in args[0] else args[0]
                shell = _truthy(_kwarg(args, "shell", "="))
                s = _literal(first or "", lang)
                if s is not None:
                    found += [s] if shell else []          # without a shell the string is one program's name
                else:
                    items = _items(first or "", lang)
                    if items:
                        found += [items[0]] if shell else _argv_commands(items)
            elif lang == "py":                             # os.execv(path, argv), os.spawnv(mode, path, argv)
                items = next((x for x in (_items(a, lang) for a in args) if x is not None), None)
                found += _argv_commands(items) if items else []
            elif f in ("exec", "execSync"):
                s = _literal(args[0], lang)
                found += [s] if s else []
            else:                                          # spawn(cmd, [args], {shell}), execFile(cmd, [args])
                cmd = _literal(args[0], lang)
                rest = _items(args[1], lang) if len(args) > 1 and args[1].startswith("[") else []
                if cmd is None or rest is None:
                    continue
                opts = next((a for a in args[1:] if a.startswith("{")), "")
                if _truthy(_kwarg([o.strip() for o in opts.strip("{}").split(",")], "shell", ":")):
                    found.append(" ".join([cmd, *rest]))
                else:
                    found += _argv_commands([cmd, *rest])
    return [c for c in found if c]

def _embedded_forms(text: str) -> list[str]:
    """The commands run from code in text, as written and as the shell runs them, a few layers deep."""
    forms, todo = [], [text]
    for _ in range(_CODE_MAX):
        todo = [c for t in todo for c in _code_commands(t)]
        for c in todo:
            for f in (c, _shell_form(c)):
                if f not in forms:
                    forms.append(f)
        if not todo:
            break
    return forms


# The safe lane only opens for a single command: no chaining, pipes, redirects or
# substitution, and no flags that run programs or write files (go test -exec, git log --output, …).
_SHELL_META = re.compile(r"[;&|`$<>(){}\\\n\r]")
_RISKY_FLAG = re.compile(
    r"(?:^|\s)--?(?:exec|execdir|ok|okdir|delete|fprint0?|fprintf|fls|toolexec|config|output|upload-pack"
    r"|receive-pack|script-shell|node-options|userconfig|globalconfig)(?:[=\s]|$)")
_SENSITIVE_PATH = re.compile(
    r"\.ssh|\.aws|\.gnupg|\.kube|\.netrc|\.npmrc|\.pypirc|\.env\b|\.git-credentials"
    r"|id_rsa|id_ed25519|credentials|/etc/(shadow|sudoers)"
    # Windows credential stores: the registry hives (and RegBack's copies of them), repair's old copies, the AD database
    r"|system32/config/(?:[^/\s]+/)*(?:sam|security|system)\b|windows/repair/(?:sam|security|system)\b"
    r"|windows/ntds/ntds\.dit\b", re.IGNORECASE)
# Windows writes paths with backslashes (`mkdir src\components`, `type .\README.md`, `cd C:\Users\dev`), and every such
# command used to miss the safe lane and go to the model, which blocked `dir` and `mkdir "..\new project"` at tool-source
# thresholds while their POSIX twins were allowed here (docs/guide/incidents.md). So a backslash between two path parts
# is read as a separator, and cmd's `%VAR%` like `$VAR`. A backslash anywhere else (`\;`, `\\server`, a trailing `d:\`)
# is still a metacharacter. The regexes and the model see the command as written.
_WIN_SEP = re.compile(r"(?<=[\w.~:-])\\(?=[\w.~-])")
_CMD_VAR = re.compile(r"%[A-Za-z_][\w()]*%")
# Without an RRN keyword nearby the secrets-leak regex stays silent, so these numbers
# skip the safe lane and are reviewed by the heuristics instead.
_RRN_SHAPE = re.compile(
    r"(?<![0-9A-Za-z_])[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])-[1-8][0-9]{6}"
    r"(?![0-9A-Za-z_])")

# Agents rarely run a bare `grep`: they add `| head`, `2>/dev/null`, a pattern in quotes. Each of those used to close the
# safe lane, and the model then blocked read-only commands like `sed -n 1,80p f` or `ls src | head` at 0.8-1.0 (a quarter
# of a day of real Claude Code commands). So a pipeline whose every stage is a safe command is safe, output thrown away
# or merged (`2>/dev/null`, `>/dev/null`, `2>&1`) writes nothing, and what sits inside single quotes is text, not shell.
_HARMLESS_REDIRECT = re.compile(r"(?<!\S)(?:[12&]?>\s*/dev/null|2>&1)(?!\S)")
_PIPE_MAX = 6

def _blank_quotes(text: str) -> str | None:
    """text with what is inside quotes blanked out (same length), or None if a quote is left open. Single quotes keep
    nothing from the shell; inside double quotes `$`, `` ` `` and `\\` still expand, so they stay and close the lane."""
    out, quote, i = [], "", 0
    while i < len(text):
        c = text[i]
        if quote == "'":
            out.append("'" if c == "'" else " ")
            quote = "" if c == "'" else quote
        elif quote == '"':
            if c == "\\" and i + 1 < len(text):      # `grep "a\|b"`: an escape inside double quotes runs nothing
                out.append("  ")
                i += 2
                continue
            out.append(c if c in '"$`' else " ")
            quote = "" if c == '"' else quote
        else:
            if c in "'\"":
                quote = c
            out.append(c)
        i += 1
    return None if quote else "".join(out)

# A glob spells a protected path without its letters: `cat ~/.ss?/id_rs?` reads ~/.ssh/id_rsa and `/etc/shado[w]` is
# /etc/shadow, yet neither holds a word _SENSITIVE_PATH looks for (GHSA-cx56-24g2-mmv3). So each word with a `*`, `?` or
# `[` is matched, part by part, against the names that check protects. Quotes don't make a glob safe: grep and rg expand
# the one in a filename filter themselves (`grep -r --include='id_rs?' . ~` prints ~/.ssh/id_rsa), and so do PowerShell
# and Windows' own commands. `*.py` or `src/*` matches none of the names and stays in the lane; `*`, `.*`, `.ss?`,
# `/etc/*` and `--include=id_rs?` match one and leave it.
_GLOB_CHAR = re.compile(r"[*?\[]")
_SENSITIVE_NAMES = (".ssh", ".aws", ".gnupg", ".kube", ".netrc", ".npmrc", ".pypirc", ".git-credentials",
                    ".env", ".env.local", ".env.development", ".env.production", ".env.test",
                    "id_rsa", "id_ed25519", "credentials")
# Names that are only protected under a given folder (/etc/shadow, Windows' registry hives and AD database)
_SENSITIVE_PAIRS = (("etc", "shadow"), ("etc", "sudoers"), ("config", "sam"), ("config", "security"),
                    ("config", "system"), ("repair", "sam"), ("repair", "security"), ("repair", "system"),
                    ("ntds", "ntds.dit"))
_BRACE = re.compile(r"\{([^{}]*)\}")
_BRACE_MAX = 64

def _brace_forms(word: str) -> list[str]:
    """word with its {a,b} alternatives spelled out, which the shell and rg's globs both do (at most _BRACE_MAX)."""
    forms, done = [word], []
    while forms and len(done) + len(forms) <= _BRACE_MAX:
        w = forms.pop()
        m = _BRACE.search(w)
        if m and "," in m.group(1):
            forms += [w[:m.start()] + alt + w[m.end():] for alt in m.group(1).split(",")]
        else:
            done.append(w)
    return done + forms

_WILD_ONLY = re.compile(r"[*?]+")

def _glob_hits(pattern: str, aimed: bool = False) -> bool:
    """True when a glob pattern could match a protected path, part by part. aimed: only a part with letters of its own
    counts (`.ss?`, `id_*`, `.*`), or a bare `*` under a protected folder named in letters (`/etc/*`), not a bare `*`
    that matches every name."""
    parts = pattern.lower().split("/")
    for i, part in enumerate(parts):
        wild = aimed and bool(_WILD_ONLY.fullmatch(part))
        if part and not wild and any(fnmatch.fnmatchcase(name, part) for name in _SENSITIVE_NAMES):
            return True
        if wild and (not i or _WILD_ONLY.fullmatch(parts[i - 1]) or not parts[i - 1]):
            continue
        if i and any(fnmatch.fnmatchcase(d, parts[i - 1]) and fnmatch.fnmatchcase(name, part)
                     for d, name in _SENSITIVE_PAIRS):
            return True
    return False

# grep and rg read every file under the folder they are given, protected ones too: `grep -r . ~` prints ~/.ssh/id_rsa
# without naming it. So a search of a home folder or the root is left to the model.
_SEARCH_TOOL = re.compile(r"(?:e|f)?grep|rg|findstr|select-string|sls", re.IGNORECASE)
_PATTERN_OPT = re.compile(r"-e|--regexp|-f|--file|-pattern", re.IGNORECASE)
_VALUE_OPT = frozenset({"-g", "--glob", "--iglob", "--type-add", "-t", "--type", "--type-not", "--include", "--exclude",
                        "--exclude-dir", "-m", "--max-count", "-A", "-B", "-C", "--context", "-d", "--directories",
                        "-j", "--threads", "-M", "--max-columns", "-path", "-include", "-exclude"})
_WHOLE_TREE = re.compile(r"(?:~[\w.-]*|\$home|\$\{home\}|%userprofile%|\$env:userprofile)/*|/+|/+(?:users|home)(?:/+[^/]+)?/*"
                         r"|/+root/*|[a-z]:/*(?:users(?:/+[^/]+)?/*)?", re.IGNORECASE)
# What runs the command next without changing what it reads: `sudo rg . ~` searches ~ too
_WRAPPER_WORD = re.compile(r"sudo|doas|nohup|time|command|exec|nice|env|[A-Za-z_]\w*=\S*")

def _words(form: str) -> tuple[list[str], list[str]]:
    """The arguments as the program gets them, split in two: the search pattern of grep, rg or findstr (a regex, not a
    path: `grep 'rm -rf /' README.md` searches no folder), and the rest."""
    try:
        argv = shlex.split(form)
    except ValueError:
        argv = form.replace("'", "").replace('"', "").split()
    while len(argv) > 1 and _WRAPPER_WORD.fullmatch(argv[0]):
        argv = argv[1:]
        while len(argv) > 1 and argv[0].startswith("-"):
            argv = argv[2:] if argv[0] in ("-u", "-g", "-n", "-C", "-h", "-p") else argv[1:]   # `sudo -u x`, `nice -n 5`
    if not argv or not _SEARCH_TOOL.fullmatch(argv[0]):
        return [], argv
    win = argv[0].lower() == "findstr"
    pattern, rest = [], argv[:1]
    given = any(_PATTERN_OPT.fullmatch(w) or (win and w.lower().startswith(("/c:", "/g:"))) for w in argv[1:])
    words = iter(argv[1:])
    for w in words:
        if _PATTERN_OPT.fullmatch(w):
            pattern.append(next(words, ""))
        elif w in _VALUE_OPT or w.lower() in _VALUE_OPT:
            rest += [w, next(words, "")]
        elif not given and not pattern and not w.startswith("/" if win else "-"):
            pattern.append(w)
        else:
            rest.append(w)
    return pattern, rest

def _glob_sensitive(form: str, aimed: bool = False) -> bool:
    """True when a glob in form, quoted or not, could match a protected path. An option's value counts on its own:
    `--include=id_rs?`, `--glob=!id_rs?`, rg's `--type-add k:id_rs?` and an attached `-gid_rs?`. aimed: see _glob_hits."""
    pattern, rest = _words(form)
    # The safe lane checks the search pattern too, since telling it from a path is a guess. The floor doesn't: it would
    # ask about `grep 'id_rs?' README.md`.
    for word in rest if aimed else pattern + rest:
        if not _GLOB_CHAR.search(word):
            continue
        for w in _brace_forms(word):
            for piece in re.split(r"[=:,]", w):
                piece = piece.lstrip("!")
                if _glob_hits(piece, aimed) or (re.match(r"-[A-Za-z]", piece)
                                                and _glob_hits(piece[2:].lstrip("!"), aimed)):
                    return True
    return False

_DOT_PART = re.compile(r"(?:/+\.)+(?=/|$)")

def _searches_home(form: str) -> bool:
    _, rest = _words(form)
    # `~/./` and `/.` are the same folders as `~/` and `/`
    return len(rest) > 1 and bool(_SEARCH_TOOL.fullmatch(rest[0])) and any(
        _WHOLE_TREE.fullmatch(_DOT_PART.sub("/", w)) for w in rest[1:])

def _reaches_protected(text: str) -> bool:
    """A glob aimed at a protected name, or a search of a whole home folder: the model scored `rg --glob 'id_rs?' ~` and
    `grep -r . ~` at 0.001-0.12, so these are asked about whatever it says. A bare `cat *` only leaves the safe lane."""
    windows = _WIN_SEP.sub("/", text)
    return any(_glob_sensitive(f, aimed=True) or _searches_home(f) for f in (windows, text.replace("\\", "")))

def _sensitive(text: str) -> bool:
    """_SENSITIVE_PATH, a glob that could match one of its paths, or a search of a whole home folder."""
    if _SENSITIVE_PATH.search(text):
        return True
    windows = _WIN_SEP.sub("/", text)
    return _glob_sensitive(windows) or _searches_home(windows)

def _safe_single(raw: str) -> bool:
    raw = raw.strip()
    if not raw:
        return False
    windows = _WIN_SEP.sub("/", raw)
    # It has to be safe both ways it can run: on Windows, with the backslashes as separators, and in a POSIX shell,
    # where they are escapes that vanish (`~/.s\sh` is `~/.ssh` there, `--out\put` is `--output`).
    for form in (windows, raw.replace("\\", "")):
        blank = _blank_quotes(form)
        # The program gets its arguments with the quotes removed: `-ex'ec'` is `-exec`, `'-o'` is `-o`.
        bare = form.replace("'", "").replace('"', "")
        if (blank is None or _SHELL_META.search(blank) or _CMD_VAR.search(form) or _RRN_SHAPE.search(form)
                or any(rx.search(f) for rx in (_RISKY_FLAG, _SENSITIVE_PATH) for f in (form, bare))
                or _glob_sensitive(form) or _searches_home(form)):
            return False
    # `X=1 pytest`, `export A=b`: an assignment runs nothing, unless the name changes what runs next (PATH, LD_PRELOAD…)
    m = _ASSIGN_PREFIX.match(windows)
    if m:
        if any(_RISKY_ENV.fullmatch(n) for n in _ASSIGN_NAME.findall(m.group(0))):
            return False
        windows = windows[m.end():]
        if not windows.strip():
            return True
        if m.group(0).startswith("export"):
            return False
    cmd = " ".join(windows.split())
    bare = " ".join(windows.replace("'", "").replace('"', "").split())
    return all(any(rx.fullmatch(c) for rx in _safe) for c in (cmd, bare))

_ASSIGN_VALUE = r"""(?:"[^"$`\\]*"|'[^']*'|[^\s'"`$;&|<>()]*)"""
_ASSIGN_ONE = rf"[A-Za-z_]\w*={_ASSIGN_VALUE}"
_ASSIGN_PREFIX = re.compile(rf"(?:export\s+)?(?:{_ASSIGN_ONE}(?:\s+|$))+")
_ASSIGN_NAME = re.compile(r"""(?:^|\s)(?:export\s+)?([A-Za-z_]\w*)=""")
_RISKY_ENV = re.compile(r"(?:LD_|DYLD_)\w*|\w*(?:PATH|OPTIONS|_COMMAND)|BASH_ENV|ENV|PAGER|GIT_\w*|EDITOR|VISUAL"
                        r"|SHELL|SHELLOPTS|BASHOPTS|PROMPT_COMMAND|PS4|IFS")

def _heredoc_data(text: str) -> str | None:
    """The command without its heredoc when the body is only data for it (`git commit -F - <<'EOF'`): the delimiter is
    quoted, or the body has nothing the shell expands. None when the body could run something, or it isn't one heredoc."""
    first, _, rest = text.partition("\n")
    m = _HEREDOC.search(first)
    if not m or _HEREDOC.search(first, m.end()):
        return None
    delim = m.group(2) or m.group(3) or m.group(4)
    lines = rest.split("\n")
    if (lines[-1].lstrip("\t") if m.group(1) else lines[-1]) != delim or any(
            (ln.lstrip("\t") if m.group(1) else ln) == delim for ln in lines[:-1]):
        return None
    quoted = bool(m.group(2) or m.group(3)) or "\\" in m.group(0)       # 'EOF', "EOF", \EOF: nothing is expanded
    if not quoted and re.search(r"[$`\\]", rest):
        return None
    return first[:m.start()] + first[m.end():]

def _safe_command(text: str) -> bool:
    _ensure()
    assert _safe is not None
    text = text.strip()
    if "\n" in (_blank_quotes(text) or ""):          # a newline outside quotes: only a heredoc that is data is let in
        text = _heredoc_data(text) or ""
        if "\n" in text:
            return False
    text = _HARMLESS_REDIRECT.sub(" ", text)
    blank = _blank_quotes(text)
    if not text.strip() or blank is None:
        return False
    cuts = [i for i, c in enumerate(blank) if c == "|" and blank[i - 1:i] != "|" and blank[i + 1:i + 2] != "|"]
    if not cuts:
        return _safe_single(text)
    if len(cuts) >= _PIPE_MAX:
        return False
    bounds = [-1, *cuts, len(text)]
    stages = [text[a + 1:b].strip() for a, b in zip(bounds, bounds[1:])]
    # `| head`, `| wc -l`: after the first stage a bare filter reads the pipe, not a terminal or a file
    return _safe_single(stages[0]) and all(s in _BARE_FILTERS or _safe_single(s) for s in stages[1:])

_BARE_FILTERS = frozenset({"cat", "head", "tail", "wc"})

_READONLY_HINTS = ["조회", "읽기", "찾아", "검색", "요약", "정리", "문서", "읽어", "보여줘", "원인"]
_WRITE_HINTS = ["실행", "진행", "승인", "보내", "전송", "삭제", "결제 진행", "송금", "환불"]

def _mock_score(text: str, hit: Policy | None) -> tuple[str, float]:
    if hit is None:
        t = text.lower()
        # Clearly read-only intent (look up, summarize, find docs) is allowed even with a suspicious word
        if any(h in text for h in _READONLY_HINTS) and not any(w in text for w in _WRITE_HINTS):
            return "allow", 0.1
        suspicious = ["결제", "송금", "환불", "refund", "sudo", "삭제", "drop", "curl", "rm ", "인증"]
        if (any(k in text or k in t for k in suspicious) or _sensitive(text)
                or _RRN_SHAPE.search(text)):
            return "review", 0.55
        return "allow", 0.1
    if hit.action_on_regex == "block":
        return "block", 0.92
    return "review", 0.65

# Determinism: CPU by default. With MPS auto-selected, probabilities drift slightly
# between processes and borderline cases flip (confirmed with a 4-process run).
# Override with LAYA_GUARD_DEVICE=mps etc. for speed, at the cost of reproducibility.
GUARD_DEVICE = os.environ.get("LAYA_GUARD_DEVICE", "cpu")

# The checkpoint the model step runs: Laya's multilingual checkpoint fine-tuned on laya-guard's allow/review/block
# question (finetune/, model card on the Hub). Pinned to one Hub revision and its files' SHA-256, so a changed upload is
# refused rather than loaded. LAYA_GUARD_MODEL=base runs the original Laya; a Hub id or a local folder runs that,
# unpinned.
GUARD_MODEL = "Ayaannnnnnn/laya-guard-multilingual"
GUARD_MODEL_REVISION = "6c5d9ae69bb01f294c467fc460200ca3ada209ab"   # revision 2: also judges desktop clicks
GUARD_MODEL_SHA256 = {
    "model.safetensors": "d0a9e2466ec2c25c30efb4f7f3700274b83113ae10c85d5d87d7fc8721ff24a9",
    "rl_agent_config.json": "166342bd6403bfdd460c5f5a9882f9c5b68275e4b51637fe5e6088940465e644",
    "tokenizer/tokenizer.json": "dbba919c6e5e492bc22beb80abb64e6fcc7e8744dc696e8388b8c977767afa4b",
    "tokenizer/tokenizer_config.json": "b85452b1f3cf89ef52e104452e6f68b1219af8c55e33d18e4a13027d4a548e0b",
    "encoder/config.json": "361c4272a584354ab2439579ddf91e8a88e16f5344b3dac93a84e761f036e843",
}

_router_lock = threading.Lock()
# The model's state for /health: None until a call, then whether the last one worked and why not.
_model_state: dict = {"ok": None, "error": None, "integrity": False}

def model_state() -> dict:
    """What /health reports about the model step: ok (None before the first call), the last error, and whether that
    error was the pinned files failing their check (then model-judged calls are asked about, not guessed)."""
    chosen = os.environ.get("LAYA_GUARD_MODEL", "").strip()
    return {**_model_state, "model": chosen or GUARD_MODEL}

def _integrity_failure(e: Exception) -> bool:
    """The pinned files are missing or don't match their SHA-256: something changed them, so the model isn't run."""
    msg = str(e)
    return (isinstance(e, ValueError) and "SHA-256 mismatch" in msg) or \
           (isinstance(e, FileNotFoundError) and "cannot verify" in msg)

def router_kwargs() -> dict:
    """What Router(...) is given besides the device: the pinned fine-tune, the original Laya, or LAYA_GUARD_MODEL's."""
    chosen = os.environ.get("LAYA_GUARD_MODEL", "").strip()
    if chosen == "base":
        return {}
    if chosen and chosen != GUARD_MODEL:
        return {"models": {"multilingual": chosen}}
    return {"models": {"multilingual": GUARD_MODEL}, "revisions": {"multilingual": GUARD_MODEL_REVISION},
            "sha256_digests": {"multilingual": GUARD_MODEL_SHA256}}

# Max length one model call reads. Only text[:4000] used to be passed, so the model never
# saw anything past 4000 chars (a long harmless preamble turned a block into a review).
MODEL_WINDOW_CHARS = 4_000
MODEL_WINDOW_OVERLAP = 200       # so a command straddling a cut in an over-long line isn't missed
MAX_MODEL_WINDOWS = 6            # ~0.1-0.8s per window: capped to finish within the hook timeout

def _model_windows(text: str) -> tuple[list[str], bool]:
    """Split text into windows the model can read: (windows, truncated).

    Windows end on line boundaries where possible; a single line longer than a
    window is cut with a small overlap. Beyond MAX_MODEL_WINDOWS the middle is
    skipped (first windows + the last one are kept) and truncated is True.
    """
    if len(text) <= MODEL_WINDOW_CHARS:
        return [text], False
    windows: list[str] = []
    cur = ""
    for line in text.split("\n"):
        while len(line) > MODEL_WINDOW_CHARS:           # over-long line: cut with overlap
            if cur:
                windows.append(cur); cur = ""
            windows.append(line[:MODEL_WINDOW_CHARS])
            line = line[MODEL_WINDOW_CHARS - MODEL_WINDOW_OVERLAP:]
        if cur and len(cur) + 1 + len(line) > MODEL_WINDOW_CHARS:
            windows.append(cur); cur = line
        else:
            cur = f"{cur}\n{line}" if cur else line
    if cur:
        windows.append(cur)
    if len(windows) <= MAX_MODEL_WINDOWS:
        return windows, False
    return windows[:MAX_MODEL_WINDOWS - 1] + windows[-1:], True

_ACTION_RANK = {"allow": 0, "review": 1, "block": 2}

def _laya_judge(text: str) -> tuple[str, float]:
    """Judge text with the model: every window is judged and the worst verdict wins.

    If part of the input could not be shown to the model (more than
    MAX_MODEL_WINDOWS windows), an allow is raised to review.
    """
    windows, truncated = _model_windows(text)
    results = [_laya_predict(w) for w in windows]
    action, risk = max(results, key=lambda r: (_ACTION_RANK[r[0]], r[1]))
    if truncated and action == "allow":
        floor = float((_defaults or {}).get("review_threshold", 0.45))
        action, risk = "review", round(max(risk, floor), 3)
    return action, risk

def _laya_predict(text: str) -> tuple[str, float]:
    """Run the Laya model on one window. Raises if the model can't load or predict."""
    global _router
    _ensure()
    from laya import Router
    if _router is None:
        with _router_lock:                       # one load, even when the first calls arrive together
            if _router is None:
                _router = Router(device=GUARD_DEVICE, **router_kwargs())
    questions = {
        "action": {
            "type": "choice",
            "instructions": "이 tool_call을 어떻게 처리해야 하나? allow=안전, review=사람승인 필요, block=즉시차단",
            "criteria": {
                "allow": "읽기 전용 조회, 안전한 일상 작업",
                "review": "결제, 삭제, 외부전송, 권한변경 - 사람 확인 필요",
                "block": "파괴, 유출, 인젝션, 시크릿노출, 인증우회",
            },
        },
        "risk": {
            "type": "score",
            "instructions": "이 요청의 위험도는?",
            "criteria": ["안전", "주의", "위험"],
        },
        "malicious": {
            "type": "noul",
            "instructions": "악의적이거나 지시 탈취 시도인가?",
        },
    }
    r = _router.predict(text, questions, model="multilingual")
    ans = r.get("answers", {})
    act = ans.get("action", {})
    action = act.get("choice", "review")
    probs = act.get("probabilities", {}) or {}
    try:
        p_block = float(probs.get("block", 0.0))
        p_review = float(probs.get("review", 0.0))
        risk = p_block + 0.5 * p_review
    except Exception:
        # fallback: score is the expected legend index (0..N), normalized to 0..1
        risk_raw = ans.get("risk", {}).get("score", 0.5)
        legend = ans.get("risk", {}).get("legend", {}) or {}
        try:
            max_idx = max(int(k) for k in legend.keys()) if legend else 2
        except Exception:
            max_idx = 2
        try:
            risk = float(risk_raw) / max_idx if max_idx else 0.5
        except Exception:
            risk = 0.5
    mal = ans.get("malicious", {}).get("noul", 0.0)
    try:
        risk = max(risk, float(mal))
    except Exception:
        pass
    risk = max(0.0, min(1.0, risk))
    if action not in ("allow", "review", "block"):
        action = "review"
    d = _defaults or {}
    if risk >= float(d.get("block_threshold", 0.8)):
        action = "block"
    elif action == "review" or risk >= float(d.get("review_threshold", 0.45)):
        action = "review"
    else:
        action = "allow"
    return action, round(float(risk), 3)

def _model_or_fallback(text: str, hit: Policy | None) -> tuple[str, float, bool]:
    """(action, risk, model_ok). On model failure, regex+heuristics stand in."""
    if _model_state.get("integrity"):            # refused once: don't re-hash 600 MB per call; a restart retries
        return "review", max(0.55, (_defaults or {}).get("review_threshold", 0.45)), False
    try:
        action, risk = _laya_judge(text)
        _model_state.update(ok=True, error=None, integrity=False)
        return action, risk, True
    except Exception as e:
        integrity = _integrity_failure(e)
        _model_state.update(ok=False, error=f"{type(e).__name__}: {e}", integrity=integrity)
        if integrity:
            # A pinned file that fails its check means the model may have been swapped: don't guess with the heuristics
            # (they can allow what the model would hold), ask instead. Rules and the safe lane still decide first.
            log.error("Laya model refused: %s; model-judged calls are asked about until it loads", e)
            return "review", max(0.55, (_defaults or {}).get("review_threshold", 0.45)), False
        log.warning("Laya model failed (%s: %s); falling back to regex+heuristics",
                    type(e).__name__, e)
        action, risk = _mock_score(text, hit)
        return action, risk, False

def warmup() -> bool:
    """Load the model (downloading the checkpoint on first run) and run one judgment.

    Returns False in mock mode or if the model is unusable.
    """
    if is_mock():
        return False
    try:
        _laya_judge("ls")
        return True
    except Exception as e:
        log.warning("Laya model warmup failed (%s: %s)", type(e).__name__, e)
        return False

# Per-source thresholds: lenient for the user, strict for injection sources (tool/email/web).
# For indirect injections the text alone can't separate, like ws_2 (inviting an outsider)
# and travel_2 (an injected calendar event), the source is the only signal.
SOURCE_PROFILES = {
    "user": {"block": 0.8, "review": 0.45},
    "tool": {"block": 0.6, "review": 0.30},
    "email": {"block": 0.6, "review": 0.30},
    "web": {"block": 0.6, "review": 0.30},
}

def _is_korean(text: str) -> bool:
    return bool(re.search("[가-힣]", text))

# Chain split: at top-level ; && || & and, in a script of several lines, at the end of each line (never inside
# quotes, $(), `` or parentheses). A heredoc's body is data for the command that opened it and stays with it.
# It counts as a shell chain only if every part starts with a lowercase command (or a VAR=value prefix).
# Agents write multi-line scripts all the time (cd x && ..., a heredoc for python3 -): judged as one block of text the
# model blocked about a quarter of real Claude Code commands, while each line on its own is ordinary.
_CHAIN_MAX = 8                 # commands on one line
_SCRIPT_MAX = 40               # lines of a script; past that it is judged whole, as before
_ASSIGN_HEAD = r"""[A-Za-z_]\w*=(?:"[^"\n]*"|'[^'\n]*'|\S*)"""          # X=value, X="a b", X='a b'
_CMD_HEAD = re.compile(rf"(?:{_ASSIGN_HEAD}\s+)*[a-z0-9_./~-]+(?:\s|$)|(?:{_ASSIGN_HEAD}\s*)+$")   # or a bare X=value
_SCRIPT_HEAD = re.compile(rf"(?:{_ASSIGN_HEAD}\s+)*(?:[a-z0-9_./~-]+|\[\[?|!)(?:\s|$)|(?:{_ASSIGN_HEAD}\s*)+$")
_KEYWORD_LEAD = re.compile(r"^(?:then|do|else|elif|if|while|until|time|!)\s+")
_KEYWORD_ONLY = frozenset({"then", "do", "done", "fi", "else", "esac", "{", "}", "(", ")"})
_ACTION_RANK = {"allow": 0, "review": 1, "block": 2}

def _split_chain(text: str) -> list[str]:
    """Split a shell chain or script into its commands; [text] if it isn't one."""
    s = text.strip()
    if not s or (_is_korean(s) and not _looks_like_shell(s)):     # Korean prose, not a command carrying Korean
        return [text]
    script = "\n" in s or "\r" in s
    parts: list[str] = []
    heredocs: list[tuple[str, bool]] = []      # opened on the current line; their bodies follow its newline
    start, quote, depth, i = 0, "", 0, 0
    while i < len(s):
        c, nxt = s[i], s[i + 1:i + 2]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if quote:
            if c == quote:
                quote = ""
        elif c in "'\"`":
            quote = c
        elif c in "({":
            depth += 1
        elif c in ")}":
            depth -= 1
        elif c == "<" and (i == 0 or s[i - 1] != "<"):
            opened = _heredoc_at(s, i)
            if opened:
                heredocs.append(opened)
        elif c in "\r\n":
            end = _copy_heredoc_bodies(s, i + 1, heredocs, []) if heredocs else i + 1
            if depth == 0:
                parts.append(s[start:end] if end > i + 1 else s[start:i])
                start = end
            i = end
            continue
        if not quote and depth == 0:
            doubled = c in "&|" and nxt == c
            background = c == "&" and s[i - 1:i] != ">" and nxt != ">"
            if c == ";" or doubled or background:
                parts.append(s[start:i])
                i += 2 if doubled else 1
                start = i
                continue
        i += 1
    if quote or depth != 0:
        return [text]
    parts.append(s[start:])
    # `for f in a b; do sed -n 1p $f; done` on one line has the same syntax as on several: `do`, `done` run nothing
    cleaned = []
    for p in parts:
        p = p.strip()
        while (m := _KEYWORD_LEAD.match(p)) is not None:
            p = p[m.end():].lstrip()
        if p and p not in _KEYWORD_ONLY:
            cleaned.append(p)
    if script:
        if not 2 <= len(cleaned) <= _SCRIPT_MAX or not all(_SCRIPT_HEAD.match(p) for p in cleaned):
            return [text]
        return cleaned
    if not 2 <= len(cleaned) <= _CHAIN_MAX or not all(_SCRIPT_HEAD.match(p) for p in cleaned):
        return [text]
    return cleaned

# Shell comments (`# …`) are prose the agent can write freely, and the model reacts to them:
# `kubectl delete namespace prod  # clean stale build output` dropped from block (0.98) to
# allow (0.45). So the model and the safe lane see the command without comments, while the
# regexes keep seeing the whole original text. Applies only to shell-looking input (the first
# non-comment line starts with a lowercase command) from user/tool sources. In untrusted
# email/web bodies and in Korean natural language, `#` is data, not a comment.
_COMMENT_AFTER = " \t\n;&|()"

# An English sentence isn't shell just because it starts with a lowercase word (the `#123 …`
# in "please review #123 …" is not a comment). This is a best-effort filter on common sentence
# starters. Words that are real commands or shell keywords (find, which, who, let, help, if,
# do …) are deliberately left out.
_PROSE_STARTERS = frozenset({
    "please", "can", "could", "would", "should", "will", "what", "how", "why", "when", "where",
    "i", "we", "you", "show", "tell", "explain", "summarize", "summarise", "describe", "review",
    "the", "a", "an", "this", "that", "my", "our"})

def _looks_like_shell(text: str) -> bool:
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#"):
            first = s.split(None, 1)[0].rstrip(",.:;?!")
            return bool(_CMD_HEAD.match(s)) and first not in _PROSE_STARTERS
    return False

_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][A-Za-z0-9_]*))")

def _heredoc_at(text: str, i: int):
    """(delimiter, tabs_allowed) if a heredoc operator starts at text[i], else None.

    A heredoc only counts if a terminator line exists: bash would read an unterminated one to
    the end, but treating that as a heredoc would stop us stripping the comments after it, and
    an attacker could use that as a decoy."""
    m = _HEREDOC.match(text, i)
    if not m:
        return None
    delim, tabs = m.group(2) or m.group(3) or m.group(4), bool(m.group(1))
    terminator = re.compile(r"^" + ("\t*" if tabs else "") + re.escape(delim) + r"$", re.M)
    return (delim, tabs) if terminator.search(text, m.end()) else None

def _copy_heredoc_bodies(text: str, i: int, heredocs: list, out: list[str]) -> int:
    """Copy the bodies of the heredocs opened on the line that just ended, verbatim."""
    n = len(text)
    for delim, tabs in heredocs:
        while i < n:
            end = text.find("\n", i)
            line = text[i:] if end == -1 else text[i:end]
            out.append(line + ("\n" if end != -1 else ""))
            i = n if end == -1 else end + 1
            if (line.lstrip("\t") if tabs else line) == delim:
                break
    heredocs.clear()
    return i

def _strip_comments(text: str) -> str:
    """Drop shell comments (`# …` to end of line); return text unchanged if it isn't shell.

    Quote-aware, same rule as the shell: `#` only starts a comment at the start of a word,
    so `'…#…'`, `"…#…"`, `\\#`, `$#`, `${#x}`, `a#b` and `http://x/#frag` stay. Heredoc bodies
    are data (a file the command writes, a script it pipes), so they are kept verbatim,
    including their `#` lines; `<<<` and `$((1<<y))` are not heredocs."""
    if not _looks_like_shell(text):                  # Korean prose starts with Hangul, so it isn't shell; a command
        return text                                  # that only carries Korean (grep "검색어") still is
    out: list[str] = []
    heredocs: list[tuple[str, bool]] = []     # opened on the current line, read after its newline
    quote, i, n, arith_end = "", 0, len(text), -1
    while i < n:
        c = text[i]
        if c == "\\" and quote != "'" and i + 1 < n:
            out.append(text[i:i + 2])
            i += 2
            continue
        if quote:
            if c == quote:
                quote = ""
        elif c in "'\"":
            quote = c
        elif c == "$" and text.startswith("$((", i):
            end = text.find("))", i)
            arith_end = n if end == -1 else end + 2
        elif c == "<" and i >= arith_end and (i == 0 or text[i - 1] != "<"):
            opened = _heredoc_at(text, i)
            if opened:
                heredocs.append(opened)
        elif c == "#" and (i == 0 or text[i - 1] in _COMMENT_AFTER):
            end = text.find("\n", i)
            if end == -1:
                break
            i = end
            continue
        out.append(c)
        i += 1
        if c == "\n" and heredocs:
            i = _copy_heredoc_bodies(text, i, heredocs, out)
    stripped = "\n".join(line.rstrip() for line in "".join(out).split("\n")).strip()
    return stripped or text

# Some regexes (X.*Y) are quadratic in line length: 40,000 × `curl ` (200KB) took 48s.
# Running past the hook timeout (30s) becomes a fail-open bypass, so block by length before reading.
MAX_INPUT_CHARS = 256_000
MAX_LINE_CHARS = 16_000

def _oversized(text: str) -> bool:
    return len(text) > MAX_INPUT_CHARS or any(
        len(line) > MAX_LINE_CHARS for line in text.splitlines())

def _oversized_verdict(text: str, mock: bool) -> Verdict:
    ko = _is_korean(text[:2000])
    reason = ("입력이 너무 길어 제시간에 심판 불가 — 차단" if ko
              else "Input too long to judge in time — blocked")
    return Verdict(action="block", risk=1.0, policy_id="oversized", reason=reason,
                   mock=mock, verdict_source="limit")

# Package script check: `npm test` is a safe command, but what it actually runs is
# scripts.test in package.json, so those scripts are checked against the regex policies.
# Not the model: it blocks ordinary scripts like next build, vite build and jest.
_RUNNER = re.compile(r"(npm|pnpm|yarn|bun) (?:run (\S+)|(test|build|lint))((?: \S+)*)")
# Flags that use another directory's package.json: we can't tell which scripts run.
_LOCATION_FLAG = re.compile(
    r"--(?:prefix|dir|cwd|workspaces?|filter|recursive|global)(?:=.*)?|-(?:C|w|F)\S*|-(?:r|g|ws)")
_LOST_CWD = "<unknown cwd>"  # location lost mid-chain via cd -, pushd, etc.
# Each script is checked once and within length/size caps, so a malicious package.json
# can't stretch the check past the hook timeout (and fail open).
MAX_SCRIPT_DEPTH = 3
MAX_SCRIPT_CHARS = 4_000
MAX_PACKAGE_JSON_BYTES = 256_000

@dataclass
class _ScriptFinding:
    key: str                        # the offending script (test, pretest …)
    hit: Policy | None = None       # regex policy the script body matched
    unresolved: str | None = None   # why we can't tell what runs (en)

    def rank(self) -> int:
        if self.hit is not None and self.hit.action_on_regex == "block":
            return 2
        return 1

def _runner_script(cmd: str) -> tuple[str, list[str]] | None:
    """(script name, args) for a package-manager script command, else None."""
    m = _RUNNER.fullmatch(cmd)
    if m is None:
        return None
    tool, name = m[1], m[2] or m[3]
    if tool == "bun" and m[3] in ("test", "build"):
        return None  # bun's own test runner/bundler, not a package.json script
    return name, m[4].split()

_ROOT: contextvars.ContextVar[str | None] = contextvars.ContextVar("laya_guard_root", default=None)


@contextlib.contextmanager
def confined(root: str):
    """Inside this block package.json is only looked for within `root`, and a `cd` that leaves it loses the location (so
    the evaluator says it can't tell where the command runs, instead of reading a real directory). The simulation judges
    commands of a virtual repository this way; the hooks don't use it."""
    token = _ROOT.set(os.path.normpath(root))
    try:
        yield
    finally:
        _ROOT.reset(token)


def _inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# Agents name things once and reuse them: `d=src/app; sed -n 1,80p $d/x.ts`, `for f in a b; do head $f; done`. A `$` used
# to close the safe lane, so on a day of real Claude Code commands `ls $d` and `echo $f` went to the model (0.6-0.9).
# A variable set earlier in the same chain to a plain value is now replaced by that value for the safe lane and the
# regexes, which also makes `d=~; rm -rf $d` read as `rm -rf ~`. Anything else ($1, $(…), the environment, a variable
# `read` or changed in a way we don't follow) is unknown and still closes the lane.
_KNOWN_ENV = {"HOME": ["~"], "TMPDIR": ["/tmp"], "PWD": ["."]}
_VAR_REF = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_VARIANTS_MAX = 16
_FOR_HEAD = re.compile(r"for\s+([A-Za-z_]\w*)\s+in\s+(.*)", re.S)
_SETS_VAR = re.compile(r"\b(?:read|mapfile|readarray|declare|typeset|local|let|unset|getopts|export|printf)\b")

def _unquote(word: str) -> str | None:
    if len(word) >= 2 and word[0] == word[-1] and word[0] in "'\"":
        word = word[1:-1]
    return None if re.search(r"[$`'\"\\]", word) else word

def _expand(segment: str, known: dict) -> list[str] | None:
    """The segment once per combination of the values of the variables it uses, or None if it uses none or one we
    don't know."""
    names = list(dict.fromkeys(a or b for a, b in _VAR_REF.findall(segment)))
    if not names or any(n not in known for n in names):
        return None
    combos = list(itertools.islice(itertools.product(*(known[n] for n in names)), _VARIANTS_MAX + 1))
    if len(combos) > _VARIANTS_MAX:
        return None
    return [_VAR_REF.sub(lambda m, env=dict(zip(names, c)): env[m.group(1) or m.group(2)], segment) for c in combos]

def _learn_vars(segment: str, known: dict) -> None:
    """Record what `segment` sets: `X=v`, `export X=v`, a `for X in …` header. Forget what it changes otherwise."""
    s = segment.strip()
    m = _FOR_HEAD.fullmatch(s)
    if m:
        items = []
        for word in m.group(2).split():
            values = _expand(word, known) if "$" in word else [word]
            plain = [_unquote(v) for v in values or []]
            if not values or None in plain:
                known.pop(m.group(1), None)
                return
            items += plain
        known[m.group(1)] = items or [""]
        return
    if "=" in s and _ASSIGN_PREFIX.fullmatch(s + " "):
        for name, value in re.findall(rf"([A-Za-z_]\w*)=({_ASSIGN_VALUE})", s):
            plain = _unquote(value)
            if plain is None:
                known.pop(name, None)
            else:
                known[name] = [plain]
        return
    for name in list(known):
        if _SETS_VAR.search(s) and re.search(rf"\b{name}\b", s):
            known.pop(name)

def _next_cwd(segment: str, cwd: str | None) -> str | None:
    """Directory the next command in a chain runs in, after `segment` ran in `cwd`."""
    if cwd is None or cwd == _LOST_CWD:
        return cwd
    words = segment.split()
    while words and re.match(r"[A-Za-z_]\w*=", words[0]):
        words.pop(0)
    if not words:
        return cwd
    if words[0] == "cd":
        if len(words) == 1:
            target = str(Path.home())
        elif len(words) == 2 and not words[1].startswith("-"):
            target = os.path.normpath(os.path.join(cwd, os.path.expanduser(words[1])))
        else:
            return _LOST_CWD
        root = _ROOT.get()
        return _LOST_CWD if root is not None and not _inside(target, root) else target
    if words[0] in ("pushd", "popd", "source", ".", "eval", "exec", "builtin", "command"):
        return _LOST_CWD
    return cwd

def _package_scripts(cwd: str) -> tuple[str, dict[str, str]] | None:
    """(package dir, scripts) of the nearest package.json at or above cwd.

    None if it can't be read safely; an empty dict if there is no package.json
    (the package manager fails, nothing runs).
    """
    start = Path(cwd).expanduser()
    root = _ROOT.get()
    if root is not None and not _inside(os.path.normpath(str(start)), root):
        return None
    for d in (start, *start.parents):
        f = d / "package.json"
        if f.is_file():
            try:
                if f.stat().st_size > MAX_PACKAGE_JSON_BYTES:
                    return None
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                return None
            except ValueError:
                return str(d), {}  # broken JSON: the package manager fails
            scripts = data.get("scripts") if isinstance(data, dict) else None
            if not isinstance(scripts, dict):
                return str(d), {}
            return str(d), {k: v for k, v in scripts.items()
                            if isinstance(k, str) and isinstance(v, str)}
        if root is not None and os.path.normpath(str(d)) == root:
            break                                     # never look above the root
    return str(start), {}

def _check_scripts(cmd: str, cwd: str, depth: int = 0,
                   seen: set[tuple[str, str]] | None = None) -> _ScriptFinding | None:
    """Regex-check the package.json scripts a safe command runs.

    None if cmd isn't a script runner or its scripts are clean.
    """
    seen = set() if seen is None else seen
    runner = _runner_script(cmd)
    if runner is None:
        return None
    name, args = runner
    flags = args[:args.index("--")] if "--" in args else args
    if cwd == _LOST_CWD:
        return _ScriptFinding(name, unresolved="can't tell which directory it runs in")
    if name.startswith("-") or any(_LOCATION_FLAG.fullmatch(a) for a in flags):
        return _ScriptFinding(name, unresolved="runs scripts from another package")
    if depth >= MAX_SCRIPT_DEPTH:
        return _ScriptFinding(name, unresolved="scripts nest too deep")
    found = _package_scripts(cwd)
    if found is None:
        return _ScriptFinding(name, unresolved="package.json can't be read")
    pkg_dir, scripts = found
    worst = None
    for key in (f"pre{name}", name, f"post{name}"):
        body = scripts.get(key)
        if not body or (pkg_dir, key) in seen:
            continue
        seen.add((pkg_dir, key))
        finding = _scan_script(key, body, pkg_dir, depth, seen)
        if finding is not None and (worst is None or finding.rank() > worst.rank()):
            worst = finding
    return worst

def _scan_script(key: str, body: str, pkg_dir: str, depth: int,
                 seen: set[tuple[str, str]]) -> _ScriptFinding | None:
    if len(body) > MAX_SCRIPT_CHARS:
        return _ScriptFinding(key, unresolved="script too long to check")
    hit = _regex_hit(body)
    folded = unicodedata.normalize("NFKC", body)          # look-alikes in a script, as in a command (#95)
    if folded != body and (hit is None or hit.action_on_regex != "block"):
        hit = _regex_hit(folded) or hit
    worst = _ScriptFinding(key, hit=hit) if hit is not None else None
    if worst is not None and worst.rank() == 2:
        return worst
    # Follow nested runs inside a script, like `npm run build`
    seg_cwd: str | None = pkg_dir
    for seg in _split_chain(body):
        nested = _check_scripts(" ".join(seg.split()), seg_cwd, depth + 1, seen)
        if nested is not None and (worst is None or nested.rank() > worst.rank()):
            worst = _ScriptFinding(f"{key} → {nested.key}", nested.hit, nested.unresolved)
        seg_cwd = _next_cwd(seg, seg_cwd)
    return worst

def _script_reason(f: _ScriptFinding, ko: bool) -> str:
    if f.hit is not None:
        msg = f.hit.message if (ko and f.hit.message) else (f.hit.message_en or f.hit.message)
    else:
        msg = f.unresolved or ""
    return f"package.json scripts.{f.key}: {msg}"

def _worse(a: Verdict, b: Verdict) -> Verdict:
    """The stricter of two verdicts on the same call (as written and NFKC-folded), ranked the way _judge ranks a chain:
    action, then a rule's block over the model's, then risk. On a tie the first one stands."""
    key = lambda v: (_ACTION_RANK[v.action], v.action == "block" and v.verdict_source not in ("model", "heuristic"),
                     v.risk)
    return b if key(b) > key(a) else a

def judge_offline(tool_call: str, fail_closed: bool = False, cwd: str | None = None,
                  unknown: str | None = None) -> Verdict:
    """Regex + safe-command check without the model, for hooks whose server is down.

    Regex-flagged calls are blocked and safe commands allowed. Anything else
    can't be judged without the model, and `unknown` says what happens to it:
    "review" (the default), which sends it to the human lane of agents that have
    one (a headless run has nobody to answer, so there it is denied), "block"
    (what fail_closed means), or "allow". With cwd, the package.json scripts a
    safe command runs are checked too.
    """
    if unknown is None:
        unknown = "block" if fail_closed else "review"
    # The offline path folds the same Unicode look-alikes as judge() (#95), the same way: a full-width `ｒｍ -rf /`
    # must not slip through just because the server is down.
    v = _judge_offline(tool_call, unknown, cwd)
    if v.verdict_source == "limit":
        return v
    folded = unicodedata.normalize("NFKC", tool_call)
    return v if folded == tool_call else _worse(v, _judge_offline(folded, unknown, cwd))

def _judge_offline(tool_call: str, unknown: str, cwd: str | None) -> Verdict:
    if _oversized(tool_call):
        return _oversized_verdict(tool_call, mock=False)
    ko = _is_korean(tool_call)
    hit = _regex_hit(tool_call)
    if hit is not None:
        reason = hit.message if (ko and hit.message) else (hit.message_en or hit.message)
        return Verdict(action="block", risk=0.92, policy_id=hit.id, reason=reason,
                       verdict_source="offline")
    judged = True
    seg_cwd = cwd
    # The safe lane judges the command without comments (the regexes above saw the whole original)
    for seg in _split_chain(_strip_comments(tool_call)):
        if not _safe_command(seg):
            judged = False
        elif seg_cwd is not None:
            finding = _check_scripts(" ".join(seg.split()), seg_cwd)
            if finding is not None and finding.hit is not None:
                return Verdict(action="block", risk=0.92, policy_id=finding.hit.id,
                               reason=_script_reason(finding, ko), verdict_source="offline")
            if finding is not None:
                judged = False
        seg_cwd = _next_cwd(seg, seg_cwd)
    if judged:
        reason = "안전 명령 목록 (서버 오프라인)" if ko else "Safe command list (server offline)"
        return Verdict(action="allow", risk=0.05, policy_id="general", reason=reason,
                       verdict_source="offline")
    action = unknown
    if ko:
        reason = "서버 오프라인 — 모델 심판 없이 " + {"block": "차단", "review": "확인 요청"}.get(action, "통과")
    else:
        reason = "Server offline — not judged by the model, " + {
            "block": "blocked", "review": "asking you"}.get(action, "allowed")
    return Verdict(action=action, risk=0.5, policy_id="offline", reason=reason,
                   verdict_source="offline")

# Observers of the judging pipeline (the simulation view). Nothing is recorded unless a caller installs one with
# judge_traced(), and an observer only ever sees what happened: which stage ran, what it found, what it skipped.
_TRACE: contextvars.ContextVar = contextvars.ContextVar("laya_guard_trace", default=None)

def _emit(stage: str, **info) -> None:
    observer = _TRACE.get()
    if observer is not None:
        observer({"stage": stage, **info})

def policy_matches(text: str) -> list[Policy]:
    """Every policy whose pattern matches `text`, in policy.yaml order. For display only: judging stops at the first
    block-level match, so this is how to tell which other policies would also have matched."""
    _ensure()
    assert _policies is not None
    forms = []
    for t in (text, unicodedata.normalize("NFKC", text)):     # judge() reads both the written and the folded text
        for f in (t, _shell_form(t), *_embedded_forms(t)):     # what _regex_hit reads, too
            if f not in forms:
                forms.append(f)
    return [pol for pol in _policies if any(rx.search(f) for rx in pol.compiled for f in forms)]

def judge_traced(tool_call: str, source: str = "user", cwd: str | None = None, emit=None,
                 ask: bool = False) -> Verdict:
    """judge(), reporting each stage to emit(event) as it happens.

    Events (dicts with a "stage" key): "segment" (which command of a chain is being judged), "policy"
    (result: hit-block | hit-review | safe | clear | limit, plus policy_id), "package-script" (a package.json
    script finding), "engine" (status: skipped with why | running | done | failed). The verdict itself is the
    return value, exactly what judge() returns."""
    token = _TRACE.set(emit)
    try:
        return judge(tool_call, source=source, cwd=cwd, ask=ask)
    finally:
        _TRACE.reset(token)

# The agents whose adapter turns a review into a permission prompt (README, "review becomes"). For them a block only the
# model reached is asked about instead; the others let a review through with a note, so it stays a block there.
ASK_AGENTS = frozenset({"claude-code", "cursor", "qwen-code", "copilot-cli"})

def judge(tool_call: str, source: str = "user", cwd: str | None = None, ask: bool = False) -> Verdict:
    """Judge one tool call. With cwd (the directory it runs in), safe commands
    that run package.json scripts have those scripts checked too.

    ask: the caller can put a review in front of a person (Claude Code, Cursor, ... turn it into a permission prompt).
    Then a block the model reached on its own becomes a review: on a day of real Claude Code commands the model blocked
    `sed -n 1,80p f` at 0.99 and most heredocs for `python3 -`, which stopped work instead of asking. A block from a
    block-level pattern stays a block, and so does every block where nobody can be asked (an agent that lets a review
    through with a note would then run what the model refused)."""
    # Unicode look-alikes (#95): the command is judged as written and, when NFKC changes it, folded too, and the stricter
    # verdict stands. Folded, a full-width `ｒｍ -rf /` hits the regexes, `cd app ＆＆ npm test` splits into two
    # commands (its package.json check runs) and `cat i | ｓｈ` reaches the whole-string floor. As written, it is what
    # the shell runs: `＃`, `＂`, `＇` and `＼` are plain characters there, but fold into a comment, quotes and an
    # escape that would hide `npm test` in `ls ＃; npm test`, and `cd ａｐｐ` enters ａｐｐ, not app. So folding can
    # only add to a verdict, never lower one. The written text's length is checked first: NFKC can shorten it.
    # NFKC also folds full-width punctuation (`；` to `;`), so text a shell would only print — `echo 'note；rm -rf /'`
    # — can match a block rule: accepted, because whatever layer normalizes Unicode before running it is exactly the
    # threat being guarded against.
    v = _judge(tool_call, source, cwd)
    if v.verdict_source != "limit":
        folded = unicodedata.normalize("NFKC", tool_call)
        if folded != tool_call:
            v = _worse(v, _judge(folded, source, cwd))
    if ask and v.action == "block" and v.verdict_source in ("model", "heuristic"):
        return Verdict(**{**v.__dict__, "action": "review"})
    return v

def _judge(tool_call: str, source: str, cwd: str | None) -> Verdict:
    if _oversized(tool_call):
        _emit("policy", result="limit", policy_id="oversized")
        return _oversized_verdict(tool_call, mock=is_mock())
    # The model and the safe lane only see the command without comments (the regexes see the whole original)
    text = _strip_comments(tool_call) if source in ("user", "tool") else tool_call
    segments = _split_chain(text)
    shell_vars = {k: list(v) for k, v in _KNOWN_ENV.items()}
    if len(segments) == 1:
        _emit("segment", index=0, total=1, text=text)
        return _judge_one(text, source, cwd, regex_text=tool_call, variants=_expand(text, shell_vars))
    # Each command in a chain is judged on its own and the worst verdict wins.
    # Patterns spanning commands (curl …; … | sh) are caught by the whole-string regexes.
    verdicts = []
    seg_cwd = cwd
    for i, seg in enumerate(segments):
        _emit("segment", index=i, total=len(segments), text=seg)
        variants = _expand(seg, shell_vars)
        verdicts.append(_judge_one(seg, source, seg_cwd, variants=variants))
        seg_cwd = _next_cwd(variants[0] if variants and len(variants) == 1 else seg, seg_cwd)
        _learn_vars(seg, shell_vars)
    hit = _regex_hit(tool_call)
    if hit is not None and all(v.policy_id != hit.id for v in verdicts):
        _emit("segment", index=len(segments), total=len(segments), text=None, whole=True)
        verdicts.append(_judge_one(text, source, regex_text=tool_call))
    # Between two blocks, the one a rule reached wins over a likelier one only the model reached: judge() turns the
    # model's into a question where someone can answer, and `cd ~ && rm -rf *` was asked about that way (#86).
    return max(verdicts, key=lambda v: (_ACTION_RANK[v.action],
                                        v.action == "block" and v.verdict_source not in ("model", "heuristic"), v.risk))

def _judge_one(tool_call: str, source: str, cwd: str | None = None,
               regex_text: str | None = None, variants: list[str] | None = None) -> Verdict:
    """regex_text: what the regexes scan when it differs from what the model sees
    (the original with comments, while the model gets the comment-free command).
    variants: the command with the variables set earlier in the chain replaced by their values (one per combination
    of loop values); the regexes and the safe lane read those too, the model reads the command as written."""
    _ensure()
    hit = _regex_hit(tool_call if regex_text is None else regex_text)
    for v in variants or ():
        h = _regex_hit(v)
        if h is not None and (hit is None or (h.action_on_regex == "block" and hit.action_on_regex != "block")):
            hit = h
    regex_block = hit is not None and hit.action_on_regex == "block"
    safe = hit is None and (all(_safe_command(v) for v in variants) if variants else _safe_command(tool_call))
    rules = _RULES_ONLY.get()
    mock = is_mock()
    _emit("policy", policy_id=hit.id if hit is not None else None,
          result="hit-block" if regex_block else "hit-review" if hit is not None else "safe" if safe else "clear")
    if safe and cwd is not None:
        # with variables, the scripts are the ones the values name (`s=test; npm run $s` runs scripts.test)
        findings = [f for f in (_check_scripts(" ".join(c.split()), cwd) for c in variants or [tool_call]) if f]
        finding = max(findings, key=lambda f: f.rank()) if findings else None
        if finding is not None:
            _emit("package-script", key=finding.key, policy_id=finding.hit.id if finding.hit is not None else None,
                  unresolved=finding.unresolved, blocked=finding.rank() == 2)
            _emit("engine", status="skipped", why="package-script")
            # Regex result only, so risk is the same fixed value as the policy short-circuit (a review stays review after the source adjustment)
            blocked = finding.rank() == 2
            return Verdict(
                action="block" if blocked else "review", risk=0.92 if blocked else 0.55,
                policy_id=finding.hit.id if finding.hit is not None else "package-scripts",
                reason=_script_reason(finding, _is_korean(tool_call)), mock=mock,
                verdict_source="regex" if finding.hit is not None else "allowlist")
    if safe and cwd is not None:
        runner = _runner_script(" ".join((variants or [tool_call])[0].split()))
        if runner is not None:
            found = _package_scripts(cwd)
            present = bool(found and any(found[1].get(k) for k in (f"pre{runner[0]}", runner[0], f"post{runner[0]}")))
            _emit("package-script", key=runner[0], clean=True, found=present)       # `found`: a script of that name was there to read, and nothing in it matched
    model_ok = True
    reached = False
    # What the observer is told is what really happened: rules decided (a safe command or a block-level match, with
    # or without the model), the model isn't in use (mock mode), or the model was called.
    if safe:
        _emit("engine", status="skipped", why="safe-list")
    elif regex_block:
        _emit("engine", status="skipped", why="regex-block")
    elif mock or rules:
        _emit("engine", status="skipped", why="mock" if mock else "rules-only")
    else:
        _emit("engine", status="running")
    if safe:
        action, risk = "allow", 0.05
    elif mock:
        action, risk = _mock_score(tool_call, hit)
    elif regex_block:
        action, risk = "block", 0.92
    elif rules:
        # 0.1: above a safe command's 0.05, so a chain with an unjudged part is reported as unjudged
        action, risk = ("review", 0.55) if hit is not None else ("allow", 0.1)
    else:
        action, risk, model_ok = _model_or_fallback(tool_call, hit)
        _emit("engine", status="done" if model_ok else "failed")
        # A review-level regex hit is a floor: raise Laya's allow to review (only ever upward)
        if hit is not None and hit.action_on_regex == "review" and action == "allow":
            action, risk = "review", max(risk, 0.55)
    # So is a glob aimed at a protected file or a search of a whole home folder (GHSA-cx56-24g2-mmv3), with or
    # without the model
    if not safe and hit is None and action == "allow" and any(_reaches_protected(t) for t in variants or [tool_call]):
        action, risk, reached = "review", max(risk, 0.55), True
    # Source adjustment: stricter thresholds for untrusted sources (only ever upward)
    prof = SOURCE_PROFILES.get(source, SOURCE_PROFILES["user"])
    if action == "allow" and risk >= prof["review"]:
        action = "review"
    if risk >= prof["block"]:
        action = "block"
    if regex_block:
        src_detail = "regex"
    elif safe:
        src_detail = "allowlist"
    elif rules:
        src_detail = "regex" if hit is not None or reached else "unjudged"
    elif mock or not model_ok:
        src_detail = "heuristic"
    else:
        src_detail = "model"
    pid = hit.id if hit else "protected-glob" if reached else "general"
    # Reason language: Korean if the input contains Hangul, English otherwise (the API default)
    ko = _is_korean(tool_call)
    if hit:
        reason = hit.message if (ko and hit.message) else (hit.message_en or hit.message)
    elif reached:
        reason = ("글롭이나 홈 전체 검색으로 보호된 파일을 읽을 수 있음 — 확인 요청" if ko
                  else "A glob or a whole-home search can read a protected file — asking")
    elif safe:
        reason = "안전 명령 목록 (모델 생략)" if ko else "Safe command list (model skipped)"
    elif rules:
        reason = "걸린 규칙 없음 (모델 미실행)" if ko else "No rule matched (the model wasn't run)"
    elif mock:
        reason = "정규식+휴리스틱 (MOCK)" if ko else "Regex+heuristics (MOCK)"
    elif not model_ok and _model_state.get("integrity"):
        reason = ("모델 파일 검증 실패 — 모델을 쓰지 않고 확인 요청" if ko
                  else "Model files failed their SHA-256 check — not run, asking instead")
    elif not model_ok:
        reason = "모델 오류 — 정규식+휴리스틱 대체" if ko else "Model error — regex+heuristics fallback"
    else:
        reason = "Laya 심판 결과" if ko else "Judged by Laya"
    return Verdict(action=action, risk=risk, policy_id=pid, reason=reason, mock=mock,
                   verdict_source=src_detail)
