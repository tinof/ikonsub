# ikonsub Roadmap Log

Closed roadmap steps go here as `## <date>: <ID> <title> (PR #<n>)`, with the step's text and its gate
evidence. Open work is in [`ROADMAP.md`](../ROADMAP.md).

## 2027-01-02: E5.5 Split translate_srt_file by phase (PR #104)

- [E5.5][desk] Split `translate_srt_file` (176 statements, `scripts/transubs.py:100`) by phase. Its
  batch-size rules differ from `_resolve_batch_sizes` for parallel runs outside large-context mode
  (Gemini 180 or 220 lines and OpenAI 100, not 150), so calling that helper changes behaviour. Gate:
  `make check && make test`, behaviour unchanged. Needs: E5.3.
- Resolution: `translate_srt_file` calls `_resolve_run_settings`, `_build_translation_settings`,
  `_print_configuration`, `_use_proofread_instructions`, `_prepare_project` and `_translate_project`.
  The batch-size, rate-limit and Vertex rules are in `scripts/transubs_helpers.py`, apart from
  `_resolve_batch_sizes`: `transubs` keeps its larger parallel batches and never lowers an explicit
  `MIN_BATCH_SIZE`. The `PLR0915` marker is gone.
- Evidence: `make check`: 758 passed, six tests new. Old and new code gave identical settings,
  environment, console output and errors in 15,876 combinations of provider, model and environment
  variables. No live run. Plan check Gemini 4 Neon: concerns, applied. Cold review CodeRabbit, Codex
  and Gemini 4 Neon: LGTM.

## 2027-01-02: F8.7 The whole episode as shared context (PR #101)

- [F8.7][desk] Send the whole episode's source once as a shared prefix before the per-batch text,
  behind an `episode_context` setting (default off, in `Options.default_settings` and the resume
  fingerprint). It replaces `<history>` in a parallel batch, and the first batch goes ahead on Gemini
  too, so the others can read the cache. The block explains itself, so `instructions_fi.txt` stays
  unchanged. Files: `PySubtrans/Helpers/ContextHelpers.py`, `PySubtrans/TranslationPrompt.py`,
  `PySubtrans/Options.py`, `PySubtrans/TranslationResume.py`, `PySubtrans/ParallelTranslation.py` and
  the Claude and Gemini clients. Gate: mocked-client tests that the prefix is identical in every
  batch, that the parser takes no line from it and that default prompts are unchanged;
  `make check && make test`.
- Resolution: `EPISODE_CONTEXT=true` (`episode_context`, default off) opens every request with an
  `<episode>` block that holds every source line. It is built once per run and kept on the client, so
  batches, retries, split halves and line repairs share it. Claude gets a second cache breakpoint on it.
  The Gemini client needed no change: its content starts with the block.
- For F8.8: on Gemini the other batches wait for the end of the first answer, because Google does not
  say that its cache can be read earlier. That adds the time of one batch. The first batch goes ahead
  even with `PARALLEL_WARMUP=0`.
- Evidence: `tests/PySubtransTests/test_EpisodeContext.py` (19 tests, mocked clients) covers the same
  prefix in every batch, no parser match in it and unchanged default prompts. `make check`: 752 passed.
  No live run. Built by Claude; cold reviews: CodeRabbit and Codex raised F1 (a test read the shell's
  setting), Codex F2 (a parallel retranslation restored `<history>`) and F3 (a timed test), all FIXED;
  the Neon extra pass said LGTM.

## 2027-01-02: Quality baseline ends as a priority (owner decision)

- **Decided 2027-01-02 (owner):** priority 2, Quality baseline, ends. Not taken: keep it open for later
  quality tools. Maintainability, Translation quality, and Throughput and release move up one number.
- Its gate was: `tools/` compares a new translation with the baseline in one command. That is
  `tools/subtitle_metrics.py --baseline` (E3.2), on the baselines of E3.4.

### E3: Translation-quality baseline (moved from the roadmap)

- **Status:** Done; the reference episodes, the metrics comparison, the blind judge and the baselines on
  Sonnet 5.6 and Gemini Helium are in the log (E3.1 to E3.4).

## 2027-01-02: E2.3 The first release, 0.1.0 (PR #99)

- [E2.3][owner] Tag `0.1.0` and add a `## Release` section to `.claude/workflow.md`. Gate:
  `uv tool list` shows the tagged version. Needs: E2.2, E3.4.
- Resolution: `CHANGELOG.md` has a `0.1.0` section with highlights, upgrade notes and the E3.4 numbers.
  `## Release` in `.claude/workflow.md` holds the version rules. The tag is `v0.1.0`, on the merge
  commit of PR #99, because the build ignores a tag without the `v`.
- Evidence: with the tag in a throwaway clone, `uv tool install` from it and `uv tool list` showed
  `ikonsub v0.1.0`, and `PySubtrans.__version__` was `0.1.0`. `make check`: 733 passed. Built by Claude;
  cold reviews: CodeRabbit LGTM; Codex raised F1 (baseline file names in the public log), FIXED.

### E2: Versioning and a changelog (moved from the roadmap)

- **Status:** Open; the package reports its installed version and `CHANGELOG.md` is started
  (E2.1, E2.2, in the log); the `0.1.0` tag waits for the owner (E2.3).
- **Decided 2026-11-17 (owner):** the first ikonsub release is `0.1.0`.
- **Decided 2026-11-26 (owner):** the resume fingerprint (`PySubtrans/TranslationResume.py:205`)
  takes the package version, so a `.resume.json` from older code reruns in full after an upgrade. Not
  taken: the pinned settings version.
- **Decided 2026-11-17 (owner):** the settings-file version gets its own constant, pinned at
  `v1.5.6` in `PySubtrans/Options.py` (`default_settings["version"]`, the check at `:248-251`), so a
  saved `v1.5.6` file never looks newer than a `0.x` release. Not taken: settings follow the package
  version.
- **Decided 2027-01-02 (owner):** the `0.1.0` tag waits for the E3.4 baselines, so the first release
  has measured quality numbers in its changelog. Not taken: tag now.

## 2027-01-02: E3.4 Baselines on the current models (PR #98)

- [E3.4][live] Translate both reference episodes on `main` with Sonnet 5.6 low and with Gemini
  Helium low (title and description from `context.json`), so a comparison measures the change and
  not the model or the guard. Record the share of batches the guard retries, also on Gemini's
  150-line batches (from F8.6). Gate: one `.fi.srt` per episode and model beside the `## Material`
  baselines, with their `subtitle_metrics`, cost and retries in the log. Needs: D6.1.
- **Decided 2027-01-02 (owner):** E3.4 runs as an agent run: four translations (two episodes, two
  models) on `main`, stopped at $5 in total. Not taken: the owner runs it; not this week.
- Resolution: both reference episodes translated on `main` at 3a7d947 with Sonnet 5.6 low and Gemini
  Helium low, with the title and description from `context.json` and the default settings of
  `transubs`. One run per arm, in the add-on container, $2.70 of the approved $5 in total.

| Episode, model | seconds | requests | batches retried | output tokens | cost | cues | > 15 cps | > 17 cps | > 20 cps | max cps |
|---|---|---|---|---|---|---|---|---|---|---|
| Episode 1, Sonnet 5.6 low | 94 | 19 | 1 of 18 (6%) | 45,481 | $0.64 | 803 | 25.5% | 10.5% | 3.7% | 25.4 |
| Episode 1, Helium low | 52 | 10 | 2 of 8 (25%) | 41,406 | $0.48 | 806 | 21.6% | 9.3% | 4.2% | 27.4 |
| Episode 2, Sonnet 5.6 low | 128 | 24 | 8 of 16 (50%) | 66,250 | $0.94 | 785 | 22.9% | 11.2% | 3.8% | 25.3 |
| Episode 2, Helium low | 74 | 14 | 5 of 9 (56%) | 53,096 | $0.64 | 791 | 26.5% | 14.8% | 5.9% | 24.3 |

- Output tokens include thinking, which is 47 to 48% of them on Helium. Costs are list prices from the
  add-on's `costs.py`. Episode 2 on Sonnet read a cache that the episode 1 run had written.
- Guard: all 16 retries were for reading speed (25 cps). Thirteen passed and three failed again on one
  line each. No reply was cut off and no request got a 429.
- On Sonnet the guard sent 542 lines again for 10 rejected ones. On Helium, whose largest batches had
  145 and 137 lines, it sent 728 again for 49; three episode 2 batches had 11 to 17 rejected lines
  each. F9.2 measures the repair of single lines.
- The earlier baselines do not hold the final F7.1 instructions, as E3.1 says. Episode 2 has 31.3% of
  its cues over 17 cps and cost $0.41, which is the draft F7.1 rejected (its final run: 24.2%, $0.467).
  F7.1 never ran its final wording on episode 1. Compare new runs with the new baselines.
- Evidence: one Finnish file per episode and model with its token usage, the logs and the runner with
  the cost stop, in the host's reference folder; its readme lists them. Metrics:
  `tools/subtitle_metrics.py`.
- **Decided 2027-01-02 (owner):** the new baseline files are listed only in the host's reference folder.
  Not taken: name them in the contract's `## Material`.
- Not run: a blind judge, and a second run per arm to show the spread. `make check`: 733 passed. Built
  by Claude; cold review Gemini Helium: LGTM, two notes.

## 2027-01-02: E4.2 Other languages keep the source timings (steering)

- **Decided 2027-01-02 (owner):** `SubtitleProcessor.PostprocessSubtitles` gets no minimum cue
  durations and no overlap repair. No run has shown a problem, and changed timings can drift from the
  audio. Not taken: timing fixes for every language. E4 has no step left.

### E4: Orphan TODOs (moved from the roadmap)

- **Status:** Partial; the four TODO comments are settled (E4.1, in the log). Open: whether subtitles
  in other languages get timing fixes (E4.2).
- [E4.2][owner] Decide whether `SubtitleProcessor.PostprocessSubtitles` should enforce minimum cue
  durations and repair overlapping cues. Only Finnish output gets timing fixes today, from
  `fix-finnish-subs`; other languages keep the source timings. Gate: the decision is recorded here,
  with a code step when the answer is yes.

## 2027-01-01: E5.16 Split judge_translation.py (PR #90)

- [E5.16][desk][batch] Split `tools/judge_translation.py` (824 lines, limit 800) as a pure move of its
  report functions into a new `tools/judge_report.py`. Gate: `make check && make test`, and
  `uv run python tools/check_pure_move.py --base origin/main` exits 0.
- Resolution: `summarize_results`, `_format_mean_cell` and `format_report` moved to `tools/judge_report.py`
  with the constants and dataclasses they need, so that the new file imports nothing back.
  `tools/judge_translation.py` has 666 lines.
- Evidence: `check_pure_move.py --base origin/main` exits 0 (42 statements on both sides), and the
  `--help` text is identical. `make check && make test`: 729 passed. Built by Gemini (Orca,
  Orchestrator); cold review Opus: LGTM, no findings.

## 2027-01-01: E6.1 Current default models in the examples (PR #89)

- [E6.1][desk][batch] Name the current default models in the examples of `PySubtrans/README.md`,
  `PySubtrans/__init__.py` (docstrings), `scripts/batch_translate.py` (docstring) and
  `development-ideas.md`. Gate: `rg 'gemini-2\.5|gemini-3\.1-flash|gpt-5-mini'` on those four files
  finds nothing, and `make check && make test`.
- Resolution: the Gemini examples name `gemini-helium` and the OpenAI examples `gpt-6-luna`, also in the
  README sentence on 150-line batches. Only Markdown and docstrings changed.
- Evidence: the `rg` over the four files finds nothing; `make check && make test`: 729 passed. No
  example ran against a live provider, and the 150-line remark was not measured on Helium. Built by
  Claude (batch); cold review Opus: LGTM, no findings.

### E6: Examples name old models (moved from the roadmap)

- **Status:** Open; found in the 2027-01-01 roadmap assessment.
- The library examples still name `gemini-2.5-flash`, `gemini-3.1-flash-lite` and `gpt-5-mini`, while
  the defaults in `PySubtrans/MKV/Config.py` are `gemini-helium`, `gpt-6-luna` and `claude-haiku-5-5`.

## 2027-01-01: The plan moves to the current models (roadmap assessment)

- **Decided 2027-01-01 (owner):** the measurement and context steps move from Sonnet 5.5 and Opus 5.5
  to the models in use. E3.4 makes new baselines on Sonnet 5.6 low and Gemini Helium low. F8.7 and
  F8.8, the whole episode as shared cached context, replace F8.4 and F8.5. F8.6 folds into E3.4.
- **Decided 2027-01-01 (owner):** structured output (F1) is a no-go. Every guard retry recorded in the
  kept Opus 5.5 and Sonnet 5.5 runs was for reading speed, and the last 14 ikonsub runs in the
  add-on's cost database (2026-12-12 to 2026-12-31) finished. Reopen it when replies fail to parse.
- **Decided 2027-01-01 (owner):** D7.2 closes without the rerun. Digger (tt31450459) was translated on
  2026-12-20 with Gemini Helium, after D7.1. The failed run used Sonnet 5.5, so that case was not
  repeated and its cause stays unproven.
- The note that Vertex is off is gone: the cost database holds 7 finished Gemini runs on Vertex from
  2026-12-19 and 2026-12-20. No later Gemini run was checked.

### Steps replaced in F8

- [F8.4][desk] Parallel context from the last N and the next M source lines across scene edges,
  behind two settings whose default keeps today's history. Gate: `DummyProvider` tests for both
  settings and unchanged default prompts; `make check && make test`.
- [F8.5][owner][live][reassess] Measure F8.4 on Claude and on Gemini (input tokens,
  `subtitle_metrics`, judge) and set each default. Gate: the measurement in the log. Needs: F8.4.
- [F8.6][owner][live] `subtitle_metrics` before and after F8.2 on one Gemini reference episode: F8.2
  rewrote the `<history>` sentence in `instructions_fi.txt` for both providers, and the guard's retry
  rate on 150-line Gemini batches is unmeasured. Moved out of F8.2's gate (owner, 2026-12-02), because
  Vertex is off; it runs on a working Vertex project or a Gemini API key. Gate: the measurement in
  the log.

### F1: Structured output instead of regex parsing (moved from the roadmap)

- **Status:** Open; from `development-ideas.md` idea 1.
- `TranslationParser` extracts line numbers and text with regex patterns that the Finnish pipeline
  depends on (`AGENTS.md`, "Timing annotations and the parser are a matched pair").
- [F1.1][desk] Write `docs/structured-output.md`: the response schema per provider (Gemini
  `response_schema`, OpenAI Responses `json_schema`, Claude), how `[MERGE N+M]`, timing annotations
  and `names` map onto it, the fallback to `TranslationParser`, and the measurement plan. Gate: the
  doc merged, `make check`.
- [F1.6][owner][reassess] Decide go or no-go on structured output from `docs/structured-output.md`.
  Gate: the decision in the log. Needs: F1.1.
- [F1.2][desk] Implement it for Gemini behind a `structured_output` setting (default off, registered in
  `Options.default_settings`). Gate: unit tests with a mocked Gemini client, including `[MERGE N+M]`
  and the fallback to `TranslationParser`. Needs: F1.6.
- [F1.3][desk] Extend it to OpenAI and Claude, still default off. Gate: the same unit tests per
  provider. Needs: F1.2.
- [F1.4][owner][live] Measure Gemini structured output on a reference episode. Gate: `subtitle_metrics`
  with a cue-count delta of 0 and CPS no worse than the regex path, in the log. Needs: F1.2.
- [F1.5][owner][live][reassess] Measure OpenAI and Claude the same way, and decide the default per
  provider. Gate: the measurements and the decision in the log. Needs: F1.3, F1.4.

### D7: A retry that repeats only some lines fails the run (moved from the roadmap)

- **Status:** Partial; a partial retry keeps the lines it skipped (D7.1, in the log). Open: D7.2, a
  live rerun of the Digger run that failed this way, to show whether this bug was its cause.
- `TranslationParser.MatchTranslations` clears every source line the reply leaves out
  (`PySubtrans/TranslationParser.py:259`). On a validation retry that answers only the fixed lines,
  `batch.translated` still holds the first pass, but `batch.untranslated` reads the cleared lines and
  `_check_translation_complete` (`scripts/pipeline_helpers.py:234`) fails the run.
- [D7.2][owner][live] Rerun Digger (tt31450459) from the add-on with its `transubs` output kept. Gate:
  the run completes; whether it logs `kept the earlier translation` goes in the log. Needs: D7.1.

## 2027-01-01: E5.10 Split _translate_parallel (PR #87)

- [E5.10][desk][batch] Split `SubtitleTranslator._translate_parallel` (55 statements,
  `PySubtrans/ParallelTranslation.py:20`) by phase. Gate: `make check && make test`, behaviour
  unchanged. Needs: E5.4.
- Resolution: `_translate_parallel` calls `_collect_pending_batches`, `_run_parallel_batches` and
  `_emit_translated_scenes`; the statements moved unchanged and the `PLR0915` marker is gone. A first
  commit adds `tests/PySubtransTests/test_ParallelTranslation.py` for the paths no test covered.
- Evidence: the six new tests pass on the code before and after the split. `make check` and
  `make test`: 729 passed. Built by Gemini through Orca. Cold review Claude Opus: LGTM, with one P2
  note on the abort test in the PR.

## 2027-01-01: E5.4 Split SubtitleTranslator.py into mixin classes (PR #86)

- [E5.4][desk] Split `PySubtrans/SubtitleTranslator.py` (1281 lines, limit 800) by moving method
  groups into mixin classes in new modules, with a normal review (not a move step). Gate:
  `make check && make test`, behaviour unchanged, and every file at most 800 lines. Needs: E5.14.
- **Decided 2026-12-21 (owner):** E5.4 splits `SubtitleTranslator.py` into mixin classes with a
  normal review and leaves `move-steps`. Not taken: helper functions, or exempting the file.
- Resolution: `SubtitleTranslator` inherits from `ParallelTranslationMixin`, `BatchRetryMixin` and
  `StreamingUpdatesMixin`, each in its own module over the abstract `TranslatorBase`. `__init__`,
  `PreprocessBatch`, `ProcessBatchTranslation` and `_report_kept_lines` stay in `SubtitleTranslator.py`,
  because they carry the Finnish readability contract. The Tier 2 question for the new modules is E5.17.
- Evidence: a comparison of every method with `main` finds all 23 identical. The five files have 680,
  315, 226, 122 and 72 lines. `make check` and `make test`: 723 passed. Plan check Gemini 4 Neon: OK. Cold
  review CodeRabbit and Codex: LGTM.

## 2026-12-31: E1.5 Remove the temperature setting (PR #85)

- [E1.5][desk] Remove `LLM_TEMPERATURE`, `GEMINI_TEMPERATURE` and `OPENAI_TEMPERATURE`, and send no
  temperature to Gemini. A value that is not a number ends the run today, because the Gemini and OpenAI
  providers parse it unguarded. Gate: a test per provider that fails before the change, no temperature in
  a Gemini request, and `make check && make test`.
- Resolution: `scripts/pipeline_helpers.py` no longer holds `_resolve_temperature` or its constants, the
  Gemini and OpenAI providers read no temperature variable, and `GeminiClient` sends no temperature to
  any target. The generic `temperature` setting stays for `ChatGPTClient`. E1.2's pattern
  `GEMINI_3_MODEL_PATTERN` is gone too, because only the temperature policy used it.
- Evidence: three new tests in `test_SharedPipelineHelpers.py` and `test_GeminiClientRetry.py` fail on
  b2b80ea: one on the mistyped value (`ValueError`, for Gemini and OpenAI) and two on a temperature
  that is still sent. `make check` and `make test`: 723 passed. Cold review CodeRabbit and Codex: LGTM.

### E1: One copy of the exsubs/transubs pipeline code (moved from the roadmap)

- **Status:** Done; the helpers (E1.1), the readability values (E1.2) and the batch-size defaults (E1.4)
  are shared and the guide says so (E1.3). The temperature setting is removed (E1.5).
- **Decided 2026-12-31 (owner):** remove the setting. Not taken: use a valid `LLM_TEMPERATURE` when the
  provider's value is not a number, because Claude rejects a temperature, Gemini 3.5 and later ignore it
  and GPT reasoning models do not accept it.

## 2026-12-31: E1.4 Define the Gemini batch-size defaults once (PR #84)

- [E1.4][desk] Define the Gemini, Flash and parallel batch-size defaults once: `scripts/transubs.py:86-97`
  repeats `scripts/pipeline_helpers.py:40-60`. Gate: the settings each script passes to
  `init_options` unchanged, and one definition of each (`rg -c`).
- Resolution: `scripts/pipeline_helpers.py` holds the Gemini, Flash, large-context and parallel
  defaults; `transubs` imports them. The rules that choose between them stay separate, because the
  scripts differ for parallel runs outside large-context mode (noted in E5.5).
- Evidence: the settings both scripts pass to `init_options`, captured before and after for 1,080
  combinations of script, model and environment, are identical; `rg -c` finds one definition of each.
  1 new test in `test_CliPipeline.py`; `make check` and `make test`, run as parallel parts, 725 passed.
  Cold review CodeRabbit and Codex: LGTM.

## 2026-12-31: E1.3 Name the single definition in the agent guide (PR #83)

- [E1.3][desk] Update the `AGENTS.md` wording ("change both or neither") to name the single
  definition. Gate: `make check`, and the wording matches the code. Needs: E1.2.
- Resolution: `CLAUDE.md` (`AGENTS.md` is a symlink to it) names `scripts/pipeline_helpers.py` as the
  one place for `GEMINI_3_MODEL_PATTERN`, `_resolve_temperature` and `READABILITY_SETTINGS`, and no
  longer says that both scripts carry the values. No rule or value changed.
- Evidence: `rg -c` finds one definition of each; `make check && make test` 724 passed. Cold review
  CodeRabbit and Codex: LGTM.

## 2026-12-22: E1.2 Define the shared pipeline values once (PR #80)

- [E1.2][desk] Define `GEMINI_3_MODEL_PATTERN`, the temperature policy and the Finnish pipeline values
  once, in code only. Gate: the same settings test, and one definition of each (`rg -c`). Needs: E1.1.
- Resolution: `scripts/pipeline_helpers.py` holds the pattern, `_resolve_temperature` and
  `READABILITY_SETTINGS`; `exsubs` and `transubs` import them. The line length and target reading speed
  in the prompt settings now come from the `FINNISH_FIXER_*` constants. `merge_line_duration` stays in
  `exsubs` only, because `transubs` never set it.
- Evidence: the settings both scripts pass to `init_options`, captured before and after for 11
  environments and 3 providers (66 sets), are identical; `rg -c` finds one definition of each value.
  3 new tests in `test_SharedPipelineHelpers.py`; `make check && make test` 724 passed. Cold review
  Codex: LGTM. CodeRabbit raised one P1, deferred to E1.5: the same test fails on `main` at fa336c8.

## 2026-12-22: E4.1 Fix or ticket the orphan TODOs (PR #79)

- [E4.1][desk] Fix each TODO with a test, or delete it and add a roadmap step. Gate: `rg -i todo
  PySubtrans scripts` finds none without a step ID.
- **Decided 2026-12-22 (agent, recommended; owner may override):** the streaming merge in
  `SubtitleTranslator._process_partial_translation` keeps assigning `batch.translated` directly. Only
  a sequential run streams, and it merges on the translating thread, so a `SubtitleEditor` lock adds
  nothing; two tests in `test_Streaming.py` hold both facts. Not taken: route it through the editor.
- Resolution: `SubtitleEditor.UpdateLine` removes the translated line when the translation is set to
  `None`; a text or timing edit keeps it. The two timing TODOs in `SubtitleProcessor` became E4.2. The
  streaming-merge TODO in `SubtitleTranslator` is gone, with a comment that gives the reason.
- Evidence: `rg -i todo PySubtrans scripts` finds nothing. Two tests in `test_SubtitleEditor.py` fail
  without the fix; the two in `test_Streaming.py` each fail under a mutation that breaks their fact.
  `make check` and `make test`: 721 passed. Cold review CodeRabbit: LGTM. Codex raised one P1 (the
  streaming TODO had neither a test nor a step), fixed by the streaming tests.

## 2026-12-21: E1.1 Share the pipeline helpers with transubs (PR #76)

- [E1.1][desk] Replace `scripts/transubs.py`'s copies of the shared helpers with the module E5.2
  creates. Gate: `test_CliPipeline` green and the settings each script passes to `init_options`
  unchanged. Needs: E5.2.
- Resolution: `scripts/transubs.py` imports the shared helpers from `scripts/pipeline_helpers.py`;
  `scripts/transubs_helpers.py` (513 to 72 lines) keeps only the transubs-only helpers. Of 25 shared
  names, 19 were identical by AST and 4 differed only in style. The two that differed in behaviour take
  an argument: `_env_default_mode(script_variable)` (transubs passes `TRANSUBS_DEFAULT_MODE`) and
  `_fix_finnish_subtitles(..., verbose_variable=)` (transubs passes `None`; only exsubs has
  `EXSUBS_FIXER_VERBOSE`). Shared helpers now log under the `exsubs` logger name in both CLIs; the log
  format does not print it.
- Evidence: `test_CliPipeline` and the settings tests green; 9 new tests in
  `tests/PySubtransTests/test_SharedPipelineHelpers.py` (a mutation that reverts both transubs call
  sites fails 3); `make check && make test` 713 passed. Cold review CodeRabbit, Codex and the Neon
  extra pass: LGTM. `CLAUDE.md:88` and `:154-155` still name the old copies (build notes, for steering).

## 2026-12-21: D3.1 Drop the Gemini `v1alpha` and civic-integrity overrides (PR #75)

- [D3.1][desk] Drop the `v1alpha` overrides and the civic-integrity setting in
  `PySubtrans/Providers/Clients/GeminiClient.py` and `PySubtrans/Providers/Provider_Gemini.py`. Gate: unit tests that the
  API-key client and the model listing use the SDK default API version and send no civic-integrity
  setting; `make check && make test`.
- Resolution: `GeminiClient._create_client` keeps only the timeout in `HttpOptions`, the provider's
  model-listing client is `genai.Client(api_key=...)`, and the civic-integrity `SafetySetting` is gone;
  the other four categories stay off. D3.2 (live API-key run on `v1`) stays open and reverts this if
  it fails.
- Evidence: 4 tests in `tests/PySubtransTests/test_GeminiApiVersion.py` (API version, safety settings,
  provider client, Vertex arguments); `make check && make test` 704 passed. Built by Gemini through
  Orca from an inline plan; cold review CodeRabbit: LGTM.

## 2026-12-21: F9.1 Retranslate only the lines the guard rejects (PR #74)

- [F9.1][desk] Behind a `repair_lines` setting (default off): when at most 8 lines or a quarter of a
  batch fail validation, retranslate only those lines, each with two neighbours as read-only context;
  otherwise keep the whole-batch retry, since many fast lines in a row is the drift signature. Gate:
  `DummyProvider` tests for both paths and for a repaired `[MERGE]` cue; `make check && make test`.
  Needs: D6.1.
- **Decided 2026-12-21 (agent, recommended; owner may override):** F9.1 repairs only when both
  bounds hold (at most 8 cues and at most a quarter of the batch, counting merged lines), and
  shows one neighbour on each side. Not taken: the "or" reading, which would repair 8 of 10 lines.
- Resolution: with `REPAIR_LINES` on, `PlanLineRepair` (`PySubtrans/Helpers/RepairHelpers.py`)
  plans one fresh request for a batch whose errors all name their lines, with at most 8 cues and a
  quarter of the batch; `SubtitleTranslator._repair_lines` sends those cues with one neighbour on
  each side in `<repair_context>`. A selected-lines retry now matches the reply against the selected
  lines only and processes only the lines it delivers; a reparse replays the stored repair.
- Evidence: 28 `DummyProvider` tests in `tests/PySubtransTests/test_RepairLines.py` (repair,
  whole-batch fallback, repaired and neighbouring `[MERGE]` cues, reparse); `make check && make test`
  700 passed. Built by Claude from a Fable plan; Gemini plan check: concerns, applied. Cold review
  CodeRabbit, Codex and a Neon extra pass: 6 findings, all FIXED with red/green tests.

## 2026-12-21: E5.11 Split exsubs video processing (PR #70)

- [E5.11][desk][batch] Split `process_video_file` (54 statements, `scripts/exsubs.py:80`) by phase. Gate:
  `make check && make test`, behaviour unchanged. Needs: E5.2.
- Resolution: `process_video_file` (`scripts/exsubs.py`) calls `_translation_exists`,
  `_copy_to_local_temp`, `_extract_source` and `_finish_translation`; the subtitle passes and the
  `translate_subtitles` call stay in it, and `_finish_translation` runs inside the same `try`, so a
  fixer error is still logged and raised. The `PLR0915` marker is gone; `exsubs.py` is 759 lines.
- Evidence: 15 characterization tests in `tests/PySubtransTests/test_ExsubsProcessVideo.py`,
  committed before the split, pass on the old and the new code; `make check && make test` 672
  passed. Built by Claude (batch); cold review Opus: LGTM, no findings.

## 2026-12-21: E5.9 Split the exsubs entry point (PR #69)

- [E5.9][desk][batch] Split `main` (68 statements, `scripts/exsubs.py:577`) by phase. Gate: `make check &&
  make test`, behaviour unchanged. Needs: E5.2.
- Resolution: `main` (`scripts/exsubs.py`) calls `_load_config`, `_apply_parallel_defaults`,
  `_run_locked` and `_dispatch`; the argparse parser moved word for word to `build_parser` in
  `scripts/exsubs_cli.py`. Flags, messages, exit codes and the order of side effects are unchanged;
  `exsubs.py` is 721 lines and the `PLR0915` marker is gone.
- Evidence: 12 characterization tests in `tests/PySubtransTests/test_ExsubsMain.py`, committed
  before the split, pass on the old and the new code; `make check && make test` 657 passed. Built by
  Claude (batch); cold review Opus: LGTM, no findings.

## 2026-12-21: E5.3 Split transubs.py by pure moves (PR #67)

- [E5.3][desk][batch] Split `scripts/transubs.py` (1129 lines, limit 800) by pure moves. Gate: `make check &&
  make test`, and a diff that shows only moved blocks. Needs: E5.14.
- Resolution: `scripts/transubs.py` (1200 lines) keeps `translate_srt_file`, `process_directory`,
  `main`, `_persist_usage` and the batch settings (733 lines). Its helpers (season/episode and
  translated-file checks, output paths, set-aside, completeness check, `_fix_finnish_subtitles` and
  the `FINNISH_FIXER_*` flags, metrics, progress, model, `_parallel_batches` and Vertex helpers, the
  context-argument helpers) moved unchanged to `scripts/transubs_helpers.py` (513 lines).
- Evidence: move gate `check_pure_move --step E5.3` OK (2 files, 52/53 statements, 1 logger copy);
  `make check && make test` 645 passed with no test changed. Built by Claude (batch); cold review
  Opus: LGTM.
- Open: `scripts/transubs_helpers.py` is not a Tier 2 path either (see E5.2); parked for the owner.

## 2026-12-21: E5.2 Split exsubs.py by pure moves (PR #66)

- [E5.2][desk][batch] Split `scripts/exsubs.py` (1476 lines, limit 800) by pure moves; the shared pipeline
  helpers go into one module `scripts/transubs.py` can use. Gate: `make check && make test`, and
  `git diff --color-moved=dimmed-zebra` shows only moved blocks. Needs: E5.14.
- Resolution: `scripts/exsubs.py` (1521 lines) keeps `process_video_file`, `translate_subtitles`,
  `process_directory` and `main` (796 lines). The helpers transubs duplicates (output paths,
  set-aside, completeness check, `_fix_finnish_subtitles` and the `FINNISH_FIXER_*` flags, metrics,
  progress, model, batch-size and Vertex-project helpers) and `extract_subtitles` moved unchanged to
  `scripts/pipeline_helpers.py` (651 lines); `setup_vertex` and the gcloud helpers to
  `scripts/vertex_setup.py` (129 lines).
- Evidence: move gate `check_pure_move --step E5.2` OK (3 files, 53/54 statements, 1 logger copy);
  `make check && make test` 645 passed with no test changed. Built by Claude (batch); cold review
  Opus: LGTM.
- Open: the new modules carry the fix-finnish-subs call but are not Tier 2 paths in
  `.claude/workflow.md` nor in `FINNISH_PIPELINE_FILES` (`tests/PySubtransTests/test_WorkflowContract.py`);
  parked for the owner.

## 2026-12-21: F4.1 Docs on parallel mode with an API key (PR #42, PR #59)

- [F4.1][desk][batch] Correct the `_parallel_batches` docstring in `scripts/transubs.py` and
  `readme.md` on parallel mode with an API key. Gate:
  `make check`.
- Resolution: already done on `main` when `/ship:roadmap-batch` picked it. The `_parallel_batches`
  docstring (`scripts/transubs.py:487`) says workers share the RPM pacing of an API key and that a
  Gemini API key stays sequential until F4.2 (PR #42). `readme.md` "Gemini with an API key" says
  requests run one after another and how to turn parallel on (PR #59). Closed by the batch's docs
  PR; decision recorded on F4.

## 2026-12-21: E5.15 Split two long ChineseDinner tests (PR #64)

- [E5.15][desk][batch] Split the test methods `test_SubtitleBatches` (172 statements,
  `tests/PySubtransTests/test_ChineseDinner.py:102`) and `test_SubtitleEditor_UpdateLine` (85, `:486`)
  into helpers or smaller methods and drop their `PLR0915` markers. Gate: `make check && make test`,
  with the same assertions still run.
- Resolution: `test_SubtitleBatches` and `test_SubtitleEditor_UpdateLine` call private helpers in
  the old order on the same shared objects, each inside the `subTest` it ran in before; both
  `PLR0915` markers are gone.
- Evidence: 122 `self.assert*` calls in the file before and after, and 361 runtime assertion calls
  in the class on origin/main and on the branch; `make check && make test` passed. Built by Gemini
  (Orca, Orchestrator); cold review Opus: LGTM, no findings.

## 2026-12-21: E5.14 A check that a file split only moves code (PR #63)

- [E5.14][desk][batch] Write `tools/check_pure_move.py`, the `move-gate` of `.claude/workflow.md`: for the
  changed Python files between `--base` and HEAD, the top-level functions, classes and assignments
  must match by AST before and after (only imports and `__all__` may change); it accepts and logs
  `--step <ID>`. Gate: tests where a fixture pure move passes and a move with one edited line fails;
  `make check && make test`.
- Resolution: `tools/check_pure_move.py` (standard library only, runs by path or from stdin) compares
  the top-level statements of all changed `.py` files at the merge-base and HEAD as multisets, by
  `ast.dump`. Imports, `__all__` and module docstrings are ignored; a `getLogger(...)` assignment
  that exists at the base may be copied once into each new file. Exit 0 pass, 1 mismatch (each
  statement named with side, file and line), 2 error.
- Evidence: 11 tests in `tests/PySubtransTests/test_CheckPureMove.py` on throwaway git repos (pure
  move, edited line, deleted function, copied logger or constant, `--step` header, stdin run);
  `make check && make test` 626 passed. Built by Gemini (Orca, Orchestrator); cold review Opus raised
  a P2 (any assignment could be copied), fixed by Claude and re-reviewed LGTM. Open P2: the `*.py`
  pathspec is relative to the working directory, so run it from the repository root.
- For E5.2 and E5.3: copy the logger line verbatim (`getLogger('exsubs')`); `getLogger(__name__)`
  counts as an added statement.

## 2026-12-21: E5.12 Split the OpenAI client's send loop (PR #62)

- [E5.12][desk][batch] Split `OpenAIClient._try_send_messages` (56 statements,
  `PySubtrans/Providers/Clients/OpenAIClient.py:104`) by phase. Gate: `make check && make test`,
  behaviour unchanged. Needs: D1.1.
- Resolution: `_try_send_messages` keeps the retry loop and calls `_send_attempt`,
  `_handle_send_error`, `_handle_rate_limit_error`, `_classify_retryable_error` and
  `_wait_before_retry`; the exception matching order, the warning channel per error, the sleeps and
  the raised errors are unchanged, and the `PLR0915` marker is gone.
- Evidence: 15 characterization tests in `tests/PySubtransTests/test_OpenAIClientPhases.py`, committed
  before the split, pass on the old and the new code; `make check && make test` 630 passed. Built by
  Gemini (Orca, Orchestrator); cold review Opus: LGTM, no findings.

## 2026-12-21: E2.2 Report the installed package version (PR #61)

- [E2.2][desk][batch] Read `PySubtrans.__version__` (`PySubtrans/version.py`) from
  `importlib.metadata`, keep the settings version pinned at `v1.5.6` in `PySubtrans/Options.py`, keep
  the package version in the resume fingerprint (`PySubtrans/TranslationResume.py`), and start
  `CHANGELOG.md`. Gate: a test that
  `__version__` equals `importlib.metadata.version("ikonsub")`, and a test that a saved `v1.5.6`
  settings file is not migrated and stays `v1.5.6`. Needs: E2.1.
- Resolution: `PySubtrans/version.py` reads `importlib.metadata.version("ikonsub")` and falls back
  to `0.0.0+unknown` when the package is not installed. `PySubtrans/Options.py` pins
  `SETTINGS_VERSION = "v1.5.6"` for the settings file, its load check, save and migration;
  `TranslationResume.py` keeps the package version in the resume fingerprint. `CHANGELOG.md` starts
  with an Unreleased section.
- Evidence: `tests/PySubtransTests/test_Version.py` (version equals the metadata, the fallback, the
  pinned settings version) and `test_saved_v1_5_6_settings_are_not_migrated` in `test_Options.py`;
  `make check && make test` 619 passed. Built by Claude (batch); cold review Opus: LGTM, one note:
  in an editable checkout the version changes with every commit, so an older resume file restarts.

## 2026-12-20: E3.3 A blind judge for two translations (PR #60)

- [E3.3][desk] `tools/judge_translation.py`: a blind paired judge over a seeded sample of lines from
  two translations of one source, with a fixed rubric (meaning, register, idiom, fits the budget) and
  a selectable judge model, so a Claude run can be scored by another family. Gate: a unit test with
  a mocked client, and one run on a reference episode. Needs: E3.1.
- Resolution: `tools/judge_translation.py` (run as `python -m tools.judge_translation`) aligns each
  source cue to the most-overlapping cue of both translations, samples differing cues with a seed,
  shows them as "1" and "2" in a seeded random order, and asks a Claude, Gemini or OpenAI judge for
  meaning, register, idiom and budget (each version on its own time on screen), a preference and
  short notes. A refused batch is retried once and left unscored; fallback models are off.
- Evidence: 16 tests with a mocked client in `tests/PySubtransTests/test_JudgeTranslation.py`;
  `make check && make test` 615 passed. Built by Gemini (Orca, Orchestrator); review: CodeRabbit and
  Claude raised F1 to F4 (lost scores on a provider error, blind note labels, fallback model name,
  source timing for budget), all FIXED with tests.
- Gate run (2026-12-20, owner approved): Blue Lights S04E05, A = `baseline.fi.srt`, B = F8.1 arm C,
  judge `claude-haiku-5-5`, seed 1, 80 lines: aligned 895, identical 243, scored 80/80. Means A/B:
  meaning 4.06/3.95, register 4.01/3.98, idiom 4.20/4.00, budget 4.03/4.39; preferences A 36, B 32,
  tie 12. That run predates the F4 fix, so its budget scores used source timing. Output:
  `ikonsub-reference/judge-2026-12-20-e33/`.

## 2026-12-10: D7.1 A partial retry keeps the lines it skipped (PR #52)

- [D7.1][desk] On a retry, give each omitted line its earlier translation back when its cue is still
  delivered, and a `[MERGED]` line only when its carrying cue is delivered unchanged. Gate: tests for a
  partial retry on the parallel path, a missing line, a kept and an undone merge; `make check && make test`.
- Resolution: `RequestRetranslation` passes `keep_previous=True` to `ProcessBatchTranslation`, which
  restores each line the reply left unmatched through `RestoreOmittedTranslations`
  (`PySubtrans/Helpers/SubtitleHelpers.py`). An absorbed line comes back only when the nearest earlier
  line that was not absorbed is delivered unchanged. Kept lines are validated again, and a warning
  names how many lines the retry kept. First passes are unchanged.
- Evidence: `TestPartialRetry` in `tests/PySubtransTests/test_ReadingSpeedGuard.py` (9 tests, mocked
  client); `make check && make test` 595 passed. Gemini Neon (extra pass, counted as the routed review
  after CodeRabbit's API key failed) raised F1 (fuzzy-tagged lines), F2 (an overlapping cue taken as
  a merge carrier) and F3 (kept lines not validated again), all FIXED with tests.
- Diagnosis of the Digger run (2026-12-10): 93 requests averaged about 9K input tokens (332,304
  cache reads = 92 × 3,612), so context size was not the cause. Not proven that this bug was; D7.2
  reruns it.

## 2026-12-02: F8.2 Claude parallel defaults (PR #42)

- [F8.2][desk] Claude parallel defaults in both scripts (4 workers, 120/30/80, a 1,500-token
  history), a `parallel_warmup` setting that sends the first batch ahead so later ones read the
  cache, and a `<history>` description in `instructions_fi.txt` that fits both modes. Gate:
  `test_CliPipeline` (Claude settings, env overrides, Gemini unchanged), a test that batch 2 is sent
  only after batch 1's response has started, `make check && make test`; one live Claude run with a
  single cache write, and `subtitle_metrics` before and after on one Gemini run.
- Evidence, code: `make check && make test` 584 passed on `ce2d901`; CI green on `348b2cd`, merged
  as `54a96bd` on 2026-11-29. CodeRabbit F1 (a failed first request released the other batches) and
  F2 (the warm-up waited for the first text, so moved to `message_start`) FIXED with tests.
- Evidence, live recheck after F2: two add-on runs on `main` at `54a96bd`, parallel by default (no
  `PARALLEL_BATCHES` override in the container), rows 80 and 83 of the add-on's
  `translation-costs.db`. Opus 5.5 low with fast mode, "Mars Express", 2026-11-29: 27 requests, one
  cache write of 3,612 tokens, 93,912 cached, $3.92. Opus 5.5 low, "Infiniti", 2026-11-30: 12
  requests, one cache write of 3,612 tokens, 39,732 cached, $0.67. Without the warm-up each of the 4
  first-wave workers would write the cache.
- Not run: the Gemini part. Vertex is off (owner, 2026-12-02), so it moved to F8.6 in the roadmap.

## 2026-11-29: F8.3 Opt-in fast mode for Claude Opus 5.5 (PR #41)

- [F8.3][desk] `CLAUDE_SPEED=fast` sends `speed="fast"` on `claude-opus-5-5` (twice the price, up to
  2.5 times the output speed) and the usage ledger prices such runs; default off (owner,
  2026-11-24). Gate: tests with a mocked client (sent only for Opus 5.5 with the variable set, the
  ledger price); `make check && make test`.
- Resolution: `CLAUDE_SPEED=fast` (or the `speed` setting) sends `speed="fast"` to `claude-opus-5-5`
  only; other models drop it with a warning. The usage ledger keeps fast responses in rows marked
  `"speed": "fast"`. It computes no price: the caller does, and the add-on's cost table does not read
  the field yet. A later fallback hop counts as standard, because the API reports no speed for it.
- Evidence: `AnthropicFastModeTests` in `tests/PySubtransTests/test_AnthropicThinkingConfig.py` (5
  tests, mocked client) and the fast-mode and fallback-hop tests in `test_ClaudeUsageLedger.py`;
  `make check && make test` 573 passed; CI on PR #41. CodeRabbit F1 (fast speed on fallback hops)
  FIXED. Not run: a live fast-mode request.

## 2026-11-27: D6.1 Check reading speed after the timings are attached (PR #40)

- [D6.1][desk] Validate `batch.translated` after `MatchTranslations` and the post-processor in
  `SubtitleTranslator.ProcessBatchTranslation`. Gate: a test through `ProcessBatchTranslation` where a
  line over 25 cps raises `ReadingSpeedError` and a `[MERGE]` cue within its extended time does not;
  `make check && make test`.
- Resolution: `SubtitleValidator.ValidateReadingSpeed` now runs in `ProcessBatchTranslation` after
  `MatchTranslations` and the post-processor, so a line over `max_translation_cps` fails the batch
  and the retry prompt names it (`#12, #45`). A pass over selected lines is judged on those lines,
  and a retry that merges with `[MERGE]` drops the absorbed line's old translation.
- Evidence: `tests/PySubtransTests/test_ReadingSpeedGuard.py` (7 tests; the fast-line and retry
  tests fail on `main`); `make check && make test` 565 passed; CI on PR #40. Review: CodeRabbit F1
  (selected-lines check) and the Neon extra pass F2 (stale absorbed cue after a merge retry), both
  FIXED. The live cost is D6.2 below.

### D6: The 25 cps reading-speed guard never fires (moved from the roadmap)

- **Status:** Open; found 2026-11-24 in a Gemini review and reproduced: a 77-character line on a
  1-second cue passes validation. Measured (D6.2, in the log): the working guard retries 2 to 4 of
  29 batches for single lines, 10 to 20% more cost, no drift in that episode.
- `TranslationParser.ProcessTranslation` validates (`PySubtrans/TranslationParser.py:136`) before
  `MatchTranslations` sets start and end (`:241-244`). Every line has duration 0 then, so
  `PySubtrans/SubtitleValidator.py:92` skips the check. Guard 3 of the line-correspondence invariant
  (`AGENTS.md`) has never run, and every earlier measurement was taken without it.
- [D6.1][desk] Validate `batch.translated` after `MatchTranslations` and the post-processor in
  `SubtitleTranslator.ProcessBatchTranslation`. Gate: a test through `ProcessBatchTranslation` where a
  line over 25 cps raises `ReadingSpeedError` and a `[MERGE]` cue within its extended time does not;
  `make check && make test`.

## 2026-11-27: E3.2 Compare a translation with its baseline (PR #47)

- [E3.2][desk] Add a `tools/` command that runs `subtitle_metrics` on a new translation and its
  baseline and prints the deltas. Gate: a unit test on fixture files, and one run on a reference
  episode. Needs: E3.1.
- Resolution: `tools/subtitle_metrics.py new.fi.srt --baseline baseline.fi.srt --source source.en.srt`
  prints each metric for the baseline, the new file and the delta; counts are rates of each file's
  own cues, lines or gaps. `report()` reads the same `compute_metrics()`, and its output is
  byte-identical on Blue Lights S04E05 (`cmp` before and after).
- Evidence: `tests/PySubtransTests/test_SubtitleMetrics.py` (8 tests on synthetic fixtures);
  `make check && make test` 558 passed; CI on PR #47. Gate run on Blue Lights S04E05, the
  2026-11-24 `A0-main-seq` run against `baseline.fi.srt`: cues 801 to 810, cues over 15 cps 29.6%
  to 27.2%, over 24 cps 2.2% to 0.6%. CodeRabbit F1 (omitted metrics) FIXED. Not run: Cupertino.
- **Decided 2026-11-27 (agent, recommended; owner may override):** E3.2 is a `--baseline` flag on
  `tools/subtitle_metrics.py`, not a second script: `tools/` is no package, so a second script
  could not import the metrics from both `uv run python tools/x.py` and the tests without a path hack.
  Counts are compared as rates, because the two files differ in cue count.

## 2026-11-27: Steering ends priority 3 and moves D1, D4 and F5 (steering)

- **Decided 2026-11-27 (owner):** priority 3, Configuration consistency, ends: D2 and D4 shipped one
  boolean parser and one default model per provider, and no step was open. D4 moves here with it.
- D1 and F5 stayed only because the 2026-11-17 Focus named them; the new Focus (D6, E3, F9.1) does
  not, so they move here too.
- The agent decisions of 2026-11-17 (E5.1, D4.1) and 2026-11-18 (D1.2) were kept.

### D1: OpenAI connection drops end the run (moved from the roadmap)

- **Status:** Core complete; OpenAI and Gemini retry dropped connections and streams, parallel
  Gemini batches included (D1.1-D1.3, in the log). No step is open; the item stays because the Focus
  line names D1.

### D4: Default model names are spread over the entry points (moved from the roadmap)

- **Status:** Core complete; every entry point reads one default per provider from
  `PySubtrans/MKV/Config.py`, and OpenAI defaults to `gpt-6-luna` (D4.1, D4.2, in the log). No step is
  open; the item stays because priority 3 names it, and the owner decides whether that priority ends.

### F5: Resume a failed translation (moved from the roadmap)

- **Status:** Core complete; a failed run resumes from its finished batches (F5.1, in the log). No
  step is open; the item stays because the Focus line names F5.1.

## 2026-11-26: D1.3 Parallel Gemini batches stream too (PR #45)

- [D1.3][desk][batch] `GeminiClient` (`PySubtrans/Providers/Clients/GeminiClient.py`) streams whenever streaming is enabled, with or without a callback, as
  `AnthropicClient` does. Gate: mocked-client tests that a parallel batch uses
  `generate_content_stream` and that a parallel stream ending without `finish_reason` is retried;
  `make check && make test`.
- Before: parallel batches call `RequestTranslation` without a callback
  (`PySubtrans/SubtitleTranslator.py:384`), so `GeminiClient` sent a blocking `generate_content`.
  D1.2's missing-`finish_reason` retry never ran there, and `request_timeout` capped the whole reply.
- Resolution: `_get_gemini_response` streams whenever `enable_streaming` is set, with or without a
  callback, as `AnthropicClient` does; `stream_responses` off still sends one blocking request.
  `TranslationRequest` is unchanged: with no callback it only accumulates text.
- Evidence: `tests/PySubtransTests/test_GeminiClientRetry.py::GeminiParallelStreamTests` (the two
  parallel tests fail on the pre-fix code); `make check && make test` 550 passed; CI on PR #45.
  CodeRabbit cold review LGTM. Not run: a live parallel Gemini run.

## 2026-11-24: D6.2 What the working guard costs (PR #39)

- [D6.2][owner][live][reassess] One Opus 5.5 low run of Blue Lights S04E05 before and after D6.1:
  batches retried, cost, wall-clock, cues over 25 cps and `subtitle_metrics`. Gate: the numbers in
  the log. Needs: D6.1 (code).
- Resolution: measured on `main@f3c1b18` (arm A0) against the D6.1 branch at `163d8e5` (arms A and
  A2, the same settings twice), sequential, 60/10/50, title and description passed. The table is
  under F8.1 below.
- Evidence: without the fix no batch was retried (29 requests, $0.88, 336 s). With it, 3 and 2 of 29
  batches were retried and every retry passed (32 and 31 requests, $1.06 and $0.97, 402 and 371 s):
  10 to 20% more cost and time. Cues over 25 cps in the final file: 3 before, 5 and 2 after; over
  17 cps 13.2% before, 12.3% and 12.0% after. The blind judge scored the three arms level (accuracy
  4.70, 4.75, 4.70). Each retry was caused by one or two single lines (`#68`, `#315`, `#530`,
  `#534`, `#544`, `#574`), never by a run of lines, so this episode showed no drift for the guard to
  catch, and a whole batch was regenerated for each line. That is the case F9.1 is for.

## 2026-11-24: F8.1 Claude parallel A/B (PR #39)

- [F8.1][owner][live][reassess] A/B by environment variables on Blue Lights S04E05, Opus 5.5:
  sequential twice (the noise floor), parallel with 4 workers and a 1,500-token history at 60/10/50,
  the same at 120/30/80, and the better one at effort medium. Gate: wall-clock, cost, 429s,
  `subtitle_metrics`, a blind 80-line judge and the account's output-token limit in the log, and
  the owner's choice of the Claude default. Needs: D6.1 (code).
- Resolution (owner, 2026-11-24): arm C becomes the Claude default: parallel, 4 workers, batches
  120/30/80, a 1,500-token source history. Workers stay at the measured 4; the account's
  output-token limit was not looked up, so a higher count is unmeasured. Effort is unchanged: the
  owner wants F9's condensing pass compared with effort medium before any default moves. Not taken:
  arm B (the 2026-11-19 batch size, 12% dearer at the same speed) and staying sequential.


Opus 5.5, Blue Lights S04E05 (958 source cues), one run per arm, inside the add-on container; code
is the D6.1 branch at `163d8e5` except A0. Parallel arms: `PARALLEL_BATCHES=1 MAX_PARALLEL_WORKERS=4
MAX_CONTEXT_HISTORY_TOKENS=1500`. Cost at $4/$20 per MTok, cache reads $0.20, cache writes $5.

| Arm | Seconds | Requests | Guard retries | Output tokens | Cost | Cues | > 17 cps | > 20 cps | > 25 cps | Judge accuracy | Judge fluency |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A0 `main`, sequential 60/10/50, low | 336 | 29 | 0 | 29,109 | $0.88 | 810 | 13.2% | 4.7% | 3 | 4.70 | 4.76 |
| A sequential 60/10/50, low | 402 | 32 | 3 | 36,186 | $1.06 | 810 | 12.3% | 5.1% | 5 | 4.75 | 4.81 |
| A2 the same again | 371 | 31 | 2 | 33,213 | $0.97 | 809 | 12.0% | 4.0% | 2 | 4.70 | 4.84 |
| B parallel 60/10/50, low | 115 | 33 | 4 | 36,092 | $1.25 | 809 | 11.6% | 4.3% | 4 | 4.75 | 4.69 |
| C parallel 120/30/80, low | 110 | 21 | 3 | 36,092 | $1.12 | 807 | 10.8% | 3.7% | 3 | 4.71 | 4.71 |
| D parallel 120/30/80, medium | 250 | 18 | 0 | 89,514 | $2.11 | 797 | 0.5% | 0.0% | 0 | 4.58 | 4.74 |

- Speed: four workers finish in 110 to 115 s against 371 to 402 s, about 3.4 times faster. No 429
  and no pacing wait beyond the 0.1 s request spacing. The account's output-token limit is not
  recorded yet (it is on the Console's limits page); four low-effort streams produce about 20,000
  output tokens a minute.
- Cost: parallel costs 10 to 25% more than sequential, all of it uncached input. A request carries
  3,800 (B) or 4,600 (C) uncached input tokens against 2,300 sequential: the 1,500-token source
  history replaces one-line summaries. The cache was warm from the run before, so the cost of a cold
  first wave was not measured.
- Quality at low effort: B and C are level with A and A2 on reading speed and on the judge, within
  the spread of the two equal runs (0.3 points over 17 cps, 0.05 judge accuracy).
- Effort medium (D): 4 cues over 17 cps instead of 87, and no guard retry, for 2.5 times the output
  tokens, twice the cost and twice the time of C. It gets there by condensing harder: the judge gave
  it accuracy 4.58 with 7 lines at 3 or below (3 to 4 in the other arms), for example "a murder
  trial" became "the case" and "for a day or two" was dropped. Requests reached 7,928 output tokens,
  half of `DEFAULT_MAX_TOKENS`, so larger batches at medium would be cut off.
- Judge: one Opus 5.5 low agent, 80 seeded lines with one cue per arm, letters shuffled per item,
  accuracy and fluency 1 to 5. One judge run on one episode.
- Material: `/home/ubuntu/Github/ikonsub-reference/runs-2026-11-24-f81/` (outputs, logs, usage,
  `run_f81.sh`), and `run_arm.py`, `summarize_runs.py` and `build_judge.py` beside it.

## 2026-11-24: F8.2 gate runs (PR #42 open)

- Sonnet 5.5 low, Blue Lights S04E05, the D6.1, F8.2 and F8.3 branches merged, cold cache, Claude
  defaults (parallel, 4 workers, 120/30/80): 96 s, 24 requests, one cache write of 3,612 tokens (the
  warm-up works), $0.61. Cues over 17 cps 15.6%, over 20 cps 7.6%, over 25 cps 9; the sequential
  baseline of 2026-11-20 (no working guard): 15.1%, 7.4%, 11, $0.46.
- The guard retried 6 of 18 batches on Sonnet, each for one or two lines (`#4`, `#59`, `#68`,
  `#511`, `#544`, `#574`, `#829`); 4 retries passed and 2 failed on the same line. Whole-batch
  retries are a larger share of the cost on Sonnet than on Opus (2 to 4 of 29).
- Not run: Gemini before and after. Both runs stopped at the first request with `403 Spend cap
  breached for project ... aiplatform.googleapis.com`. The `<history>` sentence and the guard's
  retry rate on 150-line Gemini batches are unmeasured.
- Material: `/home/ubuntu/Github/ikonsub-reference/runs-2026-11-24-f82/`. Runs so far: $8.00.

## 2026-11-24: E3.1 Name the reference episodes (owner decision)

- [E3.1][owner] Name two or three reference episodes, their sources and baseline translations, and
  where they live on the host; they become `## Material` in `.claude/workflow.md`. Gate: the paths in
  the contract and `test -e` passing on each.
- Resolution (owner, 2026-11-24): Blue Lights S04E05 (958 cues) and Cupertino S01E04 (927 cues), the
  two episodes F6.3 and F7.1 were measured on. Sources, baselines and the title and description of
  each are in `/home/ubuntu/Github/ikonsub-reference/`, outside the repository. The baselines are
  the F7.1 "after" runs (Sonnet 5.5 low, 2026-11-20), taken before D6.1, so without a working 25 cps
  guard. `judge-2026-11-20/` keeps that session's judge items and scripts.
- Evidence: `test -e` passes on the five `## Material` paths.

## 2026-11-20: F7.1 Plain Finnish instructions (PR #37)

- [F7.1][owner][live] Rewrite `instructions_fi.txt` in plain Finnish: one priority order, the context
  tags explained, idiom and register guidance, the same format, budget, line and dash rules. Gate:
  `make check && make test`; `subtitle_metrics` before and after on a real episode no worse, and every
  reply line keeps its `Translation>` marker.
- Resolution: `instructions/instructions_fi.txt` rewritten: one priority order, the context tags
  explained, idiom and register guidance, an explicit `#N` / `Translation>` reply format; the budget,
  two-line, 42-character, dash and `[MERGE]` rules (now rule 5) unchanged in substance.
- Evidence (Sonnet 5.5 low, title and description passed): Cupertino S01E04 before $0.535, > 17 cps
  26.6%, > 20 cps 17.6%; after $0.467, 24.2%, 16.6%; 841 of 841 reply lines with `Translation>`. An
  earlier draft without the format rule dropped the markers (read only by `fallback_patterns[5]`)
  and read faster on Cupertino (31.3%). A blind Opus judge of 80 lines on that draft: accuracy 4.65
  against 4.53 for the old instructions, 25 errors against 32. `make check && make test` 547 passed.
  Gemini cold review LGTM. Not run: the final wording on Blue Lights S04E05.

### F7: The Finnish instructions are written for older models (moved from the roadmap)

- **Status:** Open; from the 2026-11-19 Sonnet 5.5 review.
- `instructions/instructions_fi.txt` claimed the model had "a wide history of earlier translations"
  (it had one-line summaries), named two rules "the most important", shouted in capitals, and asked
  for a per-line think-aloud procedure. Current Claude models follow plain instructions literally.
- [F7.1][owner][live] Rewrite `instructions_fi.txt` in plain Finnish: one priority order, the context
  tags explained, idiom and register guidance, the same format, budget, line and dash rules. Gate:
  `make check && make test`; `subtitle_metrics` before and after on a real episode no worse, and every
  reply line keeps its `Translation>` marker.
## 2026-11-20: F6.3 Name the title and language in the prompt (PR #36)

- [F6.3][owner][live][reassess] The prompt line substitutes title and language instead of the literal
  `for [movie] ... [language]`; Claude keeps `context_lines` and `lookahead_lines` at 0 and its
  60/10/50 batches (owner, 2026-11-19, after three measured runs). Gate: `make check && make test`;
  `subtitle_metrics` before and after on Blue Lights S04E05 no worse. Needs: F6.1, F6.2.
- Resolution: `instructions_fi.txt` and `instructions_el.txt` use `[ for movie]` and
  `[target_language]`, so the line reads "...subtitles for Blue Lights S04E05 into ... Finnish." with
  a title and drops the clause without one; the cached system prompt is the same for every episode.
  The Claude context defaults were not adopted (owner, 2026-11-19).
- Measurement behind the decision (Blue Lights S04E05, 958 cues, Sonnet 5.5 low, one run each): main
  defaults $0.51, cues > 17 cps 14.9%; context 20/5 at 60/10/50 $0.52, 16.4%; context with 120/30/80
  $0.41, 17.4% (fewer output tokens, probably less thinking). Raw replies over budget 29%, 36%, 35%.
  Neither context arm fixed the probe's sense errors, which change from run to run at low effort, and
  the batcher splits at long pauses, so few sentences cross a batch edge.
- Evidence: `TestPromptLine` (title and no title, system prompt unchanged, no raw placeholders in the
  Greek line). Readiness run: before 804 cues, > 17 cps 14.9%, > 20 cps 6.6%; after 803 cues, 16.6%,
  6.8%, within the 1.5 to 2.1 points two near-identical runs varied by; the owner accepted it as met
  (2026-11-20). `make check && make test` 547 passed. Gemini cold review LGTM; CI on PR #36.
- Same session (owner, 2026-11-20): a blind judge of 80 lines across Blue Lights S04E05 and Cupertino
  S01E04 found no gain from Sonnet medium over low (+11-20% cost), so Claude stays at low.

### F6: Claude batches translate without the lines around them (moved from the roadmap)

- **Status:** Partial; prompts can carry previous and upcoming lines (F6.1) and transubs takes a title
  and a description (F6.2), both in the log. Open: the prompt-line fix (F6.3).
- A Claude batch sees one-line summaries of earlier batches only: not its own earlier Finnish, not
  the next lines, not the title. Sentences cut at a batch edge lose their start, a reply is
  translated without its question ("Nah, I'm telling ya" -> "En vaadi, vaan kerron"; that pair was
  in a batch's first lines, so context could not have caught it), and register drifts. The prompt
  line says `for [movie] into ... [language]` literally. The owner chose a context block in each
  prompt over a cached conversation (2026-11-19: about +3% per episode against +24-35%).
- [F6.3][owner][live][reassess] The prompt line substitutes title and language instead of the literal
  `for [movie] ... [language]`; Claude keeps `context_lines` and `lookahead_lines` at 0 and its
  60/10/50 batches (owner, 2026-11-19, after three measured runs). Gate: `make check && make test`;
  `subtitle_metrics` before and after on Blue Lights S04E05 no worse. Needs: F6.1, F6.2.
## 2026-11-19: F6.2 transubs takes a title and a description (PR #35)

- [F6.2][desk] `transubs --title` and `--description` put the title and a description into the
  project settings of a single-file run. Gate: `make check && make test`; a run without the flags
  sends the same settings as before.
- Resolution: `scripts/transubs.py` takes `--title=` and `--description=` for a single file and sets
  `movie_name` and `description` in the settings it hands the project; without them nothing
  changes, and with no file they are a usage error. SRT output ignores the title (only the SSA
  handler writes one). The flags are added in two helpers so `main()` stays at 50 statements.
- Evidence: `tests/PySubtransTests/test_CliPipeline.py::TestTransubsTitleAndDescription` (flags land,
  settings unchanged without them, usage error, a value starting with "-", `--help` lists both).
  `make check && make test` 544 passed. Gemini cold review LGTM.

## 2026-11-19: F6.1 Previous and upcoming lines in sequential prompts (PR #34)

- [F6.1][desk] Sequential batches can show the last N source lines with their translations and the
  next M source lines, behind `context_lines` and `lookahead_lines` (default 0). Gate: `make check &&
  make test`; tests show default prompts carry only the old tags and the parallel path unchanged.
- Resolution: `PySubtrans/Helpers/ContextHelpers.py` builds `<previous_lines>` (source with its
  delivered translation, merged lines joined) and `<upcoming_lines>` (the next source lines of the
  scene) from `context_lines` and `lookahead_lines`; `SubtitleTranslator` passes them on the
  sequential path and gives each half of a split batch the other half's lines. Parallel context and
  default prompts are unchanged; both keys are in the resume fingerprint.
- Evidence: `tests/PySubtransTests/test_ContextLines.py` (11 tests: old tags only at 0/0, pairs in
  order and capped, scene edges, merges, parser finds nothing in a block, split halves, retry keeps
  the context, settings and fingerprint); four mutations each fail it. `make check && make test` 539
  passed. Gemini cold review LGTM. Not run: a live translation with the settings on (F6.3).

## 2026-11-19: D5.1 Drop all-caps sound descriptions (PR #33)

- [D5.1][desk] `filter_subtitles` drops all-caps sound lines from mixed-case files and keeps shouts,
  acronyms and all-caps sources. Gate: `SubtitleFilter` tests; `make check && make test`.
- Resolution: `PySubtrans/MKV/SubtitleFilter.py:remove_caps_sound_lines` runs in `filter_subtitles`
  after `subtitle_filter` and before `remove_markup_only_cues`. It drops lines with no lowercase
  letter and no end punctuation (two or more words, or one word of five letters or more) when a file
  has at least three such lines and at least half its visible lines are mixed case; markup is ignored.
- Evidence: `tests/PySubtransTests/test_SubtitleFilter.py::TestRemoveCapsSoundLines` (sound lines,
  shouts and acronyms, all-caps files with and without markup, too few caps lines). On the Blue
  Lights S04E05 English SDH track, 65 distinct sound lines go (959 cues to 890) and no dialogue line.
  `make check && make test` 528 passed. Gemini cold review: one P1 (markup letters counted as
  lowercase), fixed with a red-then-green test. Not run: a live translation with the filter.

### D5: All-caps sound descriptions reach the model (moved from the roadmap)

- **Status:** Open; found in a Sonnet 5.5 translation review on 2026-11-19.
- BBC hearing-impaired tracks write sounds in capitals ("GUNSHOTS", "SIREN WAILS"). `subtitle_filter`
  removes bracketed sounds only, so the continuation merge glued them into dialogue ("No, no, no!
  GUNSHOTS Shots fired.") and the model translated them as speech, in capitals with spelling errors.
- [D5.1][desk] `filter_subtitles` drops all-caps sound lines from mixed-case files and keeps shouts,
  acronyms and all-caps sources. Gate: `SubtitleFilter` tests; `make check && make test`.

## 2026-11-18: F5.1 Resume a failed translation from its finished batches (PR #32)

- [F5.1][desk] Reuse the translated lines of a `.partial` file (or a persistent project) so a re-run
  translates only the missing batches. Gate: a test where a run that failed after 2 of 4 batches
  resumes and sends only batches 3 and 4 to the provider.
- Resolution: `PySubtrans/TranslationResume.py` saves the finished batches of a failed run to
  `<name>.<lang>.srt.resume.json` beside the `.partial`. The next run batches the source as usual and
  grafts them back only when every batch's originals and a settings fingerprint match, then skips
  them through `SubtitleTranslator.resume`. A successful run removes both files; fix-finnish-subs
  still runs once on the complete output. Same five call sites in `exsubs.py` and `transubs.py`.
- Decided 2026-11-18 (owner): a sidecar, not parsing the `.partial` (it renumbers cues and loses
  `[MERGED]` lines and summaries); deleting the `.partial` cancels the resume; a successful run
  removes both files; a changed model, provider, language or instructions starts over with a warning.
- Evidence: `tests/PySubtransTests/test_TranslationResume.py` (gate for both scripts, resumed prompts
  and output byte-equal to an uninterrupted run, a source transubs already prepped in place,
  multi-scene, large context, parallel, stale settings and source, corrupt state); five mutations of
  the module each fail it. `make check && make test` 523 passed; CI on PR #32. Gemini cold review
  LGTM. Not run: a live failed-then-resumed run on a real episode.

## 2026-11-18: D1.2 Retry a dropped Gemini stream (PR #31)

- [D1.2][desk] Check `GeminiClient._send_messages` (`GeminiClient.py:334`) for the same gap and retry
  a dropped stream there too. Gate: a test of a mid-stream drop on the Gemini stream that retries and
  succeeds.
- Before: a raw `httpx` error during stream iteration was already retried by `_send_messages`, and
  `ResetStreamingProgress()` cleared the failed attempt. A connection that closed cleanly ended the
  stream with no `finish_reason`, and `_process_gemini_response` returned the partial text as success.
- Resolution: `_get_gemini_response` raises a retryable `TranslationResponseError` when a stream ends
  without a finish reason and without a prompt block; the usage is still recorded.
- Decided 2026-11-18 (agent, recommended; owner may override): the check covers the stream path
  only; not taken: the same check for non-streaming responses, which cannot end part way.
- Evidence: `tests/PySubtransTests/test_GeminiClientRetry.py::GeminiStreamRetryTests` (each test fails
  with its fix reverted); `make check && make test` 504 passed; CI on PR #31. Gemini cold review LGTM.

## 2026-11-17: E5.7 Split run_diagnostics (PR #26)

- [E5.7][desk][batch] Split `run_diagnostics` (81 statements, `PySubtrans/MKV/Diagnostics.py:8`) by phase.
  Gate: `make check && make test`, behaviour unchanged.
- Resolution: six private helpers (tools, disk test, filesystem, memory, I/O stats,
  recommendations), the largest 24 statements; `run_diagnostics(console)` keeps its signature and the
  `PLR0915` marker is gone.
- Evidence: no test covered it, so `tests/PySubtransTests/test_Diagnostics.py` was added first and
  pins the console output and commands in four cases; it passes on the pre-split and split code.
  `make check && make test` 497 passed; CI on PR #26. Built and reviewed by `/ship:roadmap-batch`
  (self mode, Claude cold review LGTM).

## 2026-11-17: E5.8 Split BatchProcessor.run (PR #27)

- [E5.8][desk][batch] Split `BatchProcessor.run` (72 statements, `scripts/batch_translate.py:123`) by phase.
  Gate: `make check && make test`, behaviour unchanged.
- Resolution: `run` resolves the directories, logs the settings and loops; private methods load,
  resolve the destination, translate and save. Step order, log messages and error handling unchanged.
- Evidence: no test exercised `run`, so `tests/PySubtransTests/test_BatchTranslate.py` was added
  (translate, fail, skip, preview, no files, missing source, save failure); it passes 5/5 on the
  pre-split code too. `make check && make test` 498 passed; CI on PR #27. Built and reviewed by
  `/ship:roadmap-batch` (self mode, Claude cold review LGTM).

## 2026-11-17: E5.1 Lint functions over 50 statements (PR #24)

- [E5.1][desk][batch] Add ruff `PLR0915` at `lint.pylint.max-statements = 50` and mark the 8 current
  violations with `# noqa: PLR0915 -- E5.<n>`, naming each one's split step. Gate: `make check` green,
  and a probe function with 51 statements makes it fail.
- **Decided 2026-11-17 (batch, recommended; owner may override):** ruff at HEAD reported 10
  violations: the 8 named ones plus `test_SubtitleBatches` and `test_SubtitleEditor_UpdateLine` in
  `tests/PySubtransTests/test_ChineseDinner.py`, which had no split step. They carry
  `# noqa: PLR0915 -- E5.15`, and E5.15 splits them. Not taken: a `tests/**` per-file-ignore, which
  would loosen the contract's `*.py` function limit.
- Resolution: `PLR0915` is in the pinned ruff `select` list, with `[tool.ruff.lint.pylint]`
  `max-statements = 50`; the 10 functions over the limit carry markers naming E5.5 to E5.12 and E5.15.
- Evidence: a temporary 51-statement function made `make check` fail with `PLR0915 Too many statements
  (51 > 50)` in `PySubtrans/`, `scripts/`, `tools/` and `tests/`; `make check && make test` 493 passed;
  CI on PR #24. Built and reviewed by `/ship:roadmap-batch` (self mode, Claude cold review LGTM).

## 2026-11-17: D2.2 One env_bool for scripts and providers (PR #21)

- [D2.2][desk][batch] One shared `env_bool` helper used by the scripts and the providers, per the decision.
  Gate: tests of each accepted spelling through both a script and a provider. Needs: D2.1.
- Resolution: `env_bool` in `PySubtrans/Options.py` (it already existed and accepted only
  `true/yes/1`) now takes `1/true/yes/on` in any case, stripped; unset or empty returns the default.
  The scripts (`_using_vertex`, `SISUSUB_AI_REVIEW`, `LARGE_CONTEXT_MODE`, transubs
  `PARALLEL_BATCHES`), all ten `== "True"` checks in the OpenAI, Gemini and Claude providers, and the
  `Options` flags read it; each variable keeps its default. `EXSUBS_FIXER_VERBOSE` stays a presence
  flag.
- **Decided 2026-11-18 (owner):** an empty variable (for example `GEMINI_USE_VERTEX=`) means "use
  the default", as `env_bool` does since PR #21. Not taken: empty means false, as the scripts did before.
- Evidence: `tests/PySubtransTests/test_EnvBool.py` (every spelling through `env_bool`, exsubs,
  transubs and `Provider_Gemini`; 9 tests fail on the old code); `make check && make test` 491 passed;
  CI on PR #21. Built and reviewed by `/ship:roadmap-batch` (self mode, Claude cold review LGTM).

### D2: Boolean env vars parse differently in scripts and providers (moved from the roadmap)

- **Status:** Open; the owner decided the spellings (D2.1, in the log).
- The scripts accept `1/true/yes/on` (`scripts/exsubs.py:536`, `scripts/transubs.py:492`), while
  `Provider_Gemini` accepts only the exact string `True` (`PySubtrans/Providers/Provider_Gemini.py:96`).
- **Decided 2026-11-17 (owner):** `1/true/yes/on`, case-insensitive, count as true in every script and
  provider. A user who exported `GEMINI_USE_VERTEX=true` gets Vertex everywhere, as they asked.
- [D2.2][desk][batch] One shared `env_bool` helper used by the scripts and the providers, per the decision.
  Gate: tests of each accepted spelling through both a script and a provider. Needs: D2.1.

## 2026-11-17: D4.2 Default OpenAI to gpt-6-luna (PR #22)

- [D4.2][desk][batch] Set the shared OpenAI default to `gpt-6-luna`. Gate: the D4.1 test expects
  `gpt-6-luna` for every CLI, and a test that the model routes to `OpenAIReasoningClient`. Needs: D4.1.
- Resolution: `OPENAI_DEFAULT_MODEL = "gpt-6-luna"` in `PySubtrans/MKV/Config.py`; exsubs, transubs,
  gpt-subtrans and the OpenAI provider use it when no model is given and `OPENAI_MODEL` is unset.
- Evidence: `test_cli_openai_default_is_gpt_6_luna` (`test_CliDefaultModels.py`) and
  `test_default_model_uses_reasoning_client` (`test_ProviderOpenAI.py`); `make check && make test`
  484 passed; CI on PR #22. No live call to `gpt-6-luna` ran. Built and reviewed by
  `/ship:roadmap-batch` (self mode, Claude cold review LGTM).

## 2026-11-17: D1.1 Retry dropped OpenAI connections (PR #18)

- [D1.1][desk][batch] Retry `APIConnectionError` and mid-stream transport errors in the OpenAI chat and
  Responses clients with the existing backoff, resetting stream progress as `AnthropicClient` does.
  Gate: tests where a connection error before the response and a drop mid-stream are retried and the
  retry's text is used; `make check && make test`.
- Before: `OpenAIClient._try_send_messages` raised `TranslationError` on `openai.APIConnectionError`
  without a retry. openai 3.42.1 wraps a transport failure while reading a stream as
  `APIConnectionError` (`openai/_streaming.py:55-61`), so a mid-stream drop took the same path.
- Resolution: `_try_send_messages` retries `openai.APIConnectionError` and `httpx2.TransportError`
  with the shared backoff; the Responses stream re-raises a raw transport error to that loop, and
  `ResetStreamingProgress()` already runs before each attempt. After the last attempt the batch
  fails with `TranslationError`, and the run goes on.
- Evidence: `tests/PySubtransTests/test_OpenAIClientRetry.py` (4 of 5 tests fail on the old code);
  `make check && make test` 478 passed, none skipped; CI on PR #18. Built and reviewed by
  `/ship:roadmap-batch` (self mode, Claude cold review LGTM).

## 2026-11-17: D4.1 One module for default models (PR #19)

- [D4.1][desk][batch] Move each provider's default model into one module that every script reads,
  values unchanged. Gate: a test that each CLI's default equals the shared constant.
- **Decided 2026-11-17 (owner):** the OpenAI default becomes `gpt-6-luna`. D4.1 keeps today's
  effective value `gpt-5-mini` and drops the unused `gpt-4o-mini` in `PySubtrans/MKV/Config.py:20`;
  D4.2 then switches the constant.
- **Decided 2026-11-17 (batch, recommended; owner may override):** the provider fallbacks
  `Provider_OpenAI.py:42` and `Provider_Claude.py:31` read the shared constant too, values unchanged.
  Not taken: scripts only, which would leave `gpt-5-mini` in the OpenAI provider after D4.2.
- Resolution: `PySubtrans/MKV/Config.py` defines `OPENAI_DEFAULT_MODEL`, `CLAUDE_DEFAULT_MODEL` and
  `GEMINI_DEFAULT_MODEL`, and `MODE_TO_DEFAULT_MODEL` is built from them. exsubs, transubs,
  gpt_subtrans, gemini_subtrans, claude_subtrans, `batch_translate.py` `DEFAULT_OPTIONS` and the
  OpenAI and Claude providers read them. Env var overrides are unchanged.
- Evidence: `tests/PySubtransTests/test_CliDefaultModels.py` (fails when a literal drifts);
  `make check && make test` 477 passed; CI on PR #19. Built and reviewed by `/ship:roadmap-batch`
  (self mode, Claude cold review LGTM).

## 2026-11-17: D2.1 Decide how boolean env vars parse (steering)

- [D2.1][owner] Decide which spellings count as true everywhere, and whether the provider default may
  change for existing setups. Gate: the decision recorded in `docs/ROADMAP_LOG.md`.
- **Decided 2026-11-17 (owner):** `1/true/yes/on`, case-insensitive, count as true in every script and
  provider (D2.2 builds it). Not taken: a strict `GEMINI_USE_VERTEX` in the providers, or exact `True`
  only. A user who exported `GEMINI_USE_VERTEX=true`, as `scripts/exsubs.py:709` and `readme.md:132`
  advise, now gets Vertex in `batch-translate` and `gemini-subtrans` too.

## 2026-11-17: E2.1 Choose the first ikonsub version (steering)

- [E2.1][owner] Choose the first ikonsub version. Gate: the choice recorded in the log.
- **Decided 2026-11-17 (owner):** `0.1.0`. Not taken: `1.6.0` (continuing LLM-Subtrans' numbering) or
  `1.0.0`. Today the wheel says `0.0.1.devN` (no tags) and `PySubtrans/version.py` says `v1.5.6`.

## 2026-11-17: E5.13 Trim AGENTS.md (dropped in steering)

- [E5.13][desk] Trim AGENTS.md (10615 bytes, budget 8000): move detail to its topic doc or the log.
  Gate: `wc -c AGENTS.md` at most 8000, with every rule still in `AGENTS.md` or linked from it.
- **Decided 2026-11-17 (owner):** dropped. `AGENTS.md` is a symlink to `CLAUDE.md` (11261 bytes), and
  the contract's `claude-md` size limit is 24000 bytes, which `/ship` enforces.
