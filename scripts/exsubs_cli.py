"""Command-line parser for exsubs."""

import argparse

from PySubtrans.MKV import TranslationMode


def build_parser() -> argparse.ArgumentParser:
    """Build the exsubs argument parser."""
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
    return parser
