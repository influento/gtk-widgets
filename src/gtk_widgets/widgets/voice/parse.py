"""Parser for `voice-status summary` JSON output."""

from dataclasses import dataclass

from gtk_widgets.lib.parse import (
    ParseError,
    as_bool,
    as_int,
    as_str,
    is_object,
)


@dataclass(slots=True, frozen=True)
class DictationTarget:
    kind: str
    label: str
    locked: bool = False


@dataclass(slots=True, frozen=True)
class DictationInfo:
    state: str
    muted: bool
    target: DictationTarget | None


@dataclass(slots=True, frozen=True)
class TtsInfo:
    muted: bool
    speaking: bool


@dataclass(slots=True, frozen=True)
class LastAgent:
    window: str
    pane: str
    state: str
    updated_at: int


@dataclass(slots=True, frozen=True)
class VoiceSummary:
    dictation: DictationInfo
    audio_mode: bool
    dnd: bool
    tts: TtsInfo
    last_agent: LastAgent | None


def _parse_target(data: object) -> DictationTarget | ParseError | None:
    if data is None:
        return None
    if not is_object(data):
        return ParseError(".dictation.target: not an object")
    match (
        as_str(data.get("kind", ""), ".dictation.target.kind"),
        as_str(data.get("label"), ".dictation.target.label"),
        as_bool(data.get("locked", False), ".dictation.target.locked"),
    ):
        case (str() as kind, str() as label, bool() as locked):
            return DictationTarget(kind, label, locked)
        case (
            (ParseError() as e, _, _)
            | (_, ParseError() as e, _)
            | (_, _, ParseError() as e)
        ):
            return e


def _parse_dictation(data: object) -> DictationInfo | ParseError:
    if not is_object(data):
        return ParseError(".dictation: not an object")
    match (
        as_str(data.get("state"), ".dictation.state"),
        as_bool(data.get("muted", False), ".dictation.muted"),
        _parse_target(data.get("target")),
    ):
        case (str() as state, bool() as muted, (DictationTarget() | None) as target):
            return DictationInfo(state, muted, target)
        case (
            (ParseError() as e, _, _)
            | (_, ParseError() as e, _)
            | (_, _, ParseError() as e)
        ):
            return e


def _parse_tts(data: object) -> TtsInfo | ParseError:
    if not is_object(data):
        return ParseError(".tts: not an object")
    match (
        as_bool(data.get("muted", False), ".tts.muted"),
        as_bool(data.get("speaking", False), ".tts.speaking"),
    ):
        case (bool() as muted, bool() as speaking):
            return TtsInfo(muted, speaking)
        case (ParseError() as e, _) | (_, ParseError() as e):
            return e


def _parse_last_agent(data: object) -> LastAgent | ParseError | None:
    if data is None:
        return None
    if not is_object(data):
        return ParseError(".last_agent: not an object")
    match (
        as_str(data.get("window"), ".last_agent.window"),
        as_str(data.get("pane", ""), ".last_agent.pane"),
        as_str(data.get("state", ""), ".last_agent.state"),
        as_int(data.get("updated_at", 0), ".last_agent.updated_at"),
    ):
        case (str() as window, str() as pane, str() as state, int() as updated_at):
            return LastAgent(window, pane, state, updated_at)
        case fields:
            return next(
                (f for f in fields if isinstance(f, ParseError)),
                ParseError(".last_agent: invalid"),
            )


def parse_summary(data: object) -> VoiceSummary | ParseError:
    if not is_object(data):
        return ParseError("not an object")
    match (
        _parse_dictation(data.get("dictation")),
        as_bool(data.get("audio_mode", False), ".audio_mode"),
        as_bool(data.get("dnd", False), ".dnd"),
        _parse_tts(data.get("tts")),
        _parse_last_agent(data.get("last_agent")),
    ):
        case (
            DictationInfo() as dictation,
            bool() as audio_mode,
            bool() as dnd,
            TtsInfo() as tts,
            (LastAgent() | None) as last_agent,
        ):
            return VoiceSummary(dictation, audio_mode, dnd, tts, last_agent)
        case fields:
            return next(
                (f for f in fields if isinstance(f, ParseError)),
                ParseError("invalid voice summary"),
            )
