from __future__ import annotations

from datetime import timedelta
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi import HTTPException, UploadFile
from fastapi.encoders import jsonable_encoder
from minio.error import S3Error
from PIL import Image
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.workflows.runner_support.attachments import build_user_message_parts
from app.core.enums import AiMode, MediaSource
from app.core.utils import utcnow
from app.models.domain import (
    AIConversation,
    AIImageGenerationJob,
    AIMessage,
    Base,
    Family,
    MediaAsset,
    User,
)
from app.services.media import (
    MEDIA_GC_DELETING_ENTITY_TYPE,
    bind_media_assets,
    get_family_media_usage_bytes,
    get_media_asset,
    replace_media_assets,
    save_generated_asset,
    save_svg_asset,
    save_upload,
)
from app.services.media_access_projection import rehydrate_media_access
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


def test_media_gc_preserves_chat_message_attachments_detached_from_entity_and_advances_cursor(
    media_gc_env,
) -> None:
    SessionLocal, storage_root = media_gc_env
    now = utcnow()
    settings = _local_settings(storage_root)

    def _seed_file(rel_path: str) -> Path:
        full = storage_root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(b"img-bytes")
        return full

    chat_file = _seed_file("fam-a/chat-photo.png")
    chat_thumb = _seed_file("fam-a/variants/photo-chat/thumb.webp")
    after_file = _seed_file("fam-a/after-orphan.png")

    with SessionLocal() as db:
        chat_asset = MediaAsset(
            id="photo-chat",
            family_id="fam-a",
            name="chat.png",
            url="/media/fam-a/chat-photo.png",
            file_path="fam-a/chat-photo.png",
            source=MediaSource.UPLOAD,
            alt="聊天上传图",
            variants={"thumb": {"url": "/media/fam-a/variants/photo-chat/thumb.webp", "byte_size": 10}},
            size_bytes=19,
            created_at=now - timedelta(hours=72),
            detached_at=now - timedelta(hours=25),
        )
        conversation = AIConversation(
            id="conv-chat-1",
            family_id="fam-a",
            owner_user_id="user-a",
            mode=AiMode.FOOD_QA,
            prompt="帮我记一下这个食物",
            response="",
            title="聊天附件",
            created_by="user-a",
        )
        message = AIMessage(
            id="msg-chat-1",
            family_id="fam-a",
            conversation_id=conversation.id,
            role="user",
            content="帮我记一下这个食物",
            content_type="parts",
            parts=jsonable_encoder(build_user_message_parts("帮我记一下这个食物", [chat_asset])),
            created_by="user-a",
        )
        after_asset = MediaAsset(
            id="photo-after",
            family_id="fam-a",
            name="after.png",
            url="/media/fam-a/after-orphan.png",
            file_path="fam-a/after-orphan.png",
            source=MediaSource.UPLOAD,
            alt="孤儿图",
            created_at=now - timedelta(hours=48),
            detached_at=now - timedelta(hours=30),
        )
        db.add_all([chat_asset, conversation, message, after_asset])
        db.commit()

    # Even with batch_size=1, GC must skip photo-chat (referenced by AIMessage)
    # and advance to reclaim photo-after without starving the batch.
    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        sweep = collect_orphan_media_assets(session_factory=SessionLocal, batch_size=1, now=now)

    assert sweep.reattached_assets == 1
    assert sweep.deleted_assets == 1
    assert sweep.deleted_objects == 1
    assert chat_file.exists()
    assert chat_thumb.exists()
    assert not after_file.exists()

    from app.services.ai_operations.conversation_cleanup import purge_ai_conversation_user_data

    with SessionLocal() as db:
        healed = db.get(MediaAsset, "photo-chat")
        assert healed is not None
        # Healed back to ai_message so subsequent sweeps never re-scan it.
        assert healed.entity_type == "ai_message"
        assert healed.entity_id == "msg-chat-1"
        assert healed.detached_at is None
        assert db.get(MediaAsset, "photo-after") is None
        saved_msg = db.get(AIMessage, "msg-chat-1")
        assert saved_msg is not None
        rehydrated_parts = rehydrate_media_access(db, family_id="fam-a", payload=saved_msg.parts)
        image_parts = [part for part in rehydrated_parts if part.get("type") == "image"]
        assert len(image_parts) == 1
        assert image_parts[0]["image"]["asset"]["id"] == "photo-chat"

    # A second sweep before conversation purge must scan 0 candidates (no re-scan!).
    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        idle_sweep = collect_orphan_media_assets(session_factory=SessionLocal, batch_size=1, now=now)
    assert idle_sweep.scanned_candidates == 0
    assert idle_sweep.deleted_assets == 0

    # Once the conversation is purged, photo-chat is detached with a fresh grace period
    # and collected after 24h.
    with SessionLocal() as db:
        assert purge_ai_conversation_user_data(
            db,
            family_id="fam-a",
            conversation_id="conv-chat-1",
        )
        db.commit()
        detached_after_purge = db.get(MediaAsset, "photo-chat")
        assert detached_after_purge is not None
        assert detached_after_purge.entity_type is None
        assert detached_after_purge.detached_at is not None

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        cleanup_sweep = collect_orphan_media_assets(
            session_factory=SessionLocal,
            batch_size=1,
            now=utcnow() + timedelta(hours=25),
        )

    assert cleanup_sweep.deleted_assets == 1
    assert cleanup_sweep.deleted_objects == 2
    assert not chat_file.exists()
    assert not chat_thumb.exists()


def test_media_gc_heals_1000_detached_chat_attachments_without_starving_other_family(
    media_gc_env,
) -> None:
    """Reproduce 1,000 older detached chat attachments sitting ahead of another
    family's orphan under default batch_size=100: sweep 1 heals all 1,000 rows
    back to entity_type='ai_message', and sweep 2 immediately reclaims the
    other family's orphan without ever re-scanning those 1,000 chat images.
    """
    SessionLocal, storage_root = media_gc_env
    now = utcnow()
    settings = _local_settings(storage_root)

    other_orphan_file = storage_root / "fam-b/other-family-orphan.png"
    other_orphan_file.parent.mkdir(parents=True, exist_ok=True)
    other_orphan_file.write_bytes(b"other-family-bytes")

    with SessionLocal() as db:
        conv = AIConversation(
            id="conv-bulk-chat",
            family_id="fam-a",
            owner_user_id="user-a",
            mode=AiMode.FOOD_QA,
            prompt="批量图片",
            response="",
            title="批量聊天附件",
            created_by="user-a",
        )
        db.add(conv)
        db.flush()

        chat_assets: list[MediaAsset] = []
        base_time = now - timedelta(days=10)
        for idx in range(1000):
            chat_assets.append(
                MediaAsset(
                    id=f"photo-bulk-{idx:04d}",
                    family_id="fam-a",
                    name=f"bulk-{idx}.png",
                    url=f"/media/fam-a/bulk-{idx:04d}.png",
                    file_path=f"fam-a/bulk-{idx:04d}.png",
                    source=MediaSource.UPLOAD,
                    alt=f"bulk-{idx}",
                    created_at=base_time + timedelta(seconds=idx),
                    detached_at=now - timedelta(hours=48),
                )
            )
        db.add_all(chat_assets)
        # Group into 10 messages of 100 image parts each.
        for batch_idx in range(10):
            slice_assets = chat_assets[batch_idx * 100 : (batch_idx + 1) * 100]
            db.add(
                AIMessage(
                    id=f"msg-bulk-{batch_idx}",
                    family_id="fam-a",
                    conversation_id=conv.id,
                    role="user",
                    content="批量附图",
                    content_type="parts",
                    parts=[
                        {
                            "id": f"part-{asset.id}",
                            "type": "image",
                            "image": {
                                "media_id": asset.id,
                                "asset": {"id": asset.id, "media_reference": True},
                                "alt": asset.alt,
                            },
                        }
                        for asset in slice_assets
                    ],
                    created_by="user-a",
                )
            )
        db.add(
            MediaAsset(
                id="photo-fam-b-orphan",
                family_id="fam-b",
                name="other.png",
                url="/media/fam-b/other-family-orphan.png",
                file_path="fam-b/other-family-orphan.png",
                source=MediaSource.UPLOAD,
                alt="other",
                size_bytes=18,
                created_at=now - timedelta(hours=30),
                detached_at=now - timedelta(hours=30),
            )
        )
        db.commit()

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        sweep1 = collect_orphan_media_assets(session_factory=SessionLocal, batch_size=100, now=now)
        sweep2 = collect_orphan_media_assets(session_factory=SessionLocal, batch_size=100, now=now)

    assert sweep1.reattached_assets == 1000
    assert sweep2.scanned_candidates == 1
    assert sweep2.deleted_assets == 1
    assert sweep2.deleted_objects == 1
    assert not other_orphan_file.exists()

    with SessionLocal() as db:
        assert db.get(MediaAsset, "photo-fam-b-orphan") is None
        first_healed = db.get(MediaAsset, "photo-bulk-0000")
        assert first_healed is not None
        assert first_healed.entity_type == "ai_message"
        assert first_healed.entity_id == "msg-bulk-0"


def test_media_gc_protects_confirmed_not_executed_jobs_and_avoids_batch_starvation(
    media_gc_env,
) -> None:
    SessionLocal, storage_root = media_gc_env
    now = utcnow()
    settings = _local_settings(storage_root)

    def _seed_file(rel_path: str) -> Path:
        full = storage_root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(b"img")
        return full

    retryable_ref_file = _seed_file("fam-a/retryable-ref.png")
    bind_failed_file = _seed_file("fam-a/bind-failed.png")
    non_retryable_usage_file = _seed_file("fam-a/non-retryable-usage.png")
    tail_orphan_file = _seed_file("fam-a/tail-orphan.png")

    with SessionLocal() as db:
        db.add_all(
            [
                MediaAsset(
                    id="photo-01-retryable-ref",
                    family_id="fam-a",
                    name="ref.png",
                    url="/media/fam-a/retryable-ref.png",
                    file_path="fam-a/retryable-ref.png",
                    source=MediaSource.UPLOAD,
                    alt="ref",
                    created_at=now - timedelta(hours=72),
                ),
                MediaAsset(
                    id="photo-02-bind-failed",
                    family_id="fam-a",
                    name="gen.png",
                    url="/media/fam-a/bind-failed.png",
                    file_path="fam-a/bind-failed.png",
                    source=MediaSource.AI,
                    alt="gen",
                    created_at=now - timedelta(hours=60),
                ),
                MediaAsset(
                    id="photo-03-model-usage-blocked",
                    family_id="fam-a",
                    name="usage.png",
                    url="/media/fam-a/non-retryable-usage.png",
                    file_path="fam-a/non-retryable-usage.png",
                    source=MediaSource.UPLOAD,
                    alt="usage",
                    created_at=now - timedelta(hours=50),
                ),
                MediaAsset(
                    id="photo-04-tail-orphan",
                    family_id="fam-a",
                    name="tail.png",
                    url="/media/fam-a/tail-orphan.png",
                    file_path="fam-a/tail-orphan.png",
                    source=MediaSource.UPLOAD,
                    alt="tail",
                    created_at=now - timedelta(hours=40),
                ),
                AIImageGenerationJob(
                    id="job-confirmed-not-executed",
                    family_id="fam-a",
                    user_id="user-a",
                    status="failed",
                    error_code="image_provider_request_rejected",
                    provider_execution_status="confirmed_not_executed",
                    reference_media_id="photo-01-retryable-ref",
                ),
                AIImageGenerationJob(
                    id="job-bind-failed-head",
                    family_id="fam-a",
                    user_id="user-a",
                    status="failed",
                    error_code="image_bind_failed",
                    provider_execution_status="confirmed",
                    generated_media_id="photo-02-bind-failed",
                ),
                AIImageGenerationJob(
                    id="job-model-usage-non-retryable",
                    family_id="fam-a",
                    user_id="user-a",
                    status="failed",
                    error_code="model_usage_budget_exceeded",
                    provider_execution_status="confirmed_not_executed",
                    reference_media_id="photo-03-model-usage-blocked",
                ),
            ]
        )
        db.commit()

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        sweep1 = collect_orphan_media_assets(session_factory=SessionLocal, batch_size=1, now=now)
        sweep2 = collect_orphan_media_assets(session_factory=SessionLocal, batch_size=1, now=now)

    assert sweep1.deleted_assets == 1
    assert sweep2.deleted_assets == 1
    assert retryable_ref_file.exists()
    assert bind_failed_file.exists()
    assert not non_retryable_usage_file.exists()
    assert not tail_orphan_file.exists()

    with SessionLocal() as db:
        assert db.get(MediaAsset, "photo-01-retryable-ref") is not None
        assert db.get(MediaAsset, "photo-02-bind-failed") is not None
        assert db.get(MediaAsset, "photo-03-model-usage-blocked") is None
        assert db.get(MediaAsset, "photo-04-tail-orphan") is None


def test_media_gc_hands_off_shared_size_bytes_to_surviving_sibling(media_gc_env) -> None:
    SessionLocal, storage_root = media_gc_env
    now = utcnow()
    settings = _local_settings(storage_root)

    shared_file = storage_root / "fam-a/shared-quota.png"
    shared_file.parent.mkdir(parents=True, exist_ok=True)
    shared_file.write_bytes(b"x" * 200)
    shared_variant = storage_root / "fam-a/variants/photo-recipe-orig/thumb.webp"
    shared_variant.parent.mkdir(parents=True, exist_ok=True)
    shared_variant.write_bytes(b"y" * 75)

    with SessionLocal() as db:
        db.add_all(
            [
                MediaAsset(
                    id="photo-recipe-orig",
                    family_id="fam-a",
                    name="dish.png",
                    url="/media/fam-a/shared-quota.png",
                    file_path="fam-a/shared-quota.png",
                    source=MediaSource.UPLOAD,
                    alt="dish",
                    variants={
                        "thumb": {
                            "url": "/media/fam-a/variants/photo-recipe-orig/thumb.webp",
                            "byte_size": 75,
                        }
                    },
                    size_bytes=275,
                    created_at=now - timedelta(days=5),
                    detached_at=now - timedelta(hours=30),
                ),
                MediaAsset(
                    id="photo-food-copy",
                    family_id="fam-a",
                    name="dish.png",
                    url="/media/fam-a/shared-quota.png",
                    file_path="fam-a/shared-quota.png",
                    source=MediaSource.UPLOAD,
                    alt="dish",
                    variants={
                        "thumb": {
                            "url": "/media/fam-a/variants/photo-recipe-orig/thumb.webp",
                            "byte_size": 75,
                        }
                    },
                    size_bytes=0,
                    entity_type="food",
                    entity_id="food-1",
                    created_at=now - timedelta(days=5),
                ),
            ]
        )
        db.commit()
        assert get_family_media_usage_bytes(db, family_id="fam-a") == 275

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        sweep1 = collect_orphan_media_assets(session_factory=SessionLocal, now=now)

    assert sweep1.deleted_assets == 1
    assert sweep1.deleted_objects == 0
    assert sweep1.skipped_shared_objects == 2
    assert shared_file.exists()
    assert shared_variant.exists()

    with SessionLocal() as db:
        assert db.get(MediaAsset, "photo-recipe-orig") is None
        sibling = db.get(MediaAsset, "photo-food-copy")
        assert sibling is not None
        assert sibling.size_bytes == 275
        assert get_family_media_usage_bytes(db, family_id="fam-a") == 275

        sibling.entity_type = None
        sibling.entity_id = None
        sibling.detached_at = now - timedelta(hours=30)
        db.commit()

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
    ):
        sweep2 = collect_orphan_media_assets(session_factory=SessionLocal, now=now)

    assert sweep2.deleted_assets == 1
    assert sweep2.deleted_objects == 2
    assert not shared_file.exists()
    assert not shared_variant.exists()
    with SessionLocal() as db:
        assert get_family_media_usage_bytes(db, family_id="fam-a") == 0


def test_media_gc_minio_service_unavailable_keeps_tombstone_revokes_access_and_retries(
    media_gc_env,
) -> None:
    SessionLocal, _ = media_gc_env
    now = utcnow()
    minio_settings = SimpleNamespace(
        media_storage_backend="minio",
        minio_bucket="culina-media",
        media_family_quota_bytes=2 * 1024 * 1024 * 1024,
        media_gc_orphan_ttl_hours=24,
        media_gc_batch_size=100,
    )
    unavailable_error = S3Error(
        code="ServiceUnavailable",
        message="MinIO temporarily unavailable",
        resource="/culina-media/fam-a/s3-orphan.png",
        request_id="req-1",
        host_id="host-1",
        response=MagicMock(),
    )
    fake_client = MagicMock()
    fake_client.remove_object.side_effect = [unavailable_error, None]

    with SessionLocal() as db:
        db.add(
            MediaAsset(
                id="photo-s3-retry",
                family_id="fam-a",
                name="s3.png",
                url="/media/fam-a/s3-orphan.png",
                file_path="fam-a/s3-orphan.png",
                source=MediaSource.UPLOAD,
                alt="s3",
                size_bytes=512,
                created_at=now - timedelta(hours=48),
            )
        )
        db.commit()

    with (
        patch("app.services.media.get_settings", return_value=minio_settings),
        patch("app.services.media_gc.get_settings", return_value=minio_settings),
        patch("app.services.media._storage_client", return_value=fake_client),
    ):
        sweep1 = collect_orphan_media_assets(session_factory=SessionLocal, now=now)

    assert sweep1.deleted_assets == 0
    assert sweep1.deleted_objects == 0
    assert sweep1.failed_objects == 1

    with SessionLocal() as db:
        # Access and quota immediately hide the tombstoned asset while keeping it
        # in the DB for retry once MinIO recovers.
        assert get_media_asset(db, family_id="fam-a", media_id="photo-s3-retry") is None
        assert get_family_media_usage_bytes(db, family_id="fam-a") == 0
        raw_row = db.get(MediaAsset, "photo-s3-retry")
        assert raw_row is not None
        assert raw_row.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE

    with (
        patch("app.services.media.get_settings", return_value=minio_settings),
        patch("app.services.media_gc.get_settings", return_value=minio_settings),
        patch("app.services.media._storage_client", return_value=fake_client),
    ):
        sweep2 = collect_orphan_media_assets(session_factory=SessionLocal, now=now)
        sweep3 = collect_orphan_media_assets(session_factory=SessionLocal, now=now)

    assert sweep2.deleted_assets == 1
    assert sweep2.deleted_objects == 1
    assert sweep2.failed_objects == 0
    assert sweep3.scanned_candidates == 0
    assert sweep3.deleted_assets == 0
    with SessionLocal() as db:
        assert db.get(MediaAsset, "photo-s3-retry") is None


def test_media_gc_isolates_transient_db_lock_errors_per_candidate(media_gc_env) -> None:
    SessionLocal, storage_root = media_gc_env
    now = utcnow()
    settings = _local_settings(storage_root)

    f1 = storage_root / "fam-a/lock-err-1.png"
    f2 = storage_root / "fam-a/lock-err-2.png"
    f1.parent.mkdir(parents=True, exist_ok=True)
    f1.write_bytes(b"1")
    f2.write_bytes(b"2")

    with SessionLocal() as db:
        db.add_all(
            [
                MediaAsset(
                    id="photo-lock-1",
                    family_id="fam-a",
                    name="1.png",
                    url="/media/fam-a/lock-err-1.png",
                    file_path="fam-a/lock-err-1.png",
                    source=MediaSource.UPLOAD,
                    alt="1",
                    created_at=now - timedelta(hours=50),
                ),
                MediaAsset(
                    id="photo-lock-2",
                    family_id="fam-a",
                    name="2.png",
                    url="/media/fam-a/lock-err-2.png",
                    file_path="fam-a/lock-err-2.png",
                    source=MediaSource.UPLOAD,
                    alt="2",
                    created_at=now - timedelta(hours=40),
                ),
            ]
        )
        db.commit()

    from app.services import media_gc

    real_claim = media_gc._claim_single_orphan

    def flaky_claim(session_factory, **kwargs):
        if kwargs["asset_id"] == "photo-lock-1":
            raise OperationalError("SELECT ... FOR UPDATE", {}, Exception("Deadlock found"))
        return real_claim(session_factory, **kwargs)

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch("app.services.media_gc.get_settings", return_value=settings),
        patch.object(media_gc, "_claim_single_orphan", side_effect=flaky_claim),
    ):
        sweep = collect_orphan_media_assets(session_factory=SessionLocal, now=now)

    assert sweep.deleted_assets == 1
    assert sweep.deleted_objects == 1
    assert f1.exists()
    assert not f2.exists()


def test_alembic_f9a0b1c2d3e4_backfills_detached_at_for_preupgrade_orphans(tmp_path: Path) -> None:
    backend_root = Path(__file__).resolve().parents[2]
    db_path = tmp_path / "migration_grace.db"
    db_url = f"sqlite+pysqlite:///{db_path}"
    storage_root = tmp_path / "media"
    storage_root.mkdir()
    orphan_file = storage_root / "fam-mig/legacy-detached.png"
    orphan_file.parent.mkdir(parents=True, exist_ok=True)
    orphan_file.write_bytes(b"legacy-bytes")

    alembic_cfg = AlembicConfig(str(backend_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_root / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    engine = create_engine(db_url, future=True)
    try:
        # Build the full ORM schema and drop the columns/indexes introduced by
        # f9a0b1c2d3e4 to represent a real pre-upgrade database at e8f9a0b1c2d3.
        Base.metadata.create_all(engine)
        with patch("app.core.config.get_settings", return_value=SimpleNamespace(database_url=db_url)):
            alembic_command.stamp(alembic_cfg, "f9a0b1c2d3e4")
            alembic_command.downgrade(alembic_cfg, "e8f9a0b1c2d3")

        old_created = utcnow() - timedelta(days=30)
        with Session(engine) as seed_db:
            seed_db.add(Family(id="fam-mig", name="迁移家庭", motto="", location="", created_at=old_created))
            seed_db.commit()
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO media_assets "
                    "(id, family_id, name, url, file_path, source, alt, entity_type, entity_id, created_at) "
                    "VALUES "
                    "('photo-legacy-orphan', 'fam-mig', 'legacy.png', '/media/fam-mig/legacy-detached.png', "
                    "'fam-mig/legacy-detached.png', 'UPLOAD', 'legacy', NULL, NULL, :created_at), "
                    "('photo-legacy-bound', 'fam-mig', 'bound.png', '/media/fam-mig/bound.png', "
                    "'fam-mig/bound.png', 'UPLOAD', 'bound', 'food', 'food-1', :created_at)"
                ),
                {"created_at": old_created.replace(tzinfo=None).isoformat(sep=" ")},
            )

        with patch("app.core.config.get_settings", return_value=SimpleNamespace(database_url=db_url)):
            alembic_command.upgrade(alembic_cfg, "f9a0b1c2d3e4")

        SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True, class_=Session)
        with SessionLocal() as db:
            legacy_orphan = db.get(MediaAsset, "photo-legacy-orphan")
            legacy_bound = db.get(MediaAsset, "photo-legacy-bound")
            assert legacy_orphan is not None and legacy_bound is not None
            assert legacy_orphan.detached_at is not None
            assert legacy_bound.detached_at is None

        settings = _local_settings(storage_root)
        now = utcnow()
        with (
            patch("app.services.media.get_settings", return_value=settings),
            patch("app.services.media_gc.get_settings", return_value=settings),
        ):
            immediate_sweep = collect_orphan_media_assets(session_factory=SessionLocal, now=now)
            assert immediate_sweep.deleted_assets == 0
            assert orphan_file.exists()

            after_grace_sweep = collect_orphan_media_assets(
                session_factory=SessionLocal,
                now=now + timedelta(hours=25),
            )
            assert after_grace_sweep.deleted_assets == 1
            assert after_grace_sweep.deleted_objects == 1
            assert not orphan_file.exists()
    finally:
        engine.dispose()


def test_interleaved_gc_tombstone_cannot_be_overwritten_by_binding_paths(media_gc_env) -> None:
    """Reproduce the exact 4-step interleaving between a binding transaction and
    GC claiming __gc_deleting__: even on SQLite (no FOR UPDATE row locking),
    conditional active UPDATE prevents overwriting a tombstone across
    bind_media_assets, replace_media_assets, chat attachment binding, and
    image-job late binding.
    """
    SessionLocal, storage_root = media_gc_env
    now = utcnow()
    settings = _local_settings(storage_root)

    from app.ai.images.jobs import _bind_generated_asset_to_target
    from app.ai.workflows.runner_support.user_message_preparer import UserMessagePreparer
    from app.core.enums import FoodType
    from app.models.domain import Food
    import app.services.media as media_service
    from app.services.media_gc import _claim_single_orphan, _finalize_claimed_orphan

    def _seed_orphan(asset_id: str, rel_path: str) -> Path:
        full = storage_root / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(b"payload")
        with SessionLocal() as db:
            db.add(
                MediaAsset(
                    id=asset_id,
                    family_id="fam-a",
                    name=f"{asset_id}.png",
                    url=f"/media/{rel_path}",
                    file_path=rel_path,
                    source=MediaSource.UPLOAD,
                    alt=asset_id,
                    size_bytes=7,
                    created_at=now - timedelta(hours=48),
                )
            )
            db.commit()
        return full

    # 1. bind_media_assets: GC claims tombstone between _validated_binding_assets and UPDATE.
    f_bind = _seed_orphan("photo-tomb-bind", "fam-a/tomb-bind.png")
    real_validate = media_service._validated_binding_assets

    def validate_then_gc_claim(db, *, family_id: str, media_ids):
        assets = real_validate(db, family_id=family_id, media_ids=media_ids)
        action, keys, _ = _claim_single_orphan(
            SessionLocal,
            asset_id="photo-tomb-bind",
            family_id="fam-a",
            file_path="fam-a/tomb-bind.png",
            cutoff=now - timedelta(hours=24),
            already_deleting=False,
        )
        assert action == "claimed" and keys == ["fam-a/tomb-bind.png"]
        return assets

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch.object(media_service, "_validated_binding_assets", side_effect=validate_then_gc_claim),
        SessionLocal() as db,
    ):
        with pytest.raises(HTTPException) as exc_info:
            bind_media_assets(
                db,
                family_id="fam-a",
                media_ids=["photo-tomb-bind"],
                entity_type="food",
                entity_id="food-1",
            )
        assert exc_info.value.status_code == 404
        db.rollback()

    with SessionLocal() as db:
        row = db.get(MediaAsset, "photo-tomb-bind")
        assert row is not None and row.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE
    assert _finalize_claimed_orphan(SessionLocal, asset_id="photo-tomb-bind", family_id="fam-a")
    f_bind.unlink()

    # 2. replace_media_assets: GC claims incoming asset mid-call -> existing entity photo stays attached!
    _seed_orphan("photo-tomb-replace", "fam-a/tomb-replace.png")
    with SessionLocal() as db:
        db.add(
            MediaAsset(
                id="photo-existing-live",
                family_id="fam-a",
                name="existing.png",
                url="/media/fam-a/existing.png",
                file_path="fam-a/existing.png",
                source=MediaSource.UPLOAD,
                alt="existing",
                entity_type="food",
                entity_id="food-replace",
            )
        )
        db.commit()

    def validate_then_gc_claim_replace(db, *, family_id: str, media_ids):
        assets = real_validate(db, family_id=family_id, media_ids=media_ids)
        action, _, _ = _claim_single_orphan(
            SessionLocal,
            asset_id="photo-tomb-replace",
            family_id="fam-a",
            file_path="fam-a/tomb-replace.png",
            cutoff=now - timedelta(hours=24),
            already_deleting=False,
        )
        assert action == "claimed"
        return assets

    with (
        patch("app.services.media.get_settings", return_value=settings),
        patch.object(media_service, "_validated_binding_assets", side_effect=validate_then_gc_claim_replace),
        SessionLocal() as db,
    ):
        with pytest.raises(HTTPException) as exc_info:
            replace_media_assets(
                db,
                family_id="fam-a",
                media_ids=["photo-tomb-replace"],
                entity_type="food",
                entity_id="food-replace",
            )
        assert exc_info.value.status_code == 404
        db.rollback()

    with SessionLocal() as db:
        existing = db.get(MediaAsset, "photo-existing-live")
        tomb = db.get(MediaAsset, "photo-tomb-replace")
        assert existing is not None and existing.entity_type == "food" and existing.entity_id == "food-replace"
        assert tomb is not None and tomb.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE

    # 3. UserMessagePreparer._bind_attachments_to_message: GC claims between load and bind -> LookupError.
    _seed_orphan("photo-tomb-chat", "fam-a/tomb-chat.png")
    with SessionLocal() as db:
        preparer = UserMessagePreparer(
            db=db,
            provider_factory=MagicMock(),
            json_record=lambda value: value,
        )
        loaded = preparer._load_attachment_assets(
            family_id="fam-a",
            attachments=[{"media_id": "photo-tomb-chat"}],
        )
        action, _, _ = _claim_single_orphan(
            SessionLocal,
            asset_id="photo-tomb-chat",
            family_id="fam-a",
            file_path="fam-a/tomb-chat.png",
            cutoff=now - timedelta(hours=24),
            already_deleting=False,
        )
        assert action == "claimed"
        with pytest.raises(LookupError):
            preparer._bind_attachments_to_message(loaded, "msg-race-1")
        db.rollback()

    with SessionLocal() as db:
        tomb = db.get(MediaAsset, "photo-tomb-chat")
        assert tomb is not None and tomb.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE

    # 4. _bind_generated_asset_to_target: tombstoned generated asset returns "skipped" without resurrecting.
    _seed_orphan("photo-tomb-job", "fam-a/tomb-job.png")
    with SessionLocal() as db:
        db.add(
            Food(
                id="food-tomb-job",
                family_id="fam-a",
                name="测试菜",
                type=FoodType.PACKAGED,
                created_by="user-a",
                updated_by="user-a",
            )
        )
        db.add(
            AIImageGenerationJob(
                id="job-tomb-1",
                family_id="fam-a",
                user_id="user-a",
                status="succeeded",
                generated_media_id="photo-tomb-job",
                target_entity_type="food",
                target_entity_id="food-tomb-job",
                bind_status="pending",
            )
        )
        db.commit()

    # Transition the generated asset to __gc_deleting__ (simulating GC claim after job completed).
    action, _, _ = _claim_single_orphan(
        SessionLocal,
        asset_id="photo-tomb-job",
        family_id="fam-a",
        file_path="fam-a/tomb-job.png",
        cutoff=now - timedelta(hours=24),
        already_deleting=False,
    )
    assert action == "claimed"

    with SessionLocal() as db:
        job = db.get(AIImageGenerationJob, "job-tomb-1")
        assert job is not None
        bind_status = _bind_generated_asset_to_target(db, job)
        assert bind_status == "skipped"
        db.commit()

    with SessionLocal() as db:
        tomb = db.get(MediaAsset, "photo-tomb-job")
        assert tomb is not None and tomb.entity_type == MEDIA_GC_DELETING_ENTITY_TYPE
