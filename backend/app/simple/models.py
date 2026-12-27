from __future__ import annotations

import hashlib
from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    event,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core import audit
from app.core.time import utc_now
from app.db.base import Base
from app.models.enums import MediaType
from app.simple.regions import NextFindRegion, nextfind_regions, region_tags


def new_id() -> str:
    return str(uuid4())


class MediaState(StrEnum):
    MISSING = "MISSING"
    IDENTIFYING = "IDENTIFYING"
    READY = "READY"
    SEARCHING = "SEARCHING"
    CANDIDATES = "CANDIDATES"
    DOWNLOADING = "DOWNLOADING"
    COMPLETE = "COMPLETE"
    NEEDS_ATTENTION = "NEEDS_ATTENTION"


class EpisodeState(StrEnum):
    MISSING = "MISSING"
    AVAILABLE = "AVAILABLE"
    DOWNLOADING = "DOWNLOADING"


class SearchState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class DownloadState(StrEnum):
    SUBMITTING = "SUBMITTING"
    QUEUED = "QUEUED"
    DOWNLOADING = "DOWNLOADING"
    PAUSED = "PAUSED"
    SEEDING = "SEEDING"
    COMPLETED = "COMPLETED"
    ERROR = "ERROR"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


class DownloadCleanupState(StrEnum):
    """Where a finished download sits in the space-reclaim flow."""

    NONE = "NONE"
    MARKED = "MARKED"
    DELETED = "DELETED"
    # Gone from the downloader without us deleting it.  Kept apart from DELETED
    # so the audit trail never claims a reclaim that did not happen, and so the
    # daily delete budget is not spent on torrents somebody else removed.
    VANISHED = "VANISHED"
    HELD = "HELD"


class CleanupHoldReason(StrEnum):
    """Why a download is HELD, which decides whether it may ever be released
    without the operator doing it by hand."""

    # Already there when space reclaim was introduced.  Nobody chose to keep
    # these; they were held so the feature could not surprise anyone.
    BACKLOG = "BACKLOG"
    # The operator said "keep this one", in the app or by pulling the cleanup
    # tag off in qBittorrent.  Never released automatically.
    MANUAL = "MANUAL"
    TAG_REMOVED = "TAG_REMOVED"


class AutomationJobState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    RETRY_WAIT = "RETRY_WAIT"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


class AutomationRunState(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"


def enum_column(enum_type: type[StrEnum], length: int) -> Enum:
    return Enum(
        enum_type,
        native_enum=False,
        length=length,
        values_callable=lambda members: [member.value for member in members],
    )


class LibraryMediaItem(Base):
    __tablename__ = "library_media"
    __table_args__ = (
        Index("uq_library_media_source_item", "source", "source_item_id", unique=True),
        Index(
            "uq_library_media_tmdb_type",
            "tmdb_id",
            "media_type",
            unique=True,
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source: Mapped[str] = mapped_column(String(50), nullable=False, default="nextfind")
    source_item_id: Mapped[str] = mapped_column(String(180), nullable=False)
    media_type: Mapped[MediaType] = mapped_column(enum_column(MediaType, 10), nullable=False)
    tmdb_id: Mapped[int | None] = mapped_column(Integer)
    imdb_id: Mapped[str | None] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    original_title: Mapped[str | None] = mapped_column(String(500))
    search_titles: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    country_codes: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    original_language: Mapped[str | None] = mapped_column(String(16))
    year: Mapped[int | None] = mapped_column(Integer)
    # TMDB genre ids and airing status.  Needed to tell a weekly variety show
    # (never ends, one episode at a time) from a drama series, because the
    # "complete season pack only" and "release year must match" rules are
    # wrong for the former.
    genre_ids: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    tmdb_status: Mapped[str | None] = mapped_column(String(40))
    # Overrides the policy's global minimum score for this one item.  The
    # global threshold has to serve everything at once, so a show you care
    # about and a filler one get judged by the same bar; this lets one item
    # be looser or stricter without moving everyone else.
    minimum_score_override: Mapped[float | None] = mapped_column(Float)
    poster_path: Mapped[str | None] = mapped_column(Text)
    state: Mapped[MediaState] = mapped_column(
        enum_column(MediaState, 24), default=MediaState.MISSING, nullable=False, index=True
    )
    attention_reason: Mapped[str | None] = mapped_column(Text)
    # When NextFind stopped reporting this title as missing, which is the only
    # authoritative "it is in the media library now" signal we have.  The state
    # column is not one: it turns COMPLETE as soon as the download finishes.
    library_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    last_searched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    search_miss_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_search_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), index=True
    )
    discovered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )

    # The NextFind regions as "|欧美|日本|", so the list filter runs in SQL
    # instead of loading the library to derive them.  Always recomputed from
    # country_codes and original_language by the listener below.
    region_tags: Mapped[str] = mapped_column(
        String(64), default="", server_default="", nullable=False
    )

    @property
    def regions(self) -> list[NextFindRegion]:
        return list(nextfind_regions(self.country_codes, self.original_language))


@event.listens_for(LibraryMediaItem, "before_insert")
@event.listens_for(LibraryMediaItem, "before_update")
def _derive_region_tags(_mapper: object, _connection: object, target: LibraryMediaItem) -> None:
    target.region_tags = region_tags(target.country_codes, target.original_language)


class Episode(Base):
    __tablename__ = "episodes"
    __table_args__ = (
        Index(
            "uq_media_episode_number",
            "media_id",
            "season_number",
            "episode_number",
            unique=True,
        ),
        CheckConstraint("season_number >= 0", name="ck_media_episode_season_nonnegative"),
        CheckConstraint("episode_number > 0", name="ck_media_episode_number_positive"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    media_id: Mapped[str] = mapped_column(
        ForeignKey("library_media.id", ondelete="CASCADE"), nullable=False, index=True
    )
    season_number: Mapped[int] = mapped_column(Integer, nullable=False)
    episode_number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str | None] = mapped_column(String(500))
    air_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[EpisodeState] = mapped_column(
        enum_column(EpisodeState, 20), default=EpisodeState.MISSING, nullable=False, index=True
    )


class MediaSeason(Base):
    """One season of a series, and whether it has finished airing.

    Kept separate from ``Episode`` because episode rows only exist for episodes
    the library has seen; a season's total and its airing status come from the
    metadata provider and must survive even when no episode row exists yet.
    """

    __tablename__ = "media_seasons"
    __table_args__ = (
        Index("uq_media_season_number", "media_id", "season_number", unique=True),
        CheckConstraint("season_number >= 0", name="ck_media_season_nonnegative"),
        CheckConstraint("episode_count >= 0", name="ck_media_season_episode_count"),
        CheckConstraint("aired_episode_count >= 0", name="ck_media_season_aired_count"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    media_id: Mapped[str] = mapped_column(
        ForeignKey("library_media.id", ondelete="CASCADE"), nullable=False, index=True
    )
    season_number: Mapped[int] = mapped_column(Integer, nullable=False)
    episode_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    aired_episode_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_air_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_complete: Mapped[bool] = mapped_column(default=False, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class ReleaseSearch(Base):
    __tablename__ = "searches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    media_id: Mapped[str] = mapped_column(
        ForeignKey("library_media.id", ondelete="CASCADE"), nullable=False, index=True
    )
    site_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    state: Mapped[SearchState] = mapped_column(
        enum_column(SearchState, 16), default=SearchState.PENDING, nullable=False, index=True
    )
    error_message: Mapped[str | None] = mapped_column(Text)
    cache_key: Mapped[str | None] = mapped_column(String(64), index=True)
    cache_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @staticmethod
    def make_cache_key(media_id: str, site_ids: list[str]) -> str:
        """Identify "the same search" -- one media item against one set of sites.

        Sorted so that ``["a", "b"]`` and ``["b", "a"]`` share a cache entry;
        the site list is already de-duplicated and lower-cased by the request
        schema before it reaches here.
        """

        content = f"{media_id}:{':'.join(sorted(site_ids))}"
        return hashlib.sha256(content.encode()).hexdigest()


class ReleaseCandidate(Base):
    __tablename__ = "release_candidates"
    __table_args__ = (
        Index(
            "uq_release_candidate_site_torrent",
            "search_id",
            "site_id",
            "torrent_id",
            unique=True,
        ),
        CheckConstraint("score >= 0 AND score <= 1", name="ck_release_candidate_score_range"),
        CheckConstraint(
            "size_bytes IS NULL OR size_bytes > 0",
            name="ck_release_candidate_size_positive",
        ),
        CheckConstraint(
            "seeders IS NULL OR seeders >= 0",
            name="ck_release_candidate_seeders_nonnegative",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    search_id: Mapped[str] = mapped_column(
        ForeignKey("searches.id", ondelete="CASCADE"), nullable=False, index=True
    )
    site_id: Mapped[str] = mapped_column(String(50), nullable=False)
    torrent_id: Mapped[str] = mapped_column(String(180), nullable=False)
    title: Mapped[str] = mapped_column(String(1000), nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    seeders: Mapped[int | None] = mapped_column(Integer)
    resolution: Mapped[str | None] = mapped_column(String(40))
    source: Mapped[str | None] = mapped_column(String(80))
    codec: Mapped[str | None] = mapped_column(String(80))
    download_factor: Mapped[float | None] = mapped_column(Float)
    collection_type: Mapped[str | None] = mapped_column(String(32))
    file_count: Mapped[int | None] = mapped_column(Integer)
    season_coverage: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    episode_coverage: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    info_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class Download(Base):
    __tablename__ = "downloads"
    __table_args__ = (
        Index(
            "uq_download_candidate",
            "candidate_id",
            unique=True,
            sqlite_where=text("cleanup_state NOT IN ('DELETED', 'VANISHED')"),
            postgresql_where=text("cleanup_state NOT IN ('DELETED', 'VANISHED')"),
        ),
        Index(
            "uq_download_info_hash",
            "info_hash",
            unique=True,
            sqlite_where=text("cleanup_state NOT IN ('DELETED', 'VANISHED')"),
            postgresql_where=text("cleanup_state NOT IN ('DELETED', 'VANISHED')"),
        ),
        CheckConstraint("progress >= 0 AND progress <= 1", name="ck_download_progress_range"),
        CheckConstraint("download_speed >= 0", name="ck_download_speed_nonnegative"),
        CheckConstraint("upload_speed >= 0", name="ck_upload_speed_nonnegative"),
        CheckConstraint("ratio >= 0", name="ck_download_ratio_nonnegative"),
        CheckConstraint(
            "content_size_bytes IS NULL OR content_size_bytes > 0",
            name="ck_download_content_size_positive",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    media_id: Mapped[str] = mapped_column(
        ForeignKey("library_media.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    candidate_id: Mapped[str] = mapped_column(
        ForeignKey("release_candidates.id", ondelete="RESTRICT"), nullable=False
    )
    info_hash: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(1000), nullable=False)
    content_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    state: Mapped[DownloadState] = mapped_column(
        enum_column(DownloadState, 24), default=DownloadState.SUBMITTING, nullable=False, index=True
    )
    progress: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    download_speed: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    upload_speed: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    ratio: Mapped[float] = mapped_column(Float, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    # Mirrored from qBittorrent on every status sync so the cleanup query can
    # run entirely in SQL, and so the numbers survive the torrent's removal.
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    seeding_seconds: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    cleanup_state: Mapped[DownloadCleanupState] = mapped_column(
        enum_column(DownloadCleanupState, 16),
        default=DownloadCleanupState.NONE,
        nullable=False,
        index=True,
    )
    # Set while cleanup_state is HELD; see CleanupHoldReason.
    cleanup_hold_reason: Mapped[str | None] = mapped_column(String(16))
    cleanup_marked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleanup_deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class AutomationPolicy(Base):
    __tablename__ = "automation_policy"
    __table_args__ = (
        CheckConstraint("minimum_score >= 0 AND minimum_score <= 1", name="ck_automation_score"),
        CheckConstraint("minimum_seeders >= 0", name="ck_automation_seeders"),
        CheckConstraint(
            "max_size_bytes IS NULL OR max_size_bytes > 0", name="ck_automation_max_size"
        ),
        CheckConstraint("interval_minutes >= 5", name="ck_automation_interval"),
        CheckConstraint("retry_delay_minutes >= 1", name="ck_automation_retry_delay"),
        CheckConstraint("max_attempts >= 1", name="ck_automation_attempts"),
        CheckConstraint("daily_download_limit >= 1", name="ck_automation_daily_limit"),
        CheckConstraint("cleanup_after_days >= 1", name="ck_automation_cleanup_after_days"),
        CheckConstraint(
            "cleanup_min_seeding_days >= 1", name="ck_automation_cleanup_min_seeding_days"
        ),
        CheckConstraint("cleanup_grace_days >= 0", name="ck_automation_cleanup_grace_days"),
        CheckConstraint("cleanup_daily_limit >= 1", name="ck_automation_cleanup_daily_limit"),
        CheckConstraint(
            "cooldown_tier_1_hours >= 1 AND cooldown_tier_2_hours >= 1 "
            "AND cooldown_tier_3_hours >= 1",
            name="ck_automation_cooldown_tiers",
        ),
        CheckConstraint(
            "daily_download_bytes IS NULL OR daily_download_bytes > 0",
            name="ck_automation_daily_bytes",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default="default")
    enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    dry_run: Mapped[bool] = mapped_column(default=True, nullable=False)
    auto_identify: Mapped[bool] = mapped_column(default=True, nullable=False)
    scope_mode: Mapped[str] = mapped_column(String(16), default="filters", nullable=False)
    regions: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    # Empty means every release year.  This is a policy scope filter rather
    # than a media identity constraint, so existing policies remain open.
    years: Mapped[list[int]] = mapped_column(JSON, default=list, nullable=False)
    selected_media_ids: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    site_ids: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["avistaz"], nullable=False)
    media_types: Mapped[list[str]] = mapped_column(
        JSON, default=lambda: [MediaType.MOVIE.value, MediaType.TV.value], nullable=False
    )
    minimum_score: Mapped[float] = mapped_column(Float, default=0.7, nullable=False)
    era_scores: Mapped[list[float]] = mapped_column(JSON, default=list, nullable=False)
    scarcity_discount: Mapped[float] = mapped_column(default=0.0, nullable=False)
    verify_episode_ranges: Mapped[bool] = mapped_column(default=False, nullable=False)
    minimum_seeders: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    max_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    allow_warnings: Mapped[bool] = mapped_column(default=False, nullable=False)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    retry_delay_minutes: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    daily_download_limit: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    daily_download_bytes: Mapped[int | None] = mapped_column(BigInteger)
    # Empty-search backoff, in hours.  Hard-coded as 1/3/7 days until sites
    # with stricter (or laxer) rules made a per-deployment answer necessary.
    cooldown_tier_1_hours: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    cooldown_tier_2_hours: Mapped[int] = mapped_column(Integer, default=72, nullable=False)
    cooldown_tier_3_hours: Mapped[int] = mapped_column(Integer, default=168, nullable=False)
    # How many of the newest episodes of a variety show to chase.  Zero
    # keeps the old behaviour: single episodes are never accepted.
    variety_recent_episodes: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    # Whether variety shows take part in automation at all.  Off by default:
    # they publish per episode, renumber seasons differently from TMDB, and
    # their newest episodes are often unseeded, so they burn search quota for
    # little return until an operator decides to take them on.
    automate_variety: Mapped[bool] = mapped_column(default=False, nullable=False)
    # Release-quality weights.  Relative, normalised at scoring time, so
    # they read as "how much does this matter to me" rather than as a
    # budget that has to add up.
    weight_resolution: Mapped[int] = mapped_column(Integer, default=44, nullable=False)
    weight_size: Mapped[int] = mapped_column(Integer, default=24, nullable=False)
    weight_source: Mapped[int] = mapped_column(Integer, default=12, nullable=False)
    weight_seeders: Mapped[int] = mapped_column(Integer, default=13, nullable=False)
    weight_promotion: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    seeder_floor: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    # Space reclaim.  Deleting downloaded files is irreversible, so every switch
    # here is off or conservative by default and ENABLE_QB_DELETE gates it too.
    cleanup_enabled: Mapped[bool] = mapped_column(default=False, nullable=False)
    cleanup_dry_run: Mapped[bool] = mapped_column(default=True, nullable=False)
    cleanup_after_days: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    cleanup_min_seeding_days: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    cleanup_grace_days: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    cleanup_require_library_confirmed: Mapped[bool] = mapped_column(default=True, nullable=False)
    cleanup_daily_limit: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    # Let the downloads that predate space reclaim into it on their own once
    # they meet every condition, instead of waiting to be released one by one.
    cleanup_release_backlog: Mapped[bool] = mapped_column(default=False, nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )


class AutomationRun(Base):
    __tablename__ = "automation_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    trigger: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    state: Mapped[AutomationRunState] = mapped_column(
        enum_column(AutomationRunState, 16),
        default=AutomationRunState.PENDING,
        nullable=False,
        index=True,
    )
    created_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    succeeded_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    deferred_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Pre-filtered items do not create jobs or consume the search batch limit.
    skipped_existing_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    awaiting_library_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AutomationJob(Base):
    __tablename__ = "automation_jobs"
    __table_args__ = (
        Index("uq_automation_job_run_media", "run_id", "media_id", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    media_id: Mapped[str] = mapped_column(
        ForeignKey("library_media.id", ondelete="CASCADE"), nullable=False, index=True
    )
    state: Mapped[AutomationJobState] = mapped_column(
        enum_column(AutomationJobState, 16),
        default=AutomationJobState.PENDING,
        nullable=False,
        index=True,
    )
    search_id: Mapped[str | None] = mapped_column(
        ForeignKey("searches.id", ondelete="SET NULL"), index=True
    )
    selected_candidate_id: Mapped[str | None] = mapped_column(
        ForeignKey("release_candidates.id", ondelete="SET NULL")
    )
    download_id: Mapped[str | None] = mapped_column(
        ForeignKey("downloads.id", ondelete="SET NULL"), index=True
    )
    retry_of_job_id: Mapped[str | None] = mapped_column(
        ForeignKey("automation_jobs.id", ondelete="SET NULL"), index=True
    )
    trigger: Mapped[str] = mapped_column(String(20), default="manual", nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    decision: Mapped[dict[str, object]] = mapped_column(JSON, default=dict, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), index=True)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)


class ActivityLog(Base):
    __tablename__ = "activity_log"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    media_id: Mapped[str | None] = mapped_column(
        ForeignKey("library_media.id", ondelete="CASCADE"), index=True
    )
    event: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, object]] = mapped_column(JSON, default=dict, nullable=False)
    # Who did it and whether a person or the system decided to.  Stamped from
    # app.core.audit when the row is created; rows written before these
    # columns existed have none.
    actor: Mapped[str | None] = mapped_column(String(120))
    trigger: Mapped[str | None] = mapped_column(String(16), index=True)
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False, index=True
    )


@event.listens_for(ActivityLog, "init")
def _stamp_activity(
    _target: ActivityLog, _args: tuple[object, ...], kwargs: dict[str, object]
) -> None:
    context = audit.current()
    kwargs.setdefault("actor", context.actor)
    kwargs.setdefault("trigger", context.trigger)
    if context.reason is not None:
        kwargs.setdefault("reason", context.reason)
    if context.details:
        own = kwargs.get("details")
        kwargs["details"] = {**context.details, **(own if isinstance(own, dict) else {})}
