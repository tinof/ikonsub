import logging
from typing import Any

from PySubtrans.Helpers import FormatErrorMessages
from PySubtrans.Helpers.ContextHelpers import WithPreviousLines, WithUpcomingLines
from PySubtrans.Helpers.Localization import _
from PySubtrans.Helpers.RepairHelpers import (
    LineRepair,
    PlanLineRepair,
    RecordRepair,
    StoredRepairs,
    WithRepairContext,
)
from PySubtrans.Helpers.SubtitleHelpers import MergeTranslations
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.SubtitleError import TranslationError, TranslationImpossibleError
from PySubtrans.SubtitleLine import SubtitleLine
from PySubtrans.Translation import Translation
from PySubtrans.TranslationPrompt import TranslationPrompt
from PySubtrans.TranslatorBase import TranslatorBase


class BatchRetryMixin(TranslatorBase):
    """
    Asks again for a batch that failed: a retry, a repair of single lines or a split
    """

    def RequestRetranslation(
        self,
        batch: SubtitleBatch,
        line_numbers: list[int] | None = None,
        context: dict[str, str] | None = None,
    ):
        """
        Ask the client to retranslate the input and correct errors
        """
        if self.repair_lines and line_numbers is None:
            repair = PlanLineRepair(batch)
            if repair:
                self._repair_lines(batch, repair, context)
                return

        translation: Translation | None = batch.translation
        if not translation:
            raise TranslationError("No translation to retranslate")

        prompt: TranslationPrompt | None = batch.prompt
        if not prompt or not prompt.messages:
            raise TranslationError("No prompt to retranslate")

        if not self.instructions.retry_instructions:
            raise TranslationError("No retry instructions provided")

        if not translation.text:
            raise TranslationError(
                "No translation text to retranslate", translation=translation
            )

        retry_instructions = self.instructions.retry_instructions
        if retry_instructions is None:
            return

        prompt.GenerateRetryPrompt(translation.text, retry_instructions, batch.errors)

        # Let's raise the temperature a little bit
        temperature = self.client.temperature or 0.0
        retry_temperature = min(temperature + 0.1, 1.0)

        retranslation: Translation | None = self.client.RequestTranslation(
            prompt, retry_temperature
        )

        if self.aborted:
            return None

        if not isinstance(retranslation, Translation):
            raise TranslationError(
                "Retranslation is not the expected type", translation=retranslation
            )

        if retranslation.reached_token_limit:
            raise TranslationError(
                "Retranslation hit the token limit", translation=retranslation
            )

        logging.debug(
            f"Scene {batch.scene} batch {batch.number} retranslation:\n{retranslation.text}\n"
        )

        self.ProcessBatchTranslation(
            batch, retranslation, line_numbers, keep_previous=True
        )

        if batch.errors:
            self._emit_warning(
                _("Retry failed validation: {errors}").format(
                    errors=FormatErrorMessages(batch.errors)
                )
            )
        else:
            self._emit_info(_("Retry passed validation"))

    def _translate_split_batch(
        self,
        batch: SubtitleBatch,
        originals: list[SubtitleLine],
        context: dict[str, Any],
        instructions: str,
        line_numbers: list[int] | None = None,
        streaming_callback=None,
    ) -> None:
        """
        Translate a batch by splitting it into two halves at the midpoint.
        Used as a fallback when the token limit is exceeded on the first attempt.
        The first half's context feeds into the second half for natural continuity.
        """
        mid = len(originals) // 2
        if mid == 0:
            raise TranslationError(
                _(
                    "Scene {scene} batch {batch} is too small to split and still hit the token limit"
                ).format(scene=batch.scene, batch=batch.number)
            )

        logging.info(
            _("Splitting batch of {n} lines at midpoint for retranslation...").format(
                n=len(originals)
            )
        )

        first_half = originals[:mid]
        second_half = originals[mid:]

        # --- Translate first half ---
        batch_a = SubtitleBatch(
            {"scene": batch.scene, "number": batch.number, "originals": first_half}
        )
        # The lines after the first half are the second half's, not the whole batch's
        context_a = WithUpcomingLines(context, second_half, self.lookahead_lines)
        batch_a.prompt = self.client.BuildTranslationPrompt(
            self.user_prompt, instructions, first_half, context_a
        )
        cb_a = (
            self._create_streaming_callback(batch_a, line_numbers)
            if streaming_callback is not None
            else None
        )
        translation_a = self.client.RequestTranslation(
            batch_a.prompt, streaming_callback=cb_a
        )

        if translation_a and translation_a.reached_token_limit:
            raise TranslationError(
                f"The first half of scene {batch.scene} batch {batch.number} still hit the token limit",
                translation=translation_a,
            )

        if not translation_a or not translation_a.has_translation:
            raise TranslationError(
                f"Unable to translate first half of scene {batch.scene} batch {batch.number}"
            )

        self.ProcessBatchTranslation(batch_a, translation_a, line_numbers)
        self._retry_split_half(batch_a, line_numbers, context_a)

        # --- Build context from first half for second half ---
        context_b = WithPreviousLines(context, [batch_a], self.context_lines)
        if translation_a.summary:
            context_b["summary"] = translation_a.summary
        if translation_a.scene:
            context_b["scene"] = translation_a.scene

        # --- Translate second half ---
        batch_b = SubtitleBatch(
            {"scene": batch.scene, "number": batch.number, "originals": second_half}
        )
        batch_b.prompt = self.client.BuildTranslationPrompt(
            self.user_prompt, instructions, second_half, context_b
        )
        cb_b = (
            self._create_streaming_callback(batch_b, line_numbers)
            if streaming_callback is not None
            else None
        )
        translation_b = self.client.RequestTranslation(
            batch_b.prompt, streaming_callback=cb_b
        )

        if translation_b and translation_b.reached_token_limit:
            raise TranslationError(
                f"The second half of scene {batch.scene} batch {batch.number} still hit the token limit",
                translation=translation_b,
            )

        if not translation_b or not translation_b.has_translation:
            raise TranslationError(
                f"Unable to translate second half of scene {batch.scene} batch {batch.number}"
            )

        self.ProcessBatchTranslation(batch_b, translation_b, line_numbers)
        self._retry_split_half(batch_b, line_numbers, context_b)

        # --- Merge both halves back into the original batch ---
        batch._translated = MergeTranslations(batch_a.translated, batch_b.translated)
        batch.errors = batch_a.errors + batch_b.errors

        # Update context from the second half (most recent), falling back to first
        if not self.retranslate and not self.aborted:
            context["summary"] = self._get_best_summary(
                [translation_b.summary, translation_a.summary]
            )
            context["scene"] = self._get_best_summary(
                [translation_b.scene, translation_a.scene, context.get("scene")]
            )
            context["synopsis"] = (
                translation_b.synopsis
                or translation_a.synopsis
                or context.get("synopsis", "")
            )
            batch.UpdateContext(context)

    def _retry_split_half(
        self,
        half: SubtitleBatch,
        line_numbers: list[int] | None,
        context: dict[str, Any],
    ) -> None:
        """
        Retranslate a half that failed validation, as an unsplit batch would be
        """
        if not half.errors or not self.retry_on_error or self.aborted:
            return

        logging.warning(
            _(
                "Scene {scene} batch {batch} (split half) failed validation, requesting retranslation"
            ).format(scene=half.scene, batch=half.number)
        )
        self.RequestRetranslation(half, line_numbers=line_numbers, context=context)

    def _repair_lines(
        self,
        batch: SubtitleBatch,
        repair: LineRepair,
        context: dict[str, Any] | None,
    ) -> None:
        """
        Retranslate only the rejected cues of a batch, with their neighbours as context
        """
        self._emit_info(
            _("Scene {scene} batch {batch}: retranslating lines {lines}").format(
                scene=batch.scene,
                batch=batch.number,
                lines=", ".join(f"#{number}" for number in repair.failed),
            )
        )
        instructions = self.instructions.instructions
        if not instructions:
            raise TranslationImpossibleError(
                _("No instructions provided for translation")
            )

        prompt = self.client.BuildTranslationPrompt(
            self.user_prompt,
            instructions,
            repair.lines,
            WithRepairContext(context, repair),
        )
        temperature = self.client.temperature or 0.0
        reply = self.client.RequestTranslation(prompt, min(temperature + 0.1, 1.0))

        if self.aborted:
            return

        if not isinstance(reply, Translation):
            raise TranslationError(
                "Repair reply is not the expected type", translation=reply
            )

        if reply.reached_token_limit:
            raise TranslationError("Repair hit the token limit", translation=reply)

        # The batch keeps the whole first reply, with the repair stored in it: the
        # project saves both and a reparse replays them in order
        first_reply = batch.translation
        try:
            self.ProcessBatchTranslation(
                batch, reply, repair.line_numbers, keep_previous=True
            )
        finally:
            batch.translation = first_reply
        RecordRepair(first_reply, repair.line_numbers, reply)

        if batch.errors:
            self._emit_warning(
                _("Repair failed validation: {errors}").format(
                    errors=FormatErrorMessages(batch.errors)
                )
            )
        else:
            self._emit_info(_("Repair passed validation"))

    def _reparse(
        self,
        batch: SubtitleBatch,
        translation: Translation,
        line_numbers: list[int] | None,
    ) -> None:
        """Process a saved reply again, then the repairs stored with it"""
        self.ProcessBatchTranslation(batch, translation, line_numbers)
        for numbers, reply in StoredRepairs(translation):
            selected = [n for n in numbers if not line_numbers or n in line_numbers]
            if selected:
                self.ProcessBatchTranslation(batch, reply, selected, keep_previous=True)
        batch.translation = translation
