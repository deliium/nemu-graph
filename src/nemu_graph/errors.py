"""Stable, typed application errors.

Messages are constructed by NemuGraph code and must never embed user-controlled
values such as credentials, file contents, URLs, or raw exception text.
"""

from __future__ import annotations


class NemuError(Exception):
    """Base class for all NemuGraph errors with a stable machine-readable code."""

    code: str = "nemu_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ConfigError(NemuError):
    """Configuration is missing, unreadable, or invalid."""

    code = "invalid_config"


class InvalidDataError(NemuError):
    """Stored or supplied data does not match the supported schema."""

    code = "invalid_data"


class NotFoundError(NemuError):
    """A requested local entity does not exist."""

    code = "not_found"


class UnauthorizedError(NemuError):
    """A local API request did not carry a valid session credential."""

    code = "unauthorized"


class ForbiddenError(NemuError):
    """A local API request is authenticated but not permitted."""

    code = "forbidden"


class RevisionConflictError(NemuError):
    """A revision publication lost a compare-and-swap race or conflicted."""

    code = "revision_conflict"


class StorageError(NemuError):
    """Local storage could not complete an operation."""

    code = "storage_error"


class WorkflowBusyError(NemuError):
    """Another writer currently holds the project workflow gate."""

    code = "workflow_busy"


class WorkflowConflictError(NemuError):
    """A workflow request conflicts with durable run state."""

    code = "workflow_conflict"


class RetryExhaustedError(NemuError):
    """A bounded safe-retry budget has no credit remaining."""

    code = "retry_exhausted"

    def __init__(self) -> None:
        super().__init__("safe retry budget is exhausted")


class ConceptMediaRequiredError(WorkflowConflictError):
    """A concept round has no complete review alternative."""

    code = "concept_media_required"

    def __init__(self) -> None:
        super().__init__("concept review requires complete media")


class ConceptRevisionLimitError(WorkflowConflictError):
    code = "concept_revision_limit"

    def __init__(self) -> None:
        super().__init__("concept revision limit has been reached")


class ConceptAncestryUnverifiedError(WorkflowConflictError):
    code = "concept_ancestry_unverified"

    def __init__(self) -> None:
        super().__init__("concept approval ancestry could not be verified")


class WorkflowInterruptedError(NemuError):
    """A workflow stage failed unexpectedly and needs explicit inspection."""

    code = "workflow_interrupted"

    def __init__(self) -> None:
        super().__init__("workflow interrupted; inspect status and resume explicitly")


class ProviderUnavailableError(NemuError):
    """An external provider could not be reached or was temporarily unavailable."""

    code = "provider_unavailable"


class ProviderResponseError(NemuError):
    """An external provider returned a non-success or malformed response."""

    code = "provider_response"


class ProviderAuthError(NemuError):
    """The provider rejected the configured credentials."""

    code = "provider_auth"


class ProviderRateLimitedError(NemuError):
    """The provider explicitly rejected a request as rate limited."""

    code = "provider_rate_limited"

    def __init__(self, retry_after_seconds: float | None = None) -> None:
        super().__init__("provider rate limited the request")
        self.retry_after_seconds = retry_after_seconds


class ProviderRejectedError(NemuError):
    """The provider definitively rejected the request as invalid."""

    code = "provider_rejected"


class ProviderDeadlineError(NemuError):
    """The bounded generation deadline elapsed before a durable result."""

    code = "provider_deadline"


class ProviderCancelledError(NemuError):
    """Generation was cancelled by the caller."""

    code = "provider_cancelled"

    def __init__(self, *, possibly_sent: bool) -> None:
        super().__init__("generation was cancelled")
        self.possibly_sent = possibly_sent


class ProviderAmbiguousError(NemuError):
    """A possible external send has no durable result and must be reconciled."""

    code = "provider_ambiguous"


class StructuredOutputError(NemuError):
    """A completed provider reply did not satisfy the stage contract."""

    code = "structured_output_invalid"

    def __init__(self, validation_class: str) -> None:
        super().__init__("structured output did not satisfy the stage contract")
        self.validation_class = validation_class


class StructuredOutputExhaustedError(NemuError):
    """No structured attempt remains inside the bounded retry policy."""

    code = "structured_output_exhausted"

    def __init__(
        self,
        message: str = "structured output attempts are exhausted",
        *,
        findings: tuple[dict[str, object], ...] = (),
    ) -> None:
        super().__init__(message)
        self.findings = findings


class GenerationInputError(NemuError):
    """The selected stage input does not fit the configured admission budget."""

    code = "generation_input_too_large"


class GenerationConfigError(NemuError):
    """Structured generation is selected but its configuration is unusable."""

    code = "generation_not_configured"


class StoryPlanNotReadyError(NemuError):
    """A known story-planning run has not published an artifact yet."""

    code = "story_plan_not_ready"

    def __init__(self) -> None:
        super().__init__("story plan is not ready")


class ContinuityNotReadyError(NemuError):
    """A known visual-continuity run has not published an artifact yet."""

    code = "continuity_not_ready"

    def __init__(self) -> None:
        super().__init__("continuity artifact is not ready")


class DirectionNotReadyError(NemuError):
    """A known panel-direction run has not published an artifact yet."""

    code = "direction_not_ready"

    def __init__(self) -> None:
        super().__init__("panel direction artifact is not ready")


class ContinuityOutputLimitError(NemuError):
    """The canonical continuity artifact exceeds the publication ceiling."""

    code = "continuity_output_limit"

    def __init__(self) -> None:
        super().__init__("continuity artifact exceeds the output limit")


class StructuralLayoutInvalidError(InvalidDataError):
    """One or more projected pages cannot be laid out safely."""

    def __init__(self, failed_pages: tuple[dict[str, object], ...]) -> None:
        super().__init__("structural layout is invalid")
        self.failed_pages = failed_pages


class StoryPlanFailedError(NemuError):
    """A story-planning run failed with one recorded safe error code."""

    code = "story_plan_failed"

    def __init__(self, error_code: str, findings: tuple[dict[str, object], ...]) -> None:
        super().__init__("story plan run failed")
        self.failure_code = error_code
        self.findings = findings
        self.code = error_code


class CompositionInvalidError(InvalidDataError):
    """A composition is internally inconsistent or does not match its source."""

    code = "composition_invalid"

    def __init__(self, reason: str) -> None:
        super().__init__("composition is invalid")
        self.reason = reason


class CompositionUnapprovedError(WorkflowConflictError):
    """A render names a composition with no matching explicit approval."""

    code = "composition_unapproved"

    def __init__(self) -> None:
        super().__init__("composition has no matching approval")


class CompositionStaleError(WorkflowConflictError):
    """An approval exists for the composition but not for its current guide."""

    code = "composition_stale"

    def __init__(self) -> None:
        super().__init__("composition approval is stale")


class CompositionRequiredError(InvalidDataError):
    """The composition-controlled recipe needs an approved composition."""

    code = "composition_required"

    def __init__(self) -> None:
        super().__init__("composition-controlled rendering requires a composition")


class RenderUnavailableError(NemuError):
    """Rendering is disabled or its optional local configuration is unusable."""

    code = "render_unavailable"

    def __init__(self) -> None:
        super().__init__("render backend is unavailable; use structural-nemu")


class RenderRejectedError(NemuError):
    """The local renderer definitively rejected a submitted workflow."""

    code = "render_rejected"

    def __init__(self) -> None:
        super().__init__("render request was rejected")


class RenderFailedError(NemuError):
    """A submitted render job failed before it produced a valid draft."""

    code = "render_failed"

    def __init__(self) -> None:
        super().__init__("render job failed")


class RenderUnresolvedError(NemuError):
    """A submitted render job has no confirmed terminal observation."""

    code = "render_unresolved"

    def __init__(self) -> None:
        super().__init__("render job is unresolved; inspect status and resume")


class PageCompositionError(InvalidDataError):
    """One selected layer cannot be composed safely; carries a fixed code."""

    def __init__(
        self,
        finding_code: str,
        message: str,
        *,
        panel_id: object | None = None,
        text_id: object | None = None,
        overlay_id: object | None = None,
        role: str | None = None,
    ) -> None:
        super().__init__(message)
        self.finding_code = finding_code
        self.panel_id = panel_id
        self.text_id = text_id
        self.overlay_id = overlay_id
        self.role = role


class PageExportLimitError(InvalidDataError):
    """One selected input exceeds the bounded per-page export budget."""

    def __init__(self) -> None:
        super().__init__("page export input exceeds its bound")


class PageExportError(NemuError):
    """A page export failed with only bounded, safe findings."""

    code = "invalid_data"

    def __init__(
        self,
        code: str,
        message: str,
        *,
        findings: tuple[dict[str, object], ...] = (),
        omitted_count: int = 0,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.findings = findings
        self.omitted_count = omitted_count


class RenderCancelUnsupportedError(NemuError):
    """The backend cannot acknowledge the targeted cancellation action."""

    code = "render_cancel_unsupported"

    def __init__(self) -> None:
        super().__init__("render cancellation is not supported by the backend")
