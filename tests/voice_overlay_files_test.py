"""voice-overlay's reading of the voice tool's files: state.json, the
live.jsonl stream, and its own saved place.

  uv run pytest -c pytest.toml tests/voice_overlay_files_test.py
"""

import json
from collections.abc import Mapping
from pathlib import Path

from gtk_widgets.lib.parse import ParseError
from gtk_widgets.widgets.voice_overlay.live import (
    StreamTail,
    Transcript,
    load_position,
    read_state,
    save_position,
)
from gtk_widgets.widgets.voice_overlay.parse import (
    Final,
    Notice,
    Partial,
    Position,
    Target,
    VoiceState,
)

# a value in state.json, as voice-status writes it
type Field = str | int | bool | Mapping[str, str | int | bool] | None


def _write_state(voice_dir: Path, data: Mapping[str, Field]) -> None:
    _ = (voice_dir / "state.json").write_text(json.dumps(data))


def test_state_with_a_target_reads_kind_and_label(tmp_path: Path) -> None:
    _write_state(
        tmp_path,
        {
            "state": "recording",
            "since": 1797273915,
            "pid": 12345,
            "detail": "Recording…",
            "muted": False,
            "target": {"kind": "tmux", "label": "voice-claude", "id": "x"},
        },
    )
    assert read_state(tmp_path) == VoiceState(
        state="recording",
        since=1797273915,
        pid=12345,
        detail="Recording…",
        muted=False,
        target=Target("tmux", "voice-claude"),
    )


def test_idle_state_without_a_target_reads_none(tmp_path: Path) -> None:
    _write_state(
        tmp_path,
        {
            "state": "idle",
            "since": 0,
            "pid": 0,
            "detail": "",
            "muted": False,
            "target": None,
        },
    )
    assert read_state(tmp_path) == VoiceState(
        state="idle", since=0, pid=0, detail="", muted=False, target=None
    )


def test_lock_delivery_and_notice_are_read(tmp_path: Path) -> None:
    _write_state(
        tmp_path,
        {
            "state": "idle",
            "since": 5,
            "pid": 0,
            "detail": "",
            "muted": False,
            "target": {
                "kind": "tmux",
                "label": "voice-claude",
                "id": "%1",
                "locked": True,
            },
            "delivered": "sent",
            "notice": {"text": "Unlocked", "at": 1797290500123},
        },
    )
    assert read_state(tmp_path) == VoiceState(
        state="idle",
        since=5,
        pid=0,
        detail="",
        muted=False,
        target=Target("tmux", "voice-claude", locked=True),
        delivered="sent",
        notice=Notice("Unlocked", 1797290500123),
    )


def test_unknown_delivery_or_a_notice_without_time_is_an_error(tmp_path: Path) -> None:
    base: dict[str, Field] = {
        "state": "idle",
        "since": 0,
        "pid": 0,
        "detail": "",
        "muted": False,
    }
    _write_state(tmp_path, base | {"delivered": "typed"})
    assert isinstance(read_state(tmp_path), ParseError)
    _write_state(tmp_path, base | {"notice": {"text": "Unlocked"}})
    assert isinstance(read_state(tmp_path), ParseError)


def test_unknown_state_missing_file_and_half_written_file_are_errors(
    tmp_path: Path,
) -> None:
    assert isinstance(read_state(tmp_path), ParseError)
    _ = (tmp_path / "state.json").write_text('{"state": "recor')
    assert isinstance(read_state(tmp_path), ParseError)
    _write_state(tmp_path, {"state": "paused"})
    assert isinstance(read_state(tmp_path), ParseError)


def test_partial_replaces_the_draft_and_final_joins_the_text() -> None:
    t = Transcript()
    t.apply(Partial("обсуждаем Claude"))
    t.apply(Partial("обсуждаем Claude Code"))
    assert (t.committed, t.draft) == ("", "обсуждаем Claude Code")
    t.apply(Final("Обсуждаем Claude Code."))
    t.apply(Partial("и tmux"))
    assert (t.committed, t.draft) == ("Обсуждаем Claude Code.", "и tmux")
    t.apply(Final("И tmux."))
    assert (t.committed, t.draft) == ("Обсуждаем Claude Code. И tmux.", "")


def test_tail_reads_only_new_whole_lines_and_skips_bad_ones(tmp_path: Path) -> None:
    stream = tmp_path / "live.jsonl"
    tail = StreamTail(stream)
    assert tail.read() == (False, [])  # no file yet
    _ = stream.write_text(
        '{"type": "partial", "text": "one"}\nnot json\n\n'
        '{"type": "other", "text": "x"}\n{"type": "final", "te'
    )
    assert tail.read() == (False, [Partial("one")])
    with stream.open("a") as f:
        _ = f.write('xt": "One."}\n')
    assert tail.read() == (False, [Final("One.")])
    assert tail.read() == (False, [])


def test_tail_restarts_when_the_file_is_truncated(tmp_path: Path) -> None:
    stream = tmp_path / "live.jsonl"
    tail = StreamTail(stream)
    _ = stream.write_text('{"type": "final", "text": "an old dictation"}\n')
    _ = tail.read()
    _ = stream.write_text('{"type": "partial", "text": "new"}\n')
    assert tail.read() == (True, [Partial("new")])


def test_saved_place_is_read_back_and_a_bad_file_means_the_default(
    tmp_path: Path,
) -> None:
    path = tmp_path / "state" / "voice-overlay.json"
    assert load_position(path) is None
    save_position(path, Position(300, 124))
    assert load_position(path) == Position(300, 124)
    _ = path.write_text('{"left": "300", "bottom": 124}')
    assert load_position(path) is None
