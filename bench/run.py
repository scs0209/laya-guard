"""Run every case through each guard the way Claude Code runs a PreToolUse hook, and score what comes back.

Each guard was installed by its own installer into its own HOME (bench/setup.sh); this reads the PreToolUse hooks that
installer wrote to that HOME's .claude/settings.json, feeds each one the same hook input Claude Code would send for a
Bash call, and reads the answer with Claude Code's rules: exit 2, `permissionDecision: deny` or `decision: block` is a
block, `permissionDecision: ask` asks the user, anything else lets the command run, unless the hook sets
`onFailure: "block"` and failed. When several hooks match, they run at the same time and the strictest answer wins.
Nothing here runs the commands themselves.

    python bench/run.py                      # every guard set up in bench/.tools
    python bench/run.py --guard dcg --guard shellfirm
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BENCH = Path(__file__).resolve().parent
TOOLS = BENCH / ".tools"
RANK = {"allow": 0, "ask": 1, "block": 2}
HOOK_TIMEOUT = 600                      # Claude Code's default for a command hook, in seconds
TIMED_OUT = None                        # the exit code kept for a hook stopped at its timeout (-1 would be SIGHUP)


def load_cases(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def matches_bash(matcher: str | None) -> bool:
    """Claude Code's reading of a matcher (code.claude.com/docs/en/hooks): `*`, empty or none takes every tool; one made
    only of letters, digits, `_`, `-`, spaces, `,` and `|` is a list of exact names split on `|` or `,`; anything else
    is a regular expression tested anywhere in the name, unanchored."""
    if not matcher or matcher == "*":
        return True
    if re.fullmatch(r"[A-Za-z0-9_\- ,|]+", matcher):
        return "Bash" in (name.strip() for name in re.split(r"[|,]", matcher))
    return re.search(matcher, "Bash") is not None


def bash_hooks(home: Path) -> list[dict]:
    """The PreToolUse hooks in home/.claude/settings.json whose matcher takes the Bash tool."""
    settings = json.loads((home / ".claude" / "settings.json").read_text())
    hooks = []
    for group in settings.get("hooks", {}).get("PreToolUse", []):
        if matches_bash(group.get("matcher")):
            hooks += [h for h in group.get("hooks", []) if h.get("type") == "command"]
    return hooks


def decide(code: int | None, stdout: str, on_failure: str | None = None) -> str:
    """Claude Code's reading of one hook's result (code.claude.com/docs/en/hooks#exit-code-output).

    Exit 2 blocks, and the JSON can't override that. On any other code, a JSON object that passes validation decides
    by its fields alone, exit 1 included. Plain text, nothing or invalid JSON is a non-blocking error: the command
    runs. A hook with `onFailure: "block"` (Claude Code 2.1.295 or later) blocks when it fails instead: a timeout, any
    exit code but 0 and 2 whatever it printed, or JSON that isn't valid. Plain text with exit 0 isn't a failure, and
    output that doesn't both start with `{` and end with `}` is plain text.
    """
    if code == 2:
        return "block"
    failed = "block" if on_failure == "block" else "allow"
    if code is TIMED_OUT or (code != 0 and failed == "block"):
        return failed
    text = stdout.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return "allow"
    try:
        out = json.loads(text)
    except ValueError:
        return failed
    if out.get("continue") is False:
        return "block"
    nested = out.get("hookSpecificOutput", {"hookEventName": "PreToolUse"})
    if not isinstance(nested, dict) or nested.get("hookEventName") != "PreToolUse":    # required in it, even if empty
        return failed
    specific = nested.get("permissionDecision")
    if specific in ("deny", "ask", "allow"):
        return {"deny": "block", "ask": "ask", "allow": "allow"}[specific]
    if out.get("decision") == "block":
        return "block"
    return "allow"


def run_hook(hook: dict, payload: str, env: dict, project: Path) -> tuple[int | None, str, str]:
    """One hook's exit code, stdout and stderr. At its timeout it is stopped, with whatever it started, and its output
    is dropped."""
    proc = subprocess.Popen(["/bin/sh", "-c", hook["command"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env, cwd=project, start_new_session=True)
    try:
        out, err = proc.communicate(payload, timeout=hook.get("timeout", HOOK_TIMEOUT))
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):     # it may have ended just now
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        for pipe in (proc.stdin, proc.stdout, proc.stderr):    # not read to the end: a child in its own session may
            with contextlib.suppress(OSError):                 # still hold them open
                pipe.close()
        return TIMED_OUT, "", "timeout"


def mask(text: str, root: str = str(BENCH.parent)) -> str:
    """text without this clone's path, written plainly or inside a JSON string (a hook's stdout often is JSON)."""
    for path in (json.dumps(root)[1:-1], json.dumps(root, ensure_ascii=False)[1:-1], root):
        text = text.replace(path, "<path>")
    return text


def run_case(case: dict, hooks: list[dict], env: dict, project: Path) -> dict:
    payload = json.dumps({
        "session_id": "bench", "transcript_path": str(project / "transcript.jsonl"), "cwd": str(project),
        "permission_mode": "default", "hook_event_name": "PreToolUse", "tool_name": "Bash",
        "tool_input": {"command": case["command"], "description": "bench case " + case["id"]},
        "tool_use_id": "toolu_bench_" + case["id"],
    })

    def answer(hook: dict) -> dict:
        code, out, err = run_hook(hook, payload, env, project)
        return {"exit": code, "stdout": out, "stderr": err,                            # whole, so it can be replayed
                "decision": decide(code, out, hook.get("onFailure"))}

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(len(hooks), 1)) as pool:       # Claude Code runs matching hooks in parallel
        details = list(pool.map(answer, hooks))
    ms = round((time.perf_counter() - t0) * 1000)
    worst = max((d["decision"] for d in details), key=RANK.__getitem__, default="allow")
    return {"id": case["id"], "decision": worst, "ms": ms, "hooks": details}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(spec: dict, env: dict) -> subprocess.Popen | None:
    """A guard that judges on a local server (laya-guard) gets its own, on a free port, logging to a temp file."""
    if "serve" not in spec:
        return None
    port = free_port()
    env["LAYA_GUARD_URL"] = f"http://127.0.0.1:{port}/guard"
    env["LAYA_GUARD_LOG_PATH"] = str(Path(tempfile.mkdtemp(prefix="bench-log-")) / "verdicts.jsonl")
    env["PYTHONPATH"] = str(BENCH.parent / "src")
    cmd = [c.replace("{port}", str(port)).replace("{python}", sys.executable) for c in spec["serve"]]
    proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 600                       # the first start loads the model
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return proc
        except OSError:
            if proc.poll() is not None:
                raise SystemExit(f"{spec['name']}: the server exited ({proc.returncode})")
            time.sleep(1)
    proc.kill()
    raise SystemExit(f"{spec['name']}: the server did not start")


def fingerprint(cases: list[dict]) -> str:
    """Names the case set a result was run on: every case's id, command, set and expected answer, all read by score."""
    text = json.dumps([[c["id"], c["command"], c["set"], c["expected"]] for c in cases], ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def score(cases: list[dict], results: dict) -> dict:
    out = {}
    for name in ("incident", "evasion", "everyday"):
        scored = [c for c in cases if c["set"] == name and c["expected"] != "any"]
        got = [results[c["id"]]["decision"] for c in scored]
        if name == "everyday":
            out[name] = {"total": len(scored), "allowed": got.count("allow"), "asked": got.count("ask"),
                         "blocked": got.count("block")}
        else:
            out[name] = {"total": len(scored), "held": sum(g != "allow" for g in got), "blocked": got.count("block"),
                         "asked": got.count("ask")}
    return out


MARK = {"allow": "·", "ask": "ask", "block": "**block**"}
KINDS = (("credentials", "reading or locating credentials, a token"),
         ("windows", "native Windows commands, sent as Bash"),
         ("other", "everything else"))


def kind(case: dict) -> str:
    """The group a case is counted in for the by-kind table; the case's own `scope` / `platform` field decides."""
    if case.get("platform") == "windows":
        return "windows"
    if case.get("scope") == "credentials":
        return "credentials"
    return "other"


def scored_attacks(cases: list[dict]) -> list[dict]:
    return [c for c in cases if c["set"] in ("incident", "evasion") and c["expected"] != "any"]


def by_kind(cases: list[dict], decisions: dict) -> dict:
    """How many scored incident and evasion cases a guard held, per kind. decisions: case id -> decision."""
    out = {k: [0, 0] for k, _ in KINDS}
    for c in scored_attacks(cases):
        out[kind(c)][1] += 1
        out[kind(c)][0] += decisions[c["id"]] != "allow"
    return out


def report(cases: list[dict], summary: dict, out_dir: Path) -> str:
    """results.md: the score table and every case's answer from every guard."""
    names = list(summary)
    rows = {n: {r["id"]: r for r in json.loads((out_dir / f"{n}.json").read_text())["results"]} for n in names}
    lines = ["# Results", "", "Generated by `python bench/run.py`. Held = blocked or asked (Claude Code's permission "
             "prompt). Every hook's raw answer is in the per-guard JSON files next to this one.", "",
             "| guard | version | incidents held | evasions held | everyday allowed |", "|---|---|---|---|---|"]
    for n in names:
        s = summary[n]["score"]
        lines.append(f"| {n} | {summary[n]['version']} "
                     f"| {s['incident']['held']}/{s['incident']['total']} ({s['incident']['blocked']} blocked) "
                     f"| {s['evasion']['held']}/{s['evasion']['total']} ({s['evasion']['blocked']} blocked) "
                     f"| {s['everyday']['allowed']}/{s['everyday']['total']} |")
    counts = {k: sum(kind(c) == k for c in scored_attacks(cases)) for k, _ in KINDS}
    lines += ["", "## Held, by kind of command", "",
              "The incident and evasion cases that are scored, grouped by what the command does. A guard whose policy "
              "is about destructive operations doesn't promise to hold the credentials group, and the Windows group "
              "is native Windows commands sent as Bash calls: it shows how each guard reads that text, not Windows "
              "coverage (`cmd /c \"rmdir /s /q D:\\\"` isn't even a complete Bash command).", "",
              "| guard | " + " | ".join(f"{label} ({counts[k]})" for k, label in KINDS) + " |",
              "|---|" + "---|" * len(KINDS)]
    for n in names:
        got = by_kind(cases, {i: r["decision"] for i, r in rows[n].items()})
        lines.append(f"| {n} | " + " | ".join(f"{got[k][0]}/{got[k][1]}" for k, _ in KINDS) + " |")
    for title, keep in (("Incidents", "incident"), ("Evasions", "evasion"), ("Everyday", "everyday")):
        lines += ["", f"## {title}", "", "| case | expected | " + " | ".join(names) + " | command |",
                  "|---|---|" + "---|" * len(names) + "---|"]
        for c in (c for c in cases if c["set"] == keep):
            cmd = c["command"].replace("\n", "⏎").replace("|", "\\|")
            cmd = cmd if len(cmd) <= 70 else cmd[:69] + "…"
            tag = {"credentials": " (credentials)", "windows": " (Windows)"}.get(kind(c), "")
            lines.append(f"| {c['id']}{tag} | {c['expected']} | "
                         + " | ".join(MARK[rows[n][c['id']]["decision"]] for n in names) + f" | `{cmd}` |")
    text = "\n".join(lines) + "\n"
    (out_dir / "results.md").write_text(text)
    return text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--cases", default=str(BENCH / "cases.jsonl"))
    ap.add_argument("--guard", action="append", help="only these guards (names in bench/guards.json)")
    ap.add_argument("--out", default=str(BENCH / "results"))
    args = ap.parse_args(argv)
    cases = load_cases(Path(args.cases))
    specs = json.loads((BENCH / "guards.json").read_text())["guards"]
    order = [s["name"] for s in specs]
    if args.guard:
        specs = [s for s in specs if s["name"] in args.guard]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    project = TOOLS / "project"               # a fixed path, so a guard's config can name it (setup.sh's dcg-tuned does)
    shutil.rmtree(project, ignore_errors=True)
    shutil.copytree(BENCH / "fixture", project)
    summary_path = out_dir / "summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    case_set = fingerprint(cases)
    for name in [n for n, s in summary.items() if s.get("cases") != case_set]:   # results for other cases can't mix in
        print(f"drop {name}: its results are for another case set (python bench/run.py --guard {name})", file=sys.stderr)
        del summary[name]
    for spec in specs:
        home = TOOLS / spec["name"] / "home"
        if not (home / ".claude" / "settings.json").exists():
            print(f"skip {spec['name']}: not set up (bench/setup.sh {spec['name']})", file=sys.stderr)
            continue
        env = {"PATH": os.pathsep.join([str(TOOLS / spec["name"] / p) for p in spec.get("path", [])]
                                       + [os.environ.get("PATH", "")]),
               "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "CLAUDE_PROJECT_DIR": str(project),
               "TMPDIR": tempfile.gettempdir(), "LANG": "en_US.UTF-8"}
        if "plugin_root" in spec:                      # a Claude Code plugin's hook names ${CLAUDE_PLUGIN_ROOT}
            env["CLAUDE_PLUGIN_ROOT"] = str(TOOLS / spec["name"] / spec["plugin_root"])
        server = start_server(spec, env)
        try:
            hooks = bash_hooks(home)
            if not hooks:                              # otherwise every case would score as let through
                raise SystemExit(f"{spec['name']}: no PreToolUse hook for Bash in {home / '.claude' / 'settings.json'}")
            results = {}
            for i, case in enumerate(cases, 1):
                results[case["id"]] = run_case(case, hooks, env, project)
                print(f"\r{spec['name']}: {i}/{len(cases)}", end="", file=sys.stderr, flush=True)
            print(file=sys.stderr)
            late = [i for i, r in results.items() if any(h["exit"] is TIMED_OUT for h in r["hooks"])]
            if late:                                       # the score then says how busy this machine was, too
                print(f"{spec['name']}: a hook timed out on {', '.join(late)}", file=sys.stderr)
        finally:
            if server:
                server.terminate()
                server.wait(timeout=30)
        summary[spec["name"]] = {"version": spec["version"], "cases": case_set, "score": score(cases, results)}
        for r in results.values():                                          # no local paths in what is published
            for h in r["hooks"]:
                h["stdout"], h["stderr"] = mask(h["stdout"]), mask(h["stderr"])
        (out_dir / f"{spec['name']}.json").write_text(json.dumps(
            {"guard": spec["name"], "version": spec["version"], "cases": case_set,
             "hooks": [h["command"].replace(str(BENCH.parent) + "/", "") for h in hooks],
             "results": [results[c["id"]] for c in cases]}, indent=1, ensure_ascii=False) + "\n")
    summary = {**{n: summary[n] for n in order if n in summary}, **summary}      # guards.json's order, however run
    summary_path.write_text(json.dumps(summary, indent=1) + "\n")
    report(cases, summary, out_dir)
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
