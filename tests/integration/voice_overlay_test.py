"""voice-overlay on conftest's headless Sway, driven as the voice tool
drives it: through state.json and live.jsonl in its voice folder, and by
the pointer for its drag.

  uv run pytest -c pytest.toml tests/integration/voice_overlay_test.py
"""

import json
import os
import re
import struct
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import pytest
from gi.repository import GLib, Gtk4LayerShell

from gtk_widgets.lib.parse import is_array, is_object
from gtk_widgets.lib.ui.widget_base import Gtk
from gtk_widgets.lib.wayland import Connection
from gtk_widgets.widgets.voice_overlay.main import Overlay

WAIT_S = 3.0
OUTPUT = (1280, 720)  # conftest's headless output, scale 1
EXTENT = 100_000
BTN_LEFT = 0x110
DRAG_STEPS = 20
# zwlr_virtual_pointer_manager_v1 / zwlr_virtual_pointer_v1 requests
CREATE_POINTER = 0
MOTION_ABSOLUTE, BUTTON, FRAME, DESTROY = 1, 2, 4, 8
PRESSED, RELEASED = 1, 0
TARGET: Mapping[str, str | int | bool] = {
    "kind": "window",
    "label": "Ghostty",
    "id": "4",
}
LOCKED: Mapping[str, str | int | bool] = {
    "kind": "tmux",
    "label": "voice-claude",
    "id": "%109",
    "locked": True,
}
LOCK = "\U000f033e"  # main.GLYPH_LOCK
# a value in state.json, as voice-status writes it
type Field = str | int | bool | Mapping[str, str | int | bool] | None


class Voice:
    """The voice tool's side: writes the files the overlay watches."""

    def __init__(self, voice_dir: Path) -> None:
        self.dir = voice_dir
        voice_dir.mkdir(parents=True, exist_ok=True)
        _ = (voice_dir / "live.jsonl").write_text("")

    def state(self, state: str, since: int = 0, **fields: Field) -> None:
        data: dict[str, Field] = {
            "state": state,
            "since": since,
            "pid": 0,
            "detail": "",
            "muted": False,
            "target": None,
        }
        data.update(fields)
        tmp = self.dir / ".state.tmp"
        _ = tmp.write_text(json.dumps(data))
        _ = tmp.replace(self.dir / "state.json")  # as voice-status: mv -f

    def record(self, since: int, **fields: Field) -> None:
        self.state("recording", since, target=TARGET, **fields)

    def event(self, kind: str, text: str) -> None:
        with (self.dir / "live.jsonl").open("a") as f:
            _ = f.write(json.dumps({"type": kind, "text": text}) + "\n")

    def truncate(self) -> None:
        _ = (self.dir / "live.jsonl").write_text("")


class Shown:
    """What the overlay shows, read from its widget tree."""

    def __init__(self, app: Overlay) -> None:
        self.app = app

    @property
    def window(self) -> Gtk.Window:
        return self.app.get_windows()[0]

    def widget(self, css_class: str) -> Gtk.Widget:
        stack: list[Gtk.Widget] = [self.window]
        while stack:
            w = stack.pop()
            if w.has_css_class(css_class):
                return w
            child = w.get_first_child()
            while child is not None:
                stack.append(child)
                child = child.get_next_sibling()
        raise LookupError(css_class)

    def label(self, css_class: str) -> str:
        w = self.widget(css_class)
        assert isinstance(w, Gtk.Label)
        return w.get_text() if w.get_visible() else ""

    @property
    def visible(self) -> bool:
        return self.window.get_visible()

    def bounds(self, css_class: str) -> tuple[float, float, float, float]:
        """left, top, right, bottom on the output"""
        ok, r = self.widget(css_class).compute_bounds(self.window)
        assert ok
        return (
            r.get_x(),
            r.get_y(),
            r.get_x() + r.get_width(),
            r.get_y() + r.get_height(),
        )

    def centre(self, css_class: str) -> tuple[float, float]:
        ok, r = self.widget(css_class).compute_bounds(self.window)
        assert ok
        return r.get_x() + r.get_width() / 2, r.get_y() + r.get_height() / 2


def pump(until: Callable[[], bool], timeout: float = WAIT_S) -> bool:
    deadline = time.monotonic() + timeout
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        if until():
            return True
        _ = context.iteration(may_block=False)
        time.sleep(0.005)
    return until()


def start(voice_dir: Path, position_file: Path) -> Overlay:
    app = Overlay(voice_dir, position_file)
    # an id of its own: a registered application stays on the bus until the
    # process ends, so the tests' overlays, and the desktop's own, never meet
    app.set_application_id(f"dev.dotfiles.voice_overlay_test.t{uuid.uuid4().hex}")
    assert app.register(None)
    return app


@pytest.fixture
def voice(tmp_path: Path) -> Voice:
    return Voice(tmp_path / "voice")


@pytest.fixture
def overlay(tmp_path: Path, voice: Voice) -> Iterator[Shown]:
    voice.state("idle")
    app = start(voice.dir, tmp_path / "place.json")
    yield Shown(app)
    for window in app.get_windows():
        window.destroy()


def _pointer_drag(x0: float, y0: float, dx: float, dy: float) -> None:
    """Press at (x0, y0), move by (dx, dy) in steps, release: a user's drag
    through a virtual pointer."""
    conn = Connection()
    try:
        names = {iface: name for name, iface, _v in conn.globals()}
        iface = "zwlr_virtual_pointer_manager_v1"
        manager = conn.bind(names[iface], iface, 1, lambda _o, _r: None)
        pointer = conn.new_id(lambda _o, _r: None)
        conn.send(manager, CREATE_POINTER, struct.pack("=II", 0, pointer))

        def send(opcode: int, args: bytes) -> None:
            conn.send(pointer, opcode, args)
            conn.send(pointer, FRAME)
            conn.roundtrip()
            time.sleep(0.01)

        def now() -> int:
            return int(time.monotonic() * 1000) & 0xFFFFFFFF

        def move(x: float, y: float) -> None:
            ex = round(min(max(x, 0), OUTPUT[0] - 1) / OUTPUT[0] * EXTENT)
            ey = round(min(max(y, 0), OUTPUT[1] - 1) / OUTPUT[1] * EXTENT)
            send(MOTION_ABSOLUTE, struct.pack("=IIIII", now(), ex, ey, EXTENT, EXTENT))

        # a press right after a new virtual pointer's first motion reached
        # no surface in 2 of 12 runs; one move and a pause before it, 0 of 20
        move(x0 + 1, y0)
        time.sleep(0.1)
        move(x0, y0)
        send(BUTTON, struct.pack("=III", now(), BTN_LEFT, PRESSED))
        for i in range(1, DRAG_STEPS + 1):
            move(x0 + dx * i / DRAG_STEPS, y0 + dy * i / DRAG_STEPS)
        send(BUTTON, struct.pack("=III", now(), BTN_LEFT, RELEASED))
        conn.send(pointer, DESTROY)
        conn.roundtrip()
    finally:
        conn.close()


def drag(start_at: tuple[float, float], by: tuple[float, float]) -> None:
    """A drag from another process, as a user's comes: the overlay takes
    part in it (the pointer's enter, press, motion) only with its main loop
    running, which it is here meanwhile."""
    args = [str(v) for v in (*start_at, *by)]
    child = subprocess.Popen([sys.executable, __file__, *args])
    assert pump(lambda: child.poll() is not None, timeout=5)
    assert child.returncode == 0
    _ = pump(lambda: False, timeout=0.3)


def test_hidden_while_idle_and_shown_with_timer_and_target_while_recording(
    voice: Voice, overlay: Shown
) -> None:
    assert not pump(lambda: overlay.visible, timeout=0.3)
    voice.record(int(time.time()) - 5)
    assert pump(lambda: overlay.visible)
    assert re.fullmatch(r"0:0[5-7]", overlay.label("status"))
    assert overlay.label("target") == "→ Ghostty"
    assert overlay.label("text") == "Listening…"


def test_partial_replaces_the_draft_and_final_stays(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    voice.event("partial", "обсуждаем")
    voice.event("partial", "обсуждаем Claude Code")
    assert pump(lambda: overlay.label("text") == "обсуждаем Claude Code")
    voice.event("final", "Обсуждаем Claude Code и tmux.")
    with (voice.dir / "live.jsonl").open("a") as f:
        _ = f.write("not json\n")
    voice.event("partial", "надо")
    assert pump(lambda: overlay.label("text") == "Обсуждаем Claude Code и tmux. надо")


def test_a_new_dictation_starts_with_no_text(voice: Voice, overlay: Shown) -> None:
    voice.record(int(time.time()))
    voice.event("final", "The first dictation.")
    assert pump(lambda: overlay.label("text") == "The first dictation.")
    voice.state("idle")
    assert pump(lambda: not overlay.visible)
    voice.truncate()
    voice.record(int(time.time()))
    assert pump(lambda: overlay.visible and overlay.label("text") == "Listening…")


def test_a_new_dictation_opens_at_its_own_width_after_a_long_one(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    assert pump(lambda: overlay.visible)
    _ = pump(lambda: False, timeout=0.2)
    listening = overlay.widget("pill").get_width()
    voice.event("final", " ".join(f"word{i}" for i in range(120)))
    assert pump(lambda: overlay.widget("pill").get_width() > listening)
    voice.state("idle")
    assert pump(lambda: not overlay.visible)
    voice.truncate()
    voice.record(int(time.time()))
    assert pump(lambda: overlay.visible and overlay.label("text") == "Listening…")
    assert pump(lambda: overlay.widget("pill").get_width() == listening)


def test_mute_shows_the_warning_and_the_timer_keeps_counting(
    voice: Voice, overlay: Shown
) -> None:
    started = int(time.time()) - 10
    voice.record(started)
    assert pump(lambda: overlay.label("status").startswith("0:1"))
    voice.record(int(time.time()), muted=True)  # voice moves since on a mute
    assert pump(lambda: overlay.label("status") == "Mic silent — muted?")
    voice.record(int(time.time()))
    assert pump(lambda: re.fullmatch(r"0:1\d", overlay.label("status")) is not None)


def test_finalizing_then_pasted_then_hidden(voice: Voice, overlay: Shown) -> None:
    voice.record(int(time.time()))
    assert pump(lambda: overlay.visible)
    voice.event("final", "hello there")
    voice.state("transcribing", int(time.time()), target=TARGET)
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    voice.state("idle")
    assert pump(lambda: overlay.label("status") == "Pasted")
    assert pump(lambda: not overlay.visible, timeout=1.0)


def test_no_speech_hides_without_pasted(voice: Voice, overlay: Shown) -> None:
    # voice goes idle without pasting when it heard no speech
    voice.record(int(time.time()))
    assert pump(lambda: overlay.visible)
    voice.state("transcribing", int(time.time()), target=TARGET)
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    statuses: list[str] = []
    voice.state("idle")
    assert pump(lambda: statuses.append(overlay.label("status")) or not overlay.visible)
    assert "Pasted" not in statuses


def test_a_draft_with_no_final_hides_without_pasted(
    voice: Voice, overlay: Shown
) -> None:
    # voice pastes only final text; an empty final never reaches live.jsonl
    voice.record(int(time.time()))
    voice.event("partial", "hmm")
    assert pump(lambda: overlay.label("text") == "hmm")
    voice.state("transcribing", int(time.time()), target=TARGET)
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    statuses: list[str] = []
    voice.state("idle")
    assert pump(lambda: statuses.append(overlay.label("status")) or not overlay.visible)
    assert "Pasted" not in statuses


def test_a_locked_target_shows_the_lock(voice: Voice, overlay: Shown) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    assert pump(lambda: overlay.visible)
    assert overlay.label("target") == f"{LOCK} → voice-claude"


def test_sent_shows_where_it_went(voice: Voice, overlay: Shown) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    voice.event("final", "check the build")
    assert pump(lambda: overlay.visible)
    voice.state("transcribing", int(time.time()), target=LOCKED)
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    shown = time.monotonic()
    voice.state("idle", delivered="sent", target=LOCKED)
    assert pump(lambda: overlay.label("status") == "Sent")
    assert overlay.label("target") == f"{LOCK} → voice-claude"
    assert pump(lambda: not overlay.visible, timeout=2.5)
    assert time.monotonic() - shown > 1.0  # long enough to read


def test_copied_shows_why(voice: Voice, overlay: Shown) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    voice.event("final", "check the build")
    assert pump(lambda: overlay.visible)
    voice.state("idle", delivered="copied", detail="voice-claude not reachable")
    assert pump(lambda: overlay.label("status") == "Copied")
    assert overlay.label("text") == "voice-claude not reachable"
    assert pump(lambda: not overlay.visible, timeout=2.5)


def test_a_notice_shows_briefly_while_idle(voice: Voice, overlay: Shown) -> None:
    now_ms = int(time.time() * 1000)
    voice.state("idle", notice={"text": "🔒 voice-claude", "at": now_ms})
    assert pump(lambda: overlay.visible)
    assert overlay.label("status") == "🔒 voice-claude"
    text_area = overlay.widget("text").get_parent()
    assert text_area is not None
    assert not text_area.get_visible()
    assert overlay.label("target") == ""
    voice.state("idle", notice={"text": "Unlocked", "at": now_ms + 1})
    assert pump(lambda: overlay.label("status") == "Unlocked")
    assert pump(lambda: not overlay.visible, timeout=2.5)


def test_an_old_notice_is_not_shown_at_start(tmp_path: Path, voice: Voice) -> None:
    old_ms = int(time.time() * 1000) - 60_000
    voice.state("idle", notice={"text": "Unlocked", "at": old_ms})
    app = start(voice.dir, tmp_path / "place.json")
    try:
        assert not pump(lambda: Shown(app).visible, timeout=0.5)
    finally:
        for window in app.get_windows():
            window.destroy()


def test_hides_when_the_dictation_process_dies(voice: Voice, overlay: Shown) -> None:
    dictation = subprocess.Popen(["sleep", "60"])
    voice.record(int(time.time()), pid=dictation.pid)
    assert pump(lambda: overlay.visible)
    dictation.kill()
    _ = dictation.wait()
    assert pump(lambda: not overlay.visible, timeout=2.5)
    voice.record(int(time.time()) + 1)  # the next Alt+V shows it again
    assert pump(lambda: overlay.visible)
    assert overlay.label("status") == "0:00"


def test_error_shows_its_detail_for_three_seconds(voice: Voice, overlay: Shown) -> None:
    voice.state("error", int(time.time()), detail="whisper server not reachable")
    assert pump(lambda: overlay.visible)
    assert overlay.label("status") == "Error"
    assert overlay.label("text") == "whisper server not reachable"
    assert overlay.label("target") == ""
    shown = time.monotonic()
    voice.state("idle")  # voice goes idle at once: the error stays its 3 s
    assert pump(lambda: not overlay.visible, timeout=4.0)
    assert time.monotonic() - shown > 2.5


def test_long_text_shows_its_last_three_lines(voice: Voice, overlay: Shown) -> None:
    voice.record(int(time.time()))
    words = [f"word{i}" for i in range(120)]
    voice.event("final", " ".join(words))
    assert pump(lambda: overlay.label("text").endswith("word119"))
    text = overlay.widget("text")
    assert isinstance(text, Gtk.Label)
    # the layout wraps the new text at the next allocation
    assert pump(lambda: text.get_layout().get_line_count() == 3)
    assert not overlay.label("text").startswith("word0 ")


def _swaymsg(*args: str) -> str:
    return subprocess.run(
        ["swaymsg", "-s", os.environ["SWAYSOCK"], *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _focused_title() -> str | None:
    """The focused window's title in sway's tree (headless Sway has no
    keyboard, so GTK's is_active stays false)."""
    stack: list[object] = [json.loads(_swaymsg("-t", "get_tree"))]
    while stack:
        node = stack.pop()
        if not is_object(node):
            continue
        if node.get("focused") is True:
            name = node.get("name")
            return name if isinstance(name, str) else None
        for key in ("nodes", "floating_nodes"):
            children = node.get(key)
            if is_array(children):
                stack.extend(children)
    return None


def test_keyboard_stays_with_the_focused_window(voice: Voice, overlay: Shown) -> None:
    focused = _focused_title()
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    assert (
        Gtk4LayerShell.get_keyboard_mode(overlay.window)
        == Gtk4LayerShell.KeyboardMode.NONE
    )
    _ = pump(lambda: False, timeout=0.3)
    assert _focused_title() == focused


def test_stays_on_screen_across_a_workspace_switch(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    swaymsg = ["swaymsg", "-s", os.environ["SWAYSOCK"]]
    _ = subprocess.run([*swaymsg, "workspace", "9"], check=True, capture_output=True)
    try:
        _ = pump(lambda: False, timeout=0.3)
        assert overlay.window.get_mapped()
    finally:
        _ = subprocess.run(
            [*swaymsg, "workspace", "1"], check=True, capture_output=True
        )


def test_drag_by_the_badge_follows_the_pointer_and_the_place_is_kept(
    tmp_path: Path, voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    _ = pump(lambda: False, timeout=0.3)  # the input region follows a paint
    x, y = overlay.centre("badge")
    drag((x, y), (-300, -200))
    assert overlay.centre("badge") == (x - 300, y - 200)

    again = start(voice.dir, tmp_path / "place.json")
    try:
        shown = Shown(again)
        assert pump(shown.window.get_mapped)
        _ = pump(lambda: False, timeout=0.2)
        assert shown.centre("badge") == (x - 300, y - 200)
    finally:
        for window in again.get_windows():
            window.destroy()


def test_a_drag_past_the_right_edge_keeps_the_pill_on_the_output(
    tmp_path: Path, voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    _ = pump(lambda: False, timeout=0.3)  # the input region follows a paint
    drag(overlay.centre("badge"), (OUTPUT[0], 0))
    assert overlay.bounds("pill")[2] <= OUTPUT[0]

    # its saved place, and a longer text in the next dictation, keep it on too
    again = start(voice.dir, tmp_path / "place.json")
    try:
        shown = Shown(again)
        assert pump(shown.window.get_mapped)
        voice.event("final", " ".join(f"word{i}" for i in range(60)))
        assert pump(lambda: shown.label("text").endswith("word59"))
        _ = pump(lambda: False, timeout=0.2)
        assert shown.bounds("pill")[2] <= OUTPUT[0]
    finally:
        for window in again.get_windows():
            window.destroy()


def test_a_press_on_the_text_passes_through(voice: Voice, overlay: Shown) -> None:
    voice.record(int(time.time()))
    voice.event("final", "Some dictated text to press on.")
    assert pump(lambda: overlay.label("text").startswith("Some"))
    _ = pump(lambda: False, timeout=0.3)
    before = overlay.centre("pill")
    drag(overlay.centre("text"), (-200, -150))
    assert overlay.centre("pill") == before


if __name__ == "__main__":
    x, y, dx, dy = (float(v) for v in sys.argv[1:5])
    _pointer_drag(x, y, dx, dy)
