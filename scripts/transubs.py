import argparse
import logging
import os
import shutil
import subprocess as subprocess  # re-exported: tests patch transubs.subprocess.run
import sys as sys  # re-exported: tests patch transubs.sys.argv
import time
from pathlib import Path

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
    CLAUDE_PARALLEL_WORKERS,
    GEMINI_DEFAULT_MODEL,
    MODE_TO_DEFAULT_MODEL,
    OPENAI_DEFAULT_MODEL,
    MKVConfig,
    TranslationMode,
    claude_effort,
    claude_speed,
    gemini_thinking_level,
    parallel_claude_settings,
)
from PySubtrans.Options import Options, env_bool
from PySubtrans.SettingsType import SettingType
from PySubtrans.SubtitleProject import SubtitleProject
from PySubtrans.TranslationResume import TranslationResume
from PySubtrans.UsageLedger import USAGE_FILE
from scripts.pipeline_helpers import (
    FINNISH_FIXER_COMMAND,
    GEMINI_MAX_CONTEXT_SUMMARIES,
    READABILITY_SETTINGS,
    IncompleteTranslationError,
    TranslationMetrics,
    TranslationProgress,
    _build_translated_output_path,
    _check_translation_complete,
    _env_default_mode,
    _fix_finnish_subtitles,
    _normalise_translated_output,
    _output_signature,
    _print_instruction_file,
    _set_aside_partial_output,
    console,
)
from scripts.transubs_helpers import (
    RunSettings,
    _add_context_arguments,
    _check_context_arguments,
    _is_already_translated,
    _is_translated_file,
    _parallel_batches,
    _parse_season_episode,
    _transubs_batch_sizes,
    _transubs_rate_limit,
    _vertex_settings,
)

# Configure rich console and logging
logging.basicConfig(
    level=logging.WARNING,
    format="%(levelname)s: %(message)s",
    handlers=[RichHandler(console=console, rich_tracebacks=True)],
)
logger = logging.getLogger("transubs")

GEMINI_PARALLEL_WORKERS = 8

SUBTITLE_EXTENSIONS = {".srt", ".ass", ".ssa", ".vtt"}

PROVIDER_FLAG_TO_MODE = {
    "gemini": TranslationMode.GEMINI,
    "gpt": TranslationMode.CHATGPT,
    "claude": TranslationMode.CLAUDE,
}

MODE_TO_PROVIDER = {
    TranslationMode.GEMINI: "Gemini",
    TranslationMode.CHATGPT: "OpenAI",
    TranslationMode.CLAUDE: "Claude",
}


def _resolve_run_settings(provider_flag: str | None) -> RunSettings:
    """Resolve provider, model, batching and pacing from the flag and the environment."""
    mode = PROVIDER_FLAG_TO_MODE.get(provider_flag or "gemini", TranslationMode.GEMINI)
    thinking_level: str | None = None
    if mode == TranslationMode.GEMINI:
        model = os.getenv("GEMINI_MODEL") or GEMINI_DEFAULT_MODEL
        thinking_level = gemini_thinking_level(model)
        max_context_summaries = GEMINI_MAX_CONTEXT_SUMMARIES
    elif mode == TranslationMode.CHATGPT:
        model = os.getenv("OPENAI_MODEL") or OPENAI_DEFAULT_MODEL
        max_context_summaries = 6
    else:
        model = os.getenv("CLAUDE_MODEL") or MODE_TO_DEFAULT_MODEL[mode]
        max_context_summaries = 10

    # On by default for Gemini only
    large_context_mode = env_bool("LARGE_CONTEXT_MODE", mode == TranslationMode.GEMINI)
    parallel_batches = _parallel_batches(mode)
    scene_threshold, min_batch_size, max_batch_size = _transubs_batch_sizes(
        mode, model, large_context_mode, parallel_batches
    )
    return RunSettings(
        mode=mode,
        provider=MODE_TO_PROVIDER[mode],
        model=model,
        scene_threshold=scene_threshold,
        min_batch_size=min_batch_size,
        max_batch_size=max_batch_size,
        max_context_summaries=int(os.getenv("MAX_CONTEXT_SUMMARIES") or max_context_summaries),
        large_context_mode=large_context_mode,
        parallel_batches=parallel_batches,
        rate_limit=_transubs_rate_limit(mode, model),
        thinking_level=thinking_level,
    )


def _build_translation_settings(
    run: RunSettings, language: str, title: str | None, description: str | None
) -> dict[str, SettingType]:
    """Build the settings for init_options."""
    default_workers = (
        CLAUDE_PARALLEL_WORKERS if run.mode == TranslationMode.CLAUDE else GEMINI_PARALLEL_WORKERS
    )
    settings: dict[str, SettingType] = {
        "provider": run.provider,
        "target_language": language,
        **READABILITY_SETTINGS,
        "model": run.model,
        "scene_threshold": run.scene_threshold,
        "min_batch_size": run.min_batch_size,
        "max_batch_size": run.max_batch_size,
        "max_context_summaries": run.max_context_summaries,
        "large_context_mode": run.large_context_mode,
        # Batches sent concurrently, each with source-text context instead of the
        # translated summaries of earlier batches (SubtitleTranslator._translate_parallel).
        "parallel_batches": run.parallel_batches,
        "max_parallel_workers": int(os.getenv("MAX_PARALLEL_WORKERS") or default_workers),
    }
    if run.mode == TranslationMode.CLAUDE and run.parallel_batches:
        settings.update(parallel_claude_settings())
    if run.rate_limit:
        settings["rate_limit"] = run.rate_limit
    settings.update(_vertex_settings(run.mode))
    if run.thinking_level:
        settings["thinking_level"] = run.thinking_level
    # The title fills the prompt's "[ for movie]"; the description becomes <description>
    settings.update({k: v for k, v in (("movie_name", title), ("description", description)) if v})

    # Resolve the instruction file via MKVConfig (same as exsubs)
    config = MKVConfig(target_language=language)
    if config.instruction_file:
        settings["instruction_file"] = str(config.instruction_file)
    return settings


def _print_configuration(run: RunSettings, settings: dict[str, SettingType]) -> None:
    console.print("\n[bold cyan]Translation Configuration:[/bold cyan]")
    console.print(f"  Provider: {run.provider}")
    console.print(f"  Model: {run.model}")
    console.print(f"  Target Language: {settings['target_language']}")
    if run.mode == TranslationMode.CLAUDE:
        console.print(f"  Effort: {claude_effort()}")
        if claude_speed(run.model):
            console.print("  Speed: fast (twice the token price)")
    if run.thinking_level:
        console.print(f"  Thinking level: {run.thinking_level}")
    if run.parallel_batches:
        console.print(
            f"  Batches: up to {run.max_batch_size} lines, "
            f"{settings['max_parallel_workers']} in parallel"
        )
    if run.rate_limit:
        console.print(f"  Rate Limit: {run.rate_limit:.0f} RPM")
    elif settings.get("use_vertex"):
        console.print("  Rate Limit: none (Vertex dynamic shared quota)")

    console.print()


def _use_proofread_instructions(settings: dict[str, SettingType]) -> None:
    """Replace the instruction file with the proofreading one, if it is there."""
    inst_file = Path(__file__).parent.parent / "instructions" / "instructions (proofread).txt"
    if inst_file.exists():
        settings["instruction_file"] = str(inst_file)
        console.print(f"  [green]Proofreading mode enabled[/green] (using {inst_file.name})")
    else:
        logger.warning(f"Proofread instructions not found at {inst_file}")


def _prepare_project(
    sub_file: Path, desired_path: Path, options: Options, run: RunSettings
) -> SubtitleProject:
    """Load the subtitles, preprocess them and batch them into scenes."""
    project = SubtitleProject(persistent=False)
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
            scene_threshold=run.scene_threshold,
            min_batch_size=run.min_batch_size,
            max_batch_size=run.max_batch_size,
        )
    return project


def _translate_project(
    project: SubtitleProject,
    options: Options,
    sub_file: Path,
    desired_path: Path,
    run: RunSettings,
    *,
    show_progress: bool,
    show_metrics: bool,
) -> None:
    """Translate the project, reusing the batches an earlier failed run saved.

    A failed or incomplete translation raises, after moving any partial output aside.
    """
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
        TranslationMetrics() if (show_metrics and run.mode == TranslationMode.GEMINI) else None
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
        if partial_path != planned_output or _output_signature(partial_path) != output_before:
            _set_aside_partial_output(partial_path)
        resume.Save(project.subtitles)
        raise
    finally:
        if progress:
            progress.detach(translator, final=True)
        if metrics:
            metrics.detach(translator)
            metrics.render(time.perf_counter() - start, total_lines, total_batches, run.rate_limit)
    resume.Clear()


def translate_srt_file(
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

    run = _resolve_run_settings(provider_flag)
    language = target_language or MKVConfig().target_language
    settings = _build_translation_settings(run, language, title, description)
    _print_configuration(run, settings)

    lang_code = MKVConfig.get_language_code(language)
    if proofread:
        _use_proofread_instructions(settings)
        # Its own output name, so proofreading never overwrites the original or a translation
        lang_code = "proofread"

    # init_options loads the instruction file; Options() alone leaves instructions unset.
    # Must stay after the proofread block above, which overrides instruction_file.
    options = init_options(**settings)

    # Display instruction file info, and confirm the instructions were actually loaded
    inst_file_raw = options.get("instruction_file")
    inst_file_path = Path(str(inst_file_raw)) if inst_file_raw else None
    _print_instruction_file(inst_file_path, options, resolved=True)

    console.print()

    desired_path = _build_translated_output_path(sub_file, lang_code)
    project = _prepare_project(sub_file, desired_path, options, run)
    _translate_project(
        project,
        options,
        sub_file,
        desired_path,
        run,
        show_progress=show_progress,
        show_metrics=show_metrics,
    )

    # Normalise the file name, then run fix-finnish-subs once
    normalised = _normalise_translated_output(sub_file, desired_path, target_language, lang_code)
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
            console.print(f"[yellow]⏭ Skipping[/yellow] {sub.name} — translation exists")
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
            console.print(f"[red]✗ Failed[/red] {sub.name}: fix-finnish-subs did not finish\n")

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
    mode_group.add_argument("--gemini", action="store_true", help="Use Gemini model (default)")
    mode_group.add_argument("--gpt", action="store_true", help="Use ChatGPT model")
    mode_group.add_argument("--claude", action="store_true", help="Use Claude model")
    parser.add_argument("-l", "--language", help="Target language (default from config)")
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
