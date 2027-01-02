import logging
from datetime import timedelta
from typing import Any

import regex

from PySubtrans.SubtitleLine import SubtitleLine

_whitespace_collapse = regex.compile("\n\n+")


def AddOrUpdateLine(lines: list[SubtitleLine], line: SubtitleLine) -> int | None:
    """
    Insert a line into a list of lines at the correct position, or replace any existing line.
    """
    if not lines or line.number > lines[-1].number:
        lines.append(line)
        return len(lines) - 1

    for i, item in enumerate(lines):
        if item.number == line.number:
            lines[i] = line
            return i

        if item.number > line.number:
            lines.insert(i, line)
            return i

    return None


def MergeSubtitles(merged_lines: list[SubtitleLine]) -> SubtitleLine:
    """
    Merge multiple lines into a single line with the same start and end times.
    """
    if not merged_lines:
        raise ValueError("No lines to merge")

    if len(merged_lines) < 2:
        return merged_lines[0]

    first_line: SubtitleLine = merged_lines[0]
    last_line: SubtitleLine = merged_lines[-1]
    merged_number: int = first_line.number or 1
    merged_start: timedelta = first_line.start or timedelta(seconds=0)
    merged_end: timedelta = last_line.end or timedelta(seconds=0)
    merged_content: str = "\n".join(
        line.text or "Missing text" for line in merged_lines
    )
    merged_translation: str = "\n".join(
        line.translation for line in merged_lines if line.translation
    )
    merged_original: str = "\n".join(
        line.original for line in merged_lines if line.original
    )

    # Create merged SubtitleLine directly
    merged_line = SubtitleLine.Construct(
        number=merged_number,
        start=merged_start,
        end=merged_end,
        text=merged_content,
        metadata=first_line.metadata,
    )
    merged_line.translation = merged_translation.strip()
    merged_line.original = merged_original.strip()
    return merged_line


def MergeTranslations(
    lines: list[SubtitleLine], translated: list[SubtitleLine]
) -> list[SubtitleLine]:
    """
    Replace lines with corresponding lines in translated
    """
    line_dict: dict[int | str, SubtitleLine] = {
        item.key: item for item in lines if item.key
    }

    for item in translated:
        line_dict[item.key] = item

    out_lines: list[SubtitleLine] = sorted(
        line_dict.values(), key=lambda item: item.key
    )

    return out_lines


def AbsorbedLineNumbers(
    originals: list[SubtitleLine], translated: list[SubtitleLine]
) -> set[int]:
    """
    Numbers of the source lines that a [MERGE] line in translated now covers.

    MatchTranslations marks each absorbed source line "[MERGED]" and extends the merged
    line's end time over it, so an absorbed line lies after a merged line and ends within it.
    """
    absorbed = [line for line in originals if line.translation == "[MERGED]"]
    return {
        line.number
        for line in absorbed
        if any(
            merged.number < line.number and line.end <= merged.end
            for merged in translated
        )
    }


def RestoreOmittedTranslations(
    originals: list[SubtitleLine],
    previous: dict[int, str | None],
    omitted: set[int],
    delivered: list[SubtitleLine],
    replaced: set[int],
) -> list[int]:
    """
    Give back the earlier translation of each source line that a retry reply left out.

    MatchTranslations clears every line the reply does not repeat (`omitted`, its unmatched
    lines; a fuzzy match on one only tags it), while the batch still delivers the earlier
    text. A line gets its translation back when its translated line
    is still delivered. An absorbed "[MERGED]" line gets it back only when the cue that
    carried it is delivered unchanged: a retry that undid the merge lost its text.
    Returns the numbers of the restored lines.
    """
    delivered_by_number = {line.number: line for line in delivered}
    restored: list[int] = []
    # A [MERGE N+M] marks N+1..M, so an absorbed line's carrier is the nearest earlier
    # line that was not absorbed itself. Any other cue can overlap it in time.
    carrier: SubtitleLine | None = None
    for line in originals:
        before = previous.get(line.number)
        if before != "[MERGED]":
            cue = delivered_by_number.get(line.number)
            carrier = cue if cue and line.number not in replaced else None
        if line.number not in omitted or not before:
            continue
        if before == "[MERGED]":
            kept = carrier is not None and line.end <= carrier.end
        else:
            kept = line.number in delivered_by_number
        if kept:
            line.translation = before
            restored.append(line.number)
    return restored


def ResyncTranslatedLines(
    original_lines: list[SubtitleLine], translated_lines: list[SubtitleLine]
):
    """
    Copy number, start and end from original lines to matching translated lines.
    """
    num_original: int = len(original_lines)
    num_translated: int = len(translated_lines)
    min_lines: int = min(num_original, num_translated)

    for i in range(min_lines):
        translated_lines[i].start = original_lines[i].start or timedelta(seconds=0)
        translated_lines[i].end = original_lines[i].end or timedelta(seconds=0)
        translated_lines[i].number = original_lines[i].number or i + 1

    if num_original < num_translated:
        logging.warning(
            f"Number of translated lines exceeds the number of original lines. "
            f"Removed {num_translated - num_original} extra translated lines."
        )
        del translated_lines[num_original:]

    elif num_original > num_translated:
        logging.warning(
            f"Number of lines in original and translated subtitles don't match. Synced {min_lines} lines."
        )


def FindSplitPoint(
    line: SubtitleLine,
    split_sequences: list[regex.Pattern[Any]],
    min_duration: timedelta,
    min_split_chars: int,
) -> int | None:
    """
    Find the optimal split point for a subtitle.

    The criteria are:
    Take break sequences as priority order, find the first matching sequence.
    Break at the occurrence that is as close to the middle as possible.
    Neither side of the split should be shorter than the minimum line duration
    """
    line_length: int = len(line.text or "")
    start_index: int = min_split_chars
    end_index: int = line_length - min_split_chars
    if end_index <= start_index:
        return None

    middle_index = line_length // 2

    for priority, seq in enumerate(split_sequences, start=0):
        matches: list[regex.Match[Any]] = (
            list(seq.finditer(line.text)) if line.text else []
        )
        if not matches:
            continue

        # Find the match that is closest to the middle of the text
        best_match = min(matches, key=lambda m: abs(m.end() - middle_index))
        split_index = best_match.end()
        if split_index < start_index or split_index > end_index:
            continue

        split_time = GetProportionalDuration(line, split_index, min_duration)

        # Skip if the split is too close to the start or end (exception for newlines)
        if split_time < min_duration or (line.duration - split_time) < min_duration:
            if priority > 0:
                continue

        return split_index

    return None


def GetProportionalDuration(
    line: SubtitleLine, num_characters: int, min_duration: timedelta | None = None
) -> timedelta:
    """
    Calculate the proportional duration of a character string as a percentage of a subtitle
    """
    line_duration = line.duration.total_seconds()
    line_length = len(line.text or "")

    if num_characters > line_length:
        raise ValueError("Proportion is longer than original line")

    length_ratio = num_characters / line_length
    length_seconds = line_duration * length_ratio

    if min_duration:
        length_seconds = max(length_seconds, min_duration.total_seconds())

    return timedelta(seconds=length_seconds)
