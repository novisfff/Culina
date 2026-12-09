from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select

from app.core.utils import utcnow
from app.core.enums import FamilyModelSearchProfileStatus
from app.models.domain import SearchDocument, SearchIndexJob
from app.models.family_model_settings import FamilySearchProfile, FamilySearchProfileDocument
from app.services.search.documents import SearchDocumentPayload
from app.services.search.indexing import upsert_search_document
from app.services.search.indexing import delete_search_document
from app.services.search.jobs import (
    JOB_LOCK_STALE_AFTER,
    MAX_ATTEMPTS,
    SEARCH_INDEX_ENTITY_TYPES,
    SearchIndexWorker,
    claim_pending_search_index_jobs,
    enqueue_search_index_job,
    enqueue_search_document_deletion_job,
    process_search_index_job,
    recover_interrupted_search_index_jobs,
)
from app.schemas.search import SearchIndexJobResponse
from tests.recipes._support import RecipeApiTestCase


class SearchIndexJobsTestCase(RecipeApiTestCase):
    def _create_job(
        self,
        *,
        job_id: str,
        status: str = "queued",
        attempt_count: int = 0,
        locked_delta: timedelta | None = None,
        entity_type: str = "ingredient",
        entity_id: str = "ingredient-tomato",
        target_name: str = "番茄",
        error: str | None = None,
        budget_blocked_period_start: datetime | None = None,
        budget_blocked_policy_version_id: str | None = None,
        completed_at=None,
        created_at=None,
    ) -> None:
        now = utcnow()
        locked_at = now + locked_delta if locked_delta is not None else None
        with self.SessionLocal() as db:
            db.add(
                SearchIndexJob(
                    id=job_id,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    status=status,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    target_name=target_name,
                    vector_status="pending",
                    error=error,
                    budget_blocked_period_start=budget_blocked_period_start,
                    budget_blocked_policy_version_id=budget_blocked_policy_version_id,
                    attempt_count=attempt_count,
                    locked_at=locked_at,
                    started_at=locked_at,
                    completed_at=completed_at,
                    created_at=created_at or now,
                    updated_at=now,
                )
            )
            db.commit()

    def _assert_timestamp_fields(self, payload: dict, *, created_at: datetime, completed_at: datetime | None) -> None:
        def normalize(value: datetime) -> datetime:
            if value.tzinfo is not None:
                value = value.astimezone(timezone.utc).replace(tzinfo=None)
            return value.replace(microsecond=0)

        self.assertIn("created_at", payload)
        self.assertIn("completed_at", payload)
        self.assertIsNotNone(payload["created_at"])
        created = datetime.fromisoformat(payload["created_at"].replace("Z", "+00:00"))
        self.assertEqual(normalize(created), normalize(created_at))
        if completed_at is None:
            self.assertIsNone(payload["completed_at"])
        else:
            completed = datetime.fromisoformat(payload["completed_at"].replace("Z", "+00:00"))
            self.assertEqual(normalize(completed), normalize(completed_at))

    def test_claim_pending_jobs_claims_queued_failed_and_stale_running_only(self) -> None:
        stale_delta = -(JOB_LOCK_STALE_AFTER + timedelta(minutes=1))
        fresh_delta = -timedelta(minutes=1)
        self._create_job(job_id="job-queued")
        self._create_job(job_id="job-failed-retry", status="failed", attempt_count=MAX_ATTEMPTS - 1)
        self._create_job(job_id="job-failed-max", status="failed", attempt_count=MAX_ATTEMPTS)
        self._create_job(job_id="job-running-stale", status="running", locked_delta=stale_delta)
        self._create_job(job_id="job-running-fresh", status="running", locked_delta=fresh_delta)

        with self.SessionLocal() as db:
            claimed_ids = claim_pending_search_index_jobs(db, limit=10)

        self.assertEqual(claimed_ids, ["job-queued", "job-failed-retry", "job-running-stale"])
        with self.SessionLocal() as db:
            jobs = {job.id: job for job in db.query(SearchIndexJob).all()}
            for job_id in claimed_ids:
                self.assertEqual(jobs[job_id].status, "running")
                self.assertIsNotNone(jobs[job_id].locked_at)
                self.assertIsNotNone(jobs[job_id].started_at)
            self.assertEqual(jobs["job-failed-max"].status, "failed")
            self.assertEqual(jobs["job-running-fresh"].status, "running")

    def test_search_job_response_accepts_cancelled_and_deletion_statuses(self) -> None:
        now = utcnow()
        response = SearchIndexJobResponse(
            job_id="job-delete-contract",
            status="cancelled",
            entity_type="recipe",
            entity_id="recipe-delete-contract",
            target_name="测试菜谱",
            vector_status="delete_pending",
            created_at=now,
        )

        self.assertEqual(response.status, "cancelled")
        self.assertEqual(response.vector_status, "delete_pending")

    def test_delete_search_document_schedules_durable_vector_cleanup(self) -> None:
        with self.SessionLocal() as db:
            profile = FamilySearchProfile(
                id="profile-delete-contract",
                family_id=self.family.id,
                provider_profile_id="provider-delete-contract",
                provider_profile_version_id="provider-version-delete-contract",
                adapter_kind="openai_compatible_http",
                embedding_model="embedding-delete-contract",
                dimensions=2,
                distance="Cosine",
                document_builder_version="v1",
                index_identity_checksum="delete-contract-checksum",
                qdrant_collection="culina_delete_contract",
                status=FamilyModelSearchProfileStatus.ACTIVE,
            )
            db.add(profile)
            upsert_search_document(
                db,
                SearchDocumentPayload(
                    family_id=self.family.id,
                    entity_type="recipe",
                    entity_id="recipe-delete-contract",
                    title_text="待删除菜谱",
                    keyword_text="待删除菜谱",
                    detail_text="",
                    semantic_text="菜谱：待删除菜谱",
                    metadata_json={},
                    content_hash="hash-delete-contract",
                ),
            )
            db.flush()
            document = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_type == "recipe",
                    SearchDocument.entity_id == "recipe-delete-contract",
                )
            )
            assert document is not None
            db.add(
                FamilySearchProfileDocument(
                    family_id=self.family.id,
                    search_profile_id=profile.id,
                    search_document_id=document.id,
                    content_hash=document.content_hash,
                    status="indexed",
                )
            )
            db.flush()
            delete_search_document(
                db,
                family_id=self.family.id,
                entity_type="recipe",
                entity_id="recipe-delete-contract",
                delete_vector=True,
            )
            db.commit()

        with self.SessionLocal() as db:
            document = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_type == "recipe",
                    SearchDocument.entity_id == "recipe-delete-contract",
                )
            )
            self.assertIsNotNone(document)
            jobs = list(
                db.scalars(
                    select(SearchIndexJob).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "recipe",
                        SearchIndexJob.entity_id == "recipe-delete-contract",
                        SearchIndexJob.vector_status == "delete_pending",
                    )
                )
            )
            self.assertEqual(len(jobs), 1)

    def test_document_deletion_job_supports_all_search_entity_types(self) -> None:
        with self.SessionLocal() as db:
            for index, entity_type in enumerate(sorted(SEARCH_INDEX_ENTITY_TYPES)):
                job = enqueue_search_document_deletion_job(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    entity_type=entity_type,
                    entity_id=f"{entity_type}-delete-{index}",
                )
                self.assertEqual(job.vector_status, "delete_pending")
            db.commit()

    def test_enqueue_canonical_job_coalesces_pending_entity_work(self) -> None:
        with self.SessionLocal() as db:
            first = enqueue_search_index_job(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                entity_type="recipe",
                entity_id="recipe-coalesce",
                target_name="旧菜名",
            )
            second = enqueue_search_index_job(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                entity_type="recipe",
                entity_id="recipe-coalesce",
                target_name="新菜名",
            )
            # Under autoflush=False, a third coalesce with empty target_name must not
            # overwrite the updated target_name via populate_existing=True.
            third = enqueue_search_index_job(
                db,
                family_id=self.family.id,
                user_id=self.user.id,
                entity_type="recipe",
                entity_id="recipe-coalesce",
                target_name="",
            )
            db.commit()

        self.assertEqual(first.id, second.id)
        self.assertEqual(first.id, third.id)
        with self.SessionLocal() as db:
            persisted = db.get(SearchIndexJob, first.id)
            assert persisted is not None
            self.assertEqual(persisted.target_name, "新菜名")

    def test_enqueue_search_index_job_skips_for_update_when_empty_and_falls_back_when_unprobed(
        self,
    ) -> None:
        from sqlalchemy import event

        executed_sql: list[str] = []

        def _capture_sql(_conn, _cursor, statement, _parameters, _context, _executemany) -> None:
            executed_sql.append(statement)

        with self.SessionLocal() as db:
            engine = db.get_bind()
            event.listen(engine, "before_cursor_execute", _capture_sql)
            try:
                created = enqueue_search_index_job(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    entity_type="recipe",
                    entity_id="recipe-empty-zero-lock",
                    target_name="空集合测试",
                )
                db.commit()
            finally:
                event.remove(engine, "before_cursor_execute", _capture_sql)

            # Empty candidate set must not issue any PK FOR UPDATE query.
            self.assertFalse(
                any("search_index_jobs.id IN" in sql for sql in executed_sql),
                f"Unexpected PK lock query on empty candidate set: {executed_sql}",
            )

            # Unprobed fallback ((False, [])) still coalesces to the existing queued job.
            with patch(
                "app.services.search.jobs.probe_committed_mysql_ids",
                return_value=(False, []),
            ):
                reused = enqueue_search_index_job(
                    db,
                    family_id=self.family.id,
                    user_id=self.user.id,
                    entity_type="recipe",
                    entity_id="recipe-empty-zero-lock",
                    target_name="回退合并测试",
                )
                db.commit()

            self.assertEqual(reused.id, created.id)
            self.assertEqual(reused.target_name, "回退合并测试")

    def test_recovery_requeues_stale_canonical_jobs_without_provider_state(self) -> None:
        stale_delta = -(JOB_LOCK_STALE_AFTER + timedelta(minutes=1))
        fresh_delta = -timedelta(minutes=1)
        self._create_job(
            job_id="job-running-stale",
            status="running",
            attempt_count=1,
            locked_delta=stale_delta,
            error="worker interrupted",
        )
        self._create_job(
            job_id="job-running-max",
            status="running",
            attempt_count=MAX_ATTEMPTS,
            locked_delta=stale_delta,
            error="worker interrupted",
        )
        self._create_job(job_id="job-running-fresh", status="running", locked_delta=fresh_delta)

        with self.SessionLocal() as db:
            recovered_count = recover_interrupted_search_index_jobs(db)

        self.assertEqual(recovered_count, 2)
        with self.SessionLocal() as db:
            stale = db.get(SearchIndexJob, "job-running-stale")
            maxed = db.get(SearchIndexJob, "job-running-max")
            fresh = db.get(SearchIndexJob, "job-running-fresh")
            assert stale is not None and maxed is not None and fresh is not None
            self.assertEqual(stale.status, "queued")
            self.assertIsNone(stale.error)
            self.assertIsNone(stale.locked_at)
            self.assertIsNone(stale.completed_at)
            self.assertEqual(maxed.status, "queued")
            self.assertIsNone(maxed.locked_at)
            self.assertIsNone(maxed.error)
            self.assertEqual(fresh.status, "running")
            self.assertIsNotNone(fresh.locked_at)

    def test_startup_recovery_preserves_fresh_running_jobs_and_recovers_stale_ones(self) -> None:
        stale_delta = -(JOB_LOCK_STALE_AFTER + timedelta(minutes=1))
        fresh_delta = -timedelta(minutes=1)
        self._create_job(
            job_id="job-startup-stale",
            status="running",
            attempt_count=1,
            locked_delta=stale_delta,
            error="worker interrupted",
        )
        self._create_job(
            job_id="job-startup-fresh",
            status="running",
            attempt_count=1,
            locked_delta=fresh_delta,
        )

        worker = SearchIndexWorker(session_factory=self.SessionLocal)
        worker._recover_startup_jobs()

        with self.SessionLocal() as db:
            stale = db.get(SearchIndexJob, "job-startup-stale")
            fresh = db.get(SearchIndexJob, "job-startup-fresh")
            assert stale is not None and fresh is not None
            self.assertEqual(stale.status, "queued")
            self.assertIsNone(stale.locked_at)
            self.assertIsNone(stale.error)
            self.assertEqual(fresh.status, "running")
            self.assertIsNotNone(fresh.locked_at)

    def test_process_failure_marks_job_failed_and_releases_lock(self) -> None:
        self._create_job(job_id="job-missing-ingredient", entity_id="ingredient-missing")

        process_search_index_job("job-missing-ingredient", session_factory=self.SessionLocal)

        with self.SessionLocal() as db:
            job = db.get(SearchIndexJob, "job-missing-ingredient")
            assert job is not None
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.vector_status, "failed")
            self.assertEqual(job.attempt_count, 1)
            self.assertIsNone(job.locked_at)
            self.assertIsNotNone(job.completed_at)
            self.assertIn("索引对象不存在或已删除", job.error or "")

    def test_unexpected_canonical_worker_failure_stops_after_max_attempts(self) -> None:
        self._create_job(job_id="job-worker-crash")

        with patch(
            "app.services.search.jobs._process_canonical_search_document_job",
            side_effect=RuntimeError("worker crashed"),
        ) as process_canonical:
            for _ in range(MAX_ATTEMPTS + 1):
                process_search_index_job("job-worker-crash", session_factory=self.SessionLocal)

        self.assertEqual(process_canonical.call_count, MAX_ATTEMPTS)
        with self.SessionLocal() as db:
            job = db.get(SearchIndexJob, "job-worker-crash")
            assert job is not None
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.error_code, "search_index_worker_failed")
            self.assertEqual(job.attempt_count, MAX_ATTEMPTS)
            self.assertIsNone(job.locked_at)

    def test_missing_food_search_job_deletes_stale_document_and_succeeds(self) -> None:
        self.assertNotIn("meal_log", SEARCH_INDEX_ENTITY_TYPES)
        with self.SessionLocal() as db:
            upsert_search_document(
                db,
                SearchDocumentPayload(
                    family_id=self.family.id,
                    entity_type="food",
                    entity_id="food-missing",
                    title_text="已删除食物",
                    keyword_text="已删除食物",
                    detail_text="",
                    semantic_text="食物：已删除食物",
                    metadata_json={},
                    content_hash="hash-missing-food",
                ),
            )
            db.commit()
        self._create_job(
            job_id="job-missing-food",
            entity_type="food",
            entity_id="food-missing",
            target_name="已删除食物",
        )

        process_search_index_job("job-missing-food", session_factory=self.SessionLocal)

        with self.SessionLocal() as db:
            job = db.get(SearchIndexJob, "job-missing-food")
            assert job is not None
            self.assertEqual(job.status, "succeeded")
            self.assertEqual(job.vector_status, "skipped")
            self.assertIsNone(job.error)
            self.assertIsNone(job.locked_at)
            self.assertIsNotNone(job.completed_at)
            document = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_type == "food",
                    SearchDocument.entity_id == "food-missing",
                )
            )
            self.assertIsNone(document)
            self.assertIsNone(
                db.scalar(
                    select(SearchIndexJob).where(
                        SearchIndexJob.family_id == self.family.id,
                        SearchIndexJob.entity_type == "food",
                        SearchIndexJob.entity_id == "food-missing",
                        SearchIndexJob.vector_status == "delete_pending",
                    )
                )
            )

    def test_missing_meal_plan_refresh_job_fails_without_deletion_marker(self) -> None:
        self._create_job(
            job_id="job-missing-meal-plan-refresh",
            entity_type="meal_plan",
            entity_id="meal-plan-missing",
            target_name="已删除餐食计划",
        )

        process_search_index_job(
            "job-missing-meal-plan-refresh",
            session_factory=self.SessionLocal,
        )

        with self.SessionLocal() as db:
            job = db.get(SearchIndexJob, "job-missing-meal-plan-refresh")
            assert job is not None
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.vector_status, "failed")
            self.assertEqual(job.error_code, "search_index_target_missing")
            self.assertEqual(job.attempt_count, 1)

    def test_active_get_and_retry_search_index_jobs_expose_timestamps(self) -> None:
        created_at = utcnow() - timedelta(minutes=5)
        completed_at = utcnow() - timedelta(minutes=1)
        self._create_job(
            job_id="job-failed-timestamps",
            status="failed",
            attempt_count=MAX_ATTEMPTS,
            error="index failed",
            completed_at=completed_at,
            created_at=created_at,
        )

        active_response = self.client.get("/api/search/index-jobs/active")
        self.assertEqual(active_response.status_code, 200)
        active_payload = next(item for item in active_response.json() if item["job_id"] == "job-failed-timestamps")
        self._assert_timestamp_fields(active_payload, created_at=created_at, completed_at=completed_at)

        get_response = self.client.get("/api/search/index-jobs/job-failed-timestamps")
        self.assertEqual(get_response.status_code, 200)
        self._assert_timestamp_fields(get_response.json(), created_at=created_at, completed_at=completed_at)

        retry_response = self.client.post("/api/search/index-jobs/job-failed-timestamps/retry")
        self.assertEqual(retry_response.status_code, 200)
        retry_payload = retry_response.json()
        with self.SessionLocal() as db:
            job = db.get(SearchIndexJob, "job-failed-timestamps")
            assert job is not None
            self._assert_timestamp_fields(retry_payload, created_at=job.created_at, completed_at=job.completed_at)
            self.assertIsNone(job.completed_at)

    def test_active_get_excludes_cancelled_jobs_from_recent_completed_notifications(self) -> None:
        self._create_job(
            job_id="job-cancelled-recent",
            status="cancelled",
            completed_at=utcnow() - timedelta(minutes=1),
            error="候选搜索索引建立失败，等待重试",
        )

        active_response = self.client.get("/api/search/index-jobs/active")

        self.assertEqual(active_response.status_code, 200)
        self.assertNotIn("job-cancelled-recent", {item["job_id"] for item in active_response.json()})

    def test_active_get_excludes_profile_enqueued_and_surfaces_qdrant_failure(self) -> None:
        now = utcnow()
        with self.SessionLocal() as db:
            db.add_all(
                [
                    SearchIndexJob(
                        id="job-canonical-enqueued",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        status="succeeded",
                        entity_type="recipe",
                        entity_id="recipe-1",
                        target_name="葱烧大排",
                        vector_status="profile_enqueued",
                        created_at=now - timedelta(minutes=2),
                        completed_at=now - timedelta(minutes=2),
                        updated_at=now - timedelta(minutes=2),
                    ),
                    SearchIndexJob(
                        id="job-canonical-keyword-only",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        status="succeeded",
                        entity_type="recipe",
                        entity_id="recipe-2",
                        target_name="糖醋里脊",
                        vector_status="keyword_only",
                        created_at=now - timedelta(minutes=1),
                        completed_at=now - timedelta(minutes=1),
                        updated_at=now - timedelta(minutes=1),
                    ),
                    SearchIndexJob(
                        id="job-profile-qdrant-failed",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        status="failed",
                        entity_type="recipe",
                        entity_id="recipe-1",
                        target_name="葱烧大排",
                        vector_status="pending",
                        error="搜索向量服务暂时不可用，内容已保存，服务恢复后会自动补写",
                        error_code="search_vector_unavailable",
                        created_at=now - timedelta(seconds=30),
                        completed_at=now - timedelta(seconds=30),
                        updated_at=now - timedelta(seconds=30),
                    ),
                ]
            )
            db.commit()

        active_response = self.client.get("/api/search/index-jobs/active")
        self.assertEqual(active_response.status_code, 200)
        by_id = {item["job_id"]: item for item in active_response.json()}
        self.assertNotIn("job-canonical-enqueued", by_id)
        self.assertIn("job-canonical-keyword-only", by_id)
        self.assertEqual(by_id["job-canonical-keyword-only"]["vector_status"], "keyword_only")
        self.assertIn("job-profile-qdrant-failed", by_id)
        self.assertEqual(by_id["job-profile-qdrant-failed"]["status"], "failed")
        self.assertEqual(by_id["job-profile-qdrant-failed"]["error_code"], "search_vector_unavailable")

        direct_get = self.client.get("/api/search/index-jobs/job-canonical-enqueued")
        self.assertEqual(direct_get.status_code, 200)
        self.assertEqual(direct_get.json()["vector_status"], "profile_enqueued")

    def test_failed_qdrant_retries_back_off_and_never_starve_fresh_canonical_jobs(self) -> None:
        now = utcnow()
        old_created = now - timedelta(minutes=10)
        with self.SessionLocal() as db:
            db.add_all(
                [
                    SearchIndexJob(
                        id="job-qdrant-delete-fail-1",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        entity_type="food",
                        entity_id="food-del-1",
                        target_name="旧食物1",
                        status="failed",
                        vector_status="delete_pending",
                        attempt_count=1,
                        started_at=now - timedelta(seconds=5),
                        created_at=old_created,
                        updated_at=now - timedelta(seconds=2),
                    ),
                    SearchIndexJob(
                        id="job-qdrant-point-delete-fail",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        entity_type="food",
                        entity_id="food-del-2",
                        target_name="旧食物2",
                        status="failed",
                        vector_status="point_delete_pending",
                        attempt_count=1,
                        started_at=now - timedelta(seconds=5),
                        created_at=old_created + timedelta(seconds=1),
                        updated_at=now - timedelta(seconds=1),
                    ),
                    SearchIndexJob(
                        id="job-qdrant-handoff-fail",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        entity_type="food",
                        entity_id="food-handoff",
                        target_name="向量写入失败食物",
                        status="failed",
                        vector_status="pending",
                        usage_attempt_key="usage-attempt-1",
                        attempt_count=1,
                        started_at=now - timedelta(seconds=5),
                        created_at=old_created + timedelta(seconds=2),
                        updated_at=now - timedelta(seconds=1),
                    ),
                    SearchIndexJob(
                        id="job-qdrant-cooled-down",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        entity_type="food",
                        entity_id="food-cooled",
                        target_name="已冷却重试食物",
                        status="failed",
                        vector_status="point_delete_pending",
                        attempt_count=1,
                        started_at=now - timedelta(seconds=60),
                        created_at=old_created + timedelta(seconds=3),
                        updated_at=now - timedelta(seconds=40),
                    ),
                    SearchIndexJob(
                        id="job-canonical-fresh",
                        family_id=self.family.id,
                        user_id=self.user.id,
                        entity_type="food",
                        entity_id="food-new",
                        target_name="新食物",
                        status="queued",
                        vector_status="pending",
                        attempt_count=0,
                        created_at=now,
                        updated_at=now,
                    ),
                ]
            )
            db.commit()

        with self.SessionLocal() as db:
            claimed = claim_pending_search_index_jobs(db, limit=5)

        # Cooling-down delete_pending / point_delete_pending / durable-handoff jobs
        # must ALL respect the 30s backoff even with attempt_count=1; fresh canonical
        # jobs claim ahead of cooled-down retries.
        self.assertEqual(claimed, ["job-canonical-fresh", "job-qdrant-cooled-down"])

    def test_uncertain_embedding_failure_never_auto_resends_while_confirmed_not_executed_retries(
        self,
    ) -> None:
        from app.services.search.embeddings import EmbeddingUnavailableError

        with self.SessionLocal() as db:
            profile = FamilySearchProfile(
                id="profile-uncertain-guard",
                family_id=self.family.id,
                provider_profile_id="provider-uncertain-guard",
                provider_profile_version_id="provider-ver-uncertain-guard",
                adapter_kind="openai_compatible_http",
                embedding_model="embed-guard",
                dimensions=2,
                distance="Cosine",
                document_builder_version="v1",
                index_identity_checksum="checksum-uncertain-guard",
                qdrant_collection="culina_uncertain_guard",
                status=FamilyModelSearchProfileStatus.ACTIVE,
            )
            db.add(profile)
            upsert_search_document(
                db,
                SearchDocumentPayload(
                    family_id=self.family.id,
                    entity_type="ingredient",
                    entity_id="ing-uncertain",
                    title_text="番茄",
                    keyword_text="番茄",
                    detail_text="",
                    semantic_text="食材：番茄",
                    metadata_json={},
                    content_hash="hash-ing-uncertain",
                ),
            )
            db.flush()
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_id == "ing-uncertain",
                )
            )
            assert doc is not None
            profile_doc = FamilySearchProfileDocument(
                id="pdoc-uncertain",
                family_id=self.family.id,
                search_profile_id=profile.id,
                search_document_id=doc.id,
                content_hash=doc.content_hash,
                generation=1,
                status="pending",
            )
            db.add(profile_doc)
            job = SearchIndexJob(
                id="job-uncertain-embedding",
                family_id=self.family.id,
                search_profile_id=profile.id,
                price_version_id="price-ver-uncertain",
                document_generation=1,
                user_id=self.user.id,
                status="queued",
                entity_type="ingredient",
                entity_id="ing-uncertain",
                target_name="番茄",
                vector_status="pending",
                attempt_count=0,
            )
            db.add(job)
            db.commit()

        class _FailingEmbeddingClient:
            def __init__(self, certainty: str) -> None:
                self.certainty = certainty
                self.calls: list[str] = []

            def embed_text(self, text: str, **kwargs):
                self.calls.append(str(kwargs.get("attempt_key")))
                raise EmbeddingUnavailableError(
                    "connection dropped",
                    code="search_embedding_transport_uncertain",
                    request_sent=True,
                    execution_certainty=self.certainty,
                )

        uncertain_client = _FailingEmbeddingClient("unknown")
        with self.SessionLocal() as db:
            first_claimed = claim_pending_search_index_jobs(db, limit=5)
        self.assertEqual(first_claimed, ["job-uncertain-embedding"])
        process_search_index_job(
            "job-uncertain-embedding",
            session_factory=self.SessionLocal,
            claimed=True,
            embedding_client=uncertain_client,
        )
        self.assertEqual(len(uncertain_client.calls), 1)

        # Next poll must NOT claim the uncertain failed job.
        with self.SessionLocal() as db:
            second_claimed = claim_pending_search_index_jobs(db, limit=5)
            persisted = db.get(SearchIndexJob, "job-uncertain-embedding")
            assert persisted is not None
            self.assertEqual(persisted.status, "failed")
            self.assertIs(persisted.request_sent, True)
            self.assertEqual(persisted.execution_certainty, "unknown")
        self.assertEqual(second_claimed, [])

        # Even a direct re-invocation must NOT issue a second provider request.
        process_search_index_job(
            "job-uncertain-embedding",
            session_factory=self.SessionLocal,
            claimed=False,
            embedding_client=uncertain_client,
        )
        self.assertEqual(len(uncertain_client.calls), 1)

        # Contrast: confirmed_not_executed (e.g. HTTP 429) IS safe to auto-retry.
        with self.SessionLocal() as db:
            retryable_job = SearchIndexJob(
                id="job-confirmed-not-executed",
                family_id=self.family.id,
                search_profile_id=profile.id,
                price_version_id="price-ver-uncertain",
                document_generation=1,
                user_id=self.user.id,
                status="failed",
                entity_type="ingredient",
                entity_id="ing-uncertain",
                target_name="番茄",
                vector_status="failed",
                attempt_count=1,
                request_sent=True,
                execution_certainty="confirmed_not_executed",
            )
            db.add(retryable_job)
            db.commit()
        with self.SessionLocal() as db:
            claimed_safe = claim_pending_search_index_jobs(db, limit=5)
        self.assertEqual(claimed_safe, ["job-confirmed-not-executed"])

    def test_enqueue_does_not_reuse_legacy_budget_blocked_job_and_manual_retry_unblocks_it(
        self,
    ) -> None:
        from app.services.search.jobs import (
            enqueue_search_profile_document_job,
            retry_failed_search_index_job,
        )

        with self.SessionLocal() as db:
            profile = FamilySearchProfile(
                id="profile-legacy-blocked",
                family_id=self.family.id,
                provider_profile_id="provider-legacy-blocked",
                provider_profile_version_id="provider-ver-legacy-blocked",
                adapter_kind="openai_compatible_http",
                embedding_model="embed-legacy",
                dimensions=2,
                distance="Cosine",
                document_builder_version="v1",
                index_identity_checksum="checksum-legacy-blocked",
                qdrant_collection="culina_legacy_blocked",
                status=FamilyModelSearchProfileStatus.ACTIVE,
            )
            db.add(profile)
            upsert_search_document(
                db,
                SearchDocumentPayload(
                    family_id=self.family.id,
                    entity_type="ingredient",
                    entity_id="ing-legacy-blocked",
                    title_text="黄瓜",
                    keyword_text="黄瓜",
                    detail_text="",
                    semantic_text="食材：黄瓜",
                    metadata_json={},
                    content_hash="hash-ing-legacy-blocked",
                ),
            )
            db.flush()
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_id == "ing-legacy-blocked",
                )
            )
            assert doc is not None
            profile_doc = FamilySearchProfileDocument(
                id="pdoc-legacy-blocked",
                family_id=self.family.id,
                search_profile_id=profile.id,
                search_document_id=doc.id,
                content_hash=doc.content_hash,
                generation=2,
                status="budget_blocked",
                error_code="model_usage_budget_exceeded",
            )
            db.add(profile_doc)
            blocked_job = SearchIndexJob(
                id="job-legacy-budget-blocked",
                family_id=self.family.id,
                search_profile_id=profile.id,
                config_revision_id="rev-legacy",
                price_version_id="price-legacy",
                document_generation=1,
                user_id=self.user.id,
                status="budget_blocked",
                entity_type="ingredient",
                entity_id="ing-legacy-blocked",
                target_name="黄瓜",
                vector_status="pending",
                error_code="model_usage_budget_exceeded",
            )
            db.add(blocked_job)
            db.commit()

            # Re-enqueuing after an edit must create a fresh queued job instead of reusing budget_blocked.
            fresh = enqueue_search_profile_document_job(
                db,
                profile=profile,
                profile_document=profile_doc,
                config_revision_id="rev-legacy",
                price_version_id="price-legacy",
                user_id=self.user.id,
                target_name="黄瓜",
            )
            self.assertNotEqual(fresh.id, blocked_job.id)
            self.assertEqual(fresh.status, "queued")

            # Manual retry must also accept legacy budget_blocked jobs.
            retried = retry_failed_search_index_job(
                db,
                family_id=self.family.id,
                job_id=blocked_job.id,
            )
            assert retried is not None
            self.assertEqual(retried.status, "queued")
            self.assertEqual(profile_doc.status, "pending")

    def test_worker_exit_after_embedding_dispatch_never_resends_on_stale_lock_or_recovery(
        self,
    ) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch

        from app.services.search.jobs import EMBEDDING_OUTPUT_UNAVAILABLE

        for mode in ("simple", "off"):
            for recovery_path in ("stale_lock", "startup_recovery"):
                suffix = f"{mode}-{recovery_path}"
                profile_id = f"profile-crash-{suffix}"
                entity_id = f"ing-crash-{suffix}"
                job_id = f"job-crash-{suffix}"

                with self.SessionLocal() as db:
                    profile = FamilySearchProfile(
                        id=profile_id,
                        family_id=self.family.id,
                        provider_profile_id=f"provider-{suffix}",
                        provider_profile_version_id=f"pver-{suffix}",
                        adapter_kind="openai_compatible_http",
                        embedding_model="embed-crash",
                        dimensions=2,
                        distance="Cosine",
                        document_builder_version="v1",
                        index_identity_checksum=f"chk-{suffix}",
                        qdrant_collection=f"col_{suffix.replace('-', '_')}",
                        status=FamilyModelSearchProfileStatus.ACTIVE,
                    )
                    db.add(profile)
                    upsert_search_document(
                        db,
                        SearchDocumentPayload(
                            family_id=self.family.id,
                            entity_type="ingredient",
                            entity_id=entity_id,
                            title_text="土豆",
                            keyword_text="土豆",
                            detail_text="",
                            semantic_text="食材：土豆",
                            metadata_json={},
                            content_hash=f"hash-{suffix}",
                        ),
                    )
                    db.flush()
                    doc = db.scalar(
                        select(SearchDocument).where(
                            SearchDocument.family_id == self.family.id,
                            SearchDocument.entity_id == entity_id,
                        )
                    )
                    assert doc is not None
                    db.add(
                        FamilySearchProfileDocument(
                            id=f"pdoc-{suffix}",
                            family_id=self.family.id,
                            search_profile_id=profile.id,
                            search_document_id=doc.id,
                            content_hash=doc.content_hash,
                            generation=1,
                            status="pending",
                        )
                    )
                    db.add(
                        SearchIndexJob(
                            id=job_id,
                            family_id=self.family.id,
                            search_profile_id=profile.id,
                            price_version_id="price-crash",
                            document_generation=1,
                            user_id=self.user.id,
                            status="queued",
                            entity_type="ingredient",
                            entity_id=entity_id,
                            target_name="土豆",
                            vector_status="pending",
                            attempt_count=0,
                        )
                    )
                    db.commit()

                class _CrashAfterReceiveClient:
                    def __init__(self) -> None:
                        self.calls: list[str] = []

                    def embed_text(self, text: str, **kwargs):
                        self.calls.append(str(kwargs.get("attempt_key")))
                        # Simulate worker process exiting right after provider received request.
                        raise SystemExit(1)

                client = _CrashAfterReceiveClient()
                with patch(
                    "app.services.model_usage.simple_recorder.get_settings",
                    return_value=SimpleNamespace(model_usage_mode=mode),
                ):
                    with self.SessionLocal() as db:
                        claimed = claim_pending_search_index_jobs(db, limit=5)
                    self.assertIn(job_id, claimed)
                    with self.assertRaises(SystemExit):
                        process_search_index_job(
                            job_id,
                            session_factory=self.SessionLocal,
                            claimed=True,
                            embedding_client=client,
                        )
                    self.assertEqual(len(client.calls), 1)
                    first_attempt_key = client.calls[0]

                    with self.SessionLocal() as db:
                        crashed_job = db.get(SearchIndexJob, job_id)
                        assert crashed_job is not None
                        self.assertEqual(crashed_job.status, "running")
                        self.assertIs(crashed_job.request_sent, True)
                        self.assertEqual(crashed_job.execution_certainty, "unknown")
                        self.assertEqual(crashed_job.usage_attempt_key, first_attempt_key)
                        crashed_job.locked_at = utcnow() - (
                            JOB_LOCK_STALE_AFTER + timedelta(minutes=1)
                        )
                        db.commit()

                    if recovery_path == "stale_lock":
                        with self.SessionLocal() as db:
                            reclaimed = claim_pending_search_index_jobs(db, limit=5)
                        self.assertEqual(reclaimed, [job_id])
                        process_search_index_job(
                            job_id,
                            session_factory=self.SessionLocal,
                            claimed=True,
                            embedding_client=client,
                        )
                    else:
                        with self.SessionLocal() as db:
                            recovered = recover_interrupted_search_index_jobs(db)
                        self.assertGreaterEqual(recovered, 1)

                    # Provider MUST NOT have received a second request.
                    self.assertEqual(client.calls, [first_attempt_key])
                    with self.SessionLocal() as db:
                        final_job = db.get(SearchIndexJob, job_id)
                        assert final_job is not None
                        self.assertEqual(final_job.status, "failed")
                        self.assertEqual(final_job.error_code, EMBEDDING_OUTPUT_UNAVAILABLE)
                        self.assertIs(final_job.request_sent, True)
                        self.assertEqual(final_job.execution_certainty, "unknown")
                        self.assertGreaterEqual(final_job.attempt_count or 0, MAX_ATTEMPTS)
                        self.assertEqual(claim_pending_search_index_jobs(db, limit=5), [])

    def test_worker_exit_after_pending_vector_persisted_resumes_qdrant_handoff_without_resending(
        self,
    ) -> None:
        from app.services.search.embeddings import MeteredEmbeddingResult

        for recovery_path in ("stale_lock", "startup_recovery"):
            profile_id = f"profile-handoff-{recovery_path}"
            entity_id = f"ing-handoff-{recovery_path}"
            job_id = f"job-handoff-{recovery_path}"

            with self.SessionLocal() as db:
                profile = FamilySearchProfile(
                    id=profile_id,
                    family_id=self.family.id,
                    provider_profile_id=f"provider-handoff-{recovery_path}",
                    provider_profile_version_id=f"pver-handoff-{recovery_path}",
                    adapter_kind="openai_compatible_http",
                    embedding_model="embed-handoff",
                    dimensions=2,
                    distance="Cosine",
                    document_builder_version="v1",
                    index_identity_checksum=f"chk-handoff-{recovery_path}",
                    qdrant_collection=f"col_handoff_{recovery_path}",
                    status=FamilyModelSearchProfileStatus.ACTIVE,
                )
                db.add(profile)
                upsert_search_document(
                    db,
                    SearchDocumentPayload(
                        family_id=self.family.id,
                        entity_type="ingredient",
                        entity_id=entity_id,
                        title_text="白菜",
                        keyword_text="白菜",
                        detail_text="",
                        semantic_text="食材：白菜",
                        metadata_json={},
                        content_hash=f"hash-handoff-{recovery_path}",
                    ),
                )
                db.flush()
                doc = db.scalar(
                    select(SearchDocument).where(
                        SearchDocument.family_id == self.family.id,
                        SearchDocument.entity_id == entity_id,
                    )
                )
                assert doc is not None
                db.add(
                    FamilySearchProfileDocument(
                        id=f"pdoc-handoff-{recovery_path}",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        search_document_id=doc.id,
                        content_hash=doc.content_hash,
                        generation=1,
                        status="pending",
                    )
                )
                db.add(
                    SearchIndexJob(
                        id=job_id,
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-handoff",
                        document_generation=1,
                        user_id=self.user.id,
                        status="queued",
                        entity_type="ingredient",
                        entity_id=entity_id,
                        target_name="白菜",
                        vector_status="pending",
                        attempt_count=0,
                    )
                )
                db.commit()

            class _CountingEmbeddingClient:
                def __init__(self) -> None:
                    self.calls = 0

                def embed_text(self, text: str, **kwargs):
                    self.calls += 1
                    return MeteredEmbeddingResult(
                        vectors=[[0.25, 0.75]],
                        usage_event_id=None,
                    )

            class _CrashOnceVectorStore:
                def __init__(self) -> None:
                    self.upserts: list[list[float]] = []
                    self.crashed = False

                def ensure_collection(self, *, vector_size: int) -> None:
                    assert vector_size == 2

                def upsert_point(
                    self, *, point_id: str, vector: list[float], payload: dict[str, object]
                ) -> None:
                    if not self.crashed:
                        self.crashed = True
                        raise SystemExit(1)
                    self.upserts.append(vector)

            embedding_client = _CountingEmbeddingClient()
            vector_store = _CrashOnceVectorStore()

            with self.SessionLocal() as db:
                self.assertEqual(claim_pending_search_index_jobs(db, limit=5), [job_id])
            with self.assertRaises(SystemExit):
                process_search_index_job(
                    job_id,
                    session_factory=self.SessionLocal,
                    claimed=True,
                    embedding_client=embedding_client,
                    vector_store=vector_store,
                )
            self.assertEqual(embedding_client.calls, 1)

            with self.SessionLocal() as db:
                crashed_job = db.get(SearchIndexJob, job_id)
                assert crashed_job is not None
                crashed_job.locked_at = utcnow() - (
                    JOB_LOCK_STALE_AFTER + timedelta(minutes=1)
                )
                db.commit()

            if recovery_path == "startup_recovery":
                with self.SessionLocal() as db:
                    self.assertGreaterEqual(recover_interrupted_search_index_jobs(db), 1)
            with self.SessionLocal() as db:
                self.assertEqual(claim_pending_search_index_jobs(db, limit=5), [job_id])
            process_search_index_job(
                job_id,
                session_factory=self.SessionLocal,
                claimed=True,
                embedding_client=embedding_client,
                vector_store=vector_store,
            )

            self.assertEqual(embedding_client.calls, 1)
            self.assertEqual(vector_store.upserts, [[0.25, 0.75]])
            with self.SessionLocal() as db:
                done_job = db.get(SearchIndexJob, job_id)
                pdoc = db.get(FamilySearchProfileDocument, f"pdoc-handoff-{recovery_path}")
                assert done_job is not None and pdoc is not None
                self.assertEqual(done_job.status, "succeeded")
                self.assertEqual(pdoc.status, "indexed")

    def test_pre_send_credential_failure_overrides_pending_dispatch_marker_and_retries(
        self,
    ) -> None:
        from app.services.search.embeddings import (
            EmbeddingUnavailableError,
            MeteredEmbeddingResult,
        )

        with self.SessionLocal() as db:
            profile = FamilySearchProfile(
                id="profile-cred-retry",
                family_id=self.family.id,
                provider_profile_id="provider-cred-retry",
                provider_profile_version_id="pver-cred-retry",
                adapter_kind="openai_compatible_http",
                embedding_model="embed-cred",
                dimensions=2,
                distance="Cosine",
                document_builder_version="v1",
                index_identity_checksum="chk-cred-retry",
                qdrant_collection="col_cred_retry",
                status=FamilyModelSearchProfileStatus.ACTIVE,
            )
            db.add(profile)
            upsert_search_document(
                db,
                SearchDocumentPayload(
                    family_id=self.family.id,
                    entity_type="ingredient",
                    entity_id="ing-cred-retry",
                    title_text="菠菜",
                    keyword_text="菠菜",
                    detail_text="",
                    semantic_text="食材：菠菜",
                    metadata_json={},
                    content_hash="hash-cred-retry",
                ),
            )
            db.flush()
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_id == "ing-cred-retry",
                )
            )
            assert doc is not None
            db.add(
                FamilySearchProfileDocument(
                    id="pdoc-cred-retry",
                    family_id=self.family.id,
                    search_profile_id=profile.id,
                    search_document_id=doc.id,
                    content_hash=doc.content_hash,
                    generation=1,
                    status="pending",
                )
            )
            db.add(
                SearchIndexJob(
                    id="job-cred-retry",
                    family_id=self.family.id,
                    search_profile_id=profile.id,
                    price_version_id="price-cred",
                    document_generation=1,
                    user_id=self.user.id,
                    status="queued",
                    entity_type="ingredient",
                    entity_id="ing-cred-retry",
                    target_name="菠菜",
                    vector_status="pending",
                    attempt_count=0,
                )
            )
            db.commit()

        class _FlakyCredEmbeddingClient:
            def __init__(self) -> None:
                self.calls = 0

            def embed_text(self, text: str, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise EmbeddingUnavailableError(
                        "family_model_secret_unavailable",
                        code="family_model_secret_unavailable",
                        safe_detail="当前嵌入服务的凭据不可用",
                        request_sent=False,
                        execution_certainty="confirmed_not_executed",
                    )
                return MeteredEmbeddingResult(vectors=[[0.5, 0.5]], usage_event_id=None)

        class _OkVectorStore:
            def __init__(self) -> None:
                self.upserts: list[list[float]] = []

            def ensure_collection(self, *, vector_size: int) -> None:
                assert vector_size == 2

            def upsert_point(
                self, *, point_id: str, vector: list[float], payload: dict[str, object]
            ) -> None:
                self.upserts.append(vector)

        client = _FlakyCredEmbeddingClient()
        store = _OkVectorStore()

        with self.SessionLocal() as db:
            self.assertEqual(claim_pending_search_index_jobs(db, limit=5), ["job-cred-retry"])
        process_search_index_job(
            "job-cred-retry",
            session_factory=self.SessionLocal,
            claimed=True,
            embedding_client=client,
            vector_store=store,
        )
        with self.SessionLocal() as db:
            failed_job = db.get(SearchIndexJob, "job-cred-retry")
            assert failed_job is not None
            self.assertEqual(failed_job.status, "failed")
            self.assertIs(failed_job.request_sent, False)
            self.assertEqual(failed_job.execution_certainty, "confirmed_not_executed")
            failed_job.updated_at = utcnow() - timedelta(minutes=1)
            db.commit()

        with self.SessionLocal() as db:
            self.assertEqual(claim_pending_search_index_jobs(db, limit=5), ["job-cred-retry"])
        process_search_index_job(
            "job-cred-retry",
            session_factory=self.SessionLocal,
            claimed=True,
            embedding_client=client,
            vector_store=store,
        )
        self.assertEqual(client.calls, 2)
        self.assertEqual(store.upserts, [[0.5, 0.5]])
        with self.SessionLocal() as db:
            done_job = db.get(SearchIndexJob, "job-cred-retry")
            assert done_job is not None
            self.assertEqual(done_job.status, "succeeded")
            self.assertIsNone(done_job.request_sent)
            self.assertIsNone(done_job.execution_certainty)

    def _seed_confirmed_embedding_usage_event(
        self,
        db,
        *,
        attempt_key: str,
        suffix: str,
    ) -> str:
        from decimal import Decimal

        from app.core.enums import (
            ModelUsageCapability,
            ModelUsageExecutionCertainty,
            ModelUsageMeasurementStatus,
            ModelUsagePricingStatus,
            ModelUsageProviderOutcome,
            ModelUsageSubjectKind,
        )
        from app.models.model_usage import ModelUsageEvent, ModelUsageSubject

        now = utcnow()
        subject = ModelUsageSubject(
            id=f"mus-{suffix}",
            subject_key=f"sk-{suffix}",
            family_id=self.family.id,
            user_id=None,
            subject_kind=ModelUsageSubjectKind.SYSTEM,
            dimension_key=f"system:{suffix}",
        )
        event = ModelUsageEvent(
            id=f"usage-event-{suffix}",
            recovery_source="simple",
            attempt_key=attempt_key,
            fingerprint=f"fp-{suffix}",
            client_attempt_id=attempt_key,
            family_id=self.family.id,
            subject_id=subject.id,
            subject_key=f"sk-{suffix}",
            capability=ModelUsageCapability.EMBEDDING,
            provider="provider-test",
            requested_model="text-embedding-v4",
            reported_model="text-embedding-v4",
            billing_model="text-embedding-v4",
            variant_key="search",
            billing_scheme_key="embedding-token-v1",
            pricing_status=ModelUsagePricingStatus.PRICED,
            period_start=now - timedelta(days=1),
            period_end=now + timedelta(days=29),
            provider_outcome=ModelUsageProviderOutcome.SUCCEEDED,
            execution_certainty=ModelUsageExecutionCertainty.CONFIRMED_EXECUTED,
            measurement_status=ModelUsageMeasurementStatus.EXACT,
            cost_cny=Decimal("0"),
            dispatched_at=now - timedelta(hours=2),
            completed_at=now - timedelta(hours=2),
        )
        db.add_all([subject, event])
        db.flush()
        return event.id

    def test_active_jobs_hide_superseded_failures_and_expose_can_retry(self) -> None:
        from app.services.search.jobs import EMBEDDING_OUTPUT_UNAVAILABLE

        now = utcnow()
        with self.SessionLocal() as db:
            profile = FamilySearchProfile(
                id="profile-active-filter",
                family_id=self.family.id,
                provider_profile_id="provider-active-filter",
                provider_profile_version_id="pver-active-filter",
                adapter_kind="openai_compatible_http",
                embedding_model="embed-filter",
                dimensions=2,
                distance="Cosine",
                document_builder_version="v1",
                index_identity_checksum="chk-active-filter",
                qdrant_collection="col_active_filter",
                status=FamilyModelSearchProfileStatus.ACTIVE,
            )
            db.add(profile)
            for entity_id, title in (
                ("recipe-superseded", "虫草花蒸鸡翅"),
                ("recipe-unrecoverable", "可乐鸡翅"),
                ("recipe-handoff-retry", "糖醋里脊"),
            ):
                upsert_search_document(
                    db,
                    SearchDocumentPayload(
                        family_id=self.family.id,
                        entity_type="recipe",
                        entity_id=entity_id,
                        title_text=title,
                        keyword_text=title,
                        detail_text="",
                        semantic_text=f"菜谱：{title}",
                        metadata_json={},
                        content_hash=f"hash-{entity_id}",
                    ),
                )
            db.flush()
            docs = {
                doc.entity_id: doc
                for doc in db.scalars(
                    select(SearchDocument).where(
                        SearchDocument.family_id == self.family.id,
                        SearchDocument.entity_id.in_(
                            ("recipe-superseded", "recipe-unrecoverable", "recipe-handoff-retry")
                        ),
                    )
                )
            }
            db.add_all(
                [
                    FamilySearchProfileDocument(
                        id="pdoc-superseded",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        search_document_id=docs["recipe-superseded"].id,
                        content_hash=docs["recipe-superseded"].content_hash,
                        generation=2,
                        status="indexed",
                        indexed_at=now - timedelta(minutes=20),
                    ),
                    FamilySearchProfileDocument(
                        id="pdoc-unrecoverable",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        search_document_id=docs["recipe-unrecoverable"].id,
                        content_hash=docs["recipe-unrecoverable"].content_hash,
                        generation=1,
                        status="failed",
                        error_code=EMBEDDING_OUTPUT_UNAVAILABLE,
                    ),
                    FamilySearchProfileDocument(
                        id="pdoc-handoff-retry",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        search_document_id=docs["recipe-handoff-retry"].id,
                        content_hash=docs["recipe-handoff-retry"].content_hash,
                        generation=1,
                        status="pending_handoff",
                        vector_json=[0.1, 0.2],
                        vector_dimensions=2,
                        error_code="search_vector_unavailable",
                    ),
                ]
            )
            handoff_event_id = self._seed_confirmed_embedding_usage_event(
                db,
                attempt_key="attempt-handoff-retry",
                suffix="handoff-retry",
            )
            db.add_all(
                [
                    SearchIndexJob(
                        id="job-stale-failed",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-filter",
                        document_generation=1,
                        user_id=self.user.id,
                        status="failed",
                        entity_type="recipe",
                        entity_id="recipe-superseded",
                        target_name="虫草花蒸鸡翅",
                        vector_status="failed",
                        error="嵌入结果无法恢复，请更新内容后重试",
                        error_code=EMBEDDING_OUTPUT_UNAVAILABLE,
                        attempt_count=MAX_ATTEMPTS,
                        created_at=now - timedelta(hours=3),
                        completed_at=now - timedelta(minutes=1),
                        updated_at=now - timedelta(minutes=1),
                    ),
                    SearchIndexJob(
                        id="job-newer-succeeded",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-filter",
                        document_generation=2,
                        user_id=self.user.id,
                        status="succeeded",
                        entity_type="recipe",
                        entity_id="recipe-superseded",
                        target_name="虫草花蒸鸡翅",
                        vector_status="indexed",
                        attempt_count=1,
                        created_at=now - timedelta(hours=1),
                        completed_at=now - timedelta(minutes=20),
                        updated_at=now - timedelta(minutes=20),
                    ),
                    SearchIndexJob(
                        id="job-unrecoverable-failed",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-filter",
                        document_generation=1,
                        user_id=self.user.id,
                        status="failed",
                        entity_type="recipe",
                        entity_id="recipe-unrecoverable",
                        target_name="可乐鸡翅",
                        vector_status="failed",
                        error="嵌入结果无法恢复，请更新内容后重试",
                        error_code=EMBEDDING_OUTPUT_UNAVAILABLE,
                        attempt_count=MAX_ATTEMPTS,
                        created_at=now - timedelta(minutes=15),
                        completed_at=now - timedelta(minutes=10),
                        updated_at=now - timedelta(minutes=10),
                    ),
                    SearchIndexJob(
                        id="job-handoff-failed",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-filter",
                        document_generation=1,
                        user_id=self.user.id,
                        status="failed",
                        entity_type="recipe",
                        entity_id="recipe-handoff-retry",
                        target_name="糖醋里脊",
                        vector_status="pending",
                        usage_attempt_key="attempt-handoff-retry",
                        usage_event_id=handoff_event_id,
                        error="搜索向量服务暂时不可用，内容已保存，服务恢复后会自动补写",
                        error_code="search_vector_unavailable",
                        attempt_count=1,
                        created_at=now - timedelta(minutes=10),
                        completed_at=now - timedelta(minutes=5),
                        updated_at=now - timedelta(minutes=5),
                    ),
                    SearchIndexJob(
                        id="job-delete-failed",
                        family_id=self.family.id,
                        search_profile_id=None,
                        user_id=self.user.id,
                        status="failed",
                        entity_type="recipe",
                        entity_id="recipe-superseded",
                        target_name="虫草花蒸鸡翅",
                        vector_status="delete_pending",
                        error="搜索向量删除暂时不可用",
                        error_code="search_vector_unavailable",
                        created_at=now - timedelta(hours=2),
                        completed_at=now - timedelta(minutes=2),
                        updated_at=now - timedelta(minutes=2),
                    ),
                ]
            )
            db.commit()

        active_response = self.client.get("/api/search/index-jobs/active")
        self.assertEqual(active_response.status_code, 200)
        by_id = {item["job_id"]: item for item in active_response.json()}
        self.assertNotIn("job-stale-failed", by_id)
        self.assertIn("job-newer-succeeded", by_id)
        self.assertIs(by_id["job-newer-succeeded"]["can_retry"], False)
        self.assertIn("job-unrecoverable-failed", by_id)
        self.assertIs(by_id["job-unrecoverable-failed"]["can_retry"], False)
        self.assertIn("job-handoff-failed", by_id)
        self.assertIs(by_id["job-handoff-failed"]["can_retry"], True)
        self.assertIn("job-delete-failed", by_id)
        self.assertIs(by_id["job-delete-failed"]["can_retry"], True)

    def test_stale_failed_profile_job_after_newer_success_never_clobbers_indexed_document(
        self,
    ) -> None:
        from app.services.search.jobs import EMBEDDING_OUTPUT_UNAVAILABLE

        now = utcnow()
        with self.SessionLocal() as db:
            profile = FamilySearchProfile(
                id="profile-no-clobber",
                family_id=self.family.id,
                provider_profile_id="provider-no-clobber",
                provider_profile_version_id="pver-no-clobber",
                adapter_kind="openai_compatible_http",
                embedding_model="embed-no-clobber",
                dimensions=2,
                distance="Cosine",
                document_builder_version="v1",
                index_identity_checksum="chk-no-clobber",
                qdrant_collection="col_no_clobber",
                status=FamilyModelSearchProfileStatus.ACTIVE,
                total_documents=1,
                indexed_documents=1,
                failed_documents=0,
            )
            db.add(profile)
            upsert_search_document(
                db,
                SearchDocumentPayload(
                    family_id=self.family.id,
                    entity_type="recipe",
                    entity_id="recipe-no-clobber",
                    title_text="韩式甜辣炸鸡翅",
                    keyword_text="韩式甜辣炸鸡翅",
                    detail_text="",
                    semantic_text="菜谱：韩式甜辣炸鸡翅",
                    metadata_json={},
                    content_hash="hash-no-clobber",
                ),
            )
            db.flush()
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_id == "recipe-no-clobber",
                )
            )
            assert doc is not None
            db.add(
                FamilySearchProfileDocument(
                    id="pdoc-no-clobber",
                    family_id=self.family.id,
                    search_profile_id=profile.id,
                    search_document_id=doc.id,
                    content_hash=doc.content_hash,
                    generation=2,
                    status="indexed",
                    vector_json=None,
                    indexed_at=now - timedelta(minutes=10),
                )
            )
            event_id_1 = self._seed_confirmed_embedding_usage_event(
                db,
                attempt_key="attempt-stale-worker",
                suffix="stale-worker",
            )
            event_id_2 = self._seed_confirmed_embedding_usage_event(
                db,
                attempt_key="attempt-stale-manual",
                suffix="stale-manual",
            )
            db.add_all(
                [
                    SearchIndexJob(
                        id="job-stale-worker-reclaim",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-no-clobber",
                        document_generation=2,
                        user_id=self.user.id,
                        status="failed",
                        entity_type="recipe",
                        entity_id="recipe-no-clobber",
                        target_name="韩式甜辣炸鸡翅",
                        vector_status="pending",
                        usage_attempt_key="attempt-stale-worker",
                        usage_event_id=event_id_1,
                        error="搜索向量服务暂时不可用",
                        error_code="search_vector_unavailable",
                        attempt_count=1,
                        created_at=now - timedelta(hours=3),
                        started_at=now - timedelta(hours=3),
                        completed_at=now - timedelta(hours=2),
                        updated_at=now - timedelta(hours=2),
                    ),
                    SearchIndexJob(
                        id="job-stale-manual-retry",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-no-clobber",
                        document_generation=2,
                        user_id=self.user.id,
                        status="failed",
                        entity_type="recipe",
                        entity_id="recipe-no-clobber",
                        target_name="韩式甜辣炸鸡翅",
                        vector_status="failed",
                        usage_attempt_key="attempt-stale-manual",
                        usage_event_id=event_id_2,
                        error="嵌入结果无法恢复，请更新内容后重试",
                        error_code=EMBEDDING_OUTPUT_UNAVAILABLE,
                        attempt_count=MAX_ATTEMPTS,
                        created_at=now - timedelta(hours=3),
                        completed_at=now - timedelta(hours=2),
                        updated_at=now - timedelta(hours=2),
                    ),
                    SearchIndexJob(
                        id="job-fresh-indexed",
                        family_id=self.family.id,
                        search_profile_id=profile.id,
                        price_version_id="price-no-clobber",
                        document_generation=2,
                        user_id=self.user.id,
                        status="succeeded",
                        entity_type="recipe",
                        entity_id="recipe-no-clobber",
                        target_name="韩式甜辣炸鸡翅",
                        vector_status="indexed",
                        attempt_count=1,
                        created_at=now - timedelta(minutes=15),
                        completed_at=now - timedelta(minutes=10),
                        updated_at=now - timedelta(minutes=10),
                    ),
                ]
            )
            db.commit()

        class _NeverCallEmbeddingClient:
            def embed_text(self, text: str, **kwargs):
                raise AssertionError("stale job must never invoke embedding provider")

        # 1. Worker reclaim of stale Qdrant-retry job must settle cleanly without clobbering indexed doc.
        with self.SessionLocal() as db:
            claimed = claim_pending_search_index_jobs(db, limit=5)
        self.assertEqual(claimed, ["job-stale-worker-reclaim"])
        process_search_index_job(
            "job-stale-worker-reclaim",
            session_factory=self.SessionLocal,
            claimed=True,
            embedding_client=_NeverCallEmbeddingClient(),
        )
        with self.SessionLocal() as db:
            settled = db.get(SearchIndexJob, "job-stale-worker-reclaim")
            pdoc = db.get(FamilySearchProfileDocument, "pdoc-no-clobber")
            prof = db.get(FamilySearchProfile, profile.id)
            assert settled is not None and pdoc is not None and prof is not None
            self.assertEqual(settled.status, "succeeded")
            self.assertEqual(settled.vector_status, "skipped")
            self.assertIsNone(settled.error_code)
            self.assertEqual(pdoc.status, "indexed")
            self.assertEqual(prof.indexed_documents, 1)
            self.assertEqual(prof.failed_documents, 0)

        # 2. Manual retry on stale failed job whose document is already indexed settles cleanly too.
        retry_resp = self.client.post("/api/search/index-jobs/job-stale-manual-retry/retry")
        self.assertEqual(retry_resp.status_code, 200)
        self.assertEqual(retry_resp.json()["status"], "succeeded")
        self.assertEqual(retry_resp.json()["vector_status"], "skipped")
        self.assertIs(retry_resp.json()["can_retry"], False)
        with self.SessionLocal() as db:
            pdoc = db.get(FamilySearchProfileDocument, "pdoc-no-clobber")
            assert pdoc is not None
            self.assertEqual(pdoc.status, "indexed")

    def test_manual_retry_rejects_unrecoverable_embedding_output_and_preserves_state(
        self,
    ) -> None:
        from app.services.search.jobs import EMBEDDING_OUTPUT_UNAVAILABLE

        now = utcnow()
        original_completed_at = now - timedelta(minutes=30)
        with self.SessionLocal() as db:
            profile = FamilySearchProfile(
                id="profile-unrecoverable-retry",
                family_id=self.family.id,
                provider_profile_id="provider-unrec",
                provider_profile_version_id="pver-unrec",
                adapter_kind="openai_compatible_http",
                embedding_model="embed-unrec",
                dimensions=2,
                distance="Cosine",
                document_builder_version="v1",
                index_identity_checksum="chk-unrec",
                qdrant_collection="col_unrec",
                status=FamilyModelSearchProfileStatus.ACTIVE,
            )
            db.add(profile)
            upsert_search_document(
                db,
                SearchDocumentPayload(
                    family_id=self.family.id,
                    entity_type="recipe",
                    entity_id="recipe-unrec-only",
                    title_text="家常可乐鸡翅",
                    keyword_text="家常可乐鸡翅",
                    detail_text="",
                    semantic_text="菜谱：家常可乐鸡翅",
                    metadata_json={},
                    content_hash="hash-unrec-only",
                ),
            )
            db.flush()
            doc = db.scalar(
                select(SearchDocument).where(
                    SearchDocument.family_id == self.family.id,
                    SearchDocument.entity_id == "recipe-unrec-only",
                )
            )
            assert doc is not None
            db.add(
                FamilySearchProfileDocument(
                    id="pdoc-unrec-only",
                    family_id=self.family.id,
                    search_profile_id=profile.id,
                    search_document_id=doc.id,
                    content_hash=doc.content_hash,
                    generation=1,
                    status="failed",
                    error_code=EMBEDDING_OUTPUT_UNAVAILABLE,
                )
            )
            event_id = self._seed_confirmed_embedding_usage_event(
                db,
                attempt_key="attempt-unrec-only",
                suffix="unrec-only",
            )
            db.add(
                SearchIndexJob(
                    id="job-unrec-only",
                    family_id=self.family.id,
                    search_profile_id=profile.id,
                    price_version_id="price-unrec",
                    document_generation=1,
                    user_id=self.user.id,
                    status="failed",
                    entity_type="recipe",
                    entity_id="recipe-unrec-only",
                    target_name="家常可乐鸡翅",
                    vector_status="failed",
                    usage_attempt_key="attempt-unrec-only",
                    usage_event_id=event_id,
                    error="嵌入结果无法恢复，请更新内容后重试",
                    error_code=EMBEDDING_OUTPUT_UNAVAILABLE,
                    attempt_count=MAX_ATTEMPTS,
                    created_at=now - timedelta(minutes=35),
                    completed_at=original_completed_at,
                    updated_at=original_completed_at,
                )
            )
            db.commit()

        get_resp = self.client.get("/api/search/index-jobs/job-unrec-only")
        self.assertEqual(get_resp.status_code, 200)
        self.assertIs(get_resp.json()["can_retry"], False)

        retry_resp = self.client.post("/api/search/index-jobs/job-unrec-only/retry")
        self.assertEqual(retry_resp.status_code, 400)
        with self.SessionLocal() as db:
            job = db.get(SearchIndexJob, "job-unrec-only")
            assert job is not None
            self.assertEqual(job.status, "failed")
            self.assertEqual(
                job.completed_at.replace(tzinfo=timezone.utc),
                original_completed_at.replace(tzinfo=timezone.utc),
            )
