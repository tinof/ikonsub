import logging

from PySubtrans.Helpers.SubtitleHelpers import MergeTranslations
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.Translation import Translation
from PySubtrans.TranslationRequest import StreamingCallback
from PySubtrans.TranslatorBase import TranslatorBase


class StreamingUpdatesMixin(TranslatorBase):
    """
    Shows a streamed response in the batch while it arrives
    """

    def _create_streaming_callback(
        self, batch: SubtitleBatch, line_numbers: list[int] | None
    ) -> StreamingCallback:
        """
        Create a streaming callback that processes partial translations and emits batch_updated events
        """

        def streaming_callback(partial_translation: Translation):
            if self.aborted or not partial_translation:
                return

            try:
                # Process the partial translation (without validation)
                self._process_partial_translation(
                    batch, partial_translation, line_numbers
                )

                # Emit batch_updated event with the updated batch
                self.events.batch_updated.send(self, batch=batch)

            except Exception as e:
                logging.warning(
                    f"Error processing streaming update for scene {batch.scene} batch {batch.number}: {e}"
                )

        return streaming_callback

    def _process_partial_translation(
        self,
        batch: SubtitleBatch,
        translation: Translation,
        line_numbers: list[int] | None,
    ):
        """
        Process a partial translation without validation (streaming updates only)
        """
        if not translation or not translation.has_translation:
            return

        parser = self.client.GetParser(self.task_type)
        try:
            parser.ProcessTranslation(translation, validate=False)

            translated, _ = parser.MatchTranslations(batch.originals)

            if line_numbers:
                translated = [
                    line for line in translated if line.number in line_numbers
                ]

            # Merge with existing translations. Only a sequential run streams, and it
            # merges on the translating thread, so this needs no SubtitleEditor lock.
            batch.translated = MergeTranslations(batch.translated or [], translated)

            # Note: We don't set errors for partial translations to avoid false validation failures

        except Exception:
            pass
