[← Krita install](krita-install.md) · [Back to README](../README.md)

# Krita release smoke checklist

## Recorded build

| Field | Value |
|---|---|
| Acceptance target | KDE Krita **5.2.13**, Linux x86-64 AppImage |
| Target runtime | Qt 5 / PyQt5, Python 3.9+ source compatibility |
| Historical 2026-12-02 Xvfb result | **Passed** the recorded host, import, save, sync, rerender, refresh, conflict and disconnect walk-through. This is scoped to that Xvfb build and does not certify the current release candidate. |
| Current V1 acceptance result | **NOT TESTED** — no interactive Krita 5.2.13 host was available while preparing the v1-15 candidate. |
| Recorded build | `krita 5.2.13 (git 6d3651a)` AppImage, Python `3.10.7`, Qt/PyQt `5.15.7`, Linux x86-64 |
| Probe | `plugins/krita/tests/host_probe.py` plus the repository smoke harness |

### Recorded host results

| Check | Result |
|---|---|
| AppImage launches headless under Xvfb | yes |
| `createDocument` / `openDocument` | yes |
| KRA annotation save/reopen round-trip | yes |
| Native layer UUID save/reopen round-trip | yes |
| Rename then reopen by UUID | yes |
| RGBA/U8 BGRA `setPixelData`/`pixelData` round-trip | yes |
| Real page-3 ORA opens | yes, 960 x 1440, 16 nodes, 7 role groups |
| `saveAs` new `.kra`, `save`, close, reopen | yes |
| Add hidden paint layer under `Generated Drafts`, readback, remove | pixel/parent/visibility checks passed |
| Packaged `nemugraph` plugin imported and docker instantiated | yes |
| Extension action creation | yes when a window exists; guarded when none |
| `PageWorkflow.import_page` with marked ORA | yes: 16 verified layers, 7 groups, annotation readback |
| Multiple valid panel tags | returned explicit `choose`, never first/last |
| `PageWorkflow.append_generated_draft` | yes: +1 hidden node under `Generated Drafts`, generated owner, 17 mapped layers |
| Missing generated-drafts group | explicit group created above Paper, then draft appended |
| Core page export over real loopback | succeeded; immutable manifest and members verified |
| Core page sync over real loopback | succeeded; new artist head persisted, sentinel pixel preserved |
| Core panel rerender with fake backend | succeeded; one submission, progress stage completed |
| Compatible variant listing after sync | one compatible draft returned |
| Variant download and additive attach | succeeded; 8 nodes/layers after group + draft insertion |
| Stale-head sync | `conflict` / `revision_conflict` |
| Unreachable Core | `URLError` classified as a network failure |
| Single panel tag selection in headless session | `manual` fallback; `setActiveNode` did not stick |
| Reopen final `.kra` | 8 nodes retained, working-map annotation present |
| `Document.setActiveNode` in this headless session | did **not** stick; `activeNode()` stayed `null` |

The selection result is why the plugin keeps the explicit **Layers-docker selection
+ Confirm active layer** fallback. A real interactive GUI session must record
whether `setActiveNode` succeeds there; the fallback is never inferred from names
or indexes.

Do not mark the plugin fully supported on a build until the remaining checklist
rows below are filled with that build's real output. Offline contract tests are
not a substitute for real GUI and layer operations.

## 1. Host probe

Run `plugins/krita/tests/host_probe.py` in the target build's Scripter.

- [ ] Record `krita_version`, `sys.version`, Qt, PyQt, platform.
- [ ] `open_document` is true.
- [ ] `annotation_round_trip` is true after save/reopen.
- [ ] `uuid_round_trip` is true after save/reopen.
- [ ] `pixel_round_trip` is true for RGBA/U8 BGRA bytes.
- [ ] Stop if annotation, UUID, or pixel round-trip fails.

## 2. Install and negotiate

- [ ] Build the zip with `package_plugin.py`.
- [ ] Install into `pykrita`, enable in Python Plugin Manager, restart.
- [ ] Docker appears under Settings → Dockers → NemuGraph.
- [ ] Connect with a bad token: `unauthorized`, no project data.
- [ ] Connect with the printed token: status `connected`.
- [ ] Read-only Core omits `editor_commands` and disables write buttons.
- [ ] Select the local workspace root; a root with another `project_id` is
      rejected and leaves sync/save disabled.

## 3. Loopback and artifacts

- [ ] Unsupported framing/origin/duplicate Host is rejected by Core.
- [ ] A second connection receives `GET /v1/.../jobs/{id}` while execute is still
      running.
- [ ] A downloaded ORA has the declared `Content-Type`, `Content-Length`, and
      SHA-256. A truncated download produces `digest_mismatch`/`network_error`.
- [ ] Startup token output is not present in captured JSON request logs.

## 4. Page import and working identity

- [ ] Open the real seven-group page-3 ORA from
      `tests/test_page_export_cli.py::test_krita_acceptance_package`.
- [ ] Hidden structural guides remain hidden; groups and offsets are retained.
- [ ] Each imported layer/group has one native UUID and one opaque tag.
- [ ] Save a new `.kra`; do not reuse an existing file.
- [ ] Reopen the `.kra`; annotation and UUIDs still resolve.
- [ ] Rename a layer and select by UUID: `activeNode()` matches.
- [ ] If selection does not stick, use the Layers docker and **Confirm active
      layer**; record the exact fallback path.
- [ ] Multiple valid panel layers require an explicit choice, never first/last.

## 5. Sync and conflicts

- [ ] Save As outside `krita/`, through a symlink, or onto an existing file is
      rejected; Core receives only `krita/<name>.kra`.
- [ ] Paint a sentinel pixel on an artist layer; **Sync page** publishes a new
      artist revision and the sentinel stays byte-for-byte.
- [ ] Reopen the new head and confirm the page mapping.
- [ ] Make the file dirty: sync requires an explicit save confirmation.
- [ ] Advance the creative head: sync returns `revision_conflict` and keeps the
      `.kra` intact.
- [ ] Remove a protected artist layer: sync blocks with a repair instruction.
- [ ] Simulate process death after local save and before reserve: the saved file
      and pending annotation remain recoverable.
- [ ] Simulate a lost Core response: same command ID returns the recorded receipt.

## 6. Render and draft refresh

- [ ] Regenerate one panel from the post-sync head; exactly one backend submit.
- [ ] UI remains responsive; status shows real stage/poll progress.
- [ ] Disconnect during execution; reconnect shows durable status.
- [ ] Attach the selected published variant: one new hidden layer under the
      generated-drafts group, new UUID/tag.
- [ ] Reveal it manually; prior generated layers and artist pixels are unchanged.
- [ ] Refresh the same draft twice: second action is a focus/no-op.
- [ ] Dirty/stale/ambiguous document: preview only, no mutation.

## 7. Concept and export

- [ ] Open an editable concept sheet; paint on it.
- [ ] Submit an explicit PNG snapshot; a new run registration is separate from
      approval.
- [ ] Reimport an approved reference as a new labeled layer; painted art stays.
- [ ] Stale/duplicate decision requires a fresh confirmation.
- [ ] Export ORA/PNG/PDF and verify immutable bytes.

## 8. Fixture-render operator helper

Task 6 uses `tests/krita_release_server.py` only for the native host's optional
fixture-render leg. It is not a product entry point and never replaces the real
ComfyUI check.

```sh
.venv/bin/python tests/krita_release_server.py \
  --project-root /tmp/opencode/krita-release/project \
  --bindings scripts/bindings.json \
  --reviewer-id aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa \
  --summary-out /tmp/opencode/krita-release/summary.json
```

It prints `NEMUGRAPH_API_PORT=` and `NEMUGRAPH_API_TOKEN=` for the docker and
writes only fixture submit counts and prompt IDs to the summary. Record the
result as fixture-backed, separate from a live ComfyUI submission.

## 9. Sign-off

- [ ] `python -m pytest` passes offline with sockets disabled.
- [ ] `python -m ruff check .`, `ruff format --check .`, `python -m mypy
      src/nemu_graph` pass.
- [ ] Record lint/type/test results and any unverified matrix rows.
- [ ] Record whether the optional live ComfyUI smoke ran.

Known limitations:

- Dialogue/SFX are raster lettering; native editable text is not promised.
- Krita 6.x/Qt 6 is not a supported target for this delivery.
- v1-12's current fixture `review-render` completion is not a live render; image
  regeneration goes through v1-10/v1-11 while decisions stay native.
