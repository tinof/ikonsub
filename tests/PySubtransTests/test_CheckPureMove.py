"""Tests for tools/check_pure_move.py: AST pure-move verification (E5.14)."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from PySubtrans.Helpers.TestCases import LoggedTestCase

CHECKER_PATH = Path(__file__).resolve().parents[2] / "tools" / "check_pure_move.py"

BASE_ORIGINAL = '''"""Original module docstring."""

import logging
import math

__all__ = ["compute_total", "format_label", "ItemBox", "keep_here"]

logger = logging.getLogger(__name__)


def compute_total(values: list[int]) -> int:
    """Return the sum of integer values."""
    total = 0
    for value in values:
        total += value
    return total


def format_label(name: str, count: int) -> str:
    """Format a display label."""
    return f"{name}: {math.fabs(count):.0f}"


class ItemBox:
    """Store a labelled item value."""

    def __init__(self, label: str, amount: int) -> None:
        self.label = label
        self.amount = amount

    def summary(self) -> str:
        return format_label(self.label, self.amount)


def keep_here(flag: bool) -> str:
    """Function that stays in original.py."""
    logger.debug("keep_here called with %s", flag)
    return "yes" if flag else "no"
'''

SPLIT_ORIGINAL = '''"""Original module docstring."""

import logging

from moved import ItemBox, compute_total, format_label

__all__ = ["compute_total", "format_label", "ItemBox", "keep_here"]

logger = logging.getLogger(__name__)


def keep_here(flag: bool) -> str:
    """Function that stays in original.py."""
    logger.debug("keep_here called with %s", flag)
    return "yes" if flag else "no"
'''

SPLIT_MOVED = '''"""Moved helpers extracted from original."""

import logging
import math

__all__ = ["compute_total", "format_label", "ItemBox"]

logger = logging.getLogger(__name__)


def compute_total(values: list[int]) -> int:
    """Return the sum of integer values."""
    total = 0
    for value in values:
        total += value
    return total


def format_label(name: str, count: int) -> str:
    """Format a display label."""
    return f"{name}: {math.fabs(count):.0f}"


class ItemBox:
    """Store a labelled item value."""

    def __init__(self, label: str, amount: int) -> None:
        self.label = label
        self.amount = amount

    def summary(self) -> str:
        return format_label(self.label, self.amount)
'''


def _git_env() -> dict[str, str]:
    """Build an isolated subprocess environment that ignores user git config."""
    env = os.environ.copy()
    env.update(
        {
            "GIT_AUTHOR_NAME": "Test Author",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test Committer",
            "GIT_COMMITTER_EMAIL": "test@example.com",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
    )
    return env


class TestCheckPureMove(LoggedTestCase):
    """Verify pure-move detection, mismatch reporting, and stdin execution."""

    def setUp(self) -> None:
        super().setUp()
        self._directory = tempfile.TemporaryDirectory()
        self.addCleanup(self._directory.cleanup)
        self.repo_root = Path(self._directory.name)
        self._git("init", "-b", "main")
        self._commit_files({"original.py": BASE_ORIGINAL}, "Add base original module")
        self._git("checkout", "-b", "feat/split")

    def _git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=self.repo_root,
            env=_git_env(),
            capture_output=True,
            text=True,
            check=True,
        )

    def _commit_files(self, files: dict[str, str | None], message: str) -> None:
        paths: list[str] = []
        for rel_path, content in files.items():
            target = self.repo_root / rel_path
            if content is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            paths.append(rel_path)
        self._git("add", "--", *paths)
        self._git("commit", "-m", message)

    def _run_checker(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(CHECKER_PATH), *args],
            cwd=self.repo_root,
            env=_git_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def _run_checker_stdin(self, *args: str) -> subprocess.CompletedProcess[str]:
        script = CHECKER_PATH.read_text(encoding="utf-8")
        return subprocess.run(
            [sys.executable, "-", *args],
            input=script,
            cwd=self.repo_root,
            env=_git_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    def _commit_pure_move(self) -> None:
        self._commit_files(
            {"original.py": SPLIT_ORIGINAL, "moved.py": SPLIT_MOVED},
            "Move helpers into moved.py",
        )

    def test_pure_move_passes(self) -> None:
        self._commit_pure_move()
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 0, result.returncode)
        self.assertLoggedIn("files summary", "2 files", result.stdout)
        self.assertLoggedIn("base count", "5 base statements", result.stdout)
        self.assertLoggedIn("head count", "6 HEAD statements", result.stdout)
        self.assertLoggedIn(
            "extra logger copy", "1 extra assignment copy allowed", result.stdout
        )

    def test_edited_moved_function_fails(self) -> None:
        edited_moved = SPLIT_MOVED.replace("total = 0", "total = 1")
        self._commit_files(
            {"original.py": SPLIT_ORIGINAL, "moved.py": edited_moved},
            "Move helpers and edit compute_total",
        )
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 1, result.returncode)
        self.assertLoggedIn("removed marker", "removed", result.stdout)
        self.assertLoggedIn("added marker", "added", result.stdout)
        self.assertLoggedIn("base path", "original.py", result.stdout)
        self.assertLoggedIn("head path", "moved.py", result.stdout)
        self.assertLoggedIn("function name", "compute_total", result.stdout)

    def test_deleted_function_fails(self) -> None:
        without_label = SPLIT_MOVED.replace(
            "def format_label(name: str, count: int) -> str:\n"
            '    """Format a display label."""\n'
            '    return f"{name}: {math.fabs(count):.0f}"\n\n\n',
            "",
        )
        self._commit_files(
            {"original.py": SPLIT_ORIGINAL, "moved.py": without_label},
            "Move helpers and drop format_label",
        )
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 1, result.returncode)
        self.assertLoggedIn("removed marker", "removed", result.stdout)
        self.assertLoggedIn("deleted function", "format_label", result.stdout)

    def test_step_flag_logged_in_header(self) -> None:
        self._commit_pure_move()
        result = self._run_checker("--step", "E5.2", "--base", "main")
        self.assertLoggedEqual("exit code", 0, result.returncode)
        first_line = result.stdout.splitlines()[0]
        self.assertLoggedEqual(
            "header line", "check_pure_move: step E5.2, base main", first_line
        )

    def test_stdin_invocation_matches_path(self) -> None:
        self._commit_pure_move()
        by_path = self._run_checker("--base", "main", "--step", "E5.2")
        by_stdin = self._run_checker_stdin("--base", "main", "--step", "E5.2")
        self.assertLoggedEqual("pure move stdin exit", 0, by_stdin.returncode)
        self.assertLoggedEqual("pure move stdout", by_path.stdout, by_stdin.stdout)

        edited_moved = SPLIT_MOVED.replace("total = 0", "total = 1")
        self._commit_files({"moved.py": edited_moved}, "Edit compute_total")
        edited_stdin = self._run_checker_stdin("--base", "main", "--step", "E5.2")
        self.assertLoggedEqual("edited stdin exit", 1, edited_stdin.returncode)
        self.assertLoggedIn("edited function", "compute_total", edited_stdin.stdout)

    def test_new_assignment_not_in_base_fails(self) -> None:
        with_extra = SPLIT_MOVED + "\nEXTRA_LIMIT = 99\n"
        self._commit_files(
            {"original.py": SPLIT_ORIGINAL, "moved.py": with_extra},
            "Move helpers and add EXTRA_LIMIT",
        )
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 1, result.returncode)
        self.assertLoggedIn("added assignment", "added moved.py:", result.stdout)
        self.assertLoggedIn("assignment name", "EXTRA_LIMIT", result.stdout)

    def test_logger_copy_in_existing_file_fails(self) -> None:
        with_copy = SPLIT_ORIGINAL + "\nlogger = logging.getLogger(__name__)\n"
        self._commit_files(
            {"original.py": with_copy, "moved.py": SPLIT_MOVED},
            "Move helpers and copy the logger twice into original.py",
        )
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 1, result.returncode)
        self.assertLoggedIn("added logger", "added original.py:", result.stdout)

    def test_non_logger_copy_in_new_file_fails(self) -> None:
        base_with_limit = BASE_ORIGINAL + "\nLIMIT = {}\n"
        self._git("checkout", "main")
        self._commit_files({"original.py": base_with_limit}, "Add LIMIT on main")
        self._git("checkout", "-B", "feat/split")
        split_with_limit = SPLIT_ORIGINAL + "\nLIMIT = {}\n"
        moved_with_limit = SPLIT_MOVED + "\nLIMIT = {}\n"
        self._commit_files(
            {"original.py": split_with_limit, "moved.py": moved_with_limit},
            "Move helpers and copy LIMIT into moved.py",
        )
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 1, result.returncode)
        self.assertLoggedIn("copied assignment", "LIMIT", result.stdout)

    def test_pure_rename_passes(self) -> None:
        self._git("mv", "original.py", "renamed.py")
        self._git("commit", "-m", "Rename original.py to renamed.py")
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 0, result.returncode)
        self.assertLoggedIn("files summary", "2 files", result.stdout)

    def test_uncommitted_working_tree_changes_ignored(self) -> None:
        self._commit_pure_move()
        (self.repo_root / "moved.py").write_text(
            SPLIT_MOVED.replace("total = 0", "total = 999"), encoding="utf-8"
        )
        result = self._run_checker("--base", "main")
        self.assertLoggedEqual("exit code", 0, result.returncode)

    def test_errors_exit_two(self) -> None:
        with self.subTest(case="unknown base ref"):
            result = self._run_checker("--base", "nonexistent-ref")
            self.assertLoggedEqual("exit code", 2, result.returncode)

        with self.subTest(case="missing base argument"):
            result = self._run_checker()
            self.assertLoggedEqual("exit code", 2, result.returncode)

        with self.subTest(case="unparseable python file"):
            self._commit_files({"broken.py": "def broken(:\n"}, "Add syntax error")
            result = self._run_checker("--base", "main")
            self.assertLoggedEqual("exit code", 2, result.returncode)
