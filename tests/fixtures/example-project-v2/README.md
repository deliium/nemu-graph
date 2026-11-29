# Example two-page v2 project

These files are **authoring inputs**, not a published revision directory. Tests
copy them into a temporary workspace, stage small byte sentinels through the
artifact APIs, and publish a revision through the normal SQLite transaction.

| File | Purpose |
|---|---|
| `project.json` | Unchanged v1 workspace descriptor. |
| `storyboard.json` | Canonical v2 creative document: one chapter, one scene and beat, one starting placement, two pages. Page 1 stores the left panel first but declares explicit RTL order `[right, left]`. |
| `assets.json` | Sidecar template. The placeholder `0000...` digests and `a000...` blob/artifact IDs are replaced with values returned by `put_catalog_blob`, `put`, and `load_visual_source`. |
| `editor-map.json` | Sidecar template. Page 1 has an ORA association and an artist-owned `.kra` working mapping; page 2 has an ORA association only. |
| `visual-bible/*.md` | Explicit Markdown sources for one character, one location, and one project-wide style brief. |

The concept brief in `assets.json` is deliberately structured-only: it has no
Markdown source and no source locator. Character, location, and style records
are replaced by the normalized Markdown records during the test.

To bind the template in a test:

1. `put_catalog_blob(b"reference", ".png")` and `put_catalog_blob(b"concept", ".png")`.
2. `put("render", ".png", b"render")` and `put("layered", ".ora", b"ora")` for each page.
3. `load_visual_source(workspace, "visual-bible/character.md")` (and `location.md`, `style.md`).
4. Replace the reference/concept blobs, render/page artifacts, page input render
   reference, character, location, style brief, and `sources` entries in the
   parsed JSON with those returned values.
5. Write an artist-owned `krita/page-001.kra` sentinel. Core never reads or
   writes its bytes; it only checks that a newly registered working document is
   a regular file.

No checked-in binary, `.ora`, or `.kra` payload is present. No renderer,
composer, Krita SDK, or network access is involved.
