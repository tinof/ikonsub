"""File, output and settings helpers for transubs, moved out of scripts/transubs.py."""

import argparse
import logging
import os
import statistics
import subprocess
import sys
import threading
from pathlib import Path

import regex
from rich.console import Console

from PySubtrans.Helpers.Localization import _
from PySubtrans.MKV.Config import TranslationMode
from PySubtrans.Options import env_bool
from PySubtrans.SubtitleProject import SubtitleProject
from PySubtrans.SubtitleTranslator import SubtitleTranslator
from PySubtrans.TranslationResume import PARTIAL_OUTPUT_SUFFIX

console = Console()
logger = logging.getLogger("transubs")

GEMINI_STANDARD_RATE_LIMIT = 150.0
GEMINI_FLASH_RATE_LIMIT = 1000.0
GEMINI_FLASH_MODEL_SUFFIX = "flash"

LANGUAGE_SUFFIX_PATTERN = regex.compile(
    r"^\.[a-z]{2,3}(?:-[a-z]{2,3})?$", regex.IGNORECASE
)

# Readability limits handed to fix-finnish-subs, matching the translation prompt budget
# (same values as exsubs)
FINNISH_FIXER_WIDTH_LIMIT = 42
FINNISH_FIXER_MAX_CPS = 17.0
FINNISH_FIXER_TARGET_CPS = 15.0
FINNISH_FIXER_COMMAND = "fix-finnish-subs"

SEASON_EPISODE_PATTERN = regex.compile(
    r"S(\d{1,2})E(\d{1,3})"  # S01E02
    r"|(\d{1,2})x(\d{1,3})"  # 1x02
    r"|(\d{1,2})\.(\d{2})",  # 1.02
    regex.IGNORECASE,
)


class IncompleteTranslationError(Exception):
    """The translation stopped early or left lines untranslated."""


def _parse_season_episode(filename: str) -> tuple[int, int]:
    """Extract (season, episode) from a filename, or (0, 0) if not found."""
    match = SEASON_EPISODE_PATTERN.search(filename)
    if match:
        groups = match.groups()
        for i in range(0, len(groups), 2):
            if groups[i] is not None:
                return int(groups[i]), int(groups[i + 1])
    return 0, 0


def _is_already_translated(sub_file: Path, lang_code: str) -> bool:
    """Check if a translated version of this subtitle file already exists.

    An empty file is a failed earlier run, so it does not count (same rule as exsubs).
    """
    translated = _build_translated_output_path(sub_file, lang_code)
    return translated.exists() and translated.stat().st_size > 0


def _is_translated_file(sub_file: Path, lang_code: str) -> bool:
    """Check if this file IS a translated file (e.g. Movie.fi.srt)."""
    stem = sub_file.stem
    return stem.endswith(f".{lang_code}")


def _looks_like_language_suffix(suffix: str) -> bool:
    """Return True if suffix resembles a language identifier."""
    return bool(LANGUAGE_SUFFIX_PATTERN.match(suffix))


def _build_translated_output_path(subtitle_file: Path, lang_code: str) -> Path:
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
    for c in candidates:
        s = str(c)
        if s not in seen:
            ordered.append(c)
            seen.add(s)
    for c in ordered:
        if c.exists():
            try:
                c.rename(desired_file)
                logger.info(
                    f"Renamed translated subtitles from {c.name} to {desired_file.name}"
                )
                return desired_file
            except Exception as exc:
                logger.error(
                    f"Failed to rename translated subtitles {c} -> {desired_file}: {exc}"
                )
                return c
    return desired_file


def _sisusub_ai_review_enabled() -> bool:
    """Whether fix-finnish-subs may run its AI review pass (off unless SISUSUB_AI_REVIEW is true).

    The AI pass made one Gemini call per flagged cue and took ~12 minutes and ~$1.50 per
    episode; see sisusub's docs/pipeline-review-2026-10-23.md. The deterministic fixes still run.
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


def _fix_finnish_subtitles(translated_file: Path) -> bool:
    """Run fix-finnish-subs on the translated subtitle file. Return False if it failed.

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

    def render(
        self,
        elapsed_seconds: float,
        expected_lines: int,
        expected_batches: int,
        rate_limit: float | None,
    ):
        if self._batch_count == 0:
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

        lines_per_min = 0.0
        if elapsed_seconds > 0:
            lines_per_min = (self._total_lines / elapsed_seconds) * 60.0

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
            f"Throughput: {lines_per_min:.1f} lines/min ({elapsed_seconds:.1f}s elapsed)"
        )
        if rate_limit:
            console.print(f"Applied rate limit: {rate_limit:.0f} RPM")

    def _on_batch_translated(self, _sender, batch) -> None:
        with self._lock:
            self._batch_count += 1
            self._total_lines += batch.size or 0
            self._line_counts.append(batch.size or 0)
            tr = getattr(batch, "translation", None)
            if tr and isinstance(tr.content, dict):
                for key, bucket in (
                    ("prompt_tokens", self._prompt_tokens),
                    ("output_tokens", self._output_tokens),
                    ("total_tokens", self._total_tokens),
                ):
                    val = tr.content.get(key)
                    if isinstance(val, (int, float)):
                        bucket.append(int(val))


class TranslationProgress:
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


def _normalise_model_name(model: str | None) -> str | None:
    if not model:
        return None
    return model.lower().split("/")[-1]


def _determine_gemini_rate_limit(model: str | None) -> float:
    normalised = _normalise_model_name(model)
    if normalised and GEMINI_FLASH_MODEL_SUFFIX in normalised:
        return GEMINI_FLASH_RATE_LIMIT
    return GEMINI_STANDARD_RATE_LIMIT


def _parallel_batches(mode: TranslationMode) -> bool:
    """PARALLEL_BATCHES, else on for Gemini on Vertex and for Claude. Workers share the
    RPM pacing of an API key; a Gemini API key stays sequential until F4.2 measures it."""
    default = mode == TranslationMode.CLAUDE or (
        mode == TranslationMode.GEMINI and _using_vertex()
    )
    return env_bool("PARALLEL_BATCHES", default)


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


def _env_default_mode() -> TranslationMode | None:
    """Resolve translation mode defaults from environment for transubs."""
    raw = os.getenv("LLMSUBTRANS_DEFAULT_MODE") or os.getenv("TRANSUBS_DEFAULT_MODE")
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


def _add_context_arguments(parser: argparse.ArgumentParser) -> None:
    """--title and --description, context for the model about what is translated."""
    # One token each (--title=<value>): a separate value that starts with "-" reads as an option
    parser.add_argument(
        "--title",
        help="Title of the film or episode, for the prompt (single file only)",
    )
    parser.add_argument(
        "--description",
        help="Short description of the film or episode, sent as context (single file only)",
    )


def _check_context_arguments(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    if args.file is None and (args.title or args.description):
        parser.error("--title and --description need a subtitle file")
