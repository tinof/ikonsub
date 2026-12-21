"""repair_lines (F9.1): a batch with few rejected lines retranslates only those lines."""

import json

import regex

from PySubtrans.Helpers.RepairHelpers import (
    REPAIR_CONTEXT_KEY,
    PlanLineRepair,
    WithinRepairLimit,
    WithRepairContext,
)
from PySubtrans.Helpers.TestCases import DummyProvider
from PySubtrans.Options import Options, default_settings
from PySubtrans.Substitutions import Substitutions
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.SubtitleError import (
    LineTooLongError,
    ReadingSpeedError,
    TranslationError,
    UntranslatedLinesError,
)
from PySubtrans.Subtitles import Subtitles
from PySubtrans.SubtitleSerialisation import SubtitleDecoder, SubtitleEncoder
from PySubtrans.SubtitleTranslator import SubtitleTranslator
from PySubtrans.Translation import Translation
from PySubtrans.TranslationParser import TranslationParser
from PySubtrans.TranslationPrompt import default_context_tags
from PySubtrans.TranslationResume import FINGERPRINT_KEYS
from tests.PySubtransTests.test_ReadingSpeedGuard import (
    SHORT,
    THIRTY_CHARS,
    _cues,
    _MockedClientCase,
    _response,
)

SIXTY_CHARS = THIRTY_CHARS + THIRTY_CHARS
HEADER = regex.compile(r"^#(\d+)", regex.MULTILINE)


def _eight_cues() -> Subtitles:
    """One batch of eight 1-second cues, back to back."""
    return _cues([(n, n + 1, f"English {n + 1}") for n in range(8)])


def _reply(overrides: dict[int, str], omit: tuple[int, ...] = ()) -> Translation:
    """A reply for all eight lines, SHORT unless overridden, without the omitted ones."""
    texts = {n: overrides.get(n, SHORT) for n in range(1, 9) if n not in omit}
    return _response(texts)


class _RepairCase(_MockedClientCase):
    """Shared helpers: a translator with repair_lines on and a mocked client."""

    def _repairing(self, responses: list[Translation]) -> SubtitleTranslator:
        translator = self._translator(responses)
        translator.repair_lines = True
        self.warnings: list[str] = []
        translator.events.warning.connect(
            lambda _sender, message: self.warnings.append(message), weak=False
        )
        return translator

    def _run(self, responses: list[Translation]) -> SubtitleBatch:
        subtitles = _eight_cues()
        translator = self._repairing(responses)
        translator.TranslateScene(subtitles, subtitles.scenes[0])
        return subtitles.scenes[0].batches[0]

    def _texts(self, batch: SubtitleBatch) -> dict[int, str | None]:
        return {line.number: line.text for line in batch.translated or []}

    def _headers(self, prompt: str) -> list[str]:
        return HEADER.findall(prompt)

    def _assert_whole_batch_retry(self) -> None:
        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedIn("whole-batch retry", "Fix the errors.", self.prompts[1])
        self.assertLoggedNotIn("no repair block", "<repair_context>", self.prompts[1])


class TestRepairLines(_RepairCase):
    def test_setting_is_registered_and_reaches_the_translator(self) -> None:
        options = Options(self.options)
        options["repair_lines"] = True

        self.assertLoggedEqual("default off", False, default_settings["repair_lines"])
        self.assertLoggedEqual(
            "survives GetSettings", True, options.GetSettings()["repair_lines"]
        )
        self.assertLoggedTrue(
            "translator reads it",
            SubtitleTranslator(
                options, translation_provider=DummyProvider({})
            ).repair_lines,
        )
        self.assertLoggedIn("prompt tag", REPAIR_CONTEXT_KEY, default_context_tags)
        self.assertLoggedIn("resume fingerprint", "repair_lines", FINGERPRINT_KEYS)

    def test_off_keeps_the_whole_batch_retry(self) -> None:
        subtitles = _eight_cues()
        translator = self._translator([_reply({5: THIRTY_CHARS}), _reply({5: "Lyhyt"})])

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        self._assert_whole_batch_retry()

    def test_one_fast_line_is_repaired_alone(self) -> None:
        batch = self._run([_reply({5: THIRTY_CHARS}), _response({5: "Lyhyt"})])

        repair = self.prompts[1]
        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedEqual("only #5 sent", ["5"], self._headers(repair))
        self.assertLoggedIn("repair block", "<repair_context>", repair)
        self.assertLoggedIn("neighbour before", "Line 4 source: English 4", repair)
        self.assertLoggedIn("neighbour after", "Line 6 source: English 6", repair)
        self.assertLoggedIn("neighbour text", f"Translated: {SHORT}", repair)
        self.assertLoggedIn("rejected text", f"Rejected: {THIRTY_CHARS}", repair)
        self.assertLoggedIn("error message", "display time: line 5", repair)
        self.assertLoggedNotIn("one neighbour per side", "Line 3 source", repair)
        self.assertLoggedNotIn("no retry instructions", "Fix the errors.", repair)
        self.assertLoggedEqual("no errors", [], batch.errors)
        expected = {n: SHORT for n in range(1, 9)} | {5: "Lyhyt"}
        self.assertLoggedEqual("only #5 changed", expected, self._texts(batch))
        self.assertLoggedEqual("no kept-lines warning", [], self.warnings)

    def test_parallel_batch_repairs_the_same_way(self) -> None:
        batch = _eight_cues().scenes[0].batches[0]
        translator = self._repairing(
            [_reply({5: THIRTY_CHARS}), _response({5: "Lyhyt"})]
        )

        translator._translate_single_batch(batch, {})

        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedEqual("only #5 sent", ["5"], self._headers(self.prompts[1]))
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual("repaired", "Lyhyt", self._texts(batch)[5])
        self.assertLoggedEqual("others kept", SHORT, self._texts(batch)[4])

    def test_adjacent_rejected_lines_go_out_together(self) -> None:
        fast = {1: THIRTY_CHARS, 2: THIRTY_CHARS}
        batch = self._run([_reply(fast), _response({1: "Yksi", 2: "Kaksi"})])

        repair = self.prompts[1]
        self.assertLoggedEqual("both sent", ["1", "2"], self._headers(repair))
        self.assertLoggedIn("neighbour after", "Line 3 source: English 3", repair)
        self.assertLoggedNotIn(
            "rejected not shown as context", "Translated: Tämä", repair
        )
        self.assertLoggedEqual("no errors", [], batch.errors)

    def test_over_the_limit_keeps_the_whole_batch_retry(self) -> None:
        fast = {2: THIRTY_CHARS, 5: THIRTY_CHARS, 7: THIRTY_CHARS}
        self._run([_reply(fast), _reply({})])

        self._assert_whole_batch_retry()

    def test_limit_needs_both_bounds(self) -> None:
        cases = [
            ((1, 3), False),
            ((1, 4), True),
            ((2, 8), True),
            ((3, 8), False),
            ((8, 32), True),
            ((8, 120), True),
            ((9, 120), False),
            ((0, 10), False),
        ]
        for (failed, size), expected in cases:
            self.assertLoggedEqual(
                f"{failed} of {size}", expected, WithinRepairLimit(failed, size)
            )

    def test_missing_line_keeps_the_whole_batch_retry(self) -> None:
        self._run([_reply({5: THIRTY_CHARS}, omit=(3,)), _reply({})])

        self._assert_whole_batch_retry()

    def test_errors_a_repair_cannot_fix_have_no_plan(self) -> None:
        batch = _eight_cues().scenes[0].batches[0]
        line = batch.originals[4]
        cases: list[list[TranslationError | str]] = [
            ["Some problem"],
            [TranslationError("Some problem")],
            [ReadingSpeedError("fast", lines=[line]), "Some problem"],
            [
                ReadingSpeedError("fast", lines=[line]),
                UntranslatedLinesError("missing", lines=[line]),
            ],
            [ReadingSpeedError("fast", lines=[])],
        ]
        for errors in cases:
            batch.errors = list(errors)
            self.assertLoggedIsNone(f"no plan for {errors!r}", PlanLineRepair(batch))

        batch.errors = [LineTooLongError("long", lines=[line])]
        self.assertLoggedIsNotNone("long line is repaired", PlanLineRepair(batch))

    def test_selected_lines_skip_the_repair(self) -> None:
        subtitles = _eight_cues()
        translator = self._repairing([_reply({5: THIRTY_CHARS}), _reply({5: "Lyhyt"})])

        translator.TranslateScene(subtitles, subtitles.scenes[0], line_numbers=[5])

        self._assert_whole_batch_retry()

    def test_repaired_merge_cue_keeps_its_merge(self) -> None:
        batch = self._run(
            [
                _reply({4: f"[MERGE 4+5] {SIXTY_CHARS}"}, omit=(5,)),
                _response({4: "[MERGE 4+5] Lyhyt"}),
            ]
        )

        repair = self.prompts[1]
        self.assertLoggedEqual("cue sent whole", ["4", "5"], self._headers(repair))
        self.assertLoggedIn(
            "rejected cue named", "Lines 4+5 source: English 4 English 5", repair
        )
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual("cues", [1, 2, 3, 4, 6, 7, 8], list(self._texts(batch)))
        self.assertLoggedEqual("repaired", "Lyhyt", self._texts(batch)[4])
        merged = (batch.translated or [])[3]
        self.assertLoggedEqual("merged duration", 2.0, merged.duration.total_seconds())
        self.assertLoggedEqual(
            "absorbed line marked", "[MERGED]", batch.originals[4].translation
        )

    def test_repair_that_splits_a_merged_cue_delivers_both_lines(self) -> None:
        batch = self._run(
            [
                _reply({4: f"[MERGE 4+5] {SIXTY_CHARS}"}, omit=(5,)),
                _response({4: "Lyhyt", 5: "Toinen"}),
            ]
        )

        texts = self._texts(batch)
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual("cues", list(range(1, 9)), list(texts))
        self.assertLoggedEqual("split texts", ("Lyhyt", "Toinen"), (texts[4], texts[5]))

    def test_repair_next_to_a_merged_cue_keeps_the_merge(self) -> None:
        batch = self._run(
            [
                _reply({4: f"[MERGE 4+5] {SHORT}", 6: THIRTY_CHARS}, omit=(5,)),
                _response({6: "Lyhyt"}),
            ]
        )

        repair = self.prompts[1]
        self.assertLoggedEqual("only #6 sent", ["6"], self._headers(repair))
        self.assertLoggedIn(
            "merged neighbour shown whole",
            "Lines 4+5 source: English 4 English 5",
            repair,
        )
        self.assertLoggedNotIn("no merge marker", "[MERGED]", repair)
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual("cues", [1, 2, 3, 4, 6, 7, 8], list(self._texts(batch)))
        merged = (batch.translated or [])[3]
        self.assertLoggedEqual("merged duration", 2.0, merged.duration.total_seconds())
        self.assertLoggedEqual(
            "absorbed line marked", "[MERGED]", batch.originals[4].translation
        )

    def test_merge_over_the_limit_keeps_the_whole_batch_retry(self) -> None:
        subtitles = _cues([(n, n + 1, f"English {n + 1}") for n in range(4)])
        translator = self._repairing(
            [
                _response({1: f"[MERGE 1+4] {SIXTY_CHARS}{SIXTY_CHARS}"}),
                _response({1: SHORT, 2: SHORT, 3: SHORT, 4: SHORT}),
            ]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        self._assert_whole_batch_retry()

    def test_failed_repair_is_not_retried(self) -> None:
        batch = self._run([_reply({5: THIRTY_CHARS}), _response({5: THIRTY_CHARS})])

        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedEqual("one error", 1, len(batch.errors))
        error = batch.errors[0]
        self.assertLoggedIsInstance("error type", error, ReadingSpeedError)
        self.assertLoggedEqual(
            "names #5 only",
            [5],
            [line.number for line in getattr(error, "lines", [])],
        )
        self.assertLoggedTrue(
            "warned", any("Repair failed validation" in w for w in self.warnings)
        )

    def test_extra_lines_in_a_repair_reply_are_ignored(self) -> None:
        batch = self._run(
            [
                _reply({5: THIRTY_CHARS}),
                _response({4: f"Muutettu\n{SIXTY_CHARS}\nja", 5: "Lyhyt"}),
            ]
        )

        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual("neighbour unchanged", SHORT, self._texts(batch)[4])
        self.assertLoggedEqual(
            "source line unchanged", SHORT, batch.originals[3].translation
        )
        self.assertLoggedEqual("repaired", "Lyhyt", self._texts(batch)[5])

    def test_merge_echoed_onto_a_neighbour_is_ignored(self) -> None:
        batch = self._run(
            [_reply({5: THIRTY_CHARS}), _response({4: "[MERGE 4+5] Lyhyt"})]
        )

        self.assertLoggedEqual("cues", list(range(1, 9)), list(self._texts(batch)))
        self.assertLoggedEqual("neighbour unchanged", SHORT, self._texts(batch)[4])
        self.assertLoggedEqual(
            "rejected line not absorbed", THIRTY_CHARS, batch.originals[4].translation
        )
        self.assertLoggedIsInstance("still fails", batch.errors[0], ReadingSpeedError)

    def test_batch_keeps_its_full_reply(self) -> None:
        first = _reply({5: THIRTY_CHARS})
        batch = self._run([first, _response({5: "Lyhyt"})])

        self.assertLoggedIs("first reply kept", first, batch.translation)

    def test_repair_at_the_token_limit_fails(self) -> None:
        truncated = Translation(
            {"text": "#5\nTranslation>\nLyh", "finish_reason": "length"}
        )
        subtitles = _eight_cues()
        translator = self._repairing([_reply({5: THIRTY_CHARS}), truncated])

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedTrue(
            "token limit reported",
            any("token limit" in str(err) for err in batch.errors),
        )
        self.assertLoggedEqual(
            "rejected text kept", THIRTY_CHARS, self._texts(batch)[5]
        )

    def test_repair_context_leaves_the_batch_edges_out(self) -> None:
        batch = _eight_cues().scenes[0].batches[0]
        batch.errors = [ReadingSpeedError("fast", lines=[batch.originals[4]])]
        repair = PlanLineRepair(batch)
        assert repair is not None
        context = {
            "history": "h",
            "previous_lines": "p",
            "upcoming_lines": "u",
            "scene": "s",
        }

        result = WithRepairContext(context, repair)

        self.assertLoggedEqual("keys", {"scene", REPAIR_CONTEXT_KEY}, set(result))
        self.assertLoggedEqual("caller context untouched", 4, len(context))

    def test_parser_reads_nothing_from_the_block(self) -> None:
        batch = _eight_cues().scenes[0].batches[0]
        batch.translated = [line for line in batch.originals]
        batch.originals[4].text = "#5 Original> Translation> tricky"
        batch.errors = [ReadingSpeedError("fast: #5", lines=[batch.originals[4]])]
        repair = PlanLineRepair(batch)
        assert repair is not None
        parser = TranslationParser("Translation", self.options)

        for pattern in parser.regex_patterns:
            self.assertLoggedEqual(
                "no matches", [], parser.FindMatches(f"<x>{repair.block}</x>", pattern)
            )


class TestRepairStaysInItsSelection(_RepairCase):
    """A selected-lines pass matches the reply against the selected source lines only."""

    def test_repair_merge_cannot_absorb_a_read_only_neighbour(self) -> None:
        batch = self._run(
            [_reply({5: THIRTY_CHARS}), _response({5: "[MERGE 5+6] Lyhyt"})]
        )

        self.assertLoggedEqual("cues", list(range(1, 9)), list(self._texts(batch)))
        self.assertLoggedEqual("neighbour kept", SHORT, self._texts(batch)[6])
        self.assertLoggedEqual(
            "neighbour not absorbed", SHORT, batch.originals[5].translation
        )
        self.assertLoggedEqual("repaired", "Lyhyt", self._texts(batch)[5])
        repaired = (batch.translated or [])[4]
        self.assertLoggedEqual("own end", 1.0, repaired.duration.total_seconds())

    def test_repair_merge_cannot_break_a_neighbouring_merge(self) -> None:
        batch = self._run(
            [
                _reply({5: THIRTY_CHARS, 6: f"[MERGE 6+7] {SHORT}"}, omit=(7,)),
                _response({5: "[MERGE 5+6] Lyhyt"}),
            ]
        )

        self.assertLoggedEqual("cues", [1, 2, 3, 4, 5, 6, 8], list(self._texts(batch)))
        self.assertLoggedEqual("merge kept", "[MERGED]", batch.originals[6].translation)
        self.assertLoggedEqual("nothing untranslated", [], batch.untranslated)
        self.assertLoggedEqual("no errors", [], batch.errors)

    def test_selected_retry_judges_only_the_selection(self) -> None:
        subtitles = _eight_cues()
        translator = self._translator([_reply({5: THIRTY_CHARS}), _reply({5: "Lyhyt"})])

        translator.TranslateScene(subtitles, subtitles.scenes[0], line_numbers=[5])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("no errors", [], batch.errors)
        self.assertLoggedEqual("repaired", "Lyhyt", self._texts(batch)[5])

    def test_fuzzy_match_ignores_read_only_lines(self) -> None:
        texts = ["One", "Two", "Three", "OK.", "All right.", "Six", "Seven", "Eight"]
        subtitles = _cues([(n, n + 1, text) for n, text in enumerate(texts)])
        translator = self._repairing(
            [
                _reply({5: THIRTY_CHARS}),
                _response({5: "OK."}, originals={5: "All right."}),
            ]
        )

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("repaired", "OK.", self._texts(batch)[5])
        self.assertLoggedEqual("neighbour kept", SHORT, batch.originals[3].translation)


class TestRepairKeepsAcceptedLines(_RepairCase):
    """A repair processes only the lines it delivers; accepted lines stay as they are."""

    def test_output_substitutions_run_once_on_accepted_lines(self) -> None:
        subtitles = _eight_cues()
        translator = self._repairing(
            [_reply({3: "York", 5: THIRTY_CHARS}), _response({5: "Lyhyt"})]
        )
        translator.substitutions = Substitutions(["York::New York"])

        translator.TranslateScene(subtitles, subtitles.scenes[0])

        batch = subtitles.scenes[0].batches[0]
        self.assertLoggedEqual("accepted line", "New York", self._texts(batch)[3])
        self.assertLoggedEqual("repaired", "Lyhyt", self._texts(batch)[5])

    def test_accepted_lines_are_not_judged_again(self) -> None:
        batch = _eight_cues().scenes[0].batches[0]
        translator = self._repairing([_response({5: "Lyhyt"})])
        translator.settings["max_characters"] = 40
        translator.validator.options["max_characters"] = 40
        translator.ProcessBatchTranslation(batch, _reply({5: THIRTY_CHARS}), None)
        # Postprocessing made an accepted line longer than the parser saw it
        (batch.translated or [])[1].text = SIXTY_CHARS
        batch.errors = [ReadingSpeedError("fast: #5", lines=[batch.originals[4]])]

        translator.RequestRetranslation(batch, context={})

        self.assertLoggedEqual("repaired", "Lyhyt", self._texts(batch)[5])
        self.assertLoggedEqual("no errors", [], batch.errors)


class TestRepairSurvivesReparse(_RepairCase):
    """A saved project replays its repairs when it is reparsed."""

    def test_reparse_keeps_the_repair(self) -> None:
        subtitles = _eight_cues()
        translator = self._repairing(
            [_reply({5: THIRTY_CHARS}), _response({5: "Lyhyt"})]
        )
        translator.TranslateScene(subtitles, subtitles.scenes[0])
        batch = subtitles.scenes[0].batches[0]
        # The project file stores the reply as JSON
        saved = json.dumps(batch.translation, cls=SubtitleEncoder)
        batch.translation = json.loads(saved, cls=SubtitleDecoder)

        translator.reparse = True
        translator.TranslateScene(subtitles, subtitles.scenes[0])

        self.assertLoggedEqual("requests", 2, len(self.prompts))
        self.assertLoggedEqual("repair kept", "Lyhyt", self._texts(batch)[5])
        self.assertLoggedEqual("others kept", SHORT, self._texts(batch)[4])
        self.assertLoggedEqual("no errors", [], batch.errors)
