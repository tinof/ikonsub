"""The Claude client signals response_started when the stream begins, not at its text."""

import json
from collections.abc import Iterator
from typing import Any

import anthropic
import httpx2

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.Providers.Clients.AnthropicClient import AnthropicClient
from PySubtrans.SettingsType import SettingsType
from PySubtrans.TranslationPrompt import TranslationPrompt
from PySubtrans.TranslationRequest import TranslationRequest


def _sse(event: dict[str, Any]) -> bytes:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()


def _delta(index: int, delta: dict[str, Any]) -> bytes:
    return _sse({"type": "content_block_delta", "index": index, "delta": delta})


def _block(index: int, block: dict[str, Any]) -> bytes:
    return _sse({"type": "content_block_start", "index": index, "content_block": block})


class TestAnthropicResponseStarted(LoggedTestCase):
    def _run(self, model: str) -> tuple[AnthropicClient, list[bool], str | None]:
        """
        Send one request through the real SDK. Returns the client, the signal's state
        while the model still thinks, and the translated text.
        """
        client = AnthropicClient(
            SettingsType(
                {
                    "api_key": "sk-ant-test",
                    "instructions": "Verify the response signal.",
                    "model": model,
                    "max_retries": 0,
                }
            )
        )
        during_thinking: list[bool] = []

        def body() -> Iterator[bytes]:
            message = {
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            }
            yield _sse({"type": "message_start", "message": message})
            yield _block(0, {"type": "thinking", "thinking": "", "signature": ""})
            yield _delta(0, {"type": "thinking_delta", "thinking": "Hmm"})
            during_thinking.append(client.response_started.is_set())
            yield _delta(0, {"type": "signature_delta", "signature": "sig"})
            yield _sse({"type": "content_block_stop", "index": 0})
            yield _block(1, {"type": "text", "text": ""})
            yield _delta(1, {"type": "text_delta", "text": "#1\nHei "})
            yield _delta(1, {"type": "text_delta", "text": "maailma"})
            yield _sse({"type": "content_block_stop", "index": 1})
            yield _sse(
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 5},
                }
            )
            yield _sse({"type": "message_stop"})

        def handle(_request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200, headers={"content-type": "text/event-stream"}, content=body()
            )

        client.client = anthropic.Anthropic(
            api_key="sk-ant-test",
            max_retries=0,
            http_client=httpx2.Client(transport=httpx2.MockTransport(handle)),
        )
        prompt = TranslationPrompt("Translate this", True)
        prompt.system_prompt = "Translate."
        prompt.content = [{"role": "user", "content": "#1 Hello world"}]
        translation = client._request_translation(TranslationRequest(prompt))
        return client, during_thinking, translation.text if translation else None

    def test_signal_comes_before_the_first_text(self) -> None:
        """Thinking precedes the text, and the other batches need not wait for it."""
        for model in ("claude-haiku-5-5", "claude-opus-5-5"):
            with self.subTest(model=model):
                _client, during_thinking, text = self._run(model)
                self.assertLoggedEqual("set while thinking", [True], during_thinking)
                self.assertLoggedEqual("text complete", "#1\nHei maailma", text)
