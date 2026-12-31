"""exsubs and transubs share scripts/pipeline_helpers.py but keep their own variables."""

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.MKV.Config import TranslationMode
from PySubtrans.Options import SettingsType
from PySubtrans.Providers.Provider_Gemini import GeminiProvider
from PySubtrans.Providers.Provider_OpenAI import OpenAiProvider
from scripts import exsubs, pipeline_helpers, transubs, transubs_helpers
from tests.PySubtransTests.test_CliPipeline import (
    CaptureExsubsSettings,
    CaptureTransubsSettings,
    FakeProject,
    _fake_translator,
    _pipeline_patches,
)

BASE_ENV: dict[str, str] = {
    "HOME": os.environ.get("HOME", tempfile.gettempdir()),
    "PATH": os.environ.get("PATH", ""),
    "VERTEX_PROJECT": "test-project",
}

SHARED_NAMES = (
    "FINNISH_FIXER_COMMAND",
    "IncompleteTranslationError",
    "READABILITY_SETTINGS",
    "TranslationMetrics",
    "TranslationProgress",
    "_build_translated_output_path",
    "_check_translation_complete",
    "_env_default_mode",
    "_fix_finnish_subtitles",
    "_normalise_translated_output",
    "_print_instruction_file",
    "_set_aside_partial_output",
    "console",
)


class TestOneCopyOfSharedHelpers(LoggedTestCase):
    def test_transubs_uses_the_pipeline_helpers(self):
        for name in SHARED_NAMES:
            shared = getattr(pipeline_helpers, name)
            self.assertLoggedIs(f"transubs {name}", shared, getattr(transubs, name))
            if hasattr(exsubs, name):
                self.assertLoggedIs(f"exsubs {name}", shared, getattr(exsubs, name))

    def test_transubs_helpers_holds_no_copy(self):
        for name in SHARED_NAMES:
            shared = getattr(pipeline_helpers, name)
            self.assertLoggedIs(
                f"{name} not redefined",
                shared,
                getattr(transubs_helpers, name, shared),
            )


class TestSharedSettings(LoggedTestCase):
    """Both scripts take the readability values from one place and set no temperature."""

    def test_both_scripts_pass_every_readability_setting(self):
        for provider, mode in (
            ("gemini", TranslationMode.GEMINI),
            ("gpt", TranslationMode.CHATGPT),
            ("claude", TranslationMode.CLAUDE),
        ):
            for script, settings in (
                ("exsubs", CaptureExsubsSettings(mode)),
                ("transubs", CaptureTransubsSettings(provider)),
            ):
                passed = {
                    key: settings.get(key)
                    for key in pipeline_helpers.READABILITY_SETTINGS
                }
                self.assertLoggedEqual(
                    f"{script} {provider}",
                    pipeline_helpers.READABILITY_SETTINGS,
                    passed,
                )

    def test_prompt_budget_matches_the_fixer(self):
        settings = pipeline_helpers.READABILITY_SETTINGS
        self.assertLoggedEqual("line length", 42, settings["max_single_line_length"])
        self.assertLoggedEqual("target cps", 15.0, settings["target_cps"])
        self.assertLoggedEqual(
            "fixer limits",
            (settings["max_single_line_length"], settings["target_cps"]),
            (
                pipeline_helpers.FINNISH_FIXER_WIDTH_LIMIT,
                pipeline_helpers.FINNISH_FIXER_TARGET_CPS,
            ),
        )

    def test_scripts_pass_no_temperature(self):
        env = {
            "LLM_TEMPERATURE": "0.7",
            "GEMINI_TEMPERATURE": "0.4",
            "OPENAI_TEMPERATURE": "0.2",
        }
        for provider, mode in (
            ("gemini", TranslationMode.GEMINI),
            ("gpt", TranslationMode.CHATGPT),
            ("claude", TranslationMode.CLAUDE),
        ):
            for script, settings in (
                ("exsubs", CaptureExsubsSettings(mode, env)),
                ("transubs", CaptureTransubsSettings(provider, env)),
            ):
                self.assertLoggedNotIn(f"{script} {provider}", "temperature", settings)

    def test_mistyped_temperature_variable_does_not_stop_a_run(self):
        for name, provider_class in (
            ("Gemini", GeminiProvider),
            ("OpenAI", OpenAiProvider),
        ):
            env = {**BASE_ENV, f"{name.upper()}_TEMPERATURE": "warm"}
            with self.subTest(name), patch.dict(os.environ, env, clear=True):
                provider = provider_class(SettingsType({"api_key": "test-key"}))
                self.assertLoggedEqual("provider", name, provider.name)


class TestScriptDefaultMode(LoggedTestCase):
    def _transubs_provider(self, env: dict[str, str]) -> str:
        process_directory = MagicMock(return_value=0)
        with (
            patch.dict(os.environ, {**BASE_ENV, **env}, clear=True),
            patch.object(transubs.sys, "argv", ["transubs"]),
            patch.object(transubs, "load_dotenv"),
            patch.object(transubs.shutil, "which", return_value="/usr/bin/fixer"),
            patch.object(transubs, "process_directory", process_directory),
        ):
            transubs.main()
        return process_directory.call_args.kwargs["provider_flag"]

    def test_transubs_reads_its_own_variable(self):
        provider = self._transubs_provider({"TRANSUBS_DEFAULT_MODE": "claude"})
        self.assertLoggedEqual("TRANSUBS_DEFAULT_MODE", "claude", provider)

    def test_transubs_ignores_the_exsubs_variable(self):
        provider = self._transubs_provider({"EXSUBS_DEFAULT_MODE": "claude"})
        self.assertLoggedEqual("EXSUBS_DEFAULT_MODE", "gemini", provider)

    def test_shared_variable_wins(self):
        env = {"LLMSUBTRANS_DEFAULT_MODE": "gpt", "TRANSUBS_DEFAULT_MODE": "claude"}
        self.assertLoggedEqual("transubs", "gpt", self._transubs_provider(env))

    def test_exsubs_default_reads_its_own_variable(self):
        for env, expected in (
            ({"EXSUBS_DEFAULT_MODE": "claude"}, TranslationMode.CLAUDE),
            ({"TRANSUBS_DEFAULT_MODE": "claude"}, None),
        ):
            with patch.dict(os.environ, {**BASE_ENV, **env}, clear=True):
                mode = pipeline_helpers._env_default_mode()
            self.assertLoggedEqual(f"exsubs with {env}", expected, mode)


class TestFixerVerbose(LoggedTestCase):
    def _argv(self, **kwargs: Any) -> list[str]:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        translated = directory / "Show.fi.srt"
        translated.write_text("x")
        env = {**BASE_ENV, "EXSUBS_FIXER_VERBOSE": "1"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                pipeline_helpers.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0),
            ) as run,
        ):
            pipeline_helpers._fix_finnish_subtitles(translated, **kwargs)
        return run.call_args.args[0]

    def test_exsubs_honours_its_verbose_variable(self):
        self.assertLoggedIn("exsubs --verbose", "--verbose", self._argv())

    def test_transubs_call_has_no_verbose_variable(self):
        argv = self._argv(verbose_variable=None)
        self.assertLoggedNotIn("transubs --verbose", "--verbose", argv)

    def test_transubs_passes_no_verbose_variable(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fixer = MagicMock(return_value=True)
        p1, p2, p3, p4, p5, p6 = _pipeline_patches(
            transubs, FakeProject(), _fake_translator()
        )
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
            patch.object(transubs, "_fix_finnish_subtitles", fixer),
        ):
            ok = transubs.translate_srt_file(
                directory / "Show.S01E01.srt",
                None,
                "gemini",
                show_progress=False,
                show_metrics=False,
            )
        self.assertLoggedTrue("translation finished", ok)
        self.assertLoggedEqual(
            "fixer call",
            ((directory / "Show.S01E01.fi.srt",), {"verbose_variable": None}),
            (fixer.call_args.args, fixer.call_args.kwargs),
        )


class TestInstructionsAreShown(LoggedTestCase):
    """The console must show what loaded: a path alone once hid a silent fallback."""

    def _transubs_output(
        self, instructions: str, instruction_name: str | None = None
    ) -> str:
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        instruction_file = directory / "instructions_fi.txt"
        instruction_file.write_text("x")
        options = MagicMock()
        options.get.return_value = instruction_name or str(instruction_file)
        options.get_str.return_value = instructions
        p1, _, p3, p4, p5, p6 = _pipeline_patches(
            transubs, FakeProject(), _fake_translator()
        )
        with (
            p1,
            p3,
            p4,
            p5,
            p6,
            patch.object(transubs, "init_options", return_value=options),
            patch.object(transubs, "preprocess_timecodes"),
            patch.object(transubs, "filter_subtitles"),
            patch.object(transubs, "postprocess_timecodes"),
            pipeline_helpers.console.capture() as capture,
        ):
            transubs.translate_srt_file(
                directory / "Show.S01E01.srt",
                None,
                "gemini",
                show_progress=False,
                show_metrics=False,
            )
        return capture.get()

    def test_transubs_prints_an_excerpt_of_the_loaded_instructions(self):
        output = self._transubs_output("Translate the\n  subtitles to Finnish")
        self.assertLoggedIn(
            "excerpt", "Loaded: Translate the subtitles to Finnish...", output
        )

    def test_transubs_warns_when_nothing_loaded(self):
        output = self._transubs_output("")
        self.assertLoggedIn("warning", "instructions failed to load", output)
        self.assertLoggedNotIn("no excerpt", "Loaded:", output)

    def test_instructions_with_markup_are_printed_literally(self):
        output = self._transubs_output("Preserve [/i] and [b] tags in subtitles.")
        self.assertLoggedIn(
            "literal excerpt",
            "Loaded: Preserve [/i] and [b] tags in subtitles....",
            output,
        )

    def test_transubs_shows_a_file_resolved_outside_the_working_directory(self):
        output = self._transubs_output(
            "Translate to Finnish", instruction_name="only_in_the_user_folder.txt"
        )
        self.assertLoggedIn("excerpt", "Loaded: Translate to Finnish...", output)
        self.assertLoggedNotIn("not reported missing", "not found", output)
