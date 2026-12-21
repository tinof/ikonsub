<p align="center">
  <img src="assets/readme/hero.svg" width="100%" alt="ikonsub translates subtitles. An example shows two English cues, on screen for 1.9 and 1.1 seconds, joined into one Finnish subtitle that stays up for both.">
</p>

# ikonsub

ikonsub translates subtitles for films and series with Gemini, OpenAI or Claude models. It takes the subtitle track out of an `.mkv` video, or an existing `.srt`, `.ass` or `.vtt` file. The translated subtitle file lands next to the original.

It runs on the command line, on Linux and macOS.

## Highlights

- **One command per video.** `exsubs` finds the subtitle track, extracts it, cleans it and translates it.
- **Subtitles you have time to read.** The model gets a character limit for each line, based on how long the line is on screen.
- **Text that stays with the voice.** Lines that come back impossibly long for their display time are sent to the model again.
- **Whole sentences.** Fragments of one sentence can become one subtitle, which helps languages with a different word order, such as Finnish, Turkish or Japanese.
- **Context from earlier scenes.** Thousands of tokens of earlier dialogue (a token is a piece of a word) help keep names and tone consistent.
- **Several requests at a time.** On Google Cloud and with Claude, parts of the file are translated in parallel.
- **Whole folders.** Leave out the file name to translate everything in the current folder. Files that already have a translation are skipped.
- **Retries and resume.** Provider errors are retried, and a run that still fails can pick up where it stopped.

## Quick start

Install ikonsub with [uv](https://docs.astral.sh/uv/). It needs Python 3.14 or newer, which uv can download for you.

```sh
# Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install ikonsub with support for all three providers
uv tool install "ikonsub[openai,gemini,claude] @ git+https://github.com/tinof/ikonsub.git"
```

Set an API key. This example uses OpenAI; [Providers and keys](#providers-and-keys) covers Claude and Gemini.

```sh
export OPENAI_API_KEY="your-key"
```

### Translate a subtitle file

```sh
transubs input.srt --gpt -l French
```

The result is `input.fr.srt`.

> **Warning: `transubs` changes the input file.** Before it translates, it converts the file to UTF-8. It also removes music cues, sound effects, speaker names, credits, and font tags with the text inside them. With `--no-filter` all of that stays, but the encoding is still converted. Keep a copy of the original.

### Translate a video

`exsubs` needs `ffmpeg` and `ffprobe` on your `PATH` and stops without them.

```sh
exsubs video.mkv --gpt -l Spanish
```

The result is `video.es.srt`.

> **Warning: `exsubs` deletes a subtitle file that has the video's name.** If `video.srt` already lies next to `video.mkv`, `exsubs` uses it in place of the video's own track. It changes that file, then deletes it after a successful translation. Keep a copy or rename it first.

Always pass `-l`. Without it the target is Finnish, and [Finnish output](#finnish-output) needs a tool that is not publicly available.

To update ikonsub later, run `uv tool upgrade ikonsub`.

## Providers and keys

| Flag | Default model | Credentials | Change the model with |
| --- | --- | --- | --- |
| `--gemini` (default) | `gemini-helium` | Google Cloud login or `GEMINI_API_KEY` | `GEMINI_MODEL` |
| `--gpt` | `gpt-6-luna` | `OPENAI_API_KEY` | `OPENAI_MODEL` |
| `--claude` | `claude-haiku-5-5` | `CLAUDE_API_KEY` or `ANTHROPIC_API_KEY` | `CLAUDE_MODEL` |

ikonsub reads these variables from the environment. In a checkout of the repository it also reads a `.env` file in the root folder. Installed commands do not look for `.env` in your current folder.

### Gemini with an API key

```sh
export GEMINI_USE_VERTEX=false
export GEMINI_API_KEY="your-key"
```

Requests then run one after another. `exsubs --parallel` or `PARALLEL_BATCHES=true` for `transubs` turns parallel requests on.

### Gemini through Google Cloud

By default, `exsubs` and `transubs` reach Gemini through Vertex AI, Google Cloud's service for AI models. That needs the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) and a login:

```sh
gcloud auth application-default login
exsubs --setup-vertex
```

`--setup-vertex` checks the CLI and the login, then offers to write the settings to your shell profile. Start a new shell afterwards.

## How it works

ikonsub cleans the source, joins short fragments, translates group by group, checks the reading speed and writes the file.

```mermaid
flowchart TD
    A["Video track (ffmpeg)"]:::source --> C["Remove sound cues, join short fragments"]:::work
    B["Subtitle file"]:::source --> C
    C --> D["Translate in groups, with a time and character limit per line"]:::work
    D --> E["Check the reading speed"]:::work
    E -->|"too fast"| D
    E --> F["Write the translated file"]:::result
    F -->|"Finnish only"| G["fix-finnish-subs"]:::work
    classDef source fill:#fed7aa,stroke:#c2410c,color:#1f2937
    classDef work fill:#ddd6fe,stroke:#6d28d9,color:#1f2937
    classDef result fill:#a7f3d0,stroke:#047857,color:#1f2937
```

Each line reaches the model with its display time and a character limit, for example `#123 [2.4s, max 36 chars]`. The limit allows 15 characters a second, so the model shortens a line that nobody could read in time.

When one sentence is spread over several short lines, the model may join them with a `[MERGE]` tag. This example comes from the Finnish instructions:

| Source line | On screen | Limit |
| --- | --- | --- |
| you would recommend your father-in-law's hedge fund | 1.9 s | 28 characters |
| in Shanghai? | 1.1 s | 16 characters |

Together they become one subtitle of 42 characters, shown for both times together: "Suosittelisitko appesi Shanghain-rahastoa?"

After each request, ikonsub looks for lines above 25 characters a second. That speed can mean text has slid to the wrong line, so the group is translated again.

## Measured speed and cost

This test translated one TV episode of 958 subtitles from English to Finnish. The model was Claude Opus 5.5 at low effort, not the default Claude model.

| Run | Time | Cost | Subtitles above 17 characters a second |
| --- | --- | --- | --- |
| Four requests at a time | 110 s | $1.12 | 10.8% |
| One at a time, first run | 402 s | $1.06 | 12.3% |
| One at a time, second run | 371 s | $0.97 | 12.0% |

Four requests at a time were about 3.4 times faster. That run also sent larger groups, up to 80 lines per request against 50. Across the parallel settings tried, the price was 10 to 25% higher. At this low effort, roughly one subtitle in nine still ran faster than 17 characters a second.

## Known limitations

- **No Windows support and no graphical interface.**
- **Finnish is not ready for new users.** See [Finnish output](#finnish-output) for the reason.
- **`exsubs` accepts seven target languages:** Finnish, Greek, German, French, Spanish, Italian and English. It stops on any other name. `transubs` takes any language.
- **`exsubs` reads only `.mkv` videos** and runs once at a time. A second `exsubs` stops after waiting five seconds.
- **Only text tracks work:** SRT, ASS/SSA, WebVTT and mov_text. Image tracks (Blu-ray PGS, DVD VobSub) are skipped, because ikonsub has no text recognition (OCR).
- **`.ass` and `.vtt` files need `--no-filter`.** The cue filter reads only `.srt`, so `transubs` stops with an error on the other formats.
- **Some file endings are not language codes.** Outside the seven languages above, the ending is the first two letters of the name. Swedish gives `.sw`, while Polish and Portuguese both give `.po`.

## `exsubs`: extract and translate from MKV

```sh
# Pick the subtitle track yourself
exsubs video.mkv --gpt -l Spanish -i

# Translate every .mkv file in the current folder
exsubs --gpt -l Spanish
```

The [warning about an existing `video.srt`](#translate-a-video) also applies to a folder run, for every video in it.

Without `-i`, `exsubs` takes the first language it finds in this order:

1. Swedish
2. Norwegian or Danish
3. German
4. Dutch
5. French
6. Spanish or Portuguese
7. Italian
8. Polish
9. Hungarian
10. Turkish
11. English

The order ignores your target language, so `exsubs` can pick a track that is already in it. If no text track has one of these languages, `exsubs` stops with an error. In both cases, `-i` lists the tracks and lets you choose.

| Flag | Description |
| --- | --- |
| `--gemini` | Use Gemini (default) |
| `--gpt` | Use OpenAI GPT |
| `--claude` | Use Anthropic Claude |
| `-l`, `--language` | Target language, such as `Spanish` (default: `Finnish`) |
| `-i`, `--interactive` | Choose the subtitle track by hand |
| `--no-filter` | Keep music cues, fonts, effects and the like |
| `--no-progress` | Hide progress bars |
| `--no-metrics` | Hide the statistics at the end (Gemini runs) |
| `--parallel` | Send several requests at a time (default for Gemini on Vertex AI and for Claude) |
| `--no-parallel` | Send one request at a time |
| `--parallel-workers` | Requests at a time (default with `--parallel`: 8, Claude 4) |
| `--max-batch-size` | Most lines per request (Gemini: 600, parallel: 150, parallel Claude: 80) |
| `--min-batch-size` | Fewest lines per request |
| `--copy-local` | Copy the video to a local temporary folder first, for network mounts |
| `--setup-vertex` | Guided setup of Gemini on Vertex AI |
| `-y`, `--yes` | Answer yes to the questions of `--setup-vertex` |
| `--diagnose` | Run system diagnostics |

In parallel mode a request no longer gets summaries of the translation so far. It gets earlier source lines as context, and streaming is off.

## `transubs`: translate subtitle files

`transubs` uses the same translation settings as `exsubs` and does not need ffmpeg. The [warning about the input file](#translate-a-subtitle-file) applies to every command here.

```sh
# Use Gemini
transubs input.srt --gemini -l French

# Keep music cues, fonts and effects
transubs --no-filter input.srt -l German

# Translate an .ass or .vtt file
transubs --no-filter input.ass -l German

# Fix grammar and flow without translating; -l names the file's own language
transubs --proofread input.srt -l English

# Translate every subtitle file in the current folder
transubs --gpt -l French
```

A folder run skips files that already have a translation. When you name a file, `transubs` translates it again and replaces the earlier result.

| Flag | Description |
| --- | --- |
| `--gemini` | Use Gemini (default) |
| `--gpt` | Use OpenAI GPT |
| `--claude` | Use Anthropic Claude |
| `-l`, `--language` | Target language (default: `Finnish`) |
| `--proofread` | Fix flow and grammar without translating; writes `input.proofread.srt` |
| `--title` | Title of the film or episode, as context (single file only) |
| `--description` | Short description, as context (single file only) |
| `--no-filter` | Keep music cues, fonts, effects and the like |
| `--no-progress` | Hide the progress line |
| `--no-metrics` | Hide the statistics at the end (Gemini runs) |
| `--usage-json PATH` | Write the token usage of a Gemini or Claude run to `PATH` |
| `--setup-vertex` | Guided setup of Gemini on Vertex AI |
| `-y`, `--yes` | Answer yes to the questions of `--setup-vertex` |

## Finnish output

ikonsub is tuned for Finnish above all. Finnish output needs `fix-finnish-subs`, a command from a tool called sisusub. **Its repository is private, so you cannot install it at this time.** Without it, a Finnish run of `exsubs` or `transubs` stops before it sends anything to the model. The exception is `transubs --proofread`, which does not use the tool.

With the tool installed:

```sh
# One video
exsubs video.mkv --gemini -l Finnish

# Every .mkv file in the current folder
exsubs --gemini -l Finnish
```

The Finnish instructions also tell the model to add dialogue dashes when two people speak in one subtitle.

After the translation, ikonsub runs `fix-finnish-subs` once with `--width-limit 42 --max-cps 17 --cps-target 15`. CPS means characters per second. The tool corrects layout and timing by fixed rules, and a readability report appears next to the output.

If `fix-finnish-subs` fails, the translated file keeps its final name, such as `video.fi.srt`, but is uncorrected or only partly corrected. A later `exsubs` run or `transubs` folder run skips it as done. To recover, delete that translated file and run the command again, which translates it from the start.

The tool also has an AI review pass, which is off by default. `SISUSUB_AI_REVIEW=true` turns it on. It took about 12 minutes and $1.50 an episode when measured. `SISUSUB_AI_MODEL` lets that review use a stronger model than the translation. For `exsubs`, `EXSUBS_FIXER_VERBOSE=1` logs each proposal.

## Other commands

`gemini-subtrans`, `gpt-subtrans` and `claude-subtrans` give finer control over a single file. Each lists its options with `--help`.

```sh
gemini-subtrans --target_language Japanese subtitle.srt
```

`gemini-subtrans` uses `GEMINI_API_KEY`; add `--vertex` to go through Vertex AI.

`batch-translate SOURCE DESTINATION --language French` translates a whole folder tree into another folder. Run `batch-translate --help` for the other options, such as `--provider`, `--model` and `--preview`.

## Configuration

Settings are environment variables. The defaults fit most runs.

**Temperature** sets how much a model varies its answers. It is 1.0 for Gemini 3.x, where a lower value causes repetition loops, and 0.3 for other models. Gemini Helium, Gemini 4, Claude and the default GPT model ignore it.

**Thinking and effort** set how much a model reasons before it answers. On Gemini Helium and Gemini 4 the level is `low` unless you set `GEMINI_THINKING_LEVEL`. `GEMINI_THINKING_BUDGET` does not apply to them, because both reject budgets. Claude uses `CLAUDE_EFFORT`, which is `medium` by default.

**Request size** for Gemini is tuned for a context window of 1 million tokens, the amount of text a model can take in at once.

**Retries** cover temporary provider errors (HTTP 429 and 5xx). The wait grows with each try, and Gemini requests add a random extra delay. On Vertex AI, ikonsub sets no limit of its own on requests per minute, because Google shares capacity dynamically.

The block below lists the variables with example values.

<details>
<summary>Environment variables</summary>

```sh
# Models
export GEMINI_MODEL=gemini-helium         # Gemini model
export OPENAI_MODEL=gpt-6-luna            # OpenAI model
export CLAUDE_MODEL=claude-haiku-5-5      # Claude model
export LLM_TEMPERATURE=0.3                # Override the default temperature

# Gemini
export GEMINI_USE_VERTEX=true             # Use Vertex AI (default for exsubs and transubs)
export VERTEX_LOCATION=global             # gemini-helium serves only global and us; gemini-4-hydrogen and gemini-4-carbon also eu
export GEMINI_THINKING_LEVEL=low          # xhigh works only on gemini-helium and gemini-4-hydrogen
export GEMINI_REQUEST_TIMEOUT=180         # Seconds a request may wait (streamed: between chunks) before a retry
export GEMINI_FALLBACKS=gemini-helium@us,gemini-3.8-flash@us  # model@location, tried in order after repeated failures
export GEMINI_ATTEMPTS_PER_TARGET=2       # Failed attempts before the next fallback

# Claude
export CLAUDE_EFFORT=medium               # Default: medium
export CLAUDE_SPEED=fast                  # claude-opus-5-5 only: up to 2.5 times the output speed at twice the token price

# Request size and retries
export SCENE_THRESHOLD=300                # Start a new scene after a gap of more than 300 seconds (Gemini default)
export MAX_BATCH_SIZE=600                 # Most lines per request (600: Gemini, one request at a time)
export MAX_RETRIES=5                      # Retries after a temporary provider error (default: 5)
export REPAIR_LINES=true                  # Retry only the rejected lines when a few fail the checks (default: off)

# transubs only: parallel requests
export PARALLEL_BATCHES=false             # On by default for Gemini on Vertex AI (150 lines each) and Claude (80 lines each)
export MAX_PARALLEL_WORKERS=8             # Requests at a time (default: 8, Claude 4)

# Finnish output
export SISUSUB_AI_REVIEW=true             # Turn on the AI review pass of fix-finnish-subs
export SISUSUB_AI_MODEL=gemini-3.1-pro-preview  # Model for that review pass
export EXSUBS_FIXER_VERBOSE=1             # exsubs only: log the proposals fix-finnish-subs dropped
```

</details>

If a run fails, the unfinished translation is kept with the ending `.partial`. Run the same command again, and the finished parts are reused.

## Measure a translation

`tools/subtitle_metrics.py` reports line lengths, reading speed and display times. It is part of the repository, so run it from a [checkout](#development).

```sh
uv run python tools/subtitle_metrics.py translated.fi.srt --source english.srt
```

`--baseline` compares a new translation with an older one. It prints each metric for both files and the difference, with counts as percentages.

```sh
uv run python tools/subtitle_metrics.py new.fi.srt --baseline baseline.fi.srt --source english.srt
```

## Compare two translations with a judge model

`tools/judge_translation.py` asks a model which of two translations of the same source reads better. You can pick a judge from another model family than the one that translated. Each run spends tokens with that provider.

It matches each source cue to the overlapping cue in both translations and skips cues where they are identical. It then samples the rest with a fixed seed. The judge sees the two versions as "1" and "2" in random order, so it does not know which is which. It scores each version from 1 to 5 on meaning, register (tone and formality), idiom and budget (reading speed and line length).

Run it as a module from the repository root:

```sh
uv run python -m tools.judge_translation english.srt a.fi.srt b.fi.srt --provider Gemini
```

| Option | Default | What it does |
| --- | --- | --- |
| `--provider` | required | `Claude`, `Gemini` or `OpenAI` |
| `--model` | provider default | Judge model |
| `--sample` | 80 | Differing cues to judge |
| `--seed` | 1 | Seed for sampling and label order |
| `--batch` | 20 | Cues per judge request |
| `--language` | Finnish | Target language named in the rubric |
| `--show` | none | Show context, such as `"Title (short description)"` |
| `--json` | none | Also write items, labels, raw scores and summary to this file |

The report prints the mean score per dimension for A and B, the A minus B difference, and preference counts. It also lists the cues with the largest meaning gap.

## Documentation

| Document | What is in it |
| --- | --- |
| [PySubtrans](PySubtrans/README.md) | The translation engine as a Python library |
| [Architecture](docs/architecture.md) | Where the code is and how the parts work together |
| [Roadmap](ROADMAP.md) | Open work |
| [Roadmap log](docs/ROADMAP_LOG.md) | Finished work and measurements |

## Development

The project uses `uv` for all development tasks.

```sh
git clone https://github.com/tinof/ikonsub.git
cd ikonsub
uv sync --all-extras --dev

# Run tests
uv run pytest

# Format/Lint
uv run ruff check --fix && uv run ruff format
```

## Credits

ikonsub is derived from [LLM-Subtrans](https://github.com/machinewrapped/llm-subtrans) by machinewrapped and is now developed separately.

The name is a nod to Ioannis Ikonomou, the European Commission translator who speaks 32 languages.

## License

MIT. Copyright machinewrapped (2023) and Tino Fotiou (2025-2026). The full text is in [LICENSE](LICENSE).
