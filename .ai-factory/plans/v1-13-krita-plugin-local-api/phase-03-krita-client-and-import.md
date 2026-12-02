# v1-13-krita-plugin-local-api — Phase 3: Krita client, ORA import and working identity

Plan: [v1-13-krita-plugin-local-api](index.md)  
Tasks: 7–9  
Depends on: Phase 1 Tasks 1–3, Phase 2 Tasks 4–6.

## Objective

Install the host-only plugin, browse Core, open a verified layered page in Krita, and select its working layers by persistent IDs even after rename and reopen.

## Current-Code and Upstream Evidence

| Source | Verified capability / constraint |
|---|---|
| [`Krita.sip`](https://github.com/KDE/krita/blob/v5.2.13/plugins/extensions/pykrita/sip/krita/Krita.sip), [`Window.sip`](https://github.com/KDE/krita/blob/v5.2.13/plugins/extensions/pykrita/sip/krita/Window.sip), [plugin manual](https://docs.krita.org/en/user_manual/python_scripting/krita_python_plugin_howto.html) | `openDocument`, `createDocument`, `addView`, `addExtension`, `addDockWidgetFactory`; Qt 5 plugin metadata and docker registration. |
| [`Document.sip`](https://github.com/KDE/krita/blob/v5.2.13/plugins/extensions/pykrita/sip/krita/Document.sip), [`Document.cpp`](https://github.com/KDE/krita/blob/v5.2.13/libs/libkis/Document.cpp#L130) | `modified`, `saveAs`, `save`, `exportImage`, `nodeByUniqueID(QUuid)`, `activeNode/setActiveNode`, `annotation/setAnnotation`; selection mutates only when that document is the active view. |
| [`Node.sip`](https://github.com/KDE/krita/blob/v5.2.13/plugins/extensions/pykrita/sip/krita/Node.sip), [`Node.h`](https://github.com/KDE/krita/blob/v5.2.13/libs/libkis/Node.h) | `uniqueId`, `childNodes` bottom-up, `parentNode`, `addChildNode`, pixels on paint layers. **Python `setPixelData` returns `None`** in this tag; do not test its return as a boolean. |
| [KRA XML saver](https://github.com/KDE/krita/blob/v5.2.13/plugins/impex/libkra/kis_kra_savexml_visitor.cpp#L384), [KRA saver](https://github.com/KDE/krita/blob/v5.2.13/plugins/impex/libkra/kis_kra_saver.cpp#L565), [KRA loader](https://github.com/KDE/krita/blob/v5.2.13/plugins/impex/libkra/kis_kra_loader.cpp#L982) | Layer UUID is serialized/restored; generic document annotations have KRA storage/reload code. Treat both as required runtime smoke checks on the exact package. No arbitrary layer metadata setter is needed. |
| [ORA load visitor](https://github.com/KDE/krita/blob/v5.2.13/plugins/impex/ora/kis_open_raster_stack_load_visitor.cpp#L108), [`VectorLayer.sip`](https://github.com/KDE/krita/blob/v5.2.13/plugins/extensions/pykrita/sip/krita/VectorLayer.sip) | Import recognizes names, offsets, groups, visibility and PNG paint layers; no ORA UUID adoption. SVG shape import is available but does not make the published raster lettering native editable text. |
| `src/nemu_graph/export/openraster.py`, `src/nemu_graph/domain/page_composition.py`, `docs/page-export.md` | Canonical v1-11 order, exact `src=data/<layer-id>.png`, page-wide role groups, raster letters and separate JSON. Existing Krita 6.0.5 evidence is ORA flatten/inspection only. |

## Files to Change

| Path | Action | Responsibility |
|---|---|---|
| `plugins/krita/nemugraph.desktop`, `plugins/krita/nemugraph/__init__.py`, `plugins/krita/nemugraph/extension.py`, `plugins/krita/nemugraph/docker.py` | Create | Installable metadata, extension, docker and view lifecycle. |
| `plugins/krita/nemugraph/client.py`, `plugins/krita/nemugraph/controller.py` | Create | Asynchronous Qt adapter and host-independent request/selection/progress state. |
| `plugins/krita/nemugraph/ora.py`, `plugins/krita/nemugraph/working_map.py`, `plugins/krita/nemugraph/krita_host.py` | Create | Strict import validation, annotation schema, wrapped public LibKis operations. |
| `tests/test_krita_plugin_contract.py`, `tests/test_krita_openraster_import.py`, `tests/test_krita_working_map.py` | Create | API/host fakes and real-export parser cases, with no Krita dependency in pytest. |
| `plugins/krita/tests/host_probe.py`, `docs/krita-smoke.md` | Create in Task 8, extend in Task 12 | Scripter-compatible host probe outside the plugin ZIP and reproducible smoke instructions. |

## Task 7: Install the docker and implement the asynchronous client

### Intent
Provide the main artist selection and job controls without blocking Krita during network operations.

### Implementation Steps
1. Package top-level `nemugraph.desktop` (`Type=Service`, `ServiceTypes=Krita/PythonPlugin`, `X-KDE-Library=nemugraph`, `X-Python-2-Compatible=false`, `Name`, `Comment`) and the `nemugraph/` module. Register one `Extension` and `DockWidgetFactory("nemugraph", DockWidgetFactoryBase.DockRight, NemuGraphDocker)` from module entry; extension creates a connect/settings action per window. Each docker owns its controls and implements `canvasChanged`; invalidate affected callbacks on view/selection change or teardown.
2. Use one `QNetworkAccessManager` per docker connection, fixed HTTP literal loopback/port, `QNetworkProxy.NoProxy`, manual redirect policy and bounded download/temp handling. Set a finite `QNetworkReply` read buffer and drain bounded chunks on `readyRead`, enforce both declared and received length and retain completion only after digest validation. Abort on redirect/oversize; never forward the bearer to another origin. Use short `QTimer` request deadlines for reads (10 seconds), a separately bounded execution request using advertised Core operation timeout or a 30-minute client observation cap, and independent status polling while execute is outstanding. A client timeout never cancels or retries a write with a new ID. Deliver callbacks tagged with connection epoch plus project/revision/page/document context. Stop stale timers and discard obsolete results rather than opening/importing on another view. No modal spinning, nested event loop, `sleep`, blocking HTTP, or worker-thread LibKis calls.
3. Build selectors for project, revision, chapter/page, and panel; show panel metadata, structural compatibility and working save status. Add concept/Visual Bible section, candidate compare, review selection and explicit buttons for connection Refresh, Regenerate, Approve, Reject, Open Page / Working File, Export, Sync page, Refresh generated draft. Disable incomplete or unauthorized actions, but leave status/read and normal editing available when rendering. On reconnect negotiate again, restore selection only if exact IDs exist, load jobs and never automatically execute a historical command.
4. Keep networking/validation separate from Qt widgets via a small callback-based client interface and pure controller state; pass only immutable bytes/state out of any worker used for bounded hashing/ZIP parse. For host-free test imports skip registration only when the top-level `krita` module is absent; do not suppress a real host initialization error. All document access stays on the UI thread, at explicit artist action; scope local open/save and native projection operations to selected document. Preserve dirty artwork on close/disconnect; never auto-save.

### Required Interfaces and Contracts
- Stdlib + Krita + bundled PyQt5 only; internal Python syntax compatible with 3.9+, no Core or schema-validator wheel in Krita. Use explicit route templates and minimal contract decoding (strict IDs, hashes, sizes and version; tolerate additive fields).
- Token memory-only until disconnect; optionally remember port (not token). Request generations prevent late callbacks from writing into another document/window.

### Requirement Evidence
Original Request 1, 3–4, 7–9; upstream plugin manual; index R1/R2/R4.

### Error Handling and Logging
Show disconnected/unsupported/recoverable states and a fixed error message per known code; newly negotiated reads may retry with capped backoff, writes only via explicit same-ID recovery. DEBUG actions/states and safe IDs, WARN fixed error; suppress URLs, local paths, tokens and raw media/labels from logs.

### Tests
`tests/test_krita_plugin_contract.py` uses fake transport and deterministic clock, with no Qt import in pure tests. Exercise major/feature mismatch, status polling, no duplicate command, timeout/reconnect, late callback, busy/backoff, list pagination and teardown. Validate `.desktop`/module packaging in Phase 4.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` loads a docker that shows scoped data and ongoing job states with responsive editing and recoverable disconnections.

### Verification
`python -m pytest tests/test_krita_plugin_contract.py`; in the supported build use the Phase 4 timed UI smoke during a delayed render.

## Task 8: Verify and open a layered ORA page

### Intent
Import exact immutable artifacts and establish a reliable bridge from v1-11 layer IDs to newly assigned Krita node UUIDs.

### Implementation Steps
0. Before implementing the host adapter, run `plugins/krita/tests/host_probe.py` in Scripter on KDE Krita 5.2.13 Linux AppImage, in a disposable workspace with the actual page-3 fixture. Record embedded Python/Qt/PyQt versions. Verify native ORA names/groups after marker import, layer type/order/offsets, `setActiveNode` on the active view (or confirm an actual Layers-docker selection via `activeNode`), KRA annotation and UUID after save/rename/reopen, and RGBA/U8 straight-alpha BGRA write/readback on an unattached disposable paint node. Record failures against the API in the smoke doc and stop the dependent host implementation if stable ID/annotation or pixel round-trip is unavailable; a selection failure can use the verified manual fallback only.
1. On explicit Open Page resolve the page's verified `initial_export_id` or a selected export returned by the current session. If absent, offer an explicit one-page Export request in command mode and then a separate Open confirmation; read-only mode reports no compatible package. Download exact ORA and `PageLayerMapV1`; verify content type, size, SHA and cross-pins. In `ora.py` parse the generated ZIP/`stack.xml` without extracting to the filesystem. Accept only the exporter baseline of one root, role groups and expected raster leaves, bounded archive expansion and entries, safe canonical member names, no duplicates or unknown layer types, no XML DTD/entities. Check canvas and offsets and bijective match of leaf `src`, sidecar IDs and parents. For groups (no ORA UUID) pair the exact exporter group sequence/role from the verified sidecar, check name and children as a consistency assertion, and reject any mismatch. Do not use names to infer creative IDs.
2. Keep verified original bytes unchanged. Make a private temporary ORA copy with only `name` attributes replaced by unique `NEMU-IMPORT:<layer-or-group UUID>` markers after validating the tree. Retain the original package for provenance; open the temporary copy using `Krita.instance().openDocument`, add the view via the active window, then inventory every host node and require each marker exactly once with correct type, ancestor and imported positions for nonempty leaves. Reapply the original display names to the verified counterparts and store each native `uniqueId()` separately from the export ID. Clear the temporary file after native open returns; make the imported document's origin immutable by directing all saves to a new working `.kra`.
3. Attach only verified creative-to-structural pairs from Phase 1. Keep page-wide and unbound role metadata local to the annotation. Tag panel-associated leaves as generated/artist according to origin, do not include shared page-wide groups as panel ancestors, and never flatten. Preserve visible/hidden flags including structural guides; text remains raster and original text metadata remains available in the docker. Unbound pages may be browsed and exported but are not installed as managed documents.

### Required Interfaces and Contracts
- `verify_ora(ora_bytes, expected_meta, layer_map, page_context)` returns validated ordered entries and safely readable bounded layer PNGs with offsets. `bind_imported_nodes(validated_tree, nodes)` returns the initial local mapping or a fixed error before any save/registration.
- A managed import byte limit is 128 MiB compressed, 256 MiB expanded, 4096 entries and 4096 × 4096 pixels, bounded further by existing Core limits. No name fallback after initial import marker reconciliation.

### Requirement Evidence
Original Request 5, 7 and 9; `docs/krita-contract.md` v1-11 import; pinned ORA load visitor; index R3/R6/R7.

### Error Handling and Logging
If verification or binding fails, no working file/Core change; retain already-open artist docs and indicate import failure. A transient plugin-only document may be closed before it becomes editable, never close a pre-existing artist document. WARN fixed verification code, DEBUG exact safe export/page IDs.

### Tests
`tests/test_krita_openraster_import.py` uses the actual `tests/test_page_export_cli.py::test_krita_acceptance_package` fixture setup from `tests/fixtures/chapter-story-plan-sfx.md`: page 3 seven groups, RTL, guide hidden, author pixels present; test bad group order, orphan source, duplicate IDs, bounds, and host duplicates/type mismatches. Do not use byte sentinel fixture as image evidence.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` opens the verified ORA as editable raster/group layers with a one-to-one host mapping and preserves every authored layer.

### Verification
`python -m pytest tests/test_krita_openraster_import.py tests/test_page_export_cli.py::test_krita_acceptance_package`; perform actual ORA tree/canvas checks in Krita per Task 12.

## Task 9: Persist working identity and select panels safely

### Intent
Create/open `.kra` as artist files and reattach stable IDs across rename, save and reopen.

### Implementation Steps
1. In `working_map.py` define `WorkingMapV1` as a bounded canonical JSON `Document.setAnnotation("nemugraph-working-map-v1", ..., QByteArray(...))`. Record document/project/creative-page UUIDs, structural and export pins, canvas, artist save/pending command, and each `{opaque tag, native node UUID, export layer ID or draft ID, creative panel ID or null, owner, type, parent UUID, last display label}`. Core-compatible bindings are a deliberate projection, not the whole annotation. Validate exact schema and one-to-one UUIDs before use; native IDs supplied by Krita, opaque tags independently allocated.
2. Ask artist to confirm the configured project root and new working destination under `krita/`; allocate a new leaf directory exclusively for first import (artist can choose the `.kra` filename there) and call explicit `saveAs`. Never reuse an existing file on initial import. For registered documents use the selected mapping path within that manually configured root, reject symlink/escape/non-regular files, open only on explicit request and focus an already-open matching document rather than open a second copy. If annotation/project/page does not match, open only as unmanaged with managed actions disabled. Keep existing `.kra` handling entirely inside Krita.
3. Panel selection inventories all native IDs to detect duplicates. For zero valid tags leave the docker panel selected without touching native selection. For one valid tag offer native selection; for multiple valid tags show their role, owner, label and stable tag as explicit choices (draft/border/lettering may all be valid for one panel). Never silently pick the first or last. After an exact choice, use `nodeByUniqueID(QUuid)` only in the matching active view, then `setActiveNode` and verify `activeNode().uniqueId()`. If selection does not stick, present the manual **Layers-docker selection + Confirm active layer** fallback and match the actual active UUID/type/parent to the chosen tag or an explicit repair. Never infer identity from display name or list index.

### Required Interfaces and Contracts
- Scope annotation by schema, bound document ID, workspace and exact page identity. Supported-build gate is KRA annotation and node UUID round-trip; if either fails, disable managed editing instead of inventing a name-based strategy.
- Host adapter main-thread methods are `open`, `save_new`, `inspect`, `select`, and `write_annotation`, dispatching only public LibKis. Reprobe expected current document before each write.

### Requirement Evidence
Original Request 5–7 and 9; `docs/project-format.md` Editor map; tagged KRA save/load source and LibKis bindings above; index R6/R7.

### Error Handling and Logging
Failed/cancelled Save As keeps open artist work and does not send registration; missing or duplicate tags show fixed repair instructions. INFO safe working document/page IDs and WARN mismatch code; no filename or annotation bytes in logs.

### Tests
`tests/test_krita_working_map.py`: fake host restart, rename with same ID, missing or duplicate native UUID, changed parent, foreign/unsupported annotation version, cancelled save, already-open return, zero/one/multiple valid tags and fallback selection; multiple tags with duplicate labels still require an explicit stable tag. Repeat real UUID and annotation probe in Task 12.

### Acceptance Criteria
`v1-13-krita-plugin-local-api` opens or creates the artist `.kra` and selects verified layers across a rename and reopen, with honest fallback when selection is ambiguous.

### Verification
`python -m pytest tests/test_krita_working_map.py`; real smoke observes active node before/after using public LibKis.

## Phase Risks and Mitigations

- **LibKis vs SIP signature or host package drift:** Pin source and check real build behavior. Missing support disables unsafe actions.
- **Unmatched ORA tree or artist rename:** Verify import markers and switch immediately to native UUIDs; never resolve a pre-existing document by layer label.

## Phase Completion Checklist

- Tasks 7–9 pass their acceptance and offline verification; update progress only in `index.md`. Runtime release evidence is completed in Task 12.
