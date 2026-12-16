# w-fix-voice-overlay-shrinking-text-at-chunk-boundari-261216-1843 — Fix voice-overlay shrinking text at chunk boundaries

## Why

Prevent `voice-overlay` from dropping text and shrinking back to 1 line when `voice` cuts chunk N for finalization and starts streaming chunk N+1's partials before chunk N's `final` arrives.

User: "So yeah, looks like it's a big bug. It's bugged, but works. We need to fix the bug." / "You can reach that agent and ask it to. Make modifications which are needed for your work basically. Go on." (2026-12-16)

## Entries

### bug: Transcript drops previous chunk's partial when a new chunk starts before its final arrives

- What was wrong: When `voice` cuts chunk N and starts streaming chunk N+1's partials before chunk N's `final` comes back, chunk N+1's first short partial overwrites chunk N's 3–4 lines of draft text — causing the overlay to drop those lines and shrink back to 1 line until chunk N's `final` arrives later and pops them back in.
- Root cause: `voice_overlay/parse.py` ignored the `"chunk"` field on `live.jsonl` events, and `Transcript` in `voice_overlay/live.py` kept only a single `draft: str` slot instead of tracking each chunk's partial/final state by `chunk` ID.
- Checks:
  - `uv run pytest -c pytest.toml tests/voice_overlay_files_test.py -k chunk` — passes:
    1. Chunk 0 partial followed by chunk 1 partial keeps chunk 0's text (pending/draft) before chunk 1's partial.
    2. Chunk 0 `final` arriving after chunk 1's partial replaces chunk 0 in place as final while keeping chunk 1's partial after it.
    3. Empty `final` (`{"type": "final", "chunk": N, "text": ""}`) clears chunk N's stale partial without leaving empty text or marking speech as committed.
    4. Legacy events without `"chunk"` continue to work as before.
  - `uv run pytest -c pytest.toml tests/integration/voice_overlay_test.py -k chunk` — passes:
    1. In expanded view, chunk 0 grows to multiple lines, chunk 1 starts with a short partial before chunk 0's `final` arrives, and the pill keeps chunk 0's lines visible (does not shrink back to 1 line), then replaces chunk 0 in place when its `final` arrives.
    2. An empty `final` on its own does not trigger `Pasted` when going idle with `delivered=None`.
  - Person check: Restart `voice-overlay`, dictate several sentences in expanded view across multiple chunk cuts, and confirm text never vanishes or shrinks back to 1 line.

## Review

## Notes

- `voice` (`voice-stt-chunked`) now emits `"chunk": N` (monotonic `0, 1, 2, ...` per dictation) on every `partial` and `final` line in `live.jsonl`, and emits `{"type": "final", "chunk": N, "text": ""}` for empty/discarded cut chunks (updated in `voice`'s `docs/live-overlay-spec.md`).
- Work the bug entry with the `bugfix` skill (reproduce failing first, prove fix against the same reproduction).
