from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import MediaType
from app.simple.models import (
    AutomationJobState,
    AutomationRunState,
    DownloadCleanupState,
    DownloadState,
    EpisodeState,
    MediaState,
    SearchState,
)
from app.simple.regions import NextFindRegion


class Page(BaseModel):
    items: list[object]
    total: int
    page: int
    page_size: int


class EpisodeView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    season_number: int
    episode_number: int
    title: str | None
    air_date: datetime | None
    state: EpisodeState


class MediaSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    source: str
    source_item_id: str
    media_type: MediaType
    tmdb_id: int | None
    title: str
    original_title: str | None
    country_codes: list[str]
    original_language: str | None
    regions: list[NextFindRegion]
    year: int | None
    poster_path: str | None
    state: MediaState
    attention_reason: str | None
    discovered_at: datetime
    updated_at: datetime


class MediaFilterOptions(BaseModel):
    media_types: list[MediaType]
    regions: list[NextFindRegion]
    states: list[MediaState]
    years: list[int]


class MediaPage(BaseModel):
    items: list[MediaSummary]
    total: int
    page: int
    page_size: int
    filter_options: MediaFilterOptions


class SearchCreate(BaseModel):
    # Omitted: search the sites the automation policy uses -- the same search
    # quick fill and the scheduler read back from the result cache.
    site_ids: list[str] | None = Field(default=None, min_length=1, max_length=10)
    # Skip the short-lived result cache; the UI's refresh button sets this.
    force: bool = False

    @field_validator("site_ids")
    @classmethod
    def normalize_sites(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        normalized = list(dict.fromkeys(value.strip().lower() for value in values if value.strip()))
        if not normalized:
            raise ValueError("at least one site is required")
        return normalized


class LibrarySyncView(BaseModel):
    """Progress of the background NextFind sync.

    ``created`` and ``updated`` keep the old synchronous response readable
    for clients that still treat the POST reply as the finished result.
    """

    model_config = ConfigDict(from_attributes=True)

    state: Literal["IDLE", "RUNNING", "SUCCEEDED", "FAILED"]
    created: int = 0
    updated: int = 0
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class SearchView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    media_id: str
    site_ids: list[str]
    state: SearchState
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None


class CandidateView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    search_id: str
    site_id: str
    torrent_id: str
    title: str
    details_url: str | None = None
    size_bytes: int | None
    seeders: int | None
    resolution: str | None
    source: str | None
    codec: str | None
    download_factor: float | None
    collection_type: str | None
    file_count: int | None
    season_coverage: list[int]
    episode_coverage: list[str]
    score: float
    reasons: list[str]
    warnings: list[str]


class SearchDetail(SearchView):
    candidates: list[CandidateView] = Field(default_factory=list)


class RejectedCandidateView(BaseModel):
    candidate_id: str | None = None
    title: str | None = None
    reasons: list[str] = Field(default_factory=list)


class AutomationOutcomeView(BaseModel):
    """Why the last automation attempt did or did not download anything."""

    job_id: str
    state: AutomationJobState
    created_at: datetime
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    candidate_count: int = 0
    selected_title: str | None = None
    selected_score: float | None = None
    search_cooldown_until: str | None = None
    download_skipped: str | None = None
    rejected: list[RejectedCandidateView] = Field(default_factory=list)


class MediaDetail(MediaSummary):
    episodes: list[EpisodeView] = Field(default_factory=list)
    latest_search: SearchView | None = None
    latest_automation: AutomationOutcomeView | None = None
    minimum_score_override: float | None = None
    subscribed: bool = False
    # False when subscribed but the policy scope is still "filters", i.e. the
    # subscription list is not what automation is reading.
    subscription_active: bool = False


class QuickFillRequest(BaseModel):
    # Skip the five-minute result cache and ask the site again.
    force: bool = False


class QuickFillResult(BaseModel):
    search: SearchDetail
    selected_candidate_id: str | None = None
    download: DownloadView | None = None
    rejected: list[RejectedCandidateView] = Field(default_factory=list)


class SubscriptionUpdate(BaseModel):
    subscribed: bool


class BulkSubscriptionUpdate(BaseModel):
    media_ids: list[str] = Field(min_length=1, max_length=500)
    subscribed: bool


class BulkSubscriptionResult(BaseModel):
    subscribed_total: int
    changed: int


class MinimumScoreOverrideUpdate(BaseModel):
    # None clears the override and falls back to the policy threshold.
    minimum_score: float | None = Field(default=None, ge=0, le=1)


class DownloadCreate(BaseModel):
    confirm_warnings: bool = False


class DownloadView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    media_id: str
    candidate_id: str
    info_hash: str | None
    name: str
    state: DownloadState
    progress: float
    download_speed: int
    upload_speed: int
    ratio: float
    error_message: str | None
    completed_at: datetime | None
    seeding_seconds: int
    cleanup_state: DownloadCleanupState
    cleanup_marked_at: datetime | None
    cleanup_deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CleanupPreviewEntry(BaseModel):
    """One row of "this is what the cleanup would touch next"."""

    download_id: str
    media_title: str
    name: str
    size_bytes: int
    completed_at: datetime | None
    seeding_days: float
    required_seeding_days: int
    cleanup_state: DownloadCleanupState
    deletes_at: datetime | None
    blocked_reason: str | None
    # BACKLOG (held wholesale when the feature arrived), MANUAL or TAG_REMOVED
    # (the operator chose to keep it); None unless cleanup_state is HELD.
    hold_reason: str | None = None


class CleanupPreview(BaseModel):
    enabled: bool
    dry_run: bool
    delete_authorized: bool
    reclaimable_bytes: int
    # What releasing every eligible held download would free.  Held items are
    # in ``items`` with cleanup_state HELD and are never touched as they are.
    held_reclaimable_bytes: int = 0
    items: list[CleanupPreviewEntry]


class DownloadPage(BaseModel):
    items: list[DownloadView]
    total: int
    page: int
    page_size: int


class CleanupHoldUpdate(BaseModel):
    # True keeps the download out of automatic cleanup; False lets it back in.
    held: bool


class CleanupHoldBulkUpdate(BaseModel):
    download_ids: list[str] = Field(min_length=1, max_length=500)
    held: bool


class CleanupHoldSkipped(BaseModel):
    download_id: str
    reason: str


class CleanupHoldBulkResult(BaseModel):
    changed: int
    skipped: list[CleanupHoldSkipped] = Field(default_factory=list)


class ImportMatchRequest(BaseModel):
    # Titles, TMDB ids or TMDB links, one per line.
    text: str = Field(min_length=1, max_length=40_000)


class ImportMediaChoice(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    media_id: str
    title: str
    original_title: str | None
    year: int | None
    media_type: MediaType
    tmdb_id: int | None
    in_library: bool = False


class ImportMatchLine(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    raw: str
    status: Literal[
        "MATCHED", "AMBIGUOUS", "NOT_MISSING", "DOWNLOADING", "NOT_FOUND", "DUPLICATE"
    ]
    media: ImportMediaChoice | None = None
    choices: list[ImportMediaChoice] = Field(default_factory=list)
    note: str | None = None


class ImportMatchResult(BaseModel):
    lines: list[ImportMatchLine]
    # Lines beyond the limit are not looked at; say so rather than drop them.
    truncated: bool = False


class ImportStartRequest(BaseModel):
    media_ids: list[str] = Field(min_length=1, max_length=200)
    # The ones among them that are already in the library and that the
    # operator asked for anyway.  Anything else not missing is refused.
    existing_ids: list[str] = Field(default_factory=list, max_length=200)


class ImportBatchItemView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    media_id: str
    title: str
    outcome: Literal[
        "PENDING",
        "RUNNING",
        "DOWNLOADED",
        "ALREADY_PRESENT",
        "NO_CANDIDATE",
        "FAILED",
        "CANCELLED",
    ]
    message: str | None = None
    selected_title: str | None = None
    download_id: str | None = None
    in_library: bool = False


class ImportBatchView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    state: Literal["IDLE", "RUNNING", "FINISHED", "CANCELLED"]
    started_by: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancel_requested: bool = False
    items: list[ImportBatchItemView] = Field(default_factory=list)


class ActivityView(BaseModel):
    """One thing that was done: when, by whom, on whose decision, and why."""

    id: str
    created_at: datetime
    event: str
    category: Literal["download", "cleanup", "library", "search", "settings"]
    message: str
    # None on rows written before the actor was recorded.
    actor: str | None
    trigger: Literal["MANUAL", "AUTO"] | None
    reason: str | None
    details: dict[str, object]
    media_id: str | None
    media_title: str | None


class ActivityPage(BaseModel):
    items: list[ActivityView]
    total: int
    page: int
    page_size: int


class SyncResult(BaseModel):
    created: int = 0
    updated: int = 0


class IdentityRequest(BaseModel):
    tmdb_id: int | None = Field(default=None, gt=0)


class SelectionRules(BaseModel):
    # Empty preserves the global threshold, otherwise the five fixed era bands.
    era_scores: list[Annotated[float, Field(ge=0, le=1)]] = Field(
        default_factory=list, max_length=5
    )
    scarcity_discount: float = Field(default=0, ge=0, le=0.1)
    verify_episode_ranges: bool = False

    @field_validator("era_scores")
    @classmethod
    def complete_eras(cls, scores: list[float]) -> list[float]:
        if len(scores) not in (0, 5):
            raise ValueError("provide all five era thresholds or an empty list")
        return scores


class SimulationRequest(SelectionRules):
    model_config = ConfigDict(extra="forbid")
    minimum_score: float = Field(ge=0, le=1)
    window_days: Literal[7, 30] = 7


class AutomationPolicyUpdate(SelectionRules):
    enabled: bool = False
    dry_run: bool = True
    auto_identify: bool = True
    scope_mode: Literal["filters", "selected"] = "filters"
    regions: list[NextFindRegion] = Field(default_factory=list, max_length=6)
    years: list[int] = Field(default_factory=list, max_length=100)
    selected_media_ids: list[str] = Field(default_factory=list, max_length=500)
    site_ids: list[str] = Field(default_factory=lambda: ["avistaz"], min_length=1, max_length=10)
    media_types: list[MediaType] = Field(
        default_factory=lambda: [MediaType.MOVIE, MediaType.TV], min_length=1
    )
    minimum_score: float = Field(default=0.7, ge=0, le=1)
    minimum_seeders: int = Field(default=1, ge=0)
    max_size_bytes: int | None = Field(default=None, gt=0)
    allow_warnings: bool = False
    interval_minutes: int = Field(default=60, ge=5, le=24 * 60)
    retry_delay_minutes: int = Field(default=30, ge=1, le=24 * 60)
    max_attempts: int = Field(default=3, ge=1, le=10)
    daily_download_limit: int = Field(default=3, ge=1, le=100)
    daily_download_bytes: int | None = Field(default=None, gt=0)
    # Backoff after an empty search, in hours.  Presets in the UI: 激进
    # 6/24/72, 平衡 24/72/168 (default), 保守 72/168/336.
    cooldown_tier_1_hours: int = Field(default=24, ge=1, le=24 * 30)
    cooldown_tier_2_hours: int = Field(default=72, ge=1, le=24 * 30)
    cooldown_tier_3_hours: int = Field(default=168, ge=1, le=24 * 30)
    # Variety shows publish one episode a week and never finish a season,
    # so they are followed by chasing the newest few episodes.  0 = off.
    variety_recent_episodes: int = Field(default=5, ge=0, le=50)
    # Variety shows are excluded from automation unless this is turned on.
    automate_variety: bool = False
    # Release-quality weights (relative; normalised when scoring).
    weight_resolution: int = Field(default=44, ge=0, le=100)
    weight_size: int = Field(default=24, ge=0, le=100)
    weight_source: int = Field(default=12, ge=0, le=100)
    weight_seeders: int = Field(default=13, ge=0, le=100)
    weight_promotion: int = Field(default=3, ge=0, le=100)
    # Seeders below this count as a risk; above it, merely fine.
    seeder_floor: int = Field(default=3, ge=1, le=100)
    # Space reclaim.  Deleting downloaded files cannot be undone, so the switch
    # is off, the mode is dry-run, and ENABLE_QB_DELETE gates it besides.
    cleanup_enabled: bool = False
    cleanup_dry_run: bool = True
    # Ten days, not seven: AvistaZ requires seven days of seeding and a client
    # counts more seeding time than the tracker credits, so the default leaves
    # headroom instead of sitting exactly on the hit-and-run line.
    cleanup_after_days: int = Field(default=10, ge=1, le=365)
    cleanup_min_seeding_days: int = Field(default=10, ge=1, le=365)
    cleanup_grace_days: int = Field(default=2, ge=0, le=30)
    cleanup_require_library_confirmed: bool = True
    cleanup_daily_limit: int = Field(default=20, ge=1, le=500)
    # Let downloads that predate space reclaim into it once they qualify.
    cleanup_release_backlog: bool = False

    @field_validator("site_ids")
    @classmethod
    def normalize_policy_sites(cls, values: list[str]) -> list[str]:
        normalized = list(dict.fromkeys(value.strip().lower() for value in values if value.strip()))
        if not normalized:
            raise ValueError("at least one site is required")
        return normalized

    @field_validator("selected_media_ids")
    @classmethod
    def normalize_selected_media_ids(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))

    @field_validator("years")
    @classmethod
    def normalize_years(cls, values: list[int]) -> list[int]:
        if any(year < 1870 or year > 2200 for year in values):
            raise ValueError("years must be between 1870 and 2200")
        return sorted(set(values), reverse=True)

    @model_validator(mode="after")
    def require_manual_selection(self) -> AutomationPolicyUpdate:
        if self.scope_mode == "selected" and not self.selected_media_ids:
            raise ValueError("manual selection requires at least one media item")
        return self

    @model_validator(mode="after")
    def require_increasing_cooldowns(self) -> AutomationPolicyUpdate:
        # A tier that is shorter than the one before it would make the second
        # miss retry sooner than the first -- backoff running backwards.
        if not (
            self.cooldown_tier_1_hours
            <= self.cooldown_tier_2_hours
            <= self.cooldown_tier_3_hours
        ):
            raise ValueError("cooldown tiers must not decrease")
        return self


class AutomationPolicyView(AutomationPolicyUpdate):
    model_config = ConfigDict(from_attributes=True)

    updated_at: datetime
    last_run_at: datetime | None


class AutomationJobView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    media_id: str
    media_title: str
    state: AutomationJobState
    search_id: str | None
    selected_candidate_id: str | None
    download_id: str | None
    retry_of_job_id: str | None
    trigger: str
    attempt_count: int
    next_attempt_at: datetime | None
    decision: dict[str, object]
    outcome: str | None = None
    error_code: str | None
    error_message: str | None
    created_at: datetime
    finished_at: datetime | None
    superseded_at: datetime | None


class AutomationJobPage(BaseModel):
    items: list[AutomationJobView]
    total: int
    page: int
    page_size: int


class AutomationOutcomeCounts(BaseModel):
    downloaded: int = 0
    existing_download: int = 0
    awaiting_library: int = 0
    no_match: int = 0
    dry_run: int = 0
    skipped: int = 0
    unknown: int = 0


class AutomationRunView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    trigger: str
    state: AutomationRunState
    created: int = Field(validation_alias="created_count")
    succeeded: int = Field(validation_alias="succeeded_count")
    failed: int = Field(validation_alias="failed_count")
    deferred: int = Field(validation_alias="deferred_count")
    outcomes: AutomationOutcomeCounts = Field(default_factory=AutomationOutcomeCounts)
    error_message: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class AutomationRunPage(BaseModel):
    """A paginated list of automation executions.

    A run is the unit shown in the automation history (rather than an
    individual media job).  Keep the same compact run representation used by
    the existing status endpoints so clients can use either endpoint without
    a translation layer.
    """

    items: list[AutomationRunView]
    total: int
    page: int
    page_size: int
