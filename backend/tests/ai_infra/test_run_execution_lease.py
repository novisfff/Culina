from __future__ import annotations

from datetime import timedelta
import importlib.util

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.utils import utcnow
from app.models.domain import AIAgentRun
from tests.ai_infra.test_ai_timeline_service import make_db, create_message
from app.services.ai_timeline import AITimelineService


@pytest.fixture
def db():
    session = make_db()
    try:
        yield session
    finally:
        session.close()
        session.get_bind().dispose()


def api():
    from app.services.ai_operations import execution_lease
    return execution_lease


def claim(db):
    return api().claim_execution(db, family_id='family-service', run_id='run-service')


def test_execution_lease_support_exists():
    assert importlib.util.find_spec('app.services.ai_operations.execution_lease') is not None


def test_only_one_worker_can_claim_a_run(db):
    lease = claim(db)
    db.commit()
    assert lease.fencing_token == 1
    with pytest.raises(api().ExecutionLeaseLost):
        claim(db)
    db.rollback()


def test_claim_rejects_other_family(db):
    with pytest.raises(LookupError):
        api().claim_execution(db, family_id='other-family', run_id='run-service')


def test_heartbeat_never_revives_an_expired_lease(db):
    lease = claim(db)
    db.commit()
    from app.models.domain import AIRunExecutionLease
    row = db.get(AIRunExecutionLease, lease.run_id)
    row.lease_until = utcnow() - timedelta(seconds=1)
    db.commit()
    assert api().renew_execution(db, lease) is False
    db.rollback()
    with pytest.raises(api().ExecutionLeaseLost):
        claim(db)


def test_renew_and_release_use_exact_owner_and_generation(db):
    from dataclasses import replace
    lease = claim(db)
    db.commit()
    wrong = replace(lease, worker_id='different-worker')
    assert api().renew_execution(db, wrong) is False
    db.rollback()
    api().release_execution(db, wrong)
    db.commit()
    assert api().renew_execution(db, lease) is True
    db.commit()
    api().release_execution(db, lease)
    db.commit()
    assert api().renew_execution(db, lease) is False


def test_stale_worker_cannot_flush_domain_changes(db):
    from app.models.domain import AIRunExecutionLease, Family
    lease = claim(db)
    db.commit()
    row = db.get(AIRunExecutionLease, lease.run_id)
    row.fencing_token += 1
    row.worker_id = None
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()
    try:
        family = db.get(Family, 'family-service')
        family.name = 'must-not-be-written'
        with pytest.raises(api().ExecutionLeaseLost):
            db.commit()
        db.rollback()
        assert db.get(Family, 'family-service').name == '服务家庭'
    finally:
        fence.remove()


def test_stale_worker_cannot_execute_bulk_dml_or_take_business_lock(db):
    from app.models.domain import AIRunExecutionLease
    lease = claim(db)
    db.commit()
    db.get(AIRunExecutionLease, lease.run_id).lease_until = utcnow() - timedelta(seconds=1)
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()
    try:
        with pytest.raises(api().ExecutionLeaseLost):
            db.execute(update(AIAgentRun).where(AIAgentRun.id == lease.run_id).values(status='completed'))
        db.rollback()
        with pytest.raises(api().ExecutionLeaseLost):
            db.scalar(select(AIAgentRun).where(AIAgentRun.id == lease.run_id).with_for_update())
        db.rollback()
    finally:
        fence.remove()
    assert db.get(AIAgentRun, lease.run_id).status == 'running'


def test_stale_worker_cannot_append_visible_timeline(db):
    from app.models.domain import AIRunExecutionLease, AIMessage
    service = AITimelineService(db)
    message_id = create_message(service, db)
    lease = claim(db)
    db.commit()
    db.get(AIRunExecutionLease, lease.run_id).fencing_token += 1
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()
    try:
        with pytest.raises(api().ExecutionLeaseLost):
            service.append_text_delta(family_id='family-service', conversation_id='conversation-service', message_id=message_id, run_id=lease.run_id, part_id='late', delta='late', created_by='user-service')
        db.rollback()
    finally:
        fence.remove()
    assert db.get(AIMessage, message_id).content == ''


def test_stale_suspended_state_writer_is_fenced(db):
    from app.ai.harness.workspace_state import persist_suspended_run_state
    from app.models.domain import AIAgentRun, AIRunExecutionLease
    lease = claim(db)
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()
    try:
        db.get(AIRunExecutionLease, lease.run_id).fencing_token += 1
        db.commit()
        with pytest.raises(api().ExecutionLeaseLost):
            persist_suspended_run_state(
                db,
                family_id="family-service",
                run_id=lease.run_id,
                state={"status": "completed"},
                next_node="approval_interrupt",
            )
        db.rollback()
    finally:
        fence.remove()
    run = db.get(AIAgentRun, lease.run_id)
    assert run is not None
    assert "workflowState" not in (run.execution_state or {})


def test_provider_guard_is_per_invocation_including_nested_dispatch(db):
    from app.ai.runtime.execution_guard import GuardedChatProvider, check_dispatch_guard
    calls = []

    class Provider:
        def generate(self, *, user):
            check_dispatch_guard()
            calls.append(user)
            return user

    shared = Provider()
    guarded = GuardedChatProvider(shared, lambda: (_ for _ in ()).throw(api().ExecutionLeaseLost()))
    with pytest.raises(api().ExecutionLeaseLost):
        guarded.generate(user='stale')
    assert shared.generate(user='unrelated') == 'unrelated'
    assert calls == ['unrelated']


def test_provider_scope_marks_uncertainty_before_dispatch(db):
    from app.services.ai_operations.execution_scope import RunExecutionScope
    from app.models.domain import AIRunExecutionLease
    scope = RunExecutionScope(db, family_id='family-service', run_id='run-service')
    scope.start()
    try:
        scope.before_dispatch()
        row = db.get(AIRunExecutionLease, 'run-service')
        assert row.provider_started is True
        assert not db.dirty
    finally:
        scope.close()


def test_independent_block_persistence_cannot_bypass_stale_fence(db):
    from app.models.domain import AIRunExecutionLease
    from app.services.ai_operations.run_blocking import persist_run_auto_execution_blocked_after_rollback
    mid = create_message(AITimelineService(db), db)
    db.get(AIAgentRun, 'run-service').message_id = mid
    db.commit()
    lease = claim(db)
    db.commit()
    db.get(AIRunExecutionLease, lease.run_id).fencing_token += 1
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()
    try:
        assert persist_run_auto_execution_blocked_after_rollback(db, family_id=lease.family_id, run_id=lease.run_id) is False
    finally:
        fence.remove()
    db.expire_all()
    assert db.get(AIAgentRun, lease.run_id).status == 'running'


def test_old_initial_worker_cannot_claim_a_released_later_phase(db):
    lease = claim(db)
    db.commit()
    api().release_execution(db, lease)
    db.get(AIAgentRun, lease.run_id).status = 'waiting_input'
    db.commit()
    with pytest.raises(api().ExecutionLeaseLost):
        claim(db)


def test_resume_claim_requires_exact_token_and_increments_generation(db):
    lease = claim(db)
    db.commit()
    api().release_execution(db, lease)
    run = db.get(AIAgentRun, lease.run_id)
    run.status = 'waiting_input'
    run.context_summary = {'_streamResumeClaim': {'token': 'new-phase'}}
    db.commit()
    with pytest.raises(api().ExecutionLeaseLost):
        api().claim_execution(db, family_id=lease.family_id, run_id=lease.run_id, resume_token='old-phase')
    db.rollback()
    current = api().claim_execution(db, family_id=lease.family_id, run_id=lease.run_id, resume_token='new-phase')
    db.commit()
    assert current.fencing_token == lease.fencing_token + 1
    assert api().renew_execution(db, lease) is False


def test_live_execution_cannot_leave_a_new_resume_claim(db):
    from app.services.ai_contracts.errors import AIConflictError
    from app.ai.workflows.runner_support.human_input_resume_claim import claim_stream_resume
    lease = claim(db)
    run = db.get(AIAgentRun, lease.run_id)
    run.status = 'waiting_approval'
    db.commit()
    with pytest.raises(AIConflictError):
        claim_stream_resume(db, run=run, kind='approval', request_id='approval', user_id='user-service')
    db.rollback()
    assert '_streamResumeClaim' not in db.get(AIAgentRun, lease.run_id).context_summary


@pytest.mark.parametrize('settings', [
    {'ai_run_heartbeat_seconds': 0},
    {'ai_run_recovery_interval_seconds': 0},
    {'ai_run_lease_seconds': 44, 'ai_run_heartbeat_seconds': 15},
])
def test_invalid_lease_timing_is_rejected(settings):
    from app.core.config import Settings
    with pytest.raises(ValueError):
        Settings(_env_file=None, **settings)


def test_shared_sqlite_suspended_state_read_cannot_rollback_worker_transaction(db):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app.ai.harness.workspace_state import load_suspended_run_state
    from app.models.domain import Family
    lease = claim(db)
    db.commit()
    started, finished = Event(), Event()
    fence = api().ExecutionFence(db, lease)
    fence.install()

    def read_state():
        started.set()
        with api().shared_sqlite_lock(db):
            with Session(db.get_bind()) as read_db:
                load_suspended_run_state(
                    read_db,
                    family_id="family-service",
                    conversation_id="conversation-service",
                    run_id=lease.run_id,
                )
        finished.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            db.get(Family, 'family-service').name = 'must-survive-checkpoint-read'
            db.flush()
            future = pool.submit(read_state)
            assert started.wait(timeout=2)
            assert not finished.wait(timeout=0.05)
            db.commit()
            future.result(timeout=2)
        finally:
            db.rollback()
            fence.remove()
    db.expire_all()
    assert db.get(Family, 'family-service').name == 'must-survive-checkpoint-read'


@pytest.mark.parametrize('module', [
    'app.services.ai_operations.execution_lease',
    'app.services.ai_operations.execution_scope',
    'app.services.ai_operations.execution_worker',
])
def test_execution_modules_import_without_prior_ai_initialization(module):
    from pathlib import Path
    import subprocess
    import sys
    result = subprocess.run(
        [sys.executable, '-c', f'import {module}'],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_execution_fence_reuses_lock_within_short_transaction_and_rechecks_after_commit(db):
    from sqlalchemy import event

    service = AITimelineService(db)
    message_id = create_message(service, db)
    lease = claim(db)
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()

    lease_queries: list[str] = []

    def count_lease_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "ai_run_execution_leases" in statement:
            lease_queries.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count_lease_queries)
    try:
        # One transaction performing two FOR UPDATE locks, two flushes, and commit
        # should execute only ONE fence lease check rather than 7-8.
        service.append_text_delta(
            family_id="family-service",
            conversation_id="conversation-service",
            message_id=message_id,
            run_id=lease.run_id,
            part_id="part-1",
            delta="hello",
            created_by="user-service",
        )
        db.commit()
        assert len(lease_queries) == 1

        # Next transaction must acquire a fresh DB fence check.
        service.append_text_delta(
            family_id="family-service",
            conversation_id="conversation-service",
            message_id=message_id,
            run_id=lease.run_id,
            part_id="part-1",
            delta=" world",
            created_by="user-service",
        )
        db.commit()
        assert len(lease_queries) == 2
    finally:
        event.remove(engine, "before_cursor_execute", count_lease_queries)
        fence.remove()


def test_execution_fence_rechecks_after_savepoint_end(db):
    from sqlalchemy import event
    from app.models.domain import Family

    lease = claim(db)
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()

    lease_queries: list[str] = []

    def count_lease_queries(_conn, _cursor, statement, _parameters, _context, _executemany):
        if "ai_run_execution_leases" in statement:
            lease_queries.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count_lease_queries)
    try:
        with db.begin_nested():
            family = db.get(Family, "family-service")
            family.name = "inside-savepoint"
            db.flush()
        assert len(lease_queries) == 1
        # After nested SAVEPOINT ends, outer write must re-lock lease row.
        family = db.get(Family, "family-service")
        family.name = "after-savepoint"
        db.commit()
        assert len(lease_queries) == 2
    finally:
        event.remove(engine, "before_cursor_execute", count_lease_queries)
        fence.remove()


def test_execution_fence_forces_recheck_before_commit_on_long_transaction(db):
    from app.models.domain import AIRunExecutionLease, Family

    lease = claim(db)
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()
    try:
        family = db.get(Family, "family-service")
        family.name = "overlong-tx"
        db.flush()
        # Simulate lease stolen/expired while transaction lingered beyond recheck threshold.
        db.connection().execute(
            update(AIRunExecutionLease)
            .where(AIRunExecutionLease.run_id == lease.run_id)
            .values(fencing_token=lease.fencing_token + 1)
        )
        fence._tx_checked_monotonic -= api()._FENCE_COMMIT_RECHECK_AFTER_SECONDS + 1.0
        with pytest.raises(api().ExecutionLeaseLost):
            db.commit()
        db.rollback()
    finally:
        fence.remove()


def test_execution_fence_rechecks_after_slow_final_implicit_flush_before_commit(db):
    from sqlalchemy import event
    from app.models.domain import AIRunExecutionLease, Family

    lease = claim(db)
    db.commit()
    fence = api().ExecutionFence(db, lease)
    fence.install()

    def simulate_slow_final_flush(session, _flush_context):
        # Simulate the implicit flush inside Session.commit() waiting on a lock
        # until after lease expiry / takeover (after before_commit already ran).
        session.connection().execute(
            update(AIRunExecutionLease)
            .where(AIRunExecutionLease.run_id == lease.run_id)
            .values(fencing_token=lease.fencing_token + 1)
        )
        fence._tx_checked_monotonic -= api()._FENCE_COMMIT_RECHECK_AFTER_SECONDS + 1.0

    try:
        # Acquire a fresh, valid latch before commit() so before_commit skips DB recheck.
        fence.check(force=True)
        family = db.get(Family, "family-service")
        family.name = "slow-final-flush"
        event.listen(db, "after_flush", simulate_slow_final_flush)
        try:
            with pytest.raises(api().ExecutionLeaseLost):
                db.commit()
        finally:
            event.remove(db, "after_flush", simulate_slow_final_flush)
        db.rollback()
    finally:
        fence.remove()


def test_execution_fence_does_not_credit_lock_wait_time_to_remaining_lease(db, monkeypatch):
    lease_mod = api()
    lease = claim(db)
    db.commit()
    fence = lease_mod.ExecutionFence(db, lease)
    fence.install()
    base_now = utcnow()
    stale_statement_start = base_now
    expired_after_wait = base_now + timedelta(seconds=3)
    lease_until = base_now + timedelta(seconds=2)

    clock_ticks = iter([100.0, 103.0, 103.0])
    monkeypatch.setattr(lease_mod, "perf_counter", lambda: next(clock_ticks))
    monkeypatch.setattr(
        lease_mod,
        "_select_owned_lease_with_now",
        lambda _db, _lease, nowait=False: (lease_until, stale_statement_start),
    )
    monkeypatch.setattr(lease_mod, "database_now", lambda _db: expired_after_wait)
    try:
        with pytest.raises(lease_mod.ExecutionLeaseLost):
            fence.check(force=True)
    finally:
        fence.remove()


def test_shared_heartbeat_manager_renews_multiple_leases_in_single_thread(tmp_path):
    from sqlalchemy import create_engine
    from app.db.base import Base
    from app.models.domain import AIConversation, AIRunExecutionLease, Family, Membership, User
    from app.services.ai_operations.execution_scope import RunHeartbeatManager

    engine = create_engine(f"sqlite:///{tmp_path / 'heartbeat.db'}", future=True)
    Base.metadata.create_all(engine)
    manager = RunHeartbeatManager()
    try:
        with Session(bind=engine) as session:
            session.add(User(id="u-hb", username="u-hb", display_name="HB"))
            session.add(Family(id="f-hb", name="HB Family"))
            session.add(Membership(id="m-hb", user_id="u-hb", family_id="f-hb", role="owner", status="active"))
            session.add(AIConversation(id="c-hb", family_id="f-hb", owner_user_id="u-hb", title="HB", prompt="hi", response="", summary=""))
            session.add(AIAgentRun(id="r-hb-1", family_id="f-hb", conversation_id="c-hb", agent_key="workspace_orchestrator", feature_key="ai_chat", intent="general_chat", status="running", created_by="u-hb"))
            session.add(AIAgentRun(id="r-hb-2", family_id="f-hb", conversation_id="c-hb", agent_key="workspace_orchestrator", feature_key="ai_chat", intent="general_chat", status="running", created_by="u-hb"))
            session.commit()

            lease_1 = api().claim_execution(session, family_id="f-hb", run_id="r-hb-1")
            lease_2 = api().claim_execution(session, family_id="f-hb", run_id="r-hb-2")
            session.commit()

            # Backdate lease_until slightly so renewal visibly extends it.
            past_base = utcnow() + timedelta(seconds=30)
            session.execute(
                update(AIRunExecutionLease)
                .where(AIRunExecutionLease.run_id.in_(["r-hb-1", "r-hb-2"]))
                .values(lease_until=past_base)
            )
            session.commit()

        manager.register(lease=lease_1, bind=engine, interval_seconds=60.0)
        manager.register(lease=lease_2, bind=engine, interval_seconds=60.0)
        assert manager.active_count() == 2

        due = list(manager._entries.values())
        manager._renew_due_entries(due)

        with Session(bind=engine) as session:
            row_1 = session.get(AIRunExecutionLease, "r-hb-1")
            row_2 = session.get(AIRunExecutionLease, "r-hb-2")
            assert row_1 is not None and api().as_utc(row_1.lease_until) > past_base
            assert row_2 is not None and api().as_utc(row_2.lease_until) > past_base

        manager.unregister(lease_1)
        manager.unregister(lease_2)
        assert manager.active_count() == 0
    finally:
        engine.dispose()


def test_shared_heartbeat_manager_unregisters_expired_entry_on_permanent_bind_failure():
    from app.services.ai_operations.execution_scope import RunHeartbeatManager

    class _BrokenBind:
        pass

    manager = RunHeartbeatManager()
    lease = api().ExecutionLease(
        family_id="f-broken",
        run_id="r-broken",
        worker_id="w-broken",
        fencing_token=1,
    )
    manager.register(lease=lease, bind=_BrokenBind(), interval_seconds=60.0, lease_seconds=5.0)
    assert manager.active_count() == 1
    with manager._lock:
        entry = manager._entries[("f-broken", "r-broken")]
        entry.last_renewed_at -= 10.0
    manager._renew_due_entries([entry])
    assert manager.active_count() == 0


def test_execution_scope_safe_failure_lease_release_rolls_back_and_enforces_guards(tmp_path):
    from sqlalchemy import create_engine
    from app.db.base import Base
    from app.models.domain import AIConversation, AIRunExecutionLease, Family, Membership, User
    from app.services.ai_operations.execution_scope import RunExecutionScope

    engine = create_engine(f"sqlite:///{tmp_path / 'safe_release.db'}", future=True)
    Base.metadata.create_all(engine)
    try:
        with Session(bind=engine) as session:
            session.add(User(id="u-sr", username="u-sr", display_name="SR"))
            session.add(Family(id="f-sr", name="SR Family"))
            session.add(Membership(id="m-sr", user_id="u-sr", family_id="f-sr", role="owner", status="active"))
            session.add(AIConversation(id="c-sr", family_id="f-sr", owner_user_id="u-sr", title="Original", prompt="hi", response="", summary=""))
            session.add(
                AIAgentRun(
                    id="r-sr-ok",
                    family_id="f-sr",
                    conversation_id="c-sr",
                    agent_key="workspace_orchestrator",
                    feature_key="ai_chat",
                    intent="general_chat",
                    status="waiting_approval",
                    context_summary={"_streamResumeClaim": {"token": "tok-1", "kind": "approval"}},
                    created_by="u-sr",
                )
            )
            session.add(
                AIAgentRun(
                    id="r-sr-claim-left",
                    family_id="f-sr",
                    conversation_id="c-sr",
                    agent_key="workspace_orchestrator",
                    feature_key="ai_chat",
                    intent="general_chat",
                    status="waiting_approval",
                    context_summary={"_streamResumeClaim": {"token": "tok-2", "kind": "approval"}},
                    created_by="u-sr",
                )
            )
            session.add(
                AIAgentRun(
                    id="r-sr-provider-started",
                    family_id="f-sr",
                    conversation_id="c-sr",
                    agent_key="workspace_orchestrator",
                    feature_key="ai_chat",
                    intent="general_chat",
                    status="waiting_approval",
                    context_summary={"_streamResumeClaim": {"token": "tok-3", "kind": "approval"}},
                    created_by="u-sr",
                )
            )
            session.commit()

        # Case 1: Clean pre-commit rejection -> uncommitted mutation is ROLLED BACK and lease IS released.
        with Session(bind=engine) as session:
            scope = RunExecutionScope(session, family_id="f-sr", run_id="r-sr-ok", resume_token="tok-1")
            scope.start()
            # Simulate runtime_failure_persister clearing _streamResumeClaim cleanly in its committed step.
            with Session(bind=engine) as persister_db:
                run_row = persister_db.get(AIAgentRun, "r-sr-ok")
                assert run_row is not None
                run_row.context_summary = {}
                persister_db.commit()
            # Dirty uncommitted edit on the worker session MUST be rolled back, NOT committed.
            conv = session.get(AIConversation, "c-sr")
            assert conv is not None
            conv.title = "DIRTY_MUST_ROLLBACK"
            scope.mark_safe_failure_lease_release()
            scope.close(failed=True)

        with Session(bind=engine) as verify_db:
            conv = verify_db.get(AIConversation, "c-sr")
            lease_row = verify_db.get(AIRunExecutionLease, "r-sr-ok")
            assert conv is not None and conv.title == "Original"
            assert lease_row is not None and lease_row.worker_id is None

        # Case 2: _streamResumeClaim was NOT cleared -> lease MUST remain held for reaper.
        with Session(bind=engine) as session:
            scope = RunExecutionScope(session, family_id="f-sr", run_id="r-sr-claim-left", resume_token="tok-2")
            scope.start()
            scope.mark_safe_failure_lease_release()
            scope.close(failed=True)

        with Session(bind=engine) as verify_db:
            lease_row = verify_db.get(AIRunExecutionLease, "r-sr-claim-left")
            assert lease_row is not None and lease_row.worker_id is not None

        # Case 3: provider_started=True -> lease MUST remain held for reaper even if claim is cleared.
        with Session(bind=engine) as session:
            scope = RunExecutionScope(session, family_id="f-sr", run_id="r-sr-provider-started", resume_token="tok-3")
            scope.start()
            scope.before_dispatch()
            with Session(bind=engine) as persister_db:
                run_row = persister_db.get(AIAgentRun, "r-sr-provider-started")
                assert run_row is not None
                run_row.context_summary = {}
                persister_db.commit()
            scope.mark_safe_failure_lease_release()
            scope.close(failed=True)

        with Session(bind=engine) as verify_db:
            lease_row = verify_db.get(AIRunExecutionLease, "r-sr-provider-started")
            assert lease_row is not None and lease_row.worker_id is not None
    finally:
        engine.dispose()


def test_consume_stream_graph_worker_releases_lease_only_on_safe_precommit_errors(tmp_path):
    from queue import Queue
    from sqlalchemy import create_engine
    from app.ai.harness.workspace_runner import WorkspaceHarnessRunner
    from app.ai.workflows.runner_support.stream_bridge import consume_stream_graph_worker
    from app.ai.workspace_service import AIApplicationService
    from app.db.base import Base
    from app.models.domain import AIConversation, AIRunExecutionLease, Family, Membership, User
    from app.services.ai_contracts.errors import ChangesetCommitConflictError
    from app.services.ai_contracts.resume_claims import clear_stream_resume_claim
    from app.services.ai_operations.execution_lease import ExecutionLeaseLost

    engine = create_engine(f"sqlite:///{tmp_path / 'stream_bridge_lease.db'}", future=True)
    Base.metadata.create_all(engine)

    def _seed_run(run_id: str, token: str) -> None:
        with Session(bind=engine) as session:
            if session.get(User, "u-sb") is None:
                session.add(User(id="u-sb", username="u-sb", display_name="SB"))
                session.add(Family(id="f-sb", name="SB Family"))
                session.add(Membership(id="m-sb", user_id="u-sb", family_id="f-sb", role="owner", status="active"))
                session.add(AIConversation(id="c-sb", family_id="f-sb", owner_user_id="u-sb", title="SB", prompt="hi", response="", summary=""))
            session.add(
                AIAgentRun(
                    id=run_id,
                    family_id="f-sb",
                    conversation_id="c-sb",
                    agent_key="workspace_orchestrator",
                    feature_key="ai_chat",
                    intent="general_chat",
                    status="waiting_approval",
                    context_summary={"_streamResumeClaim": {"token": token, "kind": "approval"}},
                    created_by="u-sb",
                )
            )
            session.commit()

    def _run_case(run_id: str, token: str, exc_to_raise: BaseException, *, raise_in_handler: bool = False) -> AIRunExecutionLease | None:
        _seed_run(run_id, token)
        event_queue: Queue = Queue()
        done_marker = object()

        def _before_graph(_runner):
            raise exc_to_raise
            yield  # pragma: no cover

        def _on_worker_exception(runner: WorkspaceHarnessRunner, _exc: BaseException):
            if raise_in_handler:
                raise RuntimeError("persister db down")
            run = runner.db.get(AIAgentRun, run_id)
            assert run is not None
            clear_stream_resume_claim(run)
            runner.db.commit()
            return False

        def _make_runner() -> WorkspaceHarnessRunner:
            db = Session(bind=engine, autoflush=False, autocommit=False, future=True)
            runner = WorkspaceHarnessRunner(AIApplicationService(db))
            runner._bind_provider_for_run = lambda **_kwargs: None  # type: ignore[method-assign]
            return runner

        consume_stream_graph_worker(
            db_bind=engine,
            provider_factory=None,
            event_queue=event_queue,
            graph_stream=lambda _runner: iter(()),
            handle_update=lambda _runner, _item: iter(()),
            enqueue=lambda ev, data: event_queue.put((ev, data)),
            is_disconnected=lambda: False,
            before_graph=_before_graph,
            after_graph=None,
            on_worker_exception=_on_worker_exception,
            runner_factory=_make_runner,
            perf_context={"family_id": "f-sb", "run_id": run_id, "conversation_id": "c-sb", "resume_token": token},
            stream_done_marker=done_marker,
        )
        with Session(bind=engine) as verify_db:
            return verify_db.get(AIRunExecutionLease, run_id)

    try:
        # 1. Pre-commit ChangesetCommitConflictError releases lease and allows immediate re-claim.
        lease_409 = _run_case(
            "r-sb-409",
            "tok-sb-1",
            ChangesetCommitConflictError("草稿校验失败", changeset_id="cs-sb-1", changeset_version=1, conflicts=[]),
        )
        assert lease_409 is not None and lease_409.worker_id is None
        with Session(bind=engine) as session:
            run = session.get(AIAgentRun, "r-sb-409")
            assert run is not None
            api().require_execution_idle(session, run)

        # 2. Unexpected RuntimeError MUST keep lease held for crash reaper.
        lease_rt = _run_case("r-sb-rt", "tok-sb-2", RuntimeError("unexpected crash"))
        assert lease_rt is not None and lease_rt.worker_id is not None

        # 3. ExecutionLeaseLost MUST keep lease untouched/held.
        lease_lost = _run_case("r-sb-lost", "tok-sb-3", ExecutionLeaseLost("lease lost"))
        assert lease_lost is not None and lease_lost.worker_id is not None

        # 4. Persistence error inside on_worker_exception (persistence_ok=False) MUST keep lease held.
        lease_persist_err = _run_case(
            "r-sb-persist",
            "tok-sb-4",
            ChangesetCommitConflictError("草稿校验失败", changeset_id="cs-sb-1", changeset_version=1, conflicts=[]),
            raise_in_handler=True,
        )
        assert lease_persist_err is not None and lease_persist_err.worker_id is not None
    finally:
        engine.dispose()
