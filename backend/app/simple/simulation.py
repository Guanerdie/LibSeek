"""Read-only replay. One recent search per title, with no adapter or job side effects."""

from collections import Counter, defaultdict
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utc_now
from app.errors import AppError
from app.services.variety import is_variety
from app.simple import automation
from app.simple.automation_coverage import existing_download_coverage
from app.simple.models import (
    AutomationPolicy,
    Episode,
    EpisodeState,
    LibraryMediaItem,
    MediaSeason,
    MediaState,
    ReleaseCandidate,
    ReleaseSearch,
    SearchState,
)
from app.simple.schemas import SimulationRequest
from app.simple.stats import _as_utc


async def simulate(session: AsyncSession, draft: SimulationRequest) -> dict[str, object]:
    policy = await session.get(AutomationPolicy, "default")
    if not policy:
        raise AppError("NO_POLICY", "请先加载自动化策略", status_code=409)
    now = utc_now()
    rank = func.row_number().over(
        partition_by=ReleaseSearch.media_id,
        order_by=(ReleaseSearch.created_at.desc(), ReleaseSearch.id.desc()),
    )
    recent = (
        select(
            ReleaseSearch.id,
            ReleaseSearch.media_id,
            ReleaseSearch.created_at,
            rank.label("rank"),
        )
        .where(
            ReleaseSearch.created_at >= now - timedelta(days=draft.window_days),
            ReleaseSearch.state == SearchState.SUCCEEDED,
        )
        .subquery()
    )
    query = (
        select(LibraryMediaItem, recent.c.id)
        .join(recent, recent.c.media_id == LibraryMediaItem.id)
        .where(
            recent.c.rank == 1,
            LibraryMediaItem.media_type.in_(policy.media_types),
            LibraryMediaItem.library_confirmed_at.is_(None),
            LibraryMediaItem.state.in_(
                [MediaState.READY, MediaState.CANDIDATES, MediaState.NEEDS_ATTENTION]
            ),
        )
        .order_by(recent.c.created_at.desc(), recent.c.id)
    )
    if not policy.auto_identify:
        query = query.where(LibraryMediaItem.tmdb_id.is_not(None))
    rows = [
        (media, sid)
        for media, sid in await session.execute(query)
        if automation._media_in_policy_scope(policy, media)
    ]
    if len(rows) > 500:
        raise AppError("SIMULATION_LIMIT", "超过 500 部，请缩短时间窗口", status_code=422)
    ids = [m.id for m, _ in rows]
    candidates: dict[str, list[ReleaseCandidate]] = defaultdict(list)
    releases = await session.scalars(
        select(ReleaseCandidate)
        .where(
            ReleaseCandidate.search_id.in_([sid for _, sid in rows]),
            ReleaseCandidate.site_id.in_(policy.site_ids),
        )
        .limit(20001)
    )
    for index, candidate in enumerate(releases):
        if index == 20000:
            raise AppError("SIMULATION_LIMIT", "候选超过两万条，请缩短时间窗口", status_code=422)
        candidates[candidate.search_id].append(candidate)
    seasons: dict[str, list[MediaSeason]] = defaultdict(list)
    for season in await session.scalars(select(MediaSeason).where(MediaSeason.media_id.in_(ids))):
        seasons[season.media_id].append(season)
    missing: dict[str, set[int]] = defaultdict(set)
    for mid, number in await session.execute(
        select(Episode.media_id, Episode.season_number)
        .where(
            Episode.media_id.in_(ids),
            Episode.state == EpisodeState.MISSING,
        )
        .distinct()
    ):
        missing[mid].add(number)
    coverage = await existing_download_coverage(session, [m for m, _ in rows])
    counts: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    details = []
    for media, sid in rows:
        covered = coverage.get(media.id)
        if covered and covered.skip:
            counts["covered"] += 1
            continue
        pool, _ = await automation._exclude_covered_candidates(session, candidates[sid], covered)
        context = automation.season_context(seasons[media.id], frozenset(missing[media.id]))
        counts["searched"] += 1
        counts["with_results"] += bool(pool)
        if media.next_search_at and _as_utc(media.next_search_at) > now:
            counts["cooling"] += 1
        scores: dict[bool, list[float]] = {}
        for verify in {policy.verify_episode_ranges, draft.verify_episode_ranges}:
            accepted: list[float] = []
            _, rejected = automation._choose_candidate(
                policy,
                pool,
                media_type=media.media_type,
                seasons=context,
                variety=is_variety(media.genre_ids),
                latest_episode_window=policy.variety_recent_episodes,
                require_known_size=not policy.dry_run and policy.daily_download_bytes is not None,
                minimum_score=0,
                preview_scores=accepted,
                verify_ranges=verify,
            )
            scores[verify] = accepted
            if verify == draft.verify_episode_ranges and not accepted:
                blockers: set[str] = set()
                for rejection in rejected:
                    labels = rejection["reasons"]
                    if isinstance(labels, list):
                        blockers.update(str(reason) for reason in labels)
                reasons.update(blockers)
        before = max(scores[policy.verify_episode_ranges], default=-1)
        after = max(scores[draft.verify_episode_ranges], default=-1)
        threshold = automation.score_floor(draft, media)
        current = before >= automation.score_floor(policy, media)
        proposed = after >= threshold
        counts["eligible"] += after >= 0
        counts["current"] += current
        counts["proposed"] += proposed
        counts["gained"] += proposed and not current
        counts["lost"] += current and not proposed
        if after >= 0 and not proposed:
            reasons["仅评分不足"] += 1
        if current != proposed or after >= 0:
            details.append(
                dict(
                    media_id=media.id,
                    title=media.title,
                    year=media.year,
                    threshold=threshold,
                    best_score=after if after >= 0 else None,
                    current=current,
                    proposed=proposed,
                    override=media.minimum_score_override is not None,
                )
            )
    return {
        "generated_at": now,
        "window_days": draft.window_days,
        **{
            key: counts[key]
            for key in (
                "searched",
                "covered",
                "cooling",
                "with_results",
                "eligible",
                "current",
                "proposed",
                "gained",
                "lost",
            )
        },
        "reasons": dict(reasons.most_common(8)),
        "items": details,
    }
