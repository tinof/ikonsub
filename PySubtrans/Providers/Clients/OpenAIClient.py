import logging
import time
from json import JSONDecodeError
from typing import Any

import httpx2
import openai

from PySubtrans.Helpers import FormatMessages
from PySubtrans.Helpers.Localization import _
from PySubtrans.Helpers.Parse import ParseDelayFromHeader
from PySubtrans.Options import SettingsType
from PySubtrans.SubtitleError import (
    TranslationError,
    TranslationImpossibleError,
    TranslationResponseError,
)
from PySubtrans.Translation import Translation
from PySubtrans.TranslationClient import TranslationClient
from PySubtrans.TranslationRequest import TranslationRequest


class OpenAIClient(TranslationClient):
    """
    Handles communication with OpenAI to request translations
    """

    def __init__(self, settings: SettingsType):
        super().__init__(settings)

        openai.api_key = self.api_key or openai.api_key

        if not openai.api_key:
            raise TranslationImpossibleError(
                _("API key must be set in .env or provided as an argument")
            )

        self._emit_info(
            _("Translating with model {model}, Using API Base: {api_base}").format(
                model=self.model or _("default"),
                api_base=self.api_base or openai.base_url,
            )
        )

        self.client: openai.OpenAI | None = None

    @property
    def api_key(self) -> str | None:
        return self.settings.get_str("api_key")

    @property
    def api_base(self) -> str | None:
        return self.settings.get_str("api_base")

    @property
    def model(self) -> str | None:
        return self.settings.get_str("model")

    @property
    def reuse_client(self) -> bool:
        return self.settings.get_bool("reuse_client", True)

    def _request_translation(
        self, request: TranslationRequest, temperature: float | None = None
    ) -> Translation | None:
        """
        Request a translation based on the provided prompt
        """
        logging.debug(f"Messages:\n{FormatMessages(request.prompt.messages)}")

        # If we're using a new client for each request, create it here
        temperature = temperature or self.temperature

        response = self._try_send_messages(request, temperature)

        translation = Translation(response) if response else None

        if translation and translation.quota_reached:
            raise TranslationImpossibleError(
                _(
                    "Account quota reached, please upgrade your plan or wait until it renews"
                )
            )

        # A translation that hit the token limit is returned, not raised:
        # SubtitleTranslator splits the batch in half and retries it

        return translation

    def _send_messages(
        self, request: TranslationRequest, temperature: float
    ) -> dict[str, Any] | None:
        """
        Communicate with the API
        """
        raise NotImplementedError

    def _abort(self) -> None:
        self.aborted = True
        if self.client:
            self.client.close()
        return super()._abort()

    def _try_send_messages(
        self, request: TranslationRequest, temperature: float
    ) -> dict[str, Any] | None:
        """
        Send a translation request with exponential backoff retries
        """
        for retry in range(self.max_retries + 1):
            if self.aborted:
                return None

            backoff_time = self.backoff_time * 2.0**retry

            try:
                return self._send_attempt(request, temperature)
            except Exception as e:
                self._handle_send_error(e, retry, backoff_time)

        if not self.aborted:
            raise TranslationImpossibleError(
                _(
                    "Failed to communicate with provider after {max_retries} retries"
                ).format(max_retries=self.max_retries)
            )
        return None

    def _send_attempt(
        self, request: TranslationRequest, temperature: float
    ) -> dict[str, Any] | None:
        """
        Ensure the SDK client is ready and perform a single send attempt
        """
        if not self.client or not self.reuse_client:
            self._create_client()

        return self._send_messages(request, temperature)

    def _handle_send_error(
        self, error: Exception, retry: int, backoff_time: float
    ) -> None:
        """
        Classify an error from a send attempt and wait, re-raise, or fail
        """
        if isinstance(error, openai.RateLimitError):
            self._handle_rate_limit_error(error)
            return

        if isinstance(error, TranslationImpossibleError):
            # Error that has no chance of success on retry
            if not self.aborted:
                raise error
            return

        retry_action = self._classify_retryable_error(error, backoff_time)
        if retry_action is None:
            raise TranslationImpossibleError(
                _("Unexpected error communicating with the provider"), error=error
            ) from error

        message, emit_event, raise_on_exhaust = retry_action
        if retry < self.max_retries and not self.aborted:
            self._wait_before_retry(message, backoff_time, emit_event=emit_event)
            return

        if raise_on_exhaust and not self.aborted:
            raise TranslationError(
                str(error) or type(error).__name__, error=error
            ) from error

    def _handle_rate_limit_error(self, error: openai.RateLimitError) -> None:
        """
        Sleep for the server-provided retry delay or fail on quota exhaustion
        """
        if self.aborted:
            return

        retry_after = error.response.headers.get(
            "x-ratelimit-reset-requests"
        ) or error.response.headers.get("Retry-After")
        if not retry_after:
            raise TranslationImpossibleError(
                _("Account quota reached, please upgrade your plan")
            ) from error

        backoff_time = ParseDelayFromHeader(retry_after)
        self._wait_before_retry(
            _("Rate limit hit, retrying in {backoff_time} seconds...").format(
                backoff_time=backoff_time
            ),
            backoff_time,
            emit_event=True,
        )

    def _classify_retryable_error(
        self, error: Exception, backoff_time: float
    ) -> tuple[str, bool, bool] | None:
        """
        Map retryable exceptions to (warning_message, emit_event, raise_on_exhaust)
        """
        if isinstance(error, TranslationResponseError):
            return (
                _(
                    "Translation response error: {error}, retrying in {backoff_time} seconds..."
                ).format(error=str(error), backoff_time=backoff_time),
                True,
                False,
            )

        if isinstance(error, openai.APITimeoutError):
            return (
                _("API Timeout, retrying in {backoff_time} seconds...").format(
                    backoff_time=backoff_time
                ),
                True,
                False,
            )

        if isinstance(error, openai.APIStatusError):
            return (
                _(
                    "API status error: {error}, retrying in {backoff_time} seconds..."
                ).format(error=str(error), backoff_time=backoff_time),
                False,
                False,
            )

        if isinstance(error, JSONDecodeError):
            return (
                _(
                    "Invalid response received, retrying in {backoff_time} seconds..."
                ).format(backoff_time=backoff_time),
                True,
                False,
            )

        if isinstance(error, (openai.APIConnectionError, httpx2.TransportError)):
            # The SDK reports a dropped stream as APIConnectionError; a raw
            # transport error can still escape outside its wrappers
            return (
                _(
                    "Connection error: {error}, retrying in {backoff_time} seconds..."
                ).format(
                    error=str(error) or type(error).__name__, backoff_time=backoff_time
                ),
                True,
                True,
            )

        if isinstance(error, TranslationError):
            # Error that is potentially recoverable
            return (
                _(
                    "Translation error: {error}, retrying in {backoff_time} seconds..."
                ).format(error=str(error), backoff_time=backoff_time),
                False,
                False,
            )

        return None

    def _wait_before_retry(
        self, message: str, backoff_time: float, *, emit_event: bool
    ) -> None:
        """
        Log or emit the retry warning and sleep before the next attempt
        """
        if emit_event:
            self._emit_warning(message)
        else:
            logging.warning(message)
        time.sleep(backoff_time)

    def _create_client(self) -> None:
        http_client: openai.DefaultHttpxClient | None = None
        proxy = self.settings.get_str("proxy")
        if proxy:
            # http(s)://, socks5:// or socks5h:// (SOCKS needs httpx2[socks])
            http_client = openai.DefaultHttpxClient(proxy=proxy)

        elif self.settings.get_bool("use_httpx"):
            if self.api_base is None:
                raise TranslationImpossibleError(
                    _("API base must be set when using httpx")
                )

            http_client = openai.DefaultHttpxClient(
                base_url=self.api_base, follow_redirects=True
            )

        self.client = openai.OpenAI(
            api_key=openai.api_key,
            base_url=self.api_base or None,
            http_client=http_client,
        )
