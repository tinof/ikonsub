"""Tests for tools/judge_translation.py (E3.3) using synthetic SRT fixtures only."""

from __future__ import annotations

import io
import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.SettingsType import SettingsType
from PySubtrans.SubtitleError import TranslationError, TranslationImpossibleError
from PySubtrans.Translation import Translation
from PySubtrans.TranslationPrompt import TranslationPrompt
from tools import judge_translation

BASE_ENV: dict[str, str] = {
    "HOME": os.environ.get("HOME", tempfile.gettempdir()),
    "PATH": os.environ.get("PATH", ""),
}


def _ms_to_srt_time(ms: int) -> str:
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _write_srt(path: Path, cues: list[tuple[int, int, str]]) -> Path:
    blocks = [
        f"{index}\n{_ms_to_srt_time(start)} --> {_ms_to_srt_time(end)}\n{text}"
        for index, (start, end, text) in enumerate(cues, start=1)
    ]
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    return path


def _make_mock_client(
    *,
    supports_conversation: bool = True,
    supports_system_prompt: bool = True,
    supports_system_messages: bool = False,
    supports_system_messages_for_retry: bool = False,
    system_role: str = "system",
) -> MagicMock:
    client = MagicMock()
    client.supports_conversation = supports_conversation
    client.supports_system_prompt = supports_system_prompt
    client.supports_system_messages = supports_system_messages
    client.supports_system_messages_for_retry = supports_system_messages_for_retry
    client.system_role = system_role
    return client


def _extract_items_from_prompt(prompt: TranslationPrompt) -> list[dict[str, Any]]:
    user_content = prompt.messages[-1]["content"]
    start = user_content.find("[")
    return json.loads(user_content[start:])


def _score_entry(
    item_id: str,
    scores_1: dict[str, int],
    scores_2: dict[str, int],
    preference: str,
    errors: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": item_id,
        "scores": {"1": scores_1, "2": scores_2},
        "preference": preference,
        "errors": errors or [],
    }


def _all_dims(value: int) -> dict[str, int]:
    return {dim: value for dim in judge_translation.DIMENSIONS}


def _prefer_prefix_responder(
    prefix: str, captured: list[TranslationPrompt] | None = None
):
    """Build a RequestTranslation mock that prefers whichever label starts with prefix."""

    def respond(prompt: TranslationPrompt) -> Translation:
        if captured is not None:
            captured.append(prompt)
        entries: list[dict[str, Any]] = []
        for item in _extract_items_from_prompt(prompt):
            if item["versions"]["1"].startswith(prefix):
                entries.append(
                    _score_entry(item["id"], _all_dims(5), _all_dims(2), "1")
                )
            else:
                entries.append(
                    _score_entry(item["id"], _all_dims(2), _all_dims(5), "2")
                )
        return Translation({"text": json.dumps(entries)})

    return respond


class TestJudgeAlignmentAndSampling(LoggedTestCase):
    """Overlap alignment, identical-cue skipping, and deterministic seeded sampling."""

    def setUp(self) -> None:
        super().setUp()
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)

    def test_alignment_picks_most_overlapping_cue_and_skips_unaligned(self) -> None:
        source_path = _write_srt(
            self.root / "source.srt",
            [
                (1000, 3000, "First line\nsecond line."),
                (3000, 5000, "Second source cue."),
                (6000, 8000, "Overlap split cue."),
                (10000, 12000, "No overlap in A."),
            ],
        )
        a_path = _write_srt(
            self.root / "a.srt",
            [
                (1000, 5000, "Merged cue\nin A."),
                (6000, 8000, "A split line."),
            ],
        )
        b_path = _write_srt(
            self.root / "b.srt",
            [
                (1000, 3000, "B first."),
                (3000, 5000, "B second."),
                (6000, 6400, "B tiny overlap."),
                (6400, 8000, "B main overlap."),
                (10000, 12000, "B alone."),
            ],
        )

        aligned = judge_translation.align_cues(
            judge_translation.parse_subtitles(source_path),
            judge_translation.parse_subtitles(a_path),
            judge_translation.parse_subtitles(b_path),
        )

        self.assertLoggedEqual("aligned count", 3, len(aligned))
        self.assertLoggedEqual(
            "merged cue 1 A", "Merged cue / in A.", aligned[0].text_a
        )
        self.assertLoggedEqual(
            "merged cue 2 A", "Merged cue / in A.", aligned[1].text_a
        )
        self.assertLoggedEqual("previous line 1 empty", "", aligned[0].previous_line_en)
        self.assertLoggedEqual(
            "previous line 2 set",
            "First line / second line.",
            aligned[1].previous_line_en,
        )
        self.assertLoggedEqual("seconds on screen", 2.0, aligned[0].seconds_on_screen)
        self.assertLoggedEqual("max overlap in B", "B main overlap.", aligned[2].text_b)

    def test_sampling_is_deterministic_per_seed_and_varies_across_seeds(self) -> None:
        cues = [(i * 2000, i * 2000 + 1500, f"Source {i}") for i in range(1, 21)]
        source_path = _write_srt(self.root / "source.srt", cues)
        a_path = _write_srt(
            self.root / "a.srt",
            [(start, end, f"Alfa {i}") for i, (start, end, _) in enumerate(cues, 1)],
        )
        b_path = _write_srt(
            self.root / "b.srt",
            [(start, end, f"Beta {i}") for i, (start, end, _) in enumerate(cues, 1)],
        )

        aligned = judge_translation.align_cues(
            judge_translation.parse_subtitles(source_path),
            judge_translation.parse_subtitles(a_path),
            judge_translation.parse_subtitles(b_path),
        )

        sample_1a, skipped_1a = judge_translation.sample_aligned(aligned, 6, seed=1)
        sample_1b, skipped_1b = judge_translation.sample_aligned(aligned, 6, seed=1)
        sample_2, _skipped_2 = judge_translation.sample_aligned(aligned, 6, seed=42)

        ids_1a = [item.id for item in sample_1a]
        ids_1b = [item.id for item in sample_1b]
        ids_2 = [item.id for item in sample_2]

        self.assertLoggedEqual("skipped identical", 0, skipped_1a)
        self.assertLoggedEqual("skipped identical repeat", 0, skipped_1b)
        self.assertLoggedEqual("same seed same sample", ids_1a, ids_1b)
        self.assertLoggedNotIn("different seed differs", ids_1a, [ids_2])
        self.assertLoggedEqual(
            "sorted by time",
            sorted(item.start_ms for item in sample_1a),
            [item.start_ms for item in sample_1a],
        )

    def test_identical_lines_are_skipped_and_counted(self) -> None:
        cues = [
            (1000, 2000, "One."),
            (3000, 4000, "Two."),
            (5000, 6000, "Three."),
            (7000, 8000, "Four."),
        ]
        source_path = _write_srt(self.root / "source.srt", cues)
        a_path = _write_srt(
            self.root / "a.srt",
            [
                (1000, 2000, "Sama."),
                (3000, 4000, "Eri A."),
                (5000, 6000, "Sama taas."),
                (7000, 8000, "Toinen A."),
            ],
        )
        b_path = _write_srt(
            self.root / "b.srt",
            [
                (1000, 2000, "Sama."),
                (3000, 4000, "Eri B."),
                (5000, 6000, "Sama taas."),
                (7000, 8000, "Toinen B."),
            ],
        )

        aligned = judge_translation.align_cues(
            judge_translation.parse_subtitles(source_path),
            judge_translation.parse_subtitles(a_path),
            judge_translation.parse_subtitles(b_path),
        )
        sampled, identical_skipped = judge_translation.sample_aligned(
            aligned, sample_size=10, seed=1
        )

        self.assertLoggedEqual("identical skipped", 2, identical_skipped)
        self.assertLoggedEqual(
            "only differing ids sampled",
            ["line-2", "line-4"],
            [item.id for item in sampled],
        )


class TestJudgeBlindingScoringAndPrompt(LoggedTestCase):
    """Blinding, unblinding, retry/unscored handling, and client prompt formatting."""

    def setUp(self) -> None:
        super().setUp()
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)

    def _twenty_differing_blinded(
        self, seed: int = 7
    ) -> list[judge_translation.BlindedItem]:
        cues = [(i * 2000, i * 2000 + 1800, f"English line {i}") for i in range(1, 21)]
        source_path = _write_srt(self.root / "my_source_ep.srt", cues)
        a_path = _write_srt(
            self.root / "my_baseline_file.srt",
            [(s, e, f"Alfa line {i}") for i, (s, e, _) in enumerate(cues, 1)],
        )
        b_path = _write_srt(
            self.root / "my_new_candidate.srt",
            [(s, e, f"Beta line {i}") for i, (s, e, _) in enumerate(cues, 1)],
        )
        aligned = judge_translation.align_cues(
            judge_translation.parse_subtitles(source_path),
            judge_translation.parse_subtitles(a_path),
            judge_translation.parse_subtitles(b_path),
        )
        sampled, _ = judge_translation.sample_aligned(aligned, 20, seed=seed)
        return judge_translation.blind_items(sampled, seed=seed)

    def test_prompt_is_blind_and_varies_label_assignment(self) -> None:
        blinded = self._twenty_differing_blinded(seed=7)
        captured: list[TranslationPrompt] = []
        client = _make_mock_client()
        client.RequestTranslation.side_effect = _prefer_prefix_responder(
            "Alfa ", captured
        )
        rubric = judge_translation.build_rubric("Finnish")

        judge_translation.score_items(
            client, blinded, rubric, batch_size=10, show="Drama S01E01"
        )

        self.assertLoggedEqual("batches sent", 2, len(captured))
        for prompt in captured:
            combined = json.dumps(
                {
                    "system": prompt.system_prompt,
                    "messages": prompt.messages,
                    "content": prompt.content,
                },
                ensure_ascii=False,
            )
            lowered = combined.lower()
            for forbidden in (
                "my_source_ep.srt",
                "my_baseline_file.srt",
                "my_new_candidate.srt",
                "baseline",
                "new",
            ):
                self.assertLoggedNotIn(f"no {forbidden}", forbidden, lowered)
            for item in _extract_items_from_prompt(prompt):
                self.assertLoggedEqual(
                    "only numeric version labels",
                    {"1", "2"},
                    set(item["versions"]),
                )

        assignments = {tuple(sorted(item.key.items())) for item in blinded}
        self.assertLoggedEqual(
            "both label orientations used",
            {
                (("1", "A"), ("2", "B")),
                (("1", "B"), ("2", "A")),
            },
            assignments,
        )

    def test_unblinding_attributes_wins_to_a_regardless_of_label(self) -> None:
        blinded = self._twenty_differing_blinded(seed=7)
        client = _make_mock_client()
        client.RequestTranslation.side_effect = _prefer_prefix_responder("Alfa ")
        rubric = judge_translation.build_rubric("Finnish")

        raw_scores, unscored_ids = judge_translation.score_items(
            client, blinded, rubric, batch_size=10
        )
        unblinded = judge_translation.unblind_scores(blinded, raw_scores)
        summary = judge_translation.summarize_results(
            len(blinded), 0, blinded, unblinded, unscored_ids
        )

        self.assertLoggedEqual("all scored", 20, summary["scored"])
        self.assertLoggedEqual("none unscored", 0, summary["unscored"])
        self.assertLoggedEqual(
            "A wins every item",
            {"A": 20, "B": 0, "tie": 0},
            summary["preferences"],
        )
        for dim in judge_translation.DIMENSIONS:
            self.assertLoggedEqual(f"{dim} mean A", 5.0, summary["means"][dim]["A"])
            self.assertLoggedEqual(f"{dim} mean B", 2.0, summary["means"][dim]["B"])
            self.assertLoggedEqual(f"{dim} delta", 3.0, summary["means"][dim]["delta"])

    def test_malformed_reply_retries_once_then_marks_unscored_and_continues(
        self,
    ) -> None:
        blinded = self._twenty_differing_blinded(seed=3)[:4]
        client = _make_mock_client()
        batch_2_reply = json.dumps(
            [
                _score_entry(blinded[2].id, _all_dims(4), _all_dims(3), "1"),
                _score_entry(blinded[3].id, _all_dims(3), _all_dims(4), "2"),
            ]
        )
        bad_bool_reply = json.dumps(
            [
                _score_entry(
                    blinded[0].id,
                    {"meaning": True, "register": 4, "idiom": 4, "budget": 4},
                    _all_dims(4),
                    "tie",
                )
            ]
        )
        client.RequestTranslation.side_effect = [
            Translation({"text": "not json at all"}),
            Translation({"text": bad_bool_reply}),
            Translation({"text": f"Here you go:\n```json\n{batch_2_reply}\n```"}),
        ]

        raw_scores, unscored_ids = judge_translation.score_items(
            client, blinded, judge_translation.build_rubric(), batch_size=2
        )

        self.assertLoggedEqual("request calls", 3, client.RequestTranslation.call_count)
        self.assertLoggedEqual(
            "scored ids", [blinded[2].id, blinded[3].id], list(raw_scores)
        )
        self.assertLoggedEqual(
            "unscored ids", [blinded[0].id, blinded[1].id], unscored_ids
        )

    def test_partial_reply_recovers_missing_item_on_retry(self) -> None:
        blinded = self._twenty_differing_blinded(seed=5)[:2]
        client = _make_mock_client()
        first = json.dumps(
            [_score_entry(blinded[0].id, _all_dims(5), _all_dims(4), "1")]
        )
        second = json.dumps(
            [_score_entry(blinded[1].id, _all_dims(3), _all_dims(3), "tie")]
        )
        client.RequestTranslation.side_effect = [
            Translation({"text": first}),
            Translation({"text": second}),
        ]

        raw_scores, unscored_ids = judge_translation.score_items(
            client, blinded, judge_translation.build_rubric(), batch_size=2
        )

        self.assertLoggedEqual("request calls", 2, client.RequestTranslation.call_count)
        self.assertLoggedEqual("none unscored", [], unscored_ids)
        self.assertLoggedEqual(
            "both scored", [blinded[0].id, blinded[1].id], list(raw_scores)
        )

    def test_build_judge_prompt_matches_client_flags(self) -> None:
        gemini_client = _make_mock_client(
            supports_conversation=False,
            supports_system_prompt=True,
            supports_system_messages=False,
        )
        gemini_prompt = judge_translation.build_judge_prompt(
            gemini_client, "RUBRIC", "ITEMS"
        )
        self.assertLoggedEqual("gemini system", "RUBRIC", gemini_prompt.system_prompt)
        self.assertLoggedIsInstance("gemini content str", gemini_prompt.content, str)
        self.assertLoggedEqual("gemini content", "ITEMS", gemini_prompt.content)

        claude_client = _make_mock_client(
            supports_conversation=True,
            supports_system_prompt=True,
            supports_system_messages=False,
        )
        claude_prompt = judge_translation.build_judge_prompt(
            claude_client, "RUBRIC", "ITEMS"
        )
        self.assertLoggedEqual("claude system", "RUBRIC", claude_prompt.system_prompt)
        self.assertLoggedEqual(
            "claude content list",
            [{"role": "user", "content": "ITEMS"}],
            claude_prompt.content,
        )

        chat_client = _make_mock_client(
            supports_conversation=True,
            supports_system_prompt=False,
            supports_system_messages=True,
            system_role="system",
        )
        chat_prompt = judge_translation.build_judge_prompt(
            chat_client, "RUBRIC", "ITEMS"
        )
        self.assertLoggedIsNone("chat system_prompt", chat_prompt.system_prompt)
        self.assertLoggedEqual(
            "chat content messages",
            [
                {"role": "system", "content": "RUBRIC"},
                {"role": "user", "content": "ITEMS"},
            ],
            chat_prompt.content,
        )


class TestJudgeCLI(LoggedTestCase):
    """CLI argument parsing, stdout report, JSON artifact, and error paths."""

    def setUp(self) -> None:
        super().setUp()
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)

    def _run_main(self, argv: list[str]) -> tuple[int, str, str]:
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(judge_translation, "load_dotenv"),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            code = judge_translation.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_cli_help_shows_module_usage(self) -> None:
        stdout = io.StringIO()
        with (
            patch.dict(os.environ, BASE_ENV, clear=True),
            patch.object(judge_translation, "load_dotenv"),
            redirect_stdout(stdout),
            self.assertRaises(SystemExit) as raised,
        ):
            judge_translation.main(["--help"])
        self.assertLoggedEqual("exit code", 0, raised.exception.code)
        self.assertLoggedIn(
            "module invocation",
            "python -m tools.judge_translation",
            stdout.getvalue(),
        )

    def test_cli_missing_file_returns_error(self) -> None:
        missing = self.root / "missing.srt"
        present = _write_srt(self.root / "present.srt", [(1000, 2000, "Hi.")])
        code, _stdout, stderr = self._run_main(
            [str(missing), str(present), str(present), "--provider", "Gemini"]
        )
        self.assertLoggedEqual("exit code", 1, code)
        self.assertLoggedIn("stderr message", "missing.srt: not found", stderr)

    def test_cli_report_and_json_output(self) -> None:
        source_path = _write_srt(
            self.root / "src.srt",
            [
                (1000, 3000, "Same cue."),
                (4000, 6000, "Diff cue one."),
                (7000, 9000, "Diff cue two."),
            ],
        )
        a_path = _write_srt(
            self.root / "first.srt",
            [
                (1000, 3000, "Sama."),
                (4000, 6000, "Alfa yksi."),
                (7000, 9000, "Alfa kaksi."),
            ],
        )
        b_path = _write_srt(
            self.root / "second.srt",
            [
                (1000, 3000, "Sama."),
                (4000, 6000, "Beta yksi."),
                (7000, 9000, "Beta kaksi."),
            ],
        )
        out_json = self.root / "out" / "judge.json"

        client = _make_mock_client(supports_conversation=False)
        client.RequestTranslation.side_effect = _prefer_prefix_responder("Alfa ")
        provider = MagicMock()
        provider.settings = {}
        provider.selected_model = "gemini-test"
        provider.GetTranslationClient.return_value = client

        with patch.object(
            judge_translation, "init_translation_provider", return_value=provider
        ):
            code, stdout, stderr = self._run_main(
                [
                    str(source_path),
                    str(a_path),
                    str(b_path),
                    "--provider",
                    "Gemini",
                    "--sample",
                    "10",
                    "--seed",
                    "2",
                    "--batch",
                    "2",
                    "--json",
                    str(out_json),
                ]
            )

        self.assertLoggedEqual("exit code", 0, code)
        self.assertLoggedEqual("empty stderr", "", stderr)
        self.assertLoggedIn("identical skipped", "Identical skipped: 1", stdout)
        self.assertLoggedIn("scored count", "Scored: 2", stdout)
        self.assertLoggedIn("unscored count", "Unscored: 0", stdout)
        self.assertLoggedIn("delta column", "+3.00", stdout)
        self.assertLoggedIn("preferences", "A wins 2   B wins 0   Ties 0", stdout)
        self.assertLoggedIn("diff source text", "EN: Diff cue one.", stdout)
        self.assertLoggedIn("diff A text", "A:  Alfa yksi.", stdout)
        self.assertLoggedIn("diff B text", "B:  Beta yksi.", stdout)

        data = json.loads(out_json.read_text(encoding="utf-8"))
        self.assertLoggedTrue(
            "json contains required keys",
            {"items", "key", "raw_scores", "summary"}.issubset(data),
        )
        self.assertLoggedEqual("json items count", 2, len(data["items"]))
        self.assertLoggedEqual("json key count", 2, len(data["key"]))
        self.assertLoggedEqual("json raw score count", 2, len(data["raw_scores"]))
        self.assertLoggedEqual(
            "json summary preferences",
            {"A": 2, "B": 0, "tie": 0},
            data["summary"]["preferences"],
        )


class TestJudgeReviewFixes(LoggedTestCase):
    """Provider errors, unblinded notes, fallback models and per-version timing."""

    def setUp(self) -> None:
        super().setUp()
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.root = Path(self._dir.name)

    def _blinded(
        self, count: int, a_cues: list[tuple[int, int, str]] | None = None
    ) -> list[judge_translation.BlindedItem]:
        cues = [(i * 2000, i * 2000 + 1800, f"English {i}") for i in range(count)]
        source = _write_srt(self.root / "src.srt", cues)
        a_path = _write_srt(
            self.root / "a.srt",
            a_cues or [(s, e, f"Alfa {i}") for i, (s, e, _) in enumerate(cues)],
        )
        b_path = _write_srt(
            self.root / "b.srt",
            [(s, e, f"Beta {i}") for i, (s, e, _) in enumerate(cues)],
        )
        aligned = judge_translation.align_cues(
            judge_translation.parse_subtitles(source),
            judge_translation.parse_subtitles(a_path),
            judge_translation.parse_subtitles(b_path),
        )
        sampled, _ = judge_translation.sample_aligned(aligned, count, seed=3)
        return judge_translation.blind_items(sampled, seed=3)

    def test_provider_error_on_one_batch_keeps_the_other_scores(self) -> None:
        blinded = self._blinded(4)
        responder = _prefer_prefix_responder("Alfa ")
        calls: list[int] = []

        def respond(prompt: TranslationPrompt) -> Translation:
            calls.append(1)
            if len(calls) in (2, 3):
                raise TranslationError("Request was refused")
            return responder(prompt)

        client = _make_mock_client()
        client.RequestTranslation.side_effect = respond
        raw, unscored = judge_translation.score_items(
            client, blinded, "RUBRIC", batch_size=2
        )
        self.assertLoggedEqual("scored items", 2, len(raw))
        self.assertLoggedEqual("unscored items", 2, len(unscored))

    def test_impossible_error_after_first_batch_returns_scores_so_far(self) -> None:
        blinded = self._blinded(4)
        responder = _prefer_prefix_responder("Alfa ")
        calls: list[int] = []

        def respond(prompt: TranslationPrompt) -> Translation:
            calls.append(1)
            if len(calls) > 1:
                raise TranslationImpossibleError("Retries exhausted")
            return responder(prompt)

        client = _make_mock_client()
        client.RequestTranslation.side_effect = respond
        raw, unscored = judge_translation.score_items(
            client, blinded, "RUBRIC", batch_size=2
        )
        self.assertLoggedEqual("scored items", 2, len(raw))
        self.assertLoggedEqual("unscored items", 2, len(unscored))

    def test_error_notes_are_relabelled_to_a_and_b(self) -> None:
        item = judge_translation.BlindedItem(
            id="line-1",
            index=1,
            start_ms=0,
            previous_line_en="",
            line_en="Hello.",
            seconds_on_screen=2.0,
            versions={"1": "Beta", "2": "Alfa"},
            key={"1": "B", "2": "A"},
        )
        raw = {
            "line-1": _score_entry(
                "line-1",
                _all_dims(3),
                _all_dims(5),
                "2",
                ["1: awkward calque", "2: fine"],
            )
        }
        unblinded = judge_translation.unblind_scores([item], raw)
        self.assertLoggedEqual(
            "notes name A and B", ["B: awkward calque", "A: fine"], unblinded[0].errors
        )
        self.assertLoggedEqual(
            "raw notes keep labels",
            ["1: awkward calque", "2: fine"],
            raw["line-1"]["errors"],
        )

    def test_judge_client_runs_without_model_fallbacks(self) -> None:
        for provider_name in ("Claude", "Gemini"):
            provider = MagicMock()
            provider.settings = SettingsType({"fallbacks": "gemini-x"})
            provider.selected_model = "judge-model"
            with (
                patch.object(judge_translation, "init_options"),
                patch.object(
                    judge_translation,
                    "init_translation_provider",
                    return_value=provider,
                ),
            ):
                judge_translation.create_judge_client(provider_name, None, "RUBRIC")
            settings = provider.GetTranslationClient.call_args.args[0]
            self.assertLoggedFalse(
                f"{provider_name} fallbacks off", bool(settings.get("fallbacks"))
            )

    def test_each_version_gets_its_own_time_on_screen(self) -> None:
        merged_a = [(0, 3800, "Alfa yhdessä"), (4000, 5800, "Alfa 2")]
        blinded = self._blinded(3, a_cues=merged_a)
        first = next(item for item in blinded if item.id == "line-1")
        payload = json.loads(judge_translation.build_batch_user_message([first]))
        label_a = "1" if first.key["1"] == "A" else "2"
        label_b = "2" if label_a == "1" else "1"
        seconds = payload[0]["seconds_on_screen"]
        self.assertLoggedEqual("A seconds", 3.8, seconds[label_a])
        self.assertLoggedEqual("B seconds", 1.8, seconds[label_b])
