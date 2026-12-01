"""Visual-bible entity, version, approval, and status contract tests."""

from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError
from support import (
    APPEARANCE_ID,
    APPROVAL_ID,
    BRIEF_ID,
    CHARACTER_ID,
    CONCEPT_ID,
    ENTRY_ID,
    LOCATION_ID,
    VARIANT_ID,
    source,
)

from nemu_graph.domain.values import SourceProvenance, VersionRef
from nemu_graph.domain.visual_bible import (
    AppearanceVariant,
    BriefDesignV1,
    Character,
    ConceptBrief,
    DesignApproval,
    DesignSheetV1,
    DesignVariant,
    EntrySubject,
    Location,
    Prop,
    StyleGuide,
    SubjectRef,
    VisualBible,
    VisualBibleEntry,
)

VARIANT_2 = UUID("90000000-0000-4000-8000-000000000012")
APPROVAL_2 = UUID("90000000-0000-4000-8000-000000000013")
ENTRY_2 = UUID("90000000-0000-4000-8000-000000000014")
PROP_ID = UUID("90000000-0000-4000-8000-000000000015")


def _character(version: int = 1) -> Character:
    return Character(
        id=CHARACTER_ID,
        version=version,
        source=source(),
        name="Aoi",
        description="Rain-soaked student.",
    )


def _appearance(character_version: int = 1, version: int = 1) -> AppearanceVariant:
    return AppearanceVariant(
        id=APPEARANCE_ID,
        version=version,
        source=source(),
        character=VersionRef(id=CHARACTER_ID, version=character_version),
        label="School uniform",
        description="Navy blazer, wet hair.",
    )


def _location(version: int = 1) -> Location:
    return Location(
        id=LOCATION_ID,
        version=version,
        source=source(),
        name="Bus stop",
        description="A quiet stop in the rain.",
    )


def _brief(
    *,
    kind: str = "concept",
    subject_kind: str = "character",
    subject_version: int = 1,
    version: int = 1,
) -> ConceptBrief:
    subject = None
    if kind == "concept":
        subject = SubjectRef(
            kind=subject_kind,  # type: ignore[arg-type]
            ref=VersionRef(
                id=CHARACTER_ID if subject_kind == "character" else LOCATION_ID,
                version=subject_version,
            ),
        )
    return ConceptBrief(
        id=BRIEF_ID,
        version=version,
        source=source(),
        kind=kind,  # type: ignore[arg-type]
        subject=subject,
        title="Rain reunion",
        description="Cold light, wet asphalt, restrained emotion.",
        constraints=("no gore",),
    )


def _variant(
    *,
    variant_id: UUID = VARIANT_ID,
    brief_version: int = 1,
    concept_assets: tuple[VersionRef, ...] | None = None,
    version: int = 1,
) -> DesignVariant:
    assets = (VersionRef(id=CONCEPT_ID, version=1),) if concept_assets is None else concept_assets
    return DesignVariant(
        id=variant_id,
        version=version,
        source=source(),
        brief=VersionRef(id=BRIEF_ID, version=brief_version),
        label="Variant A",
        concept_assets=assets,
    )


def _approval(
    *,
    approval_id: UUID = APPROVAL_ID,
    variant_id: UUID = VARIANT_ID,
    decision: str = "approved",
    version: int = 1,
) -> DesignApproval:
    return DesignApproval(
        id=approval_id,
        version=version,
        source=source(),
        variant=VersionRef(id=variant_id, version=1),
        decision=decision,  # type: ignore[arg-type]
        reviewer_id=UUID("b0000000-0000-4000-8000-000000000001"),
    )


def _entry(
    *,
    entry_id: UUID = ENTRY_ID,
    approval_id: UUID | None = APPROVAL_ID,
    subject_kind: str = "character",
    subject_version: int = 1,
    status: str = "approved",
    version: int = 1,
) -> VisualBibleEntry:
    subject = EntrySubject(
        kind=subject_kind,  # type: ignore[arg-type]
        ref=VersionRef(
            id=CHARACTER_ID if subject_kind == "character" else LOCATION_ID,
            version=subject_version,
        ),
    )
    return VisualBibleEntry(
        id=entry_id,
        version=version,
        source=source(),
        subject=subject,
        status=status,  # type: ignore[arg-type]
        approval=None if approval_id is None else VersionRef(id=approval_id, version=1),
    )


def _catalog(**overrides: object) -> VisualBible:
    values: dict[str, object] = {
        "characters": (_character(),),
        "appearances": (_appearance(),),
        "locations": (_location(),),
        "briefs": (_brief(),),
        "variants": (_variant(),),
        "approvals": (_approval(),),
        "entries": (_entry(),),
    }
    values.update(overrides)
    return VisualBible.model_validate(values)


def test_complete_approved_pipeline_is_valid() -> None:
    catalog = _catalog()

    assert catalog.entries[0].status == "approved"
    assert catalog.approvals[0].decision == "approved"


def test_pinned_versions_are_exact_not_latest() -> None:
    catalog = _catalog(
        characters=(_character(version=1), _character(version=2)),
        appearances=(_appearance(character_version=1),),
        briefs=(_brief(subject_version=1),),
    )

    assert [character.version for character in catalog.characters] == [1, 2]
    assert catalog.appearances[0].character.version == 1


@pytest.mark.parametrize(
    "catalog",
    [
        {"characters": ()},
        {"locations": (), "briefs": (_brief(subject_kind="location"),)},
        {"variants": (_variant(brief_version=2),)},
        {"approvals": ()},
        {"variants": (), "approvals": ()},
    ],
)
def test_dangling_catalog_references_are_rejected(catalog: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _catalog(**catalog)


def test_duplicate_versions_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _catalog(characters=(_character(), _character()))


def test_approval_is_immutable_per_exact_variant_version() -> None:
    with pytest.raises(ValidationError):
        _catalog(approvals=(_approval(), _approval(approval_id=APPROVAL_2)))


def test_approved_variant_requires_a_concept_asset() -> None:
    with pytest.raises(ValidationError):
        _catalog(variants=(_variant(concept_assets=()),))


def test_rejected_approval_cannot_satisfy_an_approved_entry() -> None:
    with pytest.raises(ValidationError):
        _catalog(approvals=(_approval(decision="rejected"),))


def test_entry_status_requires_compatible_approval() -> None:
    with pytest.raises(ValidationError):
        _catalog(entries=(_entry(status="approved", approval_id=None),))
    with pytest.raises(ValidationError):
        _catalog(entries=(_entry(status="draft"),))


def test_only_the_latest_entry_version_participates_in_active_check() -> None:
    catalog = _catalog(
        variants=(_variant(), _variant(variant_id=VARIANT_2)),
        approvals=(_approval(), _approval(approval_id=APPROVAL_2, variant_id=VARIANT_2)),
        entries=(
            _entry(),
            _entry(entry_id=ENTRY_2),
            _entry(status="draft", approval_id=None, version=2),
        ),
    )
    assert len(catalog.entries) == 3


def test_duplicate_active_entries_for_one_subject_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _catalog(
            variants=(_variant(), _variant(variant_id=VARIANT_2)),
            approvals=(_approval(), _approval(approval_id=APPROVAL_2, variant_id=VARIANT_2)),
            entries=(_entry(), _entry(entry_id=ENTRY_2)),
        )


def test_entry_approval_subject_must_match() -> None:
    with pytest.raises(ValidationError):
        _catalog(
            briefs=(_brief(subject_kind="location"),),
            entries=(_entry(),),
        )


def test_entry_subject_must_resolve() -> None:
    with pytest.raises(ValidationError):
        _catalog(characters=(), appearances=(), entries=(_entry(),))


def test_concept_and_style_briefs_require_matching_subjects() -> None:
    with pytest.raises(ValidationError):
        ConceptBrief(
            id=BRIEF_ID,
            version=1,
            source=source(),
            kind="concept",
            subject=None,
            title="Concept",
            description="No subject.",
        )

    with pytest.raises(ValidationError):
        ConceptBrief(
            id=BRIEF_ID,
            version=1,
            source=source(),
            kind="style",
            subject=SubjectRef(kind="character", ref=VersionRef(id=CHARACTER_ID, version=1)),
            title="Style",
            description="Ink wash.",
        )


@pytest.mark.parametrize(
    ("track", "subject", "sheet"),
    [
        (
            "character",
            EntrySubject(kind="appearance", ref=VersionRef(id=APPEARANCE_ID, version=1)),
            "costume",
        ),
        (
            "location",
            EntrySubject(kind="location", ref=VersionRef(id=LOCATION_ID, version=1)),
            "environment",
        ),
        ("prop", EntrySubject(kind="prop", ref=VersionRef(id=PROP_ID, version=1)), "object"),
        ("style", EntrySubject(kind="project_style"), "style_sample"),
    ],
)
def test_structured_catalog_preserves_exact_sheet_bindings(track, subject, sheet) -> None:
    design = BriefDesignV1(track=track, sheet_kinds=(sheet,), planner_digest="1" * 64)
    subject_ref = None if subject.ref is None else SubjectRef(kind=subject.kind, ref=subject.ref)
    brief = ConceptBrief(
        id=BRIEF_ID,
        version=1,
        source=SourceProvenance(kind="concept_planned", source_sha256="2" * 64),
        kind="style" if subject_ref is None else "concept",
        subject=subject_ref,
        title="Subject study",
        description="A selected design.",
        design=design,
    )
    variant = _variant()
    variant.sheets = (DesignSheetV1(kind=sheet, asset=variant.concept_assets[0]),)
    if track == "style":
        variant.style_guide = StyleGuide(
            ink=("Dry lines",),
            contrast=("Deep blacks",),
            screentone=("Coarse dots",),
            mood=("Quiet",),
        )
    entry = _entry()
    entry.subject = subject
    props = (Prop(id=PROP_ID, version=1, source=source(), name="Umbrella", description="Black"),)
    catalog = _catalog(briefs=(brief,), variants=(variant,), entries=(entry,), props=props)
    reloaded = VisualBible.model_validate_json(catalog.model_dump_json())
    assert reloaded.variants[0].sheets == variant.sheets

    wrong_sheet = variant.model_copy(update={"sheets": (*variant.sheets, *variant.sheets)})
    with pytest.raises(ValidationError, match="invalid_sheets"):
        _catalog(briefs=(brief,), variants=(wrong_sheet,), entries=(entry,), props=props)
    if track == "prop":
        with pytest.raises(ValidationError, match="subject: unresolved"):
            _catalog(briefs=(brief,), variants=(variant,), entries=(entry,))
    if track == "style":
        with pytest.raises(ValidationError, match="style_guide_mismatch"):
            _catalog(
                briefs=(brief,),
                variants=(variant.model_copy(update={"style_guide": None}),),
                entries=(entry,),
            )


def test_structured_draft_accepts_partial_sheets_but_approval_does_not() -> None:
    brief = _brief()
    brief.design = BriefDesignV1(
        track="character", sheet_kinds=("turnaround", "costume"), planner_digest="1" * 64
    )
    variant = _variant()
    variant.sheets = (DesignSheetV1(kind="costume", asset=variant.concept_assets[0]),)
    assert _catalog(briefs=(brief,), variants=(variant,), approvals=(), entries=())
    with pytest.raises(ValidationError, match="incomplete_sheets"):
        _catalog(briefs=(brief,), variants=(variant,))


def test_structured_approval_requires_exact_subject_version() -> None:
    brief = _brief()
    brief.design = BriefDesignV1(
        track="character", sheet_kinds=("turnaround",), planner_digest="1" * 64
    )
    variant = _variant()
    variant.sheets = (DesignSheetV1(kind="turnaround", asset=variant.concept_assets[0]),)
    with pytest.raises(ValidationError, match="subject_version_mismatch"):
        _catalog(
            characters=(_character(), _character(2)),
            briefs=(brief,),
            variants=(variant,),
            entries=(_entry(subject_version=2),),
        )


def test_structured_brief_rejects_the_wrong_subject_track() -> None:
    design = BriefDesignV1(track="prop", sheet_kinds=("object",), planner_digest="1" * 64)
    with pytest.raises(ValidationError, match="subject_track_mismatch"):
        ConceptBrief.model_validate({**_brief().model_dump(), "design": design})
