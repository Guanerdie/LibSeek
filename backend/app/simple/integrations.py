from __future__ import annotations

import asyncio
import inspect
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Literal
from urllib.parse import quote, urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import MediaSourceAdapter, MetadataProvider, PtSiteAdapter
from app.adapters.downloaders.qbittorrent import QbittorrentAdapter
from app.adapters.media_sources import NextFindAdapter
from app.adapters.metadata import TmdbProvider
from app.adapters.pt_sites import AvistaZAdapter
from app.core.config import Settings, get_settings
from app.core.http import shared_rate_limiter
from app.core.security import validate_external_url
from app.core.time import utc_now
from app.errors import AppError
from app.schemas.adapters import (
    DiscoveryWarning,
    MediaItemData,
    MetadataRecord,
    SeasonRecord,
    TorrentCandidate,
    TorrentSearchRequest,
)
from app.schemas.qbittorrent import QbTorrent
from app.services.matching import MatchPreferences, score_torrent_candidate
from app.services.quality import QualityWeights
from app.services.torrent_validation import validate_torrent
from app.services.variety import is_ongoing, is_variety
from app.simple.automation_state import refresh_automation_run_summary
from app.simple.models import (
    ActivityLog,
    AutomationJob,
    AutomationJobState,
    AutomationPolicy,
    AutomationRunState,
    Download,
    DownloadCleanupState,
    DownloadState,
    Episode,
    EpisodeState,
    LibraryMediaItem,
    MediaSeason,
    MediaState,
    ReleaseCandidate,
    ReleaseSearch,
    SearchState,
)
from app.simple.service import complete_search, queue_download

_logger = logging.getLogger(__name__)
_EPISODE_CODE = re.compile(r"^S(\d{2})E(\d{2,5})$")
# qBittorrent does not list a torrent the instant it is accepted, so a download
# is only declared missing once it has had time to show up.
_QB_MISSING_GRACE = timedelta(minutes=15)
#: A single sync may confirm at most this share of the still-unconfirmed titles
#: (and never fewer than the floor) as having entered the library.  More than
#: that is taken as a truncated listing rather than a very busy day.
_MAX_CONFIRM_FRACTION = 0.05
_MIN_CONFIRM_BATCH = 50
#: How each NextFind warning reads on the activity page, by count.
_LISTING_WARNING_TEXT: dict[str, str] = {
    "UNRECOGNISED_CONTROL_LINE": "{count} 行无法识别的控制行",
    "ITEM_VALIDATION_ERROR": "{count} 条字段不完整的数据项",
    "NDJSON_BAD_LINE": "{count} 行损坏的数据",
    "NDJSON_LINE_TOO_LARGE": "{count} 行超出大小限制的数据",
    "PAGINATION_METADATA_INVALID": "{count} 处无效的分页信息",
    "PAGINATION_METADATA_CONFLICT": "{count} 处不一致的分页信息",
    "PAGINATION_LOOP_ISOLATED": "{count} 次重复分页",
    "CURSOR_LOOP_ISOLATED": "{count} 次重复游标",
    "PAGINATION_LIMIT_REACHED": "{count} 次页数达到安全上限",
}
#: Distinct unrecognised key sets worth naming; more would only repeat.
_MAX_REPORTED_KEY_SETS = 3
_download_submission_lock = asyncio.Lock()
_nextfind_sync_lock = asyncio.Lock()


def build_nextfind(settings: Settings | None = None) -> NextFindAdapter:
    settings = settings or get_settings()
    base_url = validate_external_url(settings.nextfind_base_url, settings.nextfind_allowed_hosts)
    hostname = urlparse(base_url).hostname
    credentials = settings.nextfind_credentials()
    if hostname is None or credentials is None:
        raise AppError("NEXTFIND_NOT_CONFIGURED", "NextFind 尚未完成配置", status_code=409)
    username, password = credentials
    return NextFindAdapter(
        base_url=base_url,
        allowed_hosts=(hostname.casefold(),),
        username=username,
        password=password,
        max_response_bytes=settings.external_max_response_bytes,
        max_line_bytes=settings.external_max_ndjson_line_bytes,
        connect_timeout=settings.external_connect_timeout_seconds,
        read_timeout=settings.external_read_timeout_seconds,
        proxy=settings.outbound_proxy(),
    )


def build_tmdb(settings: Settings | None = None) -> TmdbProvider:
    settings = settings or get_settings()
    token = settings.tmdb_token_value()
    if token is None:
        raise AppError("TMDB_NOT_CONFIGURED", "TMDB 尚未完成配置", status_code=409)
    return TmdbProvider(
        access_token=token,
        base_url=settings.tmdb_base_url,
        allowed_hosts=("api.themoviedb.org",),
        connect_timeout=settings.external_connect_timeout_seconds,
        read_timeout=settings.external_read_timeout_seconds,
        max_response_bytes=settings.external_max_response_bytes,
        min_interval_seconds=settings.tmdb_min_interval_seconds,
        cache_ttl_seconds=settings.tmdb_cache_ttl_seconds,
        cache_max_entries=settings.tmdb_cache_max_entries,
        allow_future_episodes=settings.tmdb_allow_future_episodes,
        proxy=settings.outbound_proxy(),
        limiter=shared_rate_limiter("tmdb", settings.tmdb_min_interval_seconds),
    )


def settled_media_state(media: LibraryMediaItem) -> MediaState:
    """Where a media item lands once its download finishes.

    A film or a finished series is COMPLETE and needs nothing more.  A variety
    show that is still on air is never finished: parking it at COMPLETE would
    take it out of automation for good, so it goes back to READY and keeps
    chasing next week's episode.
    """

    if is_variety(media.genre_ids) and is_ongoing(media.tmdb_status):
        return MediaState.READY
    return MediaState.COMPLETE


def build_pt_site(
    site_id: str,
    settings: Settings | None = None,
    *,
    allow_torrent_fetch: bool = False,
) -> PtSiteAdapter:
    settings = settings or get_settings()
    if site_id != "avistaz" or settings.pt_site_architecture != "avistaz":
        raise AppError("PT_SITE_UNSUPPORTED", "当前只支持已配置的 AvistaZ 站点", status_code=409)
    credentials = settings.avistaz_credentials()
    if credentials is None:
        raise AppError("PT_SITE_NOT_CONFIGURED", "AvistaZ 尚未完成配置", status_code=409)
    base_url = validate_external_url(settings.avistaz_base_url, settings.avistaz_allowed_hosts)
    hostname = urlparse(base_url).hostname
    if hostname is None:
        raise AppError("PT_SITE_URL_INVALID", "AvistaZ 地址无效", status_code=409)
    username, password, pid = credentials
    return AvistaZAdapter(
        username=username,
        password=password,
        pid=pid,
        base_url=base_url,
        allowed_hosts=(hostname.casefold(),),
        connect_timeout=settings.external_connect_timeout_seconds,
        read_timeout=settings.external_read_timeout_seconds,
        max_response_bytes=settings.external_max_response_bytes,
        min_interval_seconds=settings.avistaz_min_interval_seconds,
        enable_torrent_fetch=allow_torrent_fetch,
        proxy=settings.outbound_proxy(),
        limiter=shared_rate_limiter(
            f"pt:{site_id}", settings.avistaz_min_interval_seconds
        ),
    )


def candidate_details_url(
    site_id: str,
    torrent_id: str,
    settings: Settings | None = None,
) -> str | None:
    settings = settings or get_settings()
    if site_id != "avistaz":
        return None
    base_url = validate_external_url(
        settings.avistaz_base_url,
        settings.avistaz_allowed_hosts,
    )
    return f"{base_url.rstrip('/')}/torrents/{quote(torrent_id, safe='')}"


def build_qb(settings: Settings | None = None) -> QbittorrentAdapter:
    settings = settings or get_settings()
    if not settings.enable_qb_write:
        raise AppError("QB_WRITE_DISABLED", "qBittorrent 下载提交尚未启用", status_code=409)
    credentials = settings.qb_credentials()
    if credentials is None or not settings.qb_allowed_hosts:
        raise AppError("QB_NOT_CONFIGURED", "qBittorrent 尚未完成配置", status_code=409)
    base_url, username, password = credentials
    return QbittorrentAdapter(
        base_url=base_url,
        username=username,
        password=password,
        allowed_hosts=settings.qb_allowed_hosts,
        enable_write=True,
        enable_delete=settings.enable_qb_delete,
        allow_insecure_http=settings.qb_allow_insecure_http,
        connect_timeout=settings.external_connect_timeout_seconds,
        read_timeout=settings.external_read_timeout_seconds,
        max_response_bytes=settings.external_max_response_bytes,
    )


def build_qb_readonly(settings: Settings | None = None) -> QbittorrentAdapter:
    settings = settings or get_settings()
    credentials = settings.qb_credentials()
    if credentials is None or not settings.qb_allowed_hosts:
        raise AppError("QB_NOT_CONFIGURED", "qBittorrent 尚未完成配置", status_code=409)
    base_url, username, password = credentials
    return QbittorrentAdapter(
        base_url=base_url,
        username=username,
        password=password,
        allowed_hosts=settings.qb_allowed_hosts,
        enable_write=False,
        allow_insecure_http=settings.qb_allow_insecure_http,
        connect_timeout=settings.external_connect_timeout_seconds,
        read_timeout=settings.external_read_timeout_seconds,
        max_response_bytes=settings.external_max_response_bytes,
    )


async def close_adapter(adapter: object) -> None:
    close = getattr(adapter, "aclose", None)
    if close is None:
        return
    result = close()
    if inspect.isawaitable(result):
        await result


@dataclass
class LibrarySyncStatus:
    """The most recent NextFind sync, whether a click or the scheduler started it."""

    state: Literal["IDLE", "RUNNING", "SUCCEEDED", "FAILED"] = "IDLE"
    created: int = 0
    updated: int = 0
    # How many times NextFind said its listing was cut short.  Anything above
    # zero means "absent from the list" proves nothing.
    warnings: int = 0
    # Why the listing was not trusted, in the words the activity page uses, so
    # a cleanup that stops on it can say more than "incomplete".
    listing_problem: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


# One process holds the app, so the sync's progress lives in memory; a restart
# forgets it along with the sync it would describe.
_library_sync = LibrarySyncStatus()


def library_sync_status() -> LibrarySyncStatus:
    return replace(_library_sync)


def library_sync_running() -> bool:
    return _nextfind_sync_lock.locked() or _library_sync.state == "RUNNING"


def mark_library_sync_started() -> None:
    _library_sync.state = "RUNNING"
    _library_sync.created = 0
    _library_sync.updated = 0
    _library_sync.warnings = 0
    _library_sync.listing_problem = None
    _library_sync.error_message = None
    _library_sync.started_at = utc_now()
    _library_sync.finished_at = None


def mark_library_sync_finished(
    *,
    created: int = 0,
    updated: int = 0,
    warnings: int = 0,
    listing_problem: str | None = None,
    error_message: str | None = None,
) -> None:
    _library_sync.state = "FAILED" if error_message is not None else "SUCCEEDED"
    _library_sync.created = created
    _library_sync.updated = updated
    _library_sync.warnings = warnings
    _library_sync.listing_problem = listing_problem
    _library_sync.error_message = error_message
    _library_sync.finished_at = utc_now()


def library_listing_is_fresh(max_age: timedelta) -> bool:
    """Whether a complete NextFind listing was read recently enough to rely on.

    A listing that came back with warnings is short by an unknown amount, so
    it never counts, however recent.
    """

    finished_at = _library_sync.finished_at
    return (
        _library_sync.state == "SUCCEEDED"
        and _library_sync.warnings == 0
        and finished_at is not None
        and utc_now() - finished_at <= max_age
    )


def settle_library_sync(error_message: str) -> None:
    """Fail a queued sync that never got to report, so it cannot stay RUNNING."""

    if _library_sync.state == "RUNNING" and not _nextfind_sync_lock.locked():
        mark_library_sync_finished(error_message=error_message)


async def sync_nextfind(session: AsyncSession, adapter: MediaSourceAdapter) -> tuple[int, int]:
    if _nextfind_sync_lock.locked():
        raise AppError(
            "NEXTFIND_SYNC_IN_PROGRESS",
            "缺失影视资源同步正在进行，请稍后再试",
            status_code=409,
            retryable=True,
        )
    async with _nextfind_sync_lock:
        mark_library_sync_started()
        try:
            created, updated, warnings, listing_problem = await _sync_nextfind_locked(
                session, adapter
            )
        except BaseException as exc:
            mark_library_sync_finished(
                error_message=exc.message if isinstance(exc, AppError) else "缺失影视同步失败"
            )
            raise
        mark_library_sync_finished(
            created=created,
            updated=updated,
            warnings=warnings,
            listing_problem=listing_problem,
        )
        return created, updated


def describe_listing_warnings(warnings: Sequence[DiscoveryWarning]) -> str:
    """What NextFind's warnings were, commonest first, for the activity page.

    Counts per kind, and for lines nobody recognised the key names they held.
    """

    parts: list[str] = []
    for code, count in Counter(warning.error_code for warning in warnings).most_common():
        template = _LISTING_WARNING_TEXT.get(code)
        text = template.format(count=count) if template else f"{count} 条 {code} 警告"
        if code == "UNRECOGNISED_CONTROL_LINE":
            key_sets = _unrecognised_key_sets(warnings)
            if key_sets:
                text += "（键：" + "；".join(", ".join(keys) for keys in key_sets) + "）"
        parts.append(text)
    return "、".join(parts)


def _unrecognised_key_sets(warnings: Sequence[DiscoveryWarning]) -> list[list[str]]:
    distinct = dict.fromkeys(
        tuple(warning.keys)
        for warning in warnings
        if warning.error_code == "UNRECOGNISED_CONTROL_LINE" and warning.keys is not None
    )
    return [list(keys) for keys in distinct][:_MAX_REPORTED_KEY_SETS]


async def _sync_nextfind_locked(
    session: AsyncSession, adapter: MediaSourceAdapter
) -> tuple[int, int, int, str | None]:
    settings = get_settings()
    await adapter.authenticate()
    result = await adapter.list_missing_media()
    stored_items = list(
        await session.scalars(
            select(LibraryMediaItem).where(LibraryMediaItem.source == "nextfind")
        )
    )
    stored_by_source_id = {
        (item.source, item.source_item_id): item for item in stored_items
    }
    stored_episodes = list(
        await session.scalars(
            select(Episode)
            .join(LibraryMediaItem, Episode.media_id == LibraryMediaItem.id)
            .where(LibraryMediaItem.source == "nextfind")
        )
    )
    episodes_by_media: dict[str, list[Episode]] = {}
    for episode in stored_episodes:
        episodes_by_media.setdefault(episode.media_id, []).append(episode)

    seen: set[str] = set()
    # Keyed by object so that a title listed twice is reconciled once, with
    # the entry that was applied last.
    discovered: dict[int, tuple[LibraryMediaItem, list[str]]] = {}
    listed: set[tuple[str, str]] = set()
    created = 0
    updated = 0
    id_collisions = 0
    for source_item in result.items:
        seen.add(source_item.source_item_id)
        key = (source_item.source, source_item.source_item_id)
        if key in listed:
            # NextFind's id is the TMDB id, and TMDB numbers films and series
            # separately, so a film and a series can arrive under one id.
            # They share a row here; when both were new this used to insert
            # the row twice and fail the whole sync on the unique constraint.
            id_collisions += 1
        listed.add(key)
        existing = stored_by_source_id.get(key)
        if existing is None:
            existing = LibraryMediaItem(
                source=source_item.source,
                source_item_id=source_item.source_item_id,
                media_type=source_item.media_type,
                title=source_item.title,
                discovered_at=source_item.discovered_at,
            )
            session.add(existing)
            stored_by_source_id[key] = existing
            created += 1
        else:
            updated += 1
        _apply_discovery_item(existing, source_item)
        discovered[id(existing)] = (existing, source_item.missing_episodes or [])

    # Assign IDs for all newly discovered media in one database round trip, then
    # reconcile episodes from the preloaded collection without per-item SELECTs.
    await session.flush()
    for media, missing_episodes in discovered.values():
        _replace_missing_episodes_from_collection(
            session,
            media.id,
            missing_episodes,
            episodes_by_media.get(media.id, []),
        )

    confirmed_at = utc_now()
    # NextFind returns what it managed to read: a pagination loop, a cursor
    # loop or a page-limit stop all come back as a short list plus a warning.
    # Treating "absent from that list" as "already in the library" would arm an
    # irreversible delete for every title the sync failed to read, so a warned
    # response never writes a confirmation and never marks a title complete.
    trustworthy_listing = not result.warnings
    # NextFind has also been seen to answer "success, zero series missing" for
    # minutes at a time while tens of thousands were missing a moment earlier.
    # Nothing in such a reply says it is wrong, so the reply is judged by what
    # believing it would do: titles do not enter a library by the thousand
    # between two syncs.
    unconfirmed = [item for item in stored_items if item.library_confirmed_at is None]
    would_confirm = sum(1 for item in unconfirmed if item.source_item_id not in seen)
    confirm_limit = settings.library_confirm_max_batch or max(
        _MIN_CONFIRM_BATCH, int(len(unconfirmed) * _MAX_CONFIRM_FRACTION)
    )
    listing_shrank = would_confirm > confirm_limit
    if listing_shrank:
        trustworthy_listing = False
    # A confirmation matters to the operator only where a download hangs on
    # it; logging one row per title would write tens of thousands on the first
    # sync after an upgrade.
    media_with_downloads = set(
        await session.scalars(
            select(Download.media_id).where(
                Download.cleanup_state.not_in(
                    (DownloadCleanupState.DELETED, DownloadCleanupState.VANISHED)
                )
            )
        )
    )
    newly_confirmed = 0
    revoked = 0
    for stored_item in stored_items:
        still_missing = stored_item.source_item_id in seen
        # Dropping out of the missing list is the one trustworthy "this file is
        # in the media library now" signal.  It is recorded even while the item
        # is still seeding -- the state transition below deliberately skips
        # DOWNLOADING, but the timestamp must not, or a title imported during
        # its own download would never become eligible for cleanup.
        if still_missing:
            if stored_item.library_confirmed_at is not None:
                revoked += 1
                if stored_item.id in media_with_downloads:
                    session.add(
                        ActivityLog(
                            media_id=stored_item.id,
                            event="LIBRARY_CONFIRMATION_REVOKED",
                            message=f"{stored_item.title} 重新被 NextFind 报为缺失，入库确认已撤销",
                        )
                    )
            stored_item.library_confirmed_at = None
        elif trustworthy_listing and stored_item.library_confirmed_at is None:
            stored_item.library_confirmed_at = confirmed_at
            newly_confirmed += 1
            if stored_item.id in media_with_downloads:
                session.add(
                    ActivityLog(
                        media_id=stored_item.id,
                        event="LIBRARY_CONFIRMED",
                        message=f"{stored_item.title} 已不在 NextFind 缺失列表中，确认入库",
                    )
                )
        if (
            not still_missing
            # A short listing says nothing about the titles it left out; marking
            # them complete hid every missing series from the library page.
            and trustworthy_listing
            and stored_item.state != MediaState.DOWNLOADING
        ):
            stored_item.state = MediaState.COMPLETE
            stored_item.attention_reason = None

    warning_count = len(result.warnings) + (1 if listing_shrank else 0)
    details: dict[str, object] = {
        "created": created,
        "updated": updated,
        "warnings": warning_count,
        "newly_confirmed": newly_confirmed,
        "confirmation_revoked": revoked,
        "id_collisions": id_collisions,
    }
    # The total alone said "79 warnings" for a week without saying of what.
    warning_codes = dict(Counter(warning.error_code for warning in result.warnings))
    if listing_shrank:
        warning_codes["LISTING_SHRANK"] = 1
    if warning_codes:
        details["warning_codes"] = warning_codes
    key_sets = _unrecognised_key_sets(result.warnings)
    if key_sets:
        details["unrecognised_control_keys"] = key_sets
    problems: list[str] = []
    if result.warnings:
        problems.append(f"NextFind 列表含 {describe_listing_warnings(result.warnings)}")
    if listing_shrank:
        details["rejected_confirmations"] = would_confirm
        details["confirmation_limit"] = confirm_limit
        problems.append(
            f"NextFind 列表异常：{would_confirm} 部影视同时不再缺失，超过上限 {confirm_limit}"
        )
    listing_problem = "；".join(problems) or None
    session.add(
        ActivityLog(
            event="NEXTFIND_SYNCED",
            message=(
                f"{listing_problem}，本次不更新入库状态"
                if listing_problem is not None
                else f"NextFind 同步完成：新增 {created}，更新 {updated}"
            ),
            details=details,
        )
    )
    await session.commit()
    return created, updated, warning_count, listing_problem


def _apply_discovery_item(target: LibraryMediaItem, item: MediaItemData) -> None:
    identity_changed = target.tmdb_id != item.tmdb_id
    active_state = target.state in {
        MediaState.SEARCHING,
        MediaState.CANDIDATES,
        MediaState.DOWNLOADING,
    }
    target.media_type = item.media_type
    target.tmdb_id = item.tmdb_id
    target.title = item.title
    target.original_title = (
        item.original_title
        if identity_changed or item.original_title is not None
        else target.original_title
    )
    if identity_changed:
        target.search_titles = []
        target.imdb_id = None
    target.country_codes = item.country_codes or []
    target.original_language = item.original_language
    target.year = item.year
    target.poster_path = item.poster_path
    if not active_state:
        target.state = MediaState.READY if item.tmdb_id is not None else MediaState.NEEDS_ATTENTION
        target.attention_reason = None if item.tmdb_id is not None else "需要确认 TMDB 影视信息"
    # ``updated_at`` is the local scheduling/fairness timestamp.  Replacing it
    # with the timestamp of every full discovery response made the same first
    # page of media look oldest on every cycle.  SQLAlchemy updates it naturally
    # when any persisted field above really changes.


async def _replace_missing_episodes(
    session: AsyncSession, media_id: str, episode_codes: list[str]
) -> None:
    existing = list(
        await session.scalars(select(Episode).where(Episode.media_id == media_id))
    )
    _replace_missing_episodes_from_collection(session, media_id, episode_codes, existing)


def _replace_missing_episodes_from_collection(
    session: AsyncSession,
    media_id: str,
    episode_codes: list[str],
    existing: list[Episode],
) -> None:
    existing_map = {(item.season_number, item.episode_number): item for item in existing}
    wanted: set[tuple[int, int]] = set()
    for code in episode_codes:
        match = _EPISODE_CODE.fullmatch(code)
        if match is None:
            continue
        key = (int(match[1]), int(match[2]))
        wanted.add(key)
        episode = existing_map.get(key)
        if episode is None:
            session.add(
                Episode(
                    media_id=media_id,
                    season_number=key[0],
                    episode_number=key[1],
                    state=EpisodeState.MISSING,
                )
            )
        elif episode.state != EpisodeState.DOWNLOADING:
            episode.state = EpisodeState.MISSING
    for key, episode in existing_map.items():
        if key not in wanted and episode.state != EpisodeState.DOWNLOADING:
            episode.state = EpisodeState.AVAILABLE


async def identify_media(
    session: AsyncSession,
    media_id: str,
    provider: MetadataProvider,
    *,
    tmdb_id: int | None = None,
) -> LibraryMediaItem:
    media = await session.get(LibraryMediaItem, media_id, with_for_update=True)
    if media is None:
        raise AppError("MEDIA_NOT_FOUND", "影视条目不存在", status_code=404)
    requested_id = tmdb_id or media.tmdb_id
    if requested_id is None:
        matches = await provider.search(media.media_type, media.title, media.year)
        if len(matches) != 1:
            media.state = MediaState.NEEDS_ATTENTION
            media.attention_reason = "TMDB 搜索需要人工选择"
            await session.commit()
            raise AppError(
                "TMDB_SELECTION_REQUIRED",
                "找到多个 TMDB 结果，请指定 TMDB ID",
                status_code=409,
                details={
                    "candidates": [
                        {"tmdb_id": item.tmdb_id, "title": item.title, "year": item.year}
                        for item in matches[:5]
                    ]
                },
            )
        requested_id = matches[0].tmdb_id
    record = await provider.get_by_tmdb_id(media.media_type, requested_id)
    media.tmdb_id = record.tmdb_id
    media.imdb_id = record.imdb_id
    media.title = record.chinese_title or record.title
    media.original_title = record.original_title
    media.search_titles = _unique_search_titles(
        record.english_title,
        record.original_title,
        *record.aliases,
    )
    media.country_codes = record.country_codes or media.country_codes
    media.original_language = record.original_language or media.original_language
    media.year = record.year
    media.genre_ids = record.genre_ids
    media.tmdb_status = record.status
    media.poster_path = record.poster_path
    media.state = MediaState.READY
    media.attention_reason = None
    await _sync_media_seasons(session, media.id, record.seasons)
    session.add(
        ActivityLog(media_id=media.id, event="TMDB_IDENTIFIED", message="TMDB 影视信息已确认")
    )
    await session.commit()
    await session.refresh(media)
    return media


async def _sync_media_seasons(
    session: AsyncSession, media_id: str, seasons: Sequence[SeasonRecord]
) -> None:
    """Mirror the provider's season list onto ``media_seasons``.

    Seasons the provider no longer reports are dropped rather than left behind:
    a stale "complete" row would keep authorising season packs for a season
    that has been renumbered or removed.
    """

    if not seasons:
        return
    existing = {
        row.season_number: row
        for row in await session.scalars(
            select(MediaSeason).where(MediaSeason.media_id == media_id)
        )
    }
    seen: set[int] = set()
    for record in seasons:
        seen.add(record.season_number)
        last_air_date = (
            datetime.combine(record.last_air_date, time.min, tzinfo=UTC)
            if record.last_air_date is not None
            else None
        )
        row = existing.get(record.season_number)
        if row is None:
            session.add(
                MediaSeason(
                    media_id=media_id,
                    season_number=record.season_number,
                    episode_count=record.episode_count,
                    aired_episode_count=record.aired_episode_count,
                    last_air_date=last_air_date,
                    is_complete=record.is_complete,
                )
            )
            continue
        row.episode_count = record.episode_count
        row.aired_episode_count = record.aired_episode_count
        row.last_air_date = last_air_date
        row.is_complete = record.is_complete
    for season_number, row in existing.items():
        if season_number not in seen:
            await session.delete(row)


def _unique_search_titles(*values: str | None) -> list[str]:
    titles: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value is None:
            continue
        title = " ".join(value.split())[:200]
        key = title.casefold()
        if not title or key in seen:
            continue
        seen.add(key)
        titles.append(title)
    return titles


async def _enrich_media_search_titles(
    session: AsyncSession,
    media: LibraryMediaItem,
    metadata_factory: Callable[[], MetadataProvider] | None,
) -> None:
    if (
        (media.search_titles and media.imdb_id is not None)
        or media.tmdb_id is None
        or metadata_factory is None
    ):
        return

    provider: MetadataProvider | None = None
    try:
        provider = metadata_factory()
        record = await provider.get_by_tmdb_id(media.media_type, media.tmdb_id)
    except AppError:
        return
    finally:
        if provider is not None:
            await close_adapter(provider)

    media.search_titles = _unique_search_titles(
        record.english_title,
        record.original_title,
        *record.aliases,
    )
    media.imdb_id = record.imdb_id
    if media.original_title is None:
        media.original_title = record.original_title
    if media.original_language is None:
        media.original_language = record.original_language
    if not media.country_codes and record.country_codes:
        media.country_codes = record.country_codes
    if media.year is None:
        media.year = record.year
    if media.poster_path is None:
        media.poster_path = record.poster_path
    await session.commit()


async def _search_site_candidates(
    adapter: PtSiteAdapter,
    media: LibraryMediaItem,
    target_torrent_id: str | None = None,
) -> list[TorrentCandidate]:
    merged: dict[str, TorrentCandidate] = {}
    external_id_requests = [
        TorrentSearchRequest(
            tmdb=media.tmdb_id,
            type=media.media_type,
            limit=100,
        )
    ]
    if media.imdb_id:
        external_id_requests.append(
            TorrentSearchRequest(
                imdb=media.imdb_id,
                type=media.media_type,
                limit=100,
            )
        )
    for request in external_id_requests:
        by_external_id = await adapter.search(request)
        for candidate in by_external_id:
            merged.setdefault(candidate.torrent_id, candidate)
        if target_torrent_id is not None and target_torrent_id in merged:
            return list(merged.values())

    text_titles = _unique_search_titles(
        *media.search_titles,
        media.original_title,
        media.title,
    )
    for title in text_titles[:3]:
        by_title = await adapter.search(
            TorrentSearchRequest(
                search=title,
                type=media.media_type,
                limit=100,
            )
        )
        for candidate in by_title:
            merged.setdefault(candidate.torrent_id, candidate)
        if target_torrent_id is not None:
            if target_torrent_id in merged:
                break
        elif by_title or merged:
            break
    return list(merged.values())


async def run_release_search(
    session: AsyncSession,
    search_id: str,
    adapter_factory: Callable[[str], PtSiteAdapter],
    settings: Settings | None = None,
    metadata_factory: Callable[[], MetadataProvider] | None = None,
) -> ReleaseSearch:
    settings = settings or get_settings()
    search = await session.get(ReleaseSearch, search_id)
    if search is None:
        raise AppError("SEARCH_NOT_FOUND", "搜索记录不存在", status_code=404)
    media = await session.get(LibraryMediaItem, search.media_id)
    if media is None or media.tmdb_id is None:
        raise AppError("MEDIA_IDENTITY_REQUIRED", "请先确认 TMDB 影视信息", status_code=409)
    await _enrich_media_search_titles(session, media, metadata_factory)
    search.state = SearchState.RUNNING
    await session.commit()
    metadata = MetadataRecord(
        tmdb_id=media.tmdb_id,
        imdb_id=media.imdb_id,
        media_type=media.media_type,
        title=media.title,
        original_title=media.original_title,
        aliases=media.search_titles,
        year=media.year,
    )
    # Quality weights live on the policy: "best" is a preference, so the
    # operator sets it once and every search uses it.
    policy = await session.get(AutomationPolicy, "default")
    quality_weights = (
        QualityWeights(
            resolution=policy.weight_resolution,
            size=policy.weight_size,
            source=policy.weight_source,
            seeders=policy.weight_seeders,
            promotion=policy.weight_promotion,
            seeder_floor=policy.seeder_floor,
        )
        if policy is not None
        else None
    )
    stored: list[ReleaseCandidate] = []
    media_id = media.id
    try:
        for site_id in search.site_ids:
            adapter = adapter_factory(site_id)
            try:
                results = await _search_site_candidates(adapter, media)
            finally:
                await close_adapter(adapter)
            for raw in results:
                scored = score_torrent_candidate(
                    metadata,
                    raw,
                    missing_episodes=None,
                    preferences=MatchPreferences(
                        quality_weights=quality_weights,
                        resolutions=settings.preferred_resolutions,
                        sources=settings.preferred_sources,
                        audio=settings.preferred_audio,
                        subtitles=settings.preferred_subtitles,
                        max_size_bytes=settings.max_candidate_size_bytes,
                    ),
                )
                stored.append(_candidate_from_adapter(search.id, scored))
        return await complete_search(session, search_id=search.id, candidates=stored)
    except Exception as exc:
        # A database failure leaves the transaction unusable; rollback also
        # expires ORM objects, so reload them before recording the outcome.
        await session.rollback()
        try:
            failed_search = await session.get(ReleaseSearch, search_id)
            failed_media = await session.get(LibraryMediaItem, media_id)
            message = exc.message if isinstance(exc, AppError) else "PT 搜索失败"
            if failed_search is not None:
                failed_search.state = SearchState.FAILED
                failed_search.error_message = message
                failed_search.finished_at = utc_now()
            if failed_media is not None:
                failed_media.state = MediaState.NEEDS_ATTENTION
                failed_media.attention_reason = message
            await session.commit()
        except Exception:
            await session.rollback()
            _logger.exception("Unable to record a failed release search")
        # Keep the original exception, including the initial database failure.
        raise


def _candidate_from_adapter(
    search_id: str, candidate: TorrentCandidate
) -> ReleaseCandidate:
    episode_coverage = (
        [f"S{candidate.season:02d}E{number:02d}" for number in candidate.episodes]
        if candidate.season is not None and candidate.episodes
        else []
    )
    season_coverage = [candidate.season] if candidate.season is not None else []
    return ReleaseCandidate(
        search_id=search_id,
        site_id=candidate.site_id,
        torrent_id=candidate.torrent_id,
        title=candidate.release_title,
        size_bytes=candidate.size_bytes,
        seeders=candidate.seeders,
        resolution=candidate.resolution,
        source=candidate.source,
        codec=candidate.codec,
        download_factor=candidate.download_factor,
        collection_type=candidate.collection_type,
        file_count=candidate.file_count,
        season_coverage=season_coverage,
        episode_coverage=episode_coverage,
        score=candidate.match_score or 0,
        reasons=candidate.match_reasons,
        warnings=candidate.warnings,
        info_hash=candidate.info_hash.casefold() if candidate.info_hash else None,
    )


async def _fetch_torrent_with_reference_refresh(
    pt: PtSiteAdapter,
    candidate: ReleaseCandidate,
    media: LibraryMediaItem,
) -> bytes:
    try:
        return await pt.fetch_torrent(candidate.torrent_id)
    except AppError as exc:
        if exc.error_code != "TORRENT_REFERENCE_NOT_IN_SESSION":
            raise

    refreshed = await _search_site_candidates(
        pt,
        media,
        target_torrent_id=candidate.torrent_id,
    )
    if any(item.torrent_id == candidate.torrent_id for item in refreshed):
        return await pt.fetch_torrent(candidate.torrent_id)

    raise AppError(
        "TORRENT_NO_LONGER_AVAILABLE",
        "站点中已找不到该候选资源，请重新搜索后选择其他资源",
        status_code=409,
    )


def _qb_download_tags(configured: tuple[str, ...], media_title: str) -> tuple[str, ...]:
    title_tag = " ".join(media_title.replace(",", "，").split())[:100]
    tags = list(configured)
    if not title_tag or any(tag.casefold() == title_tag.casefold() for tag in tags):
        return tuple(tags)
    if len(tags) >= 20:
        tags = tags[:19]
    tags.append(title_tag)
    return tuple(tags)


async def _submit_download_unlocked(
    session: AsyncSession,
    *,
    candidate_id: str,
    confirm_warnings: bool,
    pt_factory: Callable[[str], PtSiteAdapter],
    qb_factory: Callable[[], QbittorrentAdapter],
    on_download: Callable[[Download], Awaitable[None]] | None = None,
    write_guard: Callable[[Download], Awaitable[None]] | None = None,
    expected_episodes: tuple[int, int] | None = None,
    settings: Settings | None = None,
) -> Download:
    settings = settings or get_settings()
    candidate = await session.get(ReleaseCandidate, candidate_id)
    if candidate is None:
        raise AppError("CANDIDATE_NOT_FOUND", "候选资源不存在", status_code=404)
    if candidate.warnings and not confirm_warnings:
        raise AppError(
            "CANDIDATE_CONFIRMATION_REQUIRED",
            "该资源有风险提示，请确认后下载",
            status_code=409,
            details={"warnings": candidate.warnings},
        )
    candidate_search = await session.get(ReleaseSearch, candidate.search_id)
    if candidate_search is None:
        raise AppError("SEARCH_NOT_FOUND", "搜索记录不存在", status_code=404)
    target_media = await session.get(LibraryMediaItem, candidate_search.media_id)
    if target_media is None:
        raise AppError("MEDIA_NOT_FOUND", "影视条目不存在", status_code=404)

    async def reuse_download(existing: Download) -> Download:
        if existing.media_id != candidate_search.media_id:
            message = "相同种子已关联其他影视条目，当前数据模型不能跨影视复用下载"
            if target_media is not None:
                target_media.state = MediaState.NEEDS_ATTENTION
                target_media.attention_reason = message
            await session.commit()
            raise AppError(
                "DUPLICATE_DOWNLOAD_OTHER_MEDIA",
                message,
                status_code=409,
                details={"existing_download_id": existing.id},
            )
        if target_media is not None:
            if existing.state in {DownloadState.COMPLETED, DownloadState.SEEDING}:
                target_media.state = settled_media_state(target_media)
                target_media.attention_reason = None
            elif existing.state in {DownloadState.ERROR, DownloadState.SUBMITTING}:
                target_media.state = MediaState.NEEDS_ATTENTION
            else:
                target_media.state = MediaState.DOWNLOADING
                target_media.attention_reason = None
        if on_download is not None:
            await on_download(existing)
        else:
            await session.commit()
        if existing.state == DownloadState.ERROR:
            if target_media is not None:
                target_media.attention_reason = "相同种子的已有下载记录处于错误状态"
                await session.commit()
            raise AppError(
                "DUPLICATE_DOWNLOAD_FAILED",
                "相同种子的已有下载记录处于错误状态，请先处理原任务",
                status_code=409,
            )
        if existing.state == DownloadState.SUBMITTING:
            if target_media is not None:
                target_media.attention_reason = "相同种子的已有提交尚未完成"
                await session.commit()
            raise AppError(
                "DUPLICATE_DOWNLOAD_SUBMITTING",
                "相同种子的已有提交尚未完成，请先同步或处理原任务",
                status_code=409,
            )
        return existing

    if candidate.info_hash is not None:
        duplicate = await session.scalar(
            select(Download).where(
                Download.info_hash == candidate.info_hash,
                Download.candidate_id != candidate.id,
                # A download whose files space reclaim already removed proves
                # nothing about the disk.  Reusing it would mark the media
                # COMPLETE and submit nothing, leaving the title permanently
                # "done" with no file anywhere.
                Download.cleanup_state.not_in(
                    (DownloadCleanupState.DELETED, DownloadCleanupState.VANISHED)
                ),
            )
        )
        if duplicate is not None:
            return await reuse_download(duplicate)

    category = settings.qb_target_category or candidate.site_id
    save_path = settings.qb_target_save_path or None
    pt = pt_factory(candidate.site_id)
    try:
        qb = qb_factory()
        download: Download | None = None
        try:
            download = await queue_download(
                session, candidate_id=candidate_id, confirm_warnings=confirm_warnings
            )
            if download.state != DownloadState.SUBMITTING:
                if on_download is not None:
                    await on_download(download)
                return download
            payload = await _fetch_torrent_with_reference_refresh(pt, candidate, target_media)
            validated = validate_torrent(
                payload,
                expected_info_hash=candidate.info_hash,
                max_torrent_bytes=settings.torrent_max_bytes,
                max_files=settings.torrent_max_files,
                expected_episodes=expected_episodes,
            )
            info_hash = validated.info_hash_v1 or validated.info_hash_v2
            if info_hash is None:
                raise AppError(
                    "TORRENT_INFO_HASH_MISSING",
                    "种子文件缺少可用 info hash",
                    status_code=409,
                )
            duplicate = await session.scalar(
                select(Download).where(
                    Download.info_hash == info_hash,
                    Download.id != download.id,
                    Download.cleanup_state.not_in(
                        (DownloadCleanupState.DELETED, DownloadCleanupState.VANISHED)
                    ),
                )
            )
            if duplicate is not None:
                await session.delete(download)
                await session.commit()
                download = None
                return await reuse_download(duplicate)
            download.info_hash = info_hash
            download.name = validated.name
            download.content_size_bytes = validated.total_size_bytes
            await session.commit()

            await qb.authenticate()
            if on_download is not None:
                await on_download(download)

            async def guard_category_write() -> None:
                if write_guard is not None:
                    await write_guard(download)

            async def guard_torrent_add() -> None:
                await guard_category_write()
                download.submitted_at = utc_now()
                await session.commit()

            result = await qb.add_torrent(
                payload,
                expected_info_hash=info_hash,
                save_path=save_path,
                category=category,
                tags=_qb_download_tags(settings.qb_plan_tags, target_media.title),
                start_immediately=True,
                category_write_guard=guard_category_write,
                write_guard=guard_torrent_add,
            )
            download.state = DownloadState.QUEUED
            download.info_hash = result.info_hash
            submitted = result.outcome == "SUBMITTED"
            session.add(
                ActivityLog(
                    media_id=download.media_id,
                    event="DOWNLOAD_SUBMITTED" if submitted else "DOWNLOAD_ALREADY_PRESENT",
                    message=(
                        f"已提交到 qBittorrent：{download.name}"
                        if submitted else f"qBittorrent 已有该资源，未重复提交：{download.name}"
                    ),
                    details={
                        "download_id": download.id,
                        "site_id": candidate.site_id,
                        "info_hash": result.info_hash,
                        "size_bytes": download.content_size_bytes,
                        "category": category,
                        "outcome": result.outcome,
                    },
                )
            )
            await session.commit()
            await session.refresh(download)
            return download
        except AppError as exc:
            if download is None:
                raise
            download.state = (
                DownloadState.OUTCOME_UNKNOWN
                if exc.error_code == "QB_ADD_OUTCOME_UNKNOWN"
                else DownloadState.ERROR
            )
            download.error_message = exc.message
            session.add(
                ActivityLog(
                    media_id=download.media_id,
                    event="DOWNLOAD_FAILED",
                    message=f"下载提交失败：{exc.message}",
                    details={
                        "download_id": download.id,
                        "site_id": candidate.site_id,
                        "error_code": exc.error_code,
                    },
                )
            )
            if download.state == DownloadState.ERROR:
                media = await session.get(LibraryMediaItem, download.media_id)
                if media is not None:
                    media.state = MediaState.NEEDS_ATTENTION
                    media.attention_reason = exc.message
            await session.commit()
            raise
        finally:
            await close_adapter(qb)
    finally:
        await close_adapter(pt)


async def submit_download(
    session: AsyncSession,
    *,
    candidate_id: str,
    confirm_warnings: bool,
    pt_factory: Callable[[str], PtSiteAdapter],
    qb_factory: Callable[[], QbittorrentAdapter],
    on_download: Callable[[Download], Awaitable[None]] | None = None,
    write_guard: Callable[[Download], Awaitable[None]] | None = None,
    expected_episodes: tuple[int, int] | None = None,
    settings: Settings | None = None,
) -> Download:
    async with _download_submission_lock:
        return await _submit_download_unlocked(
            session,
            candidate_id=candidate_id,
            confirm_warnings=confirm_warnings,
            pt_factory=pt_factory,
            qb_factory=qb_factory,
            on_download=on_download,
            write_guard=write_guard,
            expected_episodes=expected_episodes,
            settings=settings,
        )


async def retry_download(
    session: AsyncSession,
    *,
    download_id: str,
    pt_factory: Callable[[str], PtSiteAdapter],
    qb_factory: Callable[[], QbittorrentAdapter],
    settings: Settings | None = None,
) -> Download:
    async with _download_submission_lock:
        existing = await session.get(Download, download_id)
        if existing is None:
            raise AppError("DOWNLOAD_NOT_FOUND", "下载记录不存在", status_code=404)
        if existing.state in {DownloadState.SUBMITTING, DownloadState.OUTCOME_UNKNOWN}:
            raise AppError(
                "DOWNLOAD_RETRY_UNSAFE",
                "提交结果尚未确认，请先同步下载状态后再处理",
                status_code=409,
            )
        if (
            existing.state != DownloadState.ERROR
            and existing.cleanup_state
            not in {DownloadCleanupState.DELETED, DownloadCleanupState.VANISHED}
        ):
            return existing
        return await _submit_download_unlocked(
            session,
            candidate_id=existing.candidate_id,
            confirm_warnings=True,
            pt_factory=pt_factory,
            qb_factory=qb_factory,
            settings=settings,
        )


async def sync_download_statuses(
    session: AsyncSession, qb: QbittorrentAdapter
) -> int:
    await qb.authenticate()
    torrents = await qb.list_torrents()
    by_hash = {
        identity: torrent
        for torrent in torrents
        for identity in torrent.identity_hashes
    }
    downloads = list(
        await session.scalars(
            select(Download).where(
                Download.state != DownloadState.ERROR,
                Download.cleanup_state.not_in(
                    (DownloadCleanupState.DELETED, DownloadCleanupState.VANISHED)
                ),
            )
        )
    )
    updated = 0
    now = utc_now()
    finished_media_ids: set[str] = set()
    for download in downloads:
        if download.info_hash is None:
            continue
        torrent = by_hash.get(download.info_hash.casefold())
        if download.progress >= 1 or (torrent is not None and torrent.progress >= 1):
            finished_media_ids.add(download.media_id)
        if torrent is None:
            if await _release_vanished_download(session, download, now=now):
                updated += 1
            continue
        outcome_was_unknown = download.state == DownloadState.OUTCOME_UNKNOWN
        download.progress = torrent.progress
        download.download_speed = torrent.dlspeed
        download.upload_speed = torrent.upspeed
        download.ratio = max(0, torrent.ratio)
        download.state = _download_state(torrent.state, torrent.progress)
        download.error_message = None
        _apply_torrent_timers(download, torrent, now=now)
        media = await session.get(LibraryMediaItem, download.media_id)
        if media is not None:
            if torrent.progress >= 1:
                media.state = settled_media_state(media)
                media.attention_reason = None
            elif download.state == DownloadState.ERROR:
                media.state = MediaState.NEEDS_ATTENTION
                media.attention_reason = "qBittorrent 下载任务异常"
            else:
                media.state = MediaState.DOWNLOADING
                media.attention_reason = None
        if outcome_was_unknown:
            jobs = list(
                await session.scalars(
                    select(AutomationJob).where(
                        AutomationJob.download_id == download.id,
                        AutomationJob.state == AutomationJobState.FAILED,
                        AutomationJob.superseded_at.is_(None),
                    )
                )
            )
            affected_run_ids: set[str] = set()
            for job in jobs:
                job.state = AutomationJobState.SUCCEEDED
                job.error_code = None
                job.error_message = None
                job.next_attempt_at = None
                job.finished_at = utc_now()
                affected_run_ids.add(job.run_id)
            for run_id in affected_run_ids:
                run = await refresh_automation_run_summary(session, run_id)
                if run is None or run.state in {
                    AutomationRunState.PENDING,
                    AutomationRunState.RUNNING,
                }:
                    continue
                run.state = (
                    AutomationRunState.FAILED
                    if run.failed_count
                    else AutomationRunState.SUCCEEDED
                )
                run.error_message = (
                    f"{run.failed_count} 个任务执行失败" if run.failed_count else None
                )
                run.finished_at = utc_now()
        updated += 1
    if finished_media_ids:
        # Several seasons can coexist now. Processing an old completed season
        # last must not make a newer transfer disappear from the media status.
        active_media_ids = await session.scalars(
            select(Download.media_id).where(
                Download.media_id.in_(finished_media_ids),
                Download.cleanup_state.not_in(
                    (DownloadCleanupState.DELETED, DownloadCleanupState.VANISHED)
                ),
                Download.state.in_(
                    (
                        DownloadState.SUBMITTING,
                        DownloadState.OUTCOME_UNKNOWN,
                        DownloadState.QUEUED,
                        DownloadState.DOWNLOADING,
                        DownloadState.PAUSED,
                    )
                ),
            ).distinct()
        )
        for media_id in active_media_ids:
            media = await session.get(LibraryMediaItem, media_id)
            if media is not None:
                media.state = MediaState.DOWNLOADING
                media.attention_reason = None
    await session.commit()
    return updated


async def _release_vanished_download(
    session: AsyncSession, download: Download, *, now: datetime
) -> bool:
    """Close out a download that qBittorrent no longer knows about.

    Deleting the torrent in qB used to leave the download in ``DOWNLOADING``
    forever, and the media with it -- a state both ``create_search`` and
    ``run_automation`` refuse to act on, so the item could only be revived by
    editing the database.  A grace period keeps a torrent that was just handed
    to qB from being failed before qB has listed it.
    """

    reference = download.submitted_at or download.created_at
    if reference is not None:
        if reference.tzinfo is None:
            reference = reference.replace(tzinfo=UTC)
        if now - reference < _QB_MISSING_GRACE:
            return False

    finished = download.progress >= 1
    download.download_speed = 0
    download.upload_speed = 0
    if finished:
        # A completed record is still useful history after the torrent vanishes,
        # but it no longer proves that a copy is available for a missing title.
        download.state = DownloadState.COMPLETED
        download.error_message = None
        download.cleanup_state = DownloadCleanupState.VANISHED
        download.cleanup_hold_reason = None
        session.add(
            ActivityLog(
                media_id=download.media_id,
                event="DOWNLOAD_RECORD_RETIRED",
                message=f"{download.name} 已不在 qBittorrent 中，旧下载记录不再用于判重",
                reason="下载状态对账：已完成任务从下载器中消失",
                details={"download_id": download.id, "info_hash": download.info_hash},
            )
        )
    else:
        download.state = DownloadState.ERROR
        download.error_message = "下载器中已不存在该任务"

    media = await session.get(LibraryMediaItem, download.media_id)
    if media is not None:
        if finished and media.library_confirmed_at is None:
            other_active = await session.scalar(
                select(Download.id).where(
                    Download.media_id == media.id,
                    Download.id != download.id,
                    Download.state.in_(
                        (
                            DownloadState.SUBMITTING,
                            DownloadState.OUTCOME_UNKNOWN,
                            DownloadState.QUEUED,
                            DownloadState.DOWNLOADING,
                            DownloadState.PAUSED,
                        )
                    ),
                    Download.cleanup_state.not_in(
                        (DownloadCleanupState.DELETED, DownloadCleanupState.VANISHED)
                    ),
                ).limit(1)
            )
            if other_active is None and media.state not in {
                MediaState.SEARCHING,
                MediaState.CANDIDATES,
            }:
                media.state = (
                    MediaState.READY if media.tmdb_id is not None else MediaState.NEEDS_ATTENTION
                )
                media.attention_reason = (
                    None if media.tmdb_id is not None else "需要确认 TMDB 影视信息"
                )
                media.next_search_at = None
        elif media.state == MediaState.DOWNLOADING and finished:
            media.state = settled_media_state(media)
            media.attention_reason = None
        elif media.state == MediaState.DOWNLOADING:
            media.state = MediaState.NEEDS_ATTENTION
            media.attention_reason = "qBittorrent 中已不存在该下载任务"

    await _supersede_jobs_for_download(session, download)
    return True


async def _supersede_jobs_for_download(session: AsyncSession, download: Download) -> None:
    """Free the media from a failed job that points at a now-dead download.

    Releasing the media alone is not enough: ``run_automation`` also skips any
    media that still owns a live FAILED job, so the item would stay invisible.
    Superseding leaves the original run's recorded outcome untouched.
    """

    jobs = list(
        await session.scalars(
            select(AutomationJob).where(
                AutomationJob.download_id == download.id,
                AutomationJob.state == AutomationJobState.FAILED,
                AutomationJob.superseded_at.is_(None),
            )
        )
    )
    stamp = utc_now()
    for job in jobs:
        job.superseded_at = stamp


def _apply_torrent_timers(download: Download, torrent: QbTorrent, *, now: datetime) -> None:
    """Copy qBittorrent's completion time and seeding counter onto the record.

    Both drive the cleanup decision, and keeping a local copy means the numbers
    survive the torrent being removed from the client.  ``completion_on`` is a
    Unix timestamp that qBittorrent leaves at 0 (or -1) while a torrent is still
    downloading, so a finished torrent without one falls back to the time we
    first saw it finished.
    """

    download.seeding_seconds = max(0, torrent.seeding_time)
    if torrent.progress < 1:
        return
    if torrent.completion_on > 0:
        download.completed_at = datetime.fromtimestamp(torrent.completion_on, tz=UTC)
    elif download.completed_at is None:
        download.completed_at = now


def _download_state(qb_state: str, progress: float) -> DownloadState:
    state = qb_state.casefold()
    if progress >= 1:
        return (
            DownloadState.SEEDING
            if state in {"uploading", "forcedup"}
            else DownloadState.COMPLETED
        )
    if "pause" in state or "stop" in state:
        return DownloadState.PAUSED
    if "error" in state or "missing" in state:
        return DownloadState.ERROR
    return DownloadState.DOWNLOADING
