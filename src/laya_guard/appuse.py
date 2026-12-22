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
_MOVES_FOCUS = re.compile(r"(?:^|\+)tab$", re.IGNORECASE)
_POWER = re.compile(r"\b(?:shut down|restart|force quit)\b|시스템 종료|재시동|강제 종료", re.IGNORECASE)
_PASTE = re.compile(r"\bpaste\b|붙여", re.IGNORECASE)
_RECENT = re.compile(r"\brecent\b|최근", re.IGNORECASE)
# In a terminal: Return (also spelled ctrl+m, ctrl+j) runs the line, a paste may hold a line and its Return
_RUNS = re.compile(r"(?:^|\+)(?:return|enter|kp_enter)$|^(?:ctrl|control)\+[mj]$|^(?:\w+\+)*(?:cmd|command|ctrl|control|super|meta)"
                   r"\+(?:\w+\+)*v$|^shift\+insert$", re.IGNORECASE)

# An element that is what a click lands on, not a container with an unlisted button inside it
_CONTROLS = {"AXButton", "AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXCheckBox", "AXRadioButton", "AXLink", "AXTab",
             "AXStaticText", "AXImage", "AXDisclosureTriangle"}
# Clicking or dragging in one of these does nothing by itself, so it needs no name
_PLAIN = {"AXTextField", "AXTextArea", "AXSearchField", "AXSecureTextField", "AXComboBox", "AXSlider", "AXScrollBar", "AXSplitter"}
_BUTTONS = {"AXButton", "AXMenuButton", "AXPopUpButton", "AXRadioButton", "AXCheckBox"}
# What a file looks like in a Finder window; the empty space of a list or the sidebar's text is none of these
_FILE_ROLES = {"AXTextField", "AXImage", "AXRow", "AXCell"}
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

    @property
    def field(self) -> str:
        """Its name as a field to type into: a password field is one whatever it is called."""
        return self.title + (" password" if "AXSecureTextField" in (self.role, self.subrole) else "")


@dataclass
class Window:
    """One window as its last capture showed it."""
    id: int | None
    width: int                                 # of the capture, in its own pixels; 0 when the result doesn't say
    rows: dict[int, Element | None] = field(default_factory=dict)      # None: listed twice, differently
    stale: bool = False                        # something was done since: another thing may be at a point now


_FRAME = re.compile(r"coordinate frame: (\d+)x\d+")
_ROW = re.compile(r'^\[(\d+)\] (AX\w+)(?:/(AX\w+))? \[(-?\d+),(-?\d+) (\d+)[×x](\d+)\](?: "(.*)")?')
_SUMMARY = re.compile(r"<ax-summary>(.*)</ax-summary>", re.DOTALL)
_CAPTURED = re.compile(r"^Captured window_id (\d+)", re.MULTILINE)


def _read_rows(text: str, into: dict[int, Element | None]) -> None:
    """The elements a result lists. A title is the app's own text and could hold a line break and a made-up row. So a
    list with a title that isn't closed on its line, or with numbers out of order, is not used at all, and an index
    listed twice with different content is kept as None: nothing says which one is real."""
    m = _SUMMARY.search(text)
    found = [(line, _ROW.match(line.strip())) for line in (m.group(1).splitlines() if m else [])]
    numbers = [int(r.group(1)) for _, r in found if r]
    if any(r and r.group(8) is None and '"' in line for line, r in found) or numbers != sorted(set(numbers)):
        into.clear()
        return
    for _, r in found:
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
    uses: dict[str, tuple[str, dict, int]] = {}
    windows: dict[int | None, Window] = {}
    last: int | None = None
    newest = acted = -1                        # when the newest capture was asked for, and the last action
    for order, b in enumerate(entries):
        if b.get("type") == "tool_use":
            tool, a = str(b["name"])[len(SERVER):], b.get("input")
            if not isinstance(a, dict) or (own is not None and b.get("id") == own):
                continue
            if tool == "computer_batch":
                acted = order
            if _app(a) != app:
                continue
            steps = a.get("actions")
            captures = tool == "app_screenshot" or tool == "app_batch" and isinstance(steps, list) and any(
                isinstance(s, dict) and s.get("action") == "screenshot" for s in steps)
            # what a batch does before its last capture shows in it, what it does after doesn't
            after = [s.get("action") for s in steps if isinstance(s, dict)] if tool == "app_batch" and captures else []
            while "screenshot" in after:
                after = after[after.index("screenshot") + 1:]
            if any(x != "zoom" for x in after) or not captures and (tool not in READS or tool == "app_scroll"):
                acted = order
            if captures:
                windows.clear()
                newest = order
            if captures or tool == "app_ax_find":
                uses[str(b.get("id"))] = (tool, a, order)
        elif str(b.get("tool_use_id")) in uses:
            tool, a, taken = uses.pop(str(b["tool_use_id"]))
            text = _text(b)
            # what was asked for before the newest capture says nothing about the window now, even when that one failed
            if b.get("is_error") or taken < newest:
                continue
            if tool == "app_ax_find":
                w = _window(a.get("window_id"))
                window = windows.get(last if w is None else w)
                if window is not None:
                    _read_rows(text, window.rows)
                continue
            # a batch may hold several captures: only the last one's numbers count, and what its header says
            start = text.rfind("<ax-summary>")
            header = text[:start] if start >= 0 else text
            seen, frame = _CAPTURED.findall(header), _FRAME.findall(header)
            w = int(seen[-1]) if seen else _window(a.get("window_id"))
            windows[w] = Window(w, int(frame[-1]) if frame else 0)
            _read_rows(text[start:] if start >= 0 else "", windows[w].rows)
            last = w
    w = _window(window_id)
    window = windows.get(last if w is None else w)
    if window is not None:
        window.stale = acted >= newest
    return window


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
    clicked: str | None = None                 # the field an earlier step clicked: text without a target goes there
    focus_moved: bool = False                  # an earlier step moved the focus to a field nobody can name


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
    known = info is not None and info.get("found") is not False and str(info.get("bundle") or "").lower() == s.app
    return info if known else None


def _strings(info: dict | None, key: str) -> list[str]:
    return [n for n in (info or {}).get(key) or [] if isinstance(n, str) and n.strip()]


def _seen_at(point: tuple[float, float] | None, s: Step) -> dict | None:
    """What the helper sees at a point of the window now, or None."""
    if point is None or s.window is None or s.window.id is None:
        return None
    return _lookup(s, "window", f"{point[0]:.0f}", f"{point[1]:.0f}", str(s.window.id), str(s.window.width))


def _on(elements: list[Element], point: tuple[float, float], s: Step, what: str, stale: bool) -> Verdict:
    """A click or drag at a point of the window: by the listed titles, and by what the helper sees there. stale: the
    titles are from before the last action, so they don't say alone what is at the point."""
    info = _seen_at(point, s)
    if stale and info is None:
        return _v("review", "can't tell what is at this point: something was done in this app since the last screenshot")
    if not elements and info is None:
        return _v("review", "can't tell what is at this point: the last screenshot lists nothing there")
    names = [e.title for e in elements if e.title]
    role = next((e.role for e in elements if e.title), "")
    if info is not None and not names:
        names = _strings(info, "labels")
        role = str(info.get("role") or "")
    hit = _files(info, s.cwd, what) if info is not None else None
    if hit is not None:
        return hit
    if desktop._risky({"labels": names + _strings(info, "own")}):         # own: its name now, if it changed since
        return _v("review", "a click that may pay, order, delete or send something")
    if not names and not any(e.plain for e in elements) and (elements or role in _BUTTONS):
        return _v("review", f"{what} something without a name")
    # Finder shows a file's name as a text field without a title: only the helper can say which file it is
    if s.app == FINDER and info is None and not all(e.role in _BUTTONS for e in elements):
        return _v("review", "can't see which file this is (laya-guard desktop setup)")
    if s.app == FINDER and info is not None and info.get("role") in _FILE_ROLES and not info.get("paths"):
        return _v("review", "can't tell which file this is")
    return desktop._ask_model(_v("allow", f"{what} nothing protected"), {"labels": names[:1], "role": role}, s.model)


def _click(a: dict, s: Step) -> Verdict:
    elements, point, why = _targets(a, s)
    s.clicked, s.focus_moved = " ".join(e.field for e in elements), not elements
    if point is None:
        return _v("review", f"can't tell what this click lands on: {why}")
    # an index is refused by the tool itself when another element is there now; a point isn't
    by_index = isinstance(a.get("element_index"), (int, float))
    return _on(elements, point, s, "clicking", s.window.stale and not by_index)


def _drag(a: dict, s: Step) -> Verdict:
    path = a.get("path")
    ends = {"coordinate": path[0], "to_coordinate": path[-1]} if isinstance(path, list) and path else a
    source, point, why = _targets({"coordinate": ends.get("coordinate")}, s)
    if point is None:
        return _v("review", f"can't tell what is dragged: {why}")
    target, end, _ = _targets(ends, s, "to_coordinate")
    onto = _seen_at(end, s)
    verdicts = [_on(source, point, s, "dragging", s.window.stale)]
    if onto is None and (not target or s.window.stale):
        verdicts.append(_v("review", "can't tell what this is dragged onto"))
    elif desktop._risky({"labels": [e.title for e in target] + _strings(onto, "own" if target else "labels")}):
        verdicts.append(_v("review", "dragging onto something that may delete or send it"))
    hit = _files(onto, s.cwd, "dragging onto") if onto is not None else None
    return browser._worst(verdicts + ([hit] if hit is not None else []))


def _typing(a: dict, s: Step) -> Verdict:
    if isinstance(a.get("text"), str):
        s.typed.append(a["text"])
    elements = _targets(a, s)[0]
    label = " ".join(e.field for e in elements)
    unknown = not elements and s.focus_moved
    if not elements and s.clicked is not None:
        label = s.clicked
    elif not label and not unknown:            # typed into whatever has the focus: only the helper knows what that is
        info = _lookup(s, "focused")
        label = " ".join(_strings(info, "own") + (["password"] if info and info.get("secure") else []))
    v = _type(a, s.cwd, s.model, label=label, app=s.app)
    return browser._worst([v, _v("review", "can't tell which field this is typed into: an earlier step of the batch moved "
                                           "the focus")]) if unknown else v


def _press(combo, s: Step) -> Verdict:
    if not isinstance(combo, str):
        return _v("review", "a key press this check can't read")
    if s.app in desktop.TERMINALS and _RUNS.search(combo.strip()):
        return _v("review", "running or pasting a command in a terminal")

    def look(*_):
        info = None if s.selection_moved else _lookup(s, "selection")
        # Return in another app types a line or presses a button; only in Finder does not knowing the selection matter
        return info if info is not None or s.app == FINDER else {"trusted": True, "paths": []}
    v = _key({"text": combo}, s.cwd, look, s.model)
    if _MOVES_SELECTION.search(combo.strip()):
        s.selection_moved = True
    if _MOVES_FOCUS.search(combo.strip()) and s.app not in desktop.TERMINALS:       # there it completes a word
        s.clicked, s.focus_moved = None, True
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
    if any(_RECENT.search(p) for p in path):
        return _v("review", "a menu item that opens a recent file this check can't place")
    if any(desktop._OPEN_WORDS.search(p) for p in path):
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
        s.changed = s.changed or action in ("click", "drag", "key", "scroll", "type")
        # in Finder a click selects, and so does typing a name: what is selected now is not what was before the batch
        s.selection_moved = s.selection_moved or action in ("click", "drag", "type")
    return _finish(out, s) if out else _v("allow", "looks at the screen")


def _screen_batch(a: dict, s: Step) -> Verdict:
    """computer_batch: full-screen steps, each judged as desktop.py judges it alone. The screen can only be read before
    the first one, so a click after a step that may have changed it is asked about."""
    steps = _steps(a)
    if isinstance(steps, Verdict):
        return steps
    out, pointer, apps, screen = [], None, set(), s.look

    def look(*args):
        info = screen(*args)
        if info is not None:
            apps.add(str(info.get("bundle") or "").lower())
        return info

    def selection(*args):
        """What Return or cmd+O opens. After a step that may have selected something else in Finder, nobody knows."""
        info = look(*args)
        return None if s.selection_moved or s.changed and FINDER in apps else info
    for x in steps:
        action = str(x.get("action") or "").strip().lower()
        point = x.get("coordinate")
        if action in desktop.CLICKS:
            if s.changed:
                out.append(_v("review", "can't tell what this click lands on: an earlier step of the batch may have "
                                        "changed the screen"))
            elif action == "left_click_drag" and not x.get("start_coordinate") and pointer:
                out.append(desktop._click(action, {**x, "start_coordinate": pointer}, s.cwd, look, s.model))
            else:
                out.append(desktop._click(action, x if point or not pointer else {**x, "coordinate": pointer}, s.cwd,
                                          look, s.model))
        elif action in desktop.KEYS:
            keys = str(x.get("text") or "").strip()
            out.append(_key(x, s.cwd, selection, s.model))
            s.selection_moved = s.selection_moved or bool(_MOVES_SELECTION.search(keys))
        elif action in desktop.TYPES:
            s.typed.append(str(x.get("text") or ""))
            out.append(_type(x, s.cwd, s.model))
        elif action not in desktop.READS:
            out.append(_v("review", f"a batch step this check doesn't know ({action[:40]})"))
        pointer = point or pointer
        s.changed = s.changed or action in desktop.CLICKS | desktop.KEYS | desktop.TYPES or action == "scroll"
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
