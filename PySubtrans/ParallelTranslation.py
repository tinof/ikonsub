import logging
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from typing import Any

from PySubtrans.Helpers.ContextHelpers import PrecomputeAllBatchContexts
from PySubtrans.Helpers.Localization import _
from PySubtrans.SubtitleBatch import SubtitleBatch
from PySubtrans.SubtitleError import TranslationError, TranslationImpossibleError
from PySubtrans.Subtitles import Subtitles
from PySubtrans.SubtitleScene import SubtitleScene
from PySubtrans.Translation import Translation
from PySubtrans.TranslatorBase import TranslatorBase


class ParallelTranslationMixin(TranslatorBase):
    """
    Translates the batches of a file concurrently, with context from the source text
    """

    def _translate_parallel(self, subtitles: Subtitles) -> None:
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

        batches_to_translate = self._collect_pending_batches(subtitles, all_contexts)
        if not batches_to_translate:
            return

        self._emit_info(
            _("Translating {count} batches in parallel").format(count=len(batches_to_translate))
        )

        self._run_parallel_batches(batches_to_translate)
        self._emit_translated_scenes(batches_to_translate)

    def _collect_pending_batches(
        self,
        subtitles: Subtitles,
        all_contexts: dict[tuple[int, int], dict[str, Any]],
    ) -> list[tuple[SubtitleScene, SubtitleBatch, dict[str, Any]]]:
        """Collect untranslated batches and look up their pre-computed context."""
        batches_to_translate: list[tuple[SubtitleScene, SubtitleBatch, dict[str, Any]]] = []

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

        return batches_to_translate

    def _run_parallel_batches(
        self,
        batches_to_translate: list[tuple[SubtitleScene, SubtitleBatch, dict[str, Any]]],
    ) -> None:
        """Execute batches in a thread pool and raise any fatal provider error."""
        # Translate batches in parallel. A TranslationImpossibleError (the provider refused
        # or retries ran out) ends the run as it does in sequential mode, instead of
        # returning a partial translation.
        impossible: TranslationImpossibleError | None = None
        with ThreadPoolExecutor(max_workers=self.max_parallel_workers) as executor:
            future_to_batch = self._submit_parallel_batches(executor, batches_to_translate)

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

                _scene, batch = future_to_batch[future]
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
                        _("Error translating scene {scene} batch {batch}: {error}").format(
                            scene=batch.scene, batch=batch.number, error=str(e)
                        )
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

    def _emit_translated_scenes(
        self,
        batches_to_translate: list[tuple[SubtitleScene, SubtitleBatch, dict[str, Any]]],
    ) -> None:
        """Emit scene_translated events once per scene in batch order."""
        # Emit scene_translated events for all scenes that had batches translated
        translated_scenes: set[int] = set()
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

        With parallel_warmup or episode_context the first batch is sent alone, and the
        others follow once its response has started. Requests sent together cannot read
        each other's prompt-cache entry, so without it every worker of the first wave
        pays for a cache write. Only the Claude client signals the start of a response;
        for the others it is the end of the first request, because Google does not say
        that its cache can be read earlier.
        """

        def submit(
            item: tuple[SubtitleScene, SubtitleBatch, dict[str, Any]],
        ) -> tuple[Future[None], tuple[SubtitleScene, SubtitleBatch]]:
            scene, batch, context = item
            future = executor.submit(self._translate_single_batch, batch, context)
            return future, (scene, batch)

        first, owner = submit(batches[0])
        futures = {first: owner}

        if (self.parallel_warmup or self.episode_context) and len(batches) > 1:
            started = self.client.response_started
            while not (first.done() or self.aborted or started.wait(0.05)):
                pass
            if first.done() and isinstance(first.exception(), TranslationImpossibleError):
                # The provider refused or cannot be reached: the caller ends the run
                return futures

        futures.update(submit(item) for item in batches[1:])
        return futures

    def _translate_single_batch(self, batch: SubtitleBatch, context: dict[str, Any]) -> None:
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

        if self.episode_context:
            # The episode block already holds these lines. Dropped here and not earlier: a
            # retranslation restores the history an earlier run saved on the batch.
            context.pop("history", None)

        # Build context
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
