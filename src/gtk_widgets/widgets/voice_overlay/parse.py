"""The voice tool's files (state.json, live.jsonl) and the overlay's saved
position: models and parsers (stdlib)."""

from dataclasses import dataclass
from typing import Literal

from gtk_widgets.lib.parse import (
    ParseError,
    as_bool,
    as_int,
    as_str,
    as_str_or_none,
    is_object,
)

type Phase = Literal["idle", "recording", "transcribing", "error"]
type TargetKind = Literal["window", "tmux", "command"]
# how voice handed the text over at the end of a dictation
type Delivery = Literal["pasted", "sent", "copied"]


@dataclass(slots=True, frozen=True)
class Target:
    kind: TargetKind
    label: str
    locked: bool = False  # the user locked it: dictations go there, whatever has focus


@dataclass(slots=True, frozen=True)
class Notice:
    """A short message without a state change, such as a lock toggled."""

    text: str
    at: int  # epoch milliseconds; a new notice has a larger one


@dataclass(slots=True, frozen=True)
class VoiceState:
    """state.json, as voice-status writes it."""

    state: Phase
    since: int  # epoch seconds the state began
    pid: int  # the dictation's process; 0: none
    detail: str
    muted: bool
    target: Target | None
    delivered: Delivery | None = None  # on the idle write that ends a dictation
    notice: Notice | None = None


@dataclass(slots=True, frozen=True)
class Partial:
    text: str
    chunk: int | None = None  # None: a voice that doesn't number its chunks


@dataclass(slots=True, frozen=True)
class Final:
    text: str  # "": voice dropped the chunk (silence, a failed pass)
    chunk: int | None = None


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
        as_bool(data.get("locked", False), ".target.locked"),
    ):
        case (
            ("window" | "tmux" | "command") as kind,
            str() as label,
            bool() as locked,
        ):
            return Target(kind, label, locked)
        case (
            (ParseError() as e, _, _)
            | (_, ParseError() as e, _)
            | (_, _, ParseError() as e)
        ):
            return e
        case _:
            return ParseError(".target.kind: not window, tmux or command")


def _parse_delivered(data: object) -> Delivery | ParseError | None:
    match as_str_or_none(data, ".delivered"):
        case ("pasted" | "sent" | "copied") as delivered:
            return delivered
        case None:
            return None
        case ParseError() as e:
            return e
        case _:
            return ParseError(".delivered: not pasted, sent or copied")


def _parse_notice(data: object) -> Notice | ParseError | None:
    if data is None:
        return None
    if not is_object(data):
        return ParseError(".notice: not an object")
    match (
        as_str(data.get("text"), ".notice.text"),
        as_int(data.get("at"), ".notice.at"),
    ):
        case (str() as text, int() as at):
            return Notice(text, at)
        case (ParseError() as e, _) | (_, ParseError() as e):
            return e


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
        _parse_delivered(data.get("delivered")),
        _parse_notice(data.get("notice")),
    ):
        case (
            ("idle" | "recording" | "transcribing" | "error") as state,
            int() as since,
            int() as pid,
            str() as detail,
            bool() as muted,
            (Target() | None) as target,
            (("pasted" | "sent" | "copied") | None) as delivered,
            (Notice() | None) as notice,
        ):
            return VoiceState(
                state, since, pid, detail, muted, target, delivered, notice
            )
        case fields:
            return next(
                (f for f in fields if isinstance(f, ParseError)),
                ParseError(".state: not idle, recording, transcribing or error"),
            )


def parse_event(data: object) -> Partial | Final | ParseError:
    """One line of live.jsonl: {"type": "partial"|"final", "chunk": N,
    "text": ...}."""
    if not is_object(data):
        return ParseError("not an object")
    chunk = data.get("chunk")
    match (
        as_str(data.get("type"), ".type"),
        as_str(data.get("text"), ".text"),
        None if chunk is None else as_int(chunk, ".chunk"),
    ):
        case ("partial", str() as text, (int() | None) as chunk):
            return Partial(text, chunk)
        case ("final", str() as text, (int() | None) as chunk):
            return Final(text, chunk)
        case (
            (ParseError() as e, _, _)
            | (_, ParseError() as e, _)
            | (_, _, ParseError() as e)
        ):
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
