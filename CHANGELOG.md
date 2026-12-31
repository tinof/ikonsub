# Changelog

Notable changes to ikonsub, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

### Added

- **A batch with a few rejected lines can retry just those lines.** Set `REPAIR_LINES=true` to try it; it is off by default until a live run measures it.
  - It applies when every error names its line: too fast to read, too long, too many line breaks, or a leaked timing annotation.
  - At most 8 cues, and at most a quarter of the batch, may fail. Merged lines count. Otherwise the whole batch is retried as before.
  - The retry request carries only those cues, plus one neighbouring cue on each side and the error messages as read-only context.
  - The setting is part of the resume fingerprint, so changing it translates a resumed file again.

### Changed

- **`transubs` now shows that the instructions really loaded.** It prints a `Loaded:` excerpt under the instruction file, or a warning when nothing loaded, as `exsubs` already did.
- **The package now reports its real version.** `PySubtrans.__version__` reads the installed ikonsub version instead of the old `v1.5.6` label. A source tree that is not installed reports `0.0.0+unknown`.
- **Saved settings files keep `v1.5.6`.** The settings-file version stays pinned, so an existing `settings.json` loads without a migration after the upgrade.
- **A retry of selected lines ignores extra lines in the reply.** Lines the model repeats beyond those asked for are dropped before the checks run.
- **A resume file from an older version starts over.** The resume fingerprint carries the package version, so a `.resume.json` written by older code translates the file again in full.
- **Most batches that Claude Opus 5.6 or Sonnet 5.6 declines are now re-run on another Claude model.** Before, every refused batch on these models failed.
  - Anthropic picks the other model and re-runs the batch within the same request. It never retries a refusal in the `general_harms` or `reasoning_extraction` category, so such a batch still fails. `CLAUDE_FALLBACKS=False` turns this off.
  - The client's settings summary now lists both models with adaptive thinking.
  - Fast mode (`CLAUDE_SPEED=fast`) still works only on `claude-opus-5-5`.

### Removed

- **The temperature variables are gone.** `LLM_TEMPERATURE`, `GEMINI_TEMPERATURE` and `OPENAI_TEMPERATURE` no longer do anything, because current Gemini, Claude and GPT models ignore or reject a temperature. A mistyped value used to stop the run.
  - ikonsub sends no temperature to any Gemini model. `gemini-2.5-flash-lite`, which still uses one, now runs at Google's default instead of 0.3.
  - Older GPT models such as gpt-4 run at 0 instead of 0.3 in `exsubs` and `transubs`.
  - `--temperature` on the other commands still works for older GPT models such as gpt-4.

### Developer and internal

- **Clearing a line's translation through the library now removes the translated line too.** Before, `SubtitleEditor.UpdateLine` with `{"translation": None}` left the old translated line in its batch. The command-line tools do not call this method.
