from __future__ import annotations

import logging
import os
import time
import uuid
from datetime import timedelta

from sqlalchemy.orm import Session

from app.cli.run_job import (
    JOBS,
    JobSpec,
    UnknownJobError,
    all_heartbeats_are_fresh,
    heartbeat_is_fresh,
    job_interval_seconds,
    main,
    run_job,
)
from app.core.advisory_locks import RUN_JOB_LOCK_CLASSID
from app.core.time import utcnow
from app.domain.users.models import User, UserSession


class _FakeResult:
    def __init__(self, value: bool) -> None:
        self.value = value

    def scalar(self) -> bool:
        return self.value


class _FakeSession:
    def __init__(self, *, execute_result: bool = True) -> None:
        self.committed = False
        self.rolled_back = False
        self.closed = False
        self.executed: list[tuple[str, dict[str, object] | None]] = []
        self.execute_result = execute_result

    def execute(self, statement, params=None) -> _FakeResult:
        self.executed.append((str(statement), params))
        return _FakeResult(self.execute_result)

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        self.closed = True


def test_run_job_dispatches_allow_listed_job(tmp_path) -> None:
    session = _FakeSession()
    calls: list[Session] = []

    def _job(db: Session) -> int:
        calls.append(db)
        return 4

    affected = run_job(
        "example",
        jobs={
            "example": JobSpec(
                name="example",
                owner="tests",
                cadence="manual",
                idempotency="test-only",
                run=_job,
            )
        },
        session_factory=lambda: session,  # type: ignore[return-value]
        heartbeat_dir=tmp_path,
    )

    assert affected == 4
    assert calls == [session]
    assert session.executed == [
        (
            "SELECT pg_try_advisory_xact_lock(CAST(:classid AS int4), "
            "CAST(hashtext(:job_name) AS int4))",
            {"classid": RUN_JOB_LOCK_CLASSID, "job_name": "example"},
        )
    ]
    assert session.committed is True
    assert session.rolled_back is False
    assert session.closed is True
    assert (tmp_path / "example").read_text(encoding="utf-8") == "ok\n"


def test_run_job_lock_namespace_collision_note_is_kept() -> None:
    from pathlib import Path

    source = Path(__file__).parents[1] / "app" / "cli" / "run_job.py"
    text = source.read_text(encoding="utf-8")

    assert "Class ID namespaces this feature" in text
    assert "collide" in text
    assert "run-job namespace" in text


def test_run_job_rejects_unknown_job() -> None:
    try:
        run_job("missing", jobs={}, session_factory=lambda: _FakeSession())  # type: ignore[return-value]
    except UnknownJobError as exc:
        assert "unknown job 'missing'" in str(exc)
    else:
        raise AssertionError("unknown job should raise UnknownJobError")


def test_run_job_main_returns_nonzero_for_unknown_job(capsys) -> None:
    exit_code = main(["missing"], jobs={}, session_factory=lambda: _FakeSession())  # type: ignore[return-value]

    assert exit_code == 2
    assert "unknown job 'missing'" in capsys.readouterr().err


def test_sourcing_alerts_evaluate_registered() -> None:
    spec = JOBS["sourcing-alerts-evaluate"]

    assert spec.name == "sourcing-alerts-evaluate"
    assert spec.owner == "backend/sourcing"
    assert spec.cadence == "every 15 minutes"
    assert "enabled, non-archived sourcing_alerts" in spec.idempotency
    assert "cooldown" in spec.idempotency


def test_session_purge_registered() -> None:
    spec = JOBS["session-purge"]

    assert spec.name == "session-purge"
    assert spec.owner == "backend/auth-security"
    assert spec.cadence == "hourly (configurable)"
    assert "expires_at" in spec.idempotency


def test_password_reset_purge_registered() -> None:
    spec = JOBS["password-reset-purge"]

    assert spec.name == "password-reset-purge"
    assert spec.owner == "backend/auth-security"
    assert spec.cadence == "hourly (configurable)"
    assert "older than 30 days" in spec.idempotency


def test_password_reset_purge_interval_reads_settings(monkeypatch) -> None:
    from app.core.config import settings

    settings.cache_clear()
    monkeypatch.setenv("PASSWORD_RESET_PURGE_INTERVAL_SECONDS", "7200")

    try:
        assert job_interval_seconds("password-reset-purge") == 7200
    finally:
        settings.cache_clear()


def test_session_purge_idempotent(db, tmp_path) -> None:
    user = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4()}@example.test",
        name="Session Purge",
        password_hash="hash",
    )
    now = utcnow()
    db.add(user)
    db.flush()
    db.add_all(
        [
            UserSession(
                token_hash="a" * 64,
                user_id=user.id,
                expires_at=now - timedelta(seconds=1),
            ),
            UserSession(
                token_hash="b" * 64,
                user_id=user.id,
                expires_at=now + timedelta(hours=1),
            ),
        ]
    )
    db.flush()

    first = run_job(
        "session-purge",
        session_factory=lambda: db,
        heartbeat_dir=tmp_path,
    )
    second = run_job(
        "session-purge",
        session_factory=lambda: db,
        heartbeat_dir=tmp_path,
    )

    remaining = db.query(UserSession).all()
    assert first == 1
    assert second == 0
    assert [row.token_hash for row in remaining] == ["b" * 64]
    assert (tmp_path / "session-purge").read_text(encoding="utf-8") == "ok\n"


def test_password_reset_purge_idempotent(db, tmp_path) -> None:
    from app.domain.users.models import PasswordResetRequest

    user = User(
        id=uuid.uuid4(),
        email=f"{uuid.uuid4()}@example.test",
        name="Password Reset Purge",
        password_hash="hash",
    )
    now = utcnow()
    db.add(user)
    db.flush()
    db.add_all(
        [
            PasswordResetRequest(
                id=uuid.uuid4(),
                user_id=user.id,
                email_hash="a" * 64,
                token_hmac="a" * 64,
                created_at=now - timedelta(days=31),
                expires_at=now - timedelta(days=31) + timedelta(hours=1),
            ),
            PasswordResetRequest(
                id=uuid.uuid4(),
                user_id=user.id,
                email_hash="b" * 64,
                token_hmac="b" * 64,
                created_at=now - timedelta(days=1),
                expires_at=now - timedelta(days=1) + timedelta(hours=1),
            ),
        ]
    )
    db.flush()

    first = run_job(
        "password-reset-purge",
        session_factory=lambda: db,
        heartbeat_dir=tmp_path,
    )
    second = run_job(
        "password-reset-purge",
        session_factory=lambda: db,
        heartbeat_dir=tmp_path,
    )

    remaining = db.query(PasswordResetRequest).all()
    assert first == 1
    assert second == 0
    assert [row.email_hash for row in remaining] == ["b" * 64]
    assert (tmp_path / "password-reset-purge").read_text(encoding="utf-8") == "ok\n"


def test_sourcing_alerts_evaluate_dispatches_to_module(monkeypatch, tmp_path) -> None:
    session = _FakeSession()
    calls: list[Session] = []

    def _evaluate_all_alerts(db: Session) -> int:
        calls.append(db)
        return 7

    monkeypatch.setattr(
        "app.domain.sourcing.alerts_evaluator.evaluate_all_alerts",
        _evaluate_all_alerts,
    )

    affected = run_job(
        "sourcing-alerts-evaluate",
        session_factory=lambda: session,  # type: ignore[return-value]
        heartbeat_dir=tmp_path,
    )

    assert affected == 7
    assert calls == [session]
    assert session.committed is True
    assert session.rolled_back is False
    assert session.closed is True
    assert (tmp_path / "sourcing-alerts-evaluate").exists()


def test_run_job_skips_when_advisory_lock_denied(caplog, tmp_path) -> None:
    session = _FakeSession(execute_result=False)
    calls: list[Session] = []

    def _job(db: Session) -> int:
        calls.append(db)
        return 4

    with caplog.at_level(logging.INFO, logger="app.cli.run_job"):
        affected = run_job(
            "example",
            jobs={
                "example": JobSpec(
                    name="example",
                    owner="tests",
                    cadence="manual",
                    idempotency="test-only",
                    run=_job,
                )
            },
            session_factory=lambda: session,  # type: ignore[return-value]
            heartbeat_dir=tmp_path,
        )

    assert affected == 0
    assert calls == []
    assert session.committed is False
    assert session.rolled_back is True
    assert session.closed is True
    assert (tmp_path / "example").read_text(encoding="utf-8") == "ok\n"
    assert "job=example status=skipped reason=lock_denied" in caplog.text


def test_lock_denied_writes_sentinel_heartbeat(tmp_path) -> None:
    session = _FakeSession(execute_result=False)
    calls: list[Session] = []
    heartbeat_path = tmp_path / "example"
    heartbeat_path.write_text("stale\n", encoding="utf-8")
    stale_mtime = time.time() - 120
    os.utime(heartbeat_path, (stale_mtime, stale_mtime))

    def _job(db: Session) -> int:
        calls.append(db)
        return 4

    affected = run_job(
        "example",
        jobs={
            "example": JobSpec(
                name="example",
                owner="tests",
                cadence="manual",
                idempotency="test-only",
                run=_job,
            )
        },
        session_factory=lambda: session,  # type: ignore[return-value]
        heartbeat_dir=tmp_path,
    )

    assert affected == 0
    assert calls == []
    assert session.committed is False
    assert session.rolled_back is True
    assert session.closed is True
    assert heartbeat_path.read_text(encoding="utf-8") == "ok\n"
    assert heartbeat_path.stat().st_mtime > stale_mtime


def test_healthcheck_detects_missing_or_stale_heartbeat(monkeypatch, tmp_path) -> None:
    from app.core.config import settings

    settings.cache_clear()
    monkeypatch.setenv("SESSION_PURGE_INTERVAL_SECONDS", "3600")
    jobs = {
        "example": JobSpec(
            name="example",
            owner="tests",
            cadence="manual",
            idempotency="test-only",
            run=lambda db: 0,
            interval_setting="SESSION_PURGE_INTERVAL_SECONDS",
        )
    }

    try:
        assert (
            heartbeat_is_fresh(
                "example",
                jobs=jobs,
                heartbeat_dir=tmp_path,
                max_age_seconds=60,
            )
            is False
        )

        heartbeat_path = tmp_path / "example"
        heartbeat_path.write_text("ok\n", encoding="utf-8")
        stale_mtime = time.time() - 120
        os.utime(heartbeat_path, (stale_mtime, stale_mtime))

        assert (
            heartbeat_is_fresh(
                "example",
                jobs=jobs,
                heartbeat_dir=tmp_path,
                max_age_seconds=60,
            )
            is False
        )
    finally:
        settings.cache_clear()


def test_all_heartbeats_check_loads_settings_once_for_multiple_jobs(
    monkeypatch, tmp_path
) -> None:
    from app.core.config import settings

    settings.cache_clear()
    monkeypatch.setenv("SESSION_PURGE_INTERVAL_SECONDS", "3600")
    monkeypatch.setenv("PASSWORD_RESET_PURGE_INTERVAL_SECONDS", "3600")
    jobs = {
        "session": JobSpec(
            name="session",
            owner="tests",
            cadence="manual",
            idempotency="test-only",
            run=lambda db: 0,
            interval_setting="SESSION_PURGE_INTERVAL_SECONDS",
        ),
        "reset": JobSpec(
            name="reset",
            owner="tests",
            cadence="manual",
            idempotency="test-only",
            run=lambda db: 0,
            interval_setting="PASSWORD_RESET_PURGE_INTERVAL_SECONDS",
        ),
    }

    try:
        for job_name in ("session", "reset"):
            (tmp_path / job_name).write_text("ok\n", encoding="utf-8")

        assert all_heartbeats_are_fresh(
            ["session", "reset"],
            jobs=jobs,
            heartbeat_dir=tmp_path,
            max_age_seconds=60,
        )

        stale_mtime = time.time() - 120
        os.utime(tmp_path / "reset", (stale_mtime, stale_mtime))

        assert (
            all_heartbeats_are_fresh(
                ["session", "reset"],
                jobs=jobs,
                heartbeat_dir=tmp_path,
                max_age_seconds=60,
            )
            is False
        )
    finally:
        settings.cache_clear()


def test_main_check_all_heartbeats_reports_combined_failure(
    monkeypatch, tmp_path, capsys
) -> None:
    from app.core.config import settings

    settings.cache_clear()
    monkeypatch.setenv("SESSION_PURGE_INTERVAL_SECONDS", "3600")
    jobs = {
        "example": JobSpec(
            name="example",
            owner="tests",
            cadence="manual",
            idempotency="test-only",
            run=lambda db: 0,
            interval_setting="SESSION_PURGE_INTERVAL_SECONDS",
        )
    }

    try:
        exit_code = main(
            [
                "--check-all-heartbeats",
                "example",
                "--heartbeat-max-age-seconds",
                "60",
            ],
            jobs=jobs,
            session_factory=lambda: _FakeSession(),  # type: ignore[return-value]
            heartbeat_dir=tmp_path,
        )
    finally:
        settings.cache_clear()

    assert exit_code == 1
    assert "jobs=example status=unhealthy reason=heartbeat" in capsys.readouterr().err


def test_print_dispatch_registered() -> None:
    spec = JOBS["print-dispatch"]

    assert spec.name == "print-dispatch"
    assert spec.owner == "backend/printing"
    assert spec.cadence == "every 60 seconds"
    assert "PRINT_HOST is empty" in spec.idempotency
    assert spec.interval_setting is None


def test_print_job_reconcile_registered() -> None:
    spec = JOBS["print-job-reconcile"]

    assert spec.name == "print-job-reconcile"
    assert spec.owner == "backend/printing"
    assert spec.cadence == "every 5 minutes"
    assert "'sent'" in spec.idempotency
    assert spec.interval_setting is None


def test_print_dispatch_is_a_noop_when_print_host_is_empty(monkeypatch, tmp_path) -> None:
    # The shipped prod default is PRINT_HOST="" (printing disabled until a
    # human wires the VPS tunnel). The sidecar loop must not touch the queue.
    from app.core.config import settings

    session = _FakeSession()
    calls: list[Session] = []

    def _dispatch_queued_batch(db: Session, **_kwargs: object) -> int:
        calls.append(db)
        return 5

    monkeypatch.setattr(
        "app.domain.printing.print_service.dispatch_queued_batch",
        _dispatch_queued_batch,
    )
    monkeypatch.setattr(settings(), "PRINT_HOST", "", raising=False)

    affected = run_job(
        "print-dispatch",
        session_factory=lambda: session,  # type: ignore[return-value]
        heartbeat_dir=tmp_path,
    )

    assert affected == 0
    assert calls == []
    # Still a clean run: the loop keeps its heartbeat so the sidecar's
    # healthcheck stays green while printing is disabled.
    assert session.committed is True
    assert session.rolled_back is False
    assert (tmp_path / "print-dispatch").exists()


def test_print_dispatch_dispatches_when_print_host_is_set(monkeypatch, tmp_path) -> None:
    from app.core.config import settings

    session = _FakeSession()
    calls: list[Session] = []

    def _dispatch_queued_batch(db: Session, **_kwargs: object) -> int:
        calls.append(db)
        return 5

    monkeypatch.setattr(
        "app.domain.printing.print_service.dispatch_queued_batch",
        _dispatch_queued_batch,
    )
    monkeypatch.setattr(settings(), "PRINT_HOST", "172.28.0.1", raising=False)

    affected = run_job(
        "print-dispatch",
        session_factory=lambda: session,  # type: ignore[return-value]
        heartbeat_dir=tmp_path,
    )

    assert affected == 5
    assert calls == [session]
    assert session.committed is True
    assert session.closed is True


def test_print_job_reconcile_runs_even_when_print_host_is_empty(
    monkeypatch, tmp_path
) -> None:
    # Reconciliation is pure DB bookkeeping: disabling printing must not strand
    # jobs left in 'sent', so this job is deliberately NOT gated on PRINT_HOST.
    from app.core.config import settings

    session = _FakeSession()
    calls: list[Session] = []

    def _reconcile_stale_print_jobs(db: Session, **_kwargs: object) -> int:
        calls.append(db)
        return 3

    monkeypatch.setattr(
        "app.domain.printing.print_service.reconcile_stale_print_jobs",
        _reconcile_stale_print_jobs,
    )
    monkeypatch.setattr(settings(), "PRINT_HOST", "", raising=False)

    affected = run_job(
        "print-job-reconcile",
        session_factory=lambda: session,  # type: ignore[return-value]
        heartbeat_dir=tmp_path,
    )

    assert affected == 3
    assert calls == [session]
    assert (tmp_path / "print-job-reconcile").exists()


def test_the_job_runner_never_logs_request_urls(monkeypatch):
    """httpx logs each request URL at INFO and Mouser's key is in the query
    string; `main` must leave those loggers at WARNING or above."""
    import logging

    from app.cli import run_job

    for name in run_job.QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    run_job.main(["--help"])
    for name in run_job.QUIET_LOGGERS:
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING, name


def test_interval_less_scheduled_job_is_checked_by_heartbeat_age(tmp_path) -> None:
    """#932: a scheduled job with no `interval_setting` (a compose sleep
    loop: `sourcing-cache-sweep`, `print-dispatch`, …) cannot be turned
    off, so its heartbeat is judged by age alone instead of raising."""
    jobs = {
        "loop": JobSpec(
            name="loop",
            owner="tests",
            cadence="hourly",
            idempotency="test-only",
            run=lambda db: 0,
        )
    }
    check = dict(jobs=jobs, heartbeat_dir=tmp_path, max_age_seconds=60)

    assert heartbeat_is_fresh("loop", **check) is False

    heartbeat_path = tmp_path / "loop"
    heartbeat_path.write_text("ok\n", encoding="utf-8")
    assert heartbeat_is_fresh("loop", **check) is True

    stale_mtime = time.time() - 120
    os.utime(heartbeat_path, (stale_mtime, stale_mtime))
    assert heartbeat_is_fresh("loop", **check) is False


def test_all_heartbeats_over_the_whole_registry_answers(tmp_path) -> None:
    """#932: a monitor iterating `list(JOBS)` gets a bool, not a raise."""
    interval_less = [
        name
        for name, job in JOBS.items()
        if job.interval_setting is None and not job.takes_options
    ]
    assert "sourcing-cache-sweep" in interval_less

    assert all_heartbeats_are_fresh(list(JOBS), heartbeat_dir=tmp_path) is False

    for name in JOBS:
        (tmp_path / name).write_text("ok\n", encoding="utf-8")
    assert all_heartbeats_are_fresh(list(JOBS), heartbeat_dir=tmp_path) is True
