#!/usr/bin/env python3
"""
Blind paired LLM judge for two translations of the same source subtitle file.

Aligns each source cue to the most-overlapping cue in translation A and in translation B,
samples differing cues deterministically with a seed, shuffles the version labels ("1"
and "2") per item, and asks a chosen provider/model to score both versions on meaning,
register, idiom, and budget.

Because this tool imports parse_subtitles from tools.subtitle_metrics, run it as a
module from the repository root:

    uv run python -m tools.judge_translation SOURCE A B --provider {Claude,Gemini,OpenAI}
    uv run python -m tools.judge_translation source.srt a.fi.srt b.fi.srt \\
        --provider Gemini --model gemini-helium --sample 80 --seed 1 --batch 20 \\
        --show "Title (short description)" --json out.json
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeGuard

import regex
from dotenv import load_dotenv

from PySubtrans import init_options, init_translation_provider
from PySubtrans.MKV.Config import GEMINI_DEFAULT_MODEL
from PySubtrans.SettingsType import SettingsType
from PySubtrans.SubtitleError import (
    SubtitleError,
    TranslationError,
    TranslationImpossibleError,
)
from PySubtrans.TranslationClient import TranslationClient
from PySubtrans.TranslationPrompt import TranslationPrompt
from tools.subtitle_metrics import Cue, parse_subtitles

PROVIDERS: tuple[str, ...] = ("Claude", "Gemini", "OpenAI")
DIMENSIONS: tuple[str, ...] = ("meaning", "register", "idiom", "budget")
VERSION_LABELS: tuple[str, str] = ("1", "2")
VALID_PREFERENCES: frozenset[str] = frozenset({"1", "2", "tie"})
SCORE_MIN = 1
SCORE_MAX = 5
TOP_MEANING_DIFFS = 5

NOTE_LABEL_PATTERN = regex.compile(r"^\s*([12])\s*:")
JSON_FENCE_PATTERN = regex.compile(
    r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", regex.IGNORECASE
)

RUBRIC_TEMPLATE = """You are an impartial subtitle quality judge comparing two {language} translations of English subtitle cues.
Each item gives an id, previous_line_en (context only), line_en (the source cue), versions "1" and "2", and seconds_on_screen with each version's own time on screen (where " / " marks a line break).

Score both version "1" and version "2" independently from 1 (very poor) to 5 (excellent) on four dimensions:
- meaning: accuracy and completeness against line_en in context.
- register: tone, voice, and formality fit the speaker and scene.
- idiom: natural {language}, free of awkward calques or stiff phrasing.
- budget: readable in that version's seconds_on_screen at about 15 characters per second, at most 2 lines of 42 characters each (" / " marks a line break).

Then pick preference: "1", "2", or "tie".
Add errors: a JSON array of at most two short error notes per version, prefixed with "1: " or "2: " (or [] if there are no notable errors).

Reply with a single JSON array and nothing else. Each element must match:
{{"id": "line-1", "scores": {{"1": {{"meaning": 5, "register": 5, "idiom": 5, "budget": 5}}, "2": {{"meaning": 4, "register": 4, "idiom": 4, "budget": 5}}}}, "preference": "1", "errors": []}}"""


@dataclass(frozen=True)
class AlignedCue:
    """One source cue paired with its most-overlapping cue in each translation."""

    id: str
    index: int
    start_ms: int
    previous_line_en: str
    line_en: str
    seconds_on_screen: float
    text_a: str
    text_b: str
    seconds_a: float
    seconds_b: float


@dataclass(frozen=True)
class BlindedItem:
    """One sampled cue with randomized "1"/"2" labels and its private key."""

    id: str
    index: int
    start_ms: int
    previous_line_en: str
    line_en: str
    seconds_on_screen: float
    versions: dict[str, str]
    key: dict[str, str]
    # Each version's own time on screen; a merged cue stays up longer than its source
    seconds: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class UnblindedScore:
    """Scores and preference mapped back to translation A and translation B."""

    id: str
    index: int
    start_ms: int
    line_en: str
    text_a: str
    text_b: str
    scores_a: dict[str, int]
    scores_b: dict[str, int]
    preference: str
    errors: list[str]


def build_rubric(language: str = "Finnish") -> str:
    """Format the fixed judging rubric for the given target language."""
    return RUBRIC_TEMPLATE.format(language=language)


def format_cue_text(cue: Cue) -> str:
    """Join cue lines with ' / ' so line breaks remain visible to the judge."""
    return " / ".join(cue.lines)


def overlap_ms(first: Cue, second: Cue) -> int:
    """Return overlapping duration in milliseconds between two cues."""
    return max(
        0, min(first.end_ms, second.end_ms) - max(first.start_ms, second.start_ms)
    )


def _best_overlap_cue(source_cue: Cue, candidates: Sequence[Cue]) -> Cue | None:
    best_cue: Cue | None = None
    best_overlap = 0
    for candidate in candidates:
        overlap = overlap_ms(source_cue, candidate)
        if overlap > best_overlap:
            best_overlap = overlap
            best_cue = candidate
    return best_cue


def align_cues(
    source_cues: Sequence[Cue], cues_a: Sequence[Cue], cues_b: Sequence[Cue]
) -> list[AlignedCue]:
    """Align each source cue to the most-overlapping cue in A and in B."""
    aligned: list[AlignedCue] = []
    for index, source_cue in enumerate(source_cues, start=1):
        cue_a = _best_overlap_cue(source_cue, cues_a)
        cue_b = _best_overlap_cue(source_cue, cues_b)
        if cue_a is None or cue_b is None:
            continue

        previous_line = format_cue_text(source_cues[index - 2]) if index > 1 else ""
        aligned.append(
            AlignedCue(
                id=f"line-{index}",
                index=index,
                start_ms=source_cue.start_ms,
                previous_line_en=previous_line,
                line_en=format_cue_text(source_cue),
                seconds_on_screen=round(source_cue.duration_ms / 1000.0, 2),
                text_a=format_cue_text(cue_a),
                text_b=format_cue_text(cue_b),
                seconds_a=round(cue_a.duration_ms / 1000.0, 2),
                seconds_b=round(cue_b.duration_ms / 1000.0, 2),
            )
        )
    return aligned


def sample_aligned(
    aligned: Sequence[AlignedCue], sample_size: int, seed: int
) -> tuple[list[AlignedCue], int]:
    """Sample differing aligned cues with a seed and count identical cues skipped."""
    identical_count = sum(1 for item in aligned if item.text_a == item.text_b)
    differing = [item for item in aligned if item.text_a != item.text_b]
    rng = random.Random(seed)
    chosen = rng.sample(differing, min(sample_size, len(differing)))
    chosen.sort(key=lambda item: (item.start_ms, item.index))
    return chosen, identical_count


def blind_items(sampled: Sequence[AlignedCue], seed: int) -> list[BlindedItem]:
    """Assign each sampled cue randomized '1'/'2' labels using a seeded coin flip."""
    rng = random.Random(f"{seed}:blind")
    blinded: list[BlindedItem] = []
    for item in sampled:
        if rng.choice((True, False)):
            versions = {"1": item.text_a, "2": item.text_b}
            seconds = {"1": item.seconds_a, "2": item.seconds_b}
            key = {"1": "A", "2": "B"}
        else:
            versions = {"1": item.text_b, "2": item.text_a}
            seconds = {"1": item.seconds_b, "2": item.seconds_a}
            key = {"1": "B", "2": "A"}
        blinded.append(
            BlindedItem(
                id=item.id,
                index=item.index,
                start_ms=item.start_ms,
                previous_line_en=item.previous_line_en,
                line_en=item.line_en,
                seconds_on_screen=item.seconds_on_screen,
                versions=versions,
                key=key,
                seconds=seconds,
            )
        )
    return blinded


def _version_seconds(item: BlindedItem) -> dict[str, float]:
    """Each label's time on screen, the source cue's when a version has none."""
    return {
        label: item.seconds.get(label, item.seconds_on_screen)
        for label in VERSION_LABELS
    }


def build_batch_user_message(
    batch: Sequence[BlindedItem], show: str | None = None
) -> str:
    """Serialize one batch of blinded items into the user message JSON payload."""
    payload = [
        {
            "id": item.id,
            "previous_line_en": item.previous_line_en,
            "line_en": item.line_en,
            "versions": item.versions,
            "seconds_on_screen": _version_seconds(item),
        }
        for item in batch
    ]
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    if show:
        return f"Show: {show}\n\n{body}"
    return body


def _wrap_system_message(message: str) -> str:
    separator = "--------"
    return "\n".join([separator, "SYSTEM", separator, message.strip(), separator])


def _format_completion(messages: list[dict[str, str]], use_role_headers: bool) -> str:
    if use_role_headers:
        return "\n\n".join(
            f"#{message.get('role')} ###\n{message.get('content')}"
            for message in messages
        )
    return "\n\n".join(
        str(message.get("content"))
        for message in messages
        if message.get("content") is not None
    )


def build_judge_prompt(
    client: TranslationClient, system_prompt: str, user_message: str
) -> TranslationPrompt:
    """Build a TranslationPrompt matching the client's message and content flags."""
    prompt = TranslationPrompt("", client.supports_conversation)
    prompt.supports_system_prompt = client.supports_system_prompt
    prompt.supports_system_messages = (
        client.supports_conversation and client.supports_system_messages
    )
    prompt.supports_system_messages_for_retry = (
        client.supports_system_messages_for_retry
    )
    prompt.system_role = client.system_role
    prompt.batch_prompt = user_message

    user_role = "user"
    system_role = prompt.system_role if prompt.supports_system_messages else user_role

    if not system_prompt:
        prompt.messages = [{"role": user_role, "content": user_message}]
    elif prompt.supports_system_prompt:
        prompt.system_prompt = system_prompt
        prompt.messages = [{"role": user_role, "content": user_message}]
    elif prompt.supports_system_messages:
        prompt.messages = [
            {"role": system_role, "content": system_prompt},
            {"role": user_role, "content": user_message},
        ]
    else:
        wrapped = _wrap_system_message(system_prompt)
        prompt.messages = [{"role": user_role, "content": f"{wrapped}\n{user_message}"}]

    prompt.content = (
        prompt.messages
        if prompt.conversation
        else _format_completion(prompt.messages, prompt.supports_system_messages)
    )
    return prompt


def extract_json_array(text: str) -> list[Any] | None:
    """Extract the first JSON array from text, allowing a markdown code fence."""
    fence_match = JSON_FENCE_PATTERN.search(text)
    if fence_match:
        try:
            parsed = json.loads(fence_match.group(1))
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return parsed

    decoder = json.JSONDecoder()
    pos = 0
    while (start := text.find("[", pos)) != -1:
        try:
            parsed, _end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            pos = start + 1
            continue
        if isinstance(parsed, list):
            return parsed
        pos = start + 1
    return None


def _is_valid_score(value: Any) -> TypeGuard[int]:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and SCORE_MIN <= value <= SCORE_MAX
    )


def _validate_entry(
    entry: Any, expected_ids: set[str], seen_ids: set[str]
) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None

    entry_id = entry.get("id")
    if (
        not isinstance(entry_id, str)
        or entry_id not in expected_ids
        or entry_id in seen_ids
    ):
        return None

    scores = entry.get("scores")
    if not isinstance(scores, dict):
        return None

    normalized_scores: dict[str, dict[str, int]] = {}
    for label in VERSION_LABELS:
        label_scores = scores.get(label)
        if not isinstance(label_scores, dict):
            return None
        dim_scores: dict[str, int] = {}
        for dim in DIMENSIONS:
            value = label_scores.get(dim)
            if not _is_valid_score(value):
                return None
            dim_scores[dim] = value
        normalized_scores[label] = dim_scores

    preference = entry.get("preference")
    if not isinstance(preference, str) or preference not in VALID_PREFERENCES:
        return None

    raw_errors = entry.get("errors", [])
    if not isinstance(raw_errors, list) or not all(
        isinstance(note, str) for note in raw_errors
    ):
        return None

    return {
        "id": entry_id,
        "scores": normalized_scores,
        "preference": preference,
        "errors": list(raw_errors),
    }


def validate_batch_reply(
    text: str | None, expected_ids: set[str]
) -> dict[str, dict[str, Any]]:
    """Parse and validate judge scores for one batch reply."""
    if not text:
        return {}

    array = extract_json_array(text)
    if array is None:
        return {}

    valid: dict[str, dict[str, Any]] = {}
    for entry in array:
        normalized = _validate_entry(entry, expected_ids, set(valid))
        if normalized is not None:
            valid[normalized["id"]] = normalized
    return valid


def _request_batch_scores(
    client: TranslationClient, prompt: TranslationPrompt, expected_ids: set[str]
) -> dict[str, dict[str, Any]]:
    try:
        translation = client.RequestTranslation(prompt)
    except TranslationImpossibleError:
        raise
    except TranslationError as exc:
        # A refused or blocked batch is an empty reply: retried once, then unscored
        logging.warning("Judge request failed: %s", exc)
        return {}
    reply_text = translation.text if translation is not None else None
    return validate_batch_reply(reply_text, expected_ids)


def score_items(
    client: TranslationClient,
    items: Sequence[BlindedItem],
    rubric: str,
    batch_size: int,
    show: str | None = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Score blinded items in batches, retrying each incomplete batch once."""
    raw_scores: dict[str, dict[str, Any]] = {}
    unscored_ids: list[str] = []

    for start in range(0, len(items), batch_size):
        chunk = items[start : start + batch_size]
        expected_ids = {item.id for item in chunk}
        user_message = build_batch_user_message(chunk, show=show)
        prompt = build_judge_prompt(client, rubric, user_message)

        try:
            batch_scores = _request_batch_scores(client, prompt, expected_ids)
            if len(batch_scores) < len(expected_ids):
                retry_scores = _request_batch_scores(client, prompt, expected_ids)
                for entry_id, entry in retry_scores.items():
                    batch_scores.setdefault(entry_id, entry)
        except TranslationImpossibleError as exc:
            if not raw_scores:
                raise
            # Keep what is already paid for: the rest of the sample stays unscored
            logging.warning("Judge stopped early: %s", exc)
            unscored_ids.extend(item.id for item in items[start:])
            break

        for item in chunk:
            if item.id in batch_scores:
                raw_scores[item.id] = batch_scores[item.id]
            else:
                unscored_ids.append(item.id)

    return raw_scores, unscored_ids


def _unblind_note(note: str, key: dict[str, str]) -> str:
    """Replace a note's leading "1:" or "2:" label with the translation it names."""
    return NOTE_LABEL_PATTERN.sub(lambda match: f"{key[match.group(1)]}:", note, 1)


def unblind_scores(
    items: Sequence[BlindedItem], raw_scores: dict[str, dict[str, Any]]
) -> list[UnblindedScore]:
    """Map validated judge scores and preferences back to A and B."""
    unblinded: list[UnblindedScore] = []
    for item in items:
        raw = raw_scores.get(item.id)
        if raw is None:
            continue

        label_a = "1" if item.key["1"] == "A" else "2"
        label_b = "2" if label_a == "1" else "1"
        raw_pref = raw["preference"]
        preference = "tie" if raw_pref == "tie" else item.key[raw_pref]

        unblinded.append(
            UnblindedScore(
                id=item.id,
                index=item.index,
                start_ms=item.start_ms,
                line_en=item.line_en,
                text_a=item.versions[label_a],
                text_b=item.versions[label_b],
                scores_a=dict(raw["scores"][label_a]),
                scores_b=dict(raw["scores"][label_b]),
                preference=preference,
                errors=[_unblind_note(note, item.key) for note in raw["errors"]],
            )
        )
    return unblinded


def summarize_results(
    aligned_count: int,
    identical_skipped: int,
    sampled: Sequence[BlindedItem],
    unblinded: Sequence[UnblindedScore],
    unscored_ids: Sequence[str],
) -> dict[str, Any]:
    """Compute dimension means, A-B deltas, preference counts, and top meaning gaps."""
    means: dict[str, dict[str, float | None]] = {}
    for dim in DIMENSIONS:
        if unblinded:
            mean_a = sum(item.scores_a[dim] for item in unblinded) / len(unblinded)
            mean_b = sum(item.scores_b[dim] for item in unblinded) / len(unblinded)
            means[dim] = {
                "A": mean_a,
                "B": mean_b,
                "delta": mean_a - mean_b,
            }
        else:
            means[dim] = {"A": None, "B": None, "delta": None}

    preferences = {
        "A": sum(1 for item in unblinded if item.preference == "A"),
        "B": sum(1 for item in unblinded if item.preference == "B"),
        "tie": sum(1 for item in unblinded if item.preference == "tie"),
    }

    meaning_diffs = sorted(
        (
            item
            for item in unblinded
            if item.scores_a["meaning"] != item.scores_b["meaning"]
        ),
        key=lambda item: (
            -abs(item.scores_a["meaning"] - item.scores_b["meaning"]),
            item.start_ms,
            item.index,
        ),
    )[:TOP_MEANING_DIFFS]

    return {
        "aligned": aligned_count,
        "identical_skipped": identical_skipped,
        "differing": aligned_count - identical_skipped,
        "sampled": len(sampled),
        "scored": len(unblinded),
        "unscored": len(unscored_ids),
        "unscored_ids": list(unscored_ids),
        "means": means,
        "preferences": preferences,
        "largest_meaning_differences": [
            {
                "id": item.id,
                "meaning_a": item.scores_a["meaning"],
                "meaning_b": item.scores_b["meaning"],
                "delta": item.scores_a["meaning"] - item.scores_b["meaning"],
                "line_en": item.line_en,
                "text_a": item.text_a,
                "text_b": item.text_b,
                "errors": item.errors,
            }
            for item in meaning_diffs
        ],
    }


def _format_mean_cell(value: float | None, signed: bool = False) -> str:
    if value is None:
        return f"{'n/a':>8}"
    return f"{value:>+8.2f}" if signed else f"{value:>8.2f}"


def format_report(
    source_path: Path,
    a_path: Path,
    b_path: Path,
    provider_name: str,
    model_name: str | None,
    summary: dict[str, Any],
) -> str:
    """Format the unblinded summary report for stdout."""
    model_label = model_name or "default"
    lines = [
        f"=== {a_path.name} (A) vs {b_path.name} (B) on {source_path.name} ===",
        f"Judge: {provider_name} / {model_label}",
        (
            f"Aligned: {summary['aligned']}   "
            f"Identical skipped: {summary['identical_skipped']}   "
            f"Differing: {summary['differing']}"
        ),
        (
            f"Sampled: {summary['sampled']}   "
            f"Scored: {summary['scored']}   "
            f"Unscored: {summary['unscored']}"
        ),
        "",
        f"  {'dimension':<12}{'A':>8}{'B':>8}{'A - B':>8}",
    ]

    for dim in DIMENSIONS:
        values = summary["means"][dim]
        lines.append(
            f"  {dim:<12}"
            f"{_format_mean_cell(values['A'])}"
            f"{_format_mean_cell(values['B'])}"
            f"{_format_mean_cell(values['delta'], signed=True)}"
        )

    prefs = summary["preferences"]
    lines.extend(
        [
            "",
            f"Preferences: A wins {prefs['A']}   B wins {prefs['B']}   Ties {prefs['tie']}",
        ]
    )

    diffs = summary["largest_meaning_differences"]
    if diffs:
        lines.extend(["", "Largest meaning differences:"])
        for diff in diffs:
            lines.append(
                f"  {diff['id']} (meaning A={diff['meaning_a']} "
                f"B={diff['meaning_b']}, delta {diff['delta']:+d})"
            )
            lines.append(f"    EN: {diff['line_en']}")
            lines.append(f"    A:  {diff['text_a']}")
            lines.append(f"    B:  {diff['text_b']}")

    return "\n".join(lines)


def create_judge_client(
    provider_name: str, model: str | None, rubric: str
) -> tuple[TranslationClient, str | None]:
    """Initialize a provider client configured with the judge rubric."""
    selected_model = model
    if (
        provider_name == "Gemini"
        and not selected_model
        and not os.getenv("GEMINI_MODEL")
    ):
        selected_model = GEMINI_DEFAULT_MODEL

    option_kwargs: dict[str, Any] = {"provider": provider_name}
    if selected_model:
        option_kwargs["model"] = selected_model

    options = init_options(**option_kwargs)
    provider = init_translation_provider(provider_name, options)

    client_settings = SettingsType(provider.settings)
    client_settings["instructions"] = rubric
    # One judge model per run: a fallback model would score under the primary's name
    client_settings["fallbacks"] = "" if provider_name == "Gemini" else False
    client = provider.GetTranslationClient(client_settings)
    return client, provider.selected_model


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m tools.judge_translation",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("source", type=Path, help="source subtitle file (SRT/VTT)")
    parser.add_argument("a", type=Path, help="translation A subtitle file (SRT/VTT)")
    parser.add_argument("b", type=Path, help="translation B subtitle file (SRT/VTT)")
    parser.add_argument(
        "--provider",
        required=True,
        choices=PROVIDERS,
        help="judge provider",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="judge model (defaults to the provider's configured default)",
    )
    parser.add_argument(
        "--sample",
        type=int,
        default=80,
        help="number of differing aligned cues to judge (default: 80)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=1,
        help="random seed for sampling and label blinding (default: 1)",
    )
    parser.add_argument(
        "--batch",
        type=int,
        default=20,
        help="items per judge request (default: 20)",
    )
    parser.add_argument(
        "--language",
        default="Finnish",
        help="target language named in the rubric (default: Finnish)",
    )
    parser.add_argument(
        "--show",
        default=None,
        help='optional show context, e.g. "Title (short description)"',
    )
    parser.add_argument(
        "--json",
        dest="json_out",
        type=Path,
        default=None,
        help="write items, key, raw scores, and summary as JSON to this path",
    )
    return parser


def _load_subtitle_file(path: Path) -> list[Cue] | None:
    if not path.exists():
        print(f"{path}: not found", file=sys.stderr)
        return None
    cues = parse_subtitles(path)
    if not cues:
        print(f"{path}: no cues found", file=sys.stderr)
        return None
    return cues


def _write_json_output(
    out_path: Path,
    args: argparse.Namespace,
    model_name: str | None,
    blinded: Sequence[BlindedItem],
    raw_scores: dict[str, dict[str, Any]],
    summary: dict[str, Any],
) -> None:
    payload = {
        "source": str(args.source),
        "a": str(args.a),
        "b": str(args.b),
        "provider": args.provider,
        "model": model_name,
        "language": args.language,
        "show": args.show,
        "seed": args.seed,
        "sample": args.sample,
        "batch": args.batch,
        "items": [
            {
                "id": item.id,
                "index": item.index,
                "start_ms": item.start_ms,
                "previous_line_en": item.previous_line_en,
                "line_en": item.line_en,
                "seconds_on_screen": _version_seconds(item),
                "versions": item.versions,
            }
            for item in blinded
        ],
        "key": {item.id: item.key for item in blinded},
        "raw_scores": raw_scores,
        "summary": summary,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for the blind paired subtitle translation judge."""
    load_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.sample < 1:
        parser.error("--sample must be at least 1")
    if args.batch < 1:
        parser.error("--batch must be at least 1")

    source_cues = _load_subtitle_file(args.source)
    cues_a = _load_subtitle_file(args.a)
    cues_b = _load_subtitle_file(args.b)
    if source_cues is None or cues_a is None or cues_b is None:
        return 1

    aligned = align_cues(source_cues, cues_a, cues_b)
    sampled, identical_skipped = sample_aligned(aligned, args.sample, args.seed)
    blinded = blind_items(sampled, args.seed)

    raw_scores: dict[str, dict[str, Any]] = {}
    unscored_ids: list[str] = []
    model_name: str | None = args.model

    if blinded:
        rubric = build_rubric(args.language)
        try:
            client, model_name = create_judge_client(args.provider, args.model, rubric)
            raw_scores, unscored_ids = score_items(
                client, blinded, rubric, args.batch, show=args.show
            )
        except SubtitleError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    unblinded = unblind_scores(blinded, raw_scores)
    summary = summarize_results(
        len(aligned), identical_skipped, blinded, unblinded, unscored_ids
    )
    print(
        format_report(args.source, args.a, args.b, args.provider, model_name, summary)
    )

    if args.json_out is not None:
        _write_json_output(
            args.json_out, args, model_name, blinded, raw_scores, summary
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
