"""Unit tests for the Voice popup's `voice-status summary` JSON parser."""

from gtk_widgets.lib.parse import ParseError
from gtk_widgets.widgets.voice.parse import (
    DictationInfo,
    DictationTarget,
    LastAgent,
    TtsInfo,
    VoiceSummary,
    parse_summary,
)


def test_parse_full_summary() -> None:
    parsed = parse_summary(
        {
            "dictation": {
                "state": "recording",
                "muted": False,
                "target": {"kind": "tmux", "label": "voice-agy", "locked": True},
            },
            "audio_mode": True,
            "dnd": False,
            "tts": {"muted": False, "speaking": True},
            "last_agent": {
                "window": "voice-agy",
                "pane": "%12",
                "state": "needs-you",
                "updated_at": 1797290500,
            },
        }
    )
    assert parsed == VoiceSummary(
        dictation=DictationInfo(
            state="recording",
            muted=False,
            target=DictationTarget(kind="tmux", label="voice-agy", locked=True),
        ),
        audio_mode=True,
        dnd=False,
        tts=TtsInfo(muted=False, speaking=True),
        last_agent=LastAgent(
            window="voice-agy",
            pane="%12",
            state="needs-you",
            updated_at=1797290500,
        ),
    )


def test_parse_idle_summary_with_nulls() -> None:
    parsed = parse_summary(
        {
            "dictation": {"state": "idle", "muted": False, "target": None},
            "audio_mode": False,
            "dnd": False,
            "tts": {"muted": True, "speaking": False},
            "last_agent": None,
        }
    )
    assert parsed == VoiceSummary(
        dictation=DictationInfo(state="idle", muted=False, target=None),
        audio_mode=False,
        dnd=False,
        tts=TtsInfo(muted=True, speaking=False),
        last_agent=None,
    )


def test_parse_rejects_bad_types() -> None:
    assert isinstance(parse_summary("not-an-object"), ParseError)
    assert isinstance(
        parse_summary(
            {
                "dictation": {"state": "idle", "muted": False, "target": None},
                "audio_mode": "yes",
                "dnd": False,
                "tts": {"muted": False, "speaking": False},
                "last_agent": None,
            }
        ),
        ParseError,
    )
    assert isinstance(
        parse_summary(
            {
                "dictation": {"state": "idle", "muted": False, "target": None},
                "audio_mode": False,
                "dnd": False,
                "tts": {"muted": False, "speaking": False},
                "last_agent": {
                    "window": "w",
                    "pane": "%1",
                    "state": "idle",
                    "updated_at": True,
                },
            }
        ),
        ParseError,
    )
