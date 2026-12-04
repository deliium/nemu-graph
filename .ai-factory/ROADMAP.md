# Project Roadmap

> NemuGraph is a local-first, AI-assisted manga nemu (storyboard) harness: a
> standalone Python Core for creative structure, durable workflow orchestration,
> layered composition, and editor integration, with Krita as the editor.

## Milestones

Implementation status is separate from release acceptance. A checked milestone
means its plan ledger is implementation-complete; it is not proof that the
current candidate passes V1 acceptance. `v1-15` owns the SHA-bound release gate.

- [x] **v1-01 Project Foundation and Architecture** — installable offline Core with typed configuration, JSON Lines logging, stable error taxonomy, and AST-enforced package boundaries.
- [x] **v1-02 Domain Models and Project Persistence** — versioned storyboard schemas with v1 read-through migration, visual-bible/asset/editor sidecars, and atomic verified revision publication.
- [x] **v1-03 LangGraph Workflow Runtime** — durable chapter runs on the official SQLite saver, deterministic effect receipts, optional concept approval interrupts, and CLI/service start, status, and resume.
- [x] **v1-04 LLM Gateway and Token Efficiency** — bounded structured generation, durable attempt/cost accounting, admission budgets, cancellation, and source-free replay.
- [x] **v1-05 Script and Narrative Planning** — Markdown script ingestion, story plans with scenes/beats/page allocations, exact failure anchors, and cache/recovery validation.
- [x] **v1-06 Visual Continuity** — chapter continuity artifacts with exact upstream pins and validated incoming/outgoing state.
- [x] **v1-07 Concept Art and Visual Development** — versioned Visual Bible candidates, artist media, separate approval records, and freshness pins.
- [x] **v1-08 Panel Direction and Visual Language** — renderer-neutral panel direction with stable panel IDs and deterministic evidence.
- [x] **v1-09 Structural Nemu Layout** — deterministic RTL SVG pages with content-addressed layout, template ranking, and offline rebuilds.
- [x] **v1-10 ComfyUI Render Backend** — opt-in draft rendering with a durable render journal, prompt IDs, reconciliation, and immutable media.
- [x] **v1-11 Layered Page Composition and Export** — deterministic OpenRaster, PNG, PDF, layer-map, and text-source publication per page.
- [x] **v1-12 Review and Incremental Revision** — scoped human review, single-panel revisions, durable decisions, and accepted-review export.
- [x] **v1-13 Krita Plugin and Local API** — authenticated loopback API, opt-in command extension, packaged PyQt5/PyQt6 docker, verified import, sync, and concept actions.
- [x] **v1-14 End-to-End MVP** — implementation-complete project-to-export journey with optional concept art and editor handoff. V1 release sign-off is tracked by v1-15.
- [ ] **v1-15 Release Stabilization** — final V1 acceptance: clean locked installs, installed-CLI journey, real Krita/ComfyUI checks, strict gates, and SHA-bound evidence.

## Release acceptance

V1 is not accepted until the v1-15 ledger and `docs/v1-release-evidence.md`
record a passing candidate. Multi-chapter orchestration, LoRA training, a full
VLM reviewer, an agent swarm, and cloud infrastructure stay outside this release.

## Recorded implementation checkpoints

| Milestone | Date |
|-----------|------|
| v1-01 Project Foundation and Architecture | 2026-11-29 |
| v1-02 Domain Models and Project Persistence | 2026-11-29 |
| v1-03 LangGraph Workflow Runtime | 2026-11-30 |
| v1-04 Script Ingestion and Narrative Planning | 2026-11-30 |

Later bundles are implementation-complete according to their committed plan
ledgers. Those ledgers are not independently dated here and do not by themselves
certify release acceptance.
