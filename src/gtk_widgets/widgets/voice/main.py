"""Voice control popup — audio mode, TTS mute/stop, and last agent lock."""

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import override

from gi.repository import Gio, GLib, Pango

from gtk_widgets.lib.parse import ParseError
from gtk_widgets.lib.ui.background import in_background
from gtk_widgets.lib.ui.copy_label import copyable
from gtk_widgets.lib.ui.widget_base import Gtk, WidgetPopup
from gtk_widgets.widgets.voice.parse import VoiceSummary, parse_summary

VOICE_DIR = (
    Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "voice"
)
POLL_MS = 1500
MONITOR_DEBOUNCE_MS = 80
CMD_TIMEOUT_S = 5

GLYPH_SPEAKING = "\U000f057e"  # nf-md-volume_high
GLYPH_STOP = "\U000f04db"  # nf-md-stop
GLYPH_LOCK = "\U000f033e"  # nf-md-lock


def _resolve(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    return str(Path.home() / ".local/bin" / name)


@dataclass(slots=True, frozen=True)
class VoiceCommands:
    status: tuple[str, ...]
    agents: tuple[str, ...]
    tts: tuple[str, ...]

    @classmethod
    def default(cls) -> VoiceCommands:
        return cls(
            status=(_resolve("voice-status"), "summary"),
            agents=(_resolve("voice-agents"),),
            tts=(_resolve("voice-tts"),),
        )


def fetch_summary(commands: VoiceCommands) -> VoiceSummary | str:
    """Run `voice-status summary` and parse its JSON; returns an error message on failure."""
    try:
        proc = subprocess.run(
            commands.status,
            capture_output=True,
            text=True,
            timeout=CMD_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"voice-status failed: {e}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        return f"voice-status: {detail}"
    try:
        data: object = json.loads(proc.stdout)
    except ValueError as e:
        return f"voice-status: invalid JSON ({e})"
    parsed = parse_summary(data)
    if isinstance(parsed, ParseError):
        return f"voice-status: {parsed}"
    return parsed


def run_voice_cmd(argv: tuple[str, ...]) -> str | None:
    """Run a voice action CLI; returns an error message or None on success."""
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=CMD_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"{Path(argv[0]).name}: {e}"
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit {proc.returncode}"
        return f"{Path(argv[0]).name}: {detail}"
    return None


class VoicePopup(WidgetPopup):
    SHOW_ON_BUILD = False

    def __init__(
        self,
        commands: VoiceCommands | None = None,
        voice_dir: Path = VOICE_DIR,
        poll_ms: int = POLL_MS,
    ) -> None:
        super().__init__("dev.dotfiles.voice")
        self._commands = commands or VoiceCommands.default()
        self._voice_dir = voice_dir
        self._poll_ms = poll_ms
        self._syncing = False
        self._refreshing = False
        self._refresh_again = False
        self._poll_id = 0
        self._debounce_id = 0
        self._monitor: Gio.FileMonitor | None = None

    @override
    def build_ui(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("voice-container")
        box.append(self._build_header())
        box.append(Gtk.Separator())

        audio_row, self._audio_switch = self._build_switch_row(
            "Audio mode",
            "Agent voice announcements",
            self._on_audio_toggled,
            "voice-audio-switch",
        )
        box.append(audio_row)

        mute_row, self._mute_switch = self._build_switch_row(
            "TTS mute",
            "Silence speech output",
            self._on_mute_toggled,
            "voice-mute-switch",
        )
        box.append(mute_row)

        self._speaking_box = self._build_speaking_box()
        box.append(self._speaking_box)

        self._agent_section = self._build_agent_section()
        box.append(self._agent_section)

        self._error = copyable(
            Gtk.Label(xalign=0, wrap=True, max_width_chars=36, visible=False),
            on=True,
        )
        self._error.add_css_class("voice-error")
        box.append(self._error)

        self._start_watching()
        self._request_refresh()
        return box

    def _build_header(self) -> Gtk.Box:
        header = Gtk.Box(spacing=8)
        title = Gtk.Label(label="Voice", xalign=0, hexpand=True)
        title.add_css_class("voice-title")
        header.append(title)

        self._status_pill = Gtk.Label(visible=False)
        self._status_pill.add_css_class("voice-status")
        self._status_pill.set_ellipsize(Pango.EllipsizeMode.END)
        self._status_pill.set_max_width_chars(20)
        header.append(self._status_pill)
        return header

    def _build_speaking_box(self) -> Gtk.Box:
        speaking_box = Gtk.Box(spacing=8, visible=False)
        speaking_box.add_css_class("voice-speaking-box")
        sp_icon = Gtk.Label(label=GLYPH_SPEAKING)
        sp_icon.add_css_class("voice-speaking-icon")
        sp_label = Gtk.Label(label="Speaking…", xalign=0, hexpand=True)
        sp_label.add_css_class("voice-speaking-label")
        self._stop_btn = Gtk.Button(label=f"{GLYPH_STOP} Stop")
        self._stop_btn.add_css_class("voice-btn")
        self._stop_btn.add_css_class("stop")
        _ = self._stop_btn.connect("clicked", self._on_stop_clicked)
        speaking_box.append(sp_icon)
        speaking_box.append(sp_label)
        speaking_box.append(self._stop_btn)
        return speaking_box

    def _build_agent_section(self) -> Gtk.Box:
        agent_section = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6, visible=False
        )
        agent_section.add_css_class("voice-agent-section")
        agent_section.append(Gtk.Separator())
        agent_hdr = Gtk.Label(label="LAST AGENT", xalign=0)
        agent_hdr.add_css_class("voice-section")
        agent_section.append(agent_hdr)

        agent_row = Gtk.Box(spacing=10)
        agent_row.add_css_class("voice-agent-box")
        agent_info = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True
        )
        self._agent_window = Gtk.Label(xalign=0)
        self._agent_window.add_css_class("voice-agent-window")
        self._agent_window.set_ellipsize(Pango.EllipsizeMode.END)
        self._agent_window.set_max_width_chars(24)
        self._agent_state = Gtk.Label(xalign=0)
        self._agent_state.add_css_class("voice-agent-state")
        self._agent_state.set_ellipsize(Pango.EllipsizeMode.END)
        self._agent_state.set_max_width_chars(24)
        agent_info.append(self._agent_window)
        agent_info.append(self._agent_state)
        agent_row.append(agent_info)

        self._lock_btn = Gtk.Button(label=f"{GLYPH_LOCK} Lock", valign=Gtk.Align.CENTER)
        self._lock_btn.add_css_class("voice-btn")
        self._lock_btn.add_css_class("lock")
        _ = self._lock_btn.connect("clicked", self._on_lock_clicked)
        agent_row.append(self._lock_btn)

        agent_section.append(agent_row)
        return agent_section

    def _build_switch_row(
        self,
        title: str,
        subtitle: str,
        on_state_set: Callable[[Gtk.Switch, int], bool],
        css_class: str,
    ) -> tuple[Gtk.Box, Gtk.Switch]:
        row = Gtk.Box(spacing=12)
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, hexpand=True)
        lbl = Gtk.Label(label=title, xalign=0)
        lbl.add_css_class("voice-row-label")
        sub = Gtk.Label(label=subtitle, xalign=0)
        sub.add_css_class("voice-row-sub")
        labels.append(lbl)
        labels.append(sub)
        row.append(labels)

        sw = Gtk.Switch(valign=Gtk.Align.CENTER)
        sw.add_css_class("voice-switch")
        sw.add_css_class(css_class)
        _ = sw.connect("state-set", on_state_set)
        row.append(sw)
        return row, sw

    def _start_watching(self) -> None:
        if self._voice_dir.is_dir():
            try:
                self._monitor = Gio.File.new_for_path(
                    str(self._voice_dir)
                ).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
                _ = self._monitor.connect("changed", self._on_dir_changed)
            except GLib.Error:
                self._monitor = None
        if self._poll_ms > 0:
            self._poll_id = GLib.timeout_add(self._poll_ms, self._on_poll)

    def _on_dir_changed(
        self,
        _monitor: Gio.FileMonitor,
        _file: Gio.File,
        _other: Gio.File | None,
        _event: Gio.FileMonitorEvent,
    ) -> None:
        if self._debounce_id:
            _ = GLib.source_remove(self._debounce_id)
        self._debounce_id = GLib.timeout_add(MONITOR_DEBOUNCE_MS, self._on_debounce)

    def _on_debounce(self) -> bool:
        self._debounce_id = 0
        self._request_refresh()
        return GLib.SOURCE_REMOVE

    def _on_poll(self) -> bool:
        self._request_refresh()
        return GLib.SOURCE_CONTINUE

    @override
    def do_shutdown(self) -> None:
        self.stop()
        WidgetPopup.do_shutdown(self)

    def stop(self) -> None:
        """Cancel the directory monitor and timers."""
        if self._monitor is not None:
            _ = self._monitor.cancel()
            self._monitor = None
        if self._poll_id:
            _ = GLib.source_remove(self._poll_id)
            self._poll_id = 0
        if self._debounce_id:
            _ = GLib.source_remove(self._debounce_id)
            self._debounce_id = 0

    # ---- state refresh & actions ----

    def _request_refresh(self) -> None:
        if self._refreshing:
            self._refresh_again = True
            return
        self._refreshing = True
        self._refresh_again = False

        def work() -> None:
            result = fetch_summary(self._commands)
            _ = GLib.idle_add(self._finish_refresh, result)

        in_background(work, self._show_error)

    def _finish_refresh(self, result: VoiceSummary | str) -> bool:
        self._refreshing = False
        if isinstance(result, str):
            self._show_error(result)
        else:
            self._clear_error()
            self._apply_summary(result)
        _ = self.show_ui()
        if self._refresh_again:
            self._refresh_again = False
            self._request_refresh()
        return GLib.SOURCE_REMOVE

    def _apply_summary(self, summary: VoiceSummary) -> None:
        self._syncing = True
        try:
            self._audio_switch.set_active(summary.audio_mode)
            self._audio_switch.set_state(summary.audio_mode)
            self._mute_switch.set_active(summary.tts.muted)
            self._mute_switch.set_state(summary.tts.muted)
        finally:
            self._syncing = False

        self._speaking_box.set_visible(summary.tts.speaking)
        self._stop_btn.set_sensitive(summary.tts.speaking)

        if summary.last_agent is not None:
            self._agent_window.set_label(summary.last_agent.window)
            self._agent_state.set_label(summary.last_agent.state)
            self._agent_state.set_visible(bool(summary.last_agent.state))
            self._agent_section.set_visible(True)
        else:
            self._agent_section.set_visible(False)

        self._apply_header_status(summary)

    def _apply_header_status(self, summary: VoiceSummary) -> None:
        for cls in ("recording", "transcribing", "error", "locked"):
            self._status_pill.remove_css_class(cls)

        state = summary.dictation.state
        target = summary.dictation.target
        if state == "recording":
            self._status_pill.set_label("Recording")
            self._status_pill.add_css_class("recording")
            self._status_pill.set_visible(True)
        elif state == "transcribing":
            self._status_pill.set_label("Finalizing…")
            self._status_pill.add_css_class("transcribing")
            self._status_pill.set_visible(True)
        elif state == "error":
            self._status_pill.set_label("Error")
            self._status_pill.add_css_class("error")
            self._status_pill.set_visible(True)
        elif target is not None and target.locked:
            self._status_pill.set_label(f"{GLYPH_LOCK} {target.label}")
            self._status_pill.add_css_class("locked")
            self._status_pill.set_visible(True)
        elif summary.dnd:
            self._status_pill.set_label("DND")
            self._status_pill.set_visible(True)
        else:
            self._status_pill.set_visible(False)

    def _run_action(self, argv: tuple[str, ...]) -> None:
        def work() -> None:
            err = run_voice_cmd(argv)
            result = fetch_summary(self._commands)
            _ = GLib.idle_add(self._finish_action, err, result)

        in_background(work, self._show_error)

    def _finish_action(self, err: str | None, result: VoiceSummary | str) -> bool:
        if isinstance(result, VoiceSummary):
            self._apply_summary(result)
        if err is not None:
            self._show_error(err)
        elif isinstance(result, str):
            self._show_error(result)
        else:
            self._clear_error()
        return GLib.SOURCE_REMOVE

    def _on_audio_toggled(self, _switch: Gtk.Switch, state: int) -> bool:
        if self._syncing:
            return False
        self._run_action((*self._commands.agents, "audio", "on" if state else "off"))
        return True  # state updates once command completes

    def _on_mute_toggled(self, _switch: Gtk.Switch, state: int) -> bool:
        if self._syncing:
            return False
        self._run_action((*self._commands.tts, "mute" if state else "unmute"))
        return True

    def _on_stop_clicked(self, _button: Gtk.Button) -> None:
        self._stop_btn.set_sensitive(False)
        self._run_action((*self._commands.tts, "stop"))

    def _on_lock_clicked(self, _button: Gtk.Button) -> None:
        self._run_action((*self._commands.agents, "lock-last"))

    def _show_error(self, message: str) -> bool:
        self._error.set_label(message)
        self._error.set_visible(True)
        _ = self.show_ui()
        return GLib.SOURCE_REMOVE

    def _clear_error(self) -> None:
        self._error.set_label("")
        self._error.set_visible(False)


def main() -> int:
    return VoicePopup().run([])


if __name__ == "__main__":
    raise SystemExit(main())
