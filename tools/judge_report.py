"""Summary aggregation and text reporting for tools/judge_translation.py."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DIMENSIONS: tuple[str, ...] = ("meaning", "register", "idiom", "budget")
TOP_MEANING_DIFFS = 5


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
