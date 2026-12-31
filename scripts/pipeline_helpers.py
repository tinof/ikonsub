"""Pipeline helpers shared by the exsubs and transubs CLIs: output paths, partial
output, the completeness check, the Finnish fixer, metrics, progress and model settings."""

import logging
import os
import shutil
import statistics
import subprocess
import sys
import threading
from pathlib import Path

import regex
from rich.console import Console
from rich.markup import escape

from PySubtrans.Helpers.Localization import _
from PySubtrans.MKV import (
    TranslationMode,
    extract_track_with_progress,
    get_mkv_subtitle_tracks,
    select_best_track_with_fallback,
    select_track_interactively,
)
from PySubtrans.MKV.Config import (
    CLAUDE_PARALLEL_MAX_BATCH_SIZE,
    CLAUDE_PARALLEL_MIN_BATCH_SIZE,
    CLAUDE_PARALLEL_SCENE_THRESHOLD,
    MODE_TO_ALT_ENV,
    MODE_TO_ENV,
)
from PySubtrans.Options import Options, env_bool
from PySubtrans.SubtitleProject import SubtitleProject
from PySubtrans.SubtitleTranslator import SubtitleTranslator
from PySubtrans.TranslationResume import PARTIAL_OUTPUT_SUFFIX

console = Console()
logger = logging.getLogger("exsubs")

GEMINI_SCENE_THRESHOLD = 240.0
GEMINI_MIN_BATCH_SIZE = 80
GEMINI_MAX_BATCH_SIZE = 180
GEMINI_STANDARD_RATE_LIMIT = 150.0
GEMINI_FLASH_RATE_LIMIT = 1000.0
GEMINI_FLASH_MODEL_SUFFIX = "flash"
GEMINI_MAX_CONTEXT_SUMMARIES = 6

# Flash preview tuned defaults
FLASH_SCENE_THRESHOLD = 300.0
FLASH_MIN_BATCH_SIZE = 100
FLASH_MAX_BATCH_SIZE = 220

# Large-context mode defaults, matching SubtitleBatcher
LARGE_CONTEXT_SCENE_THRESHOLD = 300.0
LARGE_CONTEXT_MIN_BATCH_SIZE = 1
LARGE_CONTEXT_MAX_BATCH_SIZE = 600

# Parallel batches default to 150 lines. A blind A/B on four episodes (transubs,
# gemini-4-argon, 2026-10-23) scored 150-line parallel batches level with one sequential
# run of 600-line batches and 300-line parallel batches lower; 60-minute episodes went
# from ~9 minutes to ~2.
PARALLEL_MAX_BATCH_SIZE = 150

LANGUAGE_SUFFIX_PATTERN = regex.compile(
    r"^\.[a-z]{2,3}(?:-[a-z]{2,3})?$", regex.IGNORECASE
)

# Gemini 3.x and later should be left at the default temperature (Gemini 4 ignores
# temperature, and so does gemini-helium, whose name has no version number)
GEMINI_3_MODEL_PATTERN = regex.compile(r"gemini-(?:[3-9]|helium)", regex.IGNORECASE)
GEMINI_3_TEMPERATURE = 1.0
DEFAULT_TEMPERATURE = 0.3

# Readability limits handed to fix-finnish-subs, matching the translation prompt budget
FINNISH_FIXER_WIDTH_LIMIT = 42
FINNISH_FIXER_MAX_CPS = 17.0
FINNISH_FIXER_TARGET_CPS = 15.0
FINNISH_FIXER_COMMAND = "fix-finnish-subs"

# The preprocessing, prompt-budget and validation settings both scripts pass to
# init_options. CLAUDE.md ("Finnish Readability Pipeline") explains the contract.
READABILITY_SETTINGS: dict[str, bool | int | float] = {
    # The scripts call preprocess_subtitles themselves; postprocess_translation is the
    # key SubtitleTranslator reads to run SubtitleProcessor over the translation.
    "preprocess_subtitles": True,
    "postprocess_translation": True,
    # Never split a cue by duration before translation (the Options default splits at
    # 4 s). It added ~30 lines per episode and handed the model sentence fragments,
    # without fixing any timing: text and time are divided in the same proportion.
    "max_line_duration": 0.0,
    # Merge rapid-fire fragments of one sentence (text + timing atomically) before
    # translation, so each numbered line has a budget the model can actually meet.
    # Otherwise the model condenses across lines itself and desynchronises the timings.
    "merge_continuation_duration": 1.5,
    "merge_continuation_gap": 0.3,
    # Reject batches where a translation blows its display-time budget - the signature
    # of content shifted onto the wrong line number - and retry them.
    "max_translation_cps": 25.0,
    "break_long_lines": True,
    "max_single_line_length": FINNISH_FIXER_WIDTH_LIMIT,
    "min_single_line_length": 8,
    "normalise_dialog_tags": True,
    "break_dialog_on_one_line": True,
    "whitespaces_to_newline": False,
    # standard_filler_words is English-only, so it would not fire on the translation
    "remove_filler_words": False,
    # Give the model the duration and character budget for each line so it knows which
    # lines must be condensed - it cannot compute CPS otherwise.
    "include_line_timings": True,
    "target_cps": FINNISH_FIXER_TARGET_CPS,
}


class IncompleteTranslationError(Exception):
    """The translation stopped early or left lines untranslated."""


def _looks_like_language_suffix(suffix: str) -> bool:
    """Return True if suffix resembles a language identifier."""
    return bool(LANGUAGE_SUFFIX_PATTERN.match(suffix))


def _build_translated_output_path(subtitle_file: Path, lang_code: str) -> Path:
    """Generate output path replacing existing language suffix with target code."""
    extension = subtitle_file.suffix or ".srt"
    filename = subtitle_file.name
    lang_code = lang_code.lower()

    if extension:
        base_name = filename[: -len(extension)]
    else:
        base_name = filename

    while True:
        dot_index = base_name.rfind(".")
        if dot_index == -1:
            break
        candidate = base_name[dot_index:]
        if not _looks_like_language_suffix(candidate):
            break
        base_name = base_name[:dot_index]

    return subtitle_file.parent / f"{base_name}.{lang_code}{extension}"


def _normalise_translated_output(
    subtitle_file: Path, desired_file: Path, target_language: str | None, lang_code: str
) -> Path:
    """Ensure translated subtitles end up at the desired path."""
    if desired_file.exists():
        return desired_file

    suffix = subtitle_file.suffix or ".srt"
    stem_with_lang = subtitle_file.stem
    candidates: list[Path] = [
        subtitle_file.with_name(f"{stem_with_lang}.translated{suffix}"),
        subtitle_file.with_name(f"{stem_with_lang}.{lang_code}{suffix}"),
    ]

    if target_language:
        candidates.append(
            subtitle_file.with_name(
                f"{stem_with_lang}.{target_language.lower()}{suffix}"
            )
        )

    seen: set[str] = set()
    ordered: list[Path] = []
    for candidate in candidates:
        key = str(candidate)
        if key not in seen:
            ordered.append(candidate)
            seen.add(key)

    for candidate in ordered:
        if candidate.exists():
            try:
                candidate.rename(desired_file)
                logger.info(
                    f"Renamed translated subtitles from {candidate.name} to {desired_file.name}"
                )
                return desired_file
            except Exception as exc:
                logger.error(
                    f"Failed to rename translated subtitles {candidate} -> {desired_file}: {exc}"
                )
                return candidate

    return desired_file


def _sisusub_ai_review_enabled() -> bool:
    """Whether fix-finnish-subs may run its AI review pass (off unless SISUSUB_AI_REVIEW is true).

    The pass makes one Gemini call per flagged cue: about 12 minutes and $1.50 an episode in the
    2026-10-23 pipeline review (sisusub docs/pipeline-review-2026-10-23.md).
    """
    return env_bool("SISUSUB_AI_REVIEW", False)


def _output_signature(path: Path) -> tuple[int, int] | None:
    """Return the size and mtime of an output file, or None when it does not exist."""
    try:
        stat = path.stat()
    except OSError:
        return None
    return (stat.st_size, stat.st_mtime_ns)


def _set_aside_partial_output(translated_file: Path) -> Path | None:
    """Move a partial translation away from the final path, so a later run retries the file."""
    if not translated_file.exists():
        return None

    partial_file = translated_file.with_name(
        translated_file.name + PARTIAL_OUTPUT_SUFFIX
    )
    try:
        translated_file.replace(partial_file)
    except OSError as e:
        logger.error(
            _("Could not move partial translation {file} aside: {error}").format(
                file=translated_file, error=e
            )
        )
        try:
            translated_file.unlink()
        except OSError:
            logger.error(
                _("Partial translation left at {file}").format(file=translated_file)
            )
        return None

    logger.warning(
        _("Partial translation kept as {file}").format(file=partial_file.name)
    )
    return partial_file


def _check_translation_complete(
    project: SubtitleProject, translator: SubtitleTranslator
) -> None:
    """Raise IncompleteTranslationError unless every line has a translation."""
    if translator.aborted:
        raise IncompleteTranslationError(_("Translation was aborted"))

    subtitles = project.subtitles
    if subtitles and subtitles.all_translated:
        return

    total = subtitles.linecount if subtitles else 0
    missing = (
        sum(
            len(batch.untranslated)
            for scene in subtitles.scenes
            for batch in scene.batches
        )
        if subtitles and subtitles.scenes
        else total
    )
    raise IncompleteTranslationError(
        _(
            "Translation incomplete: {missing} of {total} lines untranslated, {errors} errors"
        ).format(missing=missing, total=total, errors=len(translator.errors))
    )


def _fix_finnish_subtitles(
    translated_file: Path, *, verbose_variable: str | None = "EXSUBS_FIXER_VERBOSE"
) -> bool:
    """
    Run fix-finnish-subs on the translated subtitle file. Return False if it failed.

    `verbose_variable` names the environment variable that adds `--verbose`; transubs passes
    None, since only exsubs has one.

    This runs exactly once: the fixer chain is not idempotent (merge fixers chain further and
    the gap fixer re-shifts timings), so re-running it on failure degrades the output. For the
    same reason it has no timeout: a killed fixer can leave a half-fixed file.
    """
    if not translated_file.exists():
        logger.warning(f"Cannot fix subtitles; {translated_file} does not exist")
        return False

    report_file = translated_file.with_stem(
        translated_file.stem + "_unfixed"
    ).with_suffix(".txt")

    command = [
        FINNISH_FIXER_COMMAND,
        str(translated_file),
        "--report",
        str(report_file),
        "--width-limit",
        str(FINNISH_FIXER_WIDTH_LIMIT),
        "--max-cps",
        str(FINNISH_FIXER_MAX_CPS),
        "--cps-target",
        str(FINNISH_FIXER_TARGET_CPS),
    ]

    if not _sisusub_ai_review_enabled():
        command.append("--no-ai-review")

    if verbose_variable and os.getenv(verbose_variable):
        command.append("--verbose")

    try:
        result = subprocess.run(command, check=False)
    except OSError as e:
        logger.error(_("Could not run fix-finnish-subs: {error}").format(error=e))
        return False

    if result.returncode == 0:
        logger.info(f"Fixed subtitles with fix-finnish-subs: {translated_file.name}")
    else:
        logger.error(
            _(
                "fix-finnish-subs returned non-zero exit status {status} for {file}"
            ).format(status=result.returncode, file=translated_file)
        )

    if report_file.exists():
        console.print(f"  Readability report: {report_file}")

    return result.returncode == 0


class TranslationMetrics:
    """Collect batched translation statistics for user feedback."""

    def __init__(self):
        self._lock = threading.Lock()
        self._attached = False
        self._batch_count = 0
        self._total_lines = 0
        self._line_counts: list[int] = []
        self._prompt_tokens: list[int] = []
        self._output_tokens: list[int] = []
        self._total_tokens: list[int] = []

    def attach(self, translator):
        if self._attached:
            return
        translator.events.batch_translated.connect(self._on_batch_translated)
        self._attached = True

    def detach(self, translator):
        if not self._attached:
            return
        translator.events.batch_translated.disconnect(self._on_batch_translated)
        self._attached = False

    def has_data(self) -> bool:
        return self._batch_count > 0

    def render(
        self,
        elapsed_seconds: float,
        expected_lines: int,
        expected_batches: int,
        rate_limit: float | None,
    ):
        if not self.has_data():
            return

        avg_lines = statistics.fmean(self._line_counts) if self._line_counts else 0.0
        max_lines = max(self._line_counts) if self._line_counts else 0
        avg_prompt = (
            statistics.fmean(self._prompt_tokens) if self._prompt_tokens else 0.0
        )
        avg_output = (
            statistics.fmean(self._output_tokens) if self._output_tokens else 0.0
        )
        avg_total = statistics.fmean(self._total_tokens) if self._total_tokens else 0.0
        max_total = max(self._total_tokens) if self._total_tokens else 0

        lines_per_minute = 0.0
        if elapsed_seconds > 0:
            lines_per_minute = (self._total_lines / elapsed_seconds) * 60.0

        console.print("\n[bold]Gemini Translation Metrics[/bold]")
        console.print(
            f"Batches translated: {self._batch_count}/{expected_batches or self._batch_count}"
        )
        console.print(
            f"Lines processed: {self._total_lines}/{expected_lines or self._total_lines}"
        )
        console.print(f"Lines per batch (avg/max): {avg_lines:.1f}/{max_lines}")
        if self._total_tokens:
            console.print(
                f"Token usage avg (prompt/output/total): {avg_prompt:.0f}/{avg_output:.0f}/{avg_total:.0f}"
            )
            console.print(f"Peak total tokens: {max_total}")
        console.print(
            f"Throughput: {lines_per_minute:.1f} lines/min ({elapsed_seconds:.1f}s elapsed)"
        )
        if rate_limit:
            console.print(f"Applied rate limit: {rate_limit:.0f} RPM")

    def _on_batch_translated(self, _sender, batch) -> None:
        with self._lock:
            line_count = batch.size or 0
            self._batch_count += 1
            self._total_lines += line_count
            self._line_counts.append(line_count)

            translation = getattr(batch, "translation", None)
            if translation and isinstance(translation.content, dict):
                self._append_token(
                    self._prompt_tokens, translation.content.get("prompt_tokens")
                )
                self._append_token(
                    self._output_tokens, translation.content.get("output_tokens")
                )
                self._append_token(
                    self._total_tokens, translation.content.get("total_tokens")
                )

    def _append_token(self, bucket: list[int], value):
        if isinstance(value, (int, float)):
            bucket.append(int(value))


class TranslationProgress:
    """Lightweight progress line updated on translation events."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdout
        self._file: Path | None = None
        self._total_scenes = 0
        self._done_scenes = 0
        self._total_batches = 0
        self._done_batches = 0
        self._total_lines = 0
        self._done_lines = 0
        self._last_len = 0

    def attach(self, translator, file_path: Path, total_lines: int):
        self._file = file_path
        self._total_lines = total_lines
        translator.events.preprocessed.connect(self._on_pre)
        translator.events.batch_translated.connect(self._on_batch)
        translator.events.scene_translated.connect(self._on_scene)

    def detach(self, translator, final: bool = False):
        try:
            translator.events.preprocessed.disconnect(self._on_pre)
            translator.events.batch_translated.disconnect(self._on_batch)
            translator.events.scene_translated.disconnect(self._on_scene)
        except Exception:
            pass
        self._render(final=True)

    def _on_pre(self, _s, scenes):
        self._total_scenes = len(scenes)
        self._total_batches = sum(len(sc.batches) for sc in scenes)
        self._render()

    def _on_batch(self, _s, batch):
        self._done_batches += 1
        self._done_lines += batch.size or 0
        self._render()

    def _on_scene(self, _s, **kwargs):
        # Accept keyword argument 'scene' from signal
        self._done_scenes += 1
        self._render()

    def _render(self, final: bool = False):
        if not self._file:
            return
        parts = [
            f"Translating {self._file.name}",
            f"scenes {self._done_scenes}/{self._total_scenes}",
            f"batches {self._done_batches}/{self._total_batches}",
        ]
        if self._total_lines:
            parts.append(f"lines {self._done_lines}/{self._total_lines}")
        msg = " | ".join(parts)
        pad = ""
        if len(msg) < self._last_len:
            pad = " " * (self._last_len - len(msg))
        self.stream.write(msg + pad + ("\n" if final else "\r"))
        self.stream.flush()
        self._last_len = len(msg)


def _print_instruction_file(
    instruction_file: Path | None, options: Options, resolved: bool = False
) -> None:
    """Show the instruction file and an excerpt of the instructions that really loaded.

    With resolved, init_options was given this file. It also searches the user and
    package folders and raises when it finds nothing, so the path is not checked here.
    """
    if not instruction_file:
        console.print("  Instructions: [dim]None[/dim]")
        return
    if not resolved and not instruction_file.exists():
        console.print(
            f"  Instructions: {instruction_file} [yellow](not found)[/yellow]"
        )
        return
    console.print(f"  Instructions: {instruction_file}")
    summary = " ".join((options.get_str("instructions") or "").split())[:60]
    if summary:
        console.print(f"  [dim]Loaded: {escape(summary)}...[/dim]")
    else:
        console.print("  [yellow]Warning: instructions failed to load[/yellow]")


def _normalise_model_name(model: str | None) -> str | None:
    if not model:
        return None
    return model.lower().split("/")[-1]


def _resolve_temperature(mode: TranslationMode, model: str | None) -> float:
    """The temperature for a run: GEMINI_TEMPERATURE or OPENAI_TEMPERATURE, then
    LLM_TEMPERATURE, then the default for the model.

    Gemini 3.x is documented to degrade (repetition loops) at reduced temperature, so it
    keeps the model default; other providers benefit from a low temperature on a
    format-critical task."""
    value = os.getenv("LLM_TEMPERATURE")
    if mode == TranslationMode.GEMINI:
        value = os.getenv("GEMINI_TEMPERATURE") or value
    elif mode == TranslationMode.CHATGPT:
        value = os.getenv("OPENAI_TEMPERATURE") or value

    if value:
        try:
            return float(value)
        except ValueError:
            pass
    if GEMINI_3_MODEL_PATTERN.search(model or ""):
        return GEMINI_3_TEMPERATURE
    return DEFAULT_TEMPERATURE


def _determine_gemini_rate_limit(model: str | None) -> float:
    normalised = _normalise_model_name(model)
    if normalised and GEMINI_FLASH_MODEL_SUFFIX in normalised:
        return GEMINI_FLASH_RATE_LIMIT
    return GEMINI_STANDARD_RATE_LIMIT


def _resolve_batch_sizes(
    mode: TranslationMode,
    model: str | None,
    large_context_mode: bool,
    parallel_batches: bool,
    max_batch_size_arg: int | None,
    min_batch_size_arg: int | None,
) -> tuple[float, int, int]:
    """Return (scene_threshold, min_batch_size, max_batch_size).

    Precedence, lowest first: mode/model defaults, then the SCENE_THRESHOLD, MIN_BATCH_SIZE
    and MAX_BATCH_SIZE env vars, then the parallel default (when MAX_BATCH_SIZE is unset),
    then the --max-batch-size/--min-batch-size arguments.
    """
    if mode == TranslationMode.GEMINI and large_context_mode:
        # Large-context mode leaves batching to SubtitleBatcher's large defaults
        scene_threshold = LARGE_CONTEXT_SCENE_THRESHOLD
        min_batch_size = LARGE_CONTEXT_MIN_BATCH_SIZE
        max_batch_size = LARGE_CONTEXT_MAX_BATCH_SIZE
    elif mode == TranslationMode.GEMINI:
        normalised = _normalise_model_name(model)
        if normalised and GEMINI_FLASH_MODEL_SUFFIX in normalised:
            scene_threshold = FLASH_SCENE_THRESHOLD
            min_batch_size = FLASH_MIN_BATCH_SIZE
            max_batch_size = FLASH_MAX_BATCH_SIZE
        else:
            scene_threshold = GEMINI_SCENE_THRESHOLD
            min_batch_size = GEMINI_MIN_BATCH_SIZE
            max_batch_size = GEMINI_MAX_BATCH_SIZE
    elif mode == TranslationMode.CHATGPT:
        scene_threshold, min_batch_size, max_batch_size = 120.0, 30, 100
    elif mode == TranslationMode.CLAUDE and parallel_batches:
        scene_threshold = CLAUDE_PARALLEL_SCENE_THRESHOLD
        min_batch_size = CLAUDE_PARALLEL_MIN_BATCH_SIZE
        max_batch_size = CLAUDE_PARALLEL_MAX_BATCH_SIZE
    else:
        scene_threshold, min_batch_size, max_batch_size = 60.0, 10, 50

    scene_threshold = float(os.getenv("SCENE_THRESHOLD") or scene_threshold)
    min_batch_size = int(os.getenv("MIN_BATCH_SIZE") or min_batch_size)
    max_batch_size = int(os.getenv("MAX_BATCH_SIZE") or max_batch_size)

    if (
        parallel_batches
        and mode != TranslationMode.CLAUDE
        and not os.getenv("MAX_BATCH_SIZE")
    ):
        # Smaller batches keep the parallel workers busy. Claude has its own measured
        # parallel sizes above.
        max_batch_size = PARALLEL_MAX_BATCH_SIZE

    if max_batch_size_arg:
        max_batch_size = max_batch_size_arg

    if min_batch_size_arg:
        min_batch_size = min_batch_size_arg
    elif min_batch_size > max_batch_size:
        # SubtitleBatcher rejects min > max; only an explicit --min-batch-size may do that
        min_batch_size = max_batch_size

    return scene_threshold, min_batch_size, max_batch_size


def _using_vertex() -> bool:
    return env_bool("GEMINI_USE_VERTEX", True)


def _detect_gcloud_project() -> str | None:
    for key in (
        "VERTEX_PROJECT",
        "GEMINI_VERTEX_PROJECT",
        "GOOGLE_CLOUD_PROJECT",
        "GCLOUD_PROJECT",
    ):
        value = os.getenv(key)
        if value:
            return value
    try:
        result = subprocess.run(
            ["gcloud", "config", "get-value", "project", "--quiet"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        proj = (result.stdout or "").strip()
        if proj and proj != "(unset)":
            return proj
    except Exception:
        pass
    return None


def _vertex_project() -> str | None:
    return _detect_gcloud_project()


def _vertex_location() -> str | None:
    return (
        os.getenv("VERTEX_LOCATION") or os.getenv("GEMINI_VERTEX_LOCATION") or "global"
    )


def _env_default_mode(
    script_variable: str = "EXSUBS_DEFAULT_MODE",
) -> TranslationMode | None:
    """Resolve default mode from environment.

    Honors `LLMSUBTRANS_DEFAULT_MODE` (preferred), then the script's own variable
    (`EXSUBS_DEFAULT_MODE` or `TRANSUBS_DEFAULT_MODE`).
    Accepted values (case-insensitive): gemini, gpt/openai/chatgpt, claude.
    """
    raw = os.getenv("LLMSUBTRANS_DEFAULT_MODE") or os.getenv(script_variable)
    if not raw:
        return None
    key = raw.strip().lower()
    if key in {"gpt", "openai", "chatgpt"}:
        return TranslationMode.CHATGPT
    if key in {"gemini", "google", "vertex"}:
        return TranslationMode.GEMINI
    if key in {"claude", "anthropic"}:
        return TranslationMode.CLAUDE
    return None


def verify_dependencies(lang_code: str | None = None):
    """Verify required command line tools are available before any API call"""
    for cmd in ("ffmpeg", "ffprobe"):
        if not shutil.which(cmd):
            logger.error(
                _("{command} not found. Please install ffmpeg package.").format(
                    command=cmd
                )
            )
            sys.exit(1)

    if lang_code == "fi" and not shutil.which(FINNISH_FIXER_COMMAND):
        logger.error(
            _("{command} not found on PATH; Finnish output needs it").format(
                command=FINNISH_FIXER_COMMAND
            )
        )
        sys.exit(1)


def verify_api_key(mode: TranslationMode):
    """Verify required API key is set based on translation mode"""
    if mode == TranslationMode.GEMINI and _using_vertex():
        return

    required_key = MODE_TO_ENV[mode]
    alt_key = MODE_TO_ALT_ENV.get(mode)
    if not os.getenv(required_key) and not (alt_key and os.getenv(alt_key)):
        names = f"{required_key} or {alt_key}" if alt_key else required_key
        logger.error(f"{names} not found in environment")
        sys.exit(1)


def extract_subtitles(
    video_file: Path, subtitle_file: Path, interactive: bool, show_progress: bool
) -> bool:
    """Extract subtitles from MKV file using ffmpeg"""
    if not video_file.suffix.lower() == ".mkv":
        logger.error(f"Only MKV files are supported, got: {video_file.suffix}")
        return False

    # Get subtitle tracks from MKV file
    subtitle_tracks = get_mkv_subtitle_tracks(video_file)

    if not subtitle_tracks:
        logger.error(f"No subtitle tracks found in {video_file}")
        return False

    # Select track based on mode (interactive or automatic)
    if interactive:
        selected_track = select_track_interactively(subtitle_tracks, console)
    else:
        selected_track = select_best_track_with_fallback(subtitle_tracks)

    if not selected_track:
        if interactive:
            logger.info("No subtitle track selected")
        else:
            logger.error(
                f"No suitable subtitle track found in {video_file} (checked preferred language tiers)"
            )
            logger.info("Available tracks:")
            for track in subtitle_tracks:
                title = track.get("tags", {}).get("title", "No title")
                language = track.get("tags", {}).get("language", "Unknown")
                logger.info(f"  Track {track['id']}: {title} ({language})")
        return False

    # Extract using ffmpeg
    return extract_track_with_progress(
        video_file, subtitle_file, selected_track["id"], show_progress, console
    )
