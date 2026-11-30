# Project Roadmap

> NemuGraph is a local-first, AI-assisted manga nemu (storyboard) harness: a
> standalone Python Core for creative structure, durable workflow orchestration,
> and future composition, with Krita as the editor.

## Milestones

- [x] **v1-01 Project Foundation and Architecture** — installable offline Core with typed configuration, JSON Lines logging, stable error taxonomy, and AST-enforced package boundaries.
- [x] **v1-02 Domain Models and Project Persistence** — versioned storyboard schemas with v1 read-through migration, visual-bible/asset/editor sidecars, and atomic verified revision publication.
- [x] **v1-03 LangGraph Workflow Runtime** — durable chapter runs on the official SQLite saver, deterministic effect receipts, optional concept approval interrupts, and CLI/service start, status, and resume.
- [x] **v1-04 Script Ingestion and Narrative Planning** — real script parsing, narrative plan, and continuity stages through injected LLM provider ports, replacing the offline stubs.
- [ ] **v1-05 Visual Generation** — ComfyUI render adapter with persisted dispatch intent, backend reconciliation, and immutable media staging.
- [ ] **v1-06 Composition and Export** — deterministic page layout, layered page assembly, and flattened export artifacts.
- [ ] **v1-07 Read-Only Local API** — authenticated localhost API v1 for project and revision reads, as defined by `docs/krita-contract.md`.
- [ ] **v1-08 Krita Plugin Integration** — editor-side plugin that consumes API v1 without embedding Qt or Krita SDK code in the Core.
- [ ] **v1-09 Multi-Chapter Orchestration and Review** — project-level runs, cross-chapter continuity, and persisted review decisions.

## Completed

| Milestone | Date |
|-----------|------|
| v1-01 Project Foundation and Architecture | 2026-11-29 |
| v1-02 Domain Models and Project Persistence | 2026-11-29 |
| v1-03 LangGraph Workflow Runtime | 2026-11-30 |
| v1-04 Script Ingestion and Narrative Planning | 2026-11-30 |
