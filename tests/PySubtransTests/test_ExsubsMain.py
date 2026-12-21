"""Characterization tests for exsubs.main: early exits, config, parallel defaults, the
order of its setup steps, the lock and the arguments it hands to file or directory mode."""

import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.MKV.Config import TranslationMode
from scripts import exsubs

BASE_ENV: dict[str, str] = {
    "PATH": os.environ.get("PATH", ""),
    "VERTEX_PROJECT": "test-project",
}


class TestExsubsMain(LoggedTestCase):
    def setUp(self):
        super().setUp()
        self._home = tempfile.TemporaryDirectory()
        self.home = self._home.name
        self.calls = MagicMock()
        self.lock = MagicMock()
        self.lock.is_locked = True
        self.calls.attach_mock(self.lock, "lock")

    def tearDown(self):
        self._home.cleanup()
        super().tearDown()

    def _run_main(self, argv: list[str], env: dict[str, str] | None = None) -> int:
        """Run main with every side effect recorded, in order, on self.calls."""

        def file_lock(path: str) -> MagicMock:
            self.calls.FileLock(path)
            return self.lock

        names = (
            "load_dotenv",
            "run_diagnostics",
            "setup_vertex",
            "verify_dependencies",
            "verify_api_key",
            "process_video_file",
            "process_directory",
        )
        mocks = {name: getattr(self.calls, name) for name in names}
        with (
            patch.dict(
                os.environ,
                {**BASE_ENV, "HOME": self.home, **(env or {})},
                clear=True,
            ),
            patch.object(exsubs.sys, "argv", ["exsubs", *argv]),
            patch.object(exsubs, "FileLock", side_effect=file_lock),
            patch.multiple(exsubs, **mocks),
        ):
            return exsubs.main()

    def _call_names(self) -> list[str]:
        return [name for name, _args, _kwargs in self.calls.mock_calls]

    def test_diagnose_runs_after_dotenv_and_stops(self):
        code = self._run_main(["--diagnose"])
        self.assertLoggedEqual("exit code", 0, code)
        self.assertLoggedEqual(
            "calls", ["load_dotenv", "run_diagnostics"], self._call_names()
        )
        self.assertLoggedIs(
            "diagnostics console",
            exsubs.console,
            self.calls.run_diagnostics.call_args.args[0],
        )

    def test_setup_vertex_returns_its_exit_code(self):
        self.calls.setup_vertex.return_value = 3
        code = self._run_main(["--setup-vertex", "-y"])
        self.assertLoggedEqual("exit code", 3, code)
        self.assertLoggedEqual(
            "calls", ["load_dotenv", "setup_vertex"], self._call_names()
        )
        self.assertLoggedEqual(
            "yes flag", {"yes": True}, self.calls.setup_vertex.call_args.kwargs
        )

    def test_diagnose_wins_over_setup_vertex(self):
        code = self._run_main(["--diagnose", "--setup-vertex"])
        self.assertLoggedEqual("exit code", 0, code)
        self.assertLoggedEqual("setup not run", 0, self.calls.setup_vertex.call_count)

    def test_unsupported_language_exits_before_checks(self):
        with self.assertRaises(SystemExit) as raised:
            self._run_main(["-l", "Klingon", "x.mkv"])
        self.assertLoggedEqual("exit status", 1, raised.exception.code)
        self.assertLoggedEqual("calls", ["load_dotenv"], self._call_names())

    def test_single_file_call_order_and_arguments(self):
        self.calls.process_video_file.return_value = True
        code = self._run_main(
            ["--gpt", "-l", "German", "--no-filter", "--copy-local", "-i", "x.mkv"]
        )
        self.assertLoggedEqual("exit code", 0, code)
        self.assertLoggedEqual(
            "calls",
            [
                "load_dotenv",
                "verify_dependencies",
                "verify_api_key",
                "FileLock",
                "lock.acquire",
                "lock.acquire().__enter__",
                "process_video_file",
                "lock.acquire().__exit__",
                "lock.release",
            ],
            self._call_names(),
        )
        self.assertLoggedEqual(
            "language code", ("de",), self.calls.verify_dependencies.call_args.args
        )
        self.assertLoggedEqual(
            "api key mode",
            (TranslationMode.CHATGPT,),
            self.calls.verify_api_key.call_args.args,
        )
        self.assertLoggedEqual(
            "lock path",
            (os.path.join(self.home, ".cache", "exsubs.lock"),),
            self.calls.FileLock.call_args.args,
        )
        self.assertLoggedTrue(
            "lock dir created", os.path.isdir(os.path.join(self.home, ".cache"))
        )
        self.assertLoggedEqual(
            "lock timeout", {"timeout": 5}, self.lock.acquire.call_args.kwargs
        )
        args = self.calls.process_video_file.call_args.args
        self.assertLoggedEqual("path", Path("x.mkv"), args[0])
        self.assertLoggedEqual("target language", "German", args[1].target_language)
        self.assertLoggedEqual(
            "positional", (TranslationMode.CHATGPT, True, True, True), args[2:]
        )
        self.assertLoggedEqual(
            "keywords",
            {
                "copy_local": True,
                "parallel_batches": False,
                "parallel_workers": 4,
                "max_batch_size": None,
                "min_batch_size": None,
                "filter_subs": False,
            },
            self.calls.process_video_file.call_args.kwargs,
        )

    def test_directory_mode_arguments(self):
        self.calls.process_directory.return_value = 0
        code = self._run_main(
            [
                "--gpt",
                "--parallel",
                "--no-progress",
                "--max-batch-size",
                "90",
                "--min-batch-size",
                "20",
            ]
        )
        self.assertLoggedEqual("exit code", 0, code)
        args = self.calls.process_directory.call_args.args
        self.assertLoggedEqual("target language", "Finnish", args[0].target_language)
        self.assertLoggedEqual(
            "positional", (TranslationMode.CHATGPT, False, False), args[1:]
        )
        self.assertLoggedEqual(
            "keywords",
            {
                "copy_local": False,
                "parallel_batches": True,
                "parallel_workers": 8,
                "max_batch_size": 90,
                "min_batch_size": 20,
                "filter_subs": True,
                "show_metrics": True,
            },
            self.calls.process_directory.call_args.kwargs,
        )

    def test_explicit_parallel_workers_are_kept(self):
        self.calls.process_video_file.return_value = True
        self._run_main(["--claude", "--parallel-workers", "3", "x.mkv"])
        kwargs = self.calls.process_video_file.call_args.kwargs
        self.assertLoggedTrue("parallel", kwargs["parallel_batches"])
        self.assertLoggedEqual("workers", 3, kwargs["parallel_workers"])

    def test_gemini_api_key_stays_sequential(self):
        self.calls.process_video_file.return_value = True
        self._run_main(["--gemini", "x.mkv"], env={"GEMINI_USE_VERTEX": "0"})
        kwargs = self.calls.process_video_file.call_args.kwargs
        self.assertLoggedFalse("sequential", kwargs["parallel_batches"])
        self.assertLoggedEqual("workers", 4, kwargs["parallel_workers"])

    def test_lock_timeout_returns_one_without_processing(self):
        self.lock.acquire.side_effect = TimeoutError()
        self.lock.is_locked = False
        code = self._run_main(["x.mkv"])
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedEqual(
            "not processed", 0, self.calls.process_video_file.call_count
        )
        self.assertLoggedEqual("not released", 0, self.lock.release.call_count)

    def test_unexpected_processing_error_returns_one_and_releases(self):
        self.calls.process_video_file.side_effect = RuntimeError("boom")
        code = self._run_main(["x.mkv"])
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedEqual("released", 1, self.lock.release.call_count)

    def test_lock_error_outside_processing_returns_one(self):
        self.lock.acquire.side_effect = OSError("read-only")
        code = self._run_main(["x.mkv"])
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedEqual(
            "not processed", 0, self.calls.process_video_file.call_count
        )

    def test_directory_mode_error_returns_one(self):
        self.calls.process_directory.side_effect = exsubs.IncompleteTranslationError(
            "x"
        )
        code = self._run_main([])
        self.assertLoggedEqual("exit code", 1, code)
