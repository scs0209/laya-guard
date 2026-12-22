"""The Claude desktop app's computer use: its `app_*` tools and batches (the MCP server `computer-use`).

These tools act on one app in the background. A click names an element index or a point inside the app's window, never a
point on the screen, so macOS can't be asked what is there (desktop.py's way). But both come from the last
`app_screenshot` of that window, whose result lists the elements with their index, role, place and title:

    [5] AXButton [10,187 48×48] "Send"

That result is in the agent's transcript, so a click is judged by the title listed there. What can't be tied to a listed
element is asked about: no transcript, an index that isn't listed, a point on nothing listed, a click on whatever has the
focus, or a point named after an earlier step of the same batch may have changed the window. The agent's own
`action_summary` is never used: it is what the agent says, not what is on the screen.

The laya-guard-ax helper, when it is set up, also says what is at that place of the window: the file a Finder row stands
for (its name is listed without a title), the name of a button listed without one, or an element that wasn't listed.
Without it such a click is asked about.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from . import browser, desktop
from .desktop import _files, _key, _type, _v
from .guard import Verdict

SERVER = "mcp__computer-use__"
FINDER = "com.apple.finder"
MAX_STEPS = 50
MAX_TRANSCRIPT = 4_000_000

# They only look, arrange windows, or ask the person for access in the Claude app's own dialog.
READS = {"app_screenshot", "app_zoom", "app_ax_find", "app_list_windows", "app_focus", "app_scroll", "app_release",
         "app_bring_to_current_space", "list_apps", "list_granted_applications", "open_application", "request_access",
         "request_full_control", "release_full_control", "switch_display"}
_MOVES_SELECTION = re.compile(r"(?:^|\+)(?:up|down|left|right|home|end|page_?up|page_?down|tab)$", re.IGNORECASE)
_POWER = re.compile(r"\b(?:shut down|restart|force quit)\b|시스템 종료|재시동|강제 종료", re.IGNORECASE)
_PASTE = re.compile(r"\bpaste\b|붙여", re.IGNORECASE)

# An element that is what a click lands on, not a container with an unlisted button inside it
_CONTROLS = {"AXButton", "AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXCheckBox", "AXRadioButton", "AXLink", "AXTab",
             "AXStaticText", "AXImage", "AXDisclosureTriangle"}
# Clicking or dragging in one of these does nothing by itself, so it needs no name
_PLAIN = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider", "AXScrollBar", "AXSplitter"}
_BUTTONS = {"AXButton", "AXMenuButton", "AXPopUpButton", "AXRadioButton", "AXCheckBox"}
_WINDOW_BUTTONS = {"AXCloseButton", "AXZoomButton", "AXMinimizeButton", "AXFullScreenButton"}


# --- what the last screenshot listed ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class Element:
    role: str
    subrole: str
    box: tuple[int, int, int, int]
    title: str

    @property
    def plain(self) -> bool:
        return not self.title and (self.role in _PLAIN or self.subrole in _WINDOW_BUTTONS)


@dataclass
class Window:
    """One window as its last capture showed it."""
    id: int | None
    width: int                                 # of the capture, in its own pixels; 0 when the result doesn't say
    rows: dict[int, Element | None] = field(default_factory=dict)      # None: listed twice, differently


_FRAME = re.compile(r"coordinate frame: (\d+)x\d+")
_ROW = re.compile(r'^\[(\d+)\] (AX\w+)(?:/(AX\w+))? \[(-?\d+),(-?\d+) (\d+)[×x](\d+)\](?: "(.*)")?')
_SUMMARY = re.compile(r"<ax-summary>(.*)</ax-summary>", re.DOTALL)
_CAPTURED = re.compile(r"^Captured window_id (\d+)", re.MULTILINE)


def _read_rows(text: str, into: dict[int, Element | None]) -> None:
    """The elements a result lists. An index listed twice with different content (a title can hold a line break and a
    made-up row) is kept as None: nothing says which one is real."""
    m = _SUMMARY.search(text)
    for line in m.group(1).splitlines() if m else []:
        r = _ROW.match(line.strip())
        if r:
            n = int(r.group(1))
            e = Element(r.group(2), r.group(3) or "", tuple(int(r.group(i)) for i in range(4, 8)), r.group(8) or "")
            into[n] = e if into.get(n, e) == e else None


def _blocks(line: str) -> list[dict]:
    try:
        entry = json.loads(line)
    except ValueError:
        return []
    message = entry.get("message") if isinstance(entry, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _text(block: dict) -> str:
    inner = block.get("content")
    if isinstance(inner, str):
        return inner
    return "\n".join(b["text"] for b in inner or [] if isinstance(b, dict) and isinstance(b.get("text"), str))


def _app(a: dict) -> str:
    app = a.get("app")
    app = app.strip().lower() if isinstance(app, str) else ""
    return FINDER if app == "finder" else app


def _window(value) -> int | None:
    return int(value) if isinstance(value, (int, float)) else None


def listed(transcript: str | None, app: str, window_id=None, call: dict | None = None) -> Window | None:
    """The app's window as its last capture showed it, or None when that isn't known. A capture that
    has no result yet, or failed, leaves nothing known: the one before it no longer says what an index means. `call` is
    the input being judged: the transcript already holds that call when the hook runs, and a batch that takes a screenshot
    at its end must not count as one that was already taken."""
    if not transcript or not app:
        return None
    try:
        with open(transcript, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - MAX_TRANSCRIPT))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    entries: list[dict] = []
    answered: set[str] = set()
    own = None
    for line in lines:
        if '"tool_use' not in line and '"tool_result' not in line:
            continue
        for b in _blocks(line):
            if b.get("type") == "tool_use" and str(b.get("name") or "").startswith(SERVER):
                entries.append(b)
            elif b.get("type") == "tool_result":
                answered.add(str(b.get("tool_use_id")))
                entries.append(b)
    for b in reversed(entries):
        if call is not None and b.get("type") == "tool_use" and b.get("input") == call and str(b.get("id")) not in answered:
            own = b.get("id")
            break
    uses: dict[str, tuple[str, dict]] = {}
    windows: dict[int | None, Window] = {}
    last: int | None = None
    for b in entries:
        if b.get("type") == "tool_use":
            tool, a = str(b["name"])[len(SERVER):], b.get("input")
            if not isinstance(a, dict) or _app(a) != app or (own is not None and b.get("id") == own):
                continue
            steps = a.get("actions")
            captures = tool == "app_screenshot" or tool == "app_batch" and isinstance(steps, list) and any(
                isinstance(s, dict) and s.get("action") == "screenshot" for s in steps)
            if captures:
                windows.clear()
            if captures or tool == "app_ax_find":
                uses[str(b.get("id"))] = (tool, a)
        elif str(b.get("tool_use_id")) in uses:
            tool, a = uses.pop(str(b["tool_use_id"]))
            text = _text(b)
            if b.get("is_error"):
                continue
            if tool == "app_ax_find":
                w = _window(a.get("window_id"))
                window = windows.get(last if w is None else w)
                if window is not None:
                    _read_rows(text, window.rows)
                continue
            seen = _CAPTURED.search(text)
            last = int(seen.group(1)) if seen else _window(a.get("window_id"))
            # a batch may hold several captures: only the last one's numbers count
            start = text.rfind("<ax-summary>")
            frame = _FRAME.findall(text)
            windows[last] = Window(last, int(frame[-1]) if frame else 0)
            _read_rows(text[start:] if start >= 0 else "", windows[last].rows)
    w = _window(window_id)
    return windows.get(last if w is None else w)


# --- one step --------------------------------------------------------------------------------------------------------

@dataclass
class Step:
    """What the steps of one call share."""
    app: str
    cwd: str | None
    look: object
    model: object
    window: Window | None = None
    changed: bool = False                      # an earlier step may have changed what is at a point
    selection_moved: bool = False              # an earlier key may have changed what is selected
    typed: list[str] = field(default_factory=list)


def _targets(a: dict, s: Step, key: str = "coordinate") -> tuple[list[Element], tuple[float, float] | None, str]:
    """The listed elements the step lands on, the point of the window it lands at, and why it can't be told (when there
    is no point). A point on nothing listed has no elements: a capture lists only some of what is in the window."""
    if s.window is None:
        return [], None, "no screenshot of this window that this check can read"
    index, point = a.get("element_index"), a.get(key)
    if key == "coordinate" and isinstance(index, (int, float)):
        e = s.window.rows.get(int(index))
        if not e:
            return [], None, f"element {int(index)} is not in the last screenshot's list"
        return [e], (e.box[0] + e.box[2] / 2, e.box[1] + e.box[3] / 2), ""
    if not (isinstance(point, (list, tuple)) and len(point) == 2 and all(isinstance(c, (int, float)) for c in point)):
        return [], None, "it names no element or point"
    if s.changed:
        return [], None, "an earlier step of the batch may have changed what is at this point"
    x, y = point
    hits = [e for e in s.window.rows.values()
            if e and e.box[0] <= x <= e.box[0] + e.box[2] and e.box[1] <= y <= e.box[1] + e.box[3]]
    return hits if any(e.role in _CONTROLS or e.role in _PLAIN for e in hits) else [], (x, y), ""


def _lookup(s: Step, what: str, *args: str) -> dict | None:
    """The helper's answer about this app only: one built before it took an app answers for the frontmost app."""
    info = s.look(what, *args, s.app)
    return info if info is not None and str(info.get("bundle") or "").lower() == s.app else None


def _on(elements: list[Element], point: tuple[float, float], s: Step, what: str) -> Verdict:
    """A click or drag at a point of the window: by the listed titles, and by what the helper sees there."""
    info = None
    if s.window is not None and s.window.id is not None:
        info = _lookup(s, "window", f"{point[0]:.0f}", f"{point[1]:.0f}", str(s.window.id), str(s.window.width))
    if not elements and info is None:
        return _v("review", "can't tell what is at this point: the last screenshot lists nothing there")
    names = [e.title for e in elements if e.title]
    role = next((e.role for e in elements if e.title), "")
    if info is not None and not names:
        names = [n for n in info.get("labels") or [] if isinstance(n, str) and n.strip()]
        role = str(info.get("role") or "")
    if desktop._risky({"labels": names}):
        return _v("review", "a click that may pay, order, delete or send something")
    hit = _files(info, s.cwd, what) if info is not None else None
    if hit is not None:
        return hit
    if not names and not any(e.plain for e in elements) and (elements or role in _BUTTONS):
        return _v("review", f"{what} something without a name")
    # Finder shows a file's name as a text field without a title: only the helper can say which file it is
    if s.app == FINDER and info is None and not all(e.role in _BUTTONS for e in elements):
        return _v("review", "can't see which file this is (laya-guard desktop setup)")
    return desktop._ask_model(_v("allow", f"{what} nothing protected"), {"labels": names[:1], "role": role}, s.model)


def _click(a: dict, s: Step) -> Verdict:
    elements, point, why = _targets(a, s)
    return _on(elements, point, s, "clicking") if point else _v("review", f"can't tell what this click lands on: {why}")


def _drag(a: dict, s: Step) -> Verdict:
    path = a.get("path")
    ends = {"coordinate": path[0], "to_coordinate": path[-1]} if isinstance(path, list) and path else a
    source, point, why = _targets({"coordinate": ends.get("coordinate")}, s)
    if point is None:
        return _v("review", f"can't tell what is dragged: {why}")
    target = _targets(ends, s, "to_coordinate")[0]
    if desktop._risky({"labels": [e.title for e in target]}):
        return _v("review", "dragging onto something that may delete or send it")
    return _on(source, point, s, "dragging")


def _typing(a: dict, s: Step) -> Verdict:
    if isinstance(a.get("text"), str):
        s.typed.append(a["text"])
    fields = _targets(a, s)[0]
    return _type(a, s.cwd, s.model, label=" ".join(e.title for e in fields), app=s.app)


def _press(combo, s: Step) -> Verdict:
    if not isinstance(combo, str):
        return _v("review", "a key press this check can't read")
    if s.app in desktop.TERMINALS and re.search(r"(?:^|\+)(?:return|enter)$", combo.strip(), re.IGNORECASE):
        return _v("review", "running what is typed in a terminal")

    def look(*_):
        info = None if s.selection_moved else _lookup(s, "selection")
        # Return in another app types a line or presses a button; only in Finder does not knowing the selection matter
        return info if info is not None or s.app == FINDER else {"trusted": True, "paths": []}
    v = _key({"text": combo}, s.cwd, look, s.model)
    s.selection_moved = s.selection_moved or bool(_MOVES_SELECTION.search(combo.strip()))
    return v


def _menu(a: dict, s: Step) -> Verdict:
    path = [p for p in a.get("path") or [] if isinstance(p, str)] if isinstance(a.get("path"), list) else []
    if not path:
        return _v("allow", "lists a menu") if "list" in a and not a.get("path") else \
            _v("review", "a menu call this check can't read")
    if desktop._risky({"labels": path}) or _POWER.search(path[-1]):
        return _v("review", f"a menu item that may delete, send or pay ('{path[-1][:40]}')")
    if s.app in desktop.TERMINALS and _PASTE.search(path[-1]):
        return _v("review", "pasting into a terminal")
    if desktop._OPEN_WORDS.search(path[-1]):
        return _press("cmd+o", s)
    return _v("allow", "a menu item on nothing protected")


# --- the calls -------------------------------------------------------------------------------------------------------

def _steps(a: dict) -> list | Verdict:
    steps = a.get("actions")
    if not isinstance(steps, list) or not all(isinstance(x, dict) for x in steps):
        return _v("review", "a batch this check can't read")
    return steps if len(steps) <= MAX_STEPS else _v("review", "too many steps in one batch to check")


def _finish(verdicts: list[Verdict], s: Step) -> Verdict:
    """The strictest step decides; text typed in several steps is also read as one, since it lands as one."""
    if len(s.typed) > 1:
        verdicts.append(_type({"text": "".join(s.typed)}, s.cwd, app=s.app))
    return browser._worst(verdicts) if verdicts else _v("allow", "an empty batch")


def _app_batch(a: dict, s: Step) -> Verdict:
    steps = _steps(a)
    if isinstance(steps, Verdict):
        return steps
    out = []
    for x in steps:
        action = x.get("action")
        if action == "click":
            out.append(_click(x, s))
        elif action == "drag":
            out.append(_drag(x, s))
        elif action == "type":
            out.append(_typing(x, s))
        elif action == "key":
            out.append(_press(x.get("combo"), s))
        elif action == "screenshot":
            s.window = None                      # later steps use the numbers of a capture nobody has seen yet
        elif action not in ("scroll", "zoom"):
            out.append(_v("review", f"a batch step this check doesn't know ({str(action)[:40]})"))
        s.changed = s.changed or action in ("click", "drag", "key", "scroll")
    return _finish(out, s) if out else _v("allow", "looks at the screen")


def _screen_batch(a: dict, s: Step) -> Verdict:
    """computer_batch: full-screen steps, each judged as desktop.py judges it alone. The screen can only be read before
    the first one, so a click after a step that may have changed it is asked about."""
    steps = _steps(a)
    if isinstance(steps, Verdict):
        return steps
    out, pointer = [], None
    for x in steps:
        action = str(x.get("action") or "").strip().lower()
        point = x.get("coordinate")
        if action in desktop.CLICKS:
            if s.changed:
                out.append(_v("review", "can't tell what this click lands on: an earlier step of the batch may have "
                                        "changed the screen"))
            elif action == "left_click_drag" and not x.get("start_coordinate") and pointer:
                out.append(desktop._click(action, {**x, "start_coordinate": pointer}, s.cwd, s.look, s.model))
            else:
                out.append(desktop._click(action, x if point or not pointer else {**x, "coordinate": pointer}, s.cwd,
                                          s.look, s.model))
        elif action in desktop.KEYS:
            keys = str(x.get("text") or "").strip()
            look = (lambda *_: None) if s.selection_moved else s.look
            out.append(_key(x, s.cwd, look, s.model))
            s.selection_moved = s.selection_moved or bool(_MOVES_SELECTION.search(keys))
        elif action in desktop.TYPES:
            s.typed.append(str(x.get("text") or ""))
            out.append(_type(x, s.cwd, s.model))
        elif action not in desktop.READS:
            out.append(_v("review", f"a batch step this check doesn't know ({action[:40]})"))
        pointer = point or pointer
        s.changed = s.changed or action in desktop.CLICKS or action in desktop.KEYS or action == "scroll"
    return _finish(out, s) if out else _v("allow", "looks at the screen")


def judge_app_call(tool_name: str | None, a, cwd: str | None, look, transcript: str | None, model=None) -> Verdict | None:
    """The verdict for one of these tools, or None for any other (desktop.py goes on with it)."""
    if not (tool_name or "").startswith(SERVER):
        return None
    tool = tool_name[len(SERVER):]
    if tool in READS:
        return _v("allow", "looks at the screen or asks the person for access")
    if tool == "read_clipboard":
        return _v("review", "the clipboard is read")
    if tool != "write_clipboard" and tool != "computer_batch" and not tool.startswith("app_"):
        return None
    if not isinstance(a, dict):
        return _v("review", "a desktop call this check can't read")
    s = Step(_app(a), cwd, look, model)
    if tool == "write_clipboard":
        return _type(a, cwd)
    if tool == "computer_batch":
        return _screen_batch(a, s)
    if tool == "app_key":
        return _press(a.get("combo"), s)
    if tool == "app_menu":
        return _menu(a, s)
    if tool in ("app_click", "app_type", "app_drag", "app_batch"):
        s.window = listed(transcript, s.app, a.get("window_id"), a)
        return {"app_click": _click, "app_type": _typing, "app_drag": _drag, "app_batch": _app_batch}[tool](a, s)
    return _v("review", f"a desktop tool this check doesn't know ({tool[:40]})")
