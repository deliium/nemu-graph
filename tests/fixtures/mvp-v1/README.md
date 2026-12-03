# v1-14 MVP fixture

`chapter.md` is the reproducible two-scene chapter used by the offline V1
journey. It contains the headed scenes `Rain Stop` and `Empty Street`, an
explicit Aoi line (`待った？`), the prop mention `umbrella`, and a closing line.

## Fixture assembly

The offline tests copy `chapter.md` into a new project's `scripts/` directory,
then run the public façade commands (`nemu init`, `nemu plan`,
`nemu build --mode structural`, `nemu export`, `nemu editor prepare`).
The story-planning reply factory is deterministic and uses only span and
candidate identifiers present in the stage input. Live provider output is not
required to match it.

The shared font is `tests/fixtures/page-export/NotoSubset-Regular.ttf`, verified
to cover `待った？`. Author overlays are generated as static RGBA PNGs by the
test, never checked in.

## Concept variant

The concept variant stages a minimal authoring catalog containing Aoi and the
uniform appearance through `nemu catalog bootstrap` before story planning. It
uses the media and reply documents under `tests/fixtures/visual_bible/v1` and
rebinds the StoryPlan digest and exact appearance/slot IDs against that catalog.

## Existing-project compatibility

`tests/fixtures/example-project-v2` is used separately to verify existing v2
ownership and artist-file compatibility. The main journey never seeds published
files or inserts database rows by hand.
