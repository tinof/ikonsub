# ikonsub Roadmap

This is the single source of truth for open `ikonsub` work. Closed steps, measurements and long
evidence are in [`docs/ROADMAP_LOG.md`](docs/ROADMAP_LOG.md).

> **North star:** Finnish (and other) subtitles from MKV and subtitle files that stay in sync with the
> audio and read comfortably, judged by `tools/subtitle_metrics.py` on real episodes and by runs that
> finish without manual retries.

Status meanings: **Open** has not shipped; **Partial** has useful pieces in place but does not meet
the gate; **Core complete** meets the gate but keeps named follow-up work; **Deferred** is
intentionally not scheduled. Items with no step left move to the log.

**Step format.** Every open step is one line that `/ship:roadmap-next` reads:
`- [<ID>][tags] <step>. Gate: <evidence>.` with an optional `Needs: <ID>[, <ID>]` for a prerequisite
(`Needs: <ID> (code)` also accepts a step that has landed with its gate pending). IDs are
`<item>.<n>` (for example `D1.2`), assigned once and never reused or renumbered. A new step takes 1 +
the highest number ever used for that item in `ROADMAP.md`, `docs/ROADMAP_LOG.md` and `Roadmap-Step:`
commit trailers. A step without a gate, or with `Gate: TODO(owner)`, waits for the owner.

| Tag | Meaning |
|---|---|
| `desk` | Code or doc work; needs nothing |
| `owner` | Needs the owner: a decision, material or a test only they can run |
| `reassess` | A stop point: its outcome decides what follows, so the next run re-plans |
| `live` | A paid provider run: needs credentials (probe `credentials`) and the media tools (probe `media-tools`). Paired with `owner` until the owner approves its scope and budget in a Decided bullet |
| `api-key` | Needs a Gemini API key in the environment (probe `gemini-api-key`): the Developer API path, which Vertex runs do not exercise |
| `batch` | Routed to an unattended `/ship:roadmap-batch` run; set by `/ship:roadmap-init` or `/ship:roadmap-assess` with the owner's yes |

**How to update.** Format: `~/.claude/skills/ship/reference/roadmap-format.md`. This file holds open
work only; closed steps, Done notes and measurements go to the log.
- When a step ships, `/ship` removes its line, rewrites the item's Status to its current state (at
  most three lines), and adds the step's full text with the gate evidence to the log under
  `## <date>: <ID> <title> (PR #<n>)`.
- A step whose gate needs evidence that does not exist yet stays, with `Landed: PR #<n>; gate
  pending.` appended.
- An item with no steps left moves to the log.

**Next up** is a checkpoint: `/ship` promotes it when a step ships, or writes a **Reassess** line when
what it learned changes the plan, and `/ship:roadmap-next` confirms it instead of re-ranking unless
something changed. A **Checked** bullet (date, commit, `file:line`) on each examined item lets a later
run re-check only what changed since that commit.

### Next up (checked 2027-01-02 at main@f5da8d4)
<!-- roadmap-next: rev=7 scope=all config=897c8c15b35f probes=credentials:ok,gemini-api-key:fail,media-tools:ok ready=0d40127761a8 -->

1. **E5.5 Split `translate_srt_file` by phase** (priority 2, Focus). Gate: `make check && make test`,
   behaviour unchanged. Why: the first startable Focus step and the longest function left (176
   statements). Branch `refactor/e5-5-split-translate-srt-file`. Release: none.
2. **E5.17 Add the four translator modules to the Tier 2 lists** (priority 2, Focus). Gate: both lists
   name the four files; `make check`. Why: retry code from E5.4 gets the stricter review. Branch
   `chore/e5-17-tier2-translator-modules`. Release: none.
3. **F8.8 Measure the episode context and set its defaults** (priority 3, Focus). Gate: the measurement
   and the decisions in the log. Why: it decides F2, F3 and F7.2; capped at $8. Branch
   `feat/f8-8-measure-episode-context`. Release: minor if a default changes, else none.

### Waiting for the owner

Steps that need a decision, material or a test only the owner can provide. Other steps of the
same item stay startable. `/ship:roadmap-next` reads this list; remove an entry when it is settled.

- **D3.2, F2.2, F3.1, F4.2: paid live runs.** Run them, or approve a scope and a budget for an
  agent run; `/ship:roadmap-batch` never starts them. D3.2 and F4.2 also need a Gemini API key in
  the environment.

## Priorities

Order (2026-11-05, owner's choice): failures that end or silently degrade a run first, then the
measurement every quality change needs, then maintainability, then translation-quality features,
then throughput and releases. Configuration consistency (D4) ended on 2026-11-27 (owner): one
default per provider and one boolean parser shipped (in the log). On 2027-01-02 (owner) F7 and F8
moved to translation quality: F8.8 decides whether F2 and F3 are built. Quality baseline (E3) ended
on 2027-01-02 (owner): its gate is met (in the log). The first release, 0.1.0, shipped on 2027-01-02
(E2.3, in the log), so priority 4 holds throughput only (owner, 2027-01-02).

1. **Run reliability** (D3). A transient provider error or an API change must not end a
   run, and a failed run must not start over from zero. Outcome: A dropped connection or a provider
   API change no longer ends a translation, and a failed run picks up where it stopped. Gate: each item's tests, plus one live run per
   provider path that D1 and D3 touch.
2. **Maintainability** (E5). One copy of the shared pipeline code, files and functions within
   the size limits, no orphan TODOs. Outcome: The pipeline code exists once, files and functions fit
   the size limits, and no unexplained TODO remains. Gate: `make check` with PLR0915 on and no markers left.
3. **Translation quality** (F8, F7, F2, F3, F9). Whole-episode context, a global glossary and smarter
   batching, each behind a
   setting until measured. Outcome: Names stay spelled the same through an episode, each change
   proven on the baseline before it becomes the default. Gate: `subtitle_metrics` on the E3.4 baselines
   no worse, and the targeted metric better.
4. **Throughput** (F4). Parallel Gemini batches on an API key. Outcome: An API-key user gets the
   fastest safe batch mode by default. Gate: a measured default for F4.

**Focus (set 2027-01-02):** F8.8, F9.2, E5.17, E5.5; F8.8 decides the episode-context default and
whether F2 and F3 are built, F9.2 follows on the same baselines, and the E5 steps finish Maintainability.

## Defects

### D3: Gemini API-key path uses v1alpha and a deprecated harm category

- **Status:** Partial; the API-key path uses the SDK default API version and no civic-integrity
  setting (D3.1, in the log). Open: D3.2, the live API-key run that confirms it.
- Until D3.1 the API-key client pinned `api_version = "v1alpha"`; the SDK default is `v1` since
  google-genai 3.0 (the `-latest` aliases exist only on `v1beta`), and it sent the deprecated
  `HARM_CATEGORY_CIVIC_INTEGRITY` setting. Nobody has run the API-key path on `v1` live yet.
- [D3.2][owner][live][api-key] One live API-key run with `thinking_level` set that translates a batch
  on the SDK default `v1`; revert D3.1 if it fails. Gate: the run's result in the log. Needs: D3.1.

## Features

### F2: Global glossary pre-pass

- **Status:** Open; from `development-ideas.md` idea 3.
- The context window carries names from the previous batch only; a name from batch 1 can be spelled
  differently in batch 4. Parallel batches (F8) see none of each other's Finnish, so the glossary
  matters more there. With the whole episode as context (F8.7) a batch sees every source name, but
  still not how another batch translated it, so F8.8 shows whether the pre-pass is worth building.
- [F2.1][desk] A pre-pass with a cheap model extracts names and terms from the whole file into the
  existing `names` setting, behind a `glossary_prepass` setting (default off). Gate: `DummyProvider`
  tests showing the glossary reaches every batch prompt. Needs: F8.8.
- [F2.2][owner][live][reassess] Measure name-spelling variants with and without the pre-pass on a reference
  episode, and set the default from the result. Gate: the measurement in the log. Needs: F2.1.

### F3: Semantic batch boundaries

- **Status:** Partial; long scenes split at the longest gap, near the middle on ties (PR #3).
- `development-ideas.md` idea 2 also proposes splitting where the topic changes, using embeddings. A
  split point matters less when every batch sees the whole episode (F8.7).
- [F3.1][owner][live][reassess] Measure batch sizes and split points on a dense documentary with the
  context F8.8 chose, and decide whether a semantic split is worth building. Gate: the measurement
  and the decision in the log. Needs: F8.8.

### F4: Parallel Gemini batches on an API key

- **Status:** Open; workers share RPM pacing since PR #5 and the docs say so (F4.1, in the log),
  but parallel stays Vertex-only until F4.2 measures it on an API key.
- **Decided 2026-12-21 (batch, recommended; owner may override):** F4.1 closes as done without a
  PR of its own: PR #42 fixed the docstring and PR #59 the README text. Not taken: a new README
  sentence on shared pacing.
- [F4.2][owner][live][api-key][reassess] Measure throughput and 429s for parallel and sequential runs on a Gemini API
  key, and set the default from the result. Gate: the measurement in the log. Needs: F4.1.

### F7: The Finnish instructions are written for older models

- **Status:** Partial; plain Finnish instructions shipped (F7.1, in the log), not yet measured on Gemini.
- Rule 4 (`instructions/instructions_fi.txt:26`) keeps names "samalla tavalla kuin
  `<previous_lines>`-lohkossa", but `context_lines` defaults to 0 and parallel batches never send
  that block, so in a default run the rule points at nothing.
- **Decided 2027-01-02 (owner):** F7.2 runs as an agent run after F8.8 has set the context default:
  one Gemini Helium low run per reference episode, stopped at $2 in total. Not taken: the owner runs it.
- [F7.2][live] Rule 4 points at the earlier context the prompt does carry (`<history>`, the names
  list, `<previous_lines>` when present). Gate: rule 4 names `<previous_lines>` only as optional and
  the `**KONTEKSTI**` list is unchanged, so the system prompt stays the same for every batch;
  `make check && make test`; `subtitle_metrics` on one live Gemini Helium run no worse than the E3.4
  Helium baseline. Needs: F8.8.

### F8: Claude batches run one at a time

- **Status:** Partial; parallel Claude batches (F8.2), opt-in fast mode (F8.3) and the whole episode
  as shared, cached context behind `EPISODE_CONTEXT`, default off (F8.7), are in the log. Open: F8.8
  measures the episode context and decides the defaults.
- A Claude run streams about 92 output tokens a second through one connection: 105 requests and
  112,240 output tokens took 20 minutes. Batch size does not change that; concurrency does.
- F8.2 fixed the three flaws parallel Claude runs had: the history is capped at 1,500 tokens
  (`PySubtrans/MKV/Config.py:99`), `parallel_warmup` lets one batch write the cache
  (`PySubtrans/ParallelTranslation.py:169`), and `instructions/instructions_fi.txt:12` describes
  `<history>` for both modes.
- Each parallel batch gets its own uncached slice of earlier source lines: about 1,500 tokens on
  Claude, up to 10,000 on Gemini (`PySubtrans/ParallelTranslation.py:30`). None sees the lines after
  it. On 2026-12-20 the largest Gemini Helium run sent 702,203 input tokens in 39 requests, none cached.
- Opus 5.6, Sonnet 5.6 and Helium take 1M tokens of context and charge 5% of the input price for a
  cached prefix (checked 2027-01-01). Helium caches only by itself, from a shared prefix of 4,096 tokens.
- **Decided 2027-01-02 (owner):** F8.8 runs as an agent run: both reference episodes on Sonnet 5.6 low
  and Gemini Helium low with the episode context, plus the blind judge, stopped at $8 in total. Not
  taken: the owner runs it; not this week.
- [F8.8][live][reassess] Measure F8.7 on Sonnet 5.6 low and Gemini Helium low against the E3.4
  baselines (input and cached tokens, cost, retries, `subtitle_metrics`, blind judge, spelling of
  names and terms), set each default, and decide whether F2 and F3 are still needed. Gate: the
  measurement and the decisions in the log. Needs: F8.7, E3.4.

### F9: One failed line regenerates its whole batch

- **Status:** Partial; F9.1 retries only the rejected lines behind `REPAIR_LINES`, default off (in
  the log). Open: F9.2 measures it and decides the default.
- On Sonnet 5.5, 29 to 36% of raw replies exceeded the 15 cps budget (F6.3, in the log) and were left
  to `fix-finnish-subs`. On Opus 5.5, effort medium cut cues over 17 cps from 10.8% to 0.5%, at twice
  the cost and with more lost meaning (F8.1, in the log). Neither is measured on the 5.6 models.
- **Decided 2027-01-02 (owner):** F9.2 runs as an agent run: both reference episodes on Sonnet 5.6 low
  with `REPAIR_LINES`, and on effort medium without it, stopped at $6 in total. Not taken: the owner
  runs it; not this week.
- [F9.2][live][reassess] Measure F9.1 on Sonnet 5.6 low, and effort medium without it, against
  the E3.4 baseline (requests, cost, cues over 17 and 25 cps, judge). Decide the `REPAIR_LINES`
  default, the effort, and whether a condensing pass for lines between 15 and 25 cps follows. Gate:
  the measurement and the decisions in the log. Needs: F9.1, E3.4.

## Engineering backlog

### E5: Code size

- **Status:** Partial; the lint, the move gate and the splits of every non-test file over 800
  lines and of seven long functions are in the log. Open: two marked functions (E5.5, E5.6) and the
  Tier 2 lists for the new translator modules (E5.17).
- **Decided 2026-12-21 (owner):** `scripts/pipeline_helpers.py`, `scripts/vertex_setup.py` and
  `scripts/transubs_helpers.py` are Tier 2 paths and in `FINNISH_PIPELINE_FILES` (PR #72).
- **Decided 2027-01-02 (owner):** the four modules split out of `SubtitleTranslator.py` join the Tier 2
  paths, because the retry code they hold is part of the Finnish readability contract. Not taken: the
  normal review.
- **Checked 2027-01-02 @f5da8d4:** `transubs` also clamps the minimum batch size differently: it keeps an
  explicit `MIN_BATCH_SIZE` above the maximum, `_resolve_batch_sizes` (`scripts/pipeline_helpers.py:488`)
  lowers it. Tests patch `SubtitleProject`, `init_options`, `init_translator`, `preprocess_subtitles` and
  `batch_subtitles` on the script module (`tests/PySubtransTests/test_CliPipeline.py:498`), so a phase
  function that calls them stays in that script (E5.5, E5.6).
- [E5.5][desk] Split `translate_srt_file` (176 statements, `scripts/transubs.py:100`) by phase. Its
  batch-size rules differ from `_resolve_batch_sizes` for parallel runs outside large-context mode
  (Gemini 180 or 220 lines and OpenAI 100, not 150), so calling that helper changes behaviour. Gate:
  `make check && make test`, behaviour unchanged. Needs: E5.3.
- [E5.6][desk][batch] Split `translate_subtitles` (123 statements, `scripts/exsubs.py:239`) by phase. Gate:
  `make check && make test`, behaviour unchanged. Needs: E5.2.
- [E5.17][desk] Add `PySubtrans/BatchRetry.py`, `PySubtrans/ParallelTranslation.py`,
  `PySubtrans/StreamingUpdates.py` and `PySubtrans/TranslatorBase.py` (E5.4) to the Tier 2 paths in
  `.claude/workflow.md` and to `FINNISH_PIPELINE_FILES`
  (`tests/PySubtransTests/test_WorkflowContract.py:14`), as the script helper modules were in PR #72.
  Gate: both lists name the four files; `make check`. Needs: E5.4.

## Explicit non-goals

- No GUI and no Windows support: ikonsub is a CLI for Linux and macOS.
- Only the Gemini, OpenAI and Claude providers.
- Nothing is merged from or sent to upstream LLM-Subtrans.
