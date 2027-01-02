import logging
import threading
from os import linesep
from typing import Any

from PySubtrans.BatchRetry import BatchRetryMixin
from PySubtrans.Helpers.ContextHelpers import (
    FormatEpisodeContext,
    GetBatchContext,
)
from PySubtrans.Helpers.Localization import _
from PySubtrans.Helpers.SubtitleHelpers import (
    AbsorbedLineNumbers,
    MergeTranslations,
    RestoreOmittedTranslations,
)
from PySubtrans.Helpers.Text import Linearise
from PySubtrans.Instructions import DEFAULT_TASK_TYPE, Instructions
from PySubtrans.Options import Options
from PySubtrans.ParallelTranslation import ParallelTranslationMixin
from PySubtrans.SettingsType import SettingsType
from PySubtrans.StreamingUpdates import StreamingUpdatesMixin
from PySubtrans.Substitutions import Substitutions
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.SubtitleError import (
    NoProviderError,
    NoTranslationError,
    ProviderError,
    ReadingSpeedError,
    SubtitleError,
    TranslationAbortedError,
    TranslationError,
    TranslationImpossibleError,
    UntranslatedLinesError,
)
from PySubtrans.SubtitleLine import SubtitleLine
from PySubtrans.SubtitleProcessor import SubtitleProcessor
from PySubtrans.Subtitles import Subtitles
from PySubtrans.SubtitleScene import SubtitleScene, UnbatchScenes
from PySubtrans.SubtitleValidator import SubtitleValidator
from PySubtrans.Translation import Translation
from PySubtrans.TranslationClient import TranslationClient
from PySubtrans.TranslationEvents import TranslationEvents
from PySubtrans.TranslationParser import TranslationParser
from PySubtrans.TranslationProvider import TranslationProvider


class SubtitleTranslator(ParallelTranslationMixin, BatchRetryMixin, StreamingUpdatesMixin):
    """
    Processes subtitles into scenes and batches and sends them for translation
    """

    def __init__(
        self,
        settings: Options,
        translation_provider: TranslationProvider,
        resume: bool = False,
    ) -> None:
        """
        Initialise a SubtitleTranslator with translation options
        """
        self.events = TranslationEvents()
        self.lock = threading.Lock()
        self.aborted: bool = False
        self.errors: list[str | SubtitleError] = []
        self.lines_processed: int = 0

        self.max_lines = settings.get_int("max_lines")
        self.max_history = settings.get_int("max_context_summaries")
        self.context_lines = settings.get_int("context_lines") or 0
        self.lookahead_lines = settings.get_int("lookahead_lines") or 0
        self.stop_on_error = settings.get_bool("stop_on_error")
        self.retry_on_error = settings.get_bool("retry_on_error")
        self.repair_lines = settings.get_bool("repair_lines")
        # self.split_on_error = options.get('autosplit_incomplete')
        self.max_summary_length = settings.get_int("max_summary_length")
        self.retranslate = settings.get_bool("retranslate")
        self.reparse = settings.get_bool("reparse")
        self.preview = settings.get_bool("preview")
        self.resume = resume and (not self.reparse and not self.retranslate)

        # Parallel batch translation settings
        self.parallel_batches = settings.get_bool("parallel_batches", False)
        self.max_parallel_workers = settings.get_int("max_parallel_workers", 4)
        self.parallel_warmup = settings.get_bool("parallel_warmup", False)

        # The source of the whole episode ahead of every prompt, and the file it was built for
        self.episode_context = settings.get_bool("episode_context", False)
        self._episode_subtitles: Subtitles | None = None

        settings = Options(settings)

        self.instructions: Instructions = settings.GetInstructions()
        self.task_type: str = self.instructions.task_type or DEFAULT_TASK_TYPE
        self.user_prompt: str = settings.BuildUserPrompt()

        substitutions_mode = settings.get_str("substitution_mode") or Substitutions.Mode.Auto
        substitutions_list = settings.get("substitutions", {})
        if not isinstance(substitutions_list, (dict, list, str)):
            logging.warning(_("Invalid substitutions list, must be a dictionary, list or string"))
            substitutions_list = {}

        self.substitutions = Substitutions(substitutions_list, substitutions_mode)

        self.settings: SettingsType = settings.GetSettings()
        self.settings["instructions"] = self.instructions.instructions
        self.settings["retry_instructions"] = self.instructions.retry_instructions

        logging.debug(f"Translation prompt: {self.user_prompt}")

        self.translation_provider: TranslationProvider = translation_provider

        if not self.translation_provider:
            raise NoProviderError()

        try:
            self.client: TranslationClient = self.translation_provider.GetTranslationClient(
                self.settings
            )

        except Exception as e:
            raise ProviderError(
                _("Unable to create provider client: {error}").format(error=str(e)),
                translation_provider,
            ) from e

        if not self.client:
            raise ProviderError(_("Unable to create translation client"), translation_provider)

        self.client.SetEvents(self.events)

        self.postprocessor = (
            SubtitleProcessor(settings) if settings.get("postprocess_translation") else None
        )
        self.validator = SubtitleValidator(settings)

    def StopTranslating(self) -> None:
        self.aborted = True
        self.client.AbortTranslation()

    def TranslateSubtitles(self, subtitles: Subtitles) -> None:
        """
        Translate a SubtitleFile
        """
        if not subtitles:
            raise TranslationImpossibleError(_("No subtitles to translate"))

        if subtitles.scenes and self.resume:
            self._emit_info(_("Resuming translation"))

        if not subtitles.scenes:
            raise TranslationImpossibleError(_("Subtitles must be batched before translation"))

        self._emit_info(
            _("Translating {linecount} lines in {scenecount} scenes").format(
                linecount=subtitles.linecount, scenecount=subtitles.scenecount
            )
        )

        self.events.preprocessed.send(self, scenes=subtitles.scenes)

        self._prepare_episode_context(subtitles)

        # Use parallel translation if enabled
        if self.parallel_batches:
            self._translate_parallel(subtitles)
        else:
            self._translate_sequential(subtitles)

        if self.aborted:
            self._emit_info(_("Translation aborted"))
            return

        # Linearise the translated scenes
        originals, translations, untranslated = UnbatchScenes(subtitles.scenes)

        if translations:
            self._emit_info(
                _("Successfully translated {count} lines!").format(count=len(translations))
            )

        if untranslated and not self.max_lines and not self.preview:
            logging.warning(_("Failed to translate {count} lines:").format(count=len(untranslated)))
            for line in untranslated:
                self._emit_info(
                    _("Untranslated > {number}. {text}").format(number=line.number, text=line.text)
                )

        subtitles.originals = originals
        subtitles.translated = translations

    def _prepare_episode_context(self, subtitles: Subtitles) -> None:
        """
        Give the client the episode block that opens every prompt for these subtitles.

        Built once, before the first request: input substitutions edit the source lines
        batch by batch, so a block built later would differ and miss the provider's cache.
        """
        if not self.episode_context:
            return

        self._episode_subtitles = subtitles
        self.client.shared_prefix = FormatEpisodeContext(subtitles, self.substitutions)
        # A new block is not in the cache yet, so a parallel run has to warm it up again
        self.client.response_started.clear()

    def _translate_sequential(self, subtitles: Subtitles) -> None:
        """
        Traditional sequential batch translation with inter-batch context.
        """
        for scene in subtitles.scenes:
            if self.aborted:
                break

            if self.max_lines and self.lines_processed >= self.max_lines:
                break

            if self.resume and scene.all_translated:
                self._emit_info(
                    _("Scene {scene} already translated {linecount} lines...").format(
                        scene=scene.number, linecount=scene.linecount
                    )
                )
                continue

            logging.debug(f"Translating scene {scene.number} of {subtitles.scenecount}")
            batch_numbers = (
                [batch.number for batch in scene.batches if not batch.translated]
                if self.resume
                else None
            )

            self.TranslateScene(subtitles, scene, batch_numbers=batch_numbers)

            if self.errors and self.stop_on_error:
                self._emit_error(
                    _("Failed to translate scene {scene}... stopping translation").format(
                        scene=scene.number
                    )
                )
                return

    def TranslateScene(
        self,
        subtitles: Subtitles,
        scene: SubtitleScene,
        batch_numbers: list[int] | None = None,
        line_numbers: list[int] | None = None,
    ) -> None:
        """
        Send a scene for translation
        """
        if self._episode_subtitles is not subtitles:
            self._prepare_episode_context(subtitles)

        try:
            batches = (
                [batch for batch in scene.batches if batch.number in batch_numbers]
                if batch_numbers
                else scene.batches
            )
            context = {}

            for batch in batches:
                context = GetBatchContext(
                    subtitles,
                    scene.number,
                    batch.number,
                    self.max_history,
                    context_lines=self.context_lines,
                    lookahead_lines=self.lookahead_lines,
                )

                try:
                    self.TranslateBatch(batch, line_numbers, context)

                except TranslationImpossibleError:
                    # If batch has any translated lines from streaming, validate them before re-raising
                    if batch.any_translated:
                        self.validator.ValidateBatch(batch)
                    raise

                except TranslationError as e:
                    self._emit_warning(
                        _("Error translating scene {scene} batch {batch}: {error}").format(
                            scene=batch.scene, batch=batch.number, error=str(e)
                        )
                    )
                    batch.errors.append(e)

                if self.aborted:
                    return

                # Notify observers the batch was translated
                self.events.batch_translated.send(self, batch=batch)

                if batch.errors:
                    self._emit_warning(
                        _("Errors encountered translating scene {scene} batch {batch}").format(
                            scene=batch.scene, batch=batch.number
                        )
                    )
                    scene.errors.extend(batch.errors)
                    self.errors.extend(batch.errors)
                    if self.stop_on_error:
                        return

                if self.max_lines and self.lines_processed >= self.max_lines:
                    self._emit_info(
                        _("Reached max_lines limit of ({lines} lines)... finishing").format(
                            lines=self.max_lines
                        )
                    )
                    break

            # Update the scene summary based on the best available information (we hope)
            scene.summary = self._get_best_summary(
                [scene.summary, context.get("scene"), context.get("summary")]
            )

            # Notify observers the scene was translated
            self.events.scene_translated.send(self, scene=scene)

        except TranslationAbortedError, TranslationImpossibleError:
            raise

    def TranslateBatch(
        self,
        batch: SubtitleBatch,
        line_numbers: list[int] | None,
        context: dict[str, Any] | None,
    ) -> None:
        """
        Send batches of subtitles for translation, building up context.
        """
        if self.aborted:
            return

        if self.reparse and batch.translation:
            self._emit_info(
                _("Reparsing scene {scene} batch {batch} with {count} lines...").format(
                    scene=batch.scene, batch=batch.number, count=len(batch.originals)
                )
            )
            self._reparse(batch, batch.translation, line_numbers)
            return

        if self.resume and not self.retranslate and batch.all_translated:
            self._emit_info(
                _("Scene {scene} batch {batch} already translated {lines} lines...").format(
                    scene=batch.scene, batch=batch.number, lines=batch.size
                )
            )
            return

        originals, context = self.PreprocessBatch(batch, context)

        logging.debug(
            f"Translating scene {batch.scene} batch {batch.number} with {len(originals)} lines..."
        )

        # Build summaries context
        context["batch"] = f"Scene {batch.scene} batch {batch.number}"
        if batch.summary:
            context["summary"] = batch.summary

        instructions = self.instructions.instructions
        if not instructions:
            raise TranslationImpossibleError(_("No instructions provided for translation"))

        batch.prompt = self.client.BuildTranslationPrompt(
            self.user_prompt, instructions, originals, context
        )

        if self.preview:
            return

        # Ask the client to do the translation
        streaming_callback = (
            self._create_streaming_callback(batch, line_numbers)
            if self.client.enable_streaming
            else None
        )
        # Streaming writes unvalidated lines into the batch as they arrive. A response
        # that is truncated or refused must not leave them behind as a translation.
        # MergeTranslations replaces lines rather than editing them, so a shallow copy
        # is a full snapshot.
        streamed_before = list(batch.translated)

        try:
            translation: Translation | None = self.client.RequestTranslation(
                batch.prompt, streaming_callback=streaming_callback
            )

            if (translation and translation.reached_token_limit) and not self.aborted:
                logging.warning(_("Hit API token limit, splitting batch and retrying..."))
                batch._translated = streamed_before
                self._translate_split_batch(
                    batch,
                    originals,
                    context,
                    instructions,
                    line_numbers,
                    streaming_callback,
                )
                return

        except TranslationImpossibleError:
            raise

        except TranslationError:
            batch._translated = streamed_before
            raise

        if not self.aborted:
            if not translation:
                raise TranslationError(
                    f"Unable to translate scene {batch.scene} batch {batch.number}"
                )

            # Process the response
            self.ProcessBatchTranslation(batch, translation, line_numbers)

            # Consider retrying if there were errors
            if batch.errors and self.retry_on_error:
                logging.warning(
                    _(
                        "Scene {scene} batch {batch} failed validation, requesting retranslation"
                    ).format(scene=batch.scene, batch=batch.number)
                )
                self.RequestRetranslation(batch, line_numbers=line_numbers, context=context)

            # Update the context, unless it's a retranslation pass
            if not self.retranslate and not self.aborted:
                context["summary"] = self._get_best_summary([translation.summary, batch.summary])
                context["scene"] = self._get_best_summary([translation.scene, context.get("scene")])
                context["synopsis"] = translation.synopsis or context.get("synopsis", "")
                # context['names'] = translation.names or context.get('names', []) or options.get('names')
                batch.UpdateContext(context)

    def PreprocessBatch(
        self, batch: SubtitleBatch, context: dict[str, Any] | None = None
    ) -> tuple[list[SubtitleLine], dict[str, Any]]:
        """
        Preprocess the batch before translation
        """
        context = context or {}
        if batch.context and (self.retranslate or self.reparse):
            # If it's a retranslation, restore context from the batch
            for key, value in batch.context.items():
                context[key] = value

        # Apply any substitutions to the input
        replacements = batch.PerformInputSubstitutions(self.substitutions)

        if replacements:
            replaced: list[str] = [
                f"{Linearise(k)} -> {Linearise(v)}" for k, v in replacements.items()
            ]
            self._emit_info(
                _("Made substitutions in input:\n{replaced}").format(
                    replaced=linesep.join(replaced)
                )
            )
            batch.AddContext("replacements", replaced)

        # Filter out empty lines
        originals = [line for line in batch.originals if line.text and line.text.strip()]

        # Apply the max_lines limit
        with self.lock:
            line_count = (
                min(self.max_lines - self.lines_processed, len(originals))
                if self.max_lines
                else len(originals)
            )
            self.lines_processed += line_count
            if len(originals) > line_count:
                self._emit_info(_("Truncating batch to remain within max_lines"))
                originals = originals[:line_count] if line_count > 0 else []

        return originals, context

    def ProcessBatchTranslation(
        self,
        batch: SubtitleBatch,
        translation: Translation,
        line_numbers: list[int] | None,
        keep_previous: bool = False,
    ) -> None:
        """
        Attempt to extract translation from the API response.
        With keep_previous (a retry), a line the reply leaves out keeps its translation.
        """
        if not translation:
            raise NoTranslationError("No translation provided")

        if not translation.has_translation:
            raise TranslationError(
                "Translation contains no translated text", translation=translation
            )

        logging.debug(
            f"Scene {batch.scene} batch {batch.number} translation:\n{translation.text}\n"
        )

        # Apply the translation to the subtitles
        parser: TranslationParser = self.client.GetParser(self.task_type)

        # A retry of selected lines ignores the others a reply repeats, so they can
        # neither fail validation nor change their source line, and it matches the
        # reply against the selected lines only: a [MERGE] cannot reach past them and
        # an unselected line is neither missing nor a fuzzy match
        selected = line_numbers if keep_previous and line_numbers else None
        parser.ProcessTranslation(translation, line_numbers=selected)
        matching = (
            [line for line in batch.originals if line.number in selected]
            if selected
            else batch.originals
        )

        # MatchTranslations clears every line the reply leaves out; a retry restores them
        previous = (
            {line.number: line.translation for line in batch.originals} if keep_previous else {}
        )

        # Try to match the translations with the original lines
        translated, unmatched = parser.MatchTranslations(matching)

        # Assign the translated lines to the batch
        if line_numbers:
            translated = [line for line in translated if line.number in line_numbers]

        # A line that a [MERGE] in this reply absorbed loses its earlier translation
        absorbed = AbsorbedLineNumbers(batch.originals, translated)
        kept = [line for line in batch.translated or [] if line.number not in absorbed]
        batch._translated = MergeTranslations(kept, translated)
        restored = RestoreOmittedTranslations(
            batch.originals,
            previous,
            {line.number for line in unmatched},
            batch._translated,
            {line.number for line in translated},
        )

        batch.translation = translation
        batch.errors = [err for err in parser.errors if isinstance(err, (str, SubtitleError))]
        if restored:
            unmatched = self._report_kept_lines(
                batch, unmatched, restored, len(translated), line_numbers
            )

        # Emit any warnings from the parser
        for warning in parser.warnings:
            self._emit_warning(warning)

        if batch.untranslated and not self.max_lines:
            self._emit_warning(
                _("Unable to match {count} lines with a source line").format(count=len(unmatched))
            )
            batch.AddContext(
                "untranslated_lines",
                [f"{item.number}. {item.text}" for item in batch.untranslated],
            )

        # A retry processes only the lines it delivers: the lines it kept were processed
        # by their own pass, and substitutions or postprocessing need not be idempotent
        fresh = translated if keep_previous else None

        # Apply any word/phrase substitutions to the translation
        replacements = batch.PerformOutputSubstitutions(self.substitutions, fresh)

        if replacements:
            replaced = [f"{k} -> {v}" for k, v in replacements.items()]
            self._emit_info(
                _("Made substitutions in output:\n{replaced}").format(
                    replaced=linesep.join(replaced)
                )
            )

        # Perform substitutions on the output
        translation.PerformSubstitutions(self.substitutions)

        # Post-process the translation
        if self.postprocessor:
            if fresh is None:
                batch._translated = self.postprocessor.PostprocessSubtitles(batch.translated)
            else:
                numbers = {line.number for line in fresh}
                batch._translated = MergeTranslations(
                    [line for line in batch.translated if line.number not in numbers],
                    self.postprocessor.PostprocessSubtitles(
                        [line for line in batch.translated if line.number in numbers]
                    ),
                )

            self._emit_info(
                _(
                    "Scene {scene} batch {batch}: {translated} lines and {untranslated} untranslated."
                ).format(
                    scene=batch.scene,
                    batch=batch.number,
                    translated=len(batch.translated or []),
                    untranslated=len(batch.untranslated or []),
                )
            )

        # The parser validated these lines before MatchTranslations gave them the source
        # timings, so reading speed is checked here, on the text that will be delivered.
        # A pass over selected lines is judged on those lines: a retry keeps no others.
        delivered = batch.translated or []
        if line_numbers:
            delivered = [line for line in delivered if line.number in line_numbers]
        batch.errors.extend(self.validator.ValidateReadingSpeed(delivered))

        if translation.summary and translation.summary.strip():
            self._emit_info(_("Summary: {summary}").format(summary=translation.summary))

    def _report_kept_lines(
        self,
        batch: SubtitleBatch,
        unmatched: list[SubtitleLine],
        restored: list[int],
        replied: int,
        line_numbers: list[int] | None = None,
    ) -> list[SubtitleLine]:
        """
        Log the lines a retry left out but kept, name only the lines still missing, and
        validate the kept lines again: the parser validated only the reply's lines.
        A retry of selected lines keeps the others by design, so only they are logged.
        """
        expected = [n for n in restored if not line_numbers or n in line_numbers]
        if expected:
            self._emit_warning(
                _(
                    "Scene {scene} batch {batch}: the retry repeated {replied} lines; kept the earlier translation of {kept} lines"
                ).format(
                    scene=batch.scene,
                    batch=batch.number,
                    replied=replied,
                    kept=len(expected),
                )
            )
        missing = [line for line in unmatched if line.number not in restored]
        batch.errors = [err for err in batch.errors if not isinstance(err, UntranslatedLinesError)]
        if missing:
            batch.errors.append(
                UntranslatedLinesError(
                    f"No translation found for {len(missing)} lines", lines=missing
                )
            )
        # Reading speed is checked over every delivered line in ProcessBatchTranslation
        kept = [line for line in batch.translated or [] if line.number in restored]
        if kept:
            batch.errors.extend(
                err
                for err in self.validator.ValidateTranslations(kept)
                if isinstance(err, SubtitleError) and not isinstance(err, ReadingSpeedError)
            )
        return missing
