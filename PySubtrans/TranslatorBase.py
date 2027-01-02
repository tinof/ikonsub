from abc import ABC, abstractmethod
from typing import Any

from PySubtrans.Helpers.Localization import _
from PySubtrans.Helpers.Text import SanitiseSummary
from PySubtrans.Instructions import Instructions
from PySubtrans.SettingsType import SettingsType
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.SubtitleError import SubtitleError
from PySubtrans.SubtitleLine import SubtitleLine
from PySubtrans.Translation import Translation
from PySubtrans.TranslationClient import TranslationClient
from PySubtrans.TranslationEvents import TranslationEvents
from PySubtrans.TranslationRequest import StreamingCallback


class TranslatorBase(ABC):
    """
    State and methods that SubtitleTranslator shares with its mixins.

    SubtitleTranslator sets the attributes in its constructor. The abstract methods
    are the calls that one module makes to a method defined in another.
    """

    events: TranslationEvents
    aborted: bool
    errors: list[str | SubtitleError]
    client: TranslationClient
    settings: SettingsType
    instructions: Instructions
    task_type: str
    user_prompt: str
    context_lines: int
    lookahead_lines: int
    max_summary_length: int | None
    max_parallel_workers: int | None
    parallel_warmup: bool
    episode_context: bool
    preview: bool
    repair_lines: bool
    resume: bool
    retranslate: bool
    retry_on_error: bool
    stop_on_error: bool

    @abstractmethod
    def PreprocessBatch(
        self, batch: SubtitleBatch, context: dict[str, Any] | None = None
    ) -> tuple[list[SubtitleLine], dict[str, Any]]:
        """Preprocess the batch before translation"""

    @abstractmethod
    def ProcessBatchTranslation(
        self,
        batch: SubtitleBatch,
        translation: Translation,
        line_numbers: list[int] | None,
        keep_previous: bool = False,
    ) -> None:
        """Attempt to extract translation from the API response"""

    @abstractmethod
    def RequestRetranslation(
        self,
        batch: SubtitleBatch,
        line_numbers: list[int] | None = None,
        context: dict[str, str] | None = None,
    ) -> None:
        """Ask the client to retranslate the input and correct errors"""

    @abstractmethod
    def _translate_split_batch(
        self,
        batch: SubtitleBatch,
        originals: list[SubtitleLine],
        context: dict[str, Any],
        instructions: str,
        line_numbers: list[int] | None = None,
        streaming_callback: StreamingCallback = None,
    ) -> None:
        """Translate a batch by splitting it into two halves at the midpoint"""

    @abstractmethod
    def _create_streaming_callback(
        self, batch: SubtitleBatch, line_numbers: list[int] | None
    ) -> StreamingCallback:
        """Create a streaming callback that processes partial translations"""

    def _get_best_summary(self, candidates: list[str | None]) -> str | None:
        """
        Generate a summary of the translated subtitles
        """
        movie_name: str | None = self.settings.get_str("movie_name", None)
        movie_name = str(movie_name).strip() if movie_name else None
        max_length: int | None = self.max_summary_length

        for candidate in candidates:
            if candidate is None:
                continue

            sanitised = SanitiseSummary(candidate, movie_name, max_length)
            if sanitised:
                if len(sanitised) < len(candidate):
                    self._emit_info(
                        _("Summary was truncated from {original} to {truncated} characters").format(
                            original=len(candidate), truncated=len(sanitised)
                        )
                    )
                return sanitised

        return None

    def _emit_error(self, message: str) -> None:
        """Emit an error event"""
        self.events.error.send(self, message=message)

    def _emit_warning(self, message: str) -> None:
        """Emit a warning event"""
        self.events.warning.send(self, message=message)

    def _emit_info(self, message: str) -> None:
        """Emit an info event"""
        self.events.info.send(self, message=message)
