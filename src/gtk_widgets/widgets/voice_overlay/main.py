"""voice-overlay: the live dictation pill. Resident: it watches the voice
tool's state.json and live.jsonl and shows itself while a dictation runs,
never taking the keyboard; clicks pass through all but its badge, which
drags it."""

import math
import os
import signal
import time
from dataclasses import replace
from html import escape
from pathlib import Path
from typing import override

import cairo
from gi.repository import Gdk, Gio, GLib, GLibUnix, Gtk, Gtk4LayerShell, Pango

from gtk_widgets.lib.parse import ParseError
from gtk_widgets.lib.theme import colors, render_css
from gtk_widgets.lib.ui.widget_base import BASE_CSS, install_css, load_css
from gtk_widgets.widgets.voice_overlay.live import (
    POSITION_FILE,
    STATE_NAME,
    STREAM_NAME,
    VOICE_DIR,
    StreamTail,
    Transcript,
    load_position,
    read_state,
    save_position,
)
from gtk_widgets.widgets.voice_overlay.parse import Position, VoiceState

STYLE_CSS = Path(__file__).with_name("style.css")

PILL_MAX_WIDTH = 680
BOTTOM_GAP = 24  # pill above the output's bottom edge, by default
TEXT_LINES = 3
# the pill's own width beside its badge and text: .pill padding and border
# (style.css), and the box spacing between them
PILL_CHROME = 2 * 16 + 2 + 12
PASTED_MS = 400
# sent or copied: the text went where the user may not be looking
DELIVERED_MS = 1500
ERROR_MS = 3000
NOTICE_MS = 1500
# a notice older than this at startup is the last session's: not shown
NOTICE_FRESH_MS = 3000

GLYPH_WARN = "\U000f036d"  # nf-md-microphone_off
GLYPH_ERROR = "\U000f0159"  # nf-md-close_circle
GLYPH_DONE = "\U000f012c"  # nf-md-check
GLYPH_COPIED = "\U000f018f"  # nf-md-content_copy
GLYPH_LOCK = "\U000f033e"  # nf-md-lock


class Overlay(Gtk.Application):
    def __init__(
        self, voice_dir: Path = VOICE_DIR, position_file: Path = POSITION_FILE
    ) -> None:
        super().__init__(application_id="dev.dotfiles.voice-overlay")
        self._voice_dir = voice_dir
        self._position_file = position_file
        self._state: VoiceState | None = None
        self._transcript = Transcript()
        self._tail = StreamTail(voice_dir / STREAM_NAME)
        self._tick_id = 0
        self._hide_id = 0
        self._shown: str | None = None  # the badge's kind while the window shows
        self._region: tuple[int, int, int, int] | None = None
        self._position = load_position(position_file)
        self._drag_from: Position | None = None
        # the dictation's start: voice moves `since` at every state change
        # (a mute, an unmute), and the timer must not restart then
        self._started = 0
        self._notice_at = 0  # the last notice shown
        self._monitor: Gio.FileMonitor | None = None

    @override
    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self.hold()  # hidden between dictations
        install_css(render_css(BASE_CSS) + load_css(STYLE_CSS))
        palette = colors()
        self._text_colour = f"#{palette['TEXT']}"
        self._draft_colour = f"#{palette['OVERLAY1']}"
        self._build()
        for sig in (signal.SIGTERM, signal.SIGINT):
            _ = GLibUnix.signal_add(GLib.PRIORITY_DEFAULT, sig, self._quit)
        self._voice_dir.mkdir(parents=True, exist_ok=True)
        self._monitor = Gio.File.new_for_path(str(self._voice_dir)).monitor_directory(
            Gio.FileMonitorFlags.WATCH_MOVES, None
        )
        _ = self._monitor.connect("changed", self._on_dir_changed)
        self._on_stream()
        self._on_state()

    @override
    def do_activate(self) -> None:
        pass  # a second launch just finds this instance running

    def _quit(self) -> bool:
        self.quit()
        return GLib.SOURCE_REMOVE

    # ---- window ----

    def _build(self) -> None:
        # The window covers the output and stays put; the pill moves inside it.
        # Moving the window itself under a drag skews the pointer offsets, which
        # GTK gives in the window's coordinates.
        win = Gtk.ApplicationWindow(application=self, title="voice-overlay")
        Gtk4LayerShell.init_for_window(win)
        Gtk4LayerShell.set_namespace(win, "voice-overlay")
        Gtk4LayerShell.set_layer(win, Gtk4LayerShell.Layer.OVERLAY)
        Gtk4LayerShell.set_keyboard_mode(win, Gtk4LayerShell.KeyboardMode.NONE)
        for edge in (
            Gtk4LayerShell.Edge.TOP,
            Gtk4LayerShell.Edge.BOTTOM,
            Gtk4LayerShell.Edge.LEFT,
            Gtk4LayerShell.Edge.RIGHT,
        ):
            Gtk4LayerShell.set_anchor(win, edge, anchor_to_edge=True)
        # covering the output must not push tiled windows aside
        Gtk4LayerShell.set_exclusive_zone(win, -1)
        self._win = win

        self._dot = Gtk.Box(valign=Gtk.Align.CENTER)
        self._dot.add_css_class("dot")
        # a CSS ring: Gtk.Spinner needs process-working-symbolic, which the
        # icon theme may lack (blank, here)
        self._spinner = Gtk.Box(valign=Gtk.Align.CENTER)
        self._spinner.add_css_class("spinner")
        self._icon = Gtk.Label()
        self._icon.add_css_class("icon")
        self._status = Gtk.Label()
        self._status.add_css_class("status")
        self._target = Gtk.Label()
        self._target.add_css_class("target")
        badge = Gtk.Box(spacing=8, valign=Gtk.Align.START)
        badge.add_css_class("badge")
        for w in (self._dot, self._spinner, self._icon, self._status, self._target):
            badge.append(w)
        badge.set_cursor_from_name("grab")
        # On the window, not the moving badge: offsets in the badge's own
        # coordinates shift as it moves. Only the badge takes clicks (the
        # input region), so a drag starts only there.
        drag = Gtk.GestureDrag()
        _ = drag.connect("drag-begin", self._on_drag_begin)
        _ = drag.connect("drag-update", self._on_drag_update)
        _ = drag.connect("drag-end", self._on_drag_end)
        self._win.add_controller(drag)
        self._badge = badge

        self._text = Gtk.Label(wrap=True, xalign=0, width_chars=1)
        self._text.add_css_class("text")
        self._fade = Gtk.Box(valign=Gtk.Align.START, can_target=False, visible=False)
        self._fade.add_css_class("fade")
        text_area = Gtk.Overlay(child=self._text, hexpand=True)
        text_area.add_overlay(self._fade)
        self._text_area = text_area

        pill = Gtk.Box(spacing=12)
        pill.add_css_class("pill")
        pill.append(badge)
        pill.append(text_area)
        self._pill = pill
        self._place()
        win.set_child(pill)
        _ = win.connect("realize", self._on_realize)

    def _place(self) -> None:
        """Default: bottom-centre. Dragged: the pill's saved distance from the
        output's left and bottom edges, moved in as far as the pill at its
        size needs to stay on the output (it grows to the right)."""
        pill, pos = self._pill, self._position
        pill.set_valign(Gtk.Align.END)
        pill.set_halign(Gtk.Align.CENTER if pos is None else Gtk.Align.START)
        if pos is not None:
            pos = self._fit(pos)
        pill.set_margin_start(0 if pos is None else pos.left)
        pill.set_margin_bottom(BOTTOM_GAP if pos is None else pos.bottom)

    def _fit(self, pos: Position) -> Position:
        # the pill's own size: past the output's edge GTK allocates it less
        _, width, _, _ = self._pill.measure(Gtk.Orientation.HORIZONTAL, -1)
        _, height, _, _ = self._pill.measure(Gtk.Orientation.VERTICAL, width)
        room_x = self._win.get_width() - width
        room_y = self._win.get_height() - height
        # before the window has its size, and for a saved place off this output
        left = max(pos.left, 0) if room_x <= 0 else min(max(pos.left, 0), room_x)
        bottom = max(pos.bottom, 0) if room_y <= 0 else min(max(pos.bottom, 0), room_y)
        return Position(left, bottom)

    def _on_realize(self, win: Gtk.Window) -> None:
        surface = win.get_surface()
        if surface is not None:
            # it covers the output: no clicks at all until the badge is placed
            surface.set_input_region(cairo.Region())
        clock = win.get_frame_clock()
        if clock is not None:
            # clicks reach only the badge, wherever the pill's size puts it
            _ = clock.connect("after-paint", self._follow_badge)

    def _follow_badge(self, _clock: Gdk.FrameClock) -> None:
        ok, rect = self._badge.compute_bounds(self._win)
        surface = self._win.get_surface()
        if not ok or surface is None:
            return
        x, y = math.floor(rect.get_x()), math.floor(rect.get_y())
        box = (
            x,
            y,
            math.ceil(rect.get_x() + rect.get_width()) - x,
            math.ceil(rect.get_y() + rect.get_height()) - y,
        )
        if box != self._region:
            self._region = box
            surface.set_input_region(cairo.Region(cairo.RectangleInt(*box)))

    # ---- dragging ----

    def _on_drag_begin(self, _gesture: Gtk.GestureDrag, _x: float, _y: float) -> None:
        ok, rect = self._pill.compute_bounds(self._win)
        if ok:  # where it is now, centred or placed
            bottom = self._win.get_height() - rect.get_y() - rect.get_height()
            self._position = Position(round(rect.get_x()), round(bottom))
        self._drag_from = self._position

    def _on_drag_update(self, _gesture: Gtk.GestureDrag, dx: float, dy: float) -> None:
        start = self._drag_from
        if start is None:
            return
        self._position = self._fit(
            Position(start.left + round(dx), start.bottom - round(dy))
        )
        self._place()

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, _dx: float, _dy: float) -> None:
        self._drag_from = None
        if self._position is not None:
            save_position(self._position_file, self._position)

    # ---- the voice files ----

    def _on_dir_changed(
        self,
        _monitor: Gio.FileMonitor,
        file: Gio.File,
        other: Gio.File | None,
        _event: Gio.FileMonitorEvent,
    ) -> None:
        names = {file.get_basename(), other.get_basename() if other else None}
        if STREAM_NAME in names:
            self._on_stream()
        if STATE_NAME in names:
            self._on_state()

    def _on_stream(self) -> None:
        truncated, events = self._tail.read()
        if truncated:
            self._transcript = Transcript()
        for event in events:
            self._transcript.apply(event)
        if truncated or events:
            self._render()

    def _on_state(self) -> None:
        match read_state(self._voice_dir):
            case ParseError():
                return  # mid-write or gone: the next change brings it
            case new:
                pass
        old = self._state
        if old is not None and new == old:
            return
        self._state = new
        if new.state == "idle":
            # voice writes its last final before it goes idle: read it first
            self._on_stream()
        if new.state == "recording" and (old is None or old.state in ("idle", "error")):
            self._started = new.since
            # a new dictation: voice truncates live.jsonl for it
            self._transcript = Transcript()
            self._tail.rewind()
            self._on_stream()
        self._render()

    # ---- drawing ----

    def _render(self) -> None:
        state = self._state
        if state is None:
            return
        match state.state:
            case "idle" if self._shown in ("recording", "muted", "transcribing"):
                self._show_end(state)
            case "idle" if self._new_notice(state):
                self._cancel_hide()
                self._shown = None  # a second notice gets its own time
                self._show(
                    "notice", None, state.notice.text if state.notice else "", NOTICE_MS
                )
            case "idle":
                pass  # hidden, or what it shows runs out its time
            case "recording" if state.muted:
                self._show("muted", GLYPH_WARN, "Mic silent — muted?")
            case "recording":
                self._show("recording", None, self._elapsed())
            case "transcribing":
                self._show("transcribing", None, "Finalizing…")
            case "error":
                self._show("error", GLYPH_ERROR, "Error", ERROR_MS)
        self._set_ticking(on=self._shown in ("recording", "muted", "transcribing"))
        if self._shown is None:
            return
        self._text_area.set_visible(self._shown != "notice")
        self._set_text(state)
        self._place()
        self._set_target(state)

    def _show_end(self, state: VoiceState) -> None:
        """The dictation ended: how voice handed its text over."""
        match state.delivered:
            case "pasted":
                self._show("done", GLYPH_DONE, "Pasted", PASTED_MS)
            case "sent":
                self._show("done", GLYPH_DONE, "Sent", DELIVERED_MS)
            case "copied":
                self._show("copied", GLYPH_COPIED, "Copied", DELIVERED_MS)
            # a voice that doesn't say: it pastes only final text, and
            # goes idle without pasting when it heard no speech
            case None if self._transcript.committed:
                self._show("done", GLYPH_DONE, "Pasted", PASTED_MS)
            case None:
                self._cancel_hide()
                _ = self._hide()

    def _set_target(self, state: VoiceState) -> None:
        target = state.target if self._shown not in ("error", "notice") else None
        self._target.set_visible(target is not None)
        match target:
            case None:
                self._target.set_label("")
            case _ if target.locked:
                self._target.set_label(f"{GLYPH_LOCK} → {target.label}")
            case _:
                self._target.set_label(f"→ {target.label}")

    def _new_notice(self, state: VoiceState) -> bool:
        notice = state.notice
        if notice is None or notice.at <= self._notice_at:
            return False
        self._notice_at = notice.at
        return time.time() * 1000 - notice.at < NOTICE_FRESH_MS

    def _show(self, kind: str, glyph: str | None, status: str, for_ms: int = 0) -> None:
        """The badge as kind; for_ms: hide after that long, unless the state
        changes first."""
        if kind != self._shown:
            self._cancel_hide()
            if for_ms:
                self._hide_id = GLib.timeout_add(for_ms, self._hide)
        self._shown = kind
        self._badge_as(kind, glyph, status)
        if not self._win.get_visible():
            self._win.present()

    def _badge_as(self, kind: str, glyph: str | None, status: str) -> None:
        for name in (
            "recording",
            "muted",
            "transcribing",
            "error",
            "done",
            "copied",
            "notice",
        ):
            if name == kind:
                self._pill.add_css_class(name)
            else:
                self._pill.remove_css_class(name)
        self._dot.set_visible(kind == "recording")
        self._spinner.set_visible(kind == "transcribing")
        self._icon.set_visible(glyph is not None)
        self._icon.set_label(glyph or "")
        self._status.set_label(status)

    def _set_text(self, state: VoiceState) -> None:
        t = self._transcript
        self._fade.set_visible(False)
        self._text.set_width_chars(1)  # a cut text widens it: _tail_start
        if state.state == "error":
            self._text.set_markup(escape(state.detail or "dictation failed"))
            return
        if self._shown == "copied" and state.detail:
            self._text.set_markup(escape(state.detail))  # why it wasn't sent
            return
        if not t.committed and not t.draft:
            self._text.set_markup(
                f'<span foreground="{self._draft_colour}">Listening…</span>'
            )
            return
        committed = f"{t.committed} " if t.committed and t.draft else t.committed
        cut = self._tail_start(committed + t.draft)
        self._fade.set_visible(cut > 0)
        self._text.set_markup(
            f'<span foreground="{self._text_colour}">{escape(committed[cut:])}</span>'
            f'<span foreground="{self._draft_colour}">'
            f"{escape(t.draft[max(0, cut - len(committed)) :])}</span>"
        )

    def _tail_start(self, text: str) -> int:
        """Where the last TEXT_LINES lines of text begin. Sets the label's wrap
        width to what the pill leaves beside the badge; a text of more than
        one line takes all of it, so this layout wraps as the label does."""
        metrics = self._text.get_pango_context().get_metrics(None, None)
        char = max(
            metrics.get_approximate_char_width(), metrics.get_approximate_digit_width()
        )
        _, badge, _, _ = self._badge.measure(Gtk.Orientation.HORIZONTAL, -1)
        room = (PILL_MAX_WIDTH - PILL_CHROME - badge) * Pango.SCALE
        chars = max(1, room // char)
        self._text.set_max_width_chars(chars)
        layout = self._text.create_pango_layout(text)
        layout.set_wrap(Pango.WrapMode.WORD)
        layout.set_width(char * chars)
        lines = layout.get_line_count()
        # cut, the tail may wrap shorter: keep the pill at its full width
        self._text.set_width_chars(chars if lines > TEXT_LINES else 1)
        if lines <= TEXT_LINES:
            return 0
        line = layout.get_line_readonly(lines - TEXT_LINES)
        if line is None:
            return 0
        start = text.encode()[: line.get_start_index()]
        return len(start.decode())

    def _elapsed(self) -> str:
        seconds = max(0, int(time.time()) - self._started)
        return f"{seconds // 60}:{seconds % 60:02d}"

    def _set_ticking(self, *, on: bool) -> None:
        if on and not self._tick_id:
            self._tick_id = GLib.timeout_add_seconds(1, self._tick)
        elif not on and self._tick_id:
            _ = GLib.source_remove(self._tick_id)
            self._tick_id = 0

    def _tick(self) -> bool:
        state = self._state
        if state is not None and state.pid and not _alive(state.pid):
            # the dictation died without going idle: voice-status reads it as idle too
            self._state = replace(state, state="idle", muted=False)
            self._tick_id = 0
            self._cancel_hide()
            _ = self._hide()
            return GLib.SOURCE_REMOVE
        if self._shown == "recording":
            self._status.set_label(self._elapsed())
        return GLib.SOURCE_CONTINUE

    def _hide(self) -> bool:
        self._hide_id = 0
        self._shown = None
        self._region = None  # a remapped surface needs it again
        self._win.set_visible(False)
        return GLib.SOURCE_REMOVE

    def _cancel_hide(self) -> None:
        if self._hide_id:
            _ = GLib.source_remove(self._hide_id)
            self._hide_id = 0


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # someone else's process: alive
    return True


def main() -> None:
    raise SystemExit(Overlay().run([]))


if __name__ == "__main__":
    main()
