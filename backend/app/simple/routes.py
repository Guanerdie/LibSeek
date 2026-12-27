from __future__ import annotations

from typing import Annotated, Literal, cast

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import OperatorPrincipal, ViewerPrincipal
from app.core.automation_runner import queue_manual_automation_run
from app.core.config import get_settings
from app.db.session import get_session
from app.errors import AppError
from app.models.enums import MediaType
from app.simple import activity, automation, bulk_import, cleanup, service, simulation, stats
from app.simple.automation_state import automation_job_outcomes, automation_run_outcomes
from app.simple.background import queue_library_sync, queue_release_search
from app.simple.integrations import (
    build_nextfind,
    build_pt_site,
    build_qb,
    build_qb_readonly,
    build_tmdb,
    candidate_details_url,
    close_adapter,
    identify_media,
    library_sync_running,
    library_sync_status,
    retry_download,
    submit_download,
    sync_download_statuses,
)
from app.simple.models import (
    AutomationJob,
    AutomationRun,
    DownloadCleanupState,
    DownloadState,
    LibraryMediaItem,
    MediaState,
    ReleaseCandidate,
)
from app.simple.regions import NextFindRegion
from app.simple.schemas import (
    ActivityPage,
    ActivityView,
    AutomationJobPage,
    AutomationJobView,
    AutomationOutcomeView,
    AutomationPolicyUpdate,
    AutomationPolicyView,
    AutomationRunPage,
    AutomationRunView,
    BulkSubscriptionResult,
    BulkSubscriptionUpdate,
    CandidateView,
    CleanupHoldBulkResult,
    CleanupHoldBulkUpdate,
    CleanupHoldSkipped,
    CleanupHoldUpdate,
    CleanupPreview,
    CleanupPreviewEntry,
    DownloadCreate,
    DownloadPage,
    DownloadView,
    IdentityRequest,
    ImportBatchView,
    ImportMatchLine,
    ImportMatchRequest,
    ImportMatchResult,
    ImportStartRequest,
    LibrarySyncView,
    MediaDetail,
    MediaFilterOptions,
    MediaPage,
    MediaSummary,
    MinimumScoreOverrideUpdate,
    QuickFillRequest,
    QuickFillResult,
    SearchCreate,
    SearchDetail,
    SearchView,
    SimulationRequest,
    SubscriptionUpdate,
    SyncResult,
)

router = APIRouter(tags=["daily"])
Session = Annotated[AsyncSession, Depends(get_session)]


def _candidate_view(candidate: ReleaseCandidate) -> CandidateView:
    return CandidateView.model_validate(candidate).model_copy(
        update={
            "details_url": candidate_details_url(candidate.site_id, candidate.torrent_id),
        }
    )


@router.get("/library", response_model=MediaPage)
async def library(
    session: Session,
    principal: ViewerPrincipal,
    # Repeatable (?state=READY&state=CANDIDATES) so a client can ask for every
    # open state in one request instead of one request per state.
    state: Annotated[list[MediaState] | None, Query()] = None,
    media_type: MediaType | None = None,
    region: NextFindRegion | None = None,
    year: int | None = Query(default=None, ge=1870, le=2200),
    query: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
) -> MediaPage:
    del principal
    items, total = await service.list_media(
        session,
        states=state,
        media_type=media_type,
        region=region,
        year=year,
        query=query,
        page=page,
        page_size=page_size,
    )
    media_types, regions, states, years = await service.media_filter_options(session)
    return MediaPage(
        items=[MediaSummary.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
        filter_options=MediaFilterOptions(
            media_types=media_types,
            regions=regions,
            states=states,
            years=years,
        ),
    )


@router.post(
    "/library/sync",
    response_model=LibrarySyncView,
    status_code=status.HTTP_202_ACCEPTED,
)
async def sync_library(principal: OperatorPrincipal) -> LibrarySyncView:
    """Start a NextFind sync in the background and report its progress.

    Paging through the whole missing list can outlast a proxy's read timeout,
    so the reply comes at once and clients poll ``GET /library/sync``.  A sync
    already running -- another click, or the scheduler -- is reported rather
    than started twice.
    """

    del principal
    if not library_sync_running():
        # Missing configuration still fails here, before anything is queued.
        queue_library_sync(build_nextfind())
    return LibrarySyncView.model_validate(library_sync_status())


@router.get("/library/sync", response_model=LibrarySyncView)
async def library_sync_progress(principal: ViewerPrincipal) -> LibrarySyncView:
    del principal
    return LibrarySyncView.model_validate(library_sync_status())


def _automation_outcome(job: AutomationJob | None) -> AutomationOutcomeView | None:
    """Flatten a job's stored decision into something the UI can render."""

    if job is None:
        return None
    decision = job.decision or {}
    rejected = decision.get("rejected")
    return AutomationOutcomeView.model_validate(
        {
            "job_id": job.id,
            "state": job.state,
            "created_at": job.created_at,
            "finished_at": job.finished_at,
            "error_code": job.error_code,
            "error_message": job.error_message,
            "candidate_count": decision.get("candidate_count") or 0,
            "selected_title": decision.get("selected_title"),
            "selected_score": decision.get("selected_score"),
            "search_cooldown_until": decision.get("search_cooldown_until"),
            "download_skipped": decision.get("download_skipped"),
            "rejected": rejected if isinstance(rejected, list) else [],
        }
    )


async def _media_detail_payload(session: AsyncSession, media_id: str) -> MediaDetail:
    """Assemble the media detail response.

    Three endpoints return this same shape -- reading it, toggling a
    subscription, and setting a score override -- so they build it here rather
    than each keeping their own copy in step.
    """

    media, episodes, latest_search = await service.get_media(session, media_id)
    job = await service.latest_automation_job(session, media_id)
    policy = await automation.get_policy(session)
    subscribed = media.id in set(policy.selected_media_ids)
    return MediaDetail.model_validate(
        {
            **MediaSummary.model_validate(media).model_dump(),
            "episodes": episodes,
            "latest_search": (
                SearchView.model_validate(latest_search) if latest_search is not None else None
            ),
            "latest_automation": _automation_outcome(job),
            "subscribed": subscribed,
            "subscription_active": subscribed and policy.scope_mode == "selected",
        }
    )


@router.post("/library/import/match", response_model=ImportMatchResult)
async def match_import(
    payload: ImportMatchRequest, session: Session, principal: OperatorPrincipal
) -> ImportMatchResult:
    """Say which missing title each pasted line means.  Changes nothing."""

    del principal
    line_count = sum(
        1 for line in payload.text.splitlines() if line.strip() and not line.strip().startswith("#")
    )
    matched = await bulk_import.match_lines(session, bulk_import.parse_lines(payload.text))
    return ImportMatchResult(
        lines=[ImportMatchLine.model_validate(line) for line in matched],
        truncated=line_count > bulk_import.MAX_LINES,
    )


@router.post(
    "/library/import",
    response_model=ImportBatchView,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_import(
    payload: ImportStartRequest, session: Session, principal: OperatorPrincipal
) -> ImportBatchView:
    """Search and download the chosen titles one after another, in the background."""

    del principal
    # Fail here, once, rather than once per title in the background.
    await close_adapter(build_qb())
    batch = await bulk_import.start_batch(
        session, payload.media_ids, existing_ids=payload.existing_ids
    )
    return ImportBatchView.model_validate(batch)


@router.get("/library/import", response_model=ImportBatchView)
async def import_progress(principal: ViewerPrincipal) -> ImportBatchView:
    del principal
    return ImportBatchView.model_validate(bulk_import.current_batch())


@router.post("/library/import/cancel", response_model=ImportBatchView)
async def cancel_import(principal: OperatorPrincipal) -> ImportBatchView:
    """Stop before the next title; the one being searched right now finishes."""

    del principal
    return ImportBatchView.model_validate(bulk_import.request_cancel())


@router.get("/library/{media_id}", response_model=MediaDetail)
async def media_detail(media_id: str, session: Session, principal: ViewerPrincipal) -> MediaDetail:
    del principal
    return await _media_detail_payload(session, media_id)


@router.post("/library/subscriptions", response_model=BulkSubscriptionResult)
async def bulk_set_subscription(
    payload: BulkSubscriptionUpdate,
    session: Session,
    principal: OperatorPrincipal,
) -> BulkSubscriptionResult:
    """Subscribe or unsubscribe a whole filtered selection in one go."""

    del principal
    before = len((await automation.get_policy(session)).selected_media_ids)
    policy = await automation.set_media_subscriptions(
        session, media_ids=payload.media_ids, subscribed=payload.subscribed
    )
    after = len(policy.selected_media_ids)
    return BulkSubscriptionResult(subscribed_total=after, changed=abs(after - before))


@router.put("/library/{media_id}/minimum-score", response_model=MediaDetail)
async def set_media_minimum_score(
    media_id: str,
    payload: MinimumScoreOverrideUpdate,
    session: Session,
    principal: OperatorPrincipal,
) -> MediaDetail:
    """Give one media item its own score threshold, or clear it."""

    del principal
    await automation.set_media_minimum_score(
        session, media_id=media_id, minimum_score=payload.minimum_score
    )
    return await _media_detail_payload(session, media_id)


@router.put("/library/{media_id}/subscription", response_model=MediaDetail)
async def set_subscription(
    media_id: str,
    payload: SubscriptionUpdate,
    session: Session,
    principal: OperatorPrincipal,
) -> MediaDetail:
    """Add or remove one media item from the automation scope.

    The scope already existed as ``selected_media_ids`` on the policy, but the
    only way to edit it was a multi-select box holding the whole library --
    which is why it ended up with three entries and was never revisited.
    Toggling it from the media itself is the same data, reached the way people
    actually think about it: "follow this show".

    ``scope_mode`` is deliberately not touched here; the response reports
    whether the subscription is actually in effect instead.
    """

    del principal
    media, _, _ = await service.get_media(session, media_id)
    await automation.set_media_subscription(
        session, media_id=media.id, subscribed=payload.subscribed
    )
    return await _media_detail_payload(session, media_id)


@router.post("/library/{media_id}/identify", response_model=MediaSummary)
async def identify_library_media(
    media_id: str,
    payload: IdentityRequest,
    session: Session,
    principal: OperatorPrincipal,
) -> MediaSummary:
    del principal
    provider = build_tmdb()
    try:
        media = await identify_media(session, media_id, provider, tmdb_id=payload.tmdb_id)
    finally:
        await close_adapter(provider)
    return MediaSummary.model_validate(media)


@router.post("/library/{media_id}/searches", response_model=SearchDetail)
async def search_media(
    media_id: str,
    payload: SearchCreate,
    session: Session,
    principal: OperatorPrincipal,
) -> SearchDetail:
    """Start a PT search, or hand back one still running or just finished.

    The search runs in the background -- it walks several query strategies at
    the site's rate limit, which can outlast a proxy timeout -- and clients
    poll ``GET /searches/{id}`` until it finishes.
    """

    del principal
    site_ids = payload.site_ids or (await automation.get_policy(session)).site_ids
    search, created = await service.start_search(
        session,
        media_id=media_id,
        site_ids=site_ids,
        force=payload.force,
    )
    if created:
        queue_release_search(search.id)
    current, candidates = await service.get_search(session, search.id)
    return SearchDetail.model_validate(
        {
            **SearchView.model_validate(current).model_dump(),
            "candidates": [_candidate_view(item) for item in candidates],
        }
    )


@router.post("/library/{media_id}/quick-fill", response_model=QuickFillResult)
async def quick_fill(
    media_id: str,
    payload: QuickFillRequest,
    session: Session,
    principal: OperatorPrincipal,
) -> QuickFillResult:
    """One click: search, pick the best candidate, submit it.

    A shortcut over the manual path, not a replacement for it -- the search it
    runs is an ordinary one, so every candidate stays listed for the operator
    to override the pick by hand.
    """

    del principal
    search, selected, rejected, download = await automation.quick_fill_media(
        session,
        media_id=media_id,
        adapter_factory=lambda site_id: build_pt_site(site_id, allow_torrent_fetch=False),
        pt_factory=lambda site_id: build_pt_site(site_id, allow_torrent_fetch=True),
        qb_factory=build_qb,
        metadata_factory=build_tmdb,
        force=payload.force,
    )
    completed, candidates = await service.get_search(session, search.id)
    return QuickFillResult.model_validate(
        {
            "search": {
                **SearchView.model_validate(completed).model_dump(),
                "candidates": [_candidate_view(item) for item in candidates],
            },
            "selected_candidate_id": selected.id if selected is not None else None,
            "download": (
                DownloadView.model_validate(download) if download is not None else None
            ),
            "rejected": rejected,
        }
    )


@router.get("/searches/{search_id}", response_model=SearchDetail)
async def search_detail(
    search_id: str, session: Session, principal: ViewerPrincipal
) -> SearchDetail:
    del principal
    search, candidates = await service.get_search(session, search_id)
    return SearchDetail.model_validate(
        {
            **SearchView.model_validate(search).model_dump(),
            "candidates": [_candidate_view(item) for item in candidates],
        }
    )


@router.post("/candidates/{candidate_id}/download", response_model=DownloadView)
async def download_candidate(
    candidate_id: str,
    payload: DownloadCreate,
    session: Session,
    principal: OperatorPrincipal,
) -> DownloadView:
    del principal
    download = await submit_download(
        session,
        candidate_id=candidate_id,
        confirm_warnings=payload.confirm_warnings,
        pt_factory=lambda site_id: build_pt_site(site_id, allow_torrent_fetch=True),
        qb_factory=build_qb,
    )
    return DownloadView.model_validate(download)


@router.get("/downloads", response_model=DownloadPage)
async def downloads(
    session: Session,
    principal: ViewerPrincipal,
    state: DownloadState | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
) -> DownloadPage:
    del principal
    items, total = await service.list_downloads(
        session, state=state, page=page, page_size=page_size
    )
    return DownloadPage(
        items=[DownloadView.model_validate(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/downloads/{download_id}/retry", response_model=DownloadView)
async def retry_failed_download(
    download_id: str,
    session: Session,
    principal: OperatorPrincipal,
) -> DownloadView:
    del principal
    download = await retry_download(
        session,
        download_id=download_id,
        pt_factory=lambda site_id: build_pt_site(site_id, allow_torrent_fetch=True),
        qb_factory=build_qb,
    )
    return DownloadView.model_validate(download)


@router.post("/downloads/sync", response_model=SyncResult)
async def sync_downloads(session: Session, principal: OperatorPrincipal) -> SyncResult:
    del principal
    qb = build_qb_readonly()
    try:
        updated = await sync_download_statuses(session, qb)
    finally:
        await close_adapter(qb)
    return SyncResult(updated=updated)


@router.get("/downloads/cleanup-preview", response_model=CleanupPreview)
async def downloads_cleanup_preview(
    session: Session, principal: ViewerPrincipal
) -> CleanupPreview:
    """Show what space reclaim would touch next, before it is switched on."""

    del principal
    policy = await automation.get_policy(session)
    settings = get_settings()
    qb = build_qb_readonly()
    try:
        await qb.authenticate()
        torrents = await qb.list_torrents()
    finally:
        await close_adapter(qb)
    items = await cleanup.preview_cleanup(session, torrents, include_held=True)
    return CleanupPreview(
        enabled=policy.cleanup_enabled,
        dry_run=(
            policy.cleanup_dry_run
            or not settings.enable_qb_delete
            or not settings.enable_qb_write
        ),
        delete_authorized=settings.enable_qb_delete and settings.enable_qb_write,
        reclaimable_bytes=sum(
            item.size_bytes
            for item in items
            if item.blocked_reason is None
            and item.cleanup_state != DownloadCleanupState.HELD
        ),
        held_reclaimable_bytes=sum(
            item.size_bytes
            for item in items
            if item.blocked_reason is None
            and item.cleanup_state == DownloadCleanupState.HELD
        ),
        items=[CleanupPreviewEntry.model_validate(item, from_attributes=True) for item in items],
    )


@router.put("/downloads/{download_id}/cleanup-hold", response_model=DownloadView)
async def set_download_cleanup_hold(
    download_id: str,
    payload: CleanupHoldUpdate,
    session: Session,
    principal: OperatorPrincipal,
) -> DownloadView:
    """Keep a download out of automatic cleanup, or let it back in."""

    del principal
    download = await cleanup.set_cleanup_hold(
        session, download_id=download_id, held=payload.held
    )
    return DownloadView.model_validate(download)


@router.post("/downloads/cleanup-hold", response_model=CleanupHoldBulkResult)
async def set_download_cleanup_holds(
    payload: CleanupHoldBulkUpdate,
    session: Session,
    principal: OperatorPrincipal,
) -> CleanupHoldBulkResult:
    """Hold or release several downloads at once."""

    del principal
    changed, skipped = await cleanup.set_cleanup_holds(
        session, download_ids=payload.download_ids, held=payload.held
    )
    return CleanupHoldBulkResult(
        changed=changed,
        skipped=[
            CleanupHoldSkipped(download_id=download_id, reason=reason)
            for download_id, reason in skipped
        ],
    )


@router.get("/activity", response_model=ActivityPage)
async def activity_log(
    session: Session,
    principal: ViewerPrincipal,
    category: activity.ActivityCategory | None = None,
    trigger: Literal["MANUAL", "AUTO"] | None = None,
    query: str | None = Query(default=None, max_length=100),
    media_id: str | None = Query(default=None, min_length=1, max_length=36),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
) -> ActivityPage:
    """What was done, when, by whom, and why."""

    del principal
    rows, total = await activity.list_activity(
        session,
        category=category,
        trigger=trigger,
        query=query.strip() if query else None,
        media_id=media_id,
        page=page,
        page_size=page_size,
    )
    return ActivityPage(
        items=[
            ActivityView(
                id=entry.id,
                created_at=entry.created_at,
                event=entry.event,
                category=activity.category_of(entry.event),
                message=entry.message,
                actor=entry.actor,
                trigger=cast("Literal['MANUAL', 'AUTO'] | None", entry.trigger),
                reason=entry.reason,
                details=entry.details or {},
                media_id=entry.media_id,
                media_title=title,
            )
            for entry, title in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/automation/policy", response_model=AutomationPolicyView)
async def automation_policy(
    session: Session, principal: ViewerPrincipal
) -> AutomationPolicyView:
    del principal
    policy = await automation.get_policy(session)
    return AutomationPolicyView.model_validate(policy)


@router.put("/automation/policy", response_model=AutomationPolicyView)
async def save_automation_policy(
    payload: AutomationPolicyUpdate,
    session: Session,
    principal: OperatorPrincipal,
) -> AutomationPolicyView:
    del principal
    policy = await automation.update_policy(session, payload)
    return AutomationPolicyView.model_validate(policy)


async def _automation_job_views(
    session: AsyncSession, rows: list[tuple[AutomationJob, str]]
) -> list[AutomationJobView]:
    outcomes = await automation_job_outcomes(session, [job for job, _ in rows])
    return [
        AutomationJobView.model_validate(
            {**job.__dict__, "media_title": title, "outcome": outcomes[job.id]}
        )
        for job, title in rows
    ]


async def _automation_run_views(
    session: AsyncSession, runs: list[AutomationRun]
) -> list[AutomationRunView]:
    outcomes = await automation_run_outcomes(session, runs)
    return [
        AutomationRunView.model_validate({**run.__dict__, "outcomes": outcomes[run.id]})
        for run in runs
    ]


@router.get("/automation/jobs", response_model=AutomationJobPage)
async def automation_jobs(
    session: Session,
    principal: ViewerPrincipal,
    run_id: str | None = Query(default=None, min_length=1, max_length=36),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
) -> AutomationJobPage:
    del principal
    rows, total = await automation.list_jobs(
        session, page=page, page_size=page_size, run_id=run_id
    )
    return AutomationJobPage(
        items=await _automation_job_views(session, rows),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/automation/runs",
    response_model=AutomationRunView,
    status_code=status.HTTP_202_ACCEPTED,
)
async def run_automation(
    session: Session, principal: OperatorPrincipal
) -> AutomationRunView:
    del principal
    run = await automation.create_automation_run(session, trigger="manual")
    queue_manual_automation_run(run.id)
    return (await _automation_run_views(session, [run]))[0]


@router.get("/automation/runs", response_model=AutomationRunPage)
async def automation_runs(
    session: Session,
    principal: ViewerPrincipal,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
) -> AutomationRunPage:
    """List executions for the automation history screen.

    This endpoint deliberately returns run summaries only.  The potentially
    long per-media task list is fetched from the scoped ``/jobs`` endpoint when
    a user opens a run.
    """

    del principal
    runs, total = await automation.list_automation_runs(
        session, page=page, page_size=page_size
    )
    return AutomationRunPage(
        items=await _automation_run_views(session, runs),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/automation/runs/latest", response_model=AutomationRunView | None)
async def latest_automation_run(
    session: Session, principal: ViewerPrincipal
) -> AutomationRunView | None:
    del principal
    run = await automation.get_latest_automation_run(session)
    return (await _automation_run_views(session, [run]))[0] if run is not None else None


@router.get("/automation/runs/{run_id}", response_model=AutomationRunView)
async def automation_run_status(
    run_id: str, session: Session, principal: ViewerPrincipal
) -> AutomationRunView:
    del principal
    run = await automation.get_automation_run(session, run_id)
    return (await _automation_run_views(session, [run]))[0]


@router.get("/automation/runs/{run_id}/jobs", response_model=AutomationJobPage)
async def automation_run_jobs(
    run_id: str,
    session: Session,
    principal: ViewerPrincipal,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
) -> AutomationJobPage:
    """List tasks for a single execution, with independent pagination."""

    del principal
    # Keep the same not-found contract as the existing run status endpoint;
    # otherwise a typo would silently look like an empty successful run.
    await automation.get_automation_run(session, run_id)
    rows, total = await automation.list_run_jobs(
        session, run_id, page=page, page_size=page_size
    )
    return AutomationJobPage(
        items=await _automation_job_views(session, rows),
        total=total,
        page=page,
        page_size=page_size,
    )


@router.post("/automation/jobs/{job_id}/retry", response_model=AutomationJobView)
async def retry_automation_job(
    job_id: str, session: Session, principal: OperatorPrincipal
) -> AutomationJobView:
    del principal
    job, run = await automation.retry_job(session, job_id)
    queue_manual_automation_run(run.id)
    media = await session.get(LibraryMediaItem, job.media_id)
    if media is None:
        raise AppError("MEDIA_NOT_FOUND", "影视条目不存在", status_code=404)
    return (await _automation_job_views(session, [(job, media.title)]))[0]


@router.get("/stats")
async def automation_stats(
    session: Session, principal: ViewerPrincipal
) -> dict[str, object]:
    """Aggregates for the monitoring page.

    Read-only and viewer-visible: it exposes counts and durations the operator
    can already see one page at a time, nothing new.
    """

    del principal
    return await stats.collect_stats(session)


@router.post("/automation/simulate")
async def simulate_selection(
    payload: SimulationRequest, session: Session, principal: OperatorPrincipal
) -> dict[str, object]:
    del principal
    return await simulation.simulate(session, payload)


@router.get("/automation/score-distribution")
async def automation_score_distribution(
    session: Session, principal: ViewerPrincipal
) -> dict[str, object]:
    """Candidate score spread, for the minimum-score setting to show against."""

    del principal
    return await stats.score_distribution(session)
