"""Integration tests for the Voice control popup on headless Sway."""

import json
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path

import pytest
from gi.repository import Gdk, GLib, Gtk

from gtk_widgets.widgets.voice.main import VoiceCommands, VoicePopup

pytestmark = pytest.mark.filterwarnings(
    "ignore:GLib.unix_signal_add is deprecated:gi.PyGIDeprecationWarning"
)

_FAKE_CLI = """import json, sys
from pathlib import Path

state_file = Path(sys.argv[1])
log_file = Path(sys.argv[2])
tool = sys.argv[3]
args = sys.argv[4:]

state = json.loads(state_file.read_text())
if tool == "status":
    print(json.dumps(state))
    sys.exit(0)

with log_file.open("a") as f:
    f.write(json.dumps([tool, *args]) + "\\n")

if tool == "agents" and args == ["audio", "on"]:
    state["audio_mode"] = True
elif tool == "agents" and args == ["audio", "off"]:
    state["audio_mode"] = False
elif tool == "agents" and args == ["lock-last"]:
    la = state.get("last_agent")
    if la:
        state["dictation"]["target"] = {
            "kind": "tmux",
            "label": la["window"],
            "locked": True,
        }
elif tool == "tts" and args == ["mute"]:
    state["tts"]["muted"] = True
elif tool == "tts" and args == ["unmute"]:
    state["tts"]["muted"] = False
elif tool == "tts" and args == ["stop"]:
    state["tts"]["speaking"] = False

state_file.write_text(json.dumps(state))
"""


def _pump(until: Callable[[], bool], timeout: float = 3.0) -> None:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not until():
        if time.monotonic() > deadline:
            msg = "timed out waiting for GTK state"
            raise AssertionError(msg)
        _ = ctx.iteration(may_block=False)
        time.sleep(0.01)


def _walk(root: Gtk.Widget) -> list[Gtk.Widget]:
    out: list[Gtk.Widget] = [root]
    child = root.get_first_child()
    while child is not None:
        out.extend(_walk(child))
        child = child.get_next_sibling()
    return out


def _find[W: Gtk.Widget](root: Gtk.Widget, cls: type[W], css_class: str) -> W:
    for widget in _walk(root):
        if isinstance(widget, cls) and widget.has_css_class(css_class):
            return widget
    msg = f"widget {cls.__name__}.{css_class} not found"
    raise AssertionError(msg)


type Field = str | int | bool | Mapping[str, Field] | None


def _make_commands(
    tmp_path: Path, initial: Mapping[str, Field]
) -> tuple[VoiceCommands, Path, Path]:
    script = tmp_path / "fake_voice.py"
    _ = script.write_text(_FAKE_CLI, encoding="utf-8")
    state_file = tmp_path / "state.json"
    _ = state_file.write_text(json.dumps(initial), encoding="utf-8")
    log_file = tmp_path / "calls.jsonl"
    _ = log_file.write_text("", encoding="utf-8")
    base = (sys.executable, str(script), str(state_file), str(log_file))
    cmds = VoiceCommands(
        status=(*base, "status", "summary"),
        agents=(*base, "agents"),
        tts=(*base, "tts"),
    )
    return cmds, state_file, log_file


def _start(cmds: VoiceCommands, tmp_path: Path) -> VoicePopup:
    app = VoicePopup(commands=cmds, voice_dir=tmp_path / "runtime", poll_ms=0)
    app.set_application_id(f"dev.dotfiles.voice_test.t{uuid.uuid4().hex}")
    assert app.register(None)
    app.activate()
    return app


def _close(app: VoicePopup) -> None:
    app.stop()
    for win in app.get_windows():
        win.destroy()
    display = Gdk.Display.get_default()
    if display is not None:
        display.sync()


def test_voice_popup_renders_and_dispatches_actions(tmp_path: Path) -> None:
    cmds, _state_file, log_file = _make_commands(
        tmp_path,
        {
            "dictation": {"state": "idle", "muted": False, "target": None},
            "audio_mode": False,
            "dnd": False,
            "tts": {"muted": False, "speaking": True},
            "last_agent": {
                "window": "voice-agy",
                "pane": "%12",
                "state": "needs-you",
                "updated_at": 1797290500,
            },
        },
    )
    app = _start(cmds, tmp_path)
    try:
        _pump(lambda: bool(app.get_windows()) and app.get_windows()[0].get_visible())
        win = app.get_windows()[0]
        audio_sw = _find(win, Gtk.Switch, "voice-audio-switch")
        mute_sw = _find(win, Gtk.Switch, "voice-mute-switch")
        speaking_box = _find(win, Gtk.Box, "voice-speaking-box")
        stop_btn = _find(win, Gtk.Button, "stop")
        agent_section = _find(win, Gtk.Box, "voice-agent-section")
        agent_window = _find(win, Gtk.Label, "voice-agent-window")
        agent_state = _find(win, Gtk.Label, "voice-agent-state")
        lock_btn = _find(win, Gtk.Button, "lock")
        status_pill = _find(win, Gtk.Label, "voice-status")

        _pump(speaking_box.get_visible)
        assert not audio_sw.get_active()
        assert not mute_sw.get_active()
        assert agent_section.get_visible()
        assert agent_window.get_label() == "voice-agy"
        assert agent_state.get_label() == "needs-you"

        _ = audio_sw.emit("activate")
        _pump(audio_sw.get_state)

        _ = mute_sw.emit("activate")
        _pump(mute_sw.get_state)

        stop_btn.emit("clicked")
        _pump(lambda: not speaking_box.get_visible())

        lock_btn.emit("clicked")
        _pump(status_pill.get_visible)
        assert "voice-agy" in status_pill.get_label()

        calls = [json.loads(line) for line in log_file.read_text().splitlines()]
        assert calls == [
            ["agents", "audio", "on"],
            ["tts", "mute"],
            ["tts", "stop"],
            ["agents", "lock-last"],
        ]
    finally:
        _close(app)


def test_voice_popup_hides_optional_rows_when_idle_and_no_agent(tmp_path: Path) -> None:
    cmds, _state_file, _log_file = _make_commands(
        tmp_path,
        {
            "dictation": {"state": "idle", "muted": False, "target": None},
            "audio_mode": True,
            "dnd": False,
            "tts": {"muted": True, "speaking": False},
            "last_agent": None,
        },
    )
    app = _start(cmds, tmp_path)
    try:
        _pump(lambda: bool(app.get_windows()) and app.get_windows()[0].get_visible())
        win = app.get_windows()[0]
        audio_sw = _find(win, Gtk.Switch, "voice-audio-switch")
        mute_sw = _find(win, Gtk.Switch, "voice-mute-switch")
        speaking_box = _find(win, Gtk.Box, "voice-speaking-box")
        agent_section = _find(win, Gtk.Box, "voice-agent-section")
        status_pill = _find(win, Gtk.Label, "voice-status")

        _pump(audio_sw.get_state)
        assert mute_sw.get_state()
        assert not speaking_box.get_visible()
        assert not agent_section.get_visible()
        assert not status_pill.get_visible()
    finally:
        _close(app)
