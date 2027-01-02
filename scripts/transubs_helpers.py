"""Helpers only transubs uses. The helpers it shares with exsubs are in scripts/pipeline_helpers.py."""

import argparse
import os
from dataclasses import dataclass
from pathlib import Path

import regex

from PySubtrans.MKV.Config import (
    CLAUDE_PARALLEL_MAX_BATCH_SIZE,
    CLAUDE_PARALLEL_MIN_BATCH_SIZE,
    CLAUDE_PARALLEL_SCENE_THRESHOLD,
    MODE_TO_RATE_LIMIT,
    TranslationMode,
)
from PySubtrans.Options import env_bool
from scripts.pipeline_helpers import (
    FLASH_MAX_BATCH_SIZE,
    FLASH_MIN_BATCH_SIZE,
    FLASH_SCENE_THRESHOLD,
    GEMINI_FLASH_MODEL_SUFFIX,
    GEMINI_MAX_BATCH_SIZE,
    GEMINI_MIN_BATCH_SIZE,
    GEMINI_SCENE_THRESHOLD,
    LARGE_CONTEXT_MAX_BATCH_SIZE,
    LARGE_CONTEXT_MIN_BATCH_SIZE,
    LARGE_CONTEXT_SCENE_THRESHOLD,
    PARALLEL_MAX_BATCH_SIZE,
    _build_translated_output_path,
    _determine_gemini_rate_limit,
    _normalise_model_name,
    _using_vertex,
    _vertex_location,
    _vertex_project,
)

SEASON_EPISODE_PATTERN = regex.compile(
    r"S(\d{1,2})E(\d{1,3})"  # S01E02
    r"|(\d{1,2})x(\d{1,3})"  # 1x02
    r"|(\d{1,2})\.(\d{2})",  # 1.02
    regex.IGNORECASE,
)


@dataclass(frozen=True)
class RunSettings:
    """What the provider flag and the environment decide about one transubs run."""

    mode: TranslationMode
    provider: str
    model: str
    scene_threshold: float
    min_batch_size: int
    max_batch_size: int
    max_context_summaries: int
    large_context_mode: bool
    parallel_batches: bool
    rate_limit: float | None
    thinking_level: str | None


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


def _parallel_batches(mode: TranslationMode) -> bool:
    """PARALLEL_BATCHES, else on for Gemini on Vertex and for Claude. Workers share the
    RPM pacing of an API key; a Gemini API key stays sequential until F4.2 measures it."""
    default = mode == TranslationMode.CLAUDE or (mode == TranslationMode.GEMINI and _using_vertex())
    return env_bool("PARALLEL_BATCHES", default)


def _transubs_batch_sizes(
    mode: TranslationMode, model: str, large_context_mode: bool, parallel_batches: bool
) -> tuple[float, int, int]:
    """Return (scene_threshold, min_batch_size, max_batch_size): mode defaults, then env vars.

    Not _resolve_batch_sizes: outside large-context mode, parallel runs keep the sizes of
    their mode here (exsubs lowers them to 150), and an explicit MIN_BATCH_SIZE is never lowered.
    """
    if mode == TranslationMode.GEMINI and large_context_mode:
        scene_threshold = LARGE_CONTEXT_SCENE_THRESHOLD
        min_batch_size = LARGE_CONTEXT_MIN_BATCH_SIZE
        max_batch_size = (
            PARALLEL_MAX_BATCH_SIZE if parallel_batches else LARGE_CONTEXT_MAX_BATCH_SIZE
        )
    elif mode == TranslationMode.GEMINI:
        if GEMINI_FLASH_MODEL_SUFFIX in (_normalise_model_name(model) or ""):
            scene_threshold = FLASH_SCENE_THRESHOLD
            min_batch_size = FLASH_MIN_BATCH_SIZE
            max_batch_size = FLASH_MAX_BATCH_SIZE
        else:
            scene_threshold = GEMINI_SCENE_THRESHOLD
            min_batch_size = GEMINI_MIN_BATCH_SIZE
            max_batch_size = GEMINI_MAX_BATCH_SIZE
    elif mode == TranslationMode.CHATGPT:
        scene_threshold, min_batch_size, max_batch_size = 120.0, 30, 100
    elif parallel_batches:
        scene_threshold = CLAUDE_PARALLEL_SCENE_THRESHOLD
        min_batch_size = CLAUDE_PARALLEL_MIN_BATCH_SIZE
        max_batch_size = CLAUDE_PARALLEL_MAX_BATCH_SIZE
    else:
        scene_threshold, min_batch_size, max_batch_size = 60.0, 10, 50

    scene_threshold = float(os.getenv("SCENE_THRESHOLD") or scene_threshold)
    min_batch_size = int(os.getenv("MIN_BATCH_SIZE") or min_batch_size)
    max_batch_size = int(os.getenv("MAX_BATCH_SIZE") or max_batch_size)

    if min_batch_size > max_batch_size and not os.getenv("MIN_BATCH_SIZE"):
        # SubtitleBatcher rejects min > max; MAX_BATCH_SIZE alone must stay usable
        min_batch_size = max_batch_size

    return scene_threshold, min_batch_size, max_batch_size


def _transubs_rate_limit(mode: TranslationMode, model: str) -> float | None:
    """Requests per minute, or None for no limit.

    A Gemini API-key run also exports GEMINI_RATE_LIMIT when it is unset.
    """
    if mode == TranslationMode.GEMINI:
        if _using_vertex():
            # Vertex uses dynamic shared quota - there is no fixed RPM to respect;
            # transient 429s are absorbed by the client's exponential backoff
            return None
        rate_limit = _determine_gemini_rate_limit(model)
        os.environ.setdefault("GEMINI_RATE_LIMIT", str(int(rate_limit)))
        return rate_limit

    variable = "OPENAI_RATE_LIMIT" if mode == TranslationMode.CHATGPT else "CLAUDE_RATE_LIMIT"
    try:
        return float(os.getenv(variable) or MODE_TO_RATE_LIMIT[mode])
    except ValueError:
        return None


def _vertex_settings(mode: TranslationMode) -> dict[str, str | bool]:
    """The Vertex settings of a Gemini run; empty for the other providers."""
    if mode != TranslationMode.GEMINI:
        return {}
    if not _using_vertex():
        return {"use_vertex": False}
    settings: dict[str, str | bool] = {"use_vertex": True}
    if project := _vertex_project():
        settings["vertex_project"] = project
    if location := _vertex_location():
        settings["vertex_location"] = location
    return settings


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


def _check_context_arguments(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.file is None and (args.title or args.description):
        parser.error("--title and --description need a subtitle file")
