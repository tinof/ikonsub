# Changelog

Notable changes to ikonsub, in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) format.

## [Unreleased]

### Upgrade notes

- Finish interrupted translations before you upgrade. A `.resume.json` from an older version starts over, even with the new setting off.

### Added

- **The model can now see the whole episode with every batch.** Set `EPISODE_CONTEXT=true` for `exsubs` or `transubs` to try it. It is off by default, and its effect on quality, speed and cost is not measured yet.
  - Every request opens with the source text of the whole film or episode, marked as context that must not be translated.
  - That opening is the same in every request, so a provider can cache it (reuse text it has already read). On Claude it gets its own cache marker.
  - Parallel batches no longer get their separate excerpt of earlier source lines, because the episode text already holds them.
  - In a parallel run the first batch goes ahead alone. On Claude the others follow once its response starts, and on other providers once it finishes.
  - The setting is part of the resume fingerprint, so changing it translates a resumed file again.

## [0.1.0] - 2027-01-02

**v0.1.0 - First numbered release, with measured speed, cost and readability**

### Highlights

- **You can now install a fixed version.** Until now every install took the newest code on `main`.
- **Translate a video or a subtitle file with one command.** `exsubs` takes an `.mkv`, and `transubs` takes an `.srt`, `.ass` or `.vtt`. Gemini, OpenAI and Claude models are supported.
- **The cost and speed on current models are measured.** Two TV episodes were translated from English to Finnish, once each, with Claude Sonnet 5.6 and Gemini Helium at low effort. An episode took 52 to 128 seconds and cost $0.48 to $0.94 at list prices.
- **Few subtitles are too fast to read.** In those runs, 9 to 15% of them were above 17 characters a second and 4 to 6% above 20. Both figures include the Finnish clean-up tool, which is not publicly available.
- **Claude refusals rarely cost you a batch.** When Opus 5.6 or Sonnet 5.6 declines one, another Claude model usually takes over.

### Upgrade notes

- Install this version with `uv tool install "ikonsub[openai,gemini,claude] @ git+https://github.com/tinof/ikonsub.git@v0.1.0"`. Leave out `@v0.1.0` to follow `main`.
- Remove `LLM_TEMPERATURE`, `GEMINI_TEMPERATURE` and `OPENAI_TEMPERATURE` from your settings. They no longer do anything.
- Finish interrupted translations before you upgrade. A `.resume.json` from an older version starts over.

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

- **The temperature variables are gone.** `LLM_TEMPERATURE`, `GEMINI_TEMPERATURE` and `OPENAI_TEMPERATURE` no longer do anything, because current Gemini, Claude and GPT models ignore or reject a temperature. A `GEMINI_TEMPERATURE` or `OPENAI_TEMPERATURE` that was not a number used to stop a run with that provider.
  - ikonsub sends no temperature to any Gemini model, so `gemini-subtrans --temperature` no longer has an effect.
  - `gemini-2.5-flash-lite`, which still uses a temperature, now runs at Google's default. Before, `exsubs` and `transubs` sent 0.3, and `gemini-subtrans` and `batch-translate` sent 0 unless you set a value.
  - Older GPT models such as gpt-4 run at 0 instead of 0.3 in `exsubs` and `transubs`.
  - `gpt-subtrans --temperature` still works for older GPT models such as gpt-4.
  - `exsubs` and `transubs` no longer print a `Temperature` line.

### Developer and internal

- **`make check` now runs everything CI runs.** It checks the lock file and spelling as well, and includes the tests. CI also runs on Python 3.15.
- **The lint rules of the project template apply.** Every function in `PySubtrans/`, `scripts/` and `tools/` now has type annotations, and ruff reports one that lacks them (`ANN`). The other new rule sets are `SIM`, `C4`, `PT`, `RUF`, `SLF` and the rest of `E`; `pyproject.toml` lists the exceptions.
- **ty now checks the types instead of basedpyright.** `make typecheck` and editors that run `ty server` report the same errors.
- **New dependency releases wait 14 days.** `uv.toml` keeps younger releases out of `uv.lock`, except for the three provider SDKs. Developing ikonsub now needs uv 0.12.24 or newer, below 0.15; installing it does not.
- **Clearing a line's translation through the library now removes the translated line too.** Before, `SubtitleEditor.UpdateLine` with `{"translation": None}` left the old translated line in its batch. The command-line tools do not call this method.
