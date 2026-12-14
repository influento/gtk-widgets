"""The voice tool's live files and the overlay's saved position (stdlib)."""

import json
import os
from dataclasses import dataclass
from pathlib import Path

from gtk_widgets.lib.files import replace_text
from gtk_widgets.lib.parse import ParseError
from gtk_widgets.widgets.voice_overlay.parse import (
    Final,
    Partial,
    Position,
    VoiceState,
    parse_event,
    parse_position,
    parse_state,
)

VOICE_DIR = (
    Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}") / "voice"
)
STATE_NAME = "state.json"
STREAM_NAME = "live.jsonl"
POSITION_FILE = (
    Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    / "gtk-widgets/voice-overlay.json"
)


def read_state(voice_dir: Path) -> VoiceState | ParseError:
    """state.json; a missing or half-written file reads as a ParseError."""
    try:
        return parse_state(json.loads((voice_dir / STATE_NAME).read_text()))
    except (OSError, ValueError) as e:
        return ParseError(str(e))


@dataclass(slots=True)
class Transcript:
    """Final text so far, and the latest partial after it."""

    committed: str = ""
    draft: str = ""

    def apply(self, event: Partial | Final) -> None:
        match event:
            case Partial(text):
                self.draft = text
            case Final(text):
                self.committed = f"{self.committed} {text}".strip()
                self.draft = ""


class StreamTail:
    """Reads the lines appended to live.jsonl since the last read. A file that
    shrank was truncated for a new recording: it is read from the start."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._offset = 0
        self._rest = b""

    def rewind(self) -> None:
        self._offset, self._rest = 0, b""

    def read(self) -> tuple[bool, list[Partial | Final]]:
        """(truncated, the new events); bad lines are skipped."""
        try:
            with self._path.open("rb") as f:
                size = os.fstat(f.fileno()).st_size
                truncated = size < self._offset
                if truncated:
                    self.rewind()
                _ = f.seek(self._offset)
                data = f.read()
        except FileNotFoundError:
            return False, []
        self._offset += len(data)
        *lines, self._rest = (self._rest + data).split(b"\n")
        events: list[Partial | Final] = []
        for line in lines:
            try:
                parsed = parse_event(json.loads(line))
            except ValueError:
                continue
            if not isinstance(parsed, ParseError):
                events.append(parsed)
        return truncated, events


def load_position(path: Path) -> Position | None:
    """The dragged position, or None for the default (bottom-centre)."""
    try:
        parsed = parse_position(json.loads(path.read_text()))
    except OSError, ValueError:
        return None
    return None if isinstance(parsed, ParseError) else parsed


def save_position(path: Path, position: Position) -> None:
    _ = replace_text(
        path,
        json.dumps({"left": position.left, "bottom": position.bottom}) + "\n",
    )
