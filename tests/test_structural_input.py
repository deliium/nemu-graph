"""Receipt-backed structural input projection and pin verification."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest
import support

from nemu_graph.domain.panel_direction import (
    DirectionDesignTextV1,
    decode_direction_seed,
    decode_page_direction,
    direction_seed_digest,
    encode_direction_seed,
    encode_page_direction,
)
from nemu_graph.domain.structural_nemu import (
    page_input_fingerprint,
    structural_page_id,
    structural_text_id,
)
from nemu_graph.errors import DirectionNotReadyError, StorageError
from nemu_graph.layout.structural_input import project_structural_inputs
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.transport.workflow_runtime import load_structural_inputs


def _published(ctx):
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with repository.open_direction_read() as store:
        return store.get_by_id(ctx["direction_id"])


def _projection(ctx):
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with repository.open_direction_read() as store:
        direction = store.get_by_id(ctx["direction_id"])
        seeds = tuple(
            store.get_seed(
                direction.run_id,
                ref.page_number,
                expected_sha256=ref.seed_sha256,
            )
            for ref in direction.manifest.pages
        )
    return project_structural_inputs(
        manifest=direction.manifest,
        pages=direction.pages,
        seeds=seeds,
        plan=ctx["plan"],
        preset="manga",
    )


def test_projection_preserves_published_panels_and_text(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    chapter = load_structural_inputs(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    direction = _published(ctx)
    assert len(chapter.pages) == len(direction.pages)
    for projected, page in zip(chapter.pages, direction.pages, strict=True):
        assert projected.page_id == structural_page_id(page.chapter_id, page.page_number)
        assert [panel.panel_id for panel in projected.panels] == [panel.id for panel in page.panels]
        expected_texts = [
            allocation for panel in page.panels for allocation in panel.text_allocations
        ]
        actual_texts = [text for panel in projected.panels for text in panel.texts]
        assert [(text.event_id, text.kind, text.text, text.sha256) for text in actual_texts] == [
            (item.event_id, item.kind, item.text, item.sha256) for item in expected_texts
        ]
        for text in actual_texts:
            assert text.text_id == structural_text_id(projected.page_id, text.event_id)


def test_sfx_fixture_classifies_dialogue_caption_and_sfx(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    chapter = load_structural_inputs(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    kinds = {text.kind for page in chapter.pages for panel in page.panels for text in panel.texts}
    texts = {text.text for page in chapter.pages for panel in page.panels for text in panel.texts}
    assert {"dialogue", "caption", "sfx"} <= kinds
    assert "ザアア" in texts


def test_redirect_changes_only_the_affected_page_input(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path, redirect_page=2)
    original = load_structural_inputs(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    redirected = load_structural_inputs(
        ctx["workspace"].root,
        direction_id=ctx["redirected_direction_id"],
        preset="manga",
    )
    for left, right in zip(original.pages, redirected.pages, strict=True):
        if left.page_number == 2:
            assert page_input_fingerprint(left) != page_input_fingerprint(right)
        else:
            assert left == right
            assert page_input_fingerprint(left) == page_input_fingerprint(right)


def test_preset_changes_fingerprints_but_not_source_identity(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    manga = load_structural_inputs(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    compact = load_structural_inputs(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="compact",
    )
    assert [page.page_id for page in manga.pages] == [page.page_id for page in compact.pages]
    assert all(
        page_input_fingerprint(left) != page_input_fingerprint(right)
        for left, right in zip(manga.pages, compact.pages, strict=True)
    )


def test_non_projected_evidence_does_not_change_page_fingerprint(
    tmp_path: Path,
) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    chapter = _projection(ctx)
    direction = _published(ctx)
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with repository.open_direction_read() as store:
        seeds = tuple(
            store.get_seed(direction.run_id, ref.page_number) for ref in direction.manifest.pages
        )
    extra = DirectionDesignTextV1(
        kind="project_style",
        text="ignored structural evidence",
        origin="catalog",
    )
    pages = tuple(
        page.model_copy(update={"design_text": (*page.design_text, extra)})
        for page in direction.pages
    )
    changed_seeds = tuple(
        seed.model_copy(update={"design_text": (*seed.design_text, extra)}) for seed in seeds
    )
    changed = project_structural_inputs(
        manifest=direction.manifest,
        pages=pages,
        seeds=changed_seeds,
        plan=ctx["plan"],
        preset="manga",
    )
    assert [page_input_fingerprint(page) for page in chapter.pages] == [
        page_input_fingerprint(page) for page in changed.pages
    ]

    first = direction.pages[0]
    panels = list(first.panels)
    panels[0] = panels[0].model_copy(
        update={
            "shot_scale": "extreme_close" if panels[0].shot_scale != "extreme_close" else "wide"
        }
    )
    changed_pages = (
        first.model_copy(update={"panels": tuple(panels)}),
        *direction.pages[1:],
    )
    shot_changed = project_structural_inputs(
        manifest=direction.manifest,
        pages=changed_pages,
        seeds=seeds,
        plan=ctx["plan"],
        preset="manga",
    )
    assert page_input_fingerprint(chapter.pages[0]) != page_input_fingerprint(shot_changed.pages[0])


def test_page_fingerprint_changes_for_text_and_panel_uuid(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    chapter = load_structural_inputs(
        ctx["workspace"].root,
        direction_id=ctx["direction_id"],
        preset="manga",
    )
    page = next(item for item in chapter.pages if any(panel.texts for panel in item.panels))
    panel = next(item for item in page.panels if item.texts)
    baseline = page_input_fingerprint(page)

    changed_text = panel.texts[0].model_copy(update={"text": panel.texts[0].text + "!"})
    text_page = page.model_copy(
        update={
            "panels": (
                panel.model_copy(update={"texts": (changed_text, *panel.texts[1:])}),
                *page.panels[1:],
            )
        }
    )
    assert page_input_fingerprint(text_page) != baseline

    uuid_page = page.model_copy(
        update={
            "panels": (
                panel.model_copy(update={"panel_id": uuid4()}),
                *page.panels[1:],
            )
        }
    )
    assert page_input_fingerprint(uuid_page) != baseline


def test_manifest_pin_rejects_rewritten_seed_bytes(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    published = _published(ctx)
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with repository.open_direction_read() as store:
        seed = store.get_seed(published.run_id, 2)
    payload = json.dumps(
        seed.model_dump(mode="json"),
        ensure_ascii=False,
        indent=1,
    ).encode("utf-8")
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute(
            "UPDATE workflow_direction_seed SET payload = ?, seed_sha256 = ? "
            "WHERE run_id = ? AND page_number = ?",
            (
                payload,
                direction_seed_digest(payload),
                str(published.run_id),
                2,
            ),
        )
    with pytest.raises(StorageError):
        load_structural_inputs(
            ctx["workspace"].root,
            direction_id=ctx["direction_id"],
            preset="manga",
        )


def test_store_rejects_noncanonical_seed_even_with_matching_pin(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    published = _published(ctx)
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with repository.open_direction_read() as store:
        seed = store.get_seed(published.run_id, 2)
    payload = json.dumps(seed.model_dump(mode="json"), ensure_ascii=False, indent=1).encode("utf-8")
    digest = direction_seed_digest(payload)
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute(
            "UPDATE workflow_direction_seed SET payload = ?, seed_sha256 = ? "
            "WHERE run_id = ? AND page_number = ?",
            (payload, digest, str(published.run_id), 2),
        )
    with repository.open_direction_read() as store:
        with pytest.raises(StorageError):
            store.get_seed(
                published.run_id,
                2,
                expected_sha256=digest,
            )


def test_missing_pinned_seed_is_a_storage_error(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    published = _published(ctx)
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute(
            "DELETE FROM workflow_direction_seed WHERE run_id = ? AND page_number = ?",
            (str(published.run_id), 2),
        )
    with pytest.raises(StorageError):
        load_structural_inputs(
            ctx["workspace"].root,
            direction_id=ctx["direction_id"],
            preset="manga",
        )


def test_beat_to_event_drift_is_rejected(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    published = _published(ctx)
    with repository_seeds(ctx, published) as seeds:
        first = published.pages[0]
        beats = list(first.beats)
        beats[0] = beats[0].model_copy(update={"event_ids": (*beats[0].event_ids, 999)})
        pages = (first.model_copy(update={"beats": tuple(beats)}), *published.pages[1:])
        with pytest.raises(ValueError):
            project_structural_inputs(
                manifest=published.manifest,
                pages=pages,
                seeds=seeds,
                plan=ctx["plan"],
                preset="manga",
            )


def test_reordered_or_duplicated_ledger_is_rejected(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path, "chapter-story-plan-sfx.md")
    published = _published(ctx)
    with repository_seeds(ctx, published) as seeds:
        for changed in (
            tuple(reversed(seeds[2].text_ledger)),
            (seeds[2].text_ledger[0],) * len(seeds[2].text_ledger),
        ):
            mutated = (
                seeds[0],
                seeds[1],
                seeds[2].model_copy(update={"text_ledger": changed}),
            )
            with pytest.raises(ValueError):
                project_structural_inputs(
                    manifest=published.manifest,
                    pages=published.pages,
                    seeds=mutated,
                    plan=ctx["plan"],
                    preset="manga",
                )


def test_v1_and_v2_direction_codecs_remain_readable(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    published = _published(ctx)
    page = published.pages[1]
    page_payload = page.model_dump(mode="json")
    page_payload["schema_version"] = 1
    page_payload.pop("segments", None)
    for panel in page_payload["panels"]:
        panel.pop("segment", None)
    page_bytes = json.dumps(
        page_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    v1_page = decode_page_direction(page_bytes)
    assert v1_page.schema_version == 1
    assert decode_page_direction(encode_page_direction(v1_page)) == v1_page

    with repository_seeds(ctx, published) as seeds:
        seed_payload = seeds[1].model_dump(mode="json")
        seed_payload["schema_version"] = 1
        seed_payload.pop("segments", None)
        seed_bytes = json.dumps(
            seed_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        v1_seed = decode_direction_seed(seed_bytes)
        assert v1_seed.schema_version == 1
        assert decode_direction_seed(encode_direction_seed(v1_seed)) == v1_seed


def test_direction_without_receipt_is_not_ready(tmp_path: Path) -> None:
    ctx = support.publish_structural_direction_fixture(tmp_path)
    published = _published(ctx)
    repository = WorkflowRuntimeRepository(ctx["workspace"].root)
    with sqlite3.connect(repository.paths.effects) as connection:
        connection.execute(
            "DELETE FROM workflow_effect WHERE run_id = ?",
            (str(published.run_id),),
        )
    with pytest.raises(DirectionNotReadyError):
        load_structural_inputs(
            ctx["workspace"].root,
            direction_id=ctx["direction_id"],
            preset="manga",
        )


class repository_seeds:
    def __init__(self, ctx, published) -> None:
        self._ctx = ctx
        self._published = published
        self._repository = WorkflowRuntimeRepository(ctx["workspace"].root)

    def __enter__(self):
        with self._repository.open_direction_read() as store:
            self._seeds = tuple(
                store.get_seed(self._published.run_id, ref.page_number)
                for ref in self._published.manifest.pages
            )
        return self._seeds

    def __exit__(self, *args) -> None:
        return None
