# Visual Bible v1 fixtures

The PNGs are synthetic test swatches. Copy `inputs/` and `media/` into a
workspace's `visual_bible/` directory. Publish `example-project-v2` and the
StoryPlan from `chapter-story-plan.md`, then replace the zero-filled
`story_plan_id` in the selected input with the published SHA-256. The prop
sample additionally needs the authored `Umbrella` catalog record with ID
`80000000-0000-4000-8000-000000000999` at version 1.

Start `--generation visual-development --planner fixture --media fixture`
with `--concept-input visual_bible/inputs/costume.json` and
`--fixture-replies visual_bible/inputs/costume-replies.json`. The other tracks
use `location`, `prop`, or `style` for both filenames.

For an artist-media round, select `--media artist`, give
`--media-input visual_bible/inputs/costume-media.json`, and use
`--fixture-replies visual_bible/inputs/artist-replies.json`. Keys link advice to
artist alternatives across provider ordering. The first two PNGs are distinct
round-zero alternatives; round one uses `costume-revised.png`.

Run `nemu workflow concepts RUN_ID --project-root PATH` to obtain the exact
candidate, asset, review and interrupt IDs. Replace the example IDs in
`decision.example.json`, save a copy under `visual_bible/inputs/`, and give it
to `nemu workflow concept-decide RUN_ID --project-root PATH --interrupt-id ID
--decision-file visual_bible/inputs/decision.json`. `board.example.json` shows
the future editor exchange for the same sample.

See [Visual development](../../../../docs/workflow-runtime.md#visual-development-v1-07)
for the full commands and restart behavior.
