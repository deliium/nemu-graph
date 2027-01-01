# Direction regression fixtures

`seed-page-1.json` through `seed-page-7.json` are the exact seven
`workflow_direction_seed` payloads persisted by the failed live direction run
`97203b8a-ca69-4f0d-b8af-f2050bb98b6`. They are schema-2 seeds derived from the
demo chapter already checked into `demo-manga/scripts/chapter.md`; they contain
no credentials or private material.

`realistic-short-code-replies.json` is an offline short-code response fixture
shaped like a compact DeepSeek reply. It intentionally omits the source-owned
`s`, `l`, and `v` fields, includes an unsorted beat group on page 1, uses a
supplemental reaction panel, supplies only compact placement preferences in `g`,
and exercises derived segment/text bindings on pages 4 and 7.
