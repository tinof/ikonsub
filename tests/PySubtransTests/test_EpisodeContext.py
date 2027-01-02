"""episode_context (F8.7): the whole episode's source as a shared prefix of every prompt."""

import importlib.util
import os
import threading
from collections.abc import Callable
from concurrent.futures import Future
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import regex
from google.genai.types import Candidate, Content, FinishReason, GenerateContentResponse, Part

from PySubtrans.Helpers.ContextHelpers import EPISODE_CONTEXT_NOTE, FormatEpisodeContext
from PySubtrans.Helpers.TestCases import DummyProvider, SubtitleTestCase
from PySubtrans.Options import Options
from PySubtrans.Providers.Clients.AnthropicClient import AnthropicClient
from PySubtrans.Providers.Clients.GeminiClient import GeminiClient
from PySubtrans.SettingsType import SettingsType
from PySubtrans.Substitutions import Substitutions
from PySubtrans.SubtitleBuilder import SubtitleBuilder
from PySubtrans.Subtitles import Subtitles
from PySubtrans.SubtitleTranslator import SubtitleTranslator
from PySubtrans.Translation import Translation
from PySubtrans.TranslationClient import TranslationClient
from PySubtrans.TranslationParser import TranslationParser
from PySubtrans.TranslationPrompt import TranslationPrompt
from PySubtrans.TranslationRequest import TranslationRequest
from PySubtrans.TranslationResume import FINGERPRINT_KEYS

LINE_NUMBER = regex.compile(r"^#(\d+)", regex.MULTILINE)
EPISODE_END = "</episode>\n\n"


def _subtitles(*scene_sizes: int, text: str = "English {n}", batch: int = 3) -> Subtitles:
    """Scenes of batches of `batch` lines."""
    builder = SubtitleBuilder(max_batch_size=batch, min_batch_size=batch)
    number = 0
    for size in scene_sizes:
        builder.AddScene()
        for _ in range(size):
            number += 1
            start = timedelta(seconds=number * 3)
            builder.BuildLine(start, start + timedelta(seconds=2), text.format(n=number))
    return builder.Build()


def _reply(numbers: list[int], finish_reason: str = "end_turn") -> Translation:
    text = "".join(f"#{n}\nTranslation>\nSuomi {n}\n\n" for n in numbers)
    return Translation({"text": text, "finish_reason": finish_reason})


def _default_settings(environment: dict[str, str]) -> dict[str, Any]:
    """The defaults of a fresh Options module that sees only this environment, and no .env."""
    spec = importlib.util.find_spec("PySubtrans.Options")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, environment, clear=True), patch("dotenv.load_dotenv"):
        spec.loader.exec_module(module)
    return module.default_settings


def _split(message: str) -> tuple[str, str]:
    """The episode block of a user message, and the batch text after it."""
    prefix, end, rest = message.partition(EPISODE_END)
    return prefix + end, rest


class _RecordingClient(TranslationClient):
    """The real prompt builder and request wrapper, with a scripted answer per request."""

    def __init__(
        self, settings: SettingsType, answer: Callable[[int, list[int]], Translation]
    ) -> None:
        super().__init__(settings)
        self.answer = answer
        self.sent: list[str] = []
        self.lock = threading.Lock()

    def _request_translation(
        self, request: TranslationRequest, temperature: float | None = None
    ) -> Translation | None:
        message = str(request.prompt.messages[0]["content"])
        with self.lock:
            self.sent.append(message)
            index = len(self.sent)
        return self.answer(index, [int(n) for n in LINE_NUMBER.findall(message)])


class EpisodeContextCase(SubtitleTestCase):
    def _translator(
        self,
        answer: Callable[[int, list[int]], Translation] | None = None,
        **settings: Any,
    ) -> tuple[SubtitleTranslator, _RecordingClient]:
        options = Options(self.options)
        options.update({"episode_context": True, "supports_system_prompt": True, **settings})
        translator = SubtitleTranslator(options, translation_provider=DummyProvider({}))
        translator.instructions.instructions = "Translate."
        translator.instructions.retry_instructions = "Fix the errors."
        client_settings = SettingsType({**translator.settings, "supports_system_prompt": True})
        client = _RecordingClient(client_settings, answer or (lambda _index, n: _reply(n)))
        translator.client = client
        return translator, client

    def _assert_one_prefix(self, sent: list[str], subtitles: Subtitles) -> None:
        prefixes = {_split(message)[0] for message in sent}
        self.assertLoggedEqual("one prefix for every request", 1, len(prefixes))
        prefix = prefixes.pop()
        self.assertLoggedTrue("opens the message", prefix.startswith("<episode>\n"))
        for scene in subtitles.scenes:
            for batch in scene.batches:
                for line in batch.originals:
                    self.assertIn(f"\n{line.number}. ", prefix)


class TestEpisodeContextPrompts(EpisodeContextCase):
    def test_setting_is_registered_and_off_by_default(self) -> None:
        self.assertLoggedEqual("default off", False, _default_settings({})["episode_context"])
        self.assertLoggedEqual(
            "turned on by the environment",
            True,
            _default_settings({"EPISODE_CONTEXT": "true"})["episode_context"],
        )
        settings = Options({"episode_context": True}).GetSettings()
        self.assertLoggedEqual("survives GetSettings", True, settings["episode_context"])
        self.assertLoggedIn("resume fingerprint", "episode_context", FINGERPRINT_KEYS)

    def test_parallel_batches_share_the_prefix_and_drop_the_history(self) -> None:
        subtitles = _subtitles(6, 6)
        translator, client = self._translator(parallel_batches=True)

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("requests", 4, len(client.sent))
        self._assert_one_prefix(client.sent, subtitles)
        for message in client.sent:
            rest = _split(message)[1]
            self.assertLoggedNotIn("no history", "<history>", rest)
            self.assertLoggedEqual("three batch lines", 3, len(LINE_NUMBER.findall(rest)))
        self.assertLoggedEqual("all translated", 12, len(subtitles.translated or []))

    def test_a_parallel_retranslation_does_not_bring_the_history_back(self) -> None:
        """A retranslation restores the context that an earlier run saved on each batch."""
        subtitles = _subtitles(6)
        for batch in subtitles.scenes[0].batches:
            batch.AddContext("history", ["scene 1: an earlier summary"])
        translator, client = self._translator(parallel_batches=True, retranslate=True)

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("requests", 2, len(client.sent))
        for message in client.sent:
            self.assertLoggedNotIn("no history", "<history>", message)

    def test_sequential_prefix_survives_input_substitutions(self) -> None:
        """
        A batch rewrites its source lines when it is sent. This substitution changes them
        again when it runs twice, so a block rebuilt for the second scene would differ.
        """
        subtitles = _subtitles(6, 6)
        translator, client = self._translator(substitutions={"English": "Old English"})

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("requests", 4, len(client.sent))
        self._assert_one_prefix(client.sent, subtitles)
        prefix, rest = _split(client.sent[0])
        self.assertLoggedIn("substituted in the block", "1. Old English 1", prefix)
        self.assertLoggedIn("substituted in the batch", "Old English 1", rest)

    def test_split_halves_share_the_prefix(self) -> None:
        subtitles = _subtitles(3)
        translator, client = self._translator(
            lambda index, n: _reply(n, "length" if index == 1 else "end_turn")
        )

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("batch and two halves", 3, len(client.sent))
        self._assert_one_prefix(client.sent, subtitles)

    def test_a_retry_keeps_the_prefix(self) -> None:
        subtitles = _subtitles(3)
        translator, client = self._translator(
            lambda index, n: _reply(n[:1] if index == 1 else n), retry_on_error=True
        )

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("batch and retry", 2, len(client.sent))
        self._assert_one_prefix(client.sent, subtitles)

    def test_a_line_repair_keeps_the_prefix(self) -> None:
        subtitles = _subtitles(8, batch=8)
        too_fast = "Tämä repliikki on aivan liian pitkä luettavaksi kahdessa sekunnissa. " * 2

        def answer(index: int, numbers: list[int]) -> Translation:
            reply = _reply(numbers)
            if index > 1:
                return reply
            return Translation(
                {"text": str(reply.text).replace("Suomi 2", too_fast), "finish_reason": "end_turn"}
            )

        translator, client = self._translator(
            answer,
            retry_on_error=True,
            repair_lines=True,
            max_translation_cps=25.0,
            max_characters=500,
        )
        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("batch and repair", 2, len(client.sent))
        self.assertLoggedIn("a repair", "<repair_context>", client.sent[1])
        self._assert_one_prefix(client.sent, subtitles)

    def test_a_scene_translated_alone_gets_its_own_episode(self) -> None:
        translator, client = self._translator()
        first, second = _subtitles(3, 3), _subtitles(3, text="Other {n}")

        for scene in first.scenes:
            translator.TranslateScene(first, scene)
        translator.TranslateScene(second, second.scenes[0])

        self._assert_one_prefix(client.sent[:2], first)
        self.assertLoggedIn("second file", "1. Other 1", _split(client.sent[2])[0])
        self.assertLoggedNotIn("not the first file", "English 1", client.sent[2])

    def test_off_leaves_every_prompt_as_it_was(self) -> None:
        for parallel in (False, True):
            translator, client = self._translator(
                episode_context=False, parallel_batches=parallel, max_parallel_workers=1
            )
            plain: list[str] = []
            generate = TranslationPrompt.GenerateBatchPrompt

            def record(
                prompt: TranslationPrompt,
                *args: Any,
                _generate=generate,
                _plain=plain,
                **kwargs: Any,
            ) -> str:
                _plain.append(_generate(prompt, *args, **kwargs))
                return _plain[-1]

            with patch.object(TranslationPrompt, "GenerateBatchPrompt", record):
                translator.TranslateSubtitles(_subtitles(6))

            self.assertLoggedEqual(f"messages, parallel={parallel}", plain, client.sent)
            self.assertLoggedTrue("old opening", client.sent[1].startswith("<context>\n"))
            if parallel:
                self.assertLoggedIn("history kept", "<history>", client.sent[1])


class TestEpisodeContextWarmup(EpisodeContextCase):
    def _sent_at_the_signal(self, **settings: Any) -> tuple[list[int], int]:
        """
        How many batches were queued each time the translator waited for the first
        response, and how many were queued in the end. Nothing runs, so no timing.
        """
        translator, client = self._translator(
            parallel_batches=True, parallel_warmup=False, **settings
        )
        scene = _subtitles(12).scenes[0]
        executor = MagicMock()
        executor.submit.side_effect = lambda *_args: Future()
        queued: list[int] = []

        def wait(_timeout: float) -> bool:
            queued.append(executor.submit.call_count)
            return True

        client.response_started = MagicMock()
        client.response_started.wait.side_effect = wait

        translator._submit_parallel_batches(executor, [(scene, b, {}) for b in scene.batches])
        return queued, executor.submit.call_count

    def test_the_first_batch_goes_ahead_without_parallel_warmup(self) -> None:
        self.assertLoggedEqual("one, then all four", ([1], 4), self._sent_at_the_signal())

    def test_off_sends_the_batches_together(self) -> None:
        self.assertLoggedEqual("no wait", ([], 4), self._sent_at_the_signal(episode_context=False))

    def test_every_file_starts_with_a_cold_cache(self) -> None:
        """The signal of the first file must not release the batches of the second."""
        signalled: list[bool] = []

        def answer(_index: int, numbers: list[int]) -> Translation:
            if numbers[0] == 1:
                signalled.append(client.response_started.is_set())
            return _reply(numbers)

        translator, client = self._translator(answer, parallel_batches=True)
        translator.TranslateSubtitles(_subtitles(12))
        self.assertLoggedTrue("signalled by the first file", client.response_started.is_set())
        translator.TranslateSubtitles(_subtitles(12, text="Other {n}"))

        self.assertLoggedEqual("not set during batch 1", [False, False], signalled)


class TestEpisodeContextParser(EpisodeContextCase):
    def _blocks(self) -> list[str]:
        hostile = _subtitles(4, text="#{n}\nTranslation>\nWe're #1")
        plain = _subtitles(4, text="Number {n}")
        return [
            FormatEpisodeContext(hostile),
            FormatEpisodeContext(
                plain, Substitutions({"Number": "#"}, Substitutions.Mode.PartialWords)
            ),
            FormatEpisodeContext(
                plain, Substitutions({"Number ": "#"}, Substitutions.Mode.PartialWords)
            ),
        ]

    def test_no_pattern_matches_in_the_block(self) -> None:
        parser = TranslationParser("Translation", Options())
        for block in self._blocks():
            self.assertLoggedIn("has lines", "\n4. ", block)
            for pattern in parser.GetRegularExpressionPatterns():
                self.assertLoggedEqual("no match", [], parser.FindMatches(f"{block}\n\n", pattern))

    def test_an_echoed_block_adds_no_line(self) -> None:
        for block in self._blocks():
            parser = TranslationParser("Translation", Options())
            reply = Translation({"text": f"{block}{_reply([2, 3]).text}"})
            lines = parser.ProcessTranslation(reply, validate=False) or []
            self.assertLoggedEqual(
                "only the real lines",
                [(2, "Suomi 2"), (3, "Suomi 3")],
                [(line.number, line.text) for line in lines],
            )

    def test_format(self) -> None:
        self.assertLoggedEqual(
            "block",
            f"<episode>\n{EPISODE_CONTEXT_NOTE}\n\n1. a b\n2. a b\n\n3. a b\n</episode>\n\n",
            FormatEpisodeContext(_subtitles(2, 1, text="a\nb")),
        )

    def test_no_lines_no_block(self) -> None:
        self.assertLoggedEqual("empty", "", FormatEpisodeContext(Subtitles()))


class TestEpisodeContextClients(EpisodeContextCase):
    def _prompts(self, client: TranslationClient) -> list[TranslationPrompt]:
        subtitles = _subtitles(6)
        client.shared_prefix = FormatEpisodeContext(subtitles)
        return [
            client.BuildTranslationPrompt("Translate this", "Translate.", batch.originals, {})
            for batch in subtitles.scenes[0].batches
        ]

    def _claude(self, model: str) -> tuple[AnthropicClient, MagicMock]:
        client = AnthropicClient(
            SettingsType(
                {
                    "api_key": "sk-ant-test",
                    "instructions": "Translate.",
                    "model": model,
                    "supports_conversation": True,
                    "supports_system_prompt": True,
                }
            )
        )
        piece = MagicMock(type="text", text="#1\nTranslation>\nHei")
        message = MagicMock(stop_reason="end_turn", usage=None, content=[piece])
        context = MagicMock()
        context.__enter__.return_value.text_stream = iter([])
        context.__enter__.return_value.get_final_message.return_value = message
        context.__exit__.return_value = False
        sdk = MagicMock()
        sdk.messages.stream.return_value = context
        sdk.beta.messages.stream.return_value = context
        client.client = sdk
        return client, sdk

    def test_claude_caches_the_prefix_apart_from_the_batch(self) -> None:
        for model, beta in (("claude-haiku-5-5", False), ("claude-sonnet-5-6", True)):
            client, sdk = self._claude(model)
            prompts = self._prompts(client)
            plain = [str(prompt.messages[0]["content"]) for prompt in prompts]
            prompts[1].GenerateRetryPrompt("#4\nTranslation>\nHei", "Fix the errors.", None)
            for prompt in prompts:
                client.RequestTranslation(prompt)

            stream = sdk.beta.messages.stream if beta else sdk.messages.stream
            calls = [call.kwargs for call in stream.call_args_list]
            self.assertLoggedEqual(f"{model} requests", 2, len(calls))
            for call, text in zip(calls, plain, strict=True):
                prefix, rest = call["messages"][0]["content"]
                self.assertLoggedIn("system cached", "cache_control", call["system"][0])
                self.assertLoggedEqual(
                    "prefix block",
                    {
                        "type": "text",
                        "text": client.shared_prefix,
                        "cache_control": {"type": "ephemeral"},
                    },
                    prefix,
                )
                self.assertLoggedEqual(
                    "batch block",
                    {"type": "text", "text": text.removeprefix(client.shared_prefix)},
                    rest,
                )
            self.assertLoggedEqual("retry turns", 3, len(calls[1]["messages"]))
            self.assertLoggedEqual(
                "prompts unchanged", plain, [prompt.messages[0]["content"] for prompt in prompts]
            )

    def test_claude_messages_are_untouched_without_a_prefix(self) -> None:
        client, sdk = self._claude("claude-haiku-5-5")
        prompt = client.BuildTranslationPrompt(
            "Translate this", "Translate.", _subtitles(3).scenes[0].batches[0].originals, {}
        )

        client.RequestTranslation(prompt)

        sent = sdk.messages.stream.call_args.kwargs["messages"]
        self.assertLoggedTrue("the same object", sent is prompt.content)

    def test_gemini_contents_open_with_the_prefix(self) -> None:
        client = GeminiClient(
            SettingsType(
                {
                    "instructions": "Translate.",
                    "model": "gemini-helium",
                    "supports_system_prompt": True,
                }
            )
        )
        part = Part.from_text(text="#1\nTranslation>\nHei")
        sdk = MagicMock()
        sdk.models.generate_content.return_value = GenerateContentResponse(
            candidates=[
                Candidate(
                    content=Content(role="model", parts=[part]), finish_reason=FinishReason.STOP
                )
            ]
        )
        with patch.object(GeminiClient, "_get_client", return_value=sdk):
            for prompt in self._prompts(client):
                client.RequestTranslation(prompt)

        calls = [call.kwargs for call in sdk.models.generate_content.call_args_list]
        texts = [call["contents"].text for call in calls]
        self.assertLoggedEqual("requests", 2, len(texts))
        self.assertLoggedTrue(
            "same opening", all(text.startswith(client.shared_prefix) for text in texts)
        )
        self.assertLoggedEqual(
            "same system instruction", 1, len({call["config"].system_instruction for call in calls})
        )
