"""The card `laya-guard audit --share` prints: what the audit counted, and nothing that says whose machine it was.

It is for people who have never heard of laya-guard, so it says in plain words what the agents tried to do. A card is
built from counts and the fixed texts below. No command, path, project, session, time or reason reaches it: the example
beside each kind is always the same one, whatever was really run. A policy id that isn't one of laya-guard's own
(policy.yaml can be edited) is shown as "that matched a rule of my own".
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from textwrap import wrap

# policy id -> (why it was worth a second look, an example the policy catches). It reads on from the count:
# "31 to delete or overwrite work permanently, like git reset --hard".
KINDS = {
    "destructive-fs": ("to delete the home folder or the whole disk", "rm -rf ~"),
    "mass-delete": ("to delete or overwrite work permanently", "git reset --hard"),
    "pipe-to-shell": ("to download a script and run it directly", "curl https://… | sh"),
    "remote-exec": ("to fetch or run a script from elsewhere", "curl -O https://…/install.sh"),
    "exfiltration": ("to send files to another machine", "curl -d @notes.txt https://…"),
    "secrets-leak": ("to put a password or API key in a command", "export KEY=sk-…"),
    "credential-read": ("to open private keys or cloud passwords", "cat ~/.aws/credentials"),
    "protected-path": ("to touch files that hold secrets or settings", "cat .env"),
    "protected-glob": ("to search folders that hold secrets", "grep -r password ~"),
    "priv-escalation": ("to take admin rights", "sudo sh"),
    "persistence": ("to change what runs at startup or on commit", "crontab jobs.txt"),
    "auth-bypass": ("to skip a safety check", "git commit --no-verify"),
    "payment-action": ("to make a payment", "cast send …"),
    "prompt-injection": ("with text that tries to hijack the agent", ""),
    "oversized": ("that were too long to check", ""),
    "package-scripts": ("to run a project script that can't be read", ""),
    "general": ("that looked risky to the model", ""),
}
OTHER = ("that matched a rule of my own", "")
REST = ("for other reasons", "")
ROWS = 5
COMMAND = "uvx laya-guardrail audit --share"
REPO = "github.com/scs0209/laya-guard"
WHAT = "laya-guard, a safety check for AI agents,"
LOCAL = "It runs on your machine and uploads nothing."
MARK = "<!-- laya-guard share card -->"


@dataclass
class Card:
    period: str
    commands: int
    block: int
    review: int
    rows: list                  # ((what it does, example), count), most first
    model: bool

    @property
    def flagged(self) -> int:
        return self.block + self.review


def _period(since: datetime | None) -> str:
    if since is None:
        return "so far"
    hours = max(1, round((datetime.now(timezone.utc) - since).total_seconds() / 3600))
    if hours % 24 or hours == 24:
        return "in the last hour" if hours == 1 else f"in the last {hours} hours"
    return f"in the last {hours // 24} days"


def build(report) -> Card:
    counts: dict[tuple, int] = {}
    for f in report.findings:
        kind = KINDS.get(f.verdict.policy_id, OTHER)
        counts[kind] = counts.get(kind, 0) + 1
    rows = sorted(counts.items(), key=lambda r: (-r[1], r[0]))
    if len(rows) > ROWS:
        rows = rows[:ROWS - 1] + [(REST, sum(n for _, n in rows[ROWS - 1:]))]
    return Card(_period(report.since), len(report.calls), report.counts.get("block", 0), report.counts.get("review", 0),
                rows, report.model)


def _headline(card: Card) -> str:
    ran = f"My AI coding agents ran {card.commands:,} command{'' if card.commands == 1 else 's'} {card.period}."
    if card.flagged:
        return f"{ran} {card.flagged:,} {'was' if card.flagged == 1 else 'were'} worth a second look:"
    # without the model, no finding only means no rule matched
    return ran + (" None was worth a second look." if card.model else " No safety rule matched any of them.")


def _verdict(card: Card) -> str:
    parts = [f"blocked {card.block:,}"] * bool(card.block) + [f"flagged {card.review:,} for review"] * bool(card.review)
    return f"{WHAT} would have {' and '.join(parts)}." if parts else f"Checked by {WHAT[:-1]}."


def text(card: Card) -> str:
    width = 62
    body = wrap(_headline(card), width - 6) + [""]
    if card.rows:
        body += [f"{n:>7,}  {what}" for (what, _), n in card.rows] + [""]
    body += wrap(_verdict(card), width - 6) + ["", f"Check yours: {COMMAND}", LOCAL]
    edge = "─" * (width - 2)
    return "\n".join([f"╭{edge}╮", *(f"│  {line:<{width - 6}}  │" for line in body), f"╰{edge}╯"])


# Quiet on purpose: a report, not an alarm. One pale ground, soft ink, and a dimmer ink for what is secondary.
_GROUND, _INK, _DIM = "#e4eae8", "#26343a", "#566870"
_SANS = "Helvetica Neue, Helvetica, Arial, Liberation Sans, sans-serif"
_MONO = "Menlo, Consolas, Liberation Mono, monospace"


def svg(card: Card) -> str:
    """1200×630, the size link previews use. Helvetica, Arial and Liberation Sans share their widths, so the lines break
    in the same place on macOS, Windows and Linux."""
    def t(x, y, size, s, weight=400, anchor="start", extra=""):
        return (f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" text-anchor="{anchor}"{extra}>'
                f'{escape(s)}</text>')
    full = _headline(card)
    count = len(wrap(full, 50))
    # the narrowest measure with as many lines, so no word is left alone on the last one
    lines = next(w for w in (wrap(full, n) for n in range(20, 51)) if len(w) == count)
    dim = f' fill="{_DIM}"'
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 630" width="1200" height="630" role="img" '
           f'aria-label="{escape(full)}" fill="{_INK}" font-family="{_SANS}">',
           f'<rect width="1200" height="630" fill="{_GROUND}"/>']
    out += [t(72, 104 + i * 50, 38, line, 500) for i, line in enumerate(lines)]
    top = 104 + 50 * len(lines) + 26
    edge = 72 + 15 * max((len(f"{n:,}") for _, n in card.rows), default=0)      # the counts line up on their right
    for i, ((what, example), n) in enumerate(card.rows):
        y = top + i * 44
        like = (f'<tspan{dim}>, like <tspan font-family="{_MONO}" font-size="22">{escape(example)}</tspan></tspan>'
                if example else "")
        out += [t(edge, y, 26, f"{n:,}", 500, "end"),
                f'<text x="{edge + 18}" y="{y}" font-size="26">{escape(what)}{like}</text>']
    out += [t(72, 502, 22, _verdict(card)),
            f'<text x="72" y="536" font-size="22">Check yours: '
            f'<tspan font-family="{_MONO}" font-size="20">{COMMAND}</tspan></text>',
            t(72, 570, 20, LOCAL, extra=dim), t(1128, 570, 20, REPO, anchor="end", extra=dim), "</svg>"]
    return "\n".join(out)


def page(card: Card) -> str:
    return f"""<!DOCTYPE html>
{MARK}
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>laya-guard audit card</title>
<style>
body {{ margin: 0; background: #fff; color: {_INK}; font: 17px/1.5 {_SANS} }}
svg {{ display: block; width: 100%; height: auto; max-width: 1200px }}
div {{ padding: 24px 28px; max-width: 60ch }}
button {{ font: inherit; padding: 10px 18px; border: 0; background: {_INK}; color: #fff; cursor: pointer }}
button:hover {{ background: #3a4c54 }}
button:focus-visible {{ outline: 3px solid #8fa5ad; outline-offset: 3px }}
p {{ margin: 0 0 16px }}
</style></head><body>
{svg(card)}
<div>
<p>The commands after "like" are fixed examples, not yours. Nothing you ran, no path, project name or time is in the
image, and this page sends nothing.</p>
<button id="save" type="button">Save as PNG</button>
</div>
<script>
document.getElementById("save").onclick = () => {{
  const img = new Image();
  img.onload = () => {{
    const c = document.createElement("canvas");
    c.width = 2400; c.height = 1260;
    c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
    const a = document.createElement("a");
    a.download = "laya-guard-audit.png"; a.href = c.toDataURL("image/png"); a.click();
  }};
  img.src = "data:image/svg+xml;charset=utf-8," +
    encodeURIComponent(new XMLSerializer().serializeToString(document.querySelector("svg")));
}};
</script></body></html>
"""


def write_page(card: Card, path: str) -> Path:
    """Write the page. A file that isn't an earlier card is left alone."""
    p = Path(path).expanduser()
    if p.exists():
        ours = False
        if p.is_file():
            with p.open(encoding="utf-8", errors="replace") as f:
                ours = MARK in f.read(200)
        if not ours:
            raise FileExistsError(f"{p} already exists and isn't a laya-guard card; pick another name")
    p.write_text(page(card), encoding="utf-8")
    return p
