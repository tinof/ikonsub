# ikonsub Development Guide

**Note:** ikonsub is a CLI-only app for Linux/macOS, derived from LLM-Subtrans (machinewrapped/llm-subtrans) and now developed separately. Nothing is merged from or sent to that project.

`AGENTS.md` is a symlink to this file — edit `CLAUDE.md`; both names resolve to the same content.

Project requires Python 3.14+. Do not import or use deprecated typing members like List, Union or Iterator.

Secrets are stored in a .env file - NEVER read the contents of the file.

## Package Management

- Use only `uv` for dependency management, environment management, and command execution.
- Do not use `pip`, `pipx`, `pipxu`, or manual virtual environment activation flows for normal project work.
- Use `uv sync` to install dependencies and `uv run` to execute project commands.
- Use `uv tool install` to install CLI commands system-wide.

## Installation

### Development (in the repo checkout)

```bash
make install
```

This installs all optional provider dependencies (Gemini, OpenAI, Claude) and the dev tools (ruff, ty, codespell, pytest).

### System-Wide CLI (via `uv tool`)

Install the CLI commands (`exsubs`, `transubs`, etc.) globally:

```bash
uv tool install "ikonsub[openai,gemini,claude] @ git+https://github.com/tinof/ikonsub.git"
```

Or for editable/local development:

```bash
uv tool install --editable /path/to/ikonsub --with "google-genai" --with "openai" --with "anthropic"
```

### Optional Extras

Provider-specific dependencies are gated behind extras in `pyproject.toml`:

| Extra | Dependencies | Required For |
| --- | --- | --- |
| `openai` | `openai` | OpenAI (GPT) provider |
| `gemini` | `google-genai` | Gemini / Vertex AI provider |
| `claude` | `anthropic` | Claude provider |

The MKV dependencies are core dependencies. The empty `mkv` extra is kept only so old `ikonsub[mkv]` install commands still work.

**If a provider extra is not installed, the provider silently won't register and you'll get `Unknown translation provider` errors at runtime.**

## Command Reference

| Task | Command |
| --- | --- |
| Install all extras and dev tools | `make install` |
| Fix spelling, lint and format (changes files) | `make fmt` |
| Full gate, the same as CI (read-only) | `make check` |
| The gate without the tests | `make lint-check` |
| Type check only | `make typecheck` |
| Tests | `make test`, or `make test-one PATTERN=<name>` |
| Build the wheel and sdist | `make build` |
| Upgrade the dependencies | `make upgrade` |

`make` alone runs install, fmt and check.

### Dependencies and `uv.toml`

- `uv.toml` holds the uv settings that change `uv.lock`: the accepted uv versions and a 14-day wait for
  new releases. The provider SDKs (`anthropic`, `google-genai`, `openai`) are exempt from the wait. Keep
  the exemption in sync with `exclude` in `.github/dependabot.yml`.
- Add a dependency with `UV_CONFIG_FILE="$PWD/uv.toml" uv add <name>` (`--dev` for a tool) and commit
  `uv.lock`. CI installs with `--locked` and fails on a stale lock.
- The build backend is pinned twice, in `[build-system]` and in the `build` group. The Stremio add-on
  installs this checkout with its own copy of both packages, so update that repository too.
- GitHub Actions are pinned to commit SHAs. In `ci.yml`, the uv version and its checksum change together.
- These settings follow the project template
  [simple-modern-uv](https://github.com/tinof/simple-modern-uv). Its update tool does not manage this
  repository: the flat layout, Python 3.14+ and the license differ on purpose. Merge template changes by hand.

## Project Structure Overview

- `PySubtrans/`: Core subtitle translation engine, providers, parsing, and helpers.
  - `Providers/`: Translation provider implementations. This fork keeps only Gemini, OpenAI and Claude.
  - `Formats/`: Subtitle format handlers (SRT, ASS/SSA, VTT) with auto-discovery registry.
  - `Helpers/`: Shared utilities, test base classes (`LoggedTestCase`, `DummyProvider`).
- `scripts/`: CLI entrypoints and supporting automation scripts.
  - `exsubs.py`: Extract subtitles from MKV files and translate (primary workflow).
  - `transubs.py`: Translate existing subtitle files (.srt, .ass, .vtt).
  - `pipeline_helpers.py`: helpers exsubs and transubs share, plus a few only exsubs uses; `vertex_setup.py`, `exsubs_cli.py`: `--setup-vertex` and the exsubs parser; `transubs_helpers.py`: helpers only transubs uses.
  - `batch_translate.py`: Batch translation of entire directories.
  - `subtrans_common.py`: Shared CLI infrastructure (arg parsing, options, project creation).
  - `check_imports.py`: Validates provider dependencies are importable before running.
  - Provider-specific scripts: `gemini_subtrans.py`, `gpt_subtrans.py`, `claude_subtrans.py`, etc.
- `tests/`: Unit test suites and test harnesses.
  - `PySubtransTests/`: Core unit tests extending `LoggedTestCase`.
  - `functional/`: Functional tests (preprocessor, batcher).
  - `TestData/`: Realistic test data fixtures.
- `instructions/`: Translation/system instruction templates shipped with the project.
- `tools/`: Analysis utilities — `subtitle_metrics.py` reports line lengths, CPS, and cue-count deltas, and is how translation-quality changes are validated; `judge_translation.py` judges two translations blind; `check_pure_move.py` is the contract's move gate.
- `docs/`: Architecture and contributor documentation.
- `.github/workflows/`: CI and automation workflows.

## Code Style Guidelines

Put all imports at the top of the file, never in the middle of functions or methods.

The few existing exceptions are deliberate: the module-level `try`/`except ImportError` guards in `Provider_*.py` (a missing extra must not break import), the module-level `if TYPE_CHECKING:` blocks (names used only in annotations), the lazy `PySubtrans.Providers`/`PySubtrans.Formats` registry imports (circular imports), and one lazy import in `scripts/transubs.py` (`setup_vertex` from exsubs). Do not add more.

- **Naming**: PascalCase for classes and methods, snake_case for variables
- **Imports**: Standard lib -> third-party -> local, alphabetical within groups
- **Class structure**: Docstring -> constants -> init -> properties -> public methods -> private methods
- **Type Hints**: Use type hints for parameters, return values, and class variables
  - Follow PEP 8/604 style: no space before colon, space after colon, spaces around `|`
  - Example: `def func(self, param: str) -> str | None:`
  - `ClassVar[...]` for a mutable class attribute; ruff requires it outside `tests/`
- **Docstrings**: Triple-quoted concise descriptions for classes and methods
- **Error handling**: Custom exceptions, specific except blocks, input validation, logging.warning/error
  - Wrap user-facing error messages in `_()` (`PySubtrans/Helpers/Localization.py`; a passthrough today, no catalogs ship)
- **Threading safety**: Use locks (`threading.RLock`) for thread-safe operations
- **Regular Expressions**: Use the `regex` module rather than standard `re`
- **Unit Tests**: Extend `LoggedTestCase` from `PySubtrans.Helpers.TestCases` and prefer `assertLogged*` methods

## Testing and Validation

- Always run `make check` before finishing a task. It includes the tests.
- `make check` also checks spelling (`instructions/` is left out: its wording is part of the prompt).
- `make check` lints, format-checks and type-checks `PySubtrans/`, `scripts/`, `tools/` and `tests/`: ruff with a pinned `select` list (ruff 0.17 widened its defaults, so do not switch back to `extend-select`) at 100 columns, and [ty](https://docs.astral.sh/ty/). Fix the cause of a type error; when that is not possible, name the rule (`# ty: ignore[rule-name]`), because ty fails on a bare or an unneeded ignore.
- The ruff rule sets are `E`, `F`, `I`, `UP`, `B`, `SIM`, `C4`, `PT`, `RUF`, `ANN` (annotations on every function outside `tests/`), `SLF` (no private members of another class) and `PLR0915` (at most 50 statements per function). `pyproject.toml` lists the exceptions and why they are there.
- If needed for compatibility validation, run `uv run python tests/unit_tests.py`.

## Finnish Readability Pipeline (development notes)

The `exsubs`/`transubs` → `fix-finnish-subs` pipeline enforces a readability
budget end-to-end. The wiring is subtle and has silently broken before — keep
these contracts intact:

- **`init_options(**settings)`, never `Options(settings)`, in scripts.** Only
  `init_options` calls `LoadInstructions`; constructing `Options` directly
  silently falls back to the generic English instructions while the console
  still prints the Finnish path. Both scripts print a `Loaded:` excerpt of the
  resolved instructions (`_print_instruction_file`) — keep that visible.
- **The postprocess key is `postprocess_translation`** (read by
  `SubtitleTranslator`), not `postprocess_subtitles`. Preprocessing must be
  invoked explicitly via `preprocess_subtitles(project.subtitles, options)` —
  the project-settings flag is filtered out by `UpdateProjectSettings`.
- **New `Options` keys must be registered in `Options.default_settings`** —
  `GetSettings()` filters to known keys, so an unregistered key never reaches
  the translation client. (`include_line_timings` and `target_cps` exist for
  this reason.)
- **Timing annotations and the parser are a matched pair.** The line template
  emits `#123 [2.4s, max 36 chars]`; `TranslationParser`'s `default_pattern`
  and `fallback_patterns[0..4]` tolerate trailing text after `#N` because
  models echo the header. `fallback_patterns[5]` is deliberately strict — do
  not relax it (it rescues translations placed on the number line).
- **Keep the budget consistent in three places:** the prompt annotation
  (15 CPS, cap `2 × 42` chars), `instructions/instructions_fi.txt` (which
  explains the annotation, the 2-line/42-char limits, and dialogue-dash
  inference), and the `fix-finnish-subs` flags (`FINNISH_FIXER_*` in `scripts/pipeline_helpers.py`)
  (`--width-limit 42 --max-cps 17 --cps-target 15`).
- **The shared readability values live once**, in `READABILITY_SETTINGS`
  (`scripts/pipeline_helpers.py`), which both scripts pass to `init_options`.
  Change them there, never in one script.
- **Line correspondence is a hard invariant.** In fast-paced scenes the model
  used to condense across lines and silently shift content onto earlier cue
  numbers, desyncing text from audio by up to ~35 s. Three guards keep it
  aligned — keep all three intact: (1) `instructions_fi.txt` rule 5 mandates
  explicit `[MERGE N+M]` (handled by `TranslationParser.MatchTranslations`,
  which extends the cue's end time) and forbids moving content between
  numbers; (2) `merge_continuation_duration`/`merge_continuation_gap`
  (1.5/0.3 in `READABILITY_SETTINGS`) pre-merge rapid-fire continuation
  fragments — text and timing atomically — in `SubtitleProcessor` before the model sees
  them; (3) `max_translation_cps` (25.0 in `READABILITY_SETTINGS`) makes
  `SubtitleValidator` raise `ReadingSpeedError` so over-budget lines (the
  drift signature) trigger a batch retry. Lines of ≤16 raw chars are exempt,
  matching the prompt annotation's budget floor. The check runs in
  `SubtitleTranslator.ProcessBatchTranslation`, after `MatchTranslations`:
  the parser's lines have no timings, so a check inside the parser never
  fires (it did not until D6.1; `test_ReadingSpeedGuard.py` guards this).
  A retry reply that repeats only some lines keeps the earlier translation
  of the rest (`RestoreOmittedTranslations`). A `[MERGED]` line gets its text
  back only when its carrying cue is delivered unchanged; keep that check.
- **Run `fix-finnish-subs` exactly once** — its fixer chain is not idempotent
  (merges chain further, gap fixing re-shifts timings). Do not reintroduce a
  retry loop.
- **Claude runs parallel batches by default** (F8.1, measured 2026-11-24):
  4 workers, batches 120/30/80, a 1,500-token source history, and the first
  batch sent ahead so the others read the cached system prompt
  (`parallel_warmup`). The values live once in `PySubtrans/MKV/Config.py`.
  `PARALLEL_BATCHES=0` (`transubs`) or `--no-parallel` (`exsubs`) returns to
  sequential 60/10/50. A
  parallel batch gets source lines in `<history>` (none when `episode_context`
  is on), a sequential one gets summaries; `instructions_fi.txt` describes
  both, so keep that sentence.
- **No temperature.** The scripts set none and `GeminiClient` sends none: Gemini
  3.5 and later ignore it, Claude (API version 2026-10-21) rejects it, and GPT
  reasoning models do not accept it. Only `ChatGPTClient` (non-reasoning GPT
  models such as gpt-4) still sends the `temperature` setting (default 0). The default Gemini model is
  `gemini-helium` (`GEMINI_DEFAULT_MODEL` in `PySubtrans/MKV/Config.py`). Its
  name has no version number, so each Gemini pattern names `helium` itself.
  The knob of Gemini 4 and Helium is thinking, which the scripts set to `low`
  through `gemini_thinking_level()`
  (`GEMINI_THINKING_LEVEL` wins). `GeminiClient` resolves thinking per fallback
  target: both reject `thinking_budget` with HTTP 400, and the numbered
  Gemini 4 models also reject `minimal`. Claude's quality/cost knob is `CLAUDE_EFFORT`
  (default `medium`, pinned for the run because changing it breaks the prompt
  cache). The Claude system prompt carries a cache breakpoint, and so does
  the episode block when `episode_context` is on: keep per-batch content out
  of both.
  `CLAUDE_SPEED=fast` opts `claude-opus-5-5` into fast mode (up to 2.5× the
  output speed at twice the token price; default off, ignored on other
  models). Fast and standard requests share no cache, so it is also fixed
  for the run, and the usage file marks such rows `"speed": "fast"`.
- **Measure, don't eyeball:** `tools/subtitle_metrics.py` reports raw-character
  line lengths, CPS, display times, dialogue-dash counts, and cue-count delta
  vs the source. Run it before/after on a real episode for any change touching
  translation quality, and compare against the kept baseline artifacts
  (`--baseline FILE` prints baseline, new and delta per metric).

## Information

Consult `docs/architecture.md` for detailed information on the project architecture and components.

## Repository Hygiene

- Never print or read `.env` contents.
- Keep the app CLI-only: do not reintroduce GUI or Windows-specific code.
- Keep only the Gemini, OpenAI and Claude providers.
- Keep the `LLMSUBTRANS_*` environment variables and the existing config directories, so installed setups keep working.
- New files or scripts must not add imports in the middle of functions.
- Use `regex` (not `re`) for regular expressions.
