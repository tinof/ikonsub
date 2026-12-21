import argparse
import logging
import os
import shutil
import subprocess as subprocess  # re-exported: tests patch exsubs.subprocess.run
import sys
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv
from filelock import FileLock
from rich.logging import RichHandler

from PySubtrans import (
    batch_subtitles,
    init_options,
    init_translator,
    preprocess_subtitles,
)
from PySubtrans.MKV import (
    MKVConfig,
    TranslationMode,
    VideoFile,
    filter_subtitles,
    postprocess_timecodes,
    preprocess_timecodes,
    run_diagnostics,
)
from PySubtrans.MKV.Config import (
    CLAUDE_PARALLEL_WORKERS,
    GEMINI_4_MODEL_PATTERN,
    GEMINI_DEFAULT_MODEL,
    MODE_TO_DEFAULT_MODEL,
    MODE_TO_RATE_LIMIT,
    OPENAI_DEFAULT_MODEL,
    claude_effort,
    claude_speed,
    gemini_thinking_level,
    parallel_claude_settings,
)
from PySubtrans.Options import env_bool
from PySubtrans.SubtitleProject import SubtitleProject
from PySubtrans.TranslationResume import TranslationResume
from scripts.pipeline_helpers import (
    GEMINI_3_MODEL_PATTERN,
    GEMINI_MAX_CONTEXT_SUMMARIES,
    IncompleteTranslationError,
    TranslationMetrics,
    TranslationProgress,
    _build_translated_output_path,
    _check_translation_complete,
    _determine_gemini_rate_limit,
    _env_default_mode,
    _fix_finnish_subtitles,
    _normalise_translated_output,
    _output_signature,
    _resolve_batch_sizes,
    _set_aside_partial_output,
    _using_vertex,
    _vertex_location,
    _vertex_project,
    console,
    extract_subtitles,
    verify_api_key,
    verify_dependencies,
)
from scripts.vertex_setup import setup_vertex

# Configure rich console and logging
logging.basicConfig(
    level=logging.WARNING,
    format="%(levelname)s: %(message)s",
    handlers=[RichHandler(console=console, rich_tracebacks=True)],
)
logger = logging.getLogger("exsubs")


def process_video_file(  # noqa: PLR0915 -- E5.11
    video_file: Path,
    config: MKVConfig,
    mode: TranslationMode,
    interactive: bool,
    show_progress: bool,
    show_metrics: bool = True,
    copy_local: bool = False,
    parallel_batches: bool = False,
    parallel_workers: int = 4,
    max_batch_size: int | None = None,
    min_batch_size: int | None = None,
    filter_subs: bool = True,
) -> bool:
    """Process a single video file - extract and translate subtitles.

    Return True when the file is done (translated, fixed, or already translated) and False
    when it failed. A failed or incomplete translation raises.
    """
    logger.info(f"Processing {video_file}")

    # Only process MKV files
    if not video_file.suffix.lower() == ".mkv":
        logger.warning(f"Skipping {video_file} - only MKV files are supported")
        return False

    subtitle_file = video_file.with_suffix(".srt")
    lang_code = config.get_language_code(config.target_language)
    translated_file = _build_translated_output_path(subtitle_file, lang_code)

    # Check if translated file already exists. An empty one is a failed earlier run, and
    # skipping it would leave the episode without subtitles for good.
    if translated_file.exists():
        if translated_file.stat().st_size > 0:
            logger.info(f"Skipping {video_file} - translated subtitle already exists")
            return True
        logger.warning(
            f"Empty translated subtitle found, translating again: {translated_file.name}"
        )

    # Extract subtitles if needed
    if not subtitle_file.exists():
        extraction_source = video_file
        temp_file = None

        if copy_local:
            try:
                # Create temp file
                fd, temp_path = tempfile.mkstemp(suffix=".mkv")
                os.close(fd)
                temp_file = Path(temp_path)

                # Get file size for progress
                file_size = video_file.stat().st_size
                size_gb = file_size / (1024 * 1024 * 1024)

                console.print(
                    f"[blue]Copying to local temp ({size_gb:.1f} GB):[/blue] {temp_file}"
                )
                start_copy = time.perf_counter()
                shutil.copy2(video_file, temp_file)
                copy_time = time.perf_counter() - start_copy
                speed_mb = (file_size / (1024 * 1024)) / copy_time
                console.print(
                    f"[green]✓ Copied in {copy_time:.1f}s ({speed_mb:.1f} MB/s)[/green]"
                )

                extraction_source = temp_file

            except Exception as e:
                logger.error(f"Failed to copy to local temp: {e}")
                if temp_file and temp_file.exists():
                    temp_file.unlink()
                return False

        try:
            if not extract_subtitles(
                extraction_source, subtitle_file, interactive, show_progress
            ):
                return False
        finally:
            if temp_file and temp_file.exists():
                temp_file.unlink()
                console.print(f"[dim]Removed temp file: {temp_file}[/dim]")

    # Process subtitles: preprocess → filter → postprocess
    preprocess_timecodes(subtitle_file)
    if filter_subs:
        filter_subtitles(subtitle_file)
    postprocess_timecodes(subtitle_file)

    # Translate subtitles using PySubtrans API
    try:
        translate_subtitles(
            subtitle_file,
            translated_file,
            config,
            mode,
            show_progress=show_progress,
            show_metrics=show_metrics,
            parallel_batches=parallel_batches,
            parallel_workers=parallel_workers,
            max_batch_size_arg=max_batch_size,
            min_batch_size_arg=min_batch_size,
        )

        translated_file = _normalise_translated_output(
            subtitle_file, translated_file, config.target_language, lang_code
        )

        if not translated_file.exists():
            logger.error(f"Translation produced no output file: {translated_file}")
            return False

        fixed = _fix_finnish_subtitles(translated_file) if lang_code == "fi" else True

        # Clean up the original extracted subtitle if translation succeeded
        if subtitle_file.exists():
            subtitle_file.unlink()

        return fixed

    except Exception as e:
        logger.error(f"Translation failed: {e}")
        raise


def translate_subtitles(  # noqa: PLR0915 -- E5.6
    sub_file: Path,
    out_file: Path,
    config: MKVConfig,
    mode: TranslationMode,
    show_progress: bool = True,
    show_metrics: bool = True,
    parallel_batches: bool = False,
    parallel_workers: int = 4,
    max_batch_size_arg: int | None = None,
    min_batch_size_arg: int | None = None,
):
    """Translate subtitles using PySubtrans API"""
    # Map mode to provider name
    provider_map = {
        TranslationMode.GEMINI: "Gemini",
        TranslationMode.CHATGPT: "OpenAI",
        TranslationMode.CLAUDE: "Claude",
    }

    provider = provider_map.get(mode, "Gemini")
    model = MODE_TO_DEFAULT_MODEL[mode]
    max_context_summaries = int(os.getenv("MAX_CONTEXT_SUMMARIES") or 10)
    rate_limit: float | None = None
    thinking_level: str | None = None

    # Check for large context mode
    # Default to True for Gemini, False for others, unless explicitly set
    large_context_mode = env_bool("LARGE_CONTEXT_MODE", mode == TranslationMode.GEMINI)

    if mode == TranslationMode.GEMINI:
        model = os.getenv("GEMINI_MODEL") or GEMINI_DEFAULT_MODEL
    elif mode == TranslationMode.CHATGPT:
        model = os.getenv("OPENAI_MODEL") or OPENAI_DEFAULT_MODEL
    elif mode == TranslationMode.CLAUDE:
        model = os.getenv("CLAUDE_MODEL") or model

    scene_threshold, min_batch_size, max_batch_size = _resolve_batch_sizes(
        mode,
        model,
        large_context_mode,
        parallel_batches,
        max_batch_size_arg,
        min_batch_size_arg,
    )

    if mode == TranslationMode.GEMINI:
        max_context_summaries = int(
            os.getenv("MAX_CONTEXT_SUMMARIES") or GEMINI_MAX_CONTEXT_SUMMARIES
        )
        thinking_level = gemini_thinking_level(model)

        use_vertex = _using_vertex()
        if use_vertex:
            # Vertex uses dynamic shared quota - there is no fixed RPM to respect;
            # transient 429s are absorbed by the client's exponential backoff
            rate_limit = None
        else:
            rate_limit = _determine_gemini_rate_limit(model)
            os.environ.setdefault("GEMINI_RATE_LIMIT", str(int(rate_limit)))

        settings_vertex: dict[str, str | bool] = {"use_vertex": use_vertex}
        if use_vertex:
            project = _vertex_project()
            location = _vertex_location()
            if project:
                settings_vertex["vertex_project"] = project
            if location:
                settings_vertex["vertex_location"] = location
    elif mode == TranslationMode.CHATGPT:
        max_context_summaries = int(os.getenv("MAX_CONTEXT_SUMMARIES") or 6)
        settings_vertex = {}
        try:
            base_rate = os.getenv("OPENAI_RATE_LIMIT") or MODE_TO_RATE_LIMIT.get(
                mode, ""
            )
            rate_limit = float(base_rate) if base_rate else None
        except ValueError:
            rate_limit = None
    else:
        rate_value = (
            mode == TranslationMode.CLAUDE and os.getenv("CLAUDE_RATE_LIMIT")
        ) or MODE_TO_RATE_LIMIT.get(mode)
        if rate_value:
            try:
                rate_limit = float(rate_value)
            except ValueError:
                rate_limit = None
        settings_vertex = {}

    # Determine temperature
    env_temp = os.getenv("LLM_TEMPERATURE")
    if mode == TranslationMode.GEMINI:
        env_temp = os.getenv("GEMINI_TEMPERATURE") or env_temp
    elif mode == TranslationMode.CHATGPT:
        env_temp = os.getenv("OPENAI_TEMPERATURE") or env_temp

    # Gemini 3.x is documented to degrade (repetition loops) at reduced temperature, so it keeps
    # the model default; other providers benefit from a low temperature on a format-critical task.
    default_temperature = 1.0 if GEMINI_3_MODEL_PATTERN.search(model or "") else 0.3

    try:
        temperature = float(env_temp) if env_temp else default_temperature
    except ValueError:
        temperature = default_temperature

    # Create PySubtrans options
    settings = {
        "provider": provider,
        "target_language": config.target_language,
        "temperature": temperature,
        # Preprocessing is invoked explicitly below; postprocess_translation is read by
        # SubtitleTranslator to enable the SubtitleProcessor pass over the translation.
        "preprocess_subtitles": True,
        "postprocess_translation": True,
        # Source cues are already well formed, so preprocessing does per-line cleanup plus
        # continuation merging only: blind short-line merging and duration-splitting would
        # change cue structure unsafely, and splitting re-creates short display times.
        "merge_line_duration": 0.0,
        "max_line_duration": 0.0,
        # Rapid-fire fragments of one sentence are merged (text + timing atomically) before
        # translation, so each numbered line has a budget the model can actually meet.
        # Otherwise the model condenses across lines itself and desynchronises the timings.
        "merge_continuation_duration": 1.5,
        "merge_continuation_gap": 0.3,
        # Reject batches where a translation blows its display-time budget - the signature
        # of content shifted onto the wrong line number - and retry them.
        "max_translation_cps": 25.0,
        "break_long_lines": True,
        "max_single_line_length": 42,
        "min_single_line_length": 8,
        "normalise_dialog_tags": True,
        "break_dialog_on_one_line": True,
        "whitespaces_to_newline": False,
        # standard_filler_words is English-only, so it would not fire on the translation
        "remove_filler_words": False,
        # Give the model the duration and character budget for each line so it knows which
        # lines must be condensed - it cannot compute CPS otherwise.
        "include_line_timings": True,
        "target_cps": 15.0,
        "model": model,
        "scene_threshold": scene_threshold,
        "min_batch_size": min_batch_size,
        "max_batch_size": max_batch_size,
        "max_context_summaries": max_context_summaries,
        "large_context_mode": large_context_mode,
        "parallel_batches": parallel_batches,
        "max_parallel_workers": parallel_workers,
    }
    if mode == TranslationMode.CLAUDE and parallel_batches:
        settings.update(parallel_claude_settings())

    if rate_limit:
        settings["rate_limit"] = rate_limit

    if settings_vertex:
        settings.update(settings_vertex)

    if thinking_level:
        settings["thinking_level"] = thinking_level

    # Set instruction file if it exists
    if config.instruction_file and config.instruction_file.exists():
        settings["instruction_file"] = str(config.instruction_file)

    # init_options loads the instruction file - constructing Options directly leaves the
    # instructions unset, silently falling back to the generic English defaults.
    options = init_options(**settings)

    # Display model information
    console.print("\n[bold cyan]Translation Configuration:[/bold cyan]")
    console.print(f"  Provider: {provider}")
    console.print(f"  Model: {model}")
    console.print(f"  Target Language: {config.target_language}")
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
    if rate_limit:
        console.print(f"  Rate Limit: {rate_limit:.0f} RPM")
    elif settings_vertex.get("use_vertex"):
        console.print("  Rate Limit: none (Vertex dynamic shared quota)")

    # Display instruction file info, and confirm the instructions were actually loaded
    if config.instruction_file and config.instruction_file.exists():
        console.print(f"  Instructions: {config.instruction_file}")
        loaded_instructions = options.get_str("instructions") or ""
        summary = " ".join(loaded_instructions.split())[:60]
        if summary:
            console.print(f"  [dim]Loaded: {summary}...[/dim]")
        else:
            console.print("  [yellow]Warning: instructions failed to load[/yellow]")
    elif config.instruction_file:
        console.print(
            f"  Instructions: {config.instruction_file} [yellow](not found)[/yellow]"
        )
    else:
        console.print("  Instructions: [dim]None[/dim]")

    console.print()

    # Create subtitle project
    project = SubtitleProject(persistent=False)
    project.InitialiseProject(str(sub_file), str(out_file))
    project.UpdateProjectSettings(options)

    # Preprocess explicitly: UpdateProjectSettings filters to DEFAULT_PROJECT_SETTINGS, so the
    # preprocess_subtitles flag never reaches anything that acts on it.
    if project.subtitles and project.subtitles.originals:
        preprocess_subtitles(project.subtitles, options)

    # Batch subtitles for translation
    batch_subtitles(
        project.subtitles,
        scene_threshold=scene_threshold,
        min_batch_size=min_batch_size,
        max_batch_size=max_batch_size,
    )
    resume = TranslationResume(options, out_file)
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

    # Translate
    translator = init_translator(options)
    resume.Attach(translator)
    metrics = (
        TranslationMetrics()
        if (show_metrics and mode == TranslationMode.GEMINI)
        else None
    )
    progress = TranslationProgress() if show_progress else None
    start_time = time.perf_counter()
    planned_output = Path(
        project.subtitles.outputpath
        if project.subtitles and project.subtitles.outputpath
        else out_file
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
        # path, so the episode is not skipped as done and fix-finnish-subs never sees them.
        # A file this run did not write (an earlier, finished translation) stays where it is.
        saved_path = project.subtitles.outputpath if project.subtitles else None
        partial_path = Path(saved_path) if saved_path else out_file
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
            elapsed = time.perf_counter() - start_time
            metrics.render(elapsed, total_lines, total_batches, rate_limit)
    resume.Clear()


def process_directory(
    config: MKVConfig,
    mode: TranslationMode,
    interactive: bool,
    show_progress: bool,
    copy_local: bool = False,
    parallel_batches: bool = False,
    parallel_workers: int = 4,
    max_batch_size: int | None = None,
    min_batch_size: int | None = None,
    filter_subs: bool = True,
    show_metrics: bool = True,
) -> int:
    """Process all MKV files in the current directory. Return 1 if any file failed."""
    # Get all MKV files and sort them
    video_files = list(Path().glob("*.mkv"))

    # Filter out files that don't actually exist (symbolic links, etc.)
    existing_files = [f for f in video_files if f.exists() and f.is_file()]

    # Convert to VideoFile objects and sort
    sorted_files = sorted([VideoFile(f) for f in existing_files])

    if not sorted_files:
        logger.warning("No MKV files found in current directory")
        return 0

    console.print("\n[bold]Starting subtitle processing[/bold]")

    # Track statistics
    stats = {"processed": 0, "skipped": 0, "failed": 0}

    for video_file in sorted_files:
        try:
            subtitle_file = video_file.path.with_suffix(".srt")
            lang_code = config.get_language_code(config.target_language)
            translated_file = _build_translated_output_path(subtitle_file, lang_code)

            # Same rule as process_video_file: an empty file is a failed earlier run
            if translated_file.exists() and translated_file.stat().st_size > 0:
                console.print(
                    f"[yellow]⏭ Skipping[/yellow] {video_file.path.name} - translation exists"
                )
                stats["skipped"] += 1
            else:
                console.print(f"[blue]⚙ Processing[/blue] {video_file.path.name}")
                succeeded = process_video_file(
                    video_file.path,
                    config,
                    mode,
                    interactive,
                    show_progress,
                    show_metrics=show_metrics,
                    copy_local=copy_local,
                    parallel_batches=parallel_batches,
                    parallel_workers=parallel_workers,
                    max_batch_size=max_batch_size,
                    min_batch_size=min_batch_size,
                    filter_subs=filter_subs,
                )
                if succeeded:
                    stats["processed"] += 1
                    console.print(f"[green]✓ Completed[/green] {video_file.path.name}")
                else:
                    stats["failed"] += 1
                    console.print(f"[red]✗ Failed[/red] {video_file.path.name}")

        except IncompleteTranslationError as e:
            stats["failed"] += 1
            logger.error(f"Error processing {video_file.path.name}: {e}")
        except Exception as e:
            stats["failed"] += 1
            logger.exception(f"Error processing {video_file.path.name}: {e}")

        console.print("─" * 40)

    # Print summary
    console.print("\n[bold]Processing Summary[/bold]")
    console.print(f"Processed: {stats['processed']}")
    console.print(f"Skipped: {stats['skipped']}")
    console.print(f"Failed: {stats['failed']}")

    return 1 if stats["failed"] else 0


def main():  # noqa: PLR0915 -- E5.9
    parser = argparse.ArgumentParser(
        description="Extract and translate subtitles from MKV files"
    )
    parser.add_argument("file", nargs="?", help="MKV file to process (optional)")

    # Create a mutually exclusive group for translation modes
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--gemini",
        action="store_const",
        dest="mode",
        const=TranslationMode.GEMINI,
        help="Use Gemini model",
    )
    mode_group.add_argument(
        "--gpt",
        action="store_const",
        dest="mode",
        const=TranslationMode.CHATGPT,
        help="Use ChatGPT model",
    )
    mode_group.add_argument(
        "--claude",
        action="store_const",
        dest="mode",
        const=TranslationMode.CLAUDE,
        help="Use Claude model",
    )

    parser.add_argument("-l", "--language", help="Target language")
    parser.add_argument(
        "--no-filter",
        action="store_true",
        help="Disable subtitle filtering (preserve music cues, fonts, effects, etc.)",
    )
    parser.add_argument(
        "--no-progress", action="store_true", help="Disable progress bars"
    )
    parser.add_argument(
        "--no-metrics",
        action="store_true",
        help="Do not print end-of-run translation metrics",
    )
    parser.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Interactive mode - manually select subtitle track to extract",
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Run system diagnostics to identify performance bottlenecks",
    )
    parser.add_argument(
        "--setup-vertex",
        action="store_true",
        help="Verify Google Cloud CLI + ADC and write persistent Vertex defaults to your shell profile",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Answer yes to prompts during --setup-vertex",
    )
    parser.add_argument(
        "--copy-local",
        action="store_true",
        help="Copy MKV file to local temporary directory before processing (useful for network mounts)",
    )
    parser.add_argument(
        "--parallel",
        action="store_true",
        help="Enable parallel batch translation (faster but disables inter-batch context and streaming)",
    )
    parser.add_argument(
        "--no-parallel",
        action="store_true",
        help="Disable parallel batch translation (force sequential mode)",
    )
    parser.add_argument(
        "--parallel-workers",
        type=int,
        default=None,
        help="Number of parallel workers for batch translation (default: 4, or 8 for Gemini 3.0)",
    )
    parser.add_argument(
        "--max-batch-size",
        type=int,
        help="Maximum lines per batch (default: 150 in parallel mode, else the mode default, "
        "600 for Gemini large-context mode); overrides MAX_BATCH_SIZE",
    )
    parser.add_argument(
        "--min-batch-size",
        type=int,
        help="Minimum lines per batch; overrides MIN_BATCH_SIZE",
    )
    args = parser.parse_args()

    # Load environment variables
    load_dotenv()

    # Run diagnostics if requested
    if args.diagnose:
        run_diagnostics(console)
        return 0

    # Vertex setup assistant
    if args.setup_vertex:
        return setup_vertex(yes=args.yes)

    # Initialize config
    if args.language:
        if args.language not in MKVConfig.SUPPORTED_LANGUAGES:
            logger.error(f"Unsupported language: {args.language}")
            logger.info(
                f"Supported languages: {', '.join(MKVConfig.SUPPORTED_LANGUAGES)}"
            )
            sys.exit(1)
        config = MKVConfig(target_language=args.language)
    else:
        config = MKVConfig()

    # Determine translation mode
    env_mode = _env_default_mode()
    mode = args.mode or env_mode or config.default_translation_mode

    # Gemini on Vertex and Claude run parallel batches by default, as in transubs. Vertex
    # has no RPM limit to pace; a Gemini API key keeps sequential mode unless --parallel
    # is given.
    parallel_default = mode == TranslationMode.CLAUDE or (
        mode == TranslationMode.GEMINI and _using_vertex()
    )
    if parallel_default and not args.no_parallel:
        args.parallel = True

    # Set defaults for parallel mode if enabled. The parallel batch sizes are applied in
    # translate_subtitles, below explicit --max-batch-size and MAX_BATCH_SIZE.
    if args.parallel and args.parallel_workers is None:
        # Claude: the measured count (F8.1). Others: high-concurrency models (Gemini 3)
        args.parallel_workers = (
            CLAUDE_PARALLEL_WORKERS if mode == TranslationMode.CLAUDE else 8
        )

    # Fallback default for workers if not parallel or not set
    if args.parallel_workers is None:
        args.parallel_workers = 4

    # Verify dependencies
    verify_dependencies(config.get_language_code(config.target_language))
    verify_api_key(mode)

    # Use file lock with proper error handling
    lock_dir = os.path.expanduser("~/.cache")
    os.makedirs(lock_dir, exist_ok=True)
    lock = FileLock(os.path.join(lock_dir, "exsubs.lock"))

    try:
        with lock.acquire(timeout=5):
            try:
                # Create processor with progress control
                show_progress = not args.no_progress
                show_metrics = not args.no_metrics

                filter_subs = not args.no_filter

                if args.file:
                    # Process single file
                    succeeded = process_video_file(
                        Path(args.file),
                        config,
                        mode,
                        args.interactive,
                        show_progress,
                        show_metrics,
                        copy_local=args.copy_local,
                        parallel_batches=args.parallel,
                        parallel_workers=args.parallel_workers,
                        max_batch_size=args.max_batch_size,
                        min_batch_size=args.min_batch_size,
                        filter_subs=filter_subs,
                    )
                    return 0 if succeeded else 1

                # Process all MKV files in current directory
                return process_directory(
                    config,
                    mode,
                    args.interactive,
                    show_progress,
                    copy_local=args.copy_local,
                    parallel_batches=args.parallel,
                    parallel_workers=args.parallel_workers,
                    max_batch_size=args.max_batch_size,
                    min_batch_size=args.min_batch_size,
                    filter_subs=filter_subs,
                    show_metrics=show_metrics,
                )

            except IncompleteTranslationError as e:
                logger.error(f"Processing error: {e}")
                return 1
            except Exception as e:
                logger.exception(f"Processing error: {e}")
                return 1
    except TimeoutError:
        logger.error("Could not acquire lock - another instance might be running")
        return 1
    except Exception as e:
        logger.exception(f"Unexpected error: {e}")
        return 1
    finally:
        if lock.is_locked:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
