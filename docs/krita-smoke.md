[← Krita install](krita-install.md) · [Back to README](../README.md)

# Krita release smoke checklist

## Recorded build

| Field | Value |
|---|---|
| Acceptance target | KDE Krita **5.2.13**, Linux x86-64 AppImage |
| Target runtime | Qt 5 / PyQt5, Python 3.9+ source compatibility |
| Target smoke result | **NOT RUN in this checkout.** The environment used for implementation has Krita 6.0.5 (Qt 6), which is explicitly out of scope for v1-13 acceptance. |
| Supplemental probe | `plugins/krita/tests/host_probe.py` exists and records the actual in-process versions when run on the target. |

Do not mark the plugin supported on a build until this page is filled with that
build's real output. Offline contract tests are not a substitute for real GUI and
layer operations.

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

## 8. Sign-off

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
