"""Tests for agent_usage parsing, compact bar formatting, and JSON report."""

import json
import re
from datetime import UTC, datetime, timedelta

from gtk_widgets.lib.parse import ParseError
from gtk_widgets.widgets.agent_usage import status
from gtk_widgets.widgets.agent_usage.parse import (
    AgyUsage,
    Report,
    Usage,
    parse_agy_usage,
    parse_report,
    parse_usage,
)
from gtk_widgets.widgets.agent_usage.usage import UsageError


def _future_iso(hours: int, minutes: int) -> str:
    # Add 30s buffer so integer-minute truncation matches (hours, minutes)
    dt = datetime.now(UTC) + timedelta(hours=hours, minutes=minutes, seconds=30)
    return dt.isoformat().replace("+00:00", "Z")


def _sample_claude_raw(session_reset: str | None = None) -> dict[str, object]:
    return {
        "limits": [
            {
                "kind": "session",
                "percent": 12.4,
                "resets_at": session_reset,
                "severity": "normal",
                "is_active": True,
            },
            {
                "kind": "weekly_all",
                "percent": 85.2,
                "resets_at": _future_iso(48, 0),
                "severity": "warning",
                "is_active": True,
            },
            {
                "kind": "weekly_scoped",
                "scope": {"model": {"display_name": "Fable"}},
                "percent": 0.0,
                "resets_at": None,
                "severity": "normal",
                "is_active": False,
            },
        ]
    }


def _sample_agy_raw(gemini_5h_reset: str | None = None) -> dict[str, object]:
    return {
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "buckets": [
                            {
                                "id": "gemini-weekly",
                                "name": "Weekly Limit Remaining",
                                "window": "weekly",
                                "remaining_fraction": 0.85,
                                "reset_time": _future_iso(120, 0),
                            },
                            {
                                "id": "gemini-5h",
                                "name": "Five Hour Limit Remaining",
                                "window": "5h",
                                "remaining_fraction": 0.76,
                                "reset_time": gemini_5h_reset or "1970-01-01T00:00:00Z",
                            },
                        ],
                    },
                    {
                        "name": "Claude and GPT models",
                        "buckets": [
                            {
                                "id": "3p-weekly",
                                "name": "Weekly Limit Remaining",
                                "window": "weekly",
                                "remaining_fraction": 1.0,
                                "reset_time": "1970-01-01T00:00:00Z",
                            },
                            {
                                "id": "3p-5h",
                                "name": "Five Hour Limit Remaining",
                                "window": "5h",
                                "remaining_fraction": 1.0,
                                "reset_time": "1970-01-01T00:00:00Z",
                            },
                        ],
                    },
                ]
            },
        },
    }


def test_parse_agy_usage_converts_remaining_to_used_and_orders_5h_first() -> None:
    reset = _future_iso(4, 11)
    parsed = parse_agy_usage(_sample_agy_raw(gemini_5h_reset=reset))
    assert isinstance(parsed, AgyUsage)
    assert len(parsed.groups) == 2

    gemini = parsed.groups[0]
    assert gemini.name == "Gemini Models"
    assert [w.kind for w in gemini.windows] == ["session", "weekly_all"]
    assert round(gemini.windows[0].percent) == 24
    assert gemini.windows[0].resets_at == reset
    assert round(gemini.windows[1].percent) == 15

    third_party = parsed.groups[1]
    assert third_party.name == "Claude and GPT models"
    assert [w.kind for w in third_party.windows] == ["session", "weekly_all"]
    assert third_party.windows[0].percent == 0.0
    assert third_party.windows[0].resets_at is None
    assert third_party.windows[1].resets_at is None


def test_parse_agy_usage_rejects_non_success_status() -> None:
    res = parse_agy_usage({"status": "ERROR", "command": {"data": {"groups": []}}})
    assert isinstance(res, ParseError)


def _strip_markup(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text)


def test_format_output_compact_bar_both_agents_drops_scoped_models() -> None:
    claude = parse_usage(_sample_claude_raw(_future_iso(2, 15)))
    agy = parse_agy_usage(_sample_agy_raw(_future_iso(4, 5)))
    assert isinstance(claude, Usage)
    assert isinstance(agy, AgyUsage)

    out = status.format_output(claude, agy, charge_date=None)

    assert _strip_markup(out["text"]) == (
        f"{status.CLAUDE_ICON} 12% (2:15) · 85%  │  "
        f"{status.GEMINI_ICON} 24% (4:05) · 15%"
    )
    assert 'font_family="Noto Sans Symbols 2"' in out["text"]
    assert out["class"] == "medium"
    assert "Fable" not in out["text"]
    assert "Fable:" in out["tooltip"]
    assert "Gemini Models" in out["tooltip"]
    assert "Claude and GPT models" in out["tooltip"]


def test_format_output_omits_reset_timer_when_unused() -> None:
    agy = parse_agy_usage(_sample_agy_raw(gemini_5h_reset=None))
    assert isinstance(agy, AgyUsage)

    out = status.format_output(None, agy, charge_date=None)

    assert _strip_markup(out["text"]) == f"{status.GEMINI_ICON} 24% · 15%"
    assert out["class"] == "low"


def test_format_output_no_data_when_both_missing() -> None:
    out = status.format_output(None, None)
    assert out == {"text": "no data", "tooltip": "", "class": "error"}


def test_build_report_and_parse_report_round_trip_with_partial_error() -> None:
    agy = parse_agy_usage(_sample_agy_raw(_future_iso(1, 30)))
    assert isinstance(agy, AgyUsage)

    raw = json.loads(
        json.dumps(
            status.build_report(
                UsageError("no credentials"), agy, charge_date="2026-12-20"
            )
        )
    )
    report = parse_report(raw)
    assert isinstance(report, Report)
    assert report.windows == []
    assert report.claude_error == "no credentials"
    assert report.agy_error is None
    assert len(report.agy_groups) == 2
    assert report.next_charge_date == "2026-12-20"
