"""capture gif's processing, with ffmpeg only (no GTK): the full GIF, the
sheets' frames and the contact sheets, from the recording's raw.mkv.

  python3 process.py DIR [SCALE]
        run it again on DIR/raw.mkv (kept when processing failed); SCALE is
        the recorded output's scale (default 1)

make_gif() first (two decodes: the palette, then the GIF), so the GIF can be
copied while the sheets are made; make_sheets() then decodes the recording
twice more: once streaming the distinct frames at a quarter size to the
Picker, once writing the frames it kept. The same recording gives
byte-identical outputs.

The sheets are for an AI to read, and what it can read is set by how big
the text is in the image it is shown. Claude shows an image at most 2000 px
on its long edge (a 4096 px sheet was shown at 2000). In tests on random
codes it read text shown 6.5 px or more high exactly, about half of it at
4.4 px and none at 3.4 px. So a sheet is at most 2000 px, and its tiles
show each logical pixel as at least MIN_TEXT_SCALE px (10 px UI text at
6.5 px or more): frames that don't fit one sheet that way go on several.

mpdecimate compares 8x8 blocks starting at x = 8 and stepping 4, so a change
in the first 8 columns, or in a last column or row the steps don't reach,
counts as no change. Padding each frame (8 left, 8 right, 8 below) before it
and cropping after puts every pixel inside a compared block. With hi=0 (a
block differs if its SAD > 0) it then drops exact duplicates only.
"""

import math
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
from collections import deque
from fractions import Fraction
from pathlib import Path
from typing import IO, NamedTuple

from gtk_widgets.lib import theme
from gtk_widgets.lib.parse import ParseError
from gtk_widgets.widgets.capture import record
from gtk_widgets.widgets.capture.parse import (
    framemd5_pts,
    framemd5_tb,
    parse_size,
    parse_span,
)

MIN_GAP = Fraction("0.2")  # s, the least time between two frames kept for the sheets
STATE_AREA = 30 * 30  # logical px changed since the last kept frame: a new state
BUSY_AREA = (
    60 * 60
)  # logical px changing within HOLD: the screen is busy (a pointer is less)
HOLD = Fraction("0.2")  # s the screen must hold a state for it to count
MOTION_STEP = 1  # s between frames kept while the screen never holds
SHEET_MAX_EDGE = 2000  # px, each edge of a sheet at most
MIN_TEXT_SCALE = 0.65  # px a tile shows for one logical px, at least
SWITCH_AREA = (
    10  # % of the frame changing at once: the screen switched (dialog, menu, page)
)
SWITCH_MERGE = 0.3  # s, switch frames at most this far apart are one switch (a fade)
SWITCH_LONGEST = (
    1  # s, a longer run of big changes is motion (scrolling, video), not a switch
)
DITHER = (
    "none"  # crispest on UI text and no worse on gradients (bayer, sierra2_4a tested)
)
FONT = "JetBrainsMono Nerd Font"
LABEL_PX = 14  # the time labels' font size (read exactly at 10 px in the tests)
GAP_PX = 8  # padding between tiles and around them

RAW = "raw.mkv"
GIF = "recording.gif"
SHEET = "sheet.png"  # the only sheet; with several, sheet-1.png, sheet-2.png, ...
FRAMES = "frames"
_PALETTE = "palette.png"

_PAD = "pad=iw+16:ih+8:8:0"
_UNPAD = "crop=iw-16:ih-8:8:0"
EXACT = f"{_PAD},mpdecimate=hi=0:lo=0:frac=0,{_UNPAD}"  # exact duplicates only
SIMILAR = f"{_PAD},mpdecimate,{_UNPAD}"  # near duplicates too (default thresholds)
_BITEXACT = ["-fflags", "+bitexact", "-flags:v", "+bitexact"]


_STDERR_LINES = 3  # of a failed ffmpeg's stderr, in the error
_QUARTER = 4  # the Picker's frames: a quarter of the width and of the height
_FRAME_QUEUE = 32  # quarter-size frames read ahead of the Picker
_OUTLINE = 2  # px a tile's outline adds to its width and height
_NO_SCALE = 1.0


class GifSize(NamedTuple):
    """A GIF made smaller than the recording: this size, at most this frame rate."""

    width: int
    height: int
    fps: int


# The smaller GIFs `capture gif --gif-only` offers: long edge at most, frame rate
GIF_LIMITS = ((1280, 15), (960, 12))


def gif_sizes(size: tuple[int, int]) -> list[GifSize]:
    """The GIFs a recording of this size can be made as: as recorded first,
    then each of GIF_LIMITS (shrunk, keeping the shape, only when it is
    bigger), without repeats."""
    w, h = size
    sizes = [GifSize(w, h, record.FPS)]
    for edge, fps in GIF_LIMITS:
        ratio = min(1.0, edge / max(w, h))
        smaller = GifSize(max(1, round(w * ratio)), max(1, round(h * ratio)), fps)
        if smaller not in sizes:
            sizes.append(smaller)
    return sizes


def raw_size(folder: str) -> tuple[int, int]:
    """The size of folder/raw.mkv. Raises ProcessError."""
    return _size(_raw(absolute(folder)))


class ProcessError(Exception):
    pass


class Result(NamedTuple):
    """What make_sheets() made: the distinct frames' count, the kept frames
    (file name, time) and the sheets' paths."""

    distinct: int
    frames: list[tuple[str, float]]
    sheets: list[str]


def _ffmpeg(args: list[str], what: str) -> str:
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", *args],
            capture_output=True,
            check=False,
        )
    except OSError as e:
        raise ProcessError(f"ffmpeg: {e}") from None
    if r.returncode:
        tail = r.stderr.decode(errors="replace").strip().splitlines()
        raise ProcessError(f"{what} failed: " + " / ".join(tail[-_STDERR_LINES:]))
    return r.stdout.decode()


def _span(raw: str) -> tuple[Fraction, Fraction]:
    """(first frame's time, end time) of the recording, in seconds, from its
    packets (no decoding)."""
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=time_base:packet=pts,duration",
                "-of",
                "compact=p=0:nk=0",
                raw,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as e:
        raise ProcessError(f"ffprobe: {e}") from None
    span = parse_span(r.stdout)
    if r.returncode or isinstance(span, ParseError):
        raise ProcessError(f"{raw} has no frames")
    return span


_QUANTISE = bytes(
    v >> 4 for v in range(256)
)  # 16 levels: small shading changes don't count


def changed(a: int, b: int, size: int) -> int:
    """How many of two quantised frames' size pixels differ (the frames as
    ints: XOR and counting zero bytes run in C)."""
    x = a ^ b
    return size - x.to_bytes(size, "big").count(0) if x else 0


_EPS = Fraction(1, 1000)


class Picker:
    """Chooses the sheets' frames as they stream in (quarter size, gray,
    quantised; see changed()), from the distinct frames' times.

    A frame is kept when it shows a new state: STATE_AREA logical px or more
    changed since the last kept frame, and the screen then holds (nothing
    changes by BUSY_AREA for HOLD s: a moving pointer doesn't count, a fade
    does), MIN_GAP after the last kept one. While the screen keeps changing
    for over SWITCH_LONGEST (scrolling, video, a battle) it takes one frame
    every MOTION_STEP. The frame just before each switch (SWITCH_AREA % of
    the region changing at once, after SWITCH_MERGE s without one) is always
    kept: a state's last look, which shows what was clicked. So is the first
    and the last frame. There is no cap: the tiles follow the content."""

    def __init__(self, size: int, scale: float) -> None:
        self.size = size
        unit = scale * scale / 16  # a quarter-size pixel is 16 / scale^2 logical px
        self.state = STATE_AREA * unit
        self.busy = BUSY_AREA * unit
        # (index, time, frame), waiting for HOLD s of what follows
        self.pending: deque[tuple[int, Fraction, int]] = deque()
        self.prev: int | None = None
        self.last_switch: Fraction | None = None
        self.busy_since: Fraction | None = None
        self.last: tuple[int, Fraction, int] | None = None  # the last kept one
        self.kept: list[int] = []
        self.before: set[int] = set()  # frames just before a switch
        self.count = 0

    def add(self, t: Fraction, frame: int) -> None:
        i = self.count
        self.count += 1
        if (
            self.prev is not None
            and changed(frame, self.prev, self.size) * 100 >= SWITCH_AREA * self.size
        ):
            if self.last_switch is None or t - self.last_switch > SWITCH_MERGE:
                self.before.add(i - 1)
            self.last_switch = t
        self.prev = frame
        self.pending.append((i, t, frame))
        while self.pending[0][1] + HOLD <= t:
            self._decide(*self.pending.popleft())

    def finish(self) -> tuple[list[int], set[int]]:
        """The kept frames' indices, and which of them come just before a switch."""
        while self.pending:
            last = self.pending[0][0] == self.count - 1
            self._decide(*self.pending.popleft())
            if last and self.kept[-1] != self.count - 1:
                self.kept.append(self.count - 1)
        return self.kept, self.before & set(self.kept)

    def _decide(self, i: int, t: Fraction, frame: int) -> None:
        holds = all(
            changed(frame, f, self.size) < self.busy
            for _, u, f in self.pending
            if u - t < HOLD
        )
        if holds:
            self.busy_since = None
        elif self.busy_since is None:
            self.busy_since = t
        busy_since = self.busy_since
        if self.last is None:
            self._keep(i, t, frame)
            return
        gap = t - self.last[1]
        if i in self.before:
            if gap >= _EPS:
                self._keep(i, t, frame)
            return
        if changed(frame, self.last[2], self.size) < self.state:
            return
        if holds:
            if gap >= MIN_GAP:
                self._keep(i, t, frame)
        elif (
            busy_since is not None
            and gap >= MOTION_STEP
            and t - busy_since >= SWITCH_LONGEST
        ):
            self._keep(i, t, frame)

    def _keep(self, i: int, t: Fraction, frame: int) -> None:
        self.kept.append(i)
        self.last = (i, t, frame)


def label(t: float | Fraction) -> str:
    return f"{t:06.3f}s"


BEFORE_SWITCH = "before switch"


def tile_label(
    index: int, count: int, t: float | Fraction, *, before_switch: bool = False
) -> str:
    """A tile's label: its place among all the sheets' tiles (so the sheets
    need no legend, and a missing one shows), its time, and whether the
    screen switches right after it (the pointer shows what was clicked)."""
    parts = [f"{index}/{count}", label(t), *([BEFORE_SWITCH] if before_switch else [])]
    return " · ".join(parts)


class _Grid(NamedTuple):
    cols: int
    rows: int
    scale: float
    tile_w: int
    tile_h: int
    cell_w: int
    cell_h: int
    width: int
    height: int


class Layout:
    """One sheet's geometry for count frames of w x h: cols x rows cells of
    cell_w x cell_h (the frame shrunk by scale to tile_w x tile_h, outlined,
    under a label strip of strip px), gap px between and around them, to
    width x height. Of the grids that fit max_edge, the one with the biggest
    tiles; ties (tiles at full size) go to the sheet closest to square, then
    to fewer empty cells. scale is 0 when none fits."""

    font = LABEL_PX
    strip = math.ceil(LABEL_PX * 1.5)
    gap = GAP_PX
    # "300/300 · 60.000s · before switch" in a monospace font, with room
    label_w = math.ceil(
        LABEL_PX * 0.62 * (len(tile_label(300, 300, 60, before_switch=True)) + 1)
    )

    def __init__(
        self, count: int, w: int, h: int, max_edge: int = SHEET_MAX_EDGE
    ) -> None:
        best: tuple[tuple[float, float, int], _Grid] | None = None
        for cols in range(1, count + 1):
            rows = math.ceil(count / cols)
            room_w = (max_edge - (cols + 1) * self.gap) // cols
            room_h = (max_edge - (rows + 1) * self.gap) // rows - self.strip
            if room_w < self.label_w or room_h <= _OUTLINE:
                continue
            scale = min(_NO_SCALE, (room_w - _OUTLINE) / w, (room_h - _OUTLINE) / h)
            grid = self._grid(cols, rows, scale, w, h)
            key = (
                -grid.scale,
                abs(math.log(grid.width / grid.height)),
                cols * rows - count,
            )
            if best is None or key < best[0]:
                best = (key, grid)
        grid = best[1] if best is not None else self._grid(1, count, 0.0, w, h)
        self.cols, self.rows, self.scale = grid.cols, grid.rows, grid.scale
        self.tile_w, self.tile_h = grid.tile_w, grid.tile_h
        self.cell_w, self.cell_h = grid.cell_w, grid.cell_h
        self.width, self.height = grid.width, grid.height

    def _grid(self, cols: int, rows: int, scale: float, w: int, h: int) -> _Grid:
        # At least 1 px, and never past the room: floor, not round
        tile_w = max(1, math.floor(w * scale))
        tile_h = max(1, math.floor(h * scale))
        cell_w = max(tile_w + _OUTLINE, self.label_w)
        cell_h = tile_h + _OUTLINE + self.strip
        return _Grid(
            cols,
            rows,
            scale,
            tile_w,
            tile_h,
            cell_w,
            cell_h,
            cols * cell_w + (cols + 1) * self.gap,
            rows * cell_h + (rows + 1) * self.gap,
        )


def split(
    count: int, w: int, h: int, min_scale: float, max_edge: int = SHEET_MAX_EDGE
) -> list[int]:
    """How many of count frames of w x h go on each sheet: as few sheets as
    keep the tiles at min_scale or bigger (one frame a sheet at the least),
    the frames spread evenly, earlier sheets taking the odd ones."""
    for k in range(1, count + 1):
        if (
            k == count
            or Layout(math.ceil(count / k), w, h, max_edge).scale >= min_scale
        ):
            return [count // k + (i < count % k) for i in range(k)]
    return []


def sheet_names(n: int) -> list[str]:
    """The file names of n sheets."""
    if n == 1:
        return [SHEET]
    stem, ext = Path(SHEET).stem, Path(SHEET).suffix
    return [f"{stem}-{i}{ext}" for i in range(1, n + 1)]


def frame_name(index: int, t: Fraction) -> str:
    """frames/ file name: 1-based index and time, e.g. 0001-00.000s.png."""
    return f"{index:04d}-{label(t)}.png"


def _clean(folder: Path, *, gif: bool = True, sheets: bool = True) -> None:
    """Remove what an earlier run left: the GIF, the sheets and frames/."""
    stem, ext = Path(SHEET).stem, Path(SHEET).suffix
    for entry in folder.iterdir():
        name = entry.name
        if (gif and name in {GIF, _PALETTE}) or (
            sheets
            and (name == SHEET or (name.startswith(stem + "-") and name.endswith(ext)))
        ):
            entry.unlink()
    if sheets:
        shutil.rmtree(folder / FRAMES, ignore_errors=True)


def absolute(folder: str) -> Path:
    """folder as an absolute, normalised path (os.path.abspath, which pathlib
    has no twin of: resolve() also follows symlinks)."""
    return Path(os.path.normpath(Path(folder).absolute()))


def process(
    folder: str, scale: float = 1, colors: dict[str, str] | None = None
) -> Result:
    """make_gif(), then make_sheets(); returns make_sheets()'s result."""
    make_gif(folder)
    return make_sheets(folder, scale, colors)


def make_gif(folder: str, size: GifSize | None = None) -> str:
    """Turn folder/raw.mkv into folder/recording.gif (every frame, exact
    duplicates merged; with size, shrunk to it and at its frame rate).
    Returns its path. Raises ProcessError."""
    where = absolute(folder)
    shrink = (
        f"fps={size.fps},scale={size.width}:{size.height}:flags=area,"
        if size is not None
        else ""
    )
    raw = _raw(where)
    _clean(where, sheets=False)
    t0, end = _span(raw)
    palette = where / _PALETTE
    gif = str(where / GIF)
    try:
        _ffmpeg(
            [
                "-i",
                raw,
                "-vf",
                f"{shrink}{EXACT},palettegen=stats_mode=diff",
                *_BITEXACT,
                "-frames:v",
                "1",
                "-update",
                "1",
                str(palette),
            ],
            "making the GIF's palette",
        )
        _ffmpeg(
            [
                "-i",
                raw,
                "-i",
                str(palette),
                "-filter_complex",
                (
                    f"[0:v]{shrink}{EXACT}[g];"
                    f"[g][1:v]paletteuse=dither={DITHER}:diff_mode=rectangle"
                ),
                "-fps_mode",
                "passthrough",
                "-loop",
                "0",
                *_BITEXACT,
                gif,
            ],
            "writing the GIF",
        )
    finally:
        if palette.exists():
            palette.unlink()
    set_duration(gif, end - t0)
    return gif


def make_sheets(
    folder: str, scale: float = 1, colors: dict[str, str] | None = None
) -> Result:
    """Turn folder/raw.mkv, recorded on an output of this scale, into the
    sheets' frames (see Picker) and the sheets, then delete raw.mkv. Returns
    a Result. Raises ProcessError; raw.mkv is kept then."""
    where = absolute(folder)
    raw = _raw(where)
    colors = colors or theme.colors()
    _clean(where, gif=False)
    t0 = _span(raw)[0]
    w, h = _size(raw)

    # 1: the frames that differ, streamed to the Picker at a quarter size
    stamps, kept, before = _analyse(raw, w, h, scale)
    times = [t - t0 for t in stamps]

    # 2: the kept frames
    frames = where / FRAMES
    frames.mkdir(parents=True)
    select = "+".join(f"eq(n,{i})" for i in kept)
    _ffmpeg(
        [
            "-i",
            raw,
            "-vf",
            f"{SIMILAR},select='{select}'",
            "-fps_mode",
            "passthrough",
            *_BITEXACT,
            "-start_number",
            "1",
            str(frames / "%04d.png"),
        ],
        "writing the frames",
    )
    names: list[tuple[str, Fraction]] = []
    tiles: list[tuple[str, str]] = []
    for n, i in enumerate(kept, 1):
        name = frame_name(n, times[i])
        (frames / f"{n:04d}.png").rename(frames / name)
        names.append((name, times[i]))
        tiles.append(
            (name, tile_label(n, len(kept), times[i], before_switch=i in before))
        )

    # 3: the sheets
    counts = split(len(names), w, h, min(_NO_SCALE, MIN_TEXT_SCALE / scale))
    sheets: list[str] = []
    first = 0
    for name, count in zip(sheet_names(len(counts)), counts, strict=True):
        sheets.append(str(where / name))
        sheet(frames, tiles[first : first + count], (w, h), sheets[-1], colors)
        first += count
    Path(raw).unlink()
    return Result(len(times), [(n, float(t)) for n, t in names], sheets)


def _raw(folder: Path) -> str:
    raw = folder / RAW
    if not raw.is_file():
        raise ProcessError(f"{raw} is missing")
    return str(raw)


def _start_analysis(
    raw: str, quarter: tuple[int, int], times_w: int, err: IO[bytes]
) -> subprocess.Popen[bytes]:
    """ffmpeg sending the distinct frames, gray at quarter size, on stdout
    and their framemd5 listing on times_w."""
    qw, qh = quarter
    return subprocess.Popen(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostdin",
            "-v",
            "error",
            "-i",
            raw,
            "-filter_complex",
            f"[0:v]{SIMILAR},split[s][q];[q]scale={qw}:{qh}:flags=area,format=gray[g]",
            "-map",
            "[s]",
            "-fps_mode",
            "passthrough",
            "-flush_packets",
            "1",
            "-f",
            "framemd5",
            f"pipe:{times_w}",
            "-map",
            "[g]",
            "-fps_mode",
            "passthrough",
            "-f",
            "rawvideo",
            "pipe:1",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=err,
        pass_fds=(times_w,),
    )


# Each reader ends its queue with None even when it fails, so _analyse()
# never waits for a reader that is gone


def _read_times(fd: int, times: queue.SimpleQueue[Fraction | None]) -> None:
    """The framemd5 listing's frame times, in seconds."""
    tb: Fraction | None = None
    try:
        with os.fdopen(fd) as f:
            for line in f:
                found = framemd5_tb(line)
                if isinstance(found, Fraction):
                    tb = found
                    continue
                pts = framemd5_pts(line)
                if isinstance(found, ParseError) or isinstance(pts, ParseError):
                    break
                if pts is not None and tb is not None:
                    times.put(pts * tb)
    finally:
        times.put(None)


def _read_frames(stdout: IO[bytes], size: int, frames: queue.Queue[int | None]) -> None:
    """The quarter-size frames, quantised, as ints (see changed())."""
    try:
        while len(buf := stdout.read(size)) == size:
            frames.put(int.from_bytes(buf.translate(_QUANTISE), "big"))
    finally:
        frames.put(None)


def _analyse(
    raw: str, w: int, h: int, scale: float
) -> tuple[list[Fraction], list[int], set[int]]:
    """One decode, streamed to the Picker: the distinct frames at a quarter
    size on stdout and their times (a framemd5 listing) on a second pipe,
    each drained by its own thread so ffmpeg never waits on either.
    Returns (times, kept indices, those just before a switch)."""
    qw, qh = -(-w // _QUARTER), -(-h // _QUARTER)
    size = qw * qh
    picker = Picker(size, scale)
    times_r, times_w = os.pipe()
    with tempfile.TemporaryFile() as err:
        try:
            proc = _start_analysis(raw, (qw, qh), times_w, err)
        except OSError as e:
            os.close(times_r)
            raise ProcessError(f"ffmpeg: {e}") from None
        finally:
            os.close(times_w)
        stdout = proc.stdout
        if stdout is None:  # never: stdout is a pipe
            raise RuntimeError("ffmpeg has no stdout pipe")
        times: queue.SimpleQueue[Fraction | None] = queue.SimpleQueue()
        frames: queue.Queue[int | None] = queue.Queue(maxsize=_FRAME_QUEUE)
        readers = [
            threading.Thread(target=_read_times, args=(times_r, times), daemon=True),
            threading.Thread(
                target=_read_frames, args=(stdout, size, frames), daemon=True
            ),
        ]
        for r in readers:
            r.start()
        stamps: list[Fraction] = []
        while (frame := frames.get()) is not None:
            t = times.get()
            if t is None:  # the times ran out: let ffmpeg finish
                while frames.get() is not None:
                    pass
                break
            stamps.append(t)
            picker.add(t, frame)
        proc.wait()
        for r in readers:
            r.join()
        stdout.close()
        if proc.returncode:
            err.seek(0)
            tail = err.read().decode(errors="replace").strip().splitlines()
            raise ProcessError(
                "reading the recording failed: " + " / ".join(tail[-_STDERR_LINES:])
            )
    if not stamps:
        raise ProcessError("the recording has no frames")
    kept, before = picker.finish()
    return stamps, kept, before


def sheet(
    frames: Path,
    tiles: list[tuple[str, str]],
    size: tuple[int, int],
    path: str,
    colors: dict[str, str],
) -> None:
    """Tile frames/<name> for each (name, label) in tiles, each w x h (size),
    into the sheet at path: each shrunk by the Layout's scale (area average),
    outlined (a recording of a themed app has the sheet's background) and
    under a strip with its label (see tile_label())."""
    lay = Layout(len(tiles), *size)
    base, fg, line = ("0x" + colors[k] for k in ("BASE", "TEXT", "SURFACE1"))
    shrink = (
        f"scale={lay.tile_w}:{lay.tile_h}:flags=area,"
        if (lay.tile_w, lay.tile_h) != tuple(size)
        else ""
    )
    inputs: list[str] = []
    chains: list[str] = []
    for k, (name, text) in enumerate(tiles):
        inputs += ["-i", str(frames / name)]
        chains.append(
            f"[{k}:v]format=rgb24,{shrink}pad=iw+2:ih+2:1:1:color={line},"
            f"pad={lay.cell_w}:{lay.cell_h}:0:{lay.strip}:color={base},"
            f"drawtext=font='{FONT}':text='{text}':fontcolor={fg}:"
            f"fontsize={lay.font}:x=0:y=({lay.strip}-th)/2[v{k}]"
        )
    graph = ";".join(chains) + ";" + "".join(f"[v{k}]" for k in range(len(tiles)))
    graph += (
        f"concat=n={len(tiles)}:v=1:a=0,"
        f"tile={lay.cols}x{lay.rows}:padding={lay.gap}:margin={lay.gap}:color={base}"
    )
    _ffmpeg(
        [
            *inputs,
            "-filter_complex",
            graph,
            *_BITEXACT,
            "-frames:v",
            "1",
            "-update",
            "1",
            path,
        ],
        "making the sheet",
    )


def _size(path: str) -> tuple[int, int]:
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0",
            path,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    size = parse_size(r.stdout)
    if isinstance(size, ParseError):
        raise ProcessError(f"cannot read {path}")
    return size


_GIF87, _GIF89 = b"GIF87a", b"GIF89a"
_SCREEN_PACKED = 10  # the logical screen descriptor's packed byte
_SCREEN_END = 13  # header and logical screen descriptor
_HAS_TABLE = 0x80  # a packed byte's colour table flag
_TABLE_SIZE = 7  # a packed byte's colour table size bits
_TRAILER, _EXTENSION, _IMAGE = 0x3B, 0x21, 0x2C
_GRAPHIC_CONTROL = 0xF9  # the extension label of a frame's delay
_MAX_DELAY = 0xFFFF  # cs, a delay's 16 bits
_WITH_SCALE = 2  # main's arguments: DIR and SCALE


def _delay_offsets(data: bytes | bytearray) -> list[int | None]:
    """Offsets of each image's delay field (in its Graphic Control Extension)."""
    if not data.startswith((_GIF87, _GIF89)):
        raise ProcessError("not a GIF")
    p = _SCREEN_END
    if data[_SCREEN_PACKED] & _HAS_TABLE:
        p += 3 << ((data[_SCREEN_PACKED] & _TABLE_SIZE) + 1)
    delays: list[int | None] = []
    pending: int | None = None
    while p < len(data):
        b = data[p]
        p += 1
        if b == _TRAILER:
            return delays
        if b == _EXTENSION:  # label, then sub-blocks
            if data[p] == _GRAPHIC_CONTROL:
                pending = p + 3  # label, size 4, packed byte, then the delay
            p += 1
            while data[p]:
                p += data[p] + 1
            p += 1
        elif b == _IMAGE:  # image descriptor, local colour table, LZW data
            packed = data[p + 8]
            p += 9
            if packed & _HAS_TABLE:
                p += 3 << ((packed & _TABLE_SIZE) + 1)
            p += 1
            while data[p]:
                p += data[p] + 1
            p += 1
            delays.append(pending)
            pending = None
        else:
            raise ProcessError(f"unexpected GIF block 0x{b:02x}")
    raise ProcessError("truncated GIF")


def set_duration(path: str, seconds: Fraction) -> None:
    """Give the GIF's last frame the rest of the recording. ffmpeg gives it
    one frame's time, so a still end (exact duplicates, dropped) would be
    cut short; its delays otherwise add up to the recording without drift."""
    with Path(path).open("r+b") as f:
        data = bytearray(f.read())
        offsets = _delay_offsets(data)
        end = offsets[-1] if offsets else None
        if end is None:
            return
        before = sum(
            int.from_bytes(data[o : o + 2], "little")
            for o in offsets[:-1]
            if o is not None
        )
        last = round(Fraction(seconds) * 100) - before
        if last < 1:
            return
        data[end : end + 2] = min(last, _MAX_DELAY).to_bytes(2, "little")
        f.seek(0)
        f.write(data)


def main(argv: list[str]) -> int:
    try:
        scale = float(argv[1]) if len(argv) == _WITH_SCALE else 1
    except ValueError:
        scale = 0
    if (
        len(argv) not in {1, _WITH_SCALE}
        or argv[0] in {"-h", "--help"}
        or not scale > 0
    ):
        print((__doc__ or "").strip(), file=sys.stderr)
        return 2
    try:
        process(argv[0], scale)
    except (ProcessError, OSError) as e:
        print(f"capture: {e}", file=sys.stderr)
        return 2
    print(absolute(argv[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
