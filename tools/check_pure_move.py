#!/usr/bin/env python3
"""Verify that changed Python files between a base ref and HEAD are pure moves.

Collects all top-level AST statements across the changed Python files on both sides
as multisets, ignoring imports, ``__all__`` assignments, and module docstrings.
An extra copy on HEAD of a logger assignment (``x = logging.getLogger(...)``)
that already exists on the base side is allowed once per new file, so a new
module can declare its own logger.

Standard library only so the base branch copy can run from stdin:
    git show origin/main:tools/check_pure_move.py | uv run python - --base origin/main
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass


class CheckError(Exception):
    """Raised on git failures, decode errors, or Python syntax errors (exit 2)."""


@dataclass(frozen=True)
class StatementRecord:
    """One top-level AST statement collected from a single file revision."""

    path: str
    lineno: int
    name: str
    dump: str
    is_logger: bool


@dataclass(frozen=True)
class Mismatch:
    """One unmatched top-level statement reported on failure."""

    side: str
    record: StatementRecord


@dataclass(frozen=True)
class CompareResult:
    """Summary and mismatches produced by comparing base and HEAD statements."""

    files_checked: int
    base_count: int
    head_count: int
    extra_assignment_copies: int
    mismatches: list[Mismatch]


def _run_git(args: Sequence[str]) -> bytes:
    """Run git and return raw stdout bytes, raising CheckError on failure."""
    try:
        completed = subprocess.run(
            ["git", *args],
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise CheckError(f"failed to run git {' '.join(args)}: {exc}") from exc

    if completed.returncode != 0:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        if not detail:
            detail = f"exit code {completed.returncode}"
        raise CheckError(f"git {' '.join(args)} failed: {detail}")
    return completed.stdout


def find_merge_base(base_ref: str) -> str:
    """Return the merge-base commit SHA between base_ref and HEAD."""
    raw = _run_git(["merge-base", base_ref, "HEAD"])
    merge_base = raw.decode("utf-8", errors="replace").strip()
    if not merge_base:
        raise CheckError(f"empty merge-base for {base_ref!r} and HEAD")
    return merge_base


def list_changed_python_files(merge_base: str) -> list[tuple[str, str]]:
    """Return (status, path) pairs for Python files changed since merge_base.

    Uses ``--no-renames`` so renamed files appear as delete plus add, and ``-z``
    so paths are never quoted.
    """
    raw = _run_git(
        [
            "diff",
            "--name-status",
            "--no-renames",
            "-z",
            merge_base,
            "HEAD",
            "--",
            "*.py",
        ]
    )
    if not raw:
        return []

    tokens = raw.rstrip(b"\x00").split(b"\x00")
    if len(tokens) % 2 != 0:
        raise CheckError("unexpected git diff --name-status -z output format")

    entries: list[tuple[str, str]] = []
    for index in range(0, len(tokens), 2):
        try:
            status = tokens[index].decode("utf-8")
            path = tokens[index + 1].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CheckError(f"non-UTF-8 path in git diff output: {exc}") from exc
        entries.append((status, path))
    return entries


def read_git_file(rev: str, path: str) -> str:
    """Read a committed file's UTF-8 text from git."""
    raw = _run_git(["show", f"{rev}:{path}"])
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CheckError(f"{rev}:{path} is not valid UTF-8: {exc}") from exc


def _is_module_docstring(index: int, node: ast.stmt) -> bool:
    """Return True when node is a module-level docstring expression."""
    return (
        index == 0
        and isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def _is_all_assignment(node: ast.stmt) -> bool:
    """Return True when node assigns solely to ``__all__``."""
    if isinstance(node, ast.Assign):
        return bool(node.targets) and all(
            isinstance(target, ast.Name) and target.id == "__all__"
            for target in node.targets
        )
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return isinstance(node.target, ast.Name) and node.target.id == "__all__"
    return False


def _is_ignored_statement(index: int, node: ast.stmt) -> bool:
    """Return True for imports, module docstrings, and ``__all__`` assignments."""
    return (
        isinstance(node, (ast.Import, ast.ImportFrom))
        or _is_module_docstring(index, node)
        or _is_all_assignment(node)
    )


def _is_logger_assignment(node: ast.stmt) -> bool:
    """Return True for ``name = logging.getLogger(...)`` or ``getLogger(...)``."""
    if not isinstance(node, (ast.Assign, ast.AnnAssign)):
        return False
    value = node.value
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    if isinstance(func, ast.Attribute):
        return func.attr == "getLogger"
    return isinstance(func, ast.Name) and func.id == "getLogger"


def _statement_name(node: ast.stmt) -> str:
    """Return a concise readable label for a top-level AST statement."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.Assign):
        return ", ".join(ast.unparse(target) for target in node.targets)
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return ast.unparse(node.target)
    if isinstance(node, ast.TypeAlias):
        return node.name.id
    return type(node).__name__


def extract_statements(source: str, path: str, rev_label: str) -> list[StatementRecord]:
    """Parse source and return non-ignored top-level statement records."""
    if not source:
        return []

    try:
        tree = ast.parse(source, filename=f"{rev_label}:{path}")
    except (SyntaxError, ValueError) as exc:
        raise CheckError(f"failed to parse {rev_label}:{path}: {exc}") from exc

    records: list[StatementRecord] = []
    for index, node in enumerate(tree.body):
        if _is_ignored_statement(index, node):
            continue
        records.append(
            StatementRecord(
                path=path,
                lineno=getattr(node, "lineno", 0),
                name=_statement_name(node),
                dump=ast.dump(node, include_attributes=False),
                is_logger=_is_logger_assignment(node),
            )
        )
    return records


def _cancel_matching(
    base_recs: list[StatementRecord], head_recs: list[StatementRecord]
) -> tuple[list[StatementRecord], list[StatementRecord]]:
    """Cancel same-path duplicates first, then cross-file matching dumps."""
    base_by_path: dict[str, list[StatementRecord]] = defaultdict(list)
    head_by_path: dict[str, list[StatementRecord]] = defaultdict(list)
    for rec in base_recs:
        base_by_path[rec.path].append(rec)
    for rec in head_recs:
        head_by_path[rec.path].append(rec)

    unmatched_base: list[StatementRecord] = []
    unmatched_head: list[StatementRecord] = []
    for path in sorted(base_by_path.keys() | head_by_path.keys()):
        b_path = base_by_path.get(path, [])
        h_path = head_by_path.get(path, [])
        overlap = min(len(b_path), len(h_path))
        unmatched_base.extend(b_path[overlap:])
        unmatched_head.extend(h_path[overlap:])

    cross_overlap = min(len(unmatched_base), len(unmatched_head))
    return unmatched_base[cross_overlap:], unmatched_head[cross_overlap:]


def compare_statements(
    files_checked: int,
    base_records: Sequence[StatementRecord],
    head_records: Sequence[StatementRecord],
    added_paths: frozenset[str] = frozenset(),
) -> CompareResult:
    """Compare base and HEAD statement multisets with the logger-copy exception.

    Extra HEAD copies of a logger assignment that exists on the base side are
    allowed only in files new on HEAD (``added_paths``), one per new file.
    """
    base_by_dump: dict[str, list[StatementRecord]] = defaultdict(list)
    head_by_dump: dict[str, list[StatementRecord]] = defaultdict(list)
    for rec in base_records:
        base_by_dump[rec.dump].append(rec)
    for rec in head_records:
        head_by_dump[rec.dump].append(rec)

    extra_assignment_copies = 0
    mismatches: list[Mismatch] = []
    for dump in base_by_dump.keys() | head_by_dump.keys():
        b_list = base_by_dump.get(dump, [])
        h_list = head_by_dump.get(dump, [])
        if len(b_list) == len(h_list):
            continue
        extra = len(h_list) - len(b_list)
        if b_list and extra > 0 and b_list[0].is_logger:
            new_files = {rec.path for rec in h_list if rec.path in added_paths}
            if extra <= len(new_files):
                extra_assignment_copies += extra
                continue

        rem_base, rem_head = _cancel_matching(b_list, h_list)
        mismatches.extend(Mismatch("removed", rec) for rec in rem_base)
        mismatches.extend(Mismatch("added", rec) for rec in rem_head)

    mismatches.sort(
        key=lambda item: (
            0 if item.side == "removed" else 1,
            item.record.path,
            item.record.lineno,
            item.record.name,
        )
    )
    return CompareResult(
        files_checked=files_checked,
        base_count=len(base_records),
        head_count=len(head_records),
        extra_assignment_copies=extra_assignment_copies,
        mismatches=mismatches,
    )


def build_parser() -> argparse.ArgumentParser:
    """Build the command-line argument parser."""
    parser = argparse.ArgumentParser(
        description="Check that changed Python files only perform pure AST moves."
    )
    parser.add_argument(
        "--base",
        required=True,
        help="Git base ref to compare against committed HEAD.",
    )
    parser.add_argument(
        "--step",
        default=None,
        help="Optional roadmap step ID to log in the output header.",
    )
    return parser


def format_header(base: str, step: str | None) -> str:
    """Format the first output line containing optional step ID and base ref."""
    if step:
        return f"check_pure_move: step {step}, base {base}"
    return f"check_pure_move: base {base}"


def _run_check(base_ref: str) -> CompareResult:
    """Collect changed files from git and compare their top-level AST statements."""
    merge_base = find_merge_base(base_ref)
    changed_files = list_changed_python_files(merge_base)

    base_records: list[StatementRecord] = []
    head_records: list[StatementRecord] = []
    for status, path in changed_files:
        if status != "A":
            old_source = read_git_file(merge_base, path)
            base_records.extend(extract_statements(old_source, path, merge_base))
        if status != "D":
            new_source = read_git_file("HEAD", path)
            head_records.extend(extract_statements(new_source, path, "HEAD"))

    added_paths = frozenset(path for status, path in changed_files if status == "A")
    return compare_statements(
        len(changed_files), base_records, head_records, added_paths
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Run the pure-move check and return exit code 0, 1, or 2."""
    args = build_parser().parse_args(argv)
    print(format_header(args.base, args.step))

    try:
        result = _run_check(args.base)
    except CheckError as exc:
        print(f"check_pure_move: error: {exc}", file=sys.stderr)
        return 2

    if not result.mismatches:
        suffix = ""
        if result.extra_assignment_copies:
            suffix = (
                f", {result.extra_assignment_copies} extra assignment "
                f"{'copy' if result.extra_assignment_copies == 1 else 'copies'} allowed"
            )
        print(
            f"check_pure_move: OK ({result.files_checked} files, "
            f"{result.base_count} base statements, "
            f"{result.head_count} HEAD statements{suffix})"
        )
        return 0

    removed = 0
    added = 0
    for mismatch in result.mismatches:
        if mismatch.side == "removed":
            removed += 1
        else:
            added += 1
        rec = mismatch.record
        print(f"{mismatch.side} {rec.path}:{rec.lineno} {rec.name}")

    print(
        f"check_pure_move: FAIL ({result.files_checked} files, "
        f"{removed} removed, {added} added)"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
