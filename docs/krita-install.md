[← Krita contract](krita-contract.md) · [Back to README](../README.md)

# Krita plugin install and compatibility

## Supported target

| Host | Status | Notes |
|---|---|---|
| KDE Krita **6.0.5**, Linux x86-64, Qt 6/PyQt6, Python 3.14 | **Verified on this host (2026-12-04)** | Host probe (annotation/UUID/pixel), plugin import, docker construction, real page-3 ORA import (16 nodes, 7 groups), KRA save/reopen, additive draft append, and native sync planning/pending persistence passed. Headless `setActiveNode` did not stick; use the documented Layers-docker selection fallback. |
| Krita 6.x, Windows x64 / macOS | Unverified | The plugin is Qt 6/PyQt6 and Python 3.9+ source compatible; package-specific smoke is still required. |
| KDE Krita 5.2.13 AppImage, Qt 5/PyQt5 | Legacy / historical | The plugin keeps a PyQt5 fallback. December 2 Xvfb evidence remains scoped to that older build and is not current acceptance. |

The plugin is pure host-side Python and supports both Krita 5 (PyQt5) and
Krita 6 (PyQt6). It does **not** import or install the Core wheel, does not run
LangGraph, and must never run `pip` inside Krita's bundled interpreter.

Krita 6 requires PyQt6 in the host Python. Install the distribution package, for
example `python-pyqt6` on Arch Linux or `python3-pyqt6` on Debian/Ubuntu. The
plugin never vendors or installs Qt bindings.

## Package

```sh
python plugins/krita/package_plugin.py --output /tmp/nemugraph-krita.zip
```

The archive contains only `nemugraph.desktop` and the `nemugraph/` package.
Core developers should keep the archive outside the project workspace.

## Install

1. Open Krita.
2. Copy `nemugraph.desktop` and the `nemugraph/` directory into the user
   `pykrita` directory:
   - Linux: `~/.local/share/krita/pykrita/`
   - Windows: `%APPDATA%\krita\pykrita\`
   - macOS: `~/Library/Application Support/krita/pykrita/`
3. Restart Krita.
4. Open **Settings → Configure Krita → Python Plugin Manager**, enable
   **NemuGraph**, and restart again.
5. Open **Settings → Dockers → NemuGraph**.

Uninstall by disabling the plugin and removing those two entries. No Core files
or artist documents are deleted.

## Run the Core

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[page-export]'
nemu serve \
  --project-root ./path/to/project \
  --port 8765 \
  --commands \
  --reviewer-id 00000000-0000-4000-8000-000000000001 \
  --bindings-file editor-bindings.json
```

The process prints:

```text
NEMUGRAPH_API_PORT=8765
NEMUGRAPH_API_TOKEN=<ephemeral bearer>
```

Enter the port and token in the docker. The token is memory-only in the plugin
and is never written to a project file; restarting Core creates a new token.
Omit `--commands` for read-only browsing; command routes are then absent.

## Operator bindings

Bindings are authored by the Core operator, stay inside the workspace, and are
frozen for the server session. Structural IDs are never inferred from ordinals
or names.

```json
{
  "schema_version": 1,
  "project_id": "11111111-1111-4111-8111-111111111111",
  "creative_revision_id": "b0000000-0000-4000-8000-000000000001",
  "chapters": [{
    "chapter_id": "10000000-0000-4000-8000-000000000001",
    "structural_manifest_id": "<64 lowercase hex>",
    "pages": [{
      "creative_page_id": "40000000-0000-4000-8000-000000000002",
      "structural_page_id": "<structural page UUID>",
      "initial_export_id": null,
      "panels": [{
        "creative_panel_id": "50000000-0000-4000-8000-000000000003",
        "structural_panel_id": "<structural panel UUID>"
      }]
    }]
  }],
  "render_preset": {
    "id": "baseline",
    "recipe_id": "baseline-v1",
    "model": "fixture",
    "model_version": "v1",
    "width": 1024,
    "height": 1024,
    "seed": 0
  },
  "export_preset": {"id": "page", "inputs_path": "scripts/page-export.json"},
  "concept_preset": {
    "id": "concept",
    "concept_input_path": "visual_bible/inputs/costume.json",
    "story_plan_id": "<64 lowercase hex>",
    "planner": "fixture",
    "fixture_replies_path": "visual_bible/inputs/artist-replies.json",
    "retry_budget": 1
  }
}
```

`concept_preset` is required only for snapshot registration. Uploaded PNG
snapshots are staged first, then a fresh artist round is registered through
`start_concept_workflow`; approval remains a separate exact decision. An edited
board never approves itself.

`export_preset.inputs_path` points at the bounded v1-11 page-export request. Page
entries in that request use **structural page IDs** (the page IDs in the
structural manifest), not creative storyboard IDs.

## Artist workflow

1. Select the exact project, revision, page, and panel.
2. **Select workspace** binds the local project root to the negotiated project
   UUID by reading its `project.json`. Sync stays disabled until the root matches.
3. **Open Page** verifies the published ORA and opens it in Krita.
4. Choose **Save As .kra** to create the artist-owned working file under
   `krita/`. The docker rejects outside, symlinked, or existing destinations and
   sends Core only the canonical relative `krita/<name>.kra` locator.
5. Select the exact panel layer by stable UUID. When several layers belong to one
   panel, choose the layer explicitly; if Krita refuses native selection, select
   the layer in the Layers docker and use **Confirm active layer**.
6. **Sync page** requires a saved, clean document and publishes metadata.
7. **Regenerate** reserves one scoped panel render.
8. **Refresh generated draft** appends the selected published variant as a new
   hidden layer; it never replaces existing art.
9. **Export** reserves one page export and downloads the immutable ORA to a new
   explicit destination; an existing file is never overwritten.
10. Concept actions compare exact candidates, open an editable board, re-import
    an approved reference as a new layer, and submit an explicit PNG snapshot.

There is no custom canvas, brush-event monitoring, collaborative sync, or
automatic save. A changed creative head, dirty document, removed/renamed layer,
or ambiguous mapping blocks mutation until reviewed.

## Fixed errors

| Code | Meaning |
|---|---|
| `unauthorized` | Token is wrong or missing. Restart Core and re-enter the token. |
| `incompatible_api` | The Core API major is not 1. Update both sides. |
| `editor_commands` absent | Core was started without `--commands`. |
| `revision_conflict` | Creative head advanced. Reload and review before retrying. |
| `workflow_busy` | Another command is executing. Wait and poll status. |
| `mapping_conflict` | Bindings or layer identity changed. Repair the mapping. |
| `digest_mismatch` | A downloaded artifact did not match its verified digest. |

Do not retry a write with a new command ID after a timeout. Reuse the same ID and
let Core reconcile its durable receipt.
