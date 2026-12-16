"""voice-overlay on conftest's headless Sway, driven as the voice tool
drives it: through state.json and live.jsonl in its voice folder, and by
the pointer for its drag.

  uv run pytest -c pytest.toml tests/integration/voice_overlay_test.py
"""

import json
import os
import re
import select
import struct
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import pytest
from gi.repository import Gdk, GLib, Gtk4LayerShell

from gtk_widgets.lib.parse import is_array, is_object
from gtk_widgets.lib.ui.widget_base import Gtk
from gtk_widgets.lib.wayland import Connection
from gtk_widgets.widgets.voice_overlay.main import Overlay

WAIT_S = 3.0
OUTPUT = (1280, 720)  # conftest's headless output, scale 1
EXTENT = 100_000
BTN_LEFT = 0x110
DRAG_STEPS = 20
NUDGE_S = 0.05  # between the fake pointer's nudges until a window saw it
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
UNLOCKED = "\U000f033f"  # main.GLYPH_UNLOCKED
INFO = "\U000f02fd"  # main.GLYPH_INFO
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

    def event(self, kind: str, text: str, chunk: int | None = None) -> None:
        line: dict[str, str | int] = {"type": kind, "text": text}
        if chunk is not None:
            line["chunk"] = chunk
        with (self.dir / "live.jsonl").open("a") as f:
            _ = f.write(json.dumps(line) + "\n")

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
        return w.get_text() if w.is_visible() else ""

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


def fake_lock(log: Path) -> list[str]:
    """A voice-lock that only notes each action it is run with."""
    return ["sh", "-c", f'printf "%s\\n" "$0" >> {log}']


def start(
    voice_dir: Path, position_file: Path, lock_log: Path | None = None
) -> Overlay:
    log = lock_log or position_file.with_name("locks.log")
    app = Overlay(voice_dir, position_file, fake_lock(log))
    # an id of its own: a registered application stays on the bus until the
    # process ends, so the tests' overlays, and the desktop's own, never meet
    app.set_application_id(f"dev.dotfiles.voice_overlay_test.t{uuid.uuid4().hex}")
    assert app.register(None)
    return app


def close(app: Overlay) -> None:
    """Its windows gone from the compositor before the next test: a surface
    left there takes the next test's clicks at the same place. Its watch and
    timers go first: one firing later (a 1.5 s hide after Sent, which shows
    the lock chip again) would put the destroyed window back on top of the
    next test's overlay. The desktop's overlay never destroys its window."""
    app.stop()
    for window in app.get_windows():
        window.destroy()
    display = Gdk.Display.get_default()
    assert display is not None
    display.sync()


@pytest.fixture
def voice(tmp_path: Path) -> Voice:
    return Voice(tmp_path / "voice")


@pytest.fixture
def below() -> Iterator[Below]:
    app = Below()
    try:
        assert pump(app.ready)
        assert pump(lambda: _focused_title() == "below")
        yield app
    finally:
        app.close()


@pytest.fixture
def locks(tmp_path: Path) -> Path:
    """The actions the overlay ran voice-lock with, one a line."""
    return tmp_path / "locks.log"


def ran(log: Path) -> list[str]:
    return log.read_text().splitlines() if log.exists() else []


@pytest.fixture
def overlay(tmp_path: Path, voice: Voice, locks: Path) -> Iterator[Shown]:
    voice.state("idle")
    app = start(voice.dir, tmp_path / "place.json", locks)
    yield Shown(app)
    close(app)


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

        # Sway drops a new virtual pointer's first motion now and then, before
        # it has attached the device: nudge it until the window under it tells
        # the test it saw the pointer, and the test says go.
        while True:
            move(x0 + 1, y0)
            move(x0, y0)
            ready, _, _ = select.select([sys.stdin], [], [], NUDGE_S)
            if ready:
                _ = sys.stdin.readline()
                break
        send(BUTTON, struct.pack("=III", now(), BTN_LEFT, PRESSED))
        for i in range(1, DRAG_STEPS + 1):
            move(x0 + dx * i / DRAG_STEPS, y0 + dy * i / DRAG_STEPS)
        send(BUTTON, struct.pack("=III", now(), BTN_LEFT, RELEASED))
        conn.send(pointer, DESTROY)
        conn.roundtrip()
    finally:
        conn.close()


class Hover:
    """The pointer's motion over one of this process's windows."""

    def __init__(self, window: Gtk.Window) -> None:
        self._window = window
        self._moved: list[bool] = []
        self._motion = Gtk.EventControllerMotion()
        _ = self._motion.connect("motion", lambda *_: self._moved.append(True))
        window.add_controller(self._motion)

    def seen(self) -> bool:
        return bool(self._moved)

    def close(self) -> None:
        self._window.remove_controller(self._motion)


class Below:
    """An app window under the overlay, in a process of its own as the
    user's apps are: one this process opens beside the overlay never
    reaches the compositor. It tells the pointer's motion and presses."""

    def __init__(self) -> None:
        self._proc = subprocess.Popen(
            [sys.executable, __file__, "--below"], stdout=subprocess.PIPE
        )
        assert self._proc.stdout is not None
        self._out = self._proc.stdout.fileno()
        os.set_blocking(self._out, False)
        self._lines: list[str] = []

    def _read(self) -> list[str]:
        try:
            chunk = os.read(self._out, 65536)
        except BlockingIOError:
            chunk = b""
        self._lines += chunk.decode().split()
        return self._lines

    def ready(self) -> bool:
        return "ready" in self._read()

    def mark(self) -> None:
        """Motion and presses before this don't count."""
        self._lines = [line for line in self._read() if line == "ready"]

    def seen(self) -> bool:
        return "motion" in self._read()

    def presses(self) -> int:
        return self._read().count("pressed")

    def close(self) -> None:
        self._proc.terminate()
        _ = self._proc.wait()
        if self._proc.stdout is not None:
            self._proc.stdout.close()


def _below_window() -> None:
    """Below's process: a tiled window that prints what reaches it."""

    def say(word: str) -> None:
        print(word, flush=True)

    window = Gtk.Window(title="below")
    motion = Gtk.EventControllerMotion()
    _ = motion.connect("motion", lambda *_: say("motion"))
    window.add_controller(motion)
    click = Gtk.GestureClick()
    _ = click.connect("pressed", lambda *_: say("pressed"))
    window.add_controller(click)
    _ = window.connect("map", lambda *_: say("ready"))
    window.present()
    GLib.MainLoop().run()  # until the test terminates it


def drag(
    over: Gtk.Window | Below, start_at: tuple[float, float], by: tuple[float, float]
) -> None:
    """A drag from another process, as a user's comes: the overlay takes
    part in it (the pointer's enter, press, motion) only with its main loop
    running, which it is here meanwhile. The press waits until the window
    under start_at has seen the pointer there."""
    hover: Hover | None = None
    seen: Callable[[], bool]
    if isinstance(over, Below):
        over.mark()
        seen = over.seen
    else:
        hover = Hover(over)
        seen = hover.seen
    args = [str(v) for v in (*start_at, *by)]
    child = subprocess.Popen(
        [sys.executable, __file__, *args], stdin=subprocess.PIPE, text=True
    )
    try:
        assert pump(seen, timeout=5)
        assert child.stdin is not None
        _ = child.stdin.write("go\n")
        child.stdin.flush()
        assert pump(lambda: child.poll() is not None, timeout=5)
        assert child.returncode == 0
    finally:
        if child.poll() is None:
            child.kill()
            _ = child.wait()
        if child.stdin is not None:
            child.stdin.close()
        if hover is not None:
            hover.close()
    _ = pump(lambda: False, timeout=0.3)


def test_hidden_while_idle_and_shown_with_timer_and_target_while_recording(
    voice: Voice, overlay: Shown
) -> None:
    assert not pump(lambda: overlay.visible, timeout=0.3)
    voice.record(int(time.time()) - 5)
    assert pump(lambda: overlay.visible)
    assert re.fullmatch(r"0:0[5-7]", overlay.label("status"))
    assert overlay.label("lock") == UNLOCKED
    assert overlay.label("target") == "Ghostty"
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


def test_the_pill_and_its_lock_never_move(voice: Voice, overlay: Shown) -> None:
    """Whatever it shows, the pill keeps its left edge and width, and the lock
    its place, so a click finds it and the eye doesn't jump."""

    def place() -> tuple[float, float, float, float]:
        """the pill's left edge and width; the lock's centre, from the bottom"""
        left, _, right, bottom = overlay.bounds("pill")
        lock_x, lock_y = overlay.centre("lock")
        return left, right - left, lock_x, bottom - lock_y

    voice.record(int(time.time()))
    assert pump(lambda: overlay.visible)
    _ = pump(lambda: False, timeout=0.2)
    first = place()
    steps = [
        lambda: voice.event("partial", "a short draft"),
        lambda: voice.event("final", " ".join(f"word{i}" for i in range(80))),
        lambda: voice.record(int(time.time()), muted=True),
        lambda: voice.state(
            "recording",
            int(time.time()),
            target={"kind": "window", "label": "a-much-longer-window-name", "id": "9"},
        ),
        lambda: voice.state("transcribing", int(time.time()), target=TARGET),
    ]
    for step in steps:
        step()
        _ = pump(lambda: False, timeout=0.3)
        assert place() == first
    voice.state("idle", target=LOCKED)  # the lock chip between dictations
    assert pump(lambda: overlay.label("target") == "voice-claude")
    _ = pump(lambda: False, timeout=0.6)
    chip = place()
    assert (chip[0], chip[2], chip[3]) == (first[0], first[2], first[3])


def test_mute_shows_the_warning_and_the_timer_keeps_counting(
    voice: Voice, overlay: Shown
) -> None:
    started = int(time.time()) - 10
    voice.record(started)
    assert pump(lambda: overlay.label("status").startswith("0:1"))
    voice.record(int(time.time()), muted=True)  # voice moves since on a mute
    assert pump(lambda: "Mic silent — muted?" in overlay.label("text"))
    assert re.fullmatch(r"0:1\d", overlay.label("status"))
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
    # voice pastes only final text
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
    assert overlay.label("lock") == LOCK
    assert overlay.label("target") == "voice-claude"


def test_sent_shows_where_it_went(voice: Voice, overlay: Shown) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    voice.event("final", "check the build")
    assert pump(lambda: overlay.visible)
    voice.state("transcribing", int(time.time()), target=LOCKED)
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    voice.state("idle", delivered="sent", target=LOCKED)
    assert pump(lambda: overlay.label("status") == "Sent")
    assert overlay.label("lock") == LOCK
    assert overlay.label("target") == "voice-claude"
    # long enough to read; then the lock chip (its own test)
    assert not pump(lambda: overlay.label("status") != "Sent", timeout=1.0)


def test_copied_shows_why(voice: Voice, overlay: Shown) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    voice.event("final", "check the build")
    assert pump(lambda: overlay.visible)
    voice.state("idle", delivered="copied", detail="voice-claude not reachable")
    assert pump(lambda: overlay.label("status") == "Copied")
    assert overlay.label("text") == "voice-claude not reachable"
    assert pump(lambda: not overlay.visible, timeout=2.5)


def test_a_lock_toggle_shows_only_the_lock(voice: Voice, overlay: Shown) -> None:
    now_ms = int(time.time() * 1000)
    voice.state("idle", target=LOCKED, notice={"text": "Locked", "at": now_ms})
    assert pump(lambda: overlay.visible)
    assert overlay.label("lock") == LOCK
    assert overlay.label("target") == LOCKED["label"]
    assert overlay.label("text") == ""  # the closed lock says it
    assert overlay.label("status") == ""
    _ = pump(lambda: False, timeout=0.3)
    locked_chip = overlay.bounds("pill")
    voice.state("idle", notice={"text": "Unlocked", "at": now_ms + 1})
    assert pump(lambda: overlay.label("lock") == UNLOCKED)
    assert overlay.label("text") == ""  # the open lock says it
    assert overlay.label("status") == ""
    # the same chip, only its lock open: what was just unlocked, same size
    assert overlay.label("target") == LOCKED["label"]
    _ = pump(lambda: False, timeout=0.3)
    assert overlay.bounds("pill") == locked_chip
    assert pump(lambda: not overlay.visible, timeout=2.5)


def test_a_refused_lock_says_why_briefly(voice: Voice, overlay: Shown) -> None:
    now_ms = int(time.time() * 1000)
    why = "Can't lock: Chrome isn't integrated"
    voice.state("idle", notice={"text": why, "at": now_ms})
    assert pump(lambda: overlay.visible)
    assert overlay.label("text") == why
    assert overlay.label("status") == ""  # said once, in the text
    assert pump(lambda: not overlay.visible, timeout=2.5)


def test_an_old_notice_is_not_shown_at_start(tmp_path: Path, voice: Voice) -> None:
    old_ms = int(time.time() * 1000) - 60_000
    voice.state("idle", notice={"text": "Unlocked", "at": old_ms})
    app = start(voice.dir, tmp_path / "place.json")
    try:
        assert not pump(lambda: Shown(app).visible, timeout=0.5)
    finally:
        close(app)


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


def _lines(overlay: Shown) -> int:
    text = overlay.widget("text")
    assert isinstance(text, Gtk.Label)
    return text.get_layout().get_line_count()


def _toggle(overlay: Shown) -> None:
    """A click on the badge's expand icon."""
    drag(overlay.window, overlay.centre("expand"), (0, 0))


def test_compact_and_expand_one_line_while_talking_and_muted(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    assert pump(lambda: overlay.label("text") == "Listening…")
    _ = pump(lambda: False, timeout=0.2)
    height = overlay.bounds("pill")[3] - overlay.bounds("pill")[1]
    words = [f"word{i}" for i in range(120)]
    steps = [
        lambda: voice.event("partial", " ".join(words[:10])),
        lambda: voice.event("partial", " ".join(words[:60])),
        lambda: voice.event("final", " ".join(words)),
        lambda: voice.record(int(time.time()), muted=True),
        lambda: voice.record(int(time.time())),
    ]
    for step in steps:
        step()
        _ = pump(lambda: False, timeout=0.3)
        pill = overlay.bounds("pill")
        assert pill[3] - pill[1] == height
        assert _lines(overlay) == 1
    assert overlay.label("text").endswith("word119")
    voice.record(int(time.time()), muted=True)
    # the warning takes the one line in place of the text
    assert pump(lambda: overlay.label("text") == "Mic silent — muted?")


def test_compact_and_expand_the_icon_shows_the_full_text_and_back(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    words = [f"word{i}" for i in range(120)]
    voice.event("final", " ".join(words))
    assert pump(lambda: overlay.label("text").endswith("word119"))
    _ = pump(lambda: False, timeout=0.3)  # the input region follows a paint
    badge = overlay.bounds("badge")
    _toggle(overlay)
    assert pump(lambda: overlay.label("text") == " ".join(words))
    assert pump(lambda: _lines(overlay) > 1)
    # it grows upwards; the badge stays where it was, at its width
    assert overlay.bounds("badge") == badge
    _toggle(overlay)
    assert pump(lambda: _lines(overlay) == 1)
    assert overlay.bounds("badge") == badge


def test_compact_and_expand_a_new_dictation_starts_compact(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    voice.event("final", " ".join(f"word{i}" for i in range(120)))
    assert pump(lambda: overlay.label("text").endswith("word119"))
    _ = pump(lambda: False, timeout=0.3)
    _toggle(overlay)
    assert pump(lambda: _lines(overlay) > 1)
    voice.state("idle", delivered="pasted", target=TARGET)
    assert pump(lambda: not overlay.visible)
    voice.truncate()
    voice.record(int(time.time()))
    voice.event("final", " ".join(f"next{i}" for i in range(120)))
    assert pump(lambda: overlay.label("text").endswith("next119"))
    assert pump(lambda: _lines(overlay) == 1)


def test_compact_and_expand_a_press_on_the_full_text_passes_through(
    voice: Voice, overlay: Shown, below: Below
) -> None:
    voice.record(int(time.time()))
    voice.event("final", " ".join(f"word{i}" for i in range(120)))
    assert pump(lambda: overlay.label("text").endswith("word119"))
    _ = pump(lambda: False, timeout=0.3)
    _toggle(overlay)
    assert pump(lambda: _lines(overlay) > 1)
    _ = pump(lambda: False, timeout=0.3)
    drag(below, overlay.centre("text"), (0, 0))
    assert pump(lambda: below.presses() == 1)
    assert _lines(overlay) > 1  # the press toggled nothing


def test_chunk_a_new_chunk_keeps_the_last_ones_lines_until_its_final(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    first = " ".join(f"word{i}" for i in range(60))
    voice.event("partial", first, chunk=0)
    assert pump(lambda: overlay.label("text").endswith("word59"))
    _ = pump(lambda: False, timeout=0.3)  # the input region follows a paint
    _toggle(overlay)
    assert pump(lambda: _lines(overlay) > 1)
    lines = _lines(overlay)
    # voice cut chunk 0 and streams chunk 1 before chunk 0's final is back
    voice.event("partial", "next", chunk=1)
    assert pump(lambda: overlay.label("text").endswith("next"))
    assert overlay.label("text") == f"{first} next"
    assert _lines(overlay) >= lines  # " next" may wrap to a line of its own
    final = " ".join(f"Word{i}" for i in range(60)) + "."
    voice.event("final", final, chunk=0)
    assert pump(lambda: overlay.label("text") == f"{final} next")
    assert _lines(overlay) >= lines  # " next" may wrap to a line of its own


def test_chunk_an_empty_final_alone_hides_without_pasted(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    voice.event("final", "", chunk=0)
    voice.state("transcribing", int(time.time()), target=TARGET)
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    statuses: list[str] = []
    voice.state("idle")
    assert pump(lambda: statuses.append(overlay.label("status")) or not overlay.visible)
    assert "Pasted" not in statuses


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


def test_keyboard_stays_with_the_focused_window(
    voice: Voice, overlay: Shown, below: Below
) -> None:
    del below  # focused, under the overlay
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    assert (
        Gtk4LayerShell.get_keyboard_mode(overlay.window)
        == Gtk4LayerShell.KeyboardMode.NONE
    )
    _ = pump(lambda: False, timeout=0.3)
    assert _focused_title() == "below"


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
    drag(overlay.window, (x, y), (-300, -200))
    assert overlay.centre("badge") == (x - 300, y - 200)

    again = start(voice.dir, tmp_path / "place.json")
    try:
        shown = Shown(again)
        assert pump(shown.window.get_mapped)
        _ = pump(lambda: False, timeout=0.2)
        assert shown.centre("badge") == (x - 300, y - 200)
    finally:
        close(again)


def test_a_drag_past_the_right_edge_keeps_the_pill_on_the_output(
    tmp_path: Path, voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    _ = pump(lambda: False, timeout=0.3)  # the input region follows a paint
    drag(overlay.window, overlay.centre("badge"), (OUTPUT[0], 0))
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
        close(again)


def test_a_saved_place_past_the_edge_starts_on_the_output(
    tmp_path: Path, voice: Voice
) -> None:
    # a place saved for a wider output, or for a narrower pill
    _ = (tmp_path / "place.json").write_text(json.dumps({"left": 1200, "bottom": 24}))
    voice.record(int(time.time()))
    app = start(voice.dir, tmp_path / "place.json")
    try:
        shown = Shown(app)
        assert pump(shown.window.get_mapped)
        _ = pump(lambda: False, timeout=0.3)
        assert shown.bounds("pill")[2] <= OUTPUT[0]
        assert shown.window.get_width() == OUTPUT[0]
    finally:
        close(app)


def test_a_saved_place_right_of_centre_stays_put_while_it_updates(
    tmp_path: Path, voice: Voice
) -> None:
    # right of centre and high up: a place inside the output, nowhere near
    # its edges, kept through every update
    left, bottom = 400, 400
    _ = (tmp_path / "place.json").write_text(
        json.dumps({"left": left, "bottom": bottom})
    )
    voice.record(int(time.time()))
    app = start(voice.dir, tmp_path / "place.json")
    try:
        shown = Shown(app)
        assert pump(shown.window.get_mapped)
        places: list[tuple[float, float]] = []
        for text in ("So.", "So... like I am", "So... like I am recording it"):
            voice.event("partial", text)
            assert pump(lambda text=text: shown.label("text").endswith(text[-6:]))
            _ = pump(lambda: False, timeout=0.2)
            pill = shown.bounds("pill")
            places.append((pill[0], OUTPUT[1] - pill[3]))
        assert places == [(left, bottom)] * 3
    finally:
        close(app)


def test_a_click_on_the_target_locks_it(
    tmp_path: Path, voice: Voice, overlay: Shown, locks: Path
) -> None:
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    _ = pump(lambda: False, timeout=0.3)  # the input region follows a paint
    badge = overlay.centre("badge")
    drag(overlay.window, overlay.centre("target"), (0, 0))
    assert pump(lambda: ran(locks) == ["lock-shown"])
    assert overlay.centre("badge") == badge  # a click moves nothing
    assert not (tmp_path / "place.json").exists()


def test_a_click_on_a_locked_target_unlocks_it(
    voice: Voice, overlay: Shown, locks: Path
) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    assert pump(overlay.window.get_mapped)
    _ = pump(lambda: False, timeout=0.3)
    drag(overlay.window, overlay.centre("target"), (0, 0))
    assert pump(lambda: ran(locks) == ["unlock"])


def test_a_click_on_the_timer_does_not_lock(
    voice: Voice, overlay: Shown, locks: Path
) -> None:
    voice.record(int(time.time()))
    assert pump(overlay.window.get_mapped)
    _ = pump(lambda: False, timeout=0.3)
    drag(overlay.window, overlay.centre("status"), (0, 0))
    assert not pump(lambda: ran(locks) != [], timeout=0.5)


def test_the_lock_chip_stays_while_idle_and_a_click_unlocks(
    voice: Voice, overlay: Shown, locks: Path
) -> None:
    voice.state("idle", target=LOCKED)
    assert pump(lambda: overlay.visible)
    assert overlay.label("lock") == LOCK
    assert overlay.label("target") == "voice-claude"
    text_area = overlay.widget("text").get_parent()
    assert text_area is not None
    assert not text_area.get_visible()
    assert pump(lambda: not overlay.visible, timeout=2.0) is False  # it stays
    drag(overlay.window, overlay.centre("badge"), (0, 0))
    assert pump(lambda: ran(locks) == ["unlock"])
    voice.state("idle")  # voice-lock unlocked it
    assert pump(lambda: not overlay.visible)


def test_after_a_sent_dictation_the_lock_chip_comes_back(
    voice: Voice, overlay: Shown
) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    voice.event("final", "check the build")
    assert pump(lambda: overlay.visible)
    voice.state("idle", delivered="sent", target=LOCKED)
    assert pump(lambda: overlay.label("status") == "Sent")
    text_area = overlay.widget("text").get_parent()
    assert text_area is not None
    assert pump(lambda: not text_area.get_visible(), timeout=2.5)  # the chip
    assert overlay.visible
    assert overlay.label("target") == "voice-claude"


def test_a_refused_lock_while_recording_says_why(voice: Voice, overlay: Shown) -> None:
    voice.record(int(time.time()))
    assert pump(lambda: overlay.label("text") == "Listening…")
    why = "Can't lock: Ghostty isn't integrated"
    voice.record(int(time.time()), notice={"text": why, "at": int(time.time() * 1000)})
    assert pump(lambda: why in overlay.label("text"))


def test_a_refused_lock_reason_goes_after_its_time_while_quiet(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    voice.event("final", "hello world")
    assert pump(lambda: overlay.label("text") == "hello world")
    why = "Can't lock: Ghostty isn't integrated"
    voice.record(int(time.time()), notice={"text": why, "at": int(time.time() * 1000)})
    assert pump(lambda: why in overlay.label("text"))
    # nothing more is said or written: it goes by itself
    assert pump(lambda: overlay.label("text") == "hello world", timeout=3.0)


def test_a_refused_lock_reason_stays_with_its_dictation(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()))
    voice.event("final", "first")
    assert pump(lambda: overlay.label("text") == "first")
    why = "Can't lock: Ghostty isn't integrated"
    voice.record(int(time.time()), notice={"text": why, "at": int(time.time() * 1000)})
    assert pump(lambda: why in overlay.label("text"))
    voice.state("idle", delivered="pasted", target=TARGET)
    assert pump(lambda: overlay.label("status") == "Pasted")
    assert overlay.label("text") == "first"
    voice.truncate()
    voice.record(int(time.time()))
    assert pump(lambda: overlay.label("text") == "Listening…")


def test_a_refused_lock_shows_no_microphone(voice: Voice, overlay: Shown) -> None:
    voice.state(
        "idle",
        notice={
            "text": "Can't lock: Telegram isn't integrated",
            "at": int(time.time() * 1000),
        },
    )
    assert pump(lambda: "Can't lock" in overlay.label("text"))
    assert overlay.label("icon") == INFO


def test_a_notice_seen_while_recording_does_not_come_back_after_sent(
    voice: Voice, overlay: Shown
) -> None:
    notice: Mapping[str, str | int | bool] = {
        "text": "Can't lock: Foo isn't integrated",
        "at": int(time.time() * 1000),
    }
    voice.state("recording", int(time.time()), target=LOCKED)
    voice.event("final", "hello")
    assert pump(lambda: overlay.label("text") == "hello")
    voice.state("recording", int(time.time()), target=LOCKED, notice=notice)
    _ = pump(lambda: False, timeout=0.3)
    voice.state("idle", delivered="sent", target=LOCKED, notice=notice)
    assert pump(lambda: overlay.label("status") == "Sent")
    text_area = overlay.widget("text").get_parent()
    assert text_area is not None
    assert pump(lambda: not text_area.get_visible(), timeout=2.5)  # the chip
    assert not pump(text_area.get_visible, timeout=1.0)


def test_a_click_during_an_error_does_not_lock(
    voice: Voice, overlay: Shown, locks: Path
) -> None:
    voice.state("error", int(time.time()), detail="failed", target=LOCKED)
    assert pump(lambda: overlay.label("status") == "Error")
    _ = pump(lambda: False, timeout=0.3)
    drag(overlay.window, overlay.centre("target"), (0, 0))
    assert not pump(lambda: ran(locks) != [], timeout=0.5)


def test_a_click_anywhere_on_a_new_lock_chip_unlocks(
    voice: Voice, overlay: Shown, locks: Path
) -> None:
    now_ms = int(time.time() * 1000)
    voice.state("idle", target=LOCKED, notice={"text": "Locked", "at": now_ms})
    assert pump(lambda: overlay.label("lock") == LOCK)
    _ = pump(lambda: False, timeout=0.3)
    lock, target = overlay.bounds("lock"), overlay.bounds("target")
    gap = ((lock[2] + target[0]) / 2, (lock[1] + lock[3]) / 2)
    drag(overlay.window, gap, (0, 0))
    assert pump(lambda: ran(locks) == ["unlock"])


def test_a_click_on_the_lock_chip_padding_unlocks(
    voice: Voice, overlay: Shown, below: Below, locks: Path
) -> None:
    voice.state("idle", target=LOCKED)
    assert pump(lambda: overlay.label("lock") == LOCK)
    _ = pump(lambda: False, timeout=0.3)  # the input region follows a paint
    left, top, _, bottom = overlay.bounds("pill")
    badge_left = overlay.bounds("badge")[0]
    # inside the chip's border, left of its lock: the pill's padding
    padding = ((left + badge_left) / 2, (top + bottom) / 2)
    drag(overlay.window, padding, (0, 0))
    assert pump(lambda: ran(locks) == ["unlock"])
    assert below.presses() == 0


def test_a_refused_lock_while_muted_says_why_then_the_warning_again(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()), muted=True)
    assert pump(lambda: "Mic silent — muted?" in overlay.label("text"))
    why = "Can't lock: Ghostty isn't integrated"
    now_ms = int(time.time() * 1000)
    voice.record(int(time.time()), muted=True, notice={"text": why, "at": now_ms})
    assert pump(lambda: why in overlay.label("text"))
    # nothing more is written: the reason goes, the warning comes back
    assert pump(lambda: overlay.label("text") == "Mic silent — muted?", timeout=3.0)


def test_a_refused_lock_expires_while_finalizing(voice: Voice, overlay: Shown) -> None:
    voice.record(int(time.time()))
    voice.event("final", "hello world")
    assert pump(lambda: overlay.label("text") == "hello world")
    why = "Can't lock: Ghostty isn't integrated"
    now_ms = int(time.time() * 1000)
    voice.state(
        "transcribing",
        int(time.time()),
        target=TARGET,
        notice={"text": why, "at": now_ms},
    )
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    assert pump(lambda: why in overlay.label("text"))
    # nothing more is said or written: it goes by itself
    assert pump(lambda: overlay.label("text") == "hello world", timeout=3.0)


def test_a_second_error_gets_its_own_three_seconds(
    voice: Voice, overlay: Shown
) -> None:
    voice.state("error", int(time.time()), detail="first error")
    assert pump(lambda: overlay.label("text") == "first error")
    _ = pump(lambda: False, timeout=2.2)
    voice.state("error", int(time.time()) + 2, detail="second error")
    assert pump(lambda: overlay.label("text") == "second error")
    assert not pump(lambda: not overlay.visible, timeout=2.0)


def test_a_refused_lock_keeps_the_badge_width(voice: Voice, overlay: Shown) -> None:
    voice.record(int(time.time()))
    assert pump(lambda: overlay.visible)
    _ = pump(lambda: False, timeout=0.3)
    badge = overlay.bounds("badge")
    voice.state("idle")
    assert pump(lambda: not overlay.visible)
    voice.state(
        "idle",
        notice={
            "text": "Can't lock: Telegram isn't integrated",
            "at": int(time.time() * 1000),
        },
    )
    assert pump(lambda: "Can't lock" in overlay.label("text"))
    _ = pump(lambda: False, timeout=0.3)
    assert overlay.bounds("badge") == badge


def test_sent_with_no_text_seen_does_not_say_listening(
    voice: Voice, overlay: Shown
) -> None:
    voice.state("recording", int(time.time()), target=LOCKED)
    assert pump(lambda: overlay.label("text") == "Listening…")
    voice.state("idle", delivered="sent", target=LOCKED)
    assert pump(lambda: overlay.label("status") == "Sent")
    assert overlay.label("text") == ""


def test_a_dictation_right_after_finalizing_starts_its_own_timer(
    voice: Voice, overlay: Shown
) -> None:
    voice.record(int(time.time()) - 45)
    voice.event("final", "first")
    assert pump(lambda: overlay.label("status") == "0:45")
    voice.state("transcribing", int(time.time()) - 45, target=TARGET)
    assert pump(lambda: overlay.label("status") == "Finalizing…")
    voice.truncate()
    voice.record(int(time.time()))
    assert pump(lambda: overlay.label("status") in ("0:00", "0:01"))
    assert overlay.label("text") == "Listening…"


def test_a_press_on_the_text_passes_through(
    voice: Voice, overlay: Shown, below: Below
) -> None:
    voice.record(int(time.time()))
    voice.event("final", "Some dictated text to press on.")
    assert pump(lambda: overlay.label("text").startswith("Some"))
    _ = pump(lambda: False, timeout=0.3)
    before = overlay.centre("pill")
    drag(below, overlay.centre("text"), (-200, -150))
    assert pump(lambda: below.presses() == 1)
    assert overlay.centre("pill") == before


if __name__ == "__main__":
    if sys.argv[1:] == ["--below"]:
        _below_window()
    else:
        x, y, dx, dy = (float(v) for v in sys.argv[1:5])
        _pointer_drag(x, y, dx, dy)
