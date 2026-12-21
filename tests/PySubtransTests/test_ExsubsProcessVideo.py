"""Characterization tests for exsubs.process_video_file: its skip rules, the local copy
and extraction, the subtitle passes, translation, the Finnish fixer and its messages, in
the order the side effects happen."""

import os
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call, patch

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.MKV.Config import MKVConfig, TranslationMode
from scripts import exsubs

BASE_ENV: dict[str, str] = {
    "PATH": os.environ.get("PATH", ""),
    "VERTEX_PROJECT": "test-project",
}

SOURCE_SRT = "1\n00:00:01,000 --> 00:00:02,000\nHi\n"


class TestExsubsProcessVideo(LoggedTestCase):
    def setUp(self):
        super().setUp()
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.video = self.directory / "Show.S01E01.mkv"
        self.video.write_bytes(b"video bytes")
        self.srt = self.directory / "Show.S01E01.srt"
        self.out = self.directory / "Show.S01E01.fi.srt"
        self.calls = MagicMock()
        self.calls.extract_subtitles.side_effect = self._extract
        self.calls.translate_subtitles.side_effect = self._translate
        self.calls._fix_finnish_subtitles.return_value = True
        self.extract_result = True
        self.translation_text: str | None = "1\n00:00:01,000 --> 00:00:02,000\nMoi\n"

    def _extract(self, source: Path, target: Path, *_args: Any) -> bool:
        if self.extract_result:
            target.write_text(SOURCE_SRT)
        return self.extract_result

    def _translate(self, _source: Path, target: Path, *_args: Any, **_kwargs: Any):
        if self.translation_text is not None:
            target.write_text(self.translation_text)

    def _run(self, video: Path | None = None, **kwargs: Any) -> bool:
        """Run process_video_file with every side effect recorded, in order."""
        config = kwargs.pop("config", MKVConfig(instruction_file=Path("none.txt")))
        names = (
            "extract_subtitles",
            "preprocess_timecodes",
            "filter_subtitles",
            "postprocess_timecodes",
            "translate_subtitles",
            "_fix_finnish_subtitles",
            "logger",
        )
        mocks = {name: getattr(self.calls, name) for name in names}
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.multiple(exsubs, **mocks),
            patch.object(exsubs.console, "print", self.calls.print),
        ):
            return exsubs.process_video_file(
                video or self.video,
                config,
                TranslationMode.GEMINI,
                False,
                True,
                **kwargs,
            )

    def _call_names(self) -> list[str]:
        return [name for name, _args, _kwargs in self.calls.mock_calls]

    def test_non_mkv_file_is_skipped(self):
        video = self.directory / "Show.S01E01.mp4"
        video.write_bytes(b"")
        result = self._run(video)
        self.assertLoggedFalse("result", result)
        self.assertLoggedEqual(
            "calls",
            [
                call.logger.info(f"Processing {video}"),
                call.logger.warning(f"Skipping {video} - only MKV files are supported"),
            ],
            self.calls.mock_calls,
        )

    def test_existing_translation_is_skipped(self):
        self.out.write_text("done")
        result = self._run()
        self.assertLoggedTrue("result", result)
        self.assertLoggedEqual(
            "calls",
            [
                call.logger.info(f"Processing {self.video}"),
                call.logger.info(
                    f"Skipping {self.video} - translated subtitle already exists"
                ),
            ],
            self.calls.mock_calls,
        )

    def test_empty_translation_is_translated_again(self):
        self.out.write_text("")
        self.srt.write_text(SOURCE_SRT)
        result = self._run()
        self.assertLoggedTrue("result", result)
        self.assertLoggedIn(
            "warning",
            call.logger.warning(
                f"Empty translated subtitle found, translating again: {self.out.name}"
            ),
            self.calls.mock_calls,
        )
        self.assertLoggedEqual(
            "calls",
            [
                "logger.info",
                "logger.warning",
                "preprocess_timecodes",
                "filter_subtitles",
                "postprocess_timecodes",
                "translate_subtitles",
                "_fix_finnish_subtitles",
            ],
            self._call_names(),
        )
        self.assertLoggedEqual("translation kept", "1", self.out.read_text()[0])

    def test_extract_translate_and_fix(self):
        self.calls._fix_finnish_subtitles.return_value = False
        result = self._run()
        self.assertLoggedFalse("fixer result is returned", result)
        self.assertLoggedEqual(
            "calls",
            [
                call.logger.info(f"Processing {self.video}"),
                call.extract_subtitles(self.video, self.srt, False, True),
                call.preprocess_timecodes(self.srt),
                call.filter_subtitles(self.srt),
                call.postprocess_timecodes(self.srt),
                call.translate_subtitles(
                    self.srt,
                    self.out,
                    self.calls.translate_subtitles.call_args.args[2],
                    TranslationMode.GEMINI,
                    show_progress=True,
                    show_metrics=True,
                    parallel_batches=False,
                    parallel_workers=4,
                    max_batch_size_arg=None,
                    min_batch_size_arg=None,
                ),
                call._fix_finnish_subtitles(self.out),
            ],
            self.calls.mock_calls,
        )
        self.assertLoggedFalse("extracted source removed", self.srt.exists())
        self.assertLoggedTrue("translation kept", self.out.exists())

    def test_translate_arguments_are_passed_through(self):
        self.srt.write_text(SOURCE_SRT)
        self._run(
            show_metrics=False,
            parallel_batches=True,
            parallel_workers=8,
            max_batch_size=40,
            min_batch_size=5,
        )
        self.assertLoggedEqual(
            "translate kwargs",
            {
                "show_progress": True,
                "show_metrics": False,
                "parallel_batches": True,
                "parallel_workers": 8,
                "max_batch_size_arg": 40,
                "min_batch_size_arg": 5,
            },
            self.calls.translate_subtitles.call_args.kwargs,
        )

    def test_existing_source_is_not_extracted_and_filter_can_be_off(self):
        self.srt.write_text(SOURCE_SRT)
        result = self._run(filter_subs=False)
        self.assertLoggedTrue("result", result)
        self.assertLoggedEqual(
            "calls",
            [
                "logger.info",
                "preprocess_timecodes",
                "postprocess_timecodes",
                "translate_subtitles",
                "_fix_finnish_subtitles",
            ],
            self._call_names(),
        )

    def test_extraction_failure_returns_false(self):
        self.extract_result = False
        result = self._run()
        self.assertLoggedFalse("result", result)
        self.assertLoggedEqual(
            "calls", ["logger.info", "extract_subtitles"], self._call_names()
        )

    def test_missing_output_returns_false_and_keeps_source(self):
        self.srt.write_text(SOURCE_SRT)
        self.translation_text = None
        result = self._run()
        self.assertLoggedFalse("result", result)
        self.assertLoggedEqual(
            "last call",
            call.logger.error(f"Translation produced no output file: {self.out}"),
            self.calls.mock_calls[-1],
        )
        self.assertLoggedTrue("extracted source kept", self.srt.exists())

    def test_output_at_alternative_name_is_moved_and_fixed(self):
        self.srt.write_text(SOURCE_SRT)
        alternative = self.directory / "Show.S01E01.translated.srt"

        def translate(*_args: Any, **_kwargs: Any):
            alternative.write_text("1\n00:00:01,000 --> 00:00:02,000\nMoi\n")

        self.calls.translate_subtitles.side_effect = translate
        result = self._run()
        self.assertLoggedTrue("result", result)
        self.assertLoggedEqual(
            "fixed file",
            call._fix_finnish_subtitles(self.out),
            self.calls.mock_calls[-1],
        )
        self.assertLoggedTrue("output at final path", self.out.exists())

    def test_other_language_skips_fixer(self):
        self.srt.write_text(SOURCE_SRT)
        config = MKVConfig(instruction_file=Path("none.txt"), target_language="German")
        result = self._run(config=config)
        self.assertLoggedTrue("result", result)
        self.assertLoggedNotIn("no fixer", "_fix_finnish_subtitles", self._call_names())
        self.assertLoggedTrue(
            "german output", (self.directory / "Show.S01E01.de.srt").exists()
        )
        self.assertLoggedFalse("extracted source removed", self.srt.exists())

    def test_translation_error_is_logged_and_raised(self):
        self.srt.write_text(SOURCE_SRT)
        self.calls.translate_subtitles.side_effect = RuntimeError("boom")
        with self.assertRaises(RuntimeError):
            self._run()
        self.assertLoggedEqual(
            "last call",
            call.logger.error("Translation failed: boom"),
            self.calls.mock_calls[-1],
        )
        self.assertLoggedTrue("extracted source kept", self.srt.exists())

    def test_fixer_error_is_logged_and_raised(self):
        self.srt.write_text(SOURCE_SRT)
        self.calls._fix_finnish_subtitles.side_effect = OSError("fixer gone")
        with self.assertRaises(OSError):
            self._run()
        self.assertLoggedEqual(
            "last call",
            call.logger.error("Translation failed: fixer gone"),
            self.calls.mock_calls[-1],
        )

    def _copy_local(self, copy_error: Exception | None = None) -> tuple[bool, Path]:
        temp = self.directory / "local-copy.mkv"

        def mkstemp(suffix: str = "") -> tuple[int, str]:
            self.calls.mkstemp(suffix=suffix)
            return os.open(temp, os.O_CREAT | os.O_RDWR), str(temp)

        def copy2(source: Path, target: Path) -> None:
            self.calls.copy2(source, target)
            if copy_error:
                raise copy_error
            Path(target).write_bytes(Path(source).read_bytes())

        with (
            patch.object(exsubs.tempfile, "mkstemp", side_effect=mkstemp),
            patch.object(exsubs.shutil, "copy2", side_effect=copy2),
        ):
            return self._run(copy_local=True), temp

    def test_copy_local_extracts_from_temp_copy_and_removes_it(self):
        result, temp = self._copy_local()
        self.assertLoggedTrue("result", result)
        self.assertLoggedFalse("temp removed", temp.exists())
        self.assertLoggedEqual(
            "calls",
            [
                "logger.info",
                "mkstemp",
                "print",
                "copy2",
                "print",
                "extract_subtitles",
                "print",
                "preprocess_timecodes",
                "filter_subtitles",
                "postprocess_timecodes",
                "translate_subtitles",
                "_fix_finnish_subtitles",
            ],
            self._call_names(),
        )
        prints = [c.args[0] for c in self.calls.print.call_args_list]
        self.assertLoggedEqual(
            "copy message",
            f"[blue]Copying to local temp (0.0 GB):[/blue] {temp}",
            prints[0],
        )
        self.assertLoggedTrue(
            "copied message", prints[1].startswith("[green]✓ Copied in ")
        )
        self.assertLoggedEqual(
            "removed message", f"[dim]Removed temp file: {temp}[/dim]", prints[2]
        )
        self.assertLoggedEqual(
            "extraction source",
            call.extract_subtitles(temp, self.srt, False, True),
            self.calls.mock_calls[5],
        )
        self.assertLoggedEqual(
            "copy", call.copy2(self.video, temp), self.calls.mock_calls[3]
        )
        self.assertLoggedEqual(
            "temp suffix", call.mkstemp(suffix=".mkv"), self.calls.mock_calls[1]
        )

    def test_copy_local_failure_removes_temp_and_returns_false(self):
        result, temp = self._copy_local(OSError("disk full"))
        self.assertLoggedFalse("result", result)
        self.assertLoggedFalse("temp removed", temp.exists())
        self.assertLoggedEqual(
            "calls",
            ["logger.info", "mkstemp", "print", "copy2", "logger.error"],
            self._call_names(),
        )
        self.assertLoggedEqual(
            "error",
            call.logger.error("Failed to copy to local temp: disk full"),
            self.calls.mock_calls[-1],
        )

    def test_copy_local_extraction_failure_still_removes_temp(self):
        self.extract_result = False
        result, temp = self._copy_local()
        self.assertLoggedFalse("result", result)
        self.assertLoggedFalse("temp removed", temp.exists())
        self.assertLoggedEqual(
            "calls",
            [
                "logger.info",
                "mkstemp",
                "print",
                "copy2",
                "print",
                "extract_subtitles",
                "print",
            ],
            self._call_names(),
        )
