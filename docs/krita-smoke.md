[← Krita install](krita-install.md) · [Back to README](../README.md)

# Krita release smoke checklist

## Recorded build

| Field | Value |
|---|---|
| Acceptance target | KDE Krita **6.0.5**, Linux x86-64 |
| Target runtime | Qt 6 / PyQt6, Python 3.14 embedded, Python 3.9+ source compatibility |
| Current 2026-12-04 native result | **PASS (host actions)** — host probe, plugin import, docker construction, page-3 ORA import, KRA save/reopen, additive draft append, and sync planning/pending persistence. HTTP rerender/concept/export and full interactive GUI remain separately tracked. |
| Historical 2026-12-02 Xvfb result | **Passed** the older 5.2.13 walk-through; scoped to that build and not current acceptance. |
| Recorded build | `krita 6.0.5`, Python `3.14.10`, Qt/PyQt `6.12.1`, Linux x86-64 |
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

## 0. Current Krita 6.0.5 native run (2026-12-04)

Host: Krita **6.0.5**, embedded Python **3.14.10**, Qt/PyQt **6.12.1**, Linux
x86-64. PyQt6 came from the distribution package (`python-pyqt6`), matching the
host Qt6 libraries. The plugin keeps the PyQt5 fallback for Krita 5.

Run `plugins/krita/tests/host_probe.py` through `kritarunner` (or Scripter on an
interactive host). The page/save/sync probe used the exact acceptance ORA from
`tests/test_page_export_cli.py::test_krita_acceptance_package` and an
operator-local `kritarunner` wrapper; no product entry point launches Krita.

| Check | Result |
|---|---|
| Host probe: `createDocument`, annotation round-trip, layer UUID round-trip, BGRA pixel readback | PASS |
| `nemugraph`, client, docker, extension and `krita_host` imports | PASS |
| `NemuGraphDocker()` construction (`objectName=nemugraph`) | PASS |
| `QtTransport` construction and Qt major selection | PASS, Qt 6 |
| `ApiClient`/`QtTransport` capabilities against a live loopback Core | PASS: API v1, read-only extension, ORA/SVG media types |
| Real page-3 ORA verify/import | PASS: 960×1440, 16 nodes, 7 role groups |
| Save `.kra`, close, reopen | PASS: annotation, page identity and all 16 layer UUIDs match |
| Native node inspection after reopen | PASS: 16 nodes |
| Layer selection by UUID in this headless run | FAIL (documented manual Layers-docker fallback) |
| PNG decode via host adapter | PASS: 960×1440 RGBA |
| Add hidden generated draft under `Generated Drafts` | PASS: 18 layers, prior UUIDs preserved |
| Save/reopen after draft append | PASS: 18 layers, generated owner present, prior UUIDs preserved |
| Native sync plan from saved map and native layers | PASS: `can_sync`, one command, pending annotation persisted across save/reopen |
| HTTP command routes (rerender/concept/export) through the docker on this host | NOT TESTED in this run; capabilities/read transport passed |
| Interactive `setActiveNode` selection with a real window | NOT TESTED (manual fallback remains) |

## 1. Host probe

Run `plugins/krita/tests/host_probe.py` in the target build's Scripter, or via
`kritarunner` on Linux:

```sh
cp plugins/krita/tests/host_probe.py \
  ~/.local/share/krita/pythonscripts/nemugraph_host_probe.py
kritarunner -s nemugraph_host_probe
```

Krita 6 needs PyQt6 available to its embedded Python (distribution
`python-pyqt6`); Krita 5 uses PyQt5.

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
