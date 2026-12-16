"""voice-overlay: the live dictation pill. Resident: it watches the voice
tool's state.json and live.jsonl and shows itself while a dictation runs,
never taking the keyboard; clicks pass through all but its badge (the
whole lock chip), which drags it."""

import math
import os
import signal
import time
from collections.abc import Sequence
from dataclasses import replace
from html import escape
from pathlib import Path
from typing import override

import cairo
from gi.repository import Gdk, Gio, GLib, GLibUnix, Graphene, Gtk, Gtk4LayerShell, Pango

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

# One width while it shows a dictation, so nothing in it moves sideways; the
# lock chip between dictations shares its left edge, so the lock stays put.
PILL_WIDTH = 680
BOTTOM_GAP = 24  # pill above the output's bottom edge, by default
# the text's lines: compact, so the pill never grows while it is said
COMPACT_LINES = 1
LINE_PX = 20  # .text line-height (style.css)
# the pill's height beside its text lines: .pill padding and border (style.css)
PILL_CHROME_V = 2 * 10 + 2
# fixed slots in the badge: the longest status ("Finalizing…"), a target's name
STATUS_CHARS = 11
TARGET_CHARS = 14
# the pill's own width beside its badge and text: .pill padding and border
# (style.css), and the box spacing between them
PILL_CHROME = 2 * 16 + 2 + 12
PASTED_MS = 400
# sent or copied: the text went where the user may not be looking
DELIVERED_MS = 1500
ERROR_MS = 3000
NOTICE_MS = 1500
# voice-lock's notices of a toggle: the chip's closed or open lock says them
LOCK_NOTICES = ("Locked", "Unlocked")
# a notice older than this at startup is the last session's: not shown
NOTICE_FRESH_MS = 3000
# a press that moves less than this is a click, not a drag (logical px)
CLICK_SLOP = 3
# the voice repo's lock toggle; a click on the pill runs it
LOCK_COMMAND = (str(Path.home() / ".local/bin/voice-lock"),)
LOCK_SHOWN = "lock-shown"  # lock the target state.json shows
UNLOCK = "unlock"

GLYPH_WARN = "\U000f036d"  # nf-md-microphone_off
GLYPH_ERROR = "\U000f0159"  # nf-md-close_circle
GLYPH_DONE = "\U000f012c"  # nf-md-check
GLYPH_COPIED = "\U000f018f"  # nf-md-content_copy
GLYPH_LOCK = "\U000f033e"  # nf-md-lock
GLYPH_UNLOCKED = "\U000f033f"  # nf-md-lock_open
GLYPH_INFO = "\U000f02fd"  # nf-md-information_outline
GLYPH_EXPAND = "\U000f0143"  # nf-md-chevron_up: the text grows upwards
GLYPH_COLLAPSE = "\U000f0140"  # nf-md-chevron_down


class Overlay(Gtk.Application):
    def __init__(
        self,
        voice_dir: Path = VOICE_DIR,
        position_file: Path = POSITION_FILE,
        lock_command: Sequence[str] = LOCK_COMMAND,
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
        # where a press began, and the place before it: a click puts it back
        self._press: tuple[float, float] = (0, 0)
        self._place_before: Position | None = None
        self._lock_command = tuple(lock_command)
        # the dictation's start: voice moves `since` at every state change
        # (a mute, an unmute), and the timer must not restart then
        self._started = 0
        self._notice_at = 0  # the last notice shown
        self._last_target = ""  # the target's name, for the chip after an unlock
        self._error_seen: tuple[int, str] = (0, "")
        self._aside = ""  # a notice's text shown under a dictation's text, until
        self._aside_until = 0.0
        self._expanded = False  # the whole text, until the next dictation
        self._monitor: Gio.FileMonitor | None = None

    @override
    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        self.hold()  # hidden between dictations
        install_css(render_css(BASE_CSS) + load_css(STYLE_CSS))
        palette = colors()
        self._text_colour = f"#{palette['TEXT']}"
        self._draft_colour = f"#{palette['OVERLAY1']}"
        self._warn_colour = f"#{palette['YELLOW']}"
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

    @override
    def do_shutdown(self) -> None:
        self.stop()
        Gtk.Application.do_shutdown(self)

    def stop(self) -> None:
        """Stop watching the voice files and drop the pending timers, so
        nothing shows the window again."""
        if self._monitor is not None:
            _ = self._monitor.cancel()
            self._monitor = None
        self._set_ticking(on=False)
        self._cancel_hide()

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

        badge = self._build_badge()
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

    def _build_badge(self) -> Gtk.Box:
        self._dot = Gtk.Box(valign=Gtk.Align.CENTER)
        self._dot.add_css_class("dot")
        # a CSS ring: Gtk.Spinner needs process-working-symbolic, which the
        # icon theme may lack (blank, here)
        self._spinner = Gtk.Box(valign=Gtk.Align.CENTER)
        self._spinner.add_css_class("spinner")
        self._icon = Gtk.Label()
        self._icon.add_css_class("icon")
        # the dot, the spinner or an icon, in one slot of its own width
        mark = Gtk.Box(halign=Gtk.Align.CENTER)
        mark.add_css_class("mark")
        for w in (self._dot, self._spinner, self._icon):
            w.set_halign(Gtk.Align.CENTER)
            w.set_hexpand(True)
            mark.append(w)
        self._mark = mark
        self._status = Gtk.Label(
            width_chars=STATUS_CHARS, max_width_chars=STATUS_CHARS, xalign=0
        )
        self._status.set_ellipsize(Pango.EllipsizeMode.END)
        self._status.add_css_class("status")
        # The lock first, at the pill's left edge, and the target beside it:
        # a click on either locks or unlocks it.
        self._lock = Gtk.Label()
        self._lock.add_css_class("lock")
        self._lock.set_cursor_from_name("pointer")
        self._target = Gtk.Label(
            width_chars=TARGET_CHARS, max_width_chars=TARGET_CHARS, xalign=0
        )
        self._target.set_ellipsize(Pango.EllipsizeMode.END)
        self._target.add_css_class("target")
        self._target.set_cursor_from_name("pointer")
        self._expand = Gtk.Label(label=GLYPH_EXPAND)
        self._expand.add_css_class("expand")
        self._expand.set_cursor_from_name("pointer")
        # at the bottom, beside the newest line: the text grows upwards
        badge = Gtk.Box(spacing=8, valign=Gtk.Align.END)
        badge.add_css_class("badge")
        for w in (self._lock, self._target, mark, self._status, self._expand):
            badge.append(w)
        return badge

    def _place(self) -> None:
        """The pill's left edge and its distance from the output's bottom:
        bottom-centre by default, else where it was dragged to, moved in as
        far as it must to stay on the output."""
        pill = self._pill
        pill.set_valign(Gtk.Align.END)
        pill.set_halign(Gtk.Align.START)
        pos = self._fit(self._position or self._default_place())
        pill.set_margin_start(pos.left)
        pill.set_margin_bottom(pos.bottom)

    def _output_size(self) -> tuple[int, int] | None:
        # The output's, not the window's: GTK grows the window past the output
        # to fit a pill pushed past its edge, and the window then can't tell.
        display = self._win.get_display()
        surface = self._win.get_surface()
        monitor = display.get_monitor_at_surface(surface) if surface else None
        if monitor is None:
            first = display.get_monitors().get_item(0)
            monitor = first if isinstance(first, Gdk.Monitor) else None
        if monitor is None:
            return None
        geometry = monitor.get_geometry()
        return geometry.width, geometry.height

    def _default_place(self) -> Position:
        size = self._output_size()
        width = size[0] if size else PILL_WIDTH
        return Position((width - PILL_WIDTH) // 2, BOTTOM_GAP)

    def _fit(self, pos: Position) -> Position:
        size = self._output_size()
        if size is None:
            return Position(max(pos.left, 0), max(pos.bottom, 0))
        # the full width, also for the chip: it can grow into the pill at once.
        # A measure counts the pill's margins, its place now: without them.
        pill = self._pill
        across = pill.get_margin_start() + pill.get_margin_end()
        _, natural, _, _ = pill.measure(Gtk.Orientation.HORIZONTAL, -1)
        width = max(PILL_WIDTH, natural - across)
        _, height, _, _ = pill.measure(Gtk.Orientation.VERTICAL, width + across)
        height -= pill.get_margin_top() + pill.get_margin_bottom()
        left = min(max(pos.left, 0), max(size[0] - width, 0))
        bottom = min(max(pos.bottom, 0), max(size[1] - height, 0))
        return Position(left, bottom)

    def _on_realize(self, win: Gtk.Window) -> None:
        surface = win.get_surface()
        if surface is not None:
            # it covers the output: no clicks at all until the badge is placed
            surface.set_input_region(cairo.Region())
        clock = win.get_frame_clock()
        if clock is not None:
            # clicks reach only the badge (the whole lock chip), wherever the
            # pill's size puts it
            _ = clock.connect("after-paint", self._follow_badge)

    def _follow_badge(self, _clock: Gdk.FrameClock) -> None:
        takes = self._pill if self._pill.has_css_class("chip") else self._badge
        ok, rect = takes.compute_bounds(self._win)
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
            # the region goes to the compositor with the next frame; a still
            # pill (the lock chip) draws none by itself
            self._win.queue_draw()

    # ---- dragging ----

    def _on_drag_begin(self, _gesture: Gtk.GestureDrag, x: float, y: float) -> None:
        self._press = (x, y)
        self._place_before = self._position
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

    def _on_drag_end(self, _gesture: Gtk.GestureDrag, dx: float, dy: float) -> None:
        self._drag_from = None
        if math.hypot(dx, dy) < CLICK_SLOP:
            self._position = self._place_before  # a click moves nothing
            self._place()
            self._on_click(*self._press)
        elif self._position is not None:
            save_position(self._position_file, self._position)

    def _on_click(self, x: float, y: float) -> None:
        point = Graphene.Point()
        point.x, point.y = x, y
        if self._expand.get_visible() and _hit(self._expand, self._win, point):
            self._expanded = not self._expanded
            self._render()
            return
        state = self._state
        if state is None or state.target is None or self._shown == "error":
            return  # an error shows no target to lock
        if self._pill.has_css_class("chip"):
            if state.target.locked:
                self._run_lock(UNLOCK)  # the chip is the lock
            return
        for widget in (self._lock, self._target):
            if _hit(widget, self._win, point):
                self._run_lock(UNLOCK if state.target.locked else LOCK_SHOWN)
                return

    def _run_lock(self, action: str) -> None:
        # voice-lock writes state.json and its notice; the pill follows them
        proc = Gio.Subprocess.new(
            [*self._lock_command, action], Gio.SubprocessFlags.NONE
        )
        proc.wait_async(None, None)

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
        if new.state == "recording" and (
            old is None or old.state in ("idle", "error", "transcribing")
        ):
            self._started = new.since
            self._aside = ""
            self._expanded = False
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
        fresh = self._take_notice(state)
        match state.state:
            case "idle" if self._shown in ("recording", "muted", "transcribing"):
                self._show_end(state)
            case "idle" if fresh:
                self._cancel_hide()
                self._shown = None  # a second notice gets its own time
                # its text goes beside; the mark keeps the badge's width
                self._show("notice", GLYPH_INFO, "", NOTICE_MS)
            case "idle" if self._hide_id:
                pass  # what it shows runs out its time
            case "idle" if state.target is not None and state.target.locked:
                self._show("locked", None, "")
            case "idle" if self._shown == "locked":
                _ = self._hide()  # unlocked
            case "idle":
                pass  # hidden
            case "recording" if state.muted:
                # the timer goes on; the warning is in the text
                self._show("muted", GLYPH_WARN, self._elapsed())
            case "recording":
                self._show("recording", None, self._elapsed())
            case "transcribing":
                self._show("transcribing", None, "Finalizing…")
            case "error":
                self._show_error(state)
        self._set_ticking(on=self._shown in ("recording", "muted", "transcribing"))
        if self._shown is None:
            return
        self._as_chip(state)
        self._set_target(state)  # the badge's width first: the text takes the rest
        self._set_text(state)
        self._place()

    def _as_chip(self, state: VoiceState) -> None:
        """The lock chip (between dictations, and as a lock toggles): the
        lock and the target only, at its own width."""
        chip = self._shown == "locked" or (
            self._shown == "notice"
            and state.notice is not None
            and state.notice.text in LOCK_NOTICES
        )
        if chip:
            self._pill.add_css_class("chip")
        else:
            self._pill.remove_css_class("chip")
        self._text_area.set_visible(not chip)
        self._mark.set_visible(not chip)
        self._status.set_visible(not chip)
        self._expand.set_visible(not chip)
        self._expand.set_label(GLYPH_COLLAPSE if self._expanded else GLYPH_EXPAND)
        self._pill.set_size_request(-1 if chip else PILL_WIDTH, -1)

    def _show_end(self, state: VoiceState) -> None:
        """The dictation ended: how voice handed its text over."""
        self._aside = ""  # a reason belongs to its dictation
        match state.delivered:
            case "pasted":
                self._show("done", GLYPH_DONE, "Pasted", PASTED_MS)
            case "sent":
                self._show("done", GLYPH_DONE, "Sent", DELIVERED_MS)
            case "copied":
                self._show("copied", GLYPH_COPIED, "Copied", DELIVERED_MS)
            # a voice that doesn't say: it pastes only final text, and
            # goes idle without pasting when it heard no speech
            case None if self._transcript.has_final:
                self._show("done", GLYPH_DONE, "Pasted", PASTED_MS)
            case None:
                self._cancel_hide()
                _ = self._hide()

    def _set_target(self, state: VoiceState) -> None:
        # always in place, also with no target, so nothing beside it moves
        target = state.target if self._shown != "error" else None
        locked = target is not None and target.locked
        self._lock.set_label(GLYPH_LOCK if locked else GLYPH_UNLOCKED)
        if locked:
            self._lock.add_css_class("on")
        else:
            self._lock.remove_css_class("on")
        if target is not None:
            self._last_target = target.label
        # voice drops the target as it unlocks: the chip names what it was
        chip = self._pill.has_css_class("chip")
        self._target.set_label(
            target.label if target else self._last_target if chip else ""
        )

    def _take_notice(self, state: VoiceState) -> bool:
        """A new notice, taken once whatever shows now; a reason (not a lock
        toggle, which the lock says) also goes under a dictation's text."""
        fresh = self._new_notice(state)
        if fresh and state.notice and state.notice.text not in LOCK_NOTICES:
            self._aside = state.notice.text
            self._aside_until = time.monotonic() + NOTICE_MS / 1000
        return fresh

    def _show_error(self, state: VoiceState) -> None:
        if (state.since, state.detail) != self._error_seen:
            self._error_seen = (state.since, state.detail)
            self._shown = None  # a new error gets its own time
        self._show("error", GLYPH_ERROR, "Error", ERROR_MS)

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
            "locked",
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
        parts = self._transcript.parts
        self._fade.set_visible(False)
        chars = self._text_chars()
        # the text takes all the pill leaves beside the badge, at any length
        self._text.set_width_chars(chars)
        self._text.set_max_width_chars(chars)
        # a message, not the dictation's text: its start, on one line
        self._text.set_lines(-1 if self._expanded else COMPACT_LINES)
        self._text.set_ellipsize(
            Pango.EllipsizeMode.NONE if self._expanded else Pango.EllipsizeMode.END
        )
        if state.state == "error":
            self._text.set_markup(escape(state.detail or "dictation failed"))
            return
        if self._shown == "copied" and state.detail:
            self._text.set_markup(escape(state.detail))  # why it wasn't sent
            return
        if self._shown == "notice" and state.notice:
            self._text.set_markup(escape(state.notice.text))
            return
        aside = self._aside if time.monotonic() < self._aside_until else ""
        # a reason says why a lock was refused: for its time, over the warning
        line = aside or ("Mic silent — muted?" if self._shown == "muted" else "")
        warning = (
            f'<span foreground="{self._warn_colour}">{escape(line)}</span>'
            if line
            else ""
        )
        if not parts:
            listening = self._shown in ("recording", "muted")
            self._text.set_markup(
                warning
                or (
                    f'<span foreground="{self._draft_colour}">Listening…</span>'
                    if listening
                    else ""
                )
            )
            return
        if warning and not self._expanded:
            self._text.set_markup(warning)  # in place of the text's line
            return
        text = " ".join(part.text for part in parts)
        # the warning's line counts in the last lines shown
        lines = self._max_lines() if self._expanded else COMPACT_LINES
        cut = self._tail_start(text + (f"\n{line}" if warning else ""), chars, lines)
        self._fade.set_visible(cut > 0 and lines > 1)
        spans: list[str] = []
        start = 0  # of the part's piece in text
        for i, part in enumerate(parts):
            piece = f" {part.text}" if i else part.text
            if shown := piece[max(0, cut - start) :]:
                colour = self._text_colour if part.final else self._draft_colour
                spans.append(f'<span foreground="{colour}">{escape(shown)}</span>')
            start += len(piece)
        self._text.set_markup("".join(spans) + (f"\n{warning}" if warning else ""))

    def _char_width(self) -> int:
        metrics = self._text.get_pango_context().get_metrics(None, None)
        return max(
            metrics.get_approximate_char_width(), metrics.get_approximate_digit_width()
        )

    def _text_chars(self) -> int:
        """What the pill leaves beside the badge, in characters."""
        _, badge, _, _ = self._badge.measure(Gtk.Orientation.HORIZONTAL, -1)
        room = (PILL_WIDTH - PILL_CHROME - badge) * Pango.SCALE
        return max(1, room // self._char_width())

    def _max_lines(self) -> int:
        """The lines that fit above the pill's bottom edge on the output."""
        size = self._output_size()
        if size is None:
            return COMPACT_LINES
        room = size[1] - self._pill.get_margin_bottom() - PILL_CHROME_V
        return max(COMPACT_LINES, room // LINE_PX)

    def _tail_start(self, text: str, chars: int, lines_shown: int) -> int:
        """Where the last lines_shown lines of text begin, wrapped as the
        label wraps it."""
        layout = self._text.create_pango_layout(text)
        layout.set_wrap(Pango.WrapMode.WORD)
        layout.set_width(self._char_width() * chars)
        lines = layout.get_line_count()
        if lines <= lines_shown:
            return 0
        line = layout.get_line_readonly(lines - lines_shown)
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
        if self._shown in ("recording", "muted"):
            self._status.set_label(self._elapsed())
        if self._aside and time.monotonic() >= self._aside_until:
            self._aside = ""  # its time is up, also with nothing said since
            if state is not None:
                self._set_text(state)
        return GLib.SOURCE_CONTINUE

    def _hide(self) -> bool:
        self._hide_id = 0
        self._shown = None
        state = self._state
        if (
            state is not None
            and state.state == "idle"
            and state.target is not None
            and state.target.locked
        ):
            self._render()  # back to the lock chip
            return GLib.SOURCE_REMOVE
        self._region = None  # a remapped surface needs it again
        self._win.set_visible(False)
        return GLib.SOURCE_REMOVE

    def _cancel_hide(self) -> None:
        if self._hide_id:
            _ = GLib.source_remove(self._hide_id)
            self._hide_id = 0


def _hit(widget: Gtk.Widget, win: Gtk.Window, point: Graphene.Point) -> bool:
    ok, rect = widget.compute_bounds(win)
    return ok and rect.contains_point(point)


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
