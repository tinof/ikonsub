"""Characterization tests for ParallelTranslationMixin._translate_parallel."""

import threading
from collections.abc import Callable
from datetime import timedelta
from functools import partial
from unittest.mock import MagicMock

import regex

from PySubtrans.Helpers.TestCases import DummyProvider, SubtitleTestCase
from PySubtrans.Options import Options
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.SubtitleBuilder import SubtitleBuilder
from PySubtrans.SubtitleError import TranslationError
from PySubtrans.Subtitles import Subtitles
from PySubtrans.SubtitleTranslator import SubtitleTranslator
from PySubtrans.Translation import Translation
from PySubtrans.TranslationClient import TranslationClient
from PySubtrans.TranslationPrompt import TranslationPrompt

LINE_NUMBER = regex.compile(r"^#(\d+)", regex.MULTILINE)


def _build_subtitles(
    scene_batch_counts: list[int], lines_per_batch: int = 3
) -> Subtitles:
    """Build subtitles with the given batch counts per scene."""
    builder = SubtitleBuilder(
        max_batch_size=lines_per_batch, min_batch_size=lines_per_batch
    )
    line_index = 1
    for batch_count in scene_batch_counts:
        builder.AddScene()
        for _ in range(batch_count * lines_per_batch):
            start = timedelta(seconds=line_index * 3)
            builder.BuildLine(
                start, start + timedelta(seconds=2), f"English {line_index}"
            )
            line_index += 1
    return builder.Build()


def _mark_batch_translated(batch: SubtitleBatch) -> None:
    """Mark every original line in a batch as already translated."""
    for line in batch.originals:
        line.translation = f"Suomi {line.number}"


class TestParallelTranslation(SubtitleTestCase):
    """Characterization tests for parallel batch translation paths."""

    def _translator(
        self,
        on_request: Callable[[int], None],
        *,
        resume: bool = False,
        stop_on_error: bool = False,
        max_workers: int = 2,
    ) -> SubtitleTranslator:
        """Create a parallel translator with a mocked client calling on_request."""
        options = Options(self.options)
        options["parallel_batches"] = True
        options["max_parallel_workers"] = max_workers
        options["parallel_warmup"] = False
        options["stop_on_error"] = stop_on_error
        translator = SubtitleTranslator(
            options,
            translation_provider=DummyProvider({}),
            resume=resume,
        )

        def request(prompt: TranslationPrompt, *_args, **_kwargs) -> Translation:
            text = "\n".join(str(m.get("content")) for m in prompt.messages)
            numbers = [int(n) for n in LINE_NUMBER.findall(text)]
            on_request(numbers[0])
            reply = "".join(f"#{n}\nTranslation>\nSuomi {n}\n\n" for n in numbers)
            return Translation({"text": reply, "finish_reason": "end_turn"})

        client = MagicMock()
        client.RequestTranslation.side_effect = request
        client.GetParser.side_effect = translator.client.GetParser
        client.BuildTranslationPrompt.side_effect = partial(
            TranslationClient.BuildTranslationPrompt, translator.client
        )
        client.enable_streaming = False
        client.temperature = 0.0
        client.response_started = threading.Event()
        translator.client = client
        translator.instructions.instructions = "Translate."
        return translator

    def test_resume_skips_translated_scene_and_batch(self) -> None:
        """Resume skips translated scenes with an info event and translated batches."""
        subtitles = _build_subtitles([1, 2])
        _mark_batch_translated(subtitles.scenes[0].batches[0])
        _mark_batch_translated(subtitles.scenes[1].batches[0])

        requests: list[int] = []
        info_messages: list[str] = []
        batch_events: list[tuple[int, int]] = []
        scene_events: list[int] = []

        translator = self._translator(requests.append, resume=True)
        translator.events.info.connect(
            lambda _sender, message: info_messages.append(message),
            weak=False,
        )
        translator.events.batch_translated.connect(
            lambda _sender, batch: batch_events.append((batch.scene, batch.number)),
            weak=False,
        )
        translator.events.scene_translated.connect(
            lambda _sender, scene: scene_events.append(scene.number),
            weak=False,
        )

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedIn(
            "scene 1 skipped info",
            "Scene 1 already translated 3 lines...",
            info_messages,
        )
        self.assertLoggedEqual("only remaining batch requested", [7], requests)
        self.assertLoggedEqual("only remaining batch event", [(2, 2)], batch_events)
        self.assertLoggedEqual("only scene 2 event", [2], scene_events)

    def test_resume_all_translated_returns_early(self) -> None:
        """Resume with every batch translated sends no requests or events."""
        subtitles = _build_subtitles([1, 1])
        for scene in subtitles.scenes:
            for batch in scene.batches:
                _mark_batch_translated(batch)

        requests: list[int] = []
        batch_events: list[tuple[int, int]] = []
        scene_events: list[int] = []

        translator = self._translator(requests.append, resume=True)
        translator.events.batch_translated.connect(
            lambda _sender, batch: batch_events.append((batch.scene, batch.number)),
            weak=False,
        )
        translator.events.scene_translated.connect(
            lambda _sender, scene: scene_events.append(scene.number),
            weak=False,
        )

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("no requests sent", [], requests)
        self.assertLoggedEqual("no batch_translated events", [], batch_events)
        self.assertLoggedEqual("no scene_translated events", [], scene_events)

    def test_unexpected_error_without_stop_on_error_runs_remaining_batches(
        self,
    ) -> None:
        """An unexpected exception records a TranslationError and continues."""
        subtitles = _build_subtitles([4])
        expected_starts = [
            batch.first_line_number
            for scene in subtitles.scenes
            for batch in scene.batches
        ]
        lock = threading.Lock()
        requests: list[int] = []
        error_messages: list[str] = []
        batch_events: list[tuple[int, int]] = []
        scene_events: list[int] = []

        def on_request(first_line: int) -> None:
            with lock:
                requests.append(first_line)
            if first_line == expected_starts[0]:
                raise ValueError("boom")

        translator = self._translator(on_request, stop_on_error=False, max_workers=2)
        translator.events.error.connect(
            lambda _sender, message: error_messages.append(message),
            weak=False,
        )
        translator.events.batch_translated.connect(
            lambda _sender, batch: batch_events.append((batch.scene, batch.number)),
            weak=False,
        )
        translator.events.scene_translated.connect(
            lambda _sender, scene: scene_events.append(scene.number),
            weak=False,
        )

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual(
            "all batches requested", expected_starts, sorted(requests)
        )
        self.assertLoggedEqual(
            "remaining batches translated",
            len(expected_starts) - 1,
            len(batch_events),
        )
        self.assertLoggedEqual("one error recorded", 1, len(translator.errors))
        self.assertLoggedTrue(
            "recorded as TranslationError",
            isinstance(translator.errors[0], TranslationError),
        )
        self.assertLoggedIn("error text preserved", "boom", str(translator.errors[0]))
        self.assertLoggedEqual("one error event emitted", 1, len(error_messages))
        self.assertLoggedIn("error event contains text", "boom", error_messages[0])
        self.assertLoggedEqual("scene event emitted", [1], scene_events)

    def test_unexpected_error_with_stop_on_error_cancels_queued_batches(self) -> None:
        """With stop_on_error, an unexpected exception cancels queued batches."""
        subtitles = _build_subtitles([6])
        total_batches = sum(len(scene.batches) for scene in subtitles.scenes)
        lock = threading.Lock()
        requests: list[int] = []
        error_messages: list[str] = []
        scene_events: list[int] = []
        second_started = threading.Event()
        error_emitted = threading.Event()

        def on_request(first_line: int) -> None:
            with lock:
                requests.append(first_line)
            if first_line == 1:
                second_started.wait(2.0)
                raise ValueError("boom")
            second_started.set()
            error_emitted.wait(2.0)

        translator = self._translator(on_request, stop_on_error=True, max_workers=2)
        translator.events.error.connect(
            lambda _sender, message: (
                error_messages.append(message),
                error_emitted.set(),
            ),
            weak=False,
        )
        translator.events.scene_translated.connect(
            lambda _sender, scene: scene_events.append(scene.number),
            weak=False,
        )

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedTrue(
            "queued batches cancelled",
            len(requests) < total_batches,
            input_value=(len(requests), total_batches),
        )
        self.assertLoggedEqual("one error recorded", 1, len(translator.errors))
        self.assertLoggedTrue(
            "recorded as TranslationError",
            isinstance(translator.errors[0], TranslationError),
        )
        self.assertLoggedIn("error text preserved", "boom", str(translator.errors[0]))
        self.assertLoggedEqual("one error event emitted", 1, len(error_messages))
        self.assertLoggedEqual("scene event still fires", [1], scene_events)

    def test_abort_while_running_cancels_queued_batches(self) -> None:
        """Aborting during execution cancels queued batches and returns."""
        subtitles = _build_subtitles([5])
        total_batches = sum(len(scene.batches) for scene in subtitles.scenes)
        lock = threading.Lock()
        requests: list[int] = []
        second_started = threading.Event()
        abort_triggered = threading.Event()
        holder: dict[str, SubtitleTranslator] = {}

        def on_request(first_line: int) -> None:
            with lock:
                requests.append(first_line)
            if first_line == 1:
                second_started.wait(2.0)
                holder["translator"].StopTranslating()
                abort_triggered.set()
            else:
                second_started.set()
                abort_triggered.wait(2.0)

        translator = self._translator(on_request, max_workers=2)
        holder["translator"] = translator

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedTrue("translator aborted", translator.aborted)
        self.assertLoggedTrue(
            "queued batches not requested",
            len(requests) < total_batches,
            input_value=(len(requests), total_batches),
        )

    def test_clean_run_emits_batch_and_scene_events_in_order(self) -> None:
        """A clean run emits one batch event per batch and scene events in order."""
        subtitles = _build_subtitles([2, 2, 2])
        batch_events: list[tuple[int, int]] = []
        scene_events: list[int] = []

        translator = self._translator(lambda _first_line: None, max_workers=3)
        translator.events.batch_translated.connect(
            lambda _sender, batch: batch_events.append((batch.scene, batch.number)),
            weak=False,
        )
        translator.events.scene_translated.connect(
            lambda _sender, scene: scene_events.append(scene.number),
            weak=False,
        )

        translator.TranslateSubtitles(subtitles)

        self.assertLoggedEqual("six batch events", 6, len(batch_events))
        self.assertLoggedEqual(
            "every batch emitted once",
            [(1, 1), (1, 2), (2, 1), (2, 2), (3, 1), (3, 2)],
            sorted(batch_events),
        )
        self.assertLoggedEqual("scene events in order", [1, 2, 3], scene_events)
        self.assertLoggedEqual(
            "all lines translated", 18, len(subtitles.translated or [])
        )
