from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import regex

from PySubtrans.Helpers.ContextHelpers import PREVIOUS_PAIRS_KEY
from PySubtrans.SubtitleError import (
    LeakedAnnotationError,
    LineTooLongError,
    ReadingSpeedError,
    TooManyNewlinesError,
)
from PySubtrans.Translation import Translation

if TYPE_CHECKING:
    from PySubtrans.SubtitleBatch import SubtitleBatch
    from PySubtrans.SubtitleLine import SubtitleLine

# A batch with more rejected cues than this, or more than a quarter of its lines, keeps the
# whole-batch retry: many fast lines in a row is the drift signature (F9.1)
REPAIR_MAX_LINES = 8
REPAIR_MAX_SHARE = 4

# Cues shown on each side of a rejected cue, as read-only context
REPAIR_NEIGHBOURS = 1

# The key, in the content of the reply a repair fixed, that keeps each repair reply and the
# lines it was asked for: the project file saves the content, and a reparse replays them
REPAIRS_KEY = "line_repairs"

# The prompt tag that carries the rejected translations and their neighbours
REPAIR_CONTEXT_KEY = "repair_context"

# Errors that name exactly the lines at fault. Any other error (a missing or unmatched
# line) can mean content moved between lines, which only a whole-batch retry can fix.
REPAIRABLE_ERRORS = (
    ReadingSpeedError,
    LineTooLongError,
    TooManyNewlinesError,
    LeakedAnnotationError,
)

# Context keys that describe the lines before the batch, which is wrong for a line in it
_BATCH_EDGE_KEYS = ("history", "previous_lines", "upcoming_lines", PREVIOUS_PAIRS_KEY)

_LINE_NUMBER = regex.compile(r"#(\d+)")
_PROMPT_MARKER = regex.compile(r"(?:Original|Translation)>")

# The lines carry no "#N" or "Translation>": every parser pattern starts at "#<number>",
# so the block can never be read back as a translation.
REPAIR_NOTE = (
    "These translations were rejected and must be translated again: the numbered lines "
    "below are the rejected ones. The other lines here are context only and already "
    "delivered: do not translate them again."
)


@dataclass(frozen=True)
class LineRepair:
    """The rejected cues of a batch, and how to ask for them again"""

    failed: list[int]
    lines: list[SubtitleLine]
    line_numbers: list[int]
    block: str


def FailedLineNumbers(batch: SubtitleBatch) -> list[int] | None:
    """
    Numbers of the lines the batch's errors reject, or None when an error does not name
    its lines or is of a kind a line repair cannot fix
    """
    if not batch.errors:
        return None

    failed: set[int] = set()
    for error in batch.errors:
        if not isinstance(error, REPAIRABLE_ERRORS) or not error.lines:
            return None
        for line in error.lines:
            number = getattr(line, "number", None)
            if not isinstance(number, int):
                return None
            failed.add(number)
    return sorted(failed)


def WithinRepairLimit(failed: int, batch_size: int) -> bool:
    """True when this many rejected cues may be repaired alone in a batch of this size"""
    return 0 < failed <= REPAIR_MAX_LINES and failed * REPAIR_MAX_SHARE <= batch_size


def PlanLineRepair(batch: SubtitleBatch) -> LineRepair | None:
    """
    The repair request for a batch that failed validation, or None when the batch
    should be retried whole
    """
    failed = FailedLineNumbers(batch)
    if not failed or not WithinRepairLimit(len(failed), len(batch.originals)):
        return None

    # A number that is no cue of its own (a line a [MERGE] absorbed) cannot be sent alone
    groups = _CueGroups(batch)
    heads = [group[0].number for group in groups]
    if any(number not in heads for number in failed):
        return None

    rejected = [index for index, head in enumerate(heads) if head in failed]
    lines = [line for index in rejected for line in groups[index]]
    # Merged cues send every line they carry, and those count toward the limit too
    if not WithinRepairLimit(len(lines), len(batch.originals)):
        return None
    block = _FormatRepairBlock(batch, groups, rejected)
    return LineRepair(
        failed=failed,
        lines=lines,
        line_numbers=[line.number for line in lines],
        block=block,
    )


def WithRepairContext(
    context: dict[str, Any] | None, repair: LineRepair
) -> dict[str, Any]:
    """A copy of the batch context for a repair request"""
    repair_context = {
        key: value
        for key, value in (context or {}).items()
        if key not in _BATCH_EDGE_KEYS
    }
    repair_context[REPAIR_CONTEXT_KEY] = repair.block
    return repair_context


def RecordRepair(
    first: Translation | None, line_numbers: list[int], reply: Translation
) -> None:
    """Keep a repair reply with the reply it repaired, so a reparse can replay it"""
    if first is None:
        return
    repairs = first.content.setdefault(REPAIRS_KEY, [])
    repairs.append({"line_numbers": list(line_numbers), "content": reply.content})


def StoredRepairs(translation: Translation) -> list[tuple[list[int], Translation]]:
    """The repair replies kept with a reply, in the order they were applied"""
    return [
        (list(repair.get("line_numbers") or []), Translation(repair.get("content")))
        for repair in translation.content.get(REPAIRS_KEY) or []
    ]


def _CueGroups(batch: SubtitleBatch) -> list[list[SubtitleLine]]:
    """The batch's source lines as delivered cues: a [MERGED] line joins the cue before it"""
    groups: list[list[SubtitleLine]] = []
    for line in batch.originals:
        if line.translation == "[MERGED]" and groups:
            groups[-1].append(line)
        else:
            groups.append([line])
    return groups


def _FormatRepairBlock(
    batch: SubtitleBatch, groups: list[list[SubtitleLine]], rejected: list[int]
) -> str:
    """Render the error messages, each rejected cue and its neighbours"""
    delivered = {line.number: line.text for line in batch.translated or []}
    shown = sorted(
        {
            neighbour
            for index in rejected
            for neighbour in range(
                index - REPAIR_NEIGHBOURS, index + REPAIR_NEIGHBOURS + 1
            )
            if 0 <= neighbour < len(groups)
        }
    )

    messages = list(dict.fromkeys(f"- {_Safe(str(err))}" for err in batch.errors))
    blocks: list[str] = []
    for index in shown:
        group = groups[index]
        label = "+".join(str(line.number) for line in group)
        source = " ".join(_Safe(line.text) for line in group)
        translated = _Safe(delivered.get(group[0].number)) or "(none)"
        verdict = "Rejected" if index in rejected else "Translated"
        name = "Lines" if len(group) > 1 else "Line"
        blocks.append(f"{name} {label} source: {source}\n{verdict}: {translated}")

    return "\n".join(["", REPAIR_NOTE, *messages, "", "\n\n".join(blocks), ""])


def _Safe(text: str | None) -> str:
    """One line of text the parser cannot read as a translation: no "#N", no markers"""
    text = " ".join((text or "").split())
    text = _LINE_NUMBER.sub(r"line \1", text)
    return _PROMPT_MARKER.sub("", text)
