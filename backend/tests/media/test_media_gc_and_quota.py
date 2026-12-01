from __future__ import annotations

from datetime import timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException, UploadFile
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.enums import MediaSource
from app.core.utils import utcnow
from app.models.domain import AIImageGenerationJob, Base, Family, MediaAsset, User
from app.services.media import (
    bind_media_assets,
    get_family_media_usage_bytes,
    replace_media_assets,
    save_generated_asset,
    save_svg_asset,
    save_upload,
)
from app.services.media_gc import collect_orphan_media_assets


def _make_png(width: int = 8, height: int = 6) -> bytes:
    output = BytesIO()
    Image.new("RGB", (width, height), (210, 107, 51)).save(output, format="PNG")
    return output.getvalue()


@pytest.fixture()
def media_gc_env(tmp_path: Path):
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
        class_=Session,
    )
    with SessionLocal() as db:
        db.add_all(
            [
                Family(id="fam-a", name="家庭A", motto="", location=""),
                Family(id="fam-b", name="家庭B", motto="", location=""),
                User(id="user-a", username="ua", display_name="A", avatar_seed="A", is_active=True),
                User(id="user-b", username="ub", display_name="B", avatar_seed="B", is_active=True),
            ]
        )
        db.commit()

    storage_root = tmp_path / "media"
    storage_root.mkdir()
    try:
        yield SessionLocal, storage_root
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _local_settings(storage_root: Path, *, quota_bytes: int = 2 * 1024 * 1024 * 1024) -> SimpleNamespace:
    return SimpleNamespace(
        media_storage_backend="local",
        media_local_root=str(storage_root),
        media_max_upload_bytes=10 * 1024 * 1024,
        media_max_image_pixels=36_000_000,
        media_family_quota_bytes=quota_bytes,
        media_gc_orphan_ttl_hours=24,
        media_gc_batch_size=100,
    )


def test_family_media_quota_tracks_size_isolates_families_and_cleans_up_on_overflow(media_gc_env) -> None:
    SessionLocal, storage_root = media_gc_env
    png_bytes = _make_png()

    with patch("app.services.media.get_settings", return_value=_local_settings(storage_root, quota_bytes=50_000)):
        with SessionLocal() as db:
            upload = UploadFile(
                filename="dish.png",
                file=BytesIO(png_bytes),
                headers={"content-type": "image/png"},
            )
            asset = save_upload(
                db,
                family_id="fam-a",
                user_id="user-a",
                upload=upload,
                source=MediaSource.UPLOAD,
                alt="菜品",
            )
            db.commit()
            expected_variants = sum(v["byte_size"] for v in (asset.variants or {}).values())
            assert asset.size_bytes == len(png_bytes) + expected_variants
            assert get_family_media_usage_bytes(db, family_id="fam-a") == asset.size_bytes
            assert get_family_media_usage_bytes(db, family_id="fam-b") == 0

    # Set quota so raw payload fits, but original + variants exceed quota:
    # post-variant check must raise 507 and clean up written files.
    tight_quota = asset.size_bytes + len(png_bytes) + 1
    with patch("app.services.media.get_settings", return_value=_local_settings(storage_root, quota_bytes=tight_quota)):
        with SessionLocal() as db:
            before_files = set(storage_root.rglob("*"))
            with pytest.raises(HTTPException) as exc_info:
                save_generated_asset(
                    db,
                    family_id="fam-a",
                    user_id="user-a",
                    title="overflow",
                    binary_payload=png_bytes,
                    file_extension=".png",
                )
            assert exc_info.value.status_code == 507
            after_files = set(storage_root.rglob("*"))
            assert after_files - before_files == set()

            # Family B has its own quota and is unaffected by Family A's usage.
            svg_asset = save_svg_asset(
                db,
                family_id="fam-b",
                user_id="user-b",
                title="cover",
                svg_markup="<svg></svg>",
            )
            db.commit()
            assert svg_asset.size_bytes == len(b"<svg></svg>")

    # Quota=0 disables enforcement.
    with patch("app.services.media.get_settings", return_value=_local_settings(storage_root, quota_bytes=0)):
        with SessionLocal() as db:
            unlimited = save_svg_asset(
                db,
                family_id="fam-a",
                user_id="user-a",
                title="unlimited",
                svg_markup="<svg>ok</svg>",
            )
            db.commit()
            assert unlimited.size_bytes == len(b"<svg>ok</svg>")


def test_replace_and_bind_media_assets_maintain_detached_at_timestamp(media_gc_env) -> None:
    SessionLocal, _ = media_gc_env
    with SessionLocal() as db:
        first = MediaAsset(
            id="photo-1",
            family_id="fam-a",
            name="1.png",
            url="/media/fam-a/1.png",
            file_path="fam-a/1.png",
            source=MediaSource.UPLOAD,
            alt="1",
            entity_type="food",
            entity_id="food-1",
        )
        second = MediaAsset(
            id="photo-2",
            family_id="fam-a",
            name="2.png",
            url="/media/fam-a/2.png",
            file_path="fam-a/2.png",
            source=MediaSource.UPLOAD,
            alt="2",
            detached_at=utcnow() - timedelta(hours=5),
        )
        db.add_all([first, second])
        db.commit()

        replace_media_assets(db, family_id="fam-a", media_ids=["photo-2"], entity_type="food", entity_id="food-1")
        db.commit()

        first_after = db.get(MediaAsset, "photo-1")
        second_after = db.get(MediaAsset, "photo-2")
        assert first_after is not None and second_after is not None
        assert first_after.entity_type is None
        assert first_after.detached_at is not None
        assert second_after.entity_type == "food"
        assert second_after.detached_at is None

        bind_media_assets(db, family_id="fam-a", media_ids=["photo-1"], entity_type="recipe", entity_id="recipe-1")
        db.commit()
        assert db.get(MediaAsset, "photo-1").detached_at is None


def test_media_gc_respects_grace_period_shared_file_paths_and_active_image_jobs(media_gc_env) -> None:
    SessionLocal, storage_root = media_gc_env
    now = utcnow()
    settings = _local_settings(storage_root)

    def _seed_file(rel_path: str) -> Path:
        full = storage_root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(b"data")
        return full

    orphan_old_file = _seed_file("fam-a/orphan-old.png")
    orphan_old_thumb = _seed_file("fam-a/variants/photo-old/thumb.webp")
    orphan_fresh_file = _seed_file("fam-a/orphan-fresh.png")
    recently_detached_file = _seed_file("fam-a/recently-detached.png")
    shared_file = _seed_file("fam-a/shared-recipe.png")
    shared_card = _seed_file("fam-a/variants/photo-recipe-live/card.webp")
    job_ref_file = _seed_file("fam-a/job-ref.png")
    job_bind_failed_file = _seed_file("fam-a/job-bind-failed.png")
    job_done_ref_file = _seed_file("fam-a/job-done-ref.png")

    with SessionLocal() as db:
        db.add_all(
            [
                # 1. Expired never-bound orphan -> MUST be deleted (row + original + variant).
                MediaAsset(
                    id="photo-old",
                    family_id="fam-a",
                    name="old.png",
                    url="/media/fam-a/orphan-old.png",
                    file_path="fam-a/orphan-old.png",
                    source=MediaSource.UPLOAD,
                    alt="old",
                    variants={"thumb": {"url": "/media/fam-a/variants/photo-old/thumb.webp"}},
                    created_at=now - timedelta(hours=30),
                ),
                # 2. Fresh never-bound orphan (2h old) -> MUST be kept.
                MediaAsset(
                    id="photo-fresh",
                    family_id="fam-a",
                    name="fresh.png",
                    url="/media/fam-a/orphan-fresh.png",
                    file_path="fam-a/orphan-fresh.png",
                    source=MediaSource.UPLOAD,
                    alt="fresh",
                    created_at=now - timedelta(hours=2),
                ),
                # 3. 30-day-old asset detached only 1 hour ago -> MUST be kept for 24h grace period.
                MediaAsset(
                    id="photo-recently-detached",
                    family_id="fam-a",
                    name="detached.png",
                    url="/media/fam-a/recently-detached.png",
                    file_path="fam-a/recently-detached.png",
                    source=MediaSource.UPLOAD,
                    alt="detached",
                    created_at=now - timedelta(days=30),
                    detached_at=now - timedelta(hours=1),
                ),
                # 4a/4b. Shared file_path & variants: food duplicate is an expired orphan,
                # recipe row is still live -> delete ONLY orphan DB row, keep storage files!
                MediaAsset(
                    id="photo-recipe-live",
                    family_id="fam-a",
                    name="recipe.png",
                    url="/media/fam-a/shared-recipe.png",
                    file_path="fam-a/shared-recipe.png",
                    source=MediaSource.UPLOAD,
                    alt="recipe",
                    variants={"card": {"url": "/media/fam-a/variants/photo-recipe-live/card.webp"}},
                    entity_type="recipe",
                    entity_id="recipe-1",
                    created_at=now - timedelta(days=10),
                ),
                MediaAsset(
                    id="photo-food-dup-orphan",
                    family_id="fam-a",
                    name="recipe.png",
                    url="/media/fam-a/shared-recipe.png",
                    file_path="fam-a/shared-recipe.png",
                    source=MediaSource.UPLOAD,
                    alt="recipe",
                    variants={"card": {"url": "/media/fam-a/variants/photo-recipe-live/card.webp"}},
                    created_at=now - timedelta(days=10),
                    detached_at=now - timedelta(hours=48),
                ),
                # 5. Referenced by a running AIImageGenerationJob -> MUST be kept.
                MediaAsset(
                    id="photo-job-ref",
                    family_id="fam-a",
                    name="ref.png",
                    url="/media/fam-a/job-ref.png",
                    file_path="fam-a/job-ref.png",
                    source=MediaSource.UPLOAD,
                    alt="ref",
                    created_at=now - timedelta(hours=48),
                ),
                # 6. Referenced by a retryable image_bind_failed job -> MUST be kept.
                MediaAsset(
                    id="photo-job-bind-failed",
                    family_id="fam-a",
                    name="gen.png",
                    url="/media/fam-a/job-bind-failed.png",
                    file_path="fam-a/job-bind-failed.png",
                    source=MediaSource.AI,
                    alt="gen",
                    created_at=now - timedelta(hours=48),
                ),
                # 7. Referenced only by a succeeded job and >24h old -> safe to collect.
                MediaAsset(
                    id="photo-job-done-ref",
                    family_id="fam-a",
                    name="done-ref.png",
                    url="/media/fam-a/job-done-ref.png",
                    file_path="fam-a/job-done-ref.png",
                    source=MediaSource.UPLOAD,
                    alt="done-ref",
                    created_at=now - timedelta(hours=48),
                ),
                AIImageGenerationJob(
                    id="job-running",
                    family_id="fam-a",
                    user_id="user-a",
                    status="running",
                    reference_media_id="photo-job-ref",
                ),
                AIImageGenerationJob(
                    id="job-bind-failed",
                    family_id="fam-a",
                    user_id="user-a",
                    status="failed",
                    error_code="image_bind_failed",
                    generated_media_id="photo-job-bind-failed",
                ),
                AIImageGenerationJob(
                    id="job-done",
                    family_id="fam-a",
                    user_id="user-a",
                    status="succeeded",
                    reference_media_id="photo-job-done-ref",
                ),
            ]
        )
        db.commit()

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        result = collect_orphan_media_assets(session_factory=SessionLocal, now=now)

    assert result.deleted_assets == 3  # photo-old, photo-food-dup-orphan, photo-job-done-ref
    assert result.deleted_objects == 3  # orphan-old.png, orphan-old thumb, job-done-ref.png
    assert result.skipped_shared_objects == 2  # shared-recipe.png + shared card variant

    assert not orphan_old_file.exists()
    assert not orphan_old_thumb.exists()
    assert not job_done_ref_file.exists()

    # Protected & shared files MUST remain intact on disk.
    assert orphan_fresh_file.exists()
    assert recently_detached_file.exists()
    assert shared_file.exists()
    assert shared_card.exists()
    assert job_ref_file.exists()
    assert job_bind_failed_file.exists()

    with SessionLocal() as db:
        assert db.get(MediaAsset, "photo-old") is None
        assert db.get(MediaAsset, "photo-food-dup-orphan") is None
        assert db.get(MediaAsset, "photo-job-done-ref") is None
        assert db.get(MediaAsset, "photo-recipe-live") is not None
        assert db.get(MediaAsset, "photo-recently-detached") is not None
        assert db.get(MediaAsset, "photo-fresh") is not None
        assert db.get(MediaAsset, "photo-job-ref") is not None
        assert db.get(MediaAsset, "photo-job-bind-failed") is not None

        # Once the live recipe row is also detached past 24h, the shared files
        # are finally removed when the last reference is collected.
        live = db.get(MediaAsset, "photo-recipe-live")
        assert live is not None
        live.entity_type = None
        live.entity_id = None
        live.detached_at = now - timedelta(hours=30)
        db.commit()

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        second_sweep = collect_orphan_media_assets(session_factory=SessionLocal, now=now)

    assert second_sweep.deleted_assets == 1
    assert second_sweep.deleted_objects == 2
    assert not shared_file.exists()
    assert not shared_card.exists()
