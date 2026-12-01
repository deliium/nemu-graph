"""Published evidence, deterministic projection, and concept gateway replay."""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
import support
from test_generation_gateway import MemoryGenerationStore, _gateway, _policy, _reply

from nemu_graph.domain.concepts import (
    AuthoredConceptFactV1,
    ConceptAlternativeV1,
    ConceptArtistRoundV1,
    ConceptFeedbackV1,
    ConceptInputV1,
    ConceptPlanningSeedV1,
    ConceptRoundInputV1,
    concept_digest,
    decode_concept,
    encode_concept,
)
from nemu_graph.domain.values import VersionRef
from nemu_graph.domain.visual_bible import EntrySubject
from nemu_graph.errors import (
    InvalidDataError,
    ProviderAmbiguousError,
    StorageError,
    StructuredOutputExhaustedError,
)
from nemu_graph.generation.stages import canonical_json_bytes
from nemu_graph.integrations.fixtures import FixtureLLMProvider
from nemu_graph.repositories.filesystem import FilesystemArtifactStore
from nemu_graph.repositories.script_inputs import load_concept_input
from nemu_graph.repositories.sqlite import SQLiteProjectStore
from nemu_graph.repositories.workflow_sqlite import WorkflowRuntimeRepository
from nemu_graph.services.concept_planning import (
    ConceptBindingScope,
    bind_concept_input,
    build_concept_brief_input,
    concept_binding,
    concept_policy,
    plan_brief,
    prepare_concept_round,
    recover_concept_context,
)
from nemu_graph.services.workflow_runs import ConceptRunInputsV1, StartWorkflow


class _UnitStore(MemoryGenerationStore):
    def __init__(self) -> None:
        super().__init__()
        self.units = {}
        self.findings = {}

    def register_unit(self, record):
        if existing := self.units.get(record.effect_key):
            assert existing == record
        self.units[record.effect_key] = record
        return record

    def get_unit_by_effect_key(self, effect_key):
        return self.units.get(effect_key)

    def record_unit_findings(self, effect_key, attempt, findings):
        self.findings[effect_key, attempt] = findings

    def unit_findings(self, effect_key, attempt):
        return self.findings.get((effect_key, attempt), ())


@pytest.fixture
def evidence(tmp_path):
    workspace, revision_id, plan, _ = support.publish_story_plan_fixture(tmp_path)
    projects = SQLiteProjectStore.open_existing(workspace, FilesystemArtifactStore(workspace))
    repo = WorkflowRuntimeRepository(workspace.root)
    scope = ConceptBindingScope(
        plan.plan.project_id, plan.plan.chapter_id, revision_id, plan.plan_id
    )
    record = projects.load_project_revision(revision_id).assets.visual_bible.characters[0]
    subject = EntrySubject(kind="character", ref=VersionRef(id=record.id, version=record.version))
    document = ConceptInputV1(
        story_plan_id=plan.plan_id,
        track="character",
        subject=subject,
        sheet_kinds=("turnaround",),
        facts=(
            AuthoredConceptFactV1(id="anchored", text="A raincoat", event_id=1),
            AuthoredConceptFactV1(id="unanchored", text="Set after midday"),
        ),
        constraints=("Keep the ink thin",),
        catalog_fields=("name",),
    )
    return workspace, repo, projects, scope, document


def _bind(evidence, *, document=None, scope=None, artist_rounds=(), verify=lambda *_: False):
    _, repo, projects, base_scope, authored = evidence
    with repo.open_story_plan_read() as plans:
        return bind_concept_input(
            encode_concept(document or authored),
            scope or base_scope,
            plans,
            projects,
            verify_descendant=verify,
            artist_rounds=artist_rounds,
        )


def _request(seed: ConceptPlanningSeedV1) -> StartWorkflow:
    selectors = ConceptRunInputsV1(
        story_plan_id=seed.story_plan_id,
        story_plan_base=seed.story_plan_base,
        storyboard_sha256=seed.storyboard_sha256,
        track=seed.track,
        subject=seed.subject,
        sheet_kinds=seed.sheet_kinds,
        input_sha256=seed.input_sha256,
        planner="structured",
        media="artist" if seed.artist_rounds else "fixture",
        artist_manifest_sha256="1" * 64 if seed.artist_rounds else None,
        reference_fingerprints=seed.reference_fingerprints,
    )
    return StartWorkflow(
        uuid4(),
        seed.project_id,
        seed.chapter_id,
        seed.story_plan_base,
        generation_mode="visual-development",
        concept=selectors,
    )


def _prepare(seed, request=None):
    request = request or _request(seed)
    policy = concept_policy(
        replace(_policy(), output_token_ceiling=2048, input_token_ceiling=16_384)
    )
    binding = concept_binding(request, policy)
    record, context = prepare_concept_round(request, seed, 0, None, policy, binding)
    return record, context, policy, binding


def _reply_body(*alternatives):
    return {
        "schema_version": 1,
        "title": "Raincoats",
        "summary": "Test silhouette guidance",
        "uncertainties": [{"text": "Collar trim is unspecified", "source_ids": ["anchored"]}],
        "alternatives": alternatives or ({"label": "A", "pitch": "Long collar"},),
    }


def test_bound_input_preserves_ownership_and_rejects_unscoped_evidence(evidence) -> None:
    seed = _bind(evidence)
    assert [item.origin for item in seed.facts] == ["artist_attested", "authored", "catalog"]
    assert seed.constraints == ("Keep the ink thin",)
    with pytest.raises(InvalidDataError, match="evidence"):
        invalid = AuthoredConceptFactV1(id="bad", text="Outside scope", event_id=99999)
        _bind(evidence, document=evidence[-1].model_copy(update={"facts": (invalid,)}))
    with pytest.raises(InvalidDataError, match="scope"):
        _bind(evidence, scope=replace(evidence[-2], chapter_id=uuid4()))
    with pytest.raises(InvalidDataError, match="cannot be verified"):
        _bind(evidence, scope=replace(evidence[-2], revision_id=uuid4()))


def test_planner_recovers_without_original_story_files_and_reuses_content_cache(evidence) -> None:
    seed = _bind(evidence)
    record, context, policy, binding = _prepare(seed)
    assert policy.output_token_ceiling == 1024
    assert context.stage_input is not None
    assert "dialogue" not in context.stage_input.payload
    ledger = _UnitStore()
    provider = FixtureLLMProvider([_reply(_reply_body())])
    gateway = _gateway(ledger, provider, policy)
    first = plan_brief(record, context, gateway)
    assert first.brief.constraints == seed.constraints
    assert first.brief.design is not None
    assert first.brief.design.facts == seed.facts
    assert first.brief.design.uncertainties[0].source_ids == ("anchored",)
    assert provider.call_count == 1

    (evidence[0].root / "scripts" / "chapter.md").unlink()
    seed_bytes = encode_concept(seed)
    normalized = decode_concept(
        seed_bytes, ConceptPlanningSeedV1, expected_sha256=concept_digest(seed_bytes)
    )
    round_bytes = encode_concept(record)
    stored = decode_concept(
        round_bytes, ConceptRoundInputV1, expected_sha256=concept_digest(round_bytes)
    )
    recovered = recover_concept_context(context.request, normalized, stored, policy, binding)
    assert plan_brief(stored, recovered, gateway) == first
    assert provider.call_count == 1
    with pytest.raises(StorageError, match="projection"):
        recover_concept_context(
            context.request,
            normalized,
            stored.model_copy(update={"projection_sha256": "0" * 64}),
            policy,
            binding,
        )

    next_request = replace(context.request, run_id=uuid4(), revision_id=uuid4())
    next_round, next_context, _, _ = _prepare(seed, next_request)
    assert next_round.cache_key == record.cache_key
    assert next_round.effect_key != record.effect_key
    assert plan_brief(next_round, next_context, gateway) == first
    assert provider.call_count == 1


def test_artist_keys_normalize_and_advice_cannot_relabel_art(evidence) -> None:
    keys = tuple(sorted((uuid4(), uuid4())))
    artists = ConceptArtistRoundV1(
        round=0,
        alternatives=tuple(
            ConceptAlternativeV1(key=key, label=f"Artist {index}", description="Artist proposal")
            for index, key in enumerate(keys)
        ),
    )
    seed = _bind(evidence, artist_rounds=(artists,))
    record, context, policy, _ = _prepare(seed)
    replies = ({"key": str(key), "pitch": f"Notes for {key}"} for key in reversed(keys))
    provider = FixtureLLMProvider([_reply(_reply_body(*replies))])
    ledger = _UnitStore()
    gateway = _gateway(ledger, provider, policy)
    result = plan_brief(record, context, gateway)
    assert tuple(item.key for item in result.alternatives) == keys
    assert tuple(item.label for item in result.alternatives) == ("Artist 0", "Artist 1")
    assert result.alternatives[0].advice == f"Notes for {keys[0]}"

    stored = ledger.cache[record.cache_key]
    malformed = stored.decoded()
    malformed["alternatives"] = [{"key": str(uuid4()), "pitch": "Unknown alternative"}]
    payload = canonical_json_bytes(malformed)
    ledger.cache[record.cache_key] = replace(
        stored, payload=payload, output_sha256=concept_digest(payload)
    )
    next_round, next_context, _, _ = _prepare(seed, replace(context.request, run_id=uuid4()))
    with pytest.raises(StorageError, match="projection"):
        plan_brief(next_round, next_context, gateway)


def test_feedback_and_model_adjust_cache_without_using_the_decision_id(evidence) -> None:
    seed = _bind(evidence)
    initial, context, policy, binding = _prepare(seed)
    feedback = ConceptFeedbackV1(
        decision_sha256="1" * 64,
        candidate_sha256="2" * 64,
        candidate=VersionRef(id=uuid4(), version=1),
        summary="Long collar",
        note="Shorten the collar",
    )
    revised, _ = prepare_concept_round(context.request, seed, 1, feedback, policy, binding)
    repeated, _ = prepare_concept_round(
        context.request,
        seed,
        1,
        feedback.model_copy(update={"decision_sha256": "3" * 64}),
        policy,
        binding,
    )
    assert initial.cache_key != revised.cache_key
    assert repeated.cache_key == revised.cache_key
    assert repeated.effect_key != revised.effect_key
    changed_model = replace(policy, model="another-fixture")
    new_model, _ = prepare_concept_round(
        context.request,
        seed,
        1,
        feedback,
        changed_model,
        concept_binding(context.request, changed_model),
    )
    assert new_model.cache_key != revised.cache_key


def test_ambiguous_attempt_does_not_dispatch_again(evidence) -> None:
    seed = _bind(evidence)
    record, context, policy, _ = _prepare(seed)
    provider = FixtureLLMProvider(
        [ProviderAmbiguousError("fixture ambiguity"), _reply(_reply_body())]
    )
    gateway = _gateway(_UnitStore(), provider, policy)
    for _ in range(2):
        with pytest.raises(ProviderAmbiguousError):
            plan_brief(record, context, gateway)
    assert provider.call_count == 1


def test_invalid_artist_keys_never_create_a_cache_entry(evidence) -> None:
    key = uuid4()
    seed = _bind(
        evidence,
        artist_rounds=(
            ConceptArtistRoundV1(
                round=0,
                alternatives=(ConceptAlternativeV1(key=key, label="Artist", description="Pitch"),),
            ),
        ),
    )
    record, context, policy, _ = _prepare(seed)
    error_reply = _reply(_reply_body({"key": str(uuid4()), "pitch": "Advisory"}))
    provider = FixtureLLMProvider([error_reply] * (1 + policy.repair_credits))
    ledger = _UnitStore()
    with pytest.raises(StructuredOutputExhaustedError):
        plan_brief(record, context, _gateway(ledger, provider, policy))
    assert not ledger.cache


def test_projection_reduces_optional_records_before_refusing_oversize(evidence) -> None:
    seed = _bind(evidence)
    swollen = seed.model_copy(
        update={
            "scenes": tuple(
                seed.scenes[0].model_copy(update={"heading": "雨" * 1200}) for _ in range(4)
            )
        }
    )
    _, projection = build_concept_brief_input(
        swollen, 0, None, media="fixture", input_ceiling=16_384
    )
    assert projection.omitted_records
    assert projection.facts == seed.facts
    with pytest.raises(InvalidDataError, match="mandatory"):
        build_concept_brief_input(seed, 0, None, media="fixture", input_ceiling=256)


def test_owned_input_reads_explicit_json_and_rejects_other_paths(evidence) -> None:
    workspace = evidence[0]
    input_dir = workspace.root / "visual_bible" / "inputs"
    input_dir.mkdir(parents=True)
    content = encode_concept(evidence[-1])
    (input_dir / "brief.json").write_bytes(content)
    assert load_concept_input(workspace, "visual_bible/inputs/brief.json") == content
    (input_dir / "external.json").symlink_to(workspace.root / "scripts" / "chapter.md")
    with pytest.raises(InvalidDataError):
        load_concept_input(workspace, "visual_bible/inputs/external.json")
    with pytest.raises(InvalidDataError):
        load_concept_input(workspace, "visual_bible/inputs/../brief.json")
