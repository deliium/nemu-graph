# Phase 3: Durable workflow and page redirection — v1-08-panel-direction-visual-language

Plan: [v1-08-panel-direction-visual-language](index.md)  
Tasks: 5–6  
Depends on: Phase 1 / Tasks 1–2 and Phase 2 / Tasks 3–4

## Objective

Publish a read-only, immutable direction artifact from an explicit Core workflow. Redirect one page from an exact previous plan while retaining every other page unchanged.

## Current-Code Evidence

| Path | Symbols | Reuse |
|---|---|---|
| `src/nemu_graph/workflows/chapter_workflow.py`, `workflow_state.py`, `workflow_nodes.py` | `build_chapter_graph`, `initialize_state`, `StageDeps`, `StageNodes`, `_direction` | Standalone continuity route, checkpoint selector digests, marker/backing checks, and interrupted publication recovery. |
| `src/nemu_graph/services/workflow_runs.py`, `workflow_effects.py` | `StartWorkflow`, `GenerationBinding`, `GenerationUnit`, `GenerationUnitRecord`, `ContinuityStore` | Typed selectors, verified gateway identity and independent domain publication ports. |
| `src/nemu_graph/repositories/workflow_sqlite.py`, `concept_sqlite.py` | `WorkflowRuntimeRepository`, `_RunStore`, `_GenerationStore._validate_unit_scope`, `SQLiteConceptStore` | Write gate, schema migrations, verified units and validated immutable seed registration. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/cli.py` | `open_workflow_service`, `policy_from_settings`, `read_continuity`, `read_story_plan`, `verify_concept_ancestry` | Composition, provider policy, read-only lookup, approved ancestry, and CLI JSON/error conventions. |

## Files to Change

| Path | Action | Required change |
|---|---|---|
| `src/nemu_graph/services/workflow_runs.py`, `workflow_effects.py`, `generation_gateway.py`, `generation_report.py` | Modify | Versioned selectors, artifact/store contracts, per-page unit identity and usage reporting. |
| `src/nemu_graph/repositories/panel_direction_sqlite.py` | Create | Immutable seed/page/manifest storage, verified lookup, and transactional writes. |
| `src/nemu_graph/repositories/workflow_sqlite.py` | Modify | Registry shape/migration, seed registration, unit scope validation, session and read-only store exposure. |
| `src/nemu_graph/workflows/chapter_workflow.py`, `workflow_state.py`, `workflow_nodes.py`, `workflow_runtime.py` | Modify | Opt-in route, graph state, effect validation/resume, and completion projection. |
| `src/nemu_graph/transport/workflow_runtime.py`, `src/nemu_graph/cli.py` | Modify | Initial run, redirect, and read commands, injection, and gateway producer. |
| `tests/test_panel_direction_workflow.py`, `tests/test_panel_direction_cli.py` | Create | Real storage/replay and entry-point acceptance using a mocked provider. |
| `docs/workflow-runtime.md`, `docs/project-format.md` | Modify via `/aif-docs` checkpoint | Commands, contract, limits, scope and compatibility. |

## Task 5: Add a durable page-unit workflow

### Intent

Reuse existing scheduler and gateway behavior, and make the output visible only after verified publication.

### Implementation Steps

1. Add opt-in `generation_mode="panel-direction"` and frozen `DirectionRunInputsV1` to `StartWorkflow`: version, StoryPlan and continuity IDs, visual revision, ordered seed digests addressed by one-based page number, optional `(parent_direction_id, page_number, redirect_input_digest)`. Require structural mode, no concept/approval flags, and matched scope/selector variants; reject selectors in old modes. Append a new canonical registry request variant and binding schema version for this recipe (`source_kind="direction_input"`); existing serialized variants and effect keys must remain byte-compatible.
2. Add `PanelDirectionStore` in `services/workflow_effects.py` for immutable run seed registration, seed lookup by registered page, `publish(run_id, effect_key, manifest, new_pages)`, and verified read by run or direction ID and page. Implement `SQLitePanelDirectionStore` with additive workflow-effects migration: content-addressed seed and page blobs, direction manifests, and unique run links. Load exact seed bytes by run/page selection and verify digest, sizes, scope and shape. Register the run, generation binding, and immutable seeds/redirection input atomically under the existing write gate; on an identical replay reuse the registration; on a changed run ID binding use `workflow_conflict`. Never store source paths or rendered LLM messages; the seed stores the verified bounded creative projection.
3. Add `direction_page` generation units scoped to graph stage `direction` with `slot=ordinal=page_number`. In `_validate_unit_scope` verify stage/mode, registered page digest and bound redirect subset; include registered selector digest and ordered upstream digests in the run-scoped effect key. Add a distinct cache namespace for the page-local seed, input/template/schema/policy identity, and a redirection context digest (parent/page/note). Old namespace/key functions remain unchanged for old requests. Use the gateway unit route (`generate`/`recover`), which keeps unit results separate from one final graph receipt. This layer registers and verifies units and reuses the existing ledger; do not add a parallel call or retry loop. Extend `generation_report.py` for direction units so existing `workflow usage` represents actual paid attempts/cache/recovery without exposing content.
4. Add `load → direction → END` to `build_chapter_graph` for this recipe, using existing `StageNodes`; mark all other stages skipped. Checkpoint only one direction binding digest and the existing state scalars and artifact pointer. The recipe has no same-run continuity predecessor: verified external StoryPlan and continuity digests in the selector replace it for effect identity; keep old `direction_stub` routes unchanged. Mirror the continuity completion/backing guard and position `direction` as the terminal workflow artifact only for this opt-in mode.
5. In transport's `_PanelDirectionProducer` build every selected stage input and preflight budgets before dispatch. For each selected page in RTL page order, recover any verified result or call the gateway and materialize it. Under the existing gate, atomically publish all final page blobs, the ordered manifest, and the run link; then write the existing graph marker (`kind="panel_direction_v1"`, `direction_id` plus existing identity/upstream fields). Exact replay recovers the verified publication before issuing gateway calls, including a crash after SQLite publication but before the graph receipt. Readers expose that publication only once the matching verified receipt exists; once it does, no checkpoint or provider is needed for reads. A malformed marker/backing pair is `storage_error`.

### Required Interfaces and Contracts

- One dispatch unit per selected page on a cold run; safe repair/throttle is gateway-controlled. A fresh initial direction run selects every page. Redirect selects one. Results can be durable before final publication, but there is no partially readable chapter. `workflow status`, `resume --continue`, and `usage` operate on the registered run; no new scheduler or raw input in checkpoints.
- Migrate on write using the existing version gate and leave old read-only routes alone. Open direction reads read-only with the existing verified-store pattern. A page read verifies manifest, receipt, selected page bytes and their linkage; reads by run expose no mutable creative head.

### Requirement Evidence

- Original Request, index cases A, C–G; `docs/workflow-runtime.md` §Process and storage model, `.ai-factory/RULES.md`, and v1-04 attempt/cache contract.

### Error Handling and Logging

- Preserve busy/conflict/storage/interrupted codes and gateway terminal disposition. An ambiguous paid effect is never resent; an interrupted acknowledgment is recovered without a new call. Emit DEBUG `direction_unit_recovered` and INFO `direction_published`; use only run/stage/status and artifact ID. Never log source, note, paths, reply, prompt or exception text.

### Tests

- `tests/test_panel_direction_workflow.py`: run the verified predecessor fixtures with a fake `StructuredLLMProvider` and real SQLite/LangGraph, assert schema-valid page/manifest and direction-only stages, usage, no partial visible artifact on later-page failure, exact resume/replay, crash after successful page and after publication before receipt, ambiguous intent refusal, altered seed/manifest rejection, and old effects DB migration on write.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` can complete and recover a direction-only run, publish immutable verified output, and leave existing workflow routes and creative revisions intact.

### Verification

- `python -m pytest -q tests/test_panel_direction_workflow.py tests/test_workflow_restart.py tests/test_workflow_effects.py tests/test_story_plan_workflow.py tests/test_continuity_workflow.py tests/test_concept_workflow.py tests/test_generation_report.py` — replay, legacy mode and usage coverage pass.

## Task 6: Expose page-scoped redirection and readback

### Intent

Deliver an explicit Core entry point that reruns the creative decisions for one page from an exact parent plan.

### Implementation Steps

1. Add thin `src/nemu_graph/cli.py` handlers and transport DTOs/functions `start_panel_direction`, `redirect_panel_direction`, and `read_panel_direction`. CLI forms below use existing `workflow` JSON and error conventions, `--project-root` and typed canonical IDs. Direction is explicitly requested and uses the configured structured provider only on cache miss; mock via existing provider injection in tests. Read and status need no provider.
2. For an initial run, derive project/chapter/base scope and StoryPlan from the immutable continuity run. `--visual-revision-id` defaults to the continuity base and may select only an attested approval-only descendant; callers must specify it to use approvals added after the base. Resolve and verify Markdown and evidence using Task 2. Before registration, validate and pin the selector, mode, provider policy and all seed digests.
3. For redirection, verify the exact parent manifest and selected page and require its immutable upstream seed plus nonblank artist note (maximum 512 characters, no paths or image attachments). Use the parent's pinned context, preserving fixed page/beat/text/turn constraints. Add prior creative decisions and note to the selected input digest, never to other page units. On a new run, read only the selected parent's page payload/seed and copy other page references from its verified manifest. Substitute the target page digest, record parent/target, and publish as a new immutable chapter manifest; if target bytes happen to be equal, the child can reference the same blob and still records lineage. An inherited page may be redirected later by looking up its seed by the manifest's pinned digest and verifying it against the original registration; a child does not rebase approvals or upstream inputs.
4. Fail closed for unknown page/parent, conflicting run ID, and proposed edits that move a reveal or text to another page. Allow explicit branching from any published parent direction ID with a fresh run ID. No project-head change, approval operation, auto-reflow, or chapter-wide regeneration. Existing `workflow resume --continue` uses the registered inputs; no original paths are replayed.
5. Run the required `/aif-docs` checkpoint after behavior is verified. Document exact commands, typed JSON contract, page refresh semantics, compatibility, SFX marker, verified input paths, and stored-vs-logged material in `docs/workflow-runtime.md` and `docs/project-format.md`.

### Required Interfaces and Contracts

```text
nemu workflow direction-start --project-root ROOT --run-id UUID --continuity-run-id UUID --script-input OWNED_PATH --continuity-input OWNED_PATH [--visual-revision-id UUID]
nemu workflow direction-redirect --project-root ROOT --run-id UUID --parent-direction-id SHA256 --page POSITIVE_INT --note TEXT
nemu workflow direction --project-root ROOT (--run-id UUID | --direction-id SHA256) [--page POSITIVE_INT]
```

- Start and redirect return existing run status JSON. Read returns the verified direction ID and manifest or the selected page plus its direction ID and page digest. Use existing root/format/log options. For a known incomplete run return `invalid_data` with a fixed not-ready message; missing IDs/page use `not_found`; changed input on the same run uses `workflow_conflict`, with no side effects.

### Requirement Evidence

- Original Request, index cases D–G. The v1-07 exact-version approval contract explains why refreshing pinned visual evidence is a new initial run rather than a side effect of redirection.

### Error Handling and Logging

- Emit INFO `direction_page_redirected` with allowlisted run/artifact/status fields after publication and DEBUG for read disposition. Do not log notes, text, raw diagnostics or prompt output. A failed child leaves parent output and all page blobs intact.

### Tests

- Extend `tests/test_panel_direction_workflow.py`: two-page real fixture, initial run then redirect one page, one cold selected-page call and none for the other page, unchanged sibling digest/bytes and panel IDs, exact text/continuity preserved, target-only change and parent retention. Cover inherited-page redirect of a child, identical request replay, changed note on same run, unknown target, rejection of attempted cross-page edits, and unchanged creative head. Use `tests/support.py` fixture publication helpers. `tests/test_panel_direction_cli.py`: validate selectors and JSON exit mapping, read without a provider and after removing authoring inputs, and no usage of renderer or external sockets.

### Acceptance Criteria

- `v1-08-panel-direction-visual-language` is usable via the Core CLI: a single page can be redirected from a published parent, with exactly the selected page recomputed and siblings retained byte-for-byte.

### Verification

- `python -m pytest -q tests/test_panel_direction_workflow.py tests/test_panel_direction_cli.py tests/test_cli.py tests/test_logging.py` — targeted revision, readback, and safe logs pass.
- `python -m pytest -q`, `python -m ruff check src tests`, and `python -m mypy` on `main` after the docs checkpoint — full offline suite, lint, and strict type checks pass.

## Phase Risks and Mitigations

- A crash between artifact publication and checkpoint acknowledgment could trigger a duplicate bill; recover from the verified publication or unit ledger before any external call.
- Rebasing the chapter during redirection could change siblings; pin the exact parent and reuse its page digests without materializing them.

## Phase Completion Checklist

- Tasks 5–6 meet acceptance and both verification gates pass.
- Update the applicable checkboxes in the `v1-08-panel-direction-visual-language` index after verified completion.
