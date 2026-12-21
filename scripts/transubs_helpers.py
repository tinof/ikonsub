"""Helpers only transubs uses. The helpers it shares with exsubs are in scripts/pipeline_helpers.py."""

import argparse
from pathlib import Path

import regex

from PySubtrans.MKV.Config import TranslationMode
from PySubtrans.Options import env_bool
from scripts.pipeline_helpers import _build_translated_output_path, _using_vertex

SEASON_EPISODE_PATTERN = regex.compile(
    r"S(\d{1,2})E(\d{1,3})"  # S01E02
    r"|(\d{1,2})x(\d{1,3})"  # 1x02
    r"|(\d{1,2})\.(\d{2})",  # 1.02
    regex.IGNORECASE,
)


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
    default = mode == TranslationMode.CLAUDE or (
        mode == TranslationMode.GEMINI and _using_vertex()
    )
    return env_bool("PARALLEL_BATCHES", default)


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
