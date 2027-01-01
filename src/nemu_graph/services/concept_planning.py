"""Bind exact narrative evidence and project a durable concept-brief unit."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Literal, cast
from uuid import UUID

from nemu_graph.domain.assets import AssetManifest
from nemu_graph.domain.concepts import (
    ConceptAlternativeV1,
    ConceptArtistRoundV1,
    ConceptBriefProjectionV1,
    ConceptBriefReplyV1,
    ConceptFeedbackV1,
    ConceptFixtureRepliesV1,
    ConceptInputV1,
    ConceptMediaPinV1,
    ConceptPlanningSeedV1,
    ConceptRequirementV1,
    ConceptRoundInputV1,
    ConceptSceneSummaryV1,
    PlannedAlternativeV1,
    PlannedBriefV1,
    concept_digest,
    concept_id,
    decode_concept,
    encode_concept,
    resolve_dependency,
    version_key,
)
from nemu_graph.domain.execution import ExecutionControl
from nemu_graph.domain.project_codec import encode_json, encode_project
from nemu_graph.domain.revision_bundle import ProjectRevision
from nemu_graph.domain.story_plan import StoryPlan, StorySceneRecord, encode_story_plan
from nemu_graph.domain.values import FrozenDomainModel, Sha256, SourceProvenance
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    BriefDesignV1,
    CatalogConceptSource,
    Character,
    ConceptBrief,
    ConceptFactV1,
    ConceptSourcePinV1,
    ConceptSourceRefV1,
    EntrySubject,
    Location,
    Prop,
    StoryEventConceptSource,
    SubjectRef,
    WorldConceptSource,
)
from nemu_graph.errors import GenerationInputError, InvalidDataError, StorageError
from nemu_graph.generation.stages import (
    CONCEPT_BRIEF_SPEC,
    REPAIR_HINT_ALLOWANCE,
    StageInput,
    build_stage_input,
    canonical_json_bytes,
)
from nemu_graph.services.generation_gateway import (
    GenerationContext,
    GenerationPolicy,
    StructuredGenerationGateway,
    StructuredOutcome,
    compute_cache_key,
)
from nemu_graph.services.workflow_effects import (
    CONCEPT_EFFECT_BINDING_VERSION,
    GenerationBinding,
    GenerationUnit,
    StoryPlanStore,
    WorkflowProjectReader,
    compute_concept_unit_effect_key,
)
from nemu_graph.services.workflow_runs import ConceptMedia, ConceptRunInputsV1, StartWorkflow

_LOGGER = logging.getLogger("nemu_graph.services.concept_planning")
MAX_CONCEPT_PROJECTION_BYTES = 8 * 1024


@dataclass(frozen=True, slots=True)
class ConceptBindingScope:
    project_id: UUID
    chapter_id: UUID
    revision_id: UUID
    story_plan_id: str


def bind_concept_input(
    data: bytes,
    scope: ConceptBindingScope,
    plans: StoryPlanStore,
    projects: WorkflowProjectReader,
    *,
    verify_descendant: Callable[[UUID, UUID], bool],
    artist_rounds: tuple[ConceptArtistRoundV1, ...] = (),
    fixture: ConceptFixtureRepliesV1 | None = None,
) -> ConceptPlanningSeedV1:
    """Capture the minimum verified business inputs required to replay planning."""

    try:
        document = decode_concept(data, ConceptInputV1)
    except ValueError:
        raise InvalidDataError("concept input is invalid") from None
    if document.story_plan_id != scope.story_plan_id:
        raise InvalidDataError("concept input StoryPlan does not match")
    plan = plans.get_by_id(scope.story_plan_id)
    if concept_digest(encode_story_plan(plan)) != scope.story_plan_id:
        raise StorageError("concept StoryPlan digest does not match")
    revision, structural_sha = _read_scope(scope, plan, projects, verify_descendant)
    try:
        seed = _bind_evidence(
            document, revision, plan, structural_sha, concept_digest(data), artist_rounds, fixture
        )
        encode_concept(seed)
    except ValueError:
        raise InvalidDataError("concept evidence is invalid") from None
    return seed


def _read_scope(
    scope: ConceptBindingScope,
    plan: StoryPlan,
    projects: WorkflowProjectReader,
    verify_descendant: Callable[[UUID, UUID], bool],
) -> tuple[ProjectRevision, str]:
    if (plan.project_id, plan.chapter_id) != (scope.project_id, scope.chapter_id):
        raise InvalidDataError("concept StoryPlan scope does not match")
    base = projects.load_project_revision(plan.base_revision_id)
    if plan.base_revision_id == scope.revision_id:
        revision = base
    else:
        if not verify_descendant(plan.base_revision_id, scope.revision_id):
            raise InvalidDataError("concept review base cannot be verified")
        revision = projects.load_project_revision(scope.revision_id)
    if any(
        item.project.id != scope.project_id
        or not any(chapter.id == scope.chapter_id for chapter in item.project.chapters)
        for item in (base, revision)
    ):
        raise InvalidDataError("concept revision scope does not match")
    structural = encode_project(base.project)
    if revision is not base and encode_project(revision.project) != structural:
        raise InvalidDataError("concept review revision has different structural content")
    return revision, concept_digest(structural)


def _catalog_record(
    assets: AssetManifest, subject: EntrySubject
) -> Character | AppearanceVariant | Location | Prop | None:
    reference = subject.ref
    if reference is None:
        return None
    bible = assets.visual_bible
    collections: Mapping[str, tuple[Character | AppearanceVariant | Location | Prop, ...]] = {
        "character": bible.characters,
        "appearance": bible.appearances,
        "location": bible.locations,
        "prop": bible.props,
    }
    records = collections[subject.kind]
    record = next(
        (item for item in records if (item.id, item.version) == (reference.id, reference.version)),
        None,
    )
    if record is None:
        raise ValueError("concept: unknown_subject")
    return record


def _selected_scenes(document: ConceptInputV1, plan: StoryPlan) -> tuple[StorySceneRecord, ...]:
    scenes = tuple(
        scene
        for scene in plan.scenes
        if not document.scene_ids or scene.scene_id in document.scene_ids
    )
    if document.scene_ids and set(document.scene_ids) != {scene.scene_id for scene in scenes}:
        raise ValueError("concept: unknown_scene")
    return scenes


def _requirements(
    document: ConceptInputV1, plan: StoryPlan, allowed_events: set[int]
) -> tuple[ConceptRequirementV1, ...]:
    selectors = {
        binding.requirement_index: binding.event_ids for binding in document.requirement_bindings
    }
    reference = document.subject.ref
    tag = None if reference is None else f"{reference.id}@{reference.version}"
    result = []
    for index, requirement in enumerate(plan.visual_requirements):
        explicit_ids = selectors.pop(index, None)
        linked = tag is not None and tag == requirement.catalog_ref
        matches = (
            requirement.kind == document.track
            and set(requirement.source_event_ids) <= allowed_events
        )
        if explicit_ids is not None and (
            not matches
            or explicit_ids != requirement.source_event_ids
            or (requirement.catalog_ref is not None and not linked and document.track != "style")
        ):
            raise ValueError("concept: incorrect_requirement_binding")
        if not matches or not (linked or explicit_ids is not None):
            continue
        anchor = plan.events[requirement.source_event_ids[0] - 1]
        result.append(
            ConceptRequirementV1(
                source_id=f"requirement-{index}",
                origin=requirement.origin,
                claim=requirement.label,
                event_ids=requirement.source_event_ids,
                source=StoryEventConceptSource(
                    kind="story_event",
                    story_plan_id=document.story_plan_id,
                    event_id=anchor.event_id,
                    event_sha256=anchor.sha256,
                ),
            )
        )
    if selectors:
        raise ValueError("concept: unknown_requirement")
    return tuple(result)


def _authored_evidence(
    document: ConceptInputV1,
    plan: StoryPlan,
    allowed_events: set[int],
    requirements: tuple[ConceptRequirementV1, ...],
    raw_sha: str,
) -> tuple[list[ConceptFactV1], list[ConceptSourcePinV1]]:
    facts: list[ConceptFactV1] = []
    sources: list[ConceptSourcePinV1] = []
    for fact in document.facts:
        source: ConceptSourceRefV1
        origin: Literal["authored", "literal", "artist_attested"]
        if fact.event_id is None:
            source = WorldConceptSource(kind="world", document_sha256=raw_sha, fact_id=fact.id)
            origin = "authored"
        else:
            if fact.event_id not in allowed_events:
                raise ValueError("concept: unknown_event")
            source = StoryEventConceptSource(
                kind="story_event",
                story_plan_id=document.story_plan_id,
                event_id=fact.event_id,
                event_sha256=plan.events[fact.event_id - 1].sha256,
            )
            origin = (
                "literal"
                if any(
                    item.origin == "literal"
                    and item.claim == fact.text
                    and fact.event_id in item.event_ids
                    for item in requirements
                )
                else "artist_attested"
            )
        facts.append(ConceptFactV1(id=fact.id, text=fact.text, source_id=fact.id, origin=origin))
        sources.append(ConceptSourcePinV1(id=fact.id, ref=source))
    return facts, sources


def _bind_evidence(
    document: ConceptInputV1,
    revision: ProjectRevision,
    plan: StoryPlan,
    structural_sha: str,
    raw_sha: str,
    artist_rounds: tuple[ConceptArtistRoundV1, ...],
    fixture: ConceptFixtureRepliesV1 | None,
) -> ConceptPlanningSeedV1:
    subject = _catalog_record(revision.assets, document.subject)
    selected = _selected_scenes(document, plan)
    allowed_events = {
        event for scene in selected for event in range(scene.event_start, scene.event_end + 1)
    }
    requirements = _requirements(document, plan, allowed_events)
    facts, sources = _authored_evidence(document, plan, allowed_events, requirements, raw_sha)
    for field in document.catalog_fields:
        reference = document.subject.ref
        if reference is None or subject is None or document.subject.kind == "project_style":
            raise ValueError("concept: missing_catalog_subject")
        source = CatalogConceptSource(
            kind="catalog",
            subject=SubjectRef(kind=document.subject.kind, ref=reference),
            field=field,
        )
        source_id = f"catalog-{field}"
        value = getattr(subject, field)
        facts.append(ConceptFactV1(id=source_id, text=value, source_id=source_id, origin="catalog"))
        sources.append(ConceptSourcePinV1(id=source_id, ref=source))
    if len({source_pin.id for source_pin in sources}) != len(sources) or (
        {source_pin.id for source_pin in sources}
        & {requirement.source_id for requirement in requirements}
    ):
        raise ValueError("concept: duplicate_source_id")
    fingerprints = []
    approved_references = []
    for reference_subject in document.reference_subjects:
        _catalog_record(revision.assets, reference_subject)
        fingerprint, applicable = resolve_dependency(revision.assets, reference_subject)
        if applicable is None:
            raise ValueError("concept: unapproved_reference")
        fingerprints.append(fingerprint.fingerprint)
        approved_references.append(applicable)
    artist_references = []
    available = {(asset.id, asset.version): asset for asset in revision.assets.references}
    for ref in document.reference_assets:
        asset = available.get(version_key(ref))
        if asset is None:
            raise ValueError("concept: unknown_reference_asset")
        pin = ConceptMediaPinV1(asset=ref, blob_id=asset.blob.blob_id, sha256=asset.blob.sha256)
        artist_references.append(pin)
        fingerprints.append(concept_digest(encode_json(pin)))
    return ConceptPlanningSeedV1(
        project_id=plan.project_id,
        chapter_id=plan.chapter_id,
        story_plan_id=document.story_plan_id,
        story_plan_base=plan.base_revision_id,
        storyboard_sha256=structural_sha,
        input_sha256=raw_sha,
        track=document.track,
        subject=document.subject,
        sheet_kinds=document.sheet_kinds,
        facts=tuple(facts),
        constraints=document.constraints,
        sources=tuple(sources),
        requirements=requirements,
        scenes=tuple(
            ConceptSceneSummaryV1(
                scene_id=scene.scene_id,
                heading=scene.label,
                event_start=scene.event_start,
                event_end=scene.event_end,
                beat_count=sum(
                    1
                    for beat in plan.beats
                    if scene.event_start <= beat.event_ids[0] <= scene.event_end
                ),
            )
            for scene in selected
        ),
        reference_fingerprints=tuple(sorted(fingerprints)),
        approved_references=tuple(approved_references),
        artist_references=tuple(artist_references),
        artist_rounds=artist_rounds,
        fixture=fixture,
    )


def concept_policy(policy: GenerationPolicy) -> GenerationPolicy:
    """Bind the concept output ceiling independently of other recipes."""

    ceiling = min(policy.output_token_ceiling, 1024)
    stages = tuple(
        (
            stage,
            min(limit, 1024) if stage == "concept_brief" else limit,
        )
        for stage, limit in policy.stage_output_token_ceilings
    )
    return replace(
        policy,
        output_token_ceiling=ceiling,
        stage_output_token_ceilings=stages,
    )


def concept_binding(request: StartWorkflow, policy: GenerationPolicy) -> GenerationBinding:
    if request.concept is None or concept_policy(policy) != policy:
        raise InvalidDataError("concept policy is not pinned")
    return GenerationBinding(
        run_id=request.run_id,
        generation_mode="visual-development",
        source_kind="concept_input",
        source_sha256=request.concept.input_sha256,
        policy_fingerprint=policy.fingerprint(),
        policy_json=policy.to_json(),
        schema_version=CONCEPT_EFFECT_BINDING_VERSION,
        recipe_revision=1,
    )


def _stage_input(projection: ConceptBriefProjectionV1, input_ceiling: int) -> StageInput:
    payload = projection.model_dump(
        mode="json",
        exclude={"feedback": {"decision_sha256"}, "omitted_records": True},
    )
    if len(canonical_json_bytes(payload)) > MAX_CONCEPT_PROJECTION_BYTES:
        raise GenerationInputError("concept projection exceeds the byte budget")
    return build_stage_input(
        CONCEPT_BRIEF_SPEC,
        payload,
        input_ceiling=input_ceiling - REPAIR_HINT_ALLOWANCE,
    )


def build_concept_brief_input(
    bound: ConceptPlanningSeedV1,
    round: int,
    feedback: ConceptFeedbackV1 | None,
    *,
    media: ConceptMedia,
    input_ceiling: int,
) -> tuple[StageInput, ConceptBriefProjectionV1]:
    if not 0 <= round <= 2 or (feedback is None) != (round == 0):
        raise InvalidDataError("concept round feedback does not match")
    artist: tuple[ConceptAlternativeV1, ...] = ()
    if media == "artist":
        if round >= len(bound.artist_rounds):
            raise InvalidDataError("concept artist round is unavailable")
        artist = bound.artist_rounds[round].alternatives
    elif media != "fixture":
        raise InvalidDataError("concept media mode is invalid")
    requirements = bound.requirements[: max(0, 24 - len(bound.sources))]
    omitted = len(bound.requirements) - len(requirements)
    scenes = bound.scenes
    while True:
        projection = ConceptBriefProjectionV1(
            story_plan_id=bound.story_plan_id,
            track=bound.track,
            subject=bound.subject,
            sheet_kinds=bound.sheet_kinds,
            facts=bound.facts,
            sources=bound.sources,
            constraints=bound.constraints,
            reference_fingerprints=bound.reference_fingerprints,
            requirements=requirements,
            scenes=scenes,
            media=media,
            alternative_keys=artist,
            feedback=feedback,
            allowed_source_ids=tuple(
                (*[pin.id for pin in bound.sources], *[item.source_id for item in requirements])
            ),
            omitted_records=omitted,
        )
        try:
            return _stage_input(projection, input_ceiling), projection
        except GenerationInputError:
            if scenes:
                scenes = scenes[:-1]
            elif requirements:
                requirements = requirements[:-1]
            else:
                raise InvalidDataError(
                    "mandatory concept evidence exceeds the input budget"
                ) from None
            omitted += 1


def _validate_seed(request: StartWorkflow, seed: ConceptPlanningSeedV1) -> ConceptRunInputsV1:
    selectors = request.concept
    if selectors is None or (request.project_id, request.chapter_id) != (
        seed.project_id,
        seed.chapter_id,
    ):
        raise StorageError("concept seed scope is invalid")
    if (
        selectors.story_plan_id != seed.story_plan_id
        or selectors.story_plan_base != seed.story_plan_base
        or selectors.storyboard_sha256 != seed.storyboard_sha256
        or selectors.input_sha256 != seed.input_sha256
        or selectors.track != seed.track
        or selectors.subject != seed.subject
        or selectors.sheet_kinds != seed.sheet_kinds
        or selectors.reference_fingerprints != seed.reference_fingerprints
        or (selectors.media == "artist") != bool(seed.artist_rounds)
        or (selectors.planner == "fixture") != (seed.fixture is not None)
        or (
            seed.fixture is not None
            and selectors.fixture_replies_sha256 != concept_digest(encode_concept(seed.fixture))
        )
    ):
        raise StorageError("concept seed selectors do not match")
    return selectors


def prepare_concept_round(
    request: StartWorkflow,
    seed: ConceptPlanningSeedV1,
    round: int,
    feedback: ConceptFeedbackV1 | None,
    policy: GenerationPolicy,
    binding: GenerationBinding,
) -> tuple[ConceptRoundInputV1, GenerationContext]:
    selectors = _validate_seed(request, seed)
    stage_input, projection = build_concept_brief_input(
        seed, round, feedback, media=selectors.media, input_ceiling=policy.input_token_ceiling
    )
    context = _context(request, round, projection, stage_input, policy, binding)
    record = ConceptRoundInputV1(
        round=round,
        projection=projection,
        projection_sha256=stage_input.digest,
        schema_sha256=CONCEPT_BRIEF_SPEC.schema_digest(),
        cache_key=compute_cache_key(context),
        effect_key=context.effect_key,
    )
    _LOGGER.debug(
        "concept brief projected",
        extra={
            "event": "concept_brief_projected",
            "run_id": str(request.run_id),
            "stage": "concept_brief",
            "round": round,
            "omitted_count": projection.omitted_records,
        },
    )
    return record, context


def _context(
    request: StartWorkflow,
    round: int,
    projection: ConceptBriefProjectionV1,
    stage: StageInput,
    policy: GenerationPolicy,
    binding: GenerationBinding,
) -> GenerationContext:
    if binding != concept_binding(request, policy):
        raise StorageError("concept generation policy binding does not match")
    selectors = request.concept
    assert selectors is not None
    spec_digest = CONCEPT_BRIEF_SPEC.schema_digest()
    input_digests = (
        selectors.story_plan_id,
        *selectors.reference_fingerprints,
        *(
            (selectors.fixture_replies_sha256,)
            if selectors.fixture_replies_sha256 is not None
            else ()
        ),
    )
    effect_digests = input_digests
    if projection.feedback is not None:
        effect_digests += (projection.feedback.decision_sha256,)
    effect_key = compute_concept_unit_effect_key(
        request,
        binding,
        slot=round + 1,
        input_digest=stage.digest,
        spec_digest=spec_digest,
        input_digests=effect_digests,
    )
    return GenerationContext(
        request=request,
        stage="concept_brief",
        spec=CONCEPT_BRIEF_SPEC,
        effect_key=effect_key,
        storyboard_sha256=selectors.storyboard_sha256,
        upstream=(),
        binding=binding,
        policy=policy,
        stage_input=stage,
        unit=GenerationUnit(
            kind="concept_brief",
            ordinal=round + 1,
            slot=round + 1,
            input_digest=stage.digest,
            source_digest=selectors.story_plan_id,
            spec_digest=spec_digest,
            effect_key=effect_key,
            input_digests=input_digests,
        ),
    )


def recover_concept_context(
    request: StartWorkflow,
    seed: ConceptPlanningSeedV1,
    record: ConceptRoundInputV1,
    policy: GenerationPolicy,
    binding: GenerationBinding,
) -> GenerationContext:
    """Recompute identities from registered business records before gateway recovery."""
    try:
        rebuilt, context = prepare_concept_round(
            request, seed, record.round, record.projection.feedback, policy, binding
        )
    except (InvalidDataError, ValueError):
        raise StorageError("concept round input is invalid") from None
    if record != rebuilt:
        raise StorageError("concept round input does not match its projection")
    return context


def plan_brief(
    record: ConceptRoundInputV1,
    context: GenerationContext,
    gateway: StructuredGenerationGateway,
    execution: ExecutionControl | None = None,
) -> PlannedBriefV1:
    if (
        gateway.policy != context.policy
        or context.stage_input is None
        or record.projection_sha256 != context.stage_input.digest
        or record.effect_key != context.effect_key
        or record.cache_key != compute_cache_key(context)
    ):
        raise StorageError("concept round does not match its gateway context")
    outcome = gateway.recover(context)
    if outcome is None:
        outcome = gateway.generate(context, execution)
    if outcome.disposition == "cache_hit":
        _LOGGER.debug(
            "concept brief cache reused",
            extra={
                "event": "concept_brief_cache_hit",
                "run_id": str(context.request.run_id),
                "stage": "concept_brief",
                "round": record.round,
            },
        )
    return _assemble_brief(record, outcome)


def _assemble_brief(record: ConceptRoundInputV1, outcome: StructuredOutcome) -> PlannedBriefV1:
    reply = cast(ConceptBriefReplyV1, outcome.output)
    projection = record.projection
    subject = projection.subject
    identity = _BriefIdentity(
        cache_key=outcome.cache_key, output_sha256=concept_digest(encode_json(reply))
    )
    brief = ConceptBrief(
        id=concept_id("brief", identity),
        version=1,
        source=SourceProvenance(kind="concept_planned", source_sha256=record.projection_sha256),
        kind="style" if subject.ref is None else "concept",
        subject=(
            None
            if subject.ref is None or subject.kind == "project_style"
            else SubjectRef(kind=subject.kind, ref=subject.ref)
        ),
        title=reply.title,
        description=reply.summary,
        constraints=projection.constraints,
        design=BriefDesignV1(
            track=projection.track,
            sheet_kinds=projection.sheet_kinds,
            facts=projection.facts,
            uncertainties=reply.uncertainties,
            proposals=reply.proposals,
            sources=(
                *projection.sources,
                *(
                    ConceptSourcePinV1(id=item.source_id, ref=item.source)
                    for item in projection.requirements
                ),
            ),
            planner_digest=outcome.cache_key,
        ),
    )
    artist = {item.key: item for item in projection.alternative_keys}
    alternatives = []
    for index, item in enumerate(reply.alternatives):
        authored = None if item.key is None else artist[item.key]
        if authored is None and item.label is None:
            raise StorageError("concept alternative label is missing")
        alternatives.append(
            PlannedAlternativeV1(
                key=(
                    concept_id(f"alternative-{index}", identity)
                    if authored is None
                    else authored.key
                ),
                label=authored.label if authored is not None else cast(str, item.label),
                description=authored.description if authored is not None else item.pitch,
                advice=item.pitch if authored is not None else None,
                uncertainties=item.uncertainties,
                style_guide=item.style_guide,
            )
        )
    return PlannedBriefV1(brief=brief, alternatives=tuple(alternatives))


class _BriefIdentity(FrozenDomainModel):
    cache_key: Sha256
    output_sha256: Sha256
