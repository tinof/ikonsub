from __future__ import annotations

import os
from unittest.mock import patch

from google.genai.types import HarmBlockThreshold, HarmCategory, HttpOptions

from PySubtrans.Helpers.TestCases import LoggedTestCase
from PySubtrans.Providers.Clients.GeminiClient import GeminiClient
from PySubtrans.Providers.Provider_Gemini import GeminiProvider
from PySubtrans.SettingsType import SettingsType


class GeminiApiVersionTests(LoggedTestCase):
    """Validate default API version and safety settings for Gemini clients."""

    def test_api_key_client_uses_default_api_version_and_keeps_timeout(self) -> None:
        """API-key GeminiClient passes no api_version override and preserves timeout."""
        settings = SettingsType(
            {
                "instructions": "Verify API version.",
                "model": "gemini-helium",
                "api_key": "test-key",
                "request_timeout": 120.0,
            }
        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "PySubtrans.Providers.Clients.GeminiClient.genai.Client"
            ) as mock_client,
        ):
            client = GeminiClient(settings)
            client._create_client()

        self.assertLoggedEqual("call_count", 1, mock_client.call_count)
        call_kwargs = mock_client.call_args.kwargs
        self.assertLoggedEqual("api_key", "test-key", call_kwargs["api_key"])
        http_options = call_kwargs["http_options"]
        self.assertLoggedIsInstance("http_options", http_options, HttpOptions)
        assert isinstance(http_options, HttpOptions)
        self.assertLoggedIsNone("api_version", http_options.api_version)
        self.assertLoggedEqual("timeout", 120000, http_options.timeout)

    def test_safety_settings_omit_civic_integrity(self) -> None:
        """GeminiClient omits HARM_CATEGORY_CIVIC_INTEGRITY and keeps the other four."""
        settings = SettingsType(
            {
                "instructions": "Verify safety settings.",
                "model": "gemini-helium",
                "api_key": "test-key",
            }
        )
        with patch.dict(os.environ, {}, clear=True):
            client = GeminiClient(settings)

        categories = [setting.category for setting in client.safety_settings]
        thresholds = [setting.threshold for setting in client.safety_settings]

        self.assertLoggedNotIn(
            "civic_integrity_absent",
            HarmCategory.HARM_CATEGORY_CIVIC_INTEGRITY,
            categories,
        )
        self.assertLoggedSequenceEqual(
            "categories",
            [
                HarmCategory.HARM_CATEGORY_HARASSMENT,
                HarmCategory.HARM_CATEGORY_HATE_SPEECH,
                HarmCategory.HARM_CATEGORY_SEXUALLY_EXPLICIT,
                HarmCategory.HARM_CATEGORY_DANGEROUS_CONTENT,
            ],
            categories,
        )
        self.assertLoggedSequenceEqual(
            "thresholds",
            [HarmBlockThreshold.OFF] * 4,
            thresholds,
        )

    def test_provider_api_key_client_uses_default_api_version(self) -> None:
        """API-key GeminiProvider._create_client passes no http_options api_version."""
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("PySubtrans.Providers.Provider_Gemini.genai.Client") as mock_client,
        ):
            provider = GeminiProvider(SettingsType({"api_key": "test-key"}))
            provider._create_client()

        self.assertLoggedEqual("call_count", 1, mock_client.call_count)
        call_kwargs = mock_client.call_args.kwargs
        self.assertLoggedEqual("api_key", "test-key", call_kwargs["api_key"])
        self.assertLoggedNotIn("http_options_absent", "http_options", call_kwargs)

    def test_vertex_client_passes_vertex_arguments(self) -> None:
        """Vertex GeminiClient._create_client still passes vertexai, project, location."""
        settings = SettingsType(
            {
                "instructions": "Verify Vertex client.",
                "model": "gemini-helium",
                "use_vertex": True,
                "vertex_project": "my-project",
                "vertex_location": "global",
                "request_timeout": 90.0,
            }
        )
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "PySubtrans.Providers.Clients.GeminiClient.genai.Client"
            ) as mock_client,
        ):
            client = GeminiClient(settings)
            client._create_client()

        self.assertLoggedEqual("call_count", 1, mock_client.call_count)
        call_kwargs = mock_client.call_args.kwargs
        self.assertLoggedIs("vertexai", True, call_kwargs["vertexai"])
        self.assertLoggedEqual("project", "my-project", call_kwargs["project"])
        self.assertLoggedEqual("location", "global", call_kwargs["location"])
        http_options = call_kwargs["http_options"]
        self.assertLoggedIsInstance("http_options", http_options, HttpOptions)
        assert isinstance(http_options, HttpOptions)
        self.assertLoggedIsNone("api_version", http_options.api_version)
        self.assertLoggedEqual("timeout", 90000, http_options.timeout)
