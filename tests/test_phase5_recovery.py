from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from pipeline.core.enums import JobState
from pipeline.models.entities import Channel, Job, Project
from pipeline.queue import manager
from pipeline.storage.db import Base


@pytest.mark.parametrize(
    "attempts, retryable, expected",
    [
        (2, True, JobState.QUEUED),
        (3, True, JobState.FAILED),
        (1, False, JobState.FAILED),
    ],
    ids=["one-attempt-left", "exhausted", "non-retryable"],
)
def test_restart_recovery(tmp_path, monkeypatch, attempts, retryable, expected):
    # Recovery scans every unfinished job. Keep it away from the user's workspace.
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(manager, "SessionLocal", sessions)
    monkeypatch.setattr(manager.settings, "aivatar_requeue_interrupted_jobs", True)
    runner = manager.JobManager()
    dispatched = []
    monkeypatch.setattr(runner, "_dispatch", dispatched.append)

    with sessions.begin() as db:
        db.add(Job(
            id="scene-3",
            kind="presenter_scene",
            state=JobState.RUNNING.value,
            attempts=attempts,
            max_attempts=3,
            retryable=retryable,
            started_at=datetime.now(timezone.utc),
        ))

    result = runner.recover_interrupted()

    with sessions() as db:
        job = db.get(Job, "scene-3")
        assert job.state == expected.value
        assert job.attempts == attempts
        if expected == JobState.QUEUED:
            assert dispatched == ["scene-3"]
            assert job.resume_count == 1
            assert job.started_at is None
            assert result == {"requeued": 1, "failed": 0, "submitted": 1}
        else:
            assert dispatched == []
            assert job.finished_at is not None
            assert result == {"requeued": 0, "failed": 1, "submitted": 0}

    engine.dispose()


def test_studio_retry_approval_is_consumed_before_restart(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'retry.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(manager, "SessionLocal", sessions)
    monkeypatch.setattr(manager.settings, "aivatar_requeue_interrupted_jobs", True)
    monkeypatch.setattr(manager.settings, "aivatar_job_max_attempts", 3)
    runner = manager.JobManager()
    monkeypatch.setattr(runner, "_submit", lambda job_id: None)
    with sessions.begin() as db:
        db.add(Project(id="movie", channel=Channel(name="Studio"), name="Retry", script="Lake"))

    attempts = []

    def record_attempt(db, project, *, progress, job, retry_failed):
        attempts.append(retry_failed)
        # Leave the first attempt running to simulate a process interruption.
        if len(attempts) == 2:
            raise RuntimeError("Confirmed provider failure")

    monkeypatch.setattr(manager, "run_production", record_attempt)
    job_id = runner.enqueue_studio_render("movie")
    runner._dispatch(job_id, direct=True)
    assert runner.recover_interrupted()["requeued"] == 1
    runner._dispatch(job_id, direct=True)
    assert runner.retry(job_id)
    runner._dispatch(job_id, direct=True)
    assert attempts == [True, False, True]
    engine.dispose()
