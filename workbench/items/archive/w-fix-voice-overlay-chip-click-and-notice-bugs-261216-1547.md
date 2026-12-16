# w-fix-voice-overlay-chip-click-and-notice-bugs-261216-1547 — Fix voice-overlay chip click and notice bugs

## Why

Fix the three real click and notice bugs found during review of `voice-overlay`: clicking the lock chip's outer padding passes through to the window behind, refused-lock notices are hidden while the mic is muted, and refused-lock notices do not expire during `Finalizing…`.

User: "Yeah, okay, go on. Make sure we follow bugfix protocol." (2026-12-16)

## Entries

### bug: Lock chip outer padding passes clicks through

- What was wrong: Clicking inside the compact lock chip's outer padding (near its visible border/edges) passes through to the window behind instead of unlocking the target or starting a drag, because the input region covers only the inner badge and excludes the pill's padding.
- Root cause: the input region follows the badge only, because `_follow_badge` takes the badge's bounds in every kind, also for the chip, where the whole pill is the lock.
- Failed before: `E  +  where False = pump(seen, timeout=5)` (the pointer in the chip's padding never reached the overlay)
- Checks:
  - `uv run pytest -c pytest.toml tests/integration/voice_overlay_test.py -k chip_padding` — passes: clicking inside the lock chip's outer padding (e.g. near its left/top edge) unlocks the locked target and does not deliver a click to the window below.
    - pass, 2026-12-16, 49e6912

### bug: Refused-lock notice is hidden while the mic is muted

- What was wrong: While recording with the mic muted (`"Mic silent — muted?"`), a refused-lock notice is silently dropped instead of being displayed in the pill.
- Root cause: the reason is dropped while muted, because `_set_text` picks the muted warning as the yellow line whenever muted and the reason only otherwise.
- Failed before: `E  +  where False = pump(<function test_a_refused_lock_while_muted_says_why_then_the_warning_again.<locals>.<lambda>>)` (the reason never shown)
- Checks:
  - `uv run pytest -c pytest.toml tests/integration/voice_overlay_test.py -k refused_lock_while_muted` — passes: a refused-lock notice received while `muted=True` is shown in the pill text, and after ~1.5 s the pill returns to `"Mic silent — muted?"`.
    - pass, 2026-12-16, 49e6912

### bug: Refused-lock notice does not expire during Finalizing

- What was wrong: A refused-lock notice that appears right before or during `transcribing` (`Finalizing…`) stays visible until dictation ends instead of clearing after ~1.5 s.
- Root cause: the reason outlives its 1.5 s while finalizing, because `_tick` (which runs then too) expires it only inside its recording/muted branch.
- Failed before: `E  +  where False = pump(<function test_a_refused_lock_expires_while_finalizing.<locals>.<lambda>>, timeout=3.0)` (the reason still shown after 3 s)
- Checks:
  - `uv run pytest -c pytest.toml tests/integration/voice_overlay_test.py -k refused_lock_expires_while_finalizing` — passes: a refused-lock notice received during `transcribing` clears automatically after ~1.5 s with no further stream or state writes.
    - pass, 2026-12-16, 49e6912

## Review

- Review 1 (at f336e3a): no findings; the three new tests only add to the old test file.

## Notes

Work every bug entry with the `bugfix` skill (reproduce first, prove failure before fixing, prove fix against the same reproduction).

User: "Yes." (2026-12-16, to the merge)
