from __future__ import annotations

from datetime import timedelta
from io import BytesIO
import os
from pathlib import Path
from threading import Barrier, Thread
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlparse

from fastapi import HTTPException, UploadFile
from PIL import Image
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app import models  # noqa: F401
from app.ai.images.jobs import (
    _bind_persisted_generated_image,
    retry_failed_image_generation_job,
)
from app.core.enums import FoodType, ImageGenerationMode, MediaEntityType, MediaSource
from app.core.utils import utcnow
from app.db.transactions import commit_session
from app.models.domain import AIImageGenerationJob, Base, Family, Food, MediaAsset, User
from app.services.media import (
    bind_media_assets,
    delete_media_file,
    get_family_media_usage_bytes,
    save_upload,
)
from app.services.media_gc import collect_orphan_media_assets

pytestmark = pytest.mark.mysql


def _require_test_mysql_url() -> str:
    url = (os.environ.get("CULINA_TEST_MYSQL_URL") or "").strip()
    if not url:
        pytest.skip("CULINA_TEST_MYSQL_URL is not set")
    parsed = urlparse(url)
    database = (parsed.path or "").lstrip("/")
    if not database or not database.endswith("_test"):
        pytest.fail("CULINA_TEST_MYSQL_URL database name must end with _test")
    return url


def _make_png(width: int = 8, height: int = 6) -> bytes:
    output = BytesIO()
    Image.new("RGB", (width, height), (210, 107, 51)).save(output, format="PNG")
    return output.getvalue()


def _local_settings(storage_root: Path, *, quota_bytes: int) -> SimpleNamespace:
    return SimpleNamespace(
        media_storage_backend="local",
        media_local_root=str(storage_root),
        media_max_upload_bytes=10 * 1024 * 1024,
        media_max_image_pixels=36_000_000,
        media_family_quota_bytes=quota_bytes,
        media_gc_orphan_ttl_hours=24,
        media_gc_batch_size=100,
    )


def test_mysql_media_gc_and_bind_only_retry_have_consistent_lock_order(tmp_path: Path) -> None:
    url = _require_test_mysql_url()
    engine = create_engine(url, poolclass=NullPool, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    storage_root = tmp_path / "media"
    storage_root.mkdir()
    settings = _local_settings(storage_root, quota_bytes=2 * 1024 * 1024 * 1024)
    now = utcnow()

    try:
        with SessionLocal() as db:
            db.add_all(
                [
                    Family(id="fam-gc-mysql", name="并发家庭", motto="", location=""),
                    User(
                        id="user-gc-mysql",
                        username="gc_mysql",
                        display_name="GC",
                        avatar_seed="G",
                        is_active=True,
                    ),
                ]
            )
            db.commit()

        for round_idx in range(5):
            food_id = f"food-gc-{round_idx}"
            media_id = f"photo-gc-{round_idx}"
            job_id = f"job-gc-{round_idx}"
            file_rel = f"fam-gc-mysql/gen-{round_idx}.png"
            full_path = storage_root / file_rel
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_bytes(b"generated-image")

            with SessionLocal() as db:
                db.add_all(
                    [
                        Food(
                            id=food_id,
                            family_id="fam-gc-mysql",
                            name=f"菜品-{round_idx}",
                            type=FoodType.PACKAGED,
                            created_by="user-gc-mysql",
                            updated_by="user-gc-mysql",
                        ),
                        MediaAsset(
                            id=media_id,
                            family_id="fam-gc-mysql",
                            name="gen.png",
                            url=f"/media/{file_rel}",
                            file_path=file_rel,
                            source=MediaSource.AI,
                            alt="gen",
                            size_bytes=15,
                            created_at=now - timedelta(hours=48),
                        ),
                        AIImageGenerationJob(
                            id=job_id,
                            family_id="fam-gc-mysql",
                            user_id="user-gc-mysql",
                            status="failed",
                            error_code="image_bind_failed",
                            provider_execution_status="confirmed",
                            request_payload={
                                "mode": ImageGenerationMode.TEXT.value,
                                "entity_type": MediaEntityType.FOOD.value,
                                "title": f"菜品-{round_idx}",
                            },
                            target_entity_type="food",
                            target_entity_id=food_id,
                            generated_media_id=media_id,
                            bind_status="pending",
                            created_at=now - timedelta(hours=48),
                            updated_at=now - timedelta(hours=48),
                        ),
                    ]
                )
                db.commit()

            barrier = Barrier(2)
            errors: list[BaseException] = []

            def run_bind_retry() -> None:
                try:
                    barrier.wait(timeout=5)
                    with SessionLocal() as db:
                        retried = retry_failed_image_generation_job(
                            db,
                            family_id="fam-gc-mysql",
                            job_id=job_id,
                        )
                        assert retried is not None
                        db.commit()
                    assert _bind_persisted_generated_image(job_id, session_factory=SessionLocal)
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            def run_gc() -> None:
                try:
                    barrier.wait(timeout=5)
                    collect_orphan_media_assets(session_factory=SessionLocal, now=now)
                except BaseException as exc:  # pragma: no cover - surfaced below
                    errors.append(exc)

            with (
                patch("app.services.media.get_settings", return_value=settings),
                patch("app.services.media_gc.get_settings", return_value=settings),
            ):
                t1 = Thread(target=run_bind_retry)
                t2 = Thread(target=run_gc)
                t1.start()
                t2.start()
                t1.join(timeout=15)
                t2.join(timeout=15)

            assert not errors, f"Unexpected concurrent lock error on round {round_idx}: {errors!r}"
            assert full_path.exists()
            with SessionLocal() as db:
                asset = db.get(MediaAsset, media_id)
                job = db.get(AIImageGenerationJob, job_id)
                assert asset is not None and job is not None
                assert job.status == "succeeded"
                assert asset.entity_type == "food"
                assert asset.entity_id == food_id
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_mysql_media_gc_skips_protected_head_rows_with_small_batch_size(tmp_path: Path) -> None:
    url = _require_test_mysql_url()
    engine = create_engine(url, poolclass=NullPool, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    storage_root = tmp_path / "media"
    storage_root.mkdir()
    settings = _local_settings(storage_root, quota_bytes=2 * 1024 * 1024 * 1024)
    now = utcnow()

    def _seed(rel: str) -> Path:
        p = storage_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"abc")
        return p

    protected_1 = _seed("fam-batch/protected-1.png")
    protected_2 = _seed("fam-batch/protected-2.png")
    orphan_3 = _seed("fam-batch/orphan-3.png")

    try:
        with SessionLocal() as db:
            db.add_all(
                [
                    Family(id="fam-batch", name="批次家庭", motto="", location=""),
                    User(id="user-batch", username="batch_u", display_name="B", avatar_seed="B", is_active=True),
                    MediaAsset(
                        id="photo-b1",
                        family_id="fam-batch",
                        name="1.png",
                        url="/media/fam-batch/protected-1.png",
                        file_path="fam-batch/protected-1.png",
                        source=MediaSource.UPLOAD,
                        alt="1",
                        created_at=now - timedelta(hours=72),
                    ),
                    MediaAsset(
                        id="photo-b2",
                        family_id="fam-batch",
                        name="2.png",
                        url="/media/fam-batch/protected-2.png",
                        file_path="fam-batch/protected-2.png",
                        source=MediaSource.AI,
                        alt="2",
                        created_at=now - timedelta(hours=60),
                    ),
                    MediaAsset(
                        id="photo-b3",
                        family_id="fam-batch",
                        name="3.png",
                        url="/media/fam-batch/orphan-3.png",
                        file_path="fam-batch/orphan-3.png",
                        source=MediaSource.UPLOAD,
                        alt="3",
                        created_at=now - timedelta(hours=48),
                    ),
                    AIImageGenerationJob(
                        id="job-b1",
                        family_id="fam-batch",
                        user_id="user-batch",
                        status="failed",
                        error_code="image_provider_request_rejected",
                        provider_execution_status="confirmed_not_executed",
                        reference_media_id="photo-b1",
                    ),
                    AIImageGenerationJob(
                        id="job-b2",
                        family_id="fam-batch",
                        user_id="user-batch",
                        status="failed",
                        error_code="image_bind_failed",
                        provider_execution_status="confirmed",
                        generated_media_id="photo-b2",
                    ),
                ]
            )
            db.commit()

        with (
            patch("app.services.media.get_settings", return_value=settings),
            patch("app.services.media_gc.get_settings", return_value=settings),
        ):
            result = collect_orphan_media_assets(session_factory=SessionLocal, batch_size=1, now=now)

        assert result.deleted_assets == 1
        assert result.deleted_objects == 1
        assert protected_1.exists()
        assert protected_2.exists()
        assert not orphan_3.exists()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_mysql_concurrent_uploads_enforce_family_media_quota_atomically(tmp_path: Path) -> None:
    url = _require_test_mysql_url()
    engine = create_engine(url, poolclass=NullPool, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    storage_root = tmp_path / "media"
    storage_root.mkdir()
    png_bytes = _make_png(12, 12)

    try:
        with SessionLocal() as db:
            db.add_all(
                [
                    Family(id="fam-quota-mysql", name="配额家庭", motto="", location=""),
                    User(id="user-quota-mysql", username="quota_u", display_name="Q", avatar_seed="Q", is_active=True),
                ]
            )
            db.commit()

        # Measure exact stored size (original + WebP variants) for one upload,
        # then set quota to allow strictly 1 upload and reject a 2nd concurrent one.
        probe_settings = _local_settings(storage_root, quota_bytes=10 * 1024 * 1024)
        with patch("app.services.media.get_settings", return_value=probe_settings):
            with SessionLocal() as db:
                probe_asset = save_upload(
                    db,
                    family_id="fam-quota-mysql",
                    user_id="user-quota-mysql",
                    upload=UploadFile(
                        filename="probe.png",
                        file=BytesIO(png_bytes),
                        headers={"content-type": "image/png"},
                    ),
                    source=MediaSource.UPLOAD,
                    alt="probe",
                )
                one_upload_bytes = probe_asset.size_bytes
                db.rollback()
                delete_media_file(probe_asset)

        strict_quota = one_upload_bytes + (one_upload_bytes // 2)
        strict_settings = _local_settings(storage_root, quota_bytes=strict_quota)
        barrier = Barrier(2)
        outcomes: list[tuple[str, int | str]] = []

        def worker(idx: int) -> None:
            with SessionLocal() as db:
                # Open an InnoDB REPEATABLE READ snapshot BEFORE the barrier,
                # mirroring get_current_auth() in a real FastAPI request.
                assert db.scalar(select(Family.id).where(Family.id == "fam-quota-mysql")) == "fam-quota-mysql"
                barrier.wait(timeout=5)
                try:
                    asset = save_upload(
                        db,
                        family_id="fam-quota-mysql",
                        user_id="user-quota-mysql",
                        upload=UploadFile(
                            filename=f"concurrent-{idx}.png",
                            file=BytesIO(png_bytes),
                            headers={"content-type": "image/png"},
                        ),
                        source=MediaSource.UPLOAD,
                        alt=f"concurrent-{idx}",
                    )
                    commit_session(db, on_error=lambda: delete_media_file(asset))
                    outcomes.append(("ok", asset.size_bytes))
                except HTTPException as exc:
                    db.rollback()
                    outcomes.append(("http", exc.status_code))
                except BaseException as exc:  # pragma: no cover - surfaced below
                    db.rollback()
                    outcomes.append(("err", repr(exc)))

        with patch("app.services.media.get_settings", return_value=strict_settings):
            t1 = Thread(target=worker, args=(1,))
            t2 = Thread(target=worker, args=(2,))
            t1.start()
            t2.start()
            t1.join(timeout=15)
            t2.join(timeout=15)

        assert sorted(outcomes) == [("http", 507), ("ok", one_upload_bytes)], f"Unexpected outcomes: {outcomes!r}"
        with SessionLocal() as db:
            final_usage = get_family_media_usage_bytes(db, family_id="fam-quota-mysql")
            assert final_usage == one_upload_bytes
            assert final_usage <= strict_quota
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_mysql_concurrent_bind_and_media_gc_never_overwrite_tombstone(tmp_path: Path) -> None:
    url = _require_test_mysql_url()
    engine = create_engine(url, poolclass=NullPool, future=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    storage_root = tmp_path / "media"
    storage_root.mkdir()
    settings = _local_settings(storage_root, quota_bytes=2 * 1024 * 1024 * 1024)
    now = utcnow()

    try:
        with SessionLocal() as db:
            db.add_all(
                [
                    Family(id="fam-race", name="并发绑定家庭", motto="", location=""),
                    User(id="user-race", username="race_u", display_name="R", avatar_seed="R", is_active=True),
                ]
            )
            db.commit()

        for round_idx in range(5):
            food_id = f"food-race-{round_idx}"
            media_id = f"photo-race-{round_idx}"
            file_rel = f"fam-race/race-{round_idx}.png"
            full_path = storage_root / file_rel
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_bytes(b"race-image-bytes")

            with SessionLocal() as db:
                db.add_all(
                    [
                        Food(
                            id=food_id,
                            family_id="fam-race",
                            name=f"并发食物-{round_idx}",
                            type=FoodType.PACKAGED,
                            created_by="user-race",
                            updated_by="user-race",
                        ),
                        MediaAsset(
                            id=media_id,
                            family_id="fam-race",
                            name="race.png",
                            url=f"/media/{file_rel}",
                            file_path=file_rel,
                            source=MediaSource.UPLOAD,
                            alt="race",
                            size_bytes=16,
                            created_at=now - timedelta(hours=48),
                        ),
                    ]
                )
                db.commit()

            barrier = Barrier(2)
            bind_result: list[tuple[str, int | None]] = []
            gc_errors: list[BaseException] = []

            def run_bind() -> None:
                with SessionLocal() as db:
                    # Open an InnoDB REPEATABLE READ snapshot BEFORE the barrier.
                    assert db.scalar(select(Family.id).where(Family.id == "fam-race")) == "fam-race"
                    barrier.wait(timeout=5)
                    try:
                        bind_media_assets(
                            db,
                            family_id="fam-race",
                            media_ids=[media_id],
                            entity_type="food",
                            entity_id=food_id,
                        )
                        db.commit()
                        bind_result.append(("bound", 200))
                    except HTTPException as exc:
                        db.rollback()
                        bind_result.append(("http", exc.status_code))
                    except BaseException as exc:  # pragma: no cover - surfaced below
                        db.rollback()
                        bind_result.append(("err", repr(exc)))

            def run_gc() -> None:
                try:
                    barrier.wait(timeout=5)
                    collect_orphan_media_assets(session_factory=SessionLocal, now=now)
                except BaseException as exc:  # pragma: no cover - surfaced below
                    gc_errors.append(exc)

            with (
                patch("app.services.media.get_settings", return_value=settings),
                patch("app.services.media_gc.get_settings", return_value=settings),
            ):
                t1 = Thread(target=run_bind)
                t2 = Thread(target=run_gc)
                t1.start()
                t2.start()
                t1.join(timeout=15)
                t2.join(timeout=15)

            assert not gc_errors, f"GC error on round {round_idx}: {gc_errors!r}"
            assert len(bind_result) == 1
            outcome, code = bind_result[0]
            with SessionLocal() as db:
                row = db.get(MediaAsset, media_id)
                if outcome == "bound":
                    # Bind won: row is bound to food AND storage file MUST still exist.
                    assert row is not None
                    assert row.entity_type == "food"
                    assert row.entity_id == food_id
                    assert full_path.exists()
                else:
                    # GC won: bind failed with 404, row is gone, AND storage file is gone.
                    assert (outcome, code) == ("http", 404), f"Unexpected bind outcome: {bind_result!r}"
                    assert row is None
                    assert not full_path.exists()
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()
