from datetime import timedelta

import bencodepy
import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.core.time import utc_now
from app.errors import AppError
from app.models.enums import MediaType
from app.services.torrent_validation import validate_torrent
from app.simple import automation
from app.simple.models import (
    ActivityLog,
    AutomationJob,
    AutomationPolicy,
    Download,
    DownloadCleanupState,
    DownloadState,
    LibraryMediaItem,
    MediaState,
    ReleaseCandidate,
    ReleaseSearch,
    SearchState,
)
from app.simple.schemas import AutomationPolicyUpdate, SimulationRequest
from app.simple.simulation import simulate
from app.simple.stats import collect_issues


def test_band_edges_and_override():
    rules = SimulationRequest(
        minimum_score=0.63, era_scores=[0.4, 0.45, 0.5, 0.55, 0.6], scarcity_discount=0.05
    )
    media = LibraryMediaItem(search_miss_count=2)
    for year, score in [
        (None, 0.63),
        (1999, 0.4),
        (2000, 0.45),
        (2010, 0.45),
        (2011, 0.5),
        (2016, 0.55),
        (2021, 0.6),
    ]:
        media.year = year
        assert automation.score_floor(rules, media) == score
    assert automation.score_floor(rules, media, 3) == 0.55
    media.minimum_score_override = 0.75
    assert automation.score_floor(rules, media, 10) == 0.75
    with pytest.raises(ValidationError):
        SimulationRequest(minimum_score=0.5, era_scores=[0.5])
    with pytest.raises(ValidationError):
        AutomationPolicyUpdate(scarcity_discount=0.2)


def test_range_needs_all_evidence_and_explicit_opt_in():
    policy = AutomationPolicy(minimum_score=0.6, minimum_seeders=1, site_ids=["avistaz"])
    context = automation.SeasonContext(completed_counts={1: 3})
    candidate = ReleaseCandidate(
        title="Series.S01E01-E03.720p",
        file_count=3,
        episode_coverage=["S01E01", "S01E02", "S01E03"],
        season_coverage=[1],
        reasons=["TMDB_ID_EXACT"],
        warnings=["TV_PACK_UNVERIFIED"],
        site_id="avistaz",
        score=0.7,
        seeders=1,
    )

    def select_it():
        return automation._choose_candidate(
            policy, [candidate], media_type=MediaType.TV, seasons=context
        )[0]

    assert select_it() is None
    policy.verify_episode_ranges = True
    assert select_it() is candidate
    for key, value in (
        ("file_count", 1),
        ("episode_coverage", ["S01E01", "S01E03"]),
        ("title", "Series.S01E01-E03.Sample"),
        ("season_coverage", [2]),
        ("warnings", ["ID_MISMATCH"]),
        ("warnings", ["PARTIAL_PACK"]),
        ("seeders", 0),
        ("score", 0.59),
    ):
        previous = getattr(candidate, key)
        setattr(candidate, key, value)
        assert select_it() is None
        setattr(candidate, key, previous)
    context.completed_counts.clear()
    assert select_it() is None


def test_range_requires_verified_video_files():
    def payload(names):
        return bencodepy.encode(
            {
                b"info": {
                    b"name": b"TV",
                    b"piece length": 16384,
                    b"pieces": b"x" * 20,
                    b"files": [{b"length": 50, b"path": [name]} for name in names],
                }
            }
        )

    first = b"TV.S01E01.mkv"
    assert validate_torrent(payload([first, b"TV.S01E02.mp4"]), expected_episodes=(1, 2))
    for second in (b"B.S01E01.mkv", b"B.S01E03.mp4", b"B.S01E02.srt", b"B.S02E02.mkv"):
        with pytest.raises(AppError):
            validate_torrent(payload([first, second]), expected_episodes=(1, 2))


async def test_replay_preserves_settings_and_never_queues(session_factory):
    async with session_factory() as session:
        await automation.update_policy(
            session,
            AutomationPolicyUpdate(
                minimum_score=0.6, era_scores=[0.4, 0.6, 0.5, 0.55, 0.6], verify_episode_ranges=True
            ),
        )
        policy = await automation.update_policy(
            session, AutomationPolicyUpdate(interval_minutes=70)
        )
        assert policy.verify_episode_ranges and policy.era_scores[1] == 0.6
        media = LibraryMediaItem(
            source_item_id="test",
            media_type=MediaType.MOVIE,
            title="Example",
            year=2003,
            state=MediaState.CANDIDATES,
            tmdb_id=3,
            next_search_at=utc_now() + timedelta(hours=3),
        )
        session.add(media)
        await session.flush()
        for days in (2, 1):
            search = ReleaseSearch(
                media_id=media.id,
                site_ids=["avistaz"],
                state=SearchState.SUCCEEDED,
                created_at=utc_now() - timedelta(days=days),
            )
            session.add(search)
            await session.flush()
            for i, score in enumerate((0.53 if days == 1 else 0.8, 0.99)):
                session.add(
                    ReleaseCandidate(
                        search_id=search.id,
                        site_id="avistaz",
                        torrent_id=str(i),
                        title="Example",
                        seeders=2,
                        score=score,
                        reasons=["TMDB_ID_EXACT"],
                        warnings=["ID_MISMATCH"] if i else [],
                    )
                )
        await session.commit()
        request = SimulationRequest(minimum_score=0.5)
        result = await simulate(session, request)
        assert (
            result["searched"] == result["eligible"] == result["proposed"] == result["cooling"] == 1
        )
        assert result["current"] == 0 and result["gained"] == 1
        assert not session.dirty and not session.new and policy.minimum_score == 0.6
        for model in (Download, AutomationJob):
            assert await session.scalar(select(func.count()).select_from(model)) == 0
        media.minimum_score_override = 0.7
        assert (await simulate(session, request))["proposed"] == 0
        media.library_confirmed_at = utc_now()
        assert (await simulate(session, request))["searched"] == 0


async def test_issues_hide_removed_and_confirmed_downloads(session_factory):
    async with session_factory() as session:
        media = LibraryMediaItem(source_item_id="a", title="Show", media_type=MediaType.TV)
        session.add(media)
        await session.flush()
        search = ReleaseSearch(media_id=media.id, site_ids=["avistaz"])
        session.add(search)
        await session.flush()
        candidate = ReleaseCandidate(
            search_id=search.id, site_id="avistaz", torrent_id="1", title="Daily", score=0.6
        )
        session.add(candidate)
        await session.flush()
        old = utc_now() - timedelta(days=4)
        download = Download(
            media_id=media.id,
            candidate_id=candidate.id,
            name="Show",
            state=DownloadState.COMPLETED,
            completed_at=old,
        )
        session.add_all([download, ActivityLog(event="AUTOMATION_SYNC_FAILED", message="private")])
        await session.commit()
        result = await collect_issues(session)
        assert result["items"][0]["kind"] == "pending"
        assert "private" not in str(result)
        media.library_confirmed_at = utc_now()
        assert not (await collect_issues(session))["items"]
        download.state = DownloadState.DOWNLOADING
        download.updated_at = old
        assert (await collect_issues(session))["items"][0]["kind"] == "stalled"
        download.cleanup_state = DownloadCleanupState.VANISHED
        assert not (await collect_issues(session))["items"]
