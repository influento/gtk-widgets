"""The voice tool's files (state.json, live.jsonl) and the overlay's saved
position: models and parsers (stdlib)."""

from dataclasses import dataclass
from typing import Literal

from gtk_widgets.lib.parse import (
    ParseError,
    as_bool,
    as_int,
    as_str,
    is_object,
)

type Phase = Literal["idle", "recording", "transcribing", "error"]
type TargetKind = Literal["window", "tmux", "command"]


@dataclass(slots=True, frozen=True)
class Target:
    kind: TargetKind
    label: str


@dataclass(slots=True, frozen=True)
class VoiceState:
    """state.json, as voice-status writes it."""

    state: Phase
    since: int  # epoch seconds the state began
    pid: int  # the dictation's process; 0: none
    detail: str
    muted: bool
    target: Target | None


@dataclass(slots=True, frozen=True)
class Partial:
    text: str


@dataclass(slots=True, frozen=True)
class Final:
    text: str


@dataclass(slots=True, frozen=True)
class Position:
    """Where the user dragged the overlay: its margins from the output's
    left and bottom edges, in logical px."""

    left: int
    bottom: int


def _parse_target(data: object) -> Target | ParseError | None:
    if data is None:
        return None
    if not is_object(data):
        return ParseError(".target: not an object")
    match (
        as_str(data.get("kind"), ".target.kind"),
        as_str(data.get("label"), ".target.label"),
    ):
        case (("window" | "tmux" | "command") as kind, str() as label):
            return Target(kind, label)
        case (ParseError() as e, _) | (_, ParseError() as e):
            return e
        case _:
            return ParseError(".target.kind: not window, tmux or command")


def parse_state(data: object) -> VoiceState | ParseError:
    if not is_object(data):
        return ParseError("not an object")
    match (
        as_str(data.get("state"), ".state"),
        as_int(data.get("since", 0), ".since"),
        as_int(data.get("pid", 0), ".pid"),
        as_str(data.get("detail", ""), ".detail"),
        as_bool(data.get("muted", False), ".muted"),
        _parse_target(data.get("target")),
    ):
        case (
            ("idle" | "recording" | "transcribing" | "error") as state,
            int() as since,
            int() as pid,
            str() as detail,
            bool() as muted,
            (Target() | None) as target,
        ):
            return VoiceState(state, since, pid, detail, muted, target)
        case fields:
            return next(
                (f for f in fields if isinstance(f, ParseError)),
                ParseError(".state: not idle, recording, transcribing or error"),
            )


def parse_event(data: object) -> Partial | Final | ParseError:
    """One line of live.jsonl: {"type": "partial"|"final", "text": ...}."""
    if not is_object(data):
        return ParseError("not an object")
    match (as_str(data.get("type"), ".type"), as_str(data.get("text"), ".text")):
        case ("partial", str() as text):
            return Partial(text)
        case ("final", str() as text):
            return Final(text)
        case (ParseError() as e, _) | (_, ParseError() as e):
            return e
        case _:
            return ParseError(".type: not partial or final")


def parse_position(data: object) -> Position | ParseError:
    if not is_object(data):
        return ParseError("not an object")
    match (as_int(data.get("left"), ".left"), as_int(data.get("bottom"), ".bottom")):
        case (int() as left, int() as bottom):
            return Position(left, bottom)
        case (ParseError() as e, _) | (_, ParseError() as e):
            return e
