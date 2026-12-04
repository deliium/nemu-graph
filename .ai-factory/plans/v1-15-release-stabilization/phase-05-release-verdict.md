# Phase 5: Freeze the candidate and decide from evidence

Plan: [index.md](index.md)  
Tasks: 9–10  
Depends on: Tasks 1–8

## Objective

Correct the published V1 story, verify one exact clean candidate and publish a reproducible release decision with separately scoped offline, loopback and real integration rows.

## Current-Code Evidence

| Path | Anchors |
|---|---|
| `README.md`, `docs/v1-mvp.md` | Install/test instructions, exact CLI path, historical metrics and opt-in examples. |
| `docs/krita-install.md`, `docs/krita-smoke.md`, `docs/krita-contract.md` | Verified-target claim, incomplete native checklist and read-only-by-default versus opt-in command contract. |
| `docs/architecture.md`, `.ai-factory/ARCHITECTURE.md`, `.ai-factory/DESCRIPTION.md` | Shipped-boundary status and future-client language; update factual contradictions without moving code boundaries. |
| `.ai-factory/ROADMAP.md`, `../v1-14-end-to-end-mvp/index.md` | Stale milestone numbering and stale plan header; task completion is distinct from release acceptance. |
| Independent audit §§3–4, 7, 9–11 | Historical fixture success, installation gap, unverified live claims, and need for a new exact SHA. |

## Files to Change

| Path | Action |
|---|---|
| `README.md`, `docs/v1-mvp.md`, `docs/architecture.md`, `docs/krita-contract.md`, `docs/krita-install.md`, `docs/krita-smoke.md`, `docs/comfyui-rendering.md` | Final documentation reconciliation and evidence links. |
| `.ai-factory/ROADMAP.md`, `.ai-factory/ARCHITECTURE.md`, `.ai-factory/DESCRIPTION.md`, `.ai-factory/plans/v1-14-end-to-end-mvp/index.md` | Reconcile plans/status and stale architecture descriptions through their owning workflow. Preserve historical requests/ledgers. |
| `docs/v1-release-evidence.md` | Publish audit crosswalk, exact tested SHA, commands, artifact hashes, live rows and verdict. |

## Task 9: Reconcile docs and freeze candidate

### Intent and requirement evidence

Close audit P1-1/P1-2/P1-3 and P2-1/P2-2/P2-3/P2-4 with claims that the release procedures can prove. Correct the V2 preflight API mismatch without changing V1 wire behavior.

### Implementation steps and contracts

1. At the required `/aif-docs` checkpoint, finish README and MVP install/smoke instructions from Tasks 3–4. Label cold `nemu plan` as provider-backed, the offline stub as incapable of publishing direction, and the offline fixture smoke with its exact cold-setup/replay boundary. Keep full-suite extras and optional runtime features distinct; link the SHA-bound evidence and place current commands before historical benchmark data.
2. Make `docs/krita-contract.md` describe authenticated read-only defaults, explicitly authorized `--commands` routes with reviewer identity, binary artifact responses/digest, and Core vs `.kra` ownership. In install and smoke docs, describe 5.2.13 Linux AppImage as the acceptance target and label the December 2 run historical, scoped to Xvfb, manual layer-selection fallback and fake rerender. Record current checks only when independently evidenced; label unsupported/unverified hosts and all simulated paths. Keep the current evidence section in the SHA-bound record so docs can link to it without embedding a self-referencing SHA. Fix ComfyUI docs to use only isolated loopback smoke and DeepSeek docs to require the explicit budget and authorization.
3. Update architecture docs to use present tense for shipped exports, API and host plugin, keeping transport ownership and Core boundaries. Reconcile roadmap numbering/names to the tracked v1-01 through v1-14 plan bundle titles, document implementation vs acceptance separately, link v1-15 as stabilization, and keep multi-chapter work outside this release. Correct v1-14 status to implementation complete, release sign-off tracked in v1-15; preserve task history and original request.
4. Freeze the evidence matrix below before measurement. Finish local implementation/docs commits on `main` and capture `git rev-parse HEAD` with clean tracked staged/unstaged status. Note unrelated untracked plans but build exclusively from `git archive "$candidate_sha"`. Task 10 builds and tests those archived files; keep measurements outside that tree until publication.

| Evidence row | Full V1 gate |
|---|---|
| Linux 3.12 and 3.13: hash-checked dependencies, clean install, full socket-disabled suite, exact mypy, Ruff lint and formatter | Required on both |
| Installed-wheel fixture journey and real loopback CLI lifecycle, including auth and token rotation | Required on both; label fixture cold setup |
| Runtime/spec byte parity, review identity/race, and packaged editor offline regressions | Required; distinct from native evidence |
| Real Krita 5.2.13 AppImage: actual edit/sync/save/reopen/attachment and integration walkthrough from Task 6 | Required; label renderer and inputs independently |
| Real loopback ComfyUI 0.47.0 publish and no-dispatch replay | Required |
| Explicitly authorized budgeted DeepSeek structured smoke | Optional; always disclose result |

### Errors and logging

Document historical reports with their known date, provenance and limitations. Correct contradictory claims regardless of external service availability. Do not infer a supported-target pass from a checked task or historic report.

### Tests, verification and acceptance

- Verify all linked docs and commands against actual help, generated OpenAPI and CI, including base versus full-suite extras. Run `git diff --check` and the contract suite before freezing.
- The docs tell a consistent install, API, roadmap and editor story; the candidate is immutable for Task 10 and ready to test by full SHA.

## Task 10: Verify frozen SHA and record release verdict

### Intent and requirement evidence

Meet the user's release acceptance gates on a specific candidate, using the independent audit as the pre-stabilization baseline. Publish statuses for integrations even if unavailable.

### Implementation steps and contracts

1. Execute Tasks 2–4 against the frozen candidate on both Linux Python 3.12 and 3.13: hash-locked source/wheel installs, socket-disabled full pytest with counts/skips, exact `.venv/bin/mypy --cache-dir /dev/null src/nemu_graph`, Ruff lint and formatting, installed wheel smoke and separately isolated real loopback from the wheel venv. Record review/API and offline editor regressions as their own rows. Preserve fixture input and output manifests' digests and command outcomes; historical timing and cost are not release thresholds.
2. Run the Task 6 native checklist on Krita 5.2.13 and the Task 7 real ComfyUI check when prerequisites are available. Run Task 8 only with separate current paid authorization and an approved budget. For each provider, write **PASS**, **FAIL** or **NOT TESTED**, with reason or measured facts. Record attempts, replay/receipt and preservation facts without saving credentials, raw provider payloads or artist content. If fixtures are used for Krita rendering or conceptual inputs, label those components individually.
3. In `docs/v1-release-evidence.md`, record full candidate SHA and branch, tested source-cleanliness/archive method, UTC date, platform, interpreter/tool/dependency versions, wheel and plugin zip hashes, sanitized commands and exit status, expected skips, audit/preflight crosswalk and the new verdict. Keep offline fixture/mock results, real loopback, native Krita, live ComfyUI and paid DeepSeek in distinct rows. Where permitted, attach or reference sanitized host observations and server submission accounting with capture dates and hashes.
4. Evaluate in order: any failed required row yields **FAIL**, even if other required rows were unrun; otherwise any required row without acceptable evidence yields **NOT VERIFIED**; all required rows passing yields **PASS (V1 accepted)**. Keep the optional DeepSeek result visible. If it reveals a defect in required behavior, document the defect in the affected required row with its own evidence. Narrower offline readiness can be reported separately.
5. If a confirmed fix is needed, return to the owning task and freeze a new SHA; retain old results as history and rerun the required checks. The attestation commit contains only `docs/v1-release-evidence.md` and, if tracked, the Task 10 progress checkbox; verify the candidate-to-attestation diff by path and content. Review the report against the tested candidate and artifact hashes. Do not tag, publish, push, or start V2 as part of recording the verdict.

### Errors and logging

One failed run cannot be overwritten with a simulation. Record known blockers (missing GUI, service, model, authorization or proof) and leave unknown metering unknown. Limit evidence to safe versions, counts, artifact IDs/digests and stable codes.

### Tests, verification and acceptance

- Exact candidate, commands and classification are independently reproducible from the evidence. Check the evidence-only diff and every acceptance row against the source SHA and artifacts.
- Offline suite, strict type/lint gates, verified installation, installed CLI outputs and real artist preservation are explicit gate results. Missing required integration evidence prevents a positive verdict. Both provider rows always have a status.

## Phase Risks and Mitigations

Committing `docs/v1-release-evidence.md` changes HEAD; the report explicitly names the already tested source artifact and marks its own follow-up as evidence-only. Eligibility cannot drift to untested code.

## Phase Completion Checklist

Docs are reconciled, the exact candidate and artifacts are identified, and the V1 verdict and full integration matrix are recorded. Do not mark release acceptance PASS unless its required rows pass.
