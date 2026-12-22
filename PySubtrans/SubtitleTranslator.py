import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from os import linesep
from typing import Any

from PySubtrans.Helpers import FormatErrorMessages
from PySubtrans.Helpers.ContextHelpers import (
    GetBatchContext,
    PrecomputeAllBatchContexts,
    WithPreviousLines,
    WithUpcomingLines,
)
from PySubtrans.Helpers.Localization import _
from PySubtrans.Helpers.RepairHelpers import (
    LineRepair,
    PlanLineRepair,
    RecordRepair,
    StoredRepairs,
    WithRepairContext,
)
from PySubtrans.Helpers.SubtitleHelpers import (
    AbsorbedLineNumbers,
    MergeTranslations,
    RestoreOmittedTranslations,
)
from PySubtrans.Helpers.Text import Linearise, SanitiseSummary
from PySubtrans.Instructions import DEFAULT_TASK_TYPE, Instructions
from PySubtrans.Options import Options
from PySubtrans.SettingsType import SettingsType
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
from PySubtrans.TranslationPrompt import TranslationPrompt
from PySubtrans.TranslationProvider import TranslationProvider
from PySubtrans.TranslationRequest import StreamingCallback


class SubtitleTranslator:
    """
    Processes subtitles into scenes and batches and sends them for translation
    """

    def __init__(
        self,
        settings: Options,
        translation_provider: TranslationProvider,
        resume: bool = False,
    ):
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

        settings = Options(settings)

        self.instructions: Instructions = settings.GetInstructions()
        self.task_type: str = self.instructions.task_type or DEFAULT_TASK_TYPE
        self.user_prompt: str = settings.BuildUserPrompt()

        substitutions_mode = (
            settings.get_str("substitution_mode") or Substitutions.Mode.Auto
        )
        substitutions_list = settings.get("substitutions", {})
        if not isinstance(substitutions_list, (dict, list, str)):
            logging.warning(
                _("Invalid substitutions list, must be a dictionary, list or string")
            )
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
            self.client: TranslationClient = (
                self.translation_provider.GetTranslationClient(self.settings)
            )

        except Exception as e:
            raise ProviderError(
                _("Unable to create provider client: {error}").format(error=str(e)),
                translation_provider,
            ) from e

        if not self.client:
            raise ProviderError(
                _("Unable to create translation client"), translation_provider
            )

        self.client.SetEvents(self.events)

        self.postprocessor = (
            SubtitleProcessor(settings)
            if settings.get("postprocess_translation")
            else None
        )
        self.validator = SubtitleValidator(settings)

    def StopTranslating(self):
        self.aborted = True
        self.client.AbortTranslation()

    def TranslateSubtitles(self, subtitles: Subtitles):
        """
        Translate a SubtitleFile
        """
        if not subtitles:
            raise TranslationImpossibleError(_("No subtitles to translate"))

        if subtitles.scenes and self.resume:
            self._emit_info(_("Resuming translation"))

        if not subtitles.scenes:
            raise TranslationImpossibleError(
                _("Subtitles must be batched before translation")
            )

        self._emit_info(
            _("Translating {linecount} lines in {scenecount} scenes").format(
                linecount=subtitles.linecount, scenecount=subtitles.scenecount
            )
        )

        self.events.preprocessed.send(self, scenes=subtitles.scenes)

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
                _("Successfully translated {count} lines!").format(
                    count=len(translations)
                )
            )

        if untranslated and not self.max_lines and not self.preview:
            logging.warning(
                _("Failed to translate {count} lines:").format(count=len(untranslated))
            )
            for line in untranslated:
                self._emit_info(
                    _("Untranslated > {number}. {text}").format(
                        number=line.number, text=line.text
                    )
                )

        subtitles.originals = originals
        subtitles.translated = translations

    def _translate_sequential(self, subtitles: Subtitles):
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
                    _(
                        "Failed to translate scene {scene}... stopping translation"
                    ).format(scene=scene.number)
                )
                return

    def _translate_parallel(self, subtitles: Subtitles):  # noqa: PLR0915 -- E5.10
        """
        Parallel batch translation using pre-computed source-based context.
        All batches are translated concurrently using ThreadPoolExecutor.
        """
        self._emit_info(_("Using parallel batch translation mode"))

        # Pre-compute all context from source text
        max_history_tokens = self.settings.get_int("max_context_history_tokens", 10000)
        if max_history_tokens is None:
            max_history_tokens = 10000
        all_contexts = PrecomputeAllBatchContexts(subtitles, max_history_tokens)

        # Collect all batches to translate
        batches_to_translate: list[
            tuple[SubtitleScene, SubtitleBatch, dict[str, Any]]
        ] = []

        for scene in subtitles.scenes:
            if self.resume and scene.all_translated:
                self._emit_info(
                    _("Scene {scene} already translated {linecount} lines...").format(
                        scene=scene.number, linecount=scene.linecount
                    )
                )
                continue

            for batch in scene.batches:
                if self.resume and batch.all_translated:
                    continue

                context = all_contexts.get((scene.number, batch.number), {})
                batches_to_translate.append((scene, batch, context))

        if not batches_to_translate:
            return

        self._emit_info(
            _("Translating {count} batches in parallel").format(
                count=len(batches_to_translate)
            )
        )

        # Translate batches in parallel. A TranslationImpossibleError (the provider refused
        # or retries ran out) ends the run as it does in sequential mode, instead of
        # returning a partial translation.
        impossible: TranslationImpossibleError | None = None
        with ThreadPoolExecutor(max_workers=self.max_parallel_workers) as executor:
            future_to_batch = self._submit_parallel_batches(
                executor, batches_to_translate
            )

            def cancel_pending() -> None:
                # Future.cancel, not shutdown(cancel_futures=True): a future removed from
                # the queue never notifies as_completed, so the loop below would hang.
                for pending in future_to_batch:
                    pending.cancel()

            # Process results as they complete. Every early exit cancels the queued
            # batches: leaving the with-block otherwise waits for all of them to run.
            for future in as_completed(future_to_batch):
                if self.aborted:
                    cancel_pending()
                    break

                if future.cancelled():
                    continue  # never started: a fatal error cancelled it

                scene, batch = future_to_batch[future]
                try:
                    future.result()
                    # Emit batch translated event
                    self.events.batch_translated.send(self, batch=batch)
                except TranslationImpossibleError as e:
                    batch.errors.append(e)
                    self.errors.append(e)
                    impossible = impossible or e
                    cancel_pending()
                except TranslationError as e:
                    self._emit_warning(
                        _(
                            "Error translating scene {scene} batch {batch}: {error}"
                        ).format(scene=batch.scene, batch=batch.number, error=str(e))
                    )
                    batch.errors.append(e)
                    self.errors.append(e)
                    if self.stop_on_error:
                        cancel_pending()
                        break
                except Exception as e:
                    self._emit_error(
                        _("Unexpected error translating batch {batch}: {error}").format(
                            batch=batch.number, error=str(e)
                        )
                    )
                    self.errors.append(TranslationError(str(e)))
                    if self.stop_on_error:
                        cancel_pending()
                        break

        if impossible is not None:
            raise impossible

        # Emit scene_translated events for all scenes that had batches translated
        translated_scenes = set()
        for scene, _batch, _ctx in batches_to_translate:
            if scene.number not in translated_scenes:
                self.events.scene_translated.send(self, scene=scene)
                translated_scenes.add(scene.number)

    def _submit_parallel_batches(
        self,
        executor: ThreadPoolExecutor,
        batches: list[tuple[SubtitleScene, SubtitleBatch, dict[str, Any]]],
    ) -> dict[Future[None], tuple[SubtitleScene, SubtitleBatch]]:
        """
        Queue every batch for translation.

        With parallel_warmup the first batch is sent alone, and the others follow once
        its response has started. Requests sent together cannot read each other's
        prompt-cache entry, so without it every worker of the first wave pays for a
        cache write.
        """

        def submit(
            item: tuple[SubtitleScene, SubtitleBatch, dict[str, Any]],
        ) -> tuple[Future[None], tuple[SubtitleScene, SubtitleBatch]]:
            scene, batch, context = item
            future = executor.submit(self._translate_single_batch, batch, context)
            return future, (scene, batch)

        first, owner = submit(batches[0])
        futures = {first: owner}

        if self.parallel_warmup and len(batches) > 1:
            started = self.client.response_started
            while not (first.done() or self.aborted or started.wait(0.05)):
                pass
            if first.done() and isinstance(
                first.exception(), TranslationImpossibleError
            ):
                # The provider refused or cannot be reached: the caller ends the run
                return futures

        futures.update(submit(item) for item in batches[1:])
        return futures

    def _translate_single_batch(self, batch: SubtitleBatch, context: dict[str, Any]):
        """
        Translate a single batch with pre-computed context.
        Thread-safe method for parallel translation.
        """
        if self.aborted:
            return

        originals, context = self.PreprocessBatch(batch, context)

        if not originals:
            return

        logging.debug(
            f"Translating scene {batch.scene} batch {batch.number} with {len(originals)} lines..."
        )

        # Build context
        context["batch"] = f"Scene {batch.scene} batch {batch.number}"
        if batch.summary:
            context["summary"] = batch.summary

        instructions = self.instructions.instructions
        if not instructions:
            raise TranslationImpossibleError(
                _("No instructions provided for translation")
            )

        batch.prompt = self.client.BuildTranslationPrompt(
            self.user_prompt, instructions, originals, context
        )

        if self.preview:
            return

        # For parallel mode, disable streaming to avoid complexity
        translation: Translation | None = self.client.RequestTranslation(batch.prompt)

        if translation and translation.reached_token_limit and not self.aborted:
            logging.warning(_("Hit API token limit, splitting batch and retrying..."))
            self._translate_split_batch(batch, originals, context, instructions)
            return

        if not self.aborted:
            if not translation:
                raise TranslationError(
                    f"Unable to translate scene {batch.scene} batch {batch.number}"
                )

            # Process the response
            self.ProcessBatchTranslation(batch, translation, None)

            # Consider retrying if there were errors
            if batch.errors and self.retry_on_error:
                logging.warning(
                    _(
                        "Scene {scene} batch {batch} failed validation, requesting retranslation"
                    ).format(scene=batch.scene, batch=batch.number)
                )
                self.RequestRetranslation(batch, line_numbers=None, context=context)

    def TranslateScene(
        self,
        subtitles: Subtitles,
        scene: SubtitleScene,
        batch_numbers=None,
        line_numbers=None,
    ):
        """
        Send a scene for translation
        """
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
                        _(
                            "Error translating scene {scene} batch {batch}: {error}"
                        ).format(scene=batch.scene, batch=batch.number, error=str(e))
                    )
                    batch.errors.append(e)

                if self.aborted:
                    return

                # Notify observers the batch was translated
                self.events.batch_translated.send(self, batch=batch)

                if batch.errors:
                    self._emit_warning(
                        _(
                            "Errors encountered translating scene {scene} batch {batch}"
                        ).format(scene=batch.scene, batch=batch.number)
                    )
                    scene.errors.extend(batch.errors)
                    self.errors.extend(batch.errors)
                    if self.stop_on_error:
                        return

                if self.max_lines and self.lines_processed >= self.max_lines:
                    self._emit_info(
                        _(
                            "Reached max_lines limit of ({lines} lines)... finishing"
                        ).format(lines=self.max_lines)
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
    ):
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
                _(
                    "Scene {scene} batch {batch} already translated {lines} lines..."
                ).format(scene=batch.scene, batch=batch.number, lines=batch.size)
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
            raise TranslationImpossibleError(
                _("No instructions provided for translation")
            )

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
                logging.warning(
                    _("Hit API token limit, splitting batch and retrying...")
                )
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
                self.RequestRetranslation(
                    batch, line_numbers=line_numbers, context=context
                )

            # Update the context, unless it's a retranslation pass
            if not self.retranslate and not self.aborted:
                context["summary"] = self._get_best_summary(
                    [translation.summary, batch.summary]
                )
                context["scene"] = self._get_best_summary(
                    [translation.scene, context.get("scene")]
                )
                context["synopsis"] = translation.synopsis or context.get(
                    "synopsis", ""
                )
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
        originals = [
            line for line in batch.originals if line.text and line.text.strip()
        ]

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
    ):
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
            {line.number: line.translation for line in batch.originals}
            if keep_previous
            else {}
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
        batch.errors = [
            err
            for err in parser.errors
            if isinstance(err, str) or isinstance(err, SubtitleError)
        ]
        if restored:
            unmatched = self._report_kept_lines(
                batch, unmatched, restored, len(translated), line_numbers
            )

        # Emit any warnings from the parser
        for warning in parser.warnings:
            self._emit_warning(warning)

        if batch.untranslated and not self.max_lines:
            self._emit_warning(
                _("Unable to match {count} lines with a source line").format(
                    count=len(unmatched)
                )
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
                batch._translated = self.postprocessor.PostprocessSubtitles(
                    batch.translated
                )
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
        batch.errors = [
            err for err in batch.errors if not isinstance(err, UntranslatedLinesError)
        ]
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
                if isinstance(err, SubtitleError)
                and not isinstance(err, ReadingSpeedError)
            )
        return missing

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
                        _(
                            "Summary was truncated from {original} to {truncated} characters"
                        ).format(original=len(candidate), truncated=len(sanitised))
                    )
                return sanitised

        return None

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

    def _emit_error(self, message: str):
        """Emit an error event"""
        self.events.error.send(self, message=message)

    def _emit_warning(self, message: str):
        """Emit a warning event"""
        self.events.warning.send(self, message=message)

    def _emit_info(self, message: str):
        """Emit an info event"""
        self.events.info.send(self, message=message)
