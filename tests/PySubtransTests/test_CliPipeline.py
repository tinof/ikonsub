"""Tests for the exsubs/transubs CLI wiring: batch-size precedence, the Finnish pipeline
settings, partial translations, exit codes and the fix-finnish-subs invocation."""

import contextlib
import os
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.MKV import MKVExtractor
from PySubtrans.MKV.Config import MKVConfig, TranslationMode
from PySubtrans.TranslationEvents import TranslationEvents
from scripts import exsubs, transubs

# Every test runs with exactly this environment plus its own overrides, so a developer's
# shell (or .env, loaded by PySubtrans.Options at import) cannot change the outcome.
BASE_ENV: dict[str, str] = {
    "HOME": os.environ.get("HOME", tempfile.gettempdir()),
    "PATH": os.environ.get("PATH", ""),
    # Stops _detect_gcloud_project from shelling out to gcloud
    "VERTEX_PROJECT": "test-project",
}

NO_VERTEX: dict[str, str] = {"GEMINI_USE_VERTEX": "0"}
SMALL_BATCHES: dict[str, str] = {"LARGE_CONTEXT_MODE": "false"}
# The flash-tuned batch sizes apply only to flash models; the default model is not one
FLASH_MODEL: dict[str, str] = {"GEMINI_MODEL": "gemini-3.8-flash"}


class _SettingsCaptured(Exception):
    """Raised by the init_options stub to stop a run once the settings are known."""


def _capture_init_options(captured: dict[str, Any]):
    def fake_init_options(**settings: Any):
        captured.update(settings)
        raise _SettingsCaptured()

    return fake_init_options


def CaptureExsubsSettings(
    mode: TranslationMode, env: dict[str, str] | None = None, **kwargs: Any
) -> dict[str, Any]:
    """Run exsubs.translate_subtitles up to init_options and return the settings it gets."""
    captured: dict[str, Any] = {}
    with (
        patch.dict(os.environ, {**BASE_ENV, **(env or {})}, clear=True),
        patch.object(exsubs, "init_options", side_effect=_capture_init_options(captured)),
    ):
        try:
            exsubs.translate_subtitles(
                Path("episode.srt"),
                Path("episode.fi.srt"),
                MKVConfig(),
                mode,
                show_progress=False,
                show_metrics=False,
                **kwargs,
            )
        except _SettingsCaptured:
            return captured
    raise AssertionError("init_options was not called")


def CaptureTransubsSettings(
    provider_flag: str, env: dict[str, str] | None = None, **kwargs: Any
) -> dict[str, Any]:
    """Run transubs.translate_srt_file up to init_options and return the settings it gets."""
    captured: dict[str, Any] = {}
    with (
        patch.dict(os.environ, {**BASE_ENV, **(env or {})}, clear=True),
        patch.object(transubs, "init_options", side_effect=_capture_init_options(captured)),
        patch.object(transubs, "preprocess_timecodes"),
        patch.object(transubs, "filter_subtitles"),
        patch.object(transubs, "postprocess_timecodes"),
    ):
        try:
            transubs.translate_srt_file(
                Path("episode.srt"),
                None,
                provider_flag,
                show_progress=False,
                show_metrics=False,
                **kwargs,
            )
        except _SettingsCaptured:
            return captured
    raise AssertionError("init_options was not called")


def _chdir(directory: Path) -> contextlib.chdir[Path]:
    return contextlib.chdir(directory)


def _batch_sizes(settings: dict[str, Any]) -> tuple[int, int]:
    return settings["max_batch_size"], settings["min_batch_size"]


class TestExsubsBatchSizePrecedence(LoggedTestCase):
    """Model/mode defaults < env vars < parallel default < explicit CLI args."""

    def test_cli_args_win_in_large_context_mode(self):
        settings = CaptureExsubsSettings(
            TranslationMode.GEMINI,
            NO_VERTEX,
            parallel_batches=True,
            max_batch_size_arg=40,
            min_batch_size_arg=5,
        )
        self.assertLoggedEqual("max/min batch size", (40, 5), _batch_sizes(settings))

    def test_cli_args_win_over_model_defaults(self):
        settings = CaptureExsubsSettings(
            TranslationMode.GEMINI,
            {**NO_VERTEX, **SMALL_BATCHES},
            max_batch_size_arg=40,
            min_batch_size_arg=5,
        )
        self.assertLoggedEqual("max/min batch size", (40, 5), _batch_sizes(settings))

    def test_cli_args_win_over_env(self):
        settings = CaptureExsubsSettings(
            TranslationMode.GEMINI,
            {**NO_VERTEX, "MAX_BATCH_SIZE": "300", "MIN_BATCH_SIZE": "20"},
            parallel_batches=True,
            max_batch_size_arg=40,
            min_batch_size_arg=5,
        )
        self.assertLoggedEqual("max/min batch size", (40, 5), _batch_sizes(settings))

    def test_parallel_default_in_large_context_mode(self):
        settings = CaptureExsubsSettings(TranslationMode.GEMINI, parallel_batches=True)
        self.assertLoggedEqual("max/min batch size", (150, 1), _batch_sizes(settings))
        self.assertLoggedTrue("parallel_batches", settings["parallel_batches"])

    def test_sequential_large_context_default(self):
        settings = CaptureExsubsSettings(TranslationMode.GEMINI, NO_VERTEX)
        self.assertLoggedEqual("max/min batch size", (600, 1), _batch_sizes(settings))
        self.assertLoggedEqual("scene_threshold", 300.0, settings["scene_threshold"])

    def test_parallel_default_beats_model_default(self):
        settings = CaptureExsubsSettings(
            TranslationMode.GEMINI,
            {**NO_VERTEX, **SMALL_BATCHES, **FLASH_MODEL},
            parallel_batches=True,
        )
        # flash model: min 100 from the tuned defaults, max from the parallel default
        self.assertLoggedEqual("max/min batch size", (150, 100), _batch_sizes(settings))

    def test_sequential_model_default(self):
        settings = CaptureExsubsSettings(
            TranslationMode.GEMINI, {**NO_VERTEX, **SMALL_BATCHES, **FLASH_MODEL}
        )
        self.assertLoggedEqual("max/min batch size", (220, 100), _batch_sizes(settings))

    def test_env_beats_parallel_default(self):
        settings = CaptureExsubsSettings(
            TranslationMode.GEMINI, {"MAX_BATCH_SIZE": "300"}, parallel_batches=True
        )
        self.assertLoggedEqual("max batch size", 300, settings["max_batch_size"])

    def test_env_min_batch_size_beats_mode_default(self):
        settings = CaptureExsubsSettings(TranslationMode.GEMINI, {"MIN_BATCH_SIZE": "20"})
        self.assertLoggedEqual("min batch size", 20, settings["min_batch_size"])

    def test_explicit_max_below_default_min_clamps_min(self):
        # SubtitleBatcher rejects min > max, so a small --max-batch-size lowers the default min
        settings = CaptureExsubsSettings(
            TranslationMode.GEMINI,
            {**NO_VERTEX, **SMALL_BATCHES},
            max_batch_size_arg=40,
        )
        self.assertLoggedEqual("max/min batch size", (40, 40), _batch_sizes(settings))

    def test_openai_parallel_default(self):
        parallel = CaptureExsubsSettings(TranslationMode.CHATGPT, parallel_batches=True)
        sequential = CaptureExsubsSettings(TranslationMode.CHATGPT)
        explicit = CaptureExsubsSettings(TranslationMode.CHATGPT, max_batch_size_arg=70)
        self.assertLoggedEqual("parallel max", 150, parallel["max_batch_size"])
        self.assertLoggedEqual("sequential max", 100, sequential["max_batch_size"])
        self.assertLoggedEqual("explicit max", 70, explicit["max_batch_size"])


class TestFinnishPipelineSettings(LoggedTestCase):
    """The settings contract from CLAUDE.md, as passed to init_options by both scripts."""

    def _assert_contract(self, settings: dict[str, Any]) -> None:
        self.assertLoggedTrue("postprocess_translation", settings["postprocess_translation"])
        self.assertLoggedEqual(
            "merge_continuation_duration", 1.5, settings["merge_continuation_duration"]
        )
        self.assertLoggedEqual("merge_continuation_gap", 0.3, settings["merge_continuation_gap"])
        self.assertLoggedEqual("max_translation_cps", 25.0, settings["max_translation_cps"])
        self.assertLoggedTrue("include_line_timings", settings["include_line_timings"])
        self.assertLoggedEqual("target_cps", 15.0, settings["target_cps"])
        self.assertLoggedEqual("max_line_duration", 0.0, settings["max_line_duration"])
        self.assertLoggedIn("instruction_file", "instruction_file", settings)

    def test_exsubs_contract(self):
        self._assert_contract(CaptureExsubsSettings(TranslationMode.GEMINI))

    def test_transubs_contract(self):
        self._assert_contract(CaptureTransubsSettings("gemini"))

    def test_transubs_batch_defaults(self):
        vertex = CaptureTransubsSettings("gemini")
        api_key = CaptureTransubsSettings("gemini", NO_VERTEX)
        self.assertLoggedTrue("vertex runs parallel", vertex["parallel_batches"])
        self.assertLoggedEqual("vertex max batch", 150, vertex["max_batch_size"])
        self.assertLoggedFalse("api key runs sequential", api_key["parallel_batches"])
        self.assertLoggedEqual("api key max batch", 600, api_key["max_batch_size"])

    def test_both_scripts_use_the_same_gemini_batch_defaults(self):
        small = {**NO_VERTEX, **SMALL_BATCHES}
        for label, env, expected in (
            ("large context", NO_VERTEX, (300.0, 1, 600, 6)),
            ("flash", {**small, **FLASH_MODEL}, (300.0, 100, 220, 6)),
            ("standard", {**small, "GEMINI_MODEL": "gemini-pro"}, (240.0, 80, 180, 6)),
        ):
            for script, settings in (
                ("exsubs", CaptureExsubsSettings(TranslationMode.GEMINI, env)),
                ("transubs", CaptureTransubsSettings("gemini", env)),
            ):
                actual = (
                    settings["scene_threshold"],
                    settings["min_batch_size"],
                    settings["max_batch_size"],
                    settings["max_context_summaries"],
                )
                self.assertLoggedEqual(f"{script} {label}", expected, actual)


class TestClaudeParallelDefaults(LoggedTestCase):
    """Claude runs parallel batches by default (F8.1), with its own measured sizes."""

    def _assert_parallel(self, label: str, settings: dict[str, Any]) -> None:
        self.assertLoggedTrue(f"{label} parallel", settings["parallel_batches"])
        self.assertLoggedEqual(f"{label} batch sizes", (80, 30), _batch_sizes(settings))
        self.assertLoggedEqual(f"{label} scenes", 120.0, settings["scene_threshold"])
        self.assertLoggedEqual(f"{label} workers", 4, settings["max_parallel_workers"])
        self.assertLoggedEqual(f"{label} history", 1500, settings["max_context_history_tokens"])
        self.assertLoggedTrue(f"{label} warm-up", settings["parallel_warmup"])

    def _assert_sequential(self, label: str, settings: dict[str, Any]) -> None:
        self.assertLoggedFalse(f"{label} sequential", settings["parallel_batches"])
        self.assertLoggedEqual(f"{label} batch sizes", (50, 10), _batch_sizes(settings))
        self.assertLoggedEqual(f"{label} scenes", 60.0, settings["scene_threshold"])
        self.assertLoggedNotIn(f"{label} warm-up", "parallel_warmup", settings)
        self.assertLoggedNotIn(f"{label} history", "max_context_history_tokens", settings)

    def test_transubs_claude_is_parallel(self):
        self._assert_parallel("transubs", CaptureTransubsSettings("claude"))

    def test_transubs_claude_sequential_keeps_the_old_sizes(self):
        self._assert_sequential(
            "transubs", CaptureTransubsSettings("claude", {"PARALLEL_BATCHES": "0"})
        )

    def test_transubs_env_overrides_win(self):
        settings = CaptureTransubsSettings(
            "claude",
            {
                "SCENE_THRESHOLD": "200",
                "MIN_BATCH_SIZE": "5",
                "MAX_BATCH_SIZE": "40",
                "MAX_PARALLEL_WORKERS": "2",
                "MAX_CONTEXT_HISTORY_TOKENS": "500",
                "PARALLEL_WARMUP": "0",
            },
        )
        self.assertLoggedEqual("batch sizes", (40, 5), _batch_sizes(settings))
        self.assertLoggedEqual("scenes", 200.0, settings["scene_threshold"])
        self.assertLoggedEqual("workers", 2, settings["max_parallel_workers"])
        self.assertLoggedEqual("history", 500, settings["max_context_history_tokens"])
        self.assertLoggedFalse("warm-up off", settings["parallel_warmup"])

    def test_transubs_max_batch_size_alone_lowers_the_minimum(self):
        """The mode's minimum must not exceed an explicit MAX_BATCH_SIZE."""
        for flag, env in (
            ("claude", {"MAX_BATCH_SIZE": "20"}),
            ("gpt", {"MAX_BATCH_SIZE": "20"}),
            ("gemini", {"MAX_BATCH_SIZE": "20", **SMALL_BATCHES}),
        ):
            settings = CaptureTransubsSettings(flag, env)
            self.assertLoggedEqual(f"{flag} sizes", (20, 20), _batch_sizes(settings))
        explicit = CaptureTransubsSettings(
            "claude", {"MAX_BATCH_SIZE": "20", "MIN_BATCH_SIZE": "25"}
        )
        self.assertLoggedEqual("explicit minimum kept", (20, 25), _batch_sizes(explicit))

    def test_exsubs_claude_parallel_and_sequential(self):
        self._assert_parallel(
            "exsubs",
            CaptureExsubsSettings(
                TranslationMode.CLAUDE, parallel_batches=True, parallel_workers=4
            ),
        )
        self._assert_sequential("exsubs", CaptureExsubsSettings(TranslationMode.CLAUDE))

    def test_exsubs_explicit_sizes_win(self):
        settings = CaptureExsubsSettings(
            TranslationMode.CLAUDE,
            {"MAX_BATCH_SIZE": "60"},
            parallel_batches=True,
            max_batch_size_arg=40,
            min_batch_size_arg=5,
        )
        self.assertLoggedEqual("args win", (40, 5), _batch_sizes(settings))
        from_env = CaptureExsubsSettings(
            TranslationMode.CLAUDE, {"MAX_BATCH_SIZE": "60"}, parallel_batches=True
        )
        self.assertLoggedEqual("env wins", (60, 30), _batch_sizes(from_env))

    def test_other_providers_are_unchanged(self):
        gemini = CaptureTransubsSettings("gemini")
        self.assertLoggedEqual("gemini workers", 8, gemini["max_parallel_workers"])
        self.assertLoggedEqual("gemini max batch", 150, gemini["max_batch_size"])
        self.assertLoggedNotIn("gemini warm-up", "parallel_warmup", gemini)
        self.assertLoggedNotIn("gemini history", "max_context_history_tokens", gemini)
        openai = CaptureTransubsSettings("gpt")
        self.assertLoggedFalse("openai sequential", openai["parallel_batches"])
        self.assertLoggedEqual("openai sizes", (100, 30), _batch_sizes(openai))
        exsubs_gemini = CaptureExsubsSettings(TranslationMode.GEMINI, parallel_batches=True)
        self.assertLoggedNotIn("exsubs gemini warm-up", "parallel_warmup", exsubs_gemini)


class TestTransubsModeSettings(LoggedTestCase):
    """Where transubs differs from exsubs, and the rate limit of each provider."""

    def test_parallel_runs_outside_large_context_keep_the_mode_sizes(self):
        """exsubs sends 150-line batches here; transubs has always kept the larger ones."""
        parallel = {"PARALLEL_BATCHES": "1", **SMALL_BATCHES}
        for label, flag, env, expected in (
            ("gemini", "gemini", {**parallel, "GEMINI_MODEL": "gemini-pro"}, (180, 80)),
            ("gemini flash", "gemini", {**parallel, **FLASH_MODEL}, (220, 100)),
            ("openai", "gpt", parallel, (100, 30)),
        ):
            settings = CaptureTransubsSettings(flag, env)
            self.assertLoggedTrue(f"{label} parallel", settings["parallel_batches"])
            self.assertLoggedEqual(f"{label} sizes", expected, _batch_sizes(settings))

    def test_context_summaries(self):
        for label, flag, env, expected in (
            ("openai", "gpt", {}, 6),
            ("claude", "claude", {}, 10),
            ("claude env", "claude", {"MAX_CONTEXT_SUMMARIES": "3"}, 3),
        ):
            settings = CaptureTransubsSettings(flag, env)
            self.assertLoggedEqual(label, expected, settings["max_context_summaries"])

    def test_rate_limits(self):
        for label, flag, env, expected in (
            ("vertex", "gemini", {}, None),
            ("gemini api key", "gemini", {**NO_VERTEX, "GEMINI_MODEL": "gemini-pro"}, 150.0),
            ("gemini flash api key", "gemini", {**NO_VERTEX, **FLASH_MODEL}, 1000.0),
            ("openai", "gpt", {}, 5000.0),
            ("openai env", "gpt", {"OPENAI_RATE_LIMIT": "12"}, 12.0),
            ("openai malformed", "gpt", {"OPENAI_RATE_LIMIT": "fast"}, None),
            ("claude", "claude", {}, 600.0),
            ("claude env", "claude", {"CLAUDE_RATE_LIMIT": "7"}, 7.0),
            ("claude malformed", "claude", {"CLAUDE_RATE_LIMIT": "fast"}, None),
        ):
            settings = CaptureTransubsSettings(flag, env)
            self.assertLoggedEqual(label, expected, settings.get("rate_limit"))

    def test_gemini_api_key_run_exports_its_rate_limit(self):
        """Provider_Gemini paces by GEMINI_RATE_LIMIT; an explicit value must win."""
        for label, env, expected in (
            ("default", {}, "150"),
            ("explicit", {"GEMINI_RATE_LIMIT": "9"}, "9"),
        ):
            exported: list[str | None] = []

            def fake_init_options(exported: list[str | None] = exported, **_settings: Any) -> None:
                exported.append(os.environ.get("GEMINI_RATE_LIMIT"))
                raise _SettingsCaptured()

            with (
                patch.dict(
                    os.environ,
                    {**BASE_ENV, **NO_VERTEX, "GEMINI_MODEL": "gemini-pro", **env},
                    clear=True,
                ),
                patch.object(transubs, "init_options", side_effect=fake_init_options),
                patch.object(transubs, "preprocess_timecodes"),
                patch.object(transubs, "filter_subtitles"),
                patch.object(transubs, "postprocess_timecodes"),
                self.assertRaises(_SettingsCaptured),
            ):
                transubs.translate_srt_file(Path("episode.srt"), None, "gemini")
            self.assertLoggedEqual(label, [expected], exported)

    def test_proofread_uses_its_own_instructions(self):
        settings = CaptureTransubsSettings("gemini", proofread=True)
        self.assertLoggedEqual(
            "instruction file",
            "instructions (proofread).txt",
            Path(settings["instruction_file"]).name,
        )


class TestTransubsTitleAndDescription(LoggedTestCase):
    """--title and --description reach the project settings of a single-file run."""

    def test_flags_land_as_movie_name_and_description(self):
        settings = CaptureTransubsSettings(
            "claude",
            title="Blue Lights S04E05",
            description="Poliisidraamaa Belfastista.",
        )
        self.assertLoggedEqual("title", "Blue Lights S04E05", settings.get("movie_name"))
        self.assertLoggedEqual(
            "description", "Poliisidraamaa Belfastista.", settings.get("description")
        )

    def test_without_flags_the_settings_are_unchanged(self):
        for provider in ("claude", "gemini"):
            plain = CaptureTransubsSettings(provider)
            empty = CaptureTransubsSettings(provider, title=None, description="")
            self.assertLoggedNotIn("no movie_name", "movie_name", plain)
            self.assertLoggedNotIn("no description", "description", plain)
            self.assertLoggedEqual("same settings", plain, empty)

    def _main(self, *argv: str) -> int:
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch("sys.argv", ["transubs", *argv]),
            patch.object(transubs, "load_dotenv"),
        ):
            return transubs.main()

    def test_title_without_a_file_is_a_usage_error(self):
        with self.assertRaises(SystemExit) as raised:
            self._main("--title=Blue Lights")
        self.assertLoggedEqual("exit code", 2, raised.exception.code)

    def test_a_title_that_starts_with_a_dash_is_a_value(self):
        with (
            patch.object(transubs, "translate_srt_file", return_value=True) as run,
            patch.object(transubs.shutil, "which", return_value="/usr/bin/fix-finnish-subs"),
            tempfile.TemporaryDirectory() as directory,
        ):
            source = Path(directory) / "episode.srt"
            source.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi.\n", encoding="utf-8")
            code = self._main("--title=-30- S01E01", "--description=-alku-", str(source))
        self.assertLoggedEqual("exit code", 0, code)
        self.assertLoggedEqual("title", "-30- S01E01", run.call_args.kwargs["title"])
        self.assertLoggedEqual("description", "-alku-", run.call_args.kwargs["description"])

    def test_help_lists_both_flags(self):
        with patch("sys.stdout") as stdout, self.assertRaises(SystemExit):
            self._main("--help")
        printed = "".join(call.args[0] for call in stdout.write.call_args_list)
        self.assertLoggedIn("title flag", "--title", printed)
        self.assertLoggedIn("description flag", "--description", printed)


class TestPromptLine(LoggedTestCase):
    """The prompt line names the title and the language instead of "[movie]" and "[language]"."""

    def _options(self, instruction_file: str, **settings: Any):
        from PySubtrans import init_options

        with patch.dict(os.environ, BASE_ENV, clear=True):
            return init_options(instruction_file=instruction_file, **settings)

    def test_finnish_prompt_line_substitutes_title_and_language(self):
        with_title = self._options(
            "instructions/instructions_fi.txt",
            target_language="Finnish",
            movie_name="Blue Lights S04E05",
        )
        without = self._options("instructions/instructions_fi.txt", target_language="Finnish")
        self.assertLoggedEqual(
            "with title",
            "Translate the following English subtitles for Blue Lights S04E05 into "
            "high-quality, readable Finnish.",
            with_title.BuildUserPrompt(),
        )
        self.assertLoggedEqual(
            "without title",
            "Translate the following English subtitles into high-quality, readable Finnish.",
            without.BuildUserPrompt(),
        )

    def test_the_cached_system_prompt_does_not_vary_per_episode(self):
        plain = self._options("instructions/instructions_fi.txt", target_language="Finnish")
        episode = self._options(
            "instructions/instructions_fi.txt",
            target_language="Finnish",
            movie_name="Blue Lights S04E05",
            description="Kolme putkipommia.",
        )
        self.assertLoggedEqual(
            "instructions", plain.get("instructions"), episode.get("instructions")
        )

    def test_greek_prompt_line_has_no_raw_placeholders(self):
        prompt = self._options(
            "instructions/instructions_el.txt", target_language="Greek"
        ).BuildUserPrompt()
        self.assertLoggedNotIn("no [movie]", "[movie]", prompt)
        self.assertLoggedNotIn("no [language]", "[language]", prompt)


class TestOutputPaths(LoggedTestCase):
    def test_build_translated_output_path_replaces_language_suffix(self):
        for module in (exsubs, transubs):
            result = module._build_translated_output_path(Path("/m/Show.S01E02.en.srt"), "FI")
            self.assertLoggedEqual(
                f"{module.__name__} output path", Path("/m/Show.S01E02.fi.srt"), result
            )

    def test_normalise_renames_translated_suffix(self):
        for module in (exsubs, transubs):
            with tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / "Show.srt"
                desired = Path(directory) / "Show.fi.srt"
                (Path(directory) / "Show.translated.srt").write_text("x", encoding="utf-8")
                result = module._normalise_translated_output(source, desired, "Finnish", "fi")
                self.assertLoggedEqual(f"{module.__name__} result", desired, result)
                self.assertLoggedTrue("desired exists", desired.exists())


class FakeProject:
    """Stands in for SubtitleProject: TranslateSubtitles writes the output file like a save."""

    def __init__(
        self,
        all_translated: bool = True,
        untranslated: int = 0,
        error: Exception | None = None,
        writes_output: bool = True,
    ):
        self.error = error
        self.writes_output = writes_output
        batch = SimpleNamespace(untranslated=[None] * untranslated)
        self.subtitles = SimpleNamespace(
            originals=["line"],
            scenes=[SimpleNamespace(batches=[batch])],
            linecount=10,
            all_translated=all_translated,
            outputpath=None,
        )

    def InitialiseProject(self, _source: str, output: str) -> None:
        self.subtitles.outputpath = output

    def UpdateProjectSettings(self, _options: Any) -> None:
        pass

    def TranslateSubtitles(self, _translator: Any) -> None:
        if self.writes_output:
            Path(self.subtitles.outputpath).write_text("1\n00:00:01,000 --> 00:00:02,000\nHei\n")
        if self.error:
            raise self.error


def _fake_translator(aborted: bool = False) -> SimpleNamespace:
    return SimpleNamespace(aborted=aborted, errors=[], events=TranslationEvents())


def _pipeline_patches(module: Any, project: FakeProject, translator: SimpleNamespace):
    options = MagicMock()
    options.get_str.return_value = "Translate to Finnish"
    options.get.return_value = None
    return (
        patch.dict(os.environ, BASE_ENV, clear=True),
        patch.object(module, "init_options", return_value=options),
        patch.object(module, "SubtitleProject", return_value=project),
        patch.object(module, "preprocess_subtitles"),
        patch.object(module, "batch_subtitles"),
        patch.object(module, "init_translator", return_value=translator),
    )


class TestPartialTranslations(LoggedTestCase):
    """A partial result must never stay at the final path, where later runs skip it."""

    def _run_exsubs(self, project: FakeProject, translator: SimpleNamespace) -> Path:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out_file = directory / "Show.S01E01.fi.srt"
        p1, p2, p3, p4, p5, p6 = _pipeline_patches(exsubs, project, translator)
        with p1, p2, p3, p4, p5, p6:
            exsubs.translate_subtitles(
                directory / "Show.S01E01.srt",
                out_file,
                MKVConfig(),
                TranslationMode.GEMINI,
                show_progress=False,
                show_metrics=False,
            )
        return out_file

    def _run_transubs(
        self, project: FakeProject, translator: SimpleNamespace, **kwargs: Any
    ) -> bool:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.transubs_out = directory / "Show.S01E01.fi.srt"
        p1, p2, p3, p4, p5, p6 = _pipeline_patches(transubs, project, translator)
        with (
            p1,
            p2,
            p3,
            p4,
            p5,
            p6,
            patch.object(transubs, "preprocess_timecodes"),
            patch.object(transubs, "filter_subtitles"),
            patch.object(transubs, "postprocess_timecodes"),
        ):
            return transubs.translate_srt_file(
                directory / "Show.S01E01.srt",
                None,
                "gemini",
                show_progress=False,
                show_metrics=False,
                **kwargs,
            )

    def _assert_set_aside(self, out_file: Path) -> None:
        partial = out_file.with_name(out_file.name + ".partial")
        self.assertLoggedFalse("final path is free", out_file.exists())
        self.assertLoggedTrue("partial result kept aside", partial.exists())

    def test_exsubs_untranslated_lines_raise_and_set_output_aside(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out_file = directory / "Show.S01E01.fi.srt"
        project = FakeProject(all_translated=False, untranslated=3)
        p1, p2, p3, p4, p5, p6 = _pipeline_patches(exsubs, project, _fake_translator())
        with (
            p1,
            p2,
            p3,
            p4,
            p5,
            p6,
            self.assertRaises(exsubs.IncompleteTranslationError) as ctx,
        ):
            exsubs.translate_subtitles(
                directory / "Show.S01E01.srt",
                out_file,
                MKVConfig(),
                TranslationMode.GEMINI,
                show_progress=False,
                show_metrics=False,
            )
        self.assertLoggedIn("message counts lines", "3 of 10", str(ctx.exception))
        self._assert_set_aside(out_file)

    def test_exsubs_failed_translation_sets_saved_partial_aside(self):
        project = FakeProject(error=RuntimeError("provider down"))
        with self.assertRaises(RuntimeError):
            self._run_exsubs(project, _fake_translator())
        self._assert_set_aside(Path(project.subtitles.outputpath))

    def test_exsubs_aborted_translation_is_incomplete(self):
        project = FakeProject()
        with self.assertRaises(exsubs.IncompleteTranslationError):
            self._run_exsubs(project, _fake_translator(aborted=True))
        self._assert_set_aside(Path(project.subtitles.outputpath))

    def test_exsubs_complete_translation_stays(self):
        out_file = self._run_exsubs(FakeProject(), _fake_translator())
        self.assertLoggedTrue("output at final path", out_file.exists())

    def test_transubs_partial_skips_fixer(self):
        project = FakeProject(all_translated=False, untranslated=2)
        with (
            patch.object(transubs, "_fix_finnish_subtitles") as fixer,
            self.assertRaises(transubs.IncompleteTranslationError),
        ):
            self._run_transubs(project, _fake_translator())
        self.assertLoggedEqual("fixer calls", 0, fixer.call_count)
        self._assert_set_aside(self.transubs_out)

    def test_transubs_failure_keeps_earlier_finished_output(self):
        """A re-run that fails before saving must not move an earlier, finished translation."""
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        out_file = directory / "Show.S01E01.fi.srt"
        out_file.write_text("1\n00:00:01,000 --> 00:00:02,000\nValmis\n")
        project = FakeProject(error=RuntimeError("401 unauthorized"), writes_output=False)
        p1, p2, p3, p4, p5, p6 = _pipeline_patches(transubs, project, _fake_translator())
        with (
            p1,
            p2,
            p3,
            p4,
            p5,
            p6,
            patch.object(transubs, "preprocess_timecodes"),
            patch.object(transubs, "filter_subtitles"),
            patch.object(transubs, "postprocess_timecodes"),
            self.assertRaises(RuntimeError),
        ):
            transubs.translate_srt_file(
                directory / "Show.S01E01.srt",
                None,
                "gemini",
                show_progress=False,
                show_metrics=False,
            )
        self.assertLoggedTrue("finished output stays", out_file.exists())
        self.assertLoggedFalse(
            "nothing set aside", out_file.with_name(out_file.name + ".partial").exists()
        )

    def test_transubs_complete_runs_fixer_once_and_reports_it(self):
        with patch.object(transubs, "_fix_finnish_subtitles", return_value=False) as fixer:
            result = self._run_transubs(FakeProject(), _fake_translator())
        self.assertLoggedEqual("fixer calls", 1, fixer.call_count)
        self.assertLoggedFalse("fixer failure is reported", result)
        self.assertLoggedTrue("output at final path", self.transubs_out.exists())

    def test_transubs_proofread_has_its_own_output_and_skips_the_fixer(self):
        with patch.object(transubs, "_fix_finnish_subtitles") as fixer:
            result = self._run_transubs(FakeProject(), _fake_translator(), proofread=True)
        self.assertLoggedTrue("run succeeds", result)
        self.assertLoggedEqual("fixer calls", 0, fixer.call_count)
        self.assertLoggedFalse("translation path untouched", self.transubs_out.exists())
        proofread = self.transubs_out.with_name("Show.S01E01.proofread.srt")
        self.assertLoggedTrue("proofread output written", proofread.exists())

    def test_exsubs_process_video_file_skips_fixer_on_partial(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        video = directory / "Show.S01E01.mkv"
        video.write_bytes(b"")
        video.with_suffix(".srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(exsubs, "preprocess_timecodes"),
            patch.object(exsubs, "filter_subtitles"),
            patch.object(exsubs, "postprocess_timecodes"),
            patch.object(
                exsubs,
                "translate_subtitles",
                side_effect=exsubs.IncompleteTranslationError("incomplete"),
            ),
            patch.object(exsubs, "_fix_finnish_subtitles") as fixer,
            self.assertRaises(exsubs.IncompleteTranslationError),
        ):
            exsubs.process_video_file(video, MKVConfig(), TranslationMode.GEMINI, False, False)
        self.assertLoggedEqual("fixer calls", 0, fixer.call_count)
        self.assertLoggedTrue("extracted source kept", video.with_suffix(".srt").exists())


class TestExsubsExitCodes(LoggedTestCase):
    def _make_videos(self, *names: str) -> Path:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in names:
            (directory / name).write_bytes(b"")
        self.enterContext(_chdir(directory))
        return directory

    def _process_directory(self, results: list[Any]) -> tuple[int, MagicMock]:
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(exsubs, "process_video_file", side_effect=results) as process,
        ):
            code = exsubs.process_directory(
                MKVConfig(), TranslationMode.GEMINI, False, False, show_metrics=False
            )
        return code, process

    def test_directory_failure_returns_non_zero(self):
        directory = self._make_videos("Show.S01E01.mkv", "Show.S01E02.mkv")
        # An empty translation is a failed earlier run, so it is retried, not skipped
        (directory / "Show.S01E01.fi.srt").write_text("")
        code, process = self._process_directory([True, False])
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedEqual("files processed", 2, process.call_count)
        self.assertLoggedFalse(
            "show_metrics passed by keyword", process.call_args.kwargs["show_metrics"]
        )

    def test_directory_exception_returns_non_zero(self):
        self._make_videos("Show.S01E01.mkv")
        code, _process = self._process_directory([exsubs.IncompleteTranslationError("x")])
        self.assertLoggedEqual("exit code", 1, code)

    def test_directory_success_returns_zero_and_skips_done(self):
        directory = self._make_videos("Show.S01E01.mkv", "Show.S01E02.mkv")
        (directory / "Show.S01E01.fi.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHei\n")
        code, process = self._process_directory([True])
        self.assertLoggedEqual("exit code", 0, code)
        self.assertLoggedEqual("files processed", 1, process.call_count)

    def _run_main(self, argv: list[str], **patches: Any) -> int:
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(exsubs.sys, "argv", ["exsubs", *argv]),
            patch.object(exsubs, "load_dotenv"),
            patch.object(exsubs, "verify_dependencies"),
            patch.object(exsubs, "verify_api_key"),
            patch.object(exsubs, "FileLock"),
            patch.multiple(exsubs, **patches),
        ):
            return exsubs.main()

    def test_main_single_file_failure_returns_non_zero(self):
        self.assertLoggedEqual(
            "failed file",
            1,
            self._run_main(["x.mkv"], process_video_file=MagicMock(return_value=False)),
        )
        self.assertLoggedEqual(
            "done file",
            0,
            self._run_main(["x.mkv"], process_video_file=MagicMock(return_value=True)),
        )
        incomplete = MagicMock(side_effect=exsubs.IncompleteTranslationError("x"))
        self.assertLoggedEqual(
            "incomplete file",
            1,
            self._run_main(["x.mkv"], process_video_file=incomplete),
        )

    def test_main_directory_failure_returns_non_zero(self):
        process_directory = MagicMock(return_value=1)
        code = self._run_main(["--no-metrics"], process_directory=process_directory)
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedFalse(
            "--no-metrics reaches directory mode",
            process_directory.call_args.kwargs["show_metrics"],
        )

    def test_main_runs_claude_in_parallel_with_four_workers(self):
        process = MagicMock(return_value=True)
        self._run_main(["--claude", "x.mkv"], process_video_file=process)
        kwargs = process.call_args.kwargs
        self.assertLoggedTrue("claude default is parallel", kwargs["parallel_batches"])
        self.assertLoggedEqual("claude workers", 4, kwargs["parallel_workers"])

        process = MagicMock(return_value=True)
        self._run_main(["--claude", "--no-parallel", "x.mkv"], process_video_file=process)
        self.assertLoggedFalse("--no-parallel wins", process.call_args.kwargs["parallel_batches"])

        process = MagicMock(return_value=True)
        self._run_main(["x.mkv"], process_video_file=process)
        self.assertLoggedEqual("gemini workers", 8, process.call_args.kwargs["parallel_workers"])

    def test_main_leaves_parallel_batch_size_to_translate_subtitles(self):
        process = MagicMock(return_value=True)
        self._run_main(["x.mkv"], process_video_file=process)
        kwargs = process.call_args.kwargs
        self.assertLoggedTrue("vertex default is parallel", kwargs["parallel_batches"])
        self.assertLoggedIsNone("no implicit max batch size", kwargs["max_batch_size"])

    def test_verify_dependencies_requires_fixer_for_finnish(self):
        def which(command: str) -> str | None:
            return None if command == "fix-finnish-subs" else f"/usr/bin/{command}"

        with patch.object(exsubs.shutil, "which", side_effect=which):
            with self.assertRaises(SystemExit):
                exsubs.verify_dependencies("fi")
            exsubs.verify_dependencies("de")


class TestTransubsExitCodes(LoggedTestCase):
    def _run_main(
        self,
        argv: list[str],
        which: str | None = "/usr/bin/fix-finnish-subs",
        **patches: Any,
    ) -> int:
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(transubs.sys, "argv", ["transubs", *argv]),
            patch.object(transubs, "load_dotenv"),
            patch.object(transubs.shutil, "which", return_value=which),
            patch.multiple(transubs, **patches),
        ):
            return transubs.main()

    def test_missing_fixer_fails_before_translation(self):
        translate = MagicMock(return_value=True)
        code = self._run_main(["episode.srt"], which=None, translate_srt_file=translate)
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedEqual("translations started", 0, translate.call_count)

    def test_directory_mode_records_usage_and_progress_flag(self):
        process_directory = MagicMock(return_value=0)
        persist = MagicMock()
        self._run_main(
            ["--usage-json", "usage.json", "--no-progress"],
            process_directory=process_directory,
            _persist_usage=persist,
        )
        self.assertLoggedEqual("usage recorded", 1, persist.call_count)
        self.assertLoggedFalse(
            "--no-progress reaches directory mode",
            process_directory.call_args.kwargs["show_progress"],
        )

    def test_single_file_fixer_failure_returns_non_zero(self):
        with tempfile.NamedTemporaryFile(suffix=".srt") as source:
            translate = MagicMock(return_value=False)
            code = self._run_main([source.name, "--no-progress"], translate_srt_file=translate)
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedFalse(
            "--no-progress reaches the file",
            translate.call_args.kwargs["show_progress"],
        )

    def test_directory_skips_done_and_partial_files(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("Show.S01E01.srt", "Show.S01E02.srt", "Show.S01E03.srt"):
            (directory / name).write_text("x")
        (directory / "Show.S01E01.fi.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHei\n")
        (directory / "Show.S01E02.fi.srt").write_text("")
        (directory / "Show.S01E03.fi.srt.partial").write_text("x")
        (directory / "Show.S01E03.fi.srt.resume.json").write_text("{}")
        self.enterContext(_chdir(directory))
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(transubs, "translate_srt_file", side_effect=[True, False]) as translate,
        ):
            code = transubs.process_directory(None, "gemini", show_progress=False)
        translated = [call.args[0].name for call in translate.call_args_list]
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedSequenceEqual(
            "files translated", ["Show.S01E02.srt", "Show.S01E03.srt"], translated
        )


class TestFinnishFixerInvocation(LoggedTestCase):
    """fix-finnish-subs runs exactly once, and its failure is reported, never retried."""

    def _run(self, module: Any, result: Any) -> tuple[bool, MagicMock]:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        translated = directory / "Show.fi.srt"
        translated.write_text("x")
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(module.subprocess, "run", side_effect=[result]) as run,
        ):
            ok = module._fix_finnish_subtitles(translated)
        self.translated = translated
        return ok, run

    def test_argv_and_single_run(self):
        for module in (exsubs, transubs):
            ok, run = self._run(module, subprocess.CompletedProcess([], 0))
            report = self.translated.with_name("Show.fi_unfixed.txt")
            self.assertLoggedTrue(f"{module.__name__} success", ok)
            self.assertLoggedEqual("runs", 1, run.call_count)
            self.assertLoggedSequenceEqual(
                "argv",
                [
                    "fix-finnish-subs",
                    str(self.translated),
                    "--report",
                    str(report),
                    "--width-limit",
                    "42",
                    "--max-cps",
                    "17.0",
                    "--cps-target",
                    "15.0",
                    "--no-ai-review",
                ],
                run.call_args.args[0],
            )
            self.assertLoggedNotIn("no timeout", "timeout", run.call_args.kwargs)

    def test_non_zero_exit_is_reported_without_retry(self):
        for module in (exsubs, transubs):
            ok, run = self._run(module, subprocess.CompletedProcess([], 3))
            self.assertLoggedFalse(f"{module.__name__} failure reported", ok)
            self.assertLoggedEqual("runs", 1, run.call_count)

    def test_missing_binary_is_reported(self):
        for module in (exsubs, transubs):
            ok, run = self._run(module, FileNotFoundError("fix-finnish-subs"))
            self.assertLoggedFalse(f"{module.__name__} failure reported", ok)
            self.assertLoggedEqual("runs", 1, run.call_count)


class TestFfprobeTimeout(LoggedTestCase):
    def test_timeout_returns_no_tracks(self):
        with (
            tempfile.NamedTemporaryFile(suffix=".mkv") as video,
            patch.object(
                MKVExtractor.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired(
                    "ffprobe", MKVExtractor.FFPROBE_TIMEOUT_SECONDS
                ),
            ) as run,
        ):
            tracks = MKVExtractor.get_mkv_subtitle_tracks(Path(video.name))
        self.assertLoggedEqual("tracks", [], tracks)
        self.assertLoggedEqual(
            "timeout passed",
            MKVExtractor.FFPROBE_TIMEOUT_SECONDS,
            run.call_args.kwargs["timeout"],
        )
