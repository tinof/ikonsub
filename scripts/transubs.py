import argparse
import logging
import os
import shutil
import subprocess as subprocess  # re-exported: tests patch transubs.subprocess.run
import sys as sys  # re-exported: tests patch transubs.sys.argv
import time
from pathlib import Path

import regex
from dotenv import load_dotenv
from rich.logging import RichHandler

from PySubtrans import (
    batch_subtitles,
    init_options,
    init_translator,
    preprocess_subtitles,
)
from PySubtrans.Helpers.Localization import _
from PySubtrans.MKV import (
    filter_subtitles,
    postprocess_timecodes,
    preprocess_timecodes,
)
from PySubtrans.MKV.Config import (
    CLAUDE_PARALLEL_MAX_BATCH_SIZE,
    CLAUDE_PARALLEL_MIN_BATCH_SIZE,
    CLAUDE_PARALLEL_SCENE_THRESHOLD,
    CLAUDE_PARALLEL_WORKERS,
    GEMINI_4_MODEL_PATTERN,
    GEMINI_DEFAULT_MODEL,
    MODE_TO_DEFAULT_MODEL,
    MODE_TO_RATE_LIMIT,
    OPENAI_DEFAULT_MODEL,
    MKVConfig,
    TranslationMode,
    claude_effort,
    claude_speed,
    gemini_thinking_level,
    parallel_claude_settings,
)
from PySubtrans.Options import env_bool
from PySubtrans.SubtitleProject import SubtitleProject
from PySubtrans.TranslationResume import TranslationResume
from PySubtrans.UsageLedger import USAGE_FILE
from scripts.pipeline_helpers import (
    FINNISH_FIXER_COMMAND,
    GEMINI_FLASH_MODEL_SUFFIX,
    IncompleteTranslationError,
    TranslationMetrics,
    TranslationProgress,
    _build_translated_output_path,
    _check_translation_complete,
    _determine_gemini_rate_limit,
    _env_default_mode,
    _fix_finnish_subtitles,
    _normalise_model_name,
    _normalise_translated_output,
    _output_signature,
    _set_aside_partial_output,
    _using_vertex,
    _vertex_location,
    _vertex_project,
    console,
)
from scripts.transubs_helpers import (
    _add_context_arguments,
    _check_context_arguments,
    _is_already_translated,
    _is_translated_file,
    _parallel_batches,
    _parse_season_episode,
)

# Configure rich console and logging
logging.basicConfig(
    level=logging.WARNING,
    format="%(levelname)s: %(message)s",
    handlers=[RichHandler(console=console, rich_tracebacks=True)],
)
logger = logging.getLogger("transubs")

GEMINI_SCENE_THRESHOLD = 240.0
GEMINI_MIN_BATCH_SIZE = 80
GEMINI_MAX_BATCH_SIZE = 180
GEMINI_MAX_CONTEXT_SUMMARIES = 6
FLASH_SCENE_THRESHOLD = 300.0
FLASH_MIN_BATCH_SIZE = 100
FLASH_MAX_BATCH_SIZE = 220
# Gemini batches are sent concurrently by default. A blind A/B on four episodes
# (gemini-4-argon, 2026-10-23) scored 150-line parallel batches level with one sequential
# run of 600-line batches and 300-line parallel batches lower; 60-minute episodes went
# from ~9 minutes to ~2.
GEMINI_PARALLEL_MAX_BATCH_SIZE = 150
GEMINI_PARALLEL_WORKERS = 8

# Gemini 3.x and later should be left at the default temperature (Gemini 4 ignores
# temperature, and so does gemini-helium, whose name has no version number)
GEMINI_3_MODEL_PATTERN = regex.compile(r"gemini-(?:[3-9]|helium)", regex.IGNORECASE)

SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt"}


def translate_srt_file(  # noqa: PLR0915 -- E5.5
    sub_file: Path,
    target_language: str | None,
    provider_flag: str | None,
    show_progress: bool = True,
    show_metrics: bool = True,
    proofread: bool = False,
    filter_subs: bool = True,
    title: str | None = None,
    description: str | None = None,
) -> bool:
    """Translate one subtitle file. Return False if fix-finnish-subs failed.

    A failed or incomplete translation raises, after moving any partial output aside.
    """
    # Preprocess the input file in place
    preprocess_timecodes(sub_file)
    if filter_subs:
        filter_subtitles(sub_file)
    postprocess_timecodes(sub_file)

    # Provider mapping
    provider_map = {
        TranslationMode.GEMINI: "Gemini",
        TranslationMode.CHATGPT: "OpenAI",
        TranslationMode.CLAUDE: "Claude",
    }

    mode = {
        "gemini": TranslationMode.GEMINI,
        "gpt": TranslationMode.CHATGPT,
        "claude": TranslationMode.CLAUDE,
    }.get(provider_flag or "gemini", TranslationMode.GEMINI)

    provider = provider_map.get(mode, "Gemini")
    model = MODE_TO_DEFAULT_MODEL[mode]

    # Tuned defaults and rate limits
    scene_threshold = float(os.getenv("SCENE_THRESHOLD") or 60.0)
    min_batch_size = int(os.getenv("MIN_BATCH_SIZE") or 10)
    max_batch_size = int(os.getenv("MAX_BATCH_SIZE") or 50)
    max_context_summaries = int(os.getenv("MAX_CONTEXT_SUMMARIES") or 10)
    rate_limit: float | None = None
    thinking_level: str | None = None

    # Check for large context mode
    # Default to True for Gemini, False for others, unless explicitly set
    large_context_mode = env_bool("LARGE_CONTEXT_MODE", mode == TranslationMode.GEMINI)

    if mode == TranslationMode.GEMINI:
        model = os.getenv("GEMINI_MODEL") or GEMINI_DEFAULT_MODEL
        thinking_level = gemini_thinking_level(model)

        # Only apply manual tuning if large_context_mode is NOT enabled
        if not large_context_mode:
            normalised = _normalise_model_name(model)
            if normalised and GEMINI_FLASH_MODEL_SUFFIX in normalised:
                scene_threshold = float(
                    os.getenv("SCENE_THRESHOLD") or FLASH_SCENE_THRESHOLD
                )
                min_batch_size = int(
                    os.getenv("MIN_BATCH_SIZE") or FLASH_MIN_BATCH_SIZE
                )
                max_batch_size = int(
                    os.getenv("MAX_BATCH_SIZE") or FLASH_MAX_BATCH_SIZE
                )
            else:
                scene_threshold = float(
                    os.getenv("SCENE_THRESHOLD") or GEMINI_SCENE_THRESHOLD
                )
                min_batch_size = int(
                    os.getenv("MIN_BATCH_SIZE") or GEMINI_MIN_BATCH_SIZE
                )
                max_batch_size = int(
                    os.getenv("MAX_BATCH_SIZE") or GEMINI_MAX_BATCH_SIZE
                )
        else:
            # If large context mode is on, let SubtitleBatcher handle defaults (or use env overrides)
            if not os.getenv("SCENE_THRESHOLD"):
                scene_threshold = 300.0
            if not os.getenv("MAX_BATCH_SIZE"):
                max_batch_size = (
                    GEMINI_PARALLEL_MAX_BATCH_SIZE if _parallel_batches(mode) else 600
                )
            if not os.getenv("MIN_BATCH_SIZE"):
                min_batch_size = 1

        max_context_summaries = int(
            os.getenv("MAX_CONTEXT_SUMMARIES") or GEMINI_MAX_CONTEXT_SUMMARIES
        )
        if _using_vertex():
            # Vertex uses dynamic shared quota - there is no fixed RPM to respect;
            # transient 429s are absorbed by the client's exponential backoff
            rate_limit = None
        else:
            rate_limit = _determine_gemini_rate_limit(model)
            os.environ.setdefault("GEMINI_RATE_LIMIT", str(int(rate_limit)))
    elif mode == TranslationMode.CHATGPT:
        model = os.getenv("OPENAI_MODEL") or OPENAI_DEFAULT_MODEL
        scene_threshold = float(os.getenv("SCENE_THRESHOLD") or 120.0)
        min_batch_size = int(os.getenv("MIN_BATCH_SIZE") or 30)
        max_batch_size = int(os.getenv("MAX_BATCH_SIZE") or 100)
        max_context_summaries = int(os.getenv("MAX_CONTEXT_SUMMARIES") or 6)
        try:
            base_rate = os.getenv("OPENAI_RATE_LIMIT") or MODE_TO_RATE_LIMIT.get(
                mode, ""
            )
            rate_limit = float(base_rate) if base_rate else None
        except ValueError:
            rate_limit = None
    else:
        if mode == TranslationMode.CLAUDE:
            model = os.getenv("CLAUDE_MODEL") or model
            if _parallel_batches(mode):
                scene_threshold = float(
                    os.getenv("SCENE_THRESHOLD") or CLAUDE_PARALLEL_SCENE_THRESHOLD
                )
                min_batch_size = int(
                    os.getenv("MIN_BATCH_SIZE") or CLAUDE_PARALLEL_MIN_BATCH_SIZE
                )
                max_batch_size = int(
                    os.getenv("MAX_BATCH_SIZE") or CLAUDE_PARALLEL_MAX_BATCH_SIZE
                )
        rate_value = (
            mode == TranslationMode.CLAUDE and os.getenv("CLAUDE_RATE_LIMIT")
        ) or MODE_TO_RATE_LIMIT.get(mode)
        if rate_value:
            try:
                rate_limit = float(rate_value)
            except ValueError:
                rate_limit = None

    if min_batch_size > max_batch_size and not os.getenv("MIN_BATCH_SIZE"):
        # SubtitleBatcher rejects min > max; MAX_BATCH_SIZE alone must stay usable
        min_batch_size = max_batch_size

    # Vertex settings
    settings_vertex: dict[str, str | bool] = {}
    if mode == TranslationMode.GEMINI:
        use_vertex = _using_vertex()
        settings_vertex["use_vertex"] = use_vertex
        if use_vertex:
            project = _vertex_project()
            location = _vertex_location()
            if project:
                settings_vertex["vertex_project"] = project
            if location:
                settings_vertex["vertex_location"] = location

    # Determine temperature
    env_temp = os.getenv("LLM_TEMPERATURE")
    if mode == TranslationMode.GEMINI:
        env_temp = os.getenv("GEMINI_TEMPERATURE") or env_temp
    elif mode == TranslationMode.CHATGPT:
        env_temp = os.getenv("OPENAI_TEMPERATURE") or env_temp

    # Gemini 3.x is documented to degrade (repetition loops) at reduced temperature, so it
    # keeps the model default; other providers benefit from a low temperature on a
    # format-critical task. Same policy as exsubs.
    default_temperature = 1.0 if GEMINI_3_MODEL_PATTERN.search(model or "") else 0.3

    try:
        temperature = float(env_temp) if env_temp else default_temperature
    except ValueError:
        temperature = default_temperature

    # Resolve effective language and instruction file via MKVConfig (same as exsubs)
    effective_language = target_language or MKVConfig().target_language
    lang_code = MKVConfig.get_language_code(effective_language)
    config = MKVConfig(target_language=effective_language)

    # Build options
    settings = {
        "provider": provider,
        "target_language": effective_language,
        "temperature": temperature,
        "preprocess_subtitles": True,
        # postprocess_translation is the key SubtitleTranslator reads
        "postprocess_translation": True,
        "break_long_lines": True,
        "max_single_line_length": 42,
        "min_single_line_length": 8,
        "normalise_dialog_tags": True,
        "break_dialog_on_one_line": True,
        "whitespaces_to_newline": False,
        "remove_filler_words": False,
        "include_line_timings": True,
        "target_cps": 15.0,
        # Merge rapid-fire fragments of one sentence (text + timing atomically) before
        # translation, so each numbered line has a budget the model can actually meet.
        "merge_continuation_duration": 1.5,
        "merge_continuation_gap": 0.3,
        # Never split a cue by duration before translation (the Options default splits at
        # 4 s). It added ~30 lines per episode and handed the model sentence fragments,
        # without fixing any timing: text and time are divided in the same proportion.
        "max_line_duration": 0.0,
        # Reject batches where a translation blows its display-time budget - the signature
        # of content shifted onto the wrong line number - and retry them.
        "max_translation_cps": 25.0,
        "model": model,
        "scene_threshold": scene_threshold,
        "min_batch_size": min_batch_size,
        "max_batch_size": max_batch_size,
        "max_context_summaries": max_context_summaries,
        "large_context_mode": large_context_mode,
        # Batches sent concurrently, each with source-text context instead of the
        # translated summaries of earlier batches (SubtitleTranslator._translate_parallel).
        "parallel_batches": _parallel_batches(mode),
        "max_parallel_workers": int(
            os.getenv("MAX_PARALLEL_WORKERS")
            or (
                CLAUDE_PARALLEL_WORKERS
                if mode == TranslationMode.CLAUDE
                else GEMINI_PARALLEL_WORKERS
            )
        ),
    }
    if mode == TranslationMode.CLAUDE and settings["parallel_batches"]:
        settings.update(parallel_claude_settings())
    if rate_limit:
        settings["rate_limit"] = rate_limit
    settings.update(settings_vertex)
    if thinking_level:
        settings["thinking_level"] = thinking_level
    # The title fills the prompt's "[ for movie]"; the description becomes <description>
    settings.update(
        {k: v for k, v in (("movie_name", title), ("description", description)) if v}
    )

    # Resolve instruction file (same logic as exsubs via MKVConfig)
    if config.instruction_file:
        settings["instruction_file"] = str(config.instruction_file)

    # Display configuration information

    console.print("\n[bold cyan]Translation Configuration:[/bold cyan]")
    console.print(f"  Provider: {provider}")
    console.print(f"  Model: {model}")
    console.print(f"  Target Language: {effective_language}")
    if mode == TranslationMode.CLAUDE:
        # The Claude API rejects temperature; effort is the setting that matters
        console.print(f"  Effort: {claude_effort()}")
        if claude_speed(model):
            console.print("  Speed: fast (twice the token price)")
    elif GEMINI_4_MODEL_PATTERN.search(model or ""):
        console.print(f"  Temperature: {temperature} (ignored by Gemini 4)")
    else:
        console.print(f"  Temperature: {temperature}")
    if thinking_level:
        console.print(f"  Thinking level: {thinking_level}")
    if settings["parallel_batches"]:
        console.print(
            f"  Batches: up to {max_batch_size} lines, {settings['max_parallel_workers']} in parallel"
        )
    if rate_limit:
        console.print(f"  Rate Limit: {rate_limit:.0f} RPM")
    elif settings_vertex.get("use_vertex"):
        console.print("  Rate Limit: none (Vertex dynamic shared quota)")

    console.print()

    # Create project on the input file
    project = SubtitleProject(persistent=False)

    if proofread:
        # Locate the proofread instructions file
        root_dir = Path(__file__).parent.parent
        inst_file = root_dir / "instructions" / "instructions (proofread).txt"
        if inst_file.exists():
            settings["instruction_file"] = str(inst_file)
            console.print(
                f"  [green]Proofreading mode enabled[/green] (using {inst_file.name})"
            )
        else:
            logger.warning(f"Proofread instructions not found at {inst_file}")

        # Override output language code to 'proofread' to avoid overwriting original/translated files
        lang_code = "proofread"

    # init_options loads the instruction file; Options() alone leaves instructions unset.
    # Must stay after the proofread block above, which overrides instruction_file.
    options = init_options(**settings)

    # Display instruction file info (if Options has one set)
    inst_file_raw = options.get("instruction_file")
    inst_file_path = Path(str(inst_file_raw)) if inst_file_raw else None
    if inst_file_path and inst_file_path.exists():
        console.print(f"  Instructions: {inst_file_path}")
    elif inst_file_path:
        console.print(f"  Instructions: {inst_file_path} [yellow](not found)[/yellow]")
    else:
        console.print("  Instructions: [dim]None[/dim]")

    console.print()

    desired_path = _build_translated_output_path(sub_file, lang_code)
    project.InitialiseProject(str(sub_file), str(desired_path))
    project.UpdateProjectSettings(options)

    # Preprocess explicitly: UpdateProjectSettings filters to DEFAULT_PROJECT_SETTINGS, so the
    # preprocess_subtitles flag never reaches anything that acts on it.
    if project.subtitles and project.subtitles.originals:
        preprocess_subtitles(project.subtitles, options)

    # Batch subtitles into scenes (required before translation)
    if project.subtitles:
        batch_subtitles(
            project.subtitles,
            scene_threshold=scene_threshold,
            min_batch_size=min_batch_size,
            max_batch_size=max_batch_size,
        )
    resume = TranslationResume(options, desired_path)
    restored_batches = resume.Restore(project.subtitles)

    total_batches = (
        sum(len(scene.batches) for scene in project.subtitles.scenes)
        if project.subtitles and project.subtitles.scenes
        else 0
    )
    total_lines = project.subtitles.linecount if project.subtitles else 0
    if restored_batches:
        console.print(
            f"  [cyan]Resuming:[/cyan] {restored_batches} of {total_batches} batches "
            f"reused from {resume.partial_path.name}"
        )

    translator = init_translator(options)
    resume.Attach(translator)
    metrics = (
        TranslationMetrics()
        if (show_metrics and mode == TranslationMode.GEMINI)
        else None
    )
    progress = TranslationProgress() if show_progress else None
    start = time.perf_counter()
    planned_output = Path(
        project.subtitles.outputpath
        if project.subtitles and project.subtitles.outputpath
        else desired_path
    )
    output_before = _output_signature(planned_output)
    try:
        if metrics:
            metrics.attach(translator)
        if progress:
            progress.attach(translator, sub_file, total_lines)
        project.TranslateSubtitles(translator)
        _check_translation_complete(project, translator)
    except Exception:
        # SubtitleProject saves partial results before it re-raises. Move them off the final
        # path, so the file is not skipped as done and fix-finnish-subs never sees them.
        # A file this run did not write (an earlier, finished translation) stays where it is.
        saved_path = project.subtitles.outputpath if project.subtitles else None
        partial_path = Path(saved_path) if saved_path else desired_path
        if (
            partial_path != planned_output
            or _output_signature(partial_path) != output_before
        ):
            _set_aside_partial_output(partial_path)
        resume.Save(project.subtitles)
        raise
    finally:
        if progress:
            progress.detach(translator, final=True)
        if metrics:
            metrics.detach(translator)
            metrics.render(
                time.perf_counter() - start, total_lines, total_batches, rate_limit
            )
    resume.Clear()
    # Normalise the file name, then run fix-finnish-subs once
    normalised = _normalise_translated_output(
        sub_file, desired_path, target_language, lang_code
    )
    if not normalised.exists():
        logger.error(f"Translation produced no output file: {normalised}")
        return False
    if lang_code == "fi":
        return _fix_finnish_subtitles(normalised, verbose_variable=None)
    return True


def process_directory(
    target_language: str | None,
    provider_flag: str,
    *,
    show_progress: bool = True,
    show_metrics: bool = True,
    proofread: bool = False,
    filter_subs: bool = True,
) -> int:
    """Process all untranslated subtitle files in the current directory."""
    config = MKVConfig(target_language=target_language or MKVConfig().target_language)
    lang_code = MKVConfig.get_language_code(config.target_language).lower()

    # Discover subtitle files (flat, not recursive)
    all_subs: list[Path] = []
    for ext in SUBTITLE_EXTENSIONS:
        all_subs.extend(Path().glob(f"*{ext}"))

    # Filter out translated files and duplicates
    source_subs = sorted(
        {f for f in all_subs if f.is_file() and not _is_translated_file(f, lang_code)},
        key=lambda p: (_parse_season_episode(p.name), p.name),
    )

    if not source_subs:
        console.print("[yellow]No subtitle files found in current directory[/yellow]")
        return 0

    # Determine which still need translation
    pending: list[Path] = []
    for sub in source_subs:
        if _is_already_translated(sub, lang_code):
            console.print(
                f"[yellow]⏭ Skipping[/yellow] {sub.name} — translation exists"
            )
        else:
            pending.append(sub)

    if not pending:
        console.print("[green]✓ All subtitle files already translated[/green]")
        return 0

    console.print(
        f"\n[bold cyan]Starting subtitle processing[/bold cyan]"
        f" — {len(pending)} file(s) to translate, {len(source_subs) - len(pending)} skipped\n"
    )

    stats: dict[str, int] = {"processed": 0, "skipped": 0, "failed": 0}
    for sub in pending:
        console.print(f"[bold]⚙ Processing[/bold] {sub.name}")
        try:
            succeeded = translate_srt_file(
                sub,
                target_language,
                provider_flag,
                show_progress=show_progress,
                show_metrics=show_metrics,
                proofread=proofread,
                filter_subs=filter_subs,
            )
        except IncompleteTranslationError as e:
            stats["failed"] += 1
            logger.error(f"Failed to translate {sub.name}: {e}")
            console.print(f"[red]✗ Failed[/red] {sub.name}: {e}\n")
            continue
        except Exception as e:
            stats["failed"] += 1
            logger.exception(f"Failed to translate {sub.name}: {e}")
            console.print(f"[red]✗ Failed[/red] {sub.name}: {e}\n")
            continue

        if succeeded:
            stats["processed"] += 1
            console.print(f"[green]✓ Completed[/green] {sub.name}\n")
        else:
            stats["failed"] += 1
            console.print(
                f"[red]✗ Failed[/red] {sub.name}: fix-finnish-subs did not finish\n"
            )

    # Summary
    console.print("\n[bold cyan]Summary[/bold cyan]")
    console.print(f"  Processed: {stats['processed']}")
    if stats["failed"]:
        console.print(f"  [red]Failed: {stats['failed']}[/red]")
    console.print(f"  Skipped: {len(source_subs) - len(pending)}")

    return 1 if stats["failed"] else 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Translate subtitle files using tuned exsubs defaults. "
        "If no file is given, processes all untranslated subtitles in the current directory."
    )
    parser.add_argument(
        "file",
        nargs="?",
        default=None,
        help="Subtitle file to translate (.srt, .ass, .vtt). "
        "Omit to process all untranslated files in the current directory.",
    )
    # provider choice similar to exsubs
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--gemini", action="store_true", help="Use Gemini model (default)"
    )
    mode_group.add_argument("--gpt", action="store_true", help="Use ChatGPT model")
    mode_group.add_argument("--claude", action="store_true", help="Use Claude model")
    parser.add_argument(
        "-l", "--language", help="Target language (default from config)"
    )
    parser.add_argument(
        "--proofread",
        action="store_true",
        help="Proofread mode: fix flow and grammar without translating",
    )
    parser.add_argument(
        "--setup-vertex",
        action="store_true",
        help="Run Vertex setup assistant (delegates to exsubs --setup-vertex)",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Answer yes to prompts for setup assistant",
    )
    parser.add_argument(
        "--no-filter",
        action="store_true",
        help="Disable subtitle filtering (preserve music cues, fonts, effects, etc.)",
    )
    parser.add_argument(
        "--no-progress", action="store_true", help="Disable translation progress line"
    )
    parser.add_argument(
        "--no-metrics",
        action="store_true",
        help="Do not print end-of-run translation metrics",
    )
    parser.add_argument(
        "--usage-json",
        metavar="PATH",
        help="Write the token usage of the run to PATH (Gemini per model and location, "
        "Claude per serving model), also when the run fails",
    )
    _add_context_arguments(parser)

    args = parser.parse_args()
    _check_context_arguments(parser, args)

    load_dotenv()

    if args.setup_vertex:
        # Reuse the setup assistant from exsubs
        try:
            from scripts.exsubs import setup_vertex

            return setup_vertex(yes=args.yes)
        except Exception as e:
            console.print(f"[red]Failed to run setup assistant:[/red] {e}")
            return 1

    # Determine provider from environment then CLI flags
    env_mode = _env_default_mode("TRANSUBS_DEFAULT_MODE")
    provider_flag = "gemini"
    if env_mode == TranslationMode.CHATGPT:
        provider_flag = "gpt"
    elif env_mode == TranslationMode.CLAUDE:
        provider_flag = "claude"

    if args.gpt:
        provider_flag = "gpt"
    elif args.claude:
        provider_flag = "claude"

    # Fail before any API call if the Finnish post-processing tool is missing
    target_language = args.language or MKVConfig().target_language
    if (
        not args.proofread
        and MKVConfig.get_language_code(target_language) == "fi"
        and not shutil.which(FINNISH_FIXER_COMMAND)
    ):
        logger.error(
            _("{command} not found on PATH; Finnish output needs it").format(
                command=FINNISH_FIXER_COMMAND
            )
        )
        return 1

    if args.usage_json:
        _persist_usage(Path(args.usage_json))

    show_progress = not args.no_progress

    # Directory mode: process all untranslated subtitles in current directory
    if args.file is None:
        return process_directory(
            target_language=args.language,
            provider_flag=provider_flag,
            show_progress=show_progress,
            show_metrics=not args.no_metrics,
            proofread=args.proofread,
            filter_subs=not args.no_filter,
        )

    # Single-file mode
    sub_path = Path(args.file)
    if not sub_path.exists() or not sub_path.is_file():
        logger.error(f"Subtitle file not found: {sub_path}")
        return 1

    try:
        succeeded = translate_srt_file(
            sub_path,
            args.language,
            provider_flag,
            show_progress=show_progress,
            show_metrics=not args.no_metrics,
            proofread=args.proofread,
            filter_subs=not args.no_filter,
            title=args.title,
            description=args.description,
        )
        return 0 if succeeded else 1
    except IncompleteTranslationError as e:
        logger.error(f"Translation failed: {e}")
        return 1
    except Exception as e:
        logger.exception(f"Translation failed: {e}")
        return 1


def _persist_usage(path: Path) -> None:
    """Keep the run's Gemini and Claude usage in `path` for a caller that prices it.

    The ledgers rewrite the file after every response, so it holds what was billed even
    when the caller kills this process at its timeout. A failure here is only logged.
    """
    try:
        USAGE_FILE.persist_to(path)
    except Exception as e:
        logger.warning(f"Could not record usage to {path}: {e}")


if __name__ == "__main__":
    raise SystemExit(main())
