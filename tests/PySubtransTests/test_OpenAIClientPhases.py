from __future__ import annotations

from json import JSONDecodeError
from typing import Any
from unittest.mock import MagicMock, patch

import httpx2
import openai

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.Providers.Clients.OpenAIClient import OpenAIClient
from PySubtrans.SettingsType import SettingsType
from PySubtrans.SubtitleError import (
    TranslationError,
    TranslationImpossibleError,
    TranslationResponseError,
)
from PySubtrans.TranslationEvents import TranslationEvents
from PySubtrans.TranslationPrompt import TranslationPrompt
from PySubtrans.TranslationRequest import TranslationRequest

REQUEST = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
SLEEP = "PySubtrans.Providers.Clients.OpenAIClient.time.sleep"
LOG_WARNING = "PySubtrans.Providers.Clients.OpenAIClient.logging.warning"


def _settings(
    *,
    max_retries: int = 2,
    backoff_time: float = 2.0,
    reuse_client: bool = True,
) -> SettingsType:
    return SettingsType(
        {
            "api_key": "sk-test",
            "instructions": "Verify retry phases.",
            "model": "gpt-test",
            "max_retries": max_retries,
            "backoff_time": backoff_time,
            "reuse_client": reuse_client,
        }
    )


def _make_request() -> TranslationRequest:
    prompt = TranslationPrompt("Translate this", True)
    prompt.content = [{"role": "user", "content": "1. Hello"}]
    prompt.system_prompt = "Translate."
    return TranslationRequest(prompt)


def _rate_limit_error(headers: dict[str, str] | None = None) -> openai.RateLimitError:
    response = httpx2.Response(
        status_code=429,
        headers=headers or {},
        request=REQUEST,
    )
    return openai.RateLimitError("rate limited", response=response, body=None)


def _status_error(status_code: int = 500) -> openai.APIStatusError:
    response = httpx2.Response(status_code=status_code, request=REQUEST)
    return openai.APIStatusError("server error", response=response, body=None)


class _StubOpenAIClient(OpenAIClient):
    """Test double that drives OpenAIClient._try_send_messages without network calls."""

    def __init__(self, settings: SettingsType, outcomes: list[Any]) -> None:
        super().__init__(settings)
        self._outcomes = list(outcomes)
        self.send_calls: int = 0
        self.create_client_calls: int = 0
        self.emitted_warnings: list[str] = []
        events = TranslationEvents()
        events.warning.connect(
            lambda _sender, message: self.emitted_warnings.append(message),
            weak=False,
        )
        self.SetEvents(events)

    def _create_client(self) -> None:
        self.create_client_calls += 1
        self.client = MagicMock()

    def _send_messages(
        self, request: TranslationRequest, temperature: float
    ) -> dict[str, Any] | None:
        _ = request, temperature
        self.send_calls += 1
        outcome: Any = self._outcomes.pop(0)
        if callable(outcome):
            resolved: Any = outcome(self)
            outcome = resolved
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class OpenAIClientPhasesTests(LoggedTestCase):
    """Characterize retry, logging, sleep, client reuse, and abort paths."""

    def _run_try_send(
        self,
        outcomes: list[Any],
        *,
        max_retries: int = 2,
        backoff_time: float = 2.0,
        reuse_client: bool = True,
        aborted_initially: bool = False,
    ) -> tuple[
        dict[str, Any] | None,
        _StubOpenAIClient,
        list[float],
        list[str],
    ]:
        client = _StubOpenAIClient(
            _settings(
                max_retries=max_retries,
                backoff_time=backoff_time,
                reuse_client=reuse_client,
            ),
            outcomes,
        )
        if aborted_initially:
            client.aborted = True
        with patch(SLEEP) as sleep_mock, patch(LOG_WARNING) as log_mock:
            result = client._try_send_messages(_make_request(), temperature=0.3)
        sleeps = [call.args[0] for call in sleep_mock.call_args_list]
        logged_warnings = [str(call.args[0]) for call in log_mock.call_args_list]
        return result, client, sleeps, logged_warnings

    def _run_try_send_raising(
        self,
        outcomes: list[Any],
        expected_error: type[BaseException],
        *,
        max_retries: int = 2,
        backoff_time: float = 2.0,
        reuse_client: bool = True,
    ) -> tuple[BaseException, _StubOpenAIClient, list[float], list[str]]:
        client = _StubOpenAIClient(
            _settings(
                max_retries=max_retries,
                backoff_time=backoff_time,
                reuse_client=reuse_client,
            ),
            outcomes,
        )
        with (
            patch(SLEEP) as sleep_mock,
            patch(LOG_WARNING) as log_mock,
            self.assertRaises(expected_error) as raised,
        ):
            client._try_send_messages(_make_request(), temperature=0.3)
        sleeps = [call.args[0] for call in sleep_mock.call_args_list]
        logged_warnings = [str(call.args[0]) for call in log_mock.call_args_list]
        return raised.exception, client, sleeps, logged_warnings

    def test_translation_response_error_retries_then_succeeds(self) -> None:
        """TranslationResponseError emits warnings and retries with backoff."""
        expected = {"text": "Moi"}
        result, client, sleeps, logged = self._run_try_send(
            [
                TranslationResponseError("bad response 1", response=None),
                TranslationResponseError("bad response 2", response=None),
                expected,
            ]
        )
        self.assertLoggedEqual("result", expected, result)
        self.assertLoggedEqual("send calls", 3, client.send_calls)
        self.assertLoggedEqual("sleeps", [2.0, 4.0], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual(
            "emitted warnings",
            [
                "Translation response error: bad response 1, retrying in 2.0 seconds...",
                "Translation response error: bad response 2, retrying in 4.0 seconds...",
            ],
            client.emitted_warnings,
        )

    def test_translation_response_error_exhausted_raises_impossible(self) -> None:
        """Exhausting TranslationResponseError sleeps only max_retries times."""
        exc, client, sleeps, logged = self._run_try_send_raising(
            [
                TranslationResponseError("err 1", response=None),
                TranslationResponseError("err 2", response=None),
                TranslationResponseError("err 3", response=None),
            ],
            TranslationImpossibleError,
        )
        self.assertLoggedEqual(
            "error message",
            "Failed to communicate with provider after 2 retries",
            str(exc),
        )
        self.assertLoggedEqual("send calls", 3, client.send_calls)
        self.assertLoggedEqual("sleeps", [2.0, 4.0], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual("emitted count", 2, len(client.emitted_warnings))

    def test_rate_limit_prefers_reset_requests_header(self) -> None:
        """x-ratelimit-reset-requests takes precedence over Retry-After."""
        expected = {"text": "Moi"}
        err = _rate_limit_error(
            {"x-ratelimit-reset-requests": "3s", "Retry-After": "9s"}
        )
        result, client, sleeps, logged = self._run_try_send([err, expected])
        self.assertLoggedEqual("result", expected, result)
        self.assertLoggedEqual("send calls", 2, client.send_calls)
        self.assertLoggedEqual("sleeps", [3.0], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual(
            "emitted warnings",
            ["Rate limit hit, retrying in 3.0 seconds..."],
            client.emitted_warnings,
        )

    def test_rate_limit_retry_after_sleeps_on_final_attempt(self) -> None:
        """RateLimitError with Retry-After still warns and sleeps on final try."""
        err = _rate_limit_error({"Retry-After": "1500ms"})
        exc, client, sleeps, logged = self._run_try_send_raising(
            [err, err, err],
            TranslationImpossibleError,
        )
        self.assertLoggedEqual(
            "error message",
            "Failed to communicate with provider after 2 retries",
            str(exc),
        )
        self.assertLoggedEqual("send calls", 3, client.send_calls)
        self.assertLoggedEqual("sleeps", [1.5, 1.5, 1.5], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual(
            "emitted warnings",
            [
                "Rate limit hit, retrying in 1.5 seconds...",
                "Rate limit hit, retrying in 1.5 seconds...",
                "Rate limit hit, retrying in 1.5 seconds...",
            ],
            client.emitted_warnings,
        )

    def test_rate_limit_without_headers_raises_quota_error(self) -> None:
        """RateLimitError without retry headers raises quota error immediately."""
        err = _rate_limit_error()
        exc, client, sleeps, logged = self._run_try_send_raising(
            [err], TranslationImpossibleError
        )
        self.assertLoggedEqual(
            "error message",
            "Account quota reached, please upgrade your plan",
            str(exc),
        )
        self.assertLoggedTrue("cause preserved", exc.__cause__ is err)
        self.assertLoggedEqual("send calls", 1, client.send_calls)
        self.assertLoggedEqual("sleeps", [], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)

    def test_api_timeout_error_retries_and_exhausts_as_impossible(self) -> None:
        """APITimeoutError emits warnings and exhausts as TranslationImpossibleError."""
        timeout_err = openai.APITimeoutError(request=REQUEST)
        exc, client, sleeps, logged = self._run_try_send_raising(
            [timeout_err, timeout_err, timeout_err],
            TranslationImpossibleError,
        )
        self.assertLoggedEqual(
            "error message",
            "Failed to communicate with provider after 2 retries",
            str(exc),
        )
        self.assertLoggedEqual("send calls", 3, client.send_calls)
        self.assertLoggedEqual("sleeps", [2.0, 4.0], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual(
            "emitted warnings",
            [
                "API Timeout, retrying in 2.0 seconds...",
                "API Timeout, retrying in 4.0 seconds...",
            ],
            client.emitted_warnings,
        )

    def test_api_status_error_uses_logging_warning(self) -> None:
        """APIStatusError retries with logging.warning, not _emit_warning."""
        status_err = _status_error(500)
        exc, client, sleeps, logged = self._run_try_send_raising(
            [status_err, status_err, status_err],
            TranslationImpossibleError,
        )
        self.assertLoggedEqual(
            "error message",
            "Failed to communicate with provider after 2 retries",
            str(exc),
        )
        self.assertLoggedEqual("send calls", 3, client.send_calls)
        self.assertLoggedEqual("sleeps", [2.0, 4.0], sleeps)
        self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)
        self.assertLoggedEqual(
            "logged warnings",
            [
                f"API status error: {status_err}, retrying in 2.0 seconds...",
                f"API status error: {status_err}, retrying in 4.0 seconds...",
            ],
            logged,
        )

    def test_json_decode_error_retries_with_emit_warning(self) -> None:
        """JSONDecodeError emits warnings and exhausts as TranslationImpossibleError."""
        decode_err = JSONDecodeError("bad json", "{", 1)
        exc, client, sleeps, logged = self._run_try_send_raising(
            [decode_err, decode_err, decode_err],
            TranslationImpossibleError,
        )
        self.assertLoggedEqual(
            "error message",
            "Failed to communicate with provider after 2 retries",
            str(exc),
        )
        self.assertLoggedEqual("send calls", 3, client.send_calls)
        self.assertLoggedEqual("sleeps", [2.0, 4.0], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual(
            "emitted warnings",
            [
                "Invalid response received, retrying in 2.0 seconds...",
                "Invalid response received, retrying in 4.0 seconds...",
            ],
            client.emitted_warnings,
        )

    def test_translation_impossible_error_reraises_when_not_aborted(self) -> None:
        """TranslationImpossibleError is re-raised directly without sleeping."""
        original = TranslationImpossibleError("cannot continue")
        exc, client, sleeps, logged = self._run_try_send_raising(
            [original], TranslationImpossibleError
        )
        self.assertLoggedTrue("same exception instance", exc is original)
        self.assertLoggedEqual("send calls", 1, client.send_calls)
        self.assertLoggedEqual("sleeps", [], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)

    def test_translation_impossible_error_returns_none_when_aborted(self) -> None:
        """TranslationImpossibleError after abort returns None without raising."""

        def abort_and_raise(stub: _StubOpenAIClient) -> None:
            stub.aborted = True
            raise TranslationImpossibleError("cannot continue")

        result, client, sleeps, logged = self._run_try_send([abort_and_raise])
        self.assertLoggedIsNone("result", result)
        self.assertLoggedEqual("send calls", 1, client.send_calls)
        self.assertLoggedEqual("sleeps", [], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)

    def test_translation_error_uses_logging_warning(self) -> None:
        """Plain TranslationError retries with logging.warning, not _emit_warning."""
        trans_err = TranslationError("transient failure")
        exc, client, sleeps, logged = self._run_try_send_raising(
            [trans_err, trans_err, trans_err],
            TranslationImpossibleError,
        )
        self.assertLoggedEqual(
            "error message",
            "Failed to communicate with provider after 2 retries",
            str(exc),
        )
        self.assertLoggedEqual("send calls", 3, client.send_calls)
        self.assertLoggedEqual("sleeps", [2.0, 4.0], sleeps)
        self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)
        self.assertLoggedEqual(
            "logged warnings",
            [
                "Translation error: transient failure, retrying in 2.0 seconds...",
                "Translation error: transient failure, retrying in 4.0 seconds...",
            ],
            logged,
        )

    def test_unexpected_exception_wraps_even_when_aborted(self) -> None:
        """Unexpected exceptions raise TranslationImpossibleError even if aborted."""
        boom = RuntimeError("boom")
        for should_abort in (False, True):
            with self.subTest(aborted=should_abort):

                def raise_boom(
                    stub: _StubOpenAIClient, abort_flag: bool = should_abort
                ) -> None:
                    if abort_flag:
                        stub.aborted = True
                    raise boom

                exc, client, sleeps, logged = self._run_try_send_raising(
                    [raise_boom], TranslationImpossibleError
                )
                self.assertLoggedEqual(
                    "wrapped message",
                    "Unexpected error communicating with the provider",
                    getattr(exc, "message", None),
                )
                self.assertLoggedTrue("cause preserved", exc.__cause__ is boom)
                self.assertLoggedEqual("send calls", 1, client.send_calls)
                self.assertLoggedEqual("sleeps", [], sleeps)
                self.assertLoggedEqual("logged warnings", [], logged)
                self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)

    def test_reuse_client_controls_create_client_calls(self) -> None:
        """reuse_client=True creates once; reuse_client=False creates per attempt."""
        expected = {"text": "Moi"}
        _, reused, _, _ = self._run_try_send(
            [TranslationResponseError("retry", response=None), expected],
            reuse_client=True,
        )
        _, fresh, _, _ = self._run_try_send(
            [TranslationResponseError("retry", response=None), expected],
            reuse_client=False,
        )
        self.assertLoggedEqual("reused create calls", 1, reused.create_client_calls)
        self.assertLoggedEqual("fresh create calls", 2, fresh.create_client_calls)

    def test_aborted_initially_skips_client_and_send(self) -> None:
        """When already aborted, _try_send_messages returns None immediately."""
        result, client, sleeps, logged = self._run_try_send(
            [{"text": "unreachable"}],
            aborted_initially=True,
        )
        self.assertLoggedIsNone("result", result)
        self.assertLoggedEqual("create calls", 0, client.create_client_calls)
        self.assertLoggedEqual("send calls", 0, client.send_calls)
        self.assertLoggedEqual("sleeps", [], sleeps)
        self.assertLoggedEqual("logged warnings", [], logged)
        self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)

    def test_abort_during_retryable_or_rate_limit_error_returns_none(self) -> None:
        """Aborting during an attempt suppresses retry sleeps and errors."""

        def abort_with_connection(stub: _StubOpenAIClient) -> None:
            stub.aborted = True
            raise openai.APIConnectionError(request=REQUEST)

        def abort_with_rate_limit(stub: _StubOpenAIClient) -> None:
            stub.aborted = True
            raise _rate_limit_error()

        for label, handler in (
            ("connection", abort_with_connection),
            ("rate_limit", abort_with_rate_limit),
        ):
            with self.subTest(error=label):
                result, client, sleeps, logged = self._run_try_send([handler])
                self.assertLoggedIsNone("result", result)
                self.assertLoggedEqual("send calls", 1, client.send_calls)
                self.assertLoggedEqual("sleeps", [], sleeps)
                self.assertLoggedEqual("logged warnings", [], logged)
                self.assertLoggedEqual("emitted warnings", [], client.emitted_warnings)
