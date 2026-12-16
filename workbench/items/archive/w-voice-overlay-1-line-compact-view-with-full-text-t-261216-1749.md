# w-voice-overlay-1-line-compact-view-with-full-text-t-261216-1749 — Voice overlay 1-line compact view with full-text toggle

## Why

Keep `voice-overlay` at a steady 1-line height by default so it never jumps vertically while talking (e.g. when streaming drafts revise or warnings appear), and let the user expand it to read the full transcript on demand.

User: "yes go on" (2026-12-16); picks: 1-line compact default, toggle button in the badge (keeping the text area click-through), reset to compact on each new dictation.

## Entries

### feature: 1-line compact view with a badge toggle for full text

- What changes:
  - Default dictation view shows the last 1 line of text at a fixed 1-line height: warnings/notices (`Mic silent — muted?`, refused-lock notices) replace that single line in compact mode instead of adding a second line, and the vertical top fade is hidden in 1-line mode.
  - A fixed-width expand/collapse icon in the badge toggles between 1-line compact and full-text view (growing upwards above the badge, capped to fit the monitor height with top fade if very long; text area remains click-through; badge stays fixed-width so nothing shifts sideways).
  - Expanded state resets to 1-line compact on each new dictation, and the toggle icon is hidden in lock-chip mode.
- Old test: `tests/integration/voice_overlay_test.py` — `test_long_text_shows_its_last_three_lines` expected the default view to show 3 lines; deleted: this entry makes the default view 1 line, and `test_compact_and_expand_*` check it.
- Failed before: `LookupError: expand` (3 tests); `assert (696.0 - 634.0) == 42.0` (the one-line height test).
- Decision: an error's detail, Copied's reason and a notice show their start on the one line, cut with "…" (not their last line); the chevron shows the whole message.
- Decision: expanded, the text takes as many lines as fit between the pill's bottom and the output's top; when it is cut, the fade shows above.
- Decision: the chevron also works during an error and after the dictation ended (Pasted, Sent, Copied); it is hidden only on the lock chip.
- Checks:
  - `uv run pytest -c pytest.toml tests/integration/voice_overlay_test.py -k compact_and_expand` — passes:
    1. During a multi-line dictation (and when muted warning appears/clears), the pill stays at a steady 1-line height in compact mode.
    2. Clicking the badge's expand icon shows the full multi-line transcript, and clicking it again collapses back to 1 line.
    3. Starting a new dictation resets back to 1-line compact mode.
    4. Clicks on the text area still pass through to the window behind.
    - pass 2026-12-16 addce0f
  - Person check: Start a dictation, talk through several sentences (including muting briefly), verify the pill stays a steady 1 line without jumping, click the expand icon to read the full text, and click again to collapse it back.
    - User: "I'm not running it from the worktree, so like you can merge it, and then I check it." (2026-12-16): to check after the merge.

## Review

- Review 1 (bb653f1): no bug shown; the one old test deleted judged right.

## Notes
