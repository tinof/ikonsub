"""The max_translation_cps guard on the real path: parser, MatchTranslations, retry,
and a retry reply that repeats only some lines."""

from datetime import timedelta
from functools import partial
from unittest.mock import MagicMock

from PySubtrans.Helpers.TestCases import DummyProvider, SubtitleTestCase
from PySubtrans.Options import Options
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.SubtitleBuilder import SubtitleBuilder
from PySubtrans.SubtitleError import ReadingSpeedError, UntranslatedLinesError
from PySubtrans.Subtitles import Subtitles
from PySubtrans.SubtitleTranslator import SubtitleTranslator
from PySubtrans.Translation import Translation
from PySubtrans.TranslationClient import TranslationClient
from PySubtrans.TranslationPrompt import TranslationPrompt

# 30 characters: 30 cps on a 1-second cue, 15 cps on two merged 1-second cues
THIRTY_CHARS = "Tämä käännös on liian pitkä nyt"[:30]
SHORT = "Selvä."


def _subtitles() -> Subtitles:
    """One batch of three 1-second cues, back to back."""
    return _cues([(n, n + 1, f"English {n + 1}") for n in range(3)])


def _cues(cues: list[tuple[float, float, str]]) -> Subtitles:
    """One batch of cues given as (start seconds, end seconds, source text)."""
    builder = SubtitleBuilder(max_batch_size=10, min_batch_size=1)
    builder.AddScene()
    for start, end, text in cues:
        builder.BuildLine(timedelta(seconds=start), timedelta(seconds=end), text)
    return builder.Build()


def _response(
    texts: dict[int, str], originals: dict[int, str] | None = None
) -> Translation:
    """A reply in the prompt's format; `originals` echoes Original> lines."""
    originals = originals or {}
    text = "".join(
        f"#{n}\n"
        + (f"Original>\n{originals[n]}\n" if n in originals else "")
        + f"Translation>\n{body}\n\n"
        for n, body in texts.items()
    )
    return Translation({"text": text, "finish_reason": "end_turn"})


class _MockedClientCase(SubtitleTestCase):
    def _translator(
        self,
        responses: list[Translation],
        max_cps: float | None = 25.0,
        max_characters: int | None = None,
    ) -> SubtitleTranslator:
        options = Options(self.options)
        if max_characters is not None:
            options["max_characters"] = max_characters
        # The test base turns retries off; exsubs and transubs leave them on
        options["retry_on_error"] = True
        if max_cps is not None:
            options["max_translation_cps"] = max_cps
        translator = SubtitleTranslator(options, translation_provider=DummyProvider({}))
        self.prompts: list[str] = []

        def request(prompt: TranslationPrompt, *_args, **_kwargs) -> Translation:
            self.prompts.append(
                "\n".join(str(m.get("content")) for m in prompt.messages)
            )
            return responses.pop(0)

        client = MagicMock()
        client.RequestTranslation.side_effect = request
        client.GetParser.side_effect = translator.client.GetParser
        client.BuildTranslationPrompt.side_effect = partial(
            TranslationClient.BuildTranslationPrompt, translator.client
        )
        client.enable_streaming = False
        client.temperature = 0.0
        translator.client = client
        translator.instructions.instructions = "Translate."
        translator.instructions.retry_instructions = "Fix the errors."
        return translator


class TestReadingSpeedGuard(_MockedClientCase):
    def test_fast_line_fails_the_batch_after_matching(self) -> None:
        subtitles = _subtitles()
        batch = subtitles.scenes[0].batches[0]
        translator = self._translator([])

        translator.ProcessBatchTranslation(
            batch, _response({1: THIRTY_CHARS, 2: SHORT, 3: SHORT}), None
        )

        self.assertLoggedEqual("error count", 1, len(batch.errors))
        error = batch.errors[0]
        self.assertLoggedIsInstance("error type", error, ReadingSpeedError)
        assert isinstance(error, ReadingSpeedError)
        self.assertLoggedEqual(
            "flagged line numbers", [1], [line.number for line in error.lines]
        )
        self.assertLoggedIn("message names the line", "#1", str(error))

    def test_merged_cue_is_measured_over_its_extended_time(self) -> None:
        subtitles = _subtitles()
        batch = subtitles.scenes[0].batches[0]
        translator = self._translator([])

        translator.ProcessBatchTranslation(
            batch, _response({1: f"[MERGE 1+2] {THIRTY_CHARS}", 3: SHORT}), None
        )

        self.assertLoggedEqual("no errors", [], batch.errors)
        merged = (batch.translated or [])[0]
        self.assertLoggedEqual("merged duration", 2.0, merged.duration.total_seconds())

    def test_guard_is_off_without_the_setting(self) -> None:
        subtitles = _subtitles()
        batch = subtitles.scenes[0].batches[0]
        translator = self._translator([], max_cps=None)

        translator.ProcessBatchTranslation(
            batch, _response({1: THIRTY_CHARS, 2: SHORT, 3: SHORT}), None
        )

        self.assertLoggedEqual("no errors", [], batch.errors)

    def test_fast_line_triggers_one_retry_that_names_it(self) -> None:
        subtitles = _subtitles()
        scene = subtitles.scenes[0]
        translator = self._translator(
            [
                _response({1: THIRTY_CHARS, 2: SHORT, 3: SHORT}),
                _response({1: "Lyhyempi käännös", 2: SHORT, 3: SHORT}),
            ]
        )

        translator.TranslateScene(subtitles, scene)

        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedIn(
            "retry prompt names the line",
            "characters per second for their display time: #1",
            self.prompts[1],
        )
        batch = scene.batches[0]
        self.assertLoggedEqual("retry passed", [], batch.errors)
        self.assertLoggedEqual(
            "retried text kept",
            "Lyhyempi käännös",
            (batch.translated or [])[0].text,
        )

    def test_selected_lines_ignore_a_fast_line_outside_the_selection(self) -> None:
        subtitles = _subtitles()
        scene = subtitles.scenes[0]
        batch = scene.batches[0]
        translator = self._translator(
            [
                _response({1: THIRTY_CHARS, 2: "Uusi", 3: SHORT}),
                _response({1: THIRTY_CHARS, 2: "Uusi", 3: SHORT}),
            ]
        )
        # An earlier pass left a too-fast #1 that this pass may not replace
        translator.ProcessBatchTranslation(
            batch, _response({1: THIRTY_CHARS, 2: SHORT, 3: SHORT}), None
        )

        translator.TranslateScene(subtitles, scene, line_numbers=[2])

        self.assertLoggedEqual("requests", 1, len(self.prompts))
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual(
            "selected line replaced", "Uusi", (batch.translated or [])[1].text
        )

    def test_retry_that_merges_drops_the_absorbed_line(self) -> None:
        subtitles = _subtitles()
        scene = subtitles.scenes[0]
        translator = self._translator(
            [
                _response({1: SHORT, 2: THIRTY_CHARS, 3: SHORT}),
                _response({1: f"[MERGE 1+2] {THIRTY_CHARS}", 3: SHORT}),
            ]
        )

        translator.TranslateScene(subtitles, scene)

        batch = scene.batches[0]
        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedEqual("retry passed", [], batch.errors)
        self.assertLoggedEqual(
            "absorbed line dropped",
            [1, 3],
            [line.number for line in batch.translated or []],
        )

    def test_batch_within_budget_is_not_retried(self) -> None:
        subtitles = _subtitles()
        scene = subtitles.scenes[0]
        translator = self._translator([_response({1: SHORT, 2: SHORT, 3: SHORT})])

        translator.TranslateScene(subtitles, scene)

        self.assertLoggedEqual("requests", 1, len(self.prompts))
        self.assertLoggedEqual("no errors", [], scene.batches[0].errors)


class TestPartialRetry(_MockedClientCase):
    """A retry reply that repeats only some lines keeps the others' translations (D7)."""

    def _texts(self, batch: SubtitleBatch) -> dict[int, str | None]:
        return {line.number: line.text for line in batch.translated or []}

    def _untranslated(self, batch: SubtitleBatch) -> list[int]:
        return [line.number for line in batch.untranslated]

    def _missing_lines(self, batch: SubtitleBatch) -> list[list[int]]:
        return [
            [line.number for line in err.lines]
            for err in batch.errors
            if isinstance(err, UntranslatedLinesError)
        ]

    def test_parallel_retry_of_the_fast_line_keeps_the_others(self) -> None:
        batch = _subtitles().scenes[0].batches[0]
        translator = self._translator(
            [
                _response({1: THIRTY_CHARS, 2: SHORT, 3: SHORT}),
                _response({1: "Lyhyempi käännös"}),
            ]
        )
        warnings: list[str] = []
        translator.events.warning.connect(
            lambda _sender, message: warnings.append(message), weak=False
        )

        translator._translate_single_batch(batch, {})

        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedEqual("nothing untranslated", [], self._untranslated(batch))
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual(
            "texts",
            {1: "Lyhyempi käännös", 2: SHORT, 3: SHORT},
            self._texts(batch),
        )
        self.assertLoggedTrue(
            "kept lines logged",
            any("kept the earlier translation of 2 lines" in w for w in warnings),
        )

    def test_retry_of_the_missing_line_completes_the_batch(self) -> None:
        subtitles = _subtitles()
        translator = self._translator(
            [_response({1: SHORT, 3: SHORT}), _response({2: SHORT})]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedEqual("nothing untranslated", [], self._untranslated(batch))
        self.assertLoggedEqual("no errors", [], batch.errors)

    def test_retry_that_undoes_a_merge_reports_the_absorbed_line(self) -> None:
        subtitles = _subtitles()
        translator = self._translator(
            [
                _response({1: f"[MERGE 1+2] {SHORT}", 3: THIRTY_CHARS}),
                _response({1: SHORT, 3: SHORT}),
            ]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("absorbed line lost", [2], self._untranslated(batch))
        self.assertLoggedEqual("error names it", [[2]], self._missing_lines(batch))

    def test_retry_that_keeps_a_merge_keeps_the_absorbed_line(self) -> None:
        subtitles = _subtitles()
        translator = self._translator(
            [
                _response({1: f"[MERGE 1+2] {SHORT}", 3: THIRTY_CHARS}),
                _response({3: SHORT}),
            ]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("nothing untranslated", [], self._untranslated(batch))
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual("merged cue kept", [1, 3], list(self._texts(batch)))
        self.assertLoggedEqual(
            "absorbed line marked", "[MERGED]", batch.originals[1].translation
        )

    def test_line_no_reply_translated_stays_untranslated(self) -> None:
        subtitles = _subtitles()
        translator = self._translator(
            [
                _response({1: THIRTY_CHARS, 3: SHORT}),
                _response({1: "Lyhyempi käännös"}),
            ]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("still untranslated", [2], self._untranslated(batch))
        self.assertLoggedEqual("error names it", [[2]], self._missing_lines(batch))
        self.assertLoggedEqual("line 3 kept", SHORT, self._texts(batch)[3])

    def test_a_pass_that_is_not_a_retry_keeps_nothing(self) -> None:
        batch = _subtitles().scenes[0].batches[0]
        translator = self._translator([])
        translator.ProcessBatchTranslation(
            batch, _response({1: SHORT, 2: SHORT, 3: SHORT}), None
        )

        translator.ProcessBatchTranslation(batch, _response({1: SHORT}), None)

        self.assertLoggedEqual("omitted lines", [2, 3], self._untranslated(batch))

    def test_omitted_line_with_a_fuzzy_match_keeps_its_translation(self) -> None:
        # #2 has the same source text as #1, so the retry's echoed Original> of #1
        # fuzzy-matches the omitted #2
        subtitles = _cues([(0, 1, "Yes."), (1, 2, "Yes."), (2, 3, "Hello.")])
        translator = self._translator(
            [
                _response({1: THIRTY_CHARS, 2: "Kyllä.", 3: SHORT}),
                _response({1: "Joo."}, originals={1: "Yes."}),
            ]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual(
            "earlier translation back", "Kyllä.", batch.originals[1].translation
        )

    def test_overlapping_cue_is_not_the_carrier_of_an_undone_merge(self) -> None:
        # #1 is a long sign over #2-#4; the retry undoes [MERGE 2+3] and omits #1, #3
        subtitles = _cues(
            [(0, 5, "SIGN"), (1, 2, "English 2"), (2, 3, "English 3"), (3, 4, "En 4")]
        )
        translator = self._translator(
            [
                _response({1: SHORT, 2: f"[MERGE 2+3] {SHORT}", 4: THIRTY_CHARS}),
                _response({2: SHORT, 4: SHORT}),
            ]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("absorbed line lost", [3], self._untranslated(batch))
        self.assertLoggedEqual("error names it", [[3]], self._missing_lines(batch))

    def test_kept_line_is_validated_again(self) -> None:
        # #2 is over max_characters but readable in its 4 seconds; the retry omits it
        subtitles = _cues([(0, 1, "English 1"), (1, 5, "English 2"), (5, 6, "En 3")])
        translator = self._translator(
            [
                _response({1: THIRTY_CHARS, 2: THIRTY_CHARS * 2, 3: SHORT}),
                _response({1: "Lyhyempi käännös"}),
            ],
            max_characters=50,
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual(
            "kept line still flagged",
            ["LineTooLongError"],
            [type(err).__name__ for err in batch.errors],
        )
