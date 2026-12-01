from __future__ import annotations

from datetime import timedelta
from io import BytesIO
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import Header, HTTPException
from fastapi.testclient import TestClient
import jwt
import pytest
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.deps import get_current_auth
from app.core.enums import ImageGenerationMode, MediaEntityType, MediaSource, MembershipStatus, UserRole
from app.core.utils import utcnow
from app.db.session import get_db
from app.main import app
from app.models.domain import AIImageGenerationJob, Base, Family, Food, MediaAsset, Membership, User
from app.ai.images.jobs import (
    JOB_LOCK_STALE_AFTER,
    MAX_ATTEMPTS,
    ImageGenerationWorker,
    claim_pending_image_generation_jobs,
    process_image_generation_job,
    recover_interrupted_image_generation_jobs,
)
from app.ai.images.generation import ImageGenerationResult
from app.services.family_model_settings.types import (
    ResolvedCapabilityBinding,
    ResolvedProviderEndpoint,
)
from app.services.media import bind_media_assets, replace_media_assets, build_media_variants, delete_media_file, read_media_asset_content
from app.services.access_tickets import MEDIA_ACCESS_AUDIENCE

def make_png_payload() -> bytes:
    output = BytesIO()
    Image.new("RGBA", (4, 3), (210, 107, 51, 255)).save(output, format="PNG")
    return output.getvalue()


PNG_PAYLOAD = make_png_payload()


class FakeImageGenerationClient:
    def generate_from_text(self, request):
        return ImageGenerationResult(
            prompt="test",
            svg_markup='<svg width="1" height="1" xmlns="http://www.w3.org/2000/svg"></svg>',
            file_extension=".svg",
            mime_type="image/svg+xml",
            style_key="test-style",
            prompt_version="test-version",
        )

    def generate_from_reference(self, request):
        return self.generate_from_text(request)


class FakeRasterImageGenerationClient:
    def generate_from_text(self, request):
        return ImageGenerationResult(
            prompt="test",
            binary_content=PNG_PAYLOAD,
            file_extension=".png",
            mime_type="image/png",
            style_key="test-style",
            prompt_version="test-version",
        )

    def generate_from_reference(self, request):
        return self.generate_from_text(request)


class FakeFailingImageGenerationClient:
    def generate_from_text(self, request):
        raise RuntimeError("provider down")

    def generate_from_reference(self, request):
        return self.generate_from_text(request)


def _image_binding(*, family_id: str, variant_key: str) -> ResolvedCapabilityBinding:
    endpoint = ResolvedProviderEndpoint(
        normalized_url="https://image-test-provider.example/v1",
        scheme="https",
        host="image-test-provider.example",
        port=443,
        base_path="/v1",
        resolved_addresses=("93.184.216.34",),
        private_target=False,
    )
    return ResolvedCapabilityBinding(
        family_id=family_id,
        config_revision_id="image-test-revision",
        provider_profile_id="image-test-profile",
        provider_profile_version_id="image-test-profile-version",
        adapter_kind="openai_compatible_http",
        auth_mode="api_key",
        endpoint=endpoint,
        websocket_endpoint=None,
        requested_model="image-test-model",
        billing_model="image-test-model",
        capability="image_generation",
        variant_key=variant_key,
        billing_scheme_key="image-count-v1",
        options={},
    )


class FakeFamilyImageResolver:
    """Keep media state-machine tests independent of family runtime setup."""

    def __init__(self, _db) -> None:
        pass

    def resolve_active(self, family_id: str, capability: str, variant_key: str):
        assert capability == "image_generation"
        return _image_binding(family_id=family_id, variant_key=variant_key)

    def resolve_revision(
        self,
        family_id: str,
        _config_revision_id: str,
        capability: str,
        variant_key: str,
    ):
        assert capability == "image_generation"
        return _image_binding(family_id=family_id, variant_key=variant_key)


class MediaVariantServiceTestCase(unittest.TestCase):
    def test_ensure_media_bucket_removes_anonymous_policy(self) -> None:
        from app.services.media import ensure_media_bucket

        with (
            patch(
                "app.services.media.get_settings",
                return_value=SimpleNamespace(minio_bucket="bucket"),
            ),
            patch("app.services.media._storage_client") as storage_client,
        ):
            storage_client.return_value.bucket_exists.return_value = True
            ensure_media_bucket()

        storage_client.return_value.delete_bucket_policy.assert_called_once_with("bucket")
        storage_client.return_value.set_bucket_policy.assert_not_called()

    def test_build_media_variants_writes_three_webp_objects(self) -> None:
        with patch("app.services.media._put_media_object") as put_object:
            variants = build_media_variants(family_id="family-test", asset_id="photo-test", payload=PNG_PAYLOAD)

        self.assertEqual(set(variants), {"thumb", "card", "large"})
        self.assertEqual(put_object.call_count, 3)
        self.assertEqual(variants["thumb"]["content_type"], "image/webp")
        self.assertEqual(variants["thumb"]["width"], 4)
        self.assertEqual(variants["thumb"]["height"], 3)
        self.assertIn("/media/family-test/variants/photo-test/thumb.webp", variants["thumb"]["url"])

    def test_build_media_variants_skips_invalid_payload(self) -> None:
        with patch("app.services.media._put_media_object") as put_object:
            variants = build_media_variants(family_id="family-test", asset_id="photo-test", payload=b"not an image")

        self.assertEqual(variants, {})
        put_object.assert_not_called()

    def test_delete_media_file_removes_original_and_variants(self) -> None:
        asset = MediaAsset(
            id="photo-test",
            family_id="family-test",
            name="cover",
            url="/media/family-test/cover.png",
            file_path="family-test/cover.png",
            source=MediaSource.AI,
            alt="cover",
            variants={
                "thumb": {"url": "/media/family-test/variants/photo-test/thumb.webp"},
                "card": {"url": "/media/family-test/variants/photo-test/card.webp"},
            },
        )
        with patch("app.services.media.get_settings", return_value=SimpleNamespace(minio_bucket="bucket")):
            with patch("app.services.media._storage_client") as storage_client:
                delete_media_file(asset)

        remove_object = storage_client.return_value.remove_object
        remove_object.assert_any_call("bucket", "family-test/variants/photo-test/thumb.webp")
        remove_object.assert_any_call("bucket", "family-test/variants/photo-test/card.webp")
        remove_object.assert_any_call("bucket", "family-test/cover.png")

    def test_original_media_path_must_belong_to_asset_family(self) -> None:
        asset = MediaAsset(
            id="photo-test",
            family_id="family-test",
            name="cover",
            url="/media/family-other/private.png",
            file_path="family-other/private.png",
            source=MediaSource.UPLOAD,
            alt="cover",
        )

        with patch("app.services.media._storage_client") as storage_client:
            with self.assertRaises(HTTPException) as exc_info:
                read_media_asset_content(asset, "original")

        self.assertEqual(exc_info.exception.status_code, 404)
        storage_client.assert_not_called()


class MediaSecurityTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(self.engine)
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
            class_=Session,
        )
        with self.SessionLocal() as db:
            family = Family(id="family-test", name="测试家庭", motto="", location="")
            user = User(id="user-test", username="media", display_name="Media", avatar_seed="", is_active=True)
            membership = Membership(
                id="membership-test",
                family_id=family.id,
                user_id=user.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            )
            other_family = Family(id="family-other", name="其他家庭", motto="", location="")
            other_user = User(
                id="user-other",
                username="media-other",
                display_name="Other Media",
                avatar_seed="",
                is_active=True,
            )
            other_membership = Membership(
                id="membership-other",
                family_id=other_family.id,
                user_id=other_user.id,
                role=UserRole.OWNER,
                status=MembershipStatus.ACTIVE,
            )
            private_asset = MediaAsset(
                id="photo-private",
                family_id=family.id,
                name="private.png",
                url="/media/family-test/private.png",
                file_path="family-test/private.png",
                source=MediaSource.UPLOAD,
                alt="家庭私有图片",
                variants={
                    "card": {
                        "url": "/media/family-test/variants/photo-private/card.webp",
                        "width": 640,
                        "height": 480,
                        "content_type": "image/webp",
                        "byte_size": 1024,
                    }
                },
                created_by=user.id,
            )
            db.add_all(
                [
                    family,
                    user,
                    membership,
                    other_family,
                    other_user,
                    other_membership,
                    private_asset,
                ]
            )
            db.commit()

        def override_db():
            with self.SessionLocal() as db:
                yield db

        def override_auth(authorization: str | None = Header(default=None)):
            with self.SessionLocal() as db:
                other_family = authorization == "Bearer other-family"
                user = db.get(User, "user-other" if other_family else "user-test")
                membership = db.get(
                    Membership,
                    "membership-other" if other_family else "membership-test",
                )
                assert user is not None and membership is not None
                return user, membership

        self.settings_patcher = patch(
            "app.services.media.get_settings",
            return_value=SimpleNamespace(
                media_max_upload_bytes=128,
            ),
        )
        self.settings_patcher.start()
        self.access_ticket_settings_patcher = patch(
            "app.services.access_tickets.get_settings",
            return_value=SimpleNamespace(
                jwt_secret="media-ticket-test-secret-at-least-32-bytes",
                media_access_url_ttl_seconds=300,
                realtime_websocket_ticket_ttl_seconds=45,
            ),
        )
        self.access_ticket_settings_patcher.start()
        self.image_job_settings_patcher = patch(
            "app.ai.images.jobs.get_settings",
            return_value=SimpleNamespace(model_usage_required=False),
        )
        self.image_job_settings_patcher.start()
        self.family_model_resolver_patcher = patch(
            "app.ai.images.jobs.FamilyModelConfigurationResolver",
            FakeFamilyImageResolver,
        )
        self.family_model_resolver_patcher.start()
        self.image_usage_adapter_patcher = patch(
            "app.ai.images.jobs._image_usage_adapter_for_binding",
            return_value=None,
        )
        self.image_usage_adapter_patcher.start()
        self.put_object_patcher = patch("app.services.media._put_media_object")
        self.put_object = self.put_object_patcher.start()
        self.delete_object_patcher = patch("app.services.media.delete_media_file")
        self.delete_object_patcher.start()
        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_auth] = override_auth
        self.client = TestClient(app)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.delete_object_patcher.stop()
        self.put_object_patcher.stop()
        self.image_usage_adapter_patcher.stop()
        self.family_model_resolver_patcher.stop()
        self.image_job_settings_patcher.stop()
        self.access_ticket_settings_patcher.stop()
        self.settings_patcher.stop()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_upload_rejects_svg(self) -> None:
        response = self.client.post(
            "/api/media/upload",
            files={"file": ("cover.svg", b"<svg></svg>", "image/svg+xml")},
            data={"source": "upload", "alt": "cover"},
        )

        self.assertEqual(response.status_code, 400)

    def test_binding_validates_the_entire_selection_before_mutating(self) -> None:
        for bind in (bind_media_assets, replace_media_assets):
            for family_id, invalid_id in (("family-test", "missing"), ("family-other", "photo-private")):
                with self.subTest(operation=bind.__name__, family_id=family_id), self.SessionLocal() as db:
                    asset = db.get(MediaAsset, "photo-private")
                    asset.entity_type, asset.entity_id = "food", "existing-food"
                    db.commit()
                    with self.assertRaises(HTTPException) as raised:
                        bind(db, family_id=family_id, media_ids=["photo-private", invalid_id], entity_type="food", entity_id="new-food")
                    self.assertEqual(raised.exception.status_code, 404)
                    # Even before rollback, failed validation must not detach or move an asset.
                    self.assertEqual((asset.entity_type, asset.entity_id), ("food", "existing-food"))

    def test_replace_media_accepts_duplicates_and_explicit_empty_selection(self) -> None:
        with self.SessionLocal() as db:
            assets = replace_media_assets(db, family_id="family-test", media_ids=["photo-private", "photo-private"], entity_type="food", entity_id="food-test")
            self.assertEqual([asset.id for asset in assets], ["photo-private"])
            db.commit()
            self.assertEqual(replace_media_assets(db, family_id="family-test", media_ids=[], entity_type="food", entity_id="food-test"), [])
            db.commit()
            asset = db.get(MediaAsset, "photo-private")
            self.assertIsNone(asset.entity_id)
            self.assertIsNone(asset.entity_type)

    def test_invalid_media_update_rolls_back_food_changes_and_keeps_original_image(self) -> None:
        with self.SessionLocal() as db:
            db.add(Food(id="food-media-test", family_id="family-test", name="原名称", type="packaged", category="零食", created_by="user-test", updated_by="user-test"))
            asset = db.get(MediaAsset, "photo-private")
            asset.entity_type, asset.entity_id = "food", "food-media-test"
            db.commit()
        response = self.client.patch('/api/foods/food-media-test', json={
            "name": "不应保存", "type": "packaged", "category": "零食", "expected_row_version": 1,
            "media_ids": ["photo-private", "missing"],
        })
        self.assertEqual(response.status_code, 404, response.text)
        with self.SessionLocal() as db:
            food = db.get(Food, "food-media-test")
            self.assertEqual(food.name, "原名称")
            self.assertEqual(food.row_version, 1)
            self.assertEqual(db.get(MediaAsset, "photo-private").entity_id, food.id)

    def test_invalid_media_create_does_not_persist_food(self) -> None:
        response = self.client.post('/api/foods', json={
            "name": "不应创建", "type": "packaged", "category": "零食", "media_ids": ["missing"],
        })
        self.assertEqual(response.status_code, 404, response.text)
        with self.SessionLocal() as db:
            self.assertEqual(db.query(Food).count(), 0)

    def test_upload_rejects_spoofed_content_type(self) -> None:
        response = self.client.post(
            "/api/media/upload",
            files={"file": ("cover.png", b"not really png", "image/png")},
            data={"source": "upload", "alt": "cover"},
        )

        self.assertEqual(response.status_code, 400)

    def test_upload_rejects_oversized_file(self) -> None:
        payload = b"\x89PNG\r\n\x1a\n" + (b"0" * 256)
        response = self.client.post(
            "/api/media/upload",
            files={"file": ("cover.png", payload, "image/png")},
            data={"source": "upload", "alt": "cover"},
        )

        self.assertEqual(response.status_code, 413)
        self.assertIn("请压缩后重试", response.json()["detail"])

    def test_ai_render_returns_job_and_finalizes_asset_on_poll(self) -> None:
        response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
            },
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job_id"]
        self.assertTrue(job_id)
        self.assertEqual(response.json()["status"], "queued")

        with self.SessionLocal() as db:
            job = db.get(AIImageGenerationJob, job_id)
            self.assertIsNotNone(job)
            assert job is not None
            self.assertEqual(job.status, "queued")

        process_image_generation_job(
            job_id,
            session_factory=self.SessionLocal,
            client_factory=FakeImageGenerationClient,
        )

        poll_response = self.client.get(f"/api/media/ai-render/{job_id}")
        self.assertEqual(poll_response.status_code, 200)
        final_payload = poll_response.json()

        self.assertEqual(final_payload["status"], "succeeded")
        self.assertEqual(final_payload["style_key"], "test-style")
        self.assertEqual(final_payload["prompt_version"], "test-version")
        self.assertEqual(final_payload["generated_asset"]["source"], "ai")
        self.assertIsNone(final_payload["generated_asset"]["variants"])
        finalized_asset_id = final_payload["generated_asset"]["id"]

        repeat_response = self.client.get(f"/api/media/ai-render/{job_id}")
        self.assertEqual(repeat_response.status_code, 200)
        self.assertEqual(repeat_response.json()["generated_asset"]["id"], finalized_asset_id)
        with self.SessionLocal() as db:
            self.assertEqual(db.query(MediaAsset).filter(MediaAsset.source == "ai").count(), 1)

    def test_ai_render_returns_variants_for_raster_asset(self) -> None:
        response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
            },
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job_id"]

        process_image_generation_job(
            job_id,
            session_factory=self.SessionLocal,
            client_factory=FakeRasterImageGenerationClient,
        )

        poll_response = self.client.get(f"/api/media/ai-render/{job_id}")
        self.assertEqual(poll_response.status_code, 200)
        final_payload = poll_response.json()

        self.assertEqual(final_payload["status"], "succeeded")
        variants = final_payload["generated_asset"]["variants"]
        self.assertEqual(set(variants), {"thumb", "card", "large"})
        self.assertEqual(variants["card"]["content_type"], "image/webp")
        self.assertEqual(variants["card"]["width"], 4)
        self.assertEqual(variants["card"]["height"], 3)
        self.assertIn("/api/media/", variants["card"]["url"])
        self.assertIn("variant=card", variants["card"]["url"])
        self.assertNotIn("/card.webp", variants["card"]["url"])

    def test_retry_failed_ai_render_requeues_job(self) -> None:
        response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
            },
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job_id"]
        failed_at = utcnow()
        with self.SessionLocal() as db:
            job = db.get(AIImageGenerationJob, job_id)
            self.assertIsNotNone(job)
            assert job is not None
            job.status = "failed"
            job.error = "图片生成请求暂时无法处理，请检查图片设置后再试。"
            job.error_code = "image_provider_request_rejected"
            job.provider_execution_status = "confirmed_not_executed"
            job.attempt_count = 3
            job.locked_at = failed_at
            job.started_at = failed_at
            job.completed_at = failed_at
            db.commit()

        retry_response = self.client.post(f"/api/media/ai-render/{job_id}/retry")
        self.assertEqual(retry_response.status_code, 202)
        payload = retry_response.json()
        self.assertEqual(payload["job_id"], job_id)
        self.assertEqual(payload["status"], "queued")
        self.assertIsNone(payload["error"])
        self.assertFalse(payload["can_retry"])

        with self.SessionLocal() as db:
            job = db.get(AIImageGenerationJob, job_id)
            self.assertIsNotNone(job)
            assert job is not None
            self.assertEqual(job.status, "queued")
            self.assertIsNone(job.error)
            self.assertIsNone(job.error_code)
            self.assertEqual(job.attempt_count, 3)
            self.assertIsNone(job.locked_at)
            self.assertEqual(job.provider_execution_status, "not_started")
            self.assertIsNotNone(job.started_at)
            self.assertIsNone(job.completed_at)

    def test_uncertain_ai_render_failure_is_terminal_and_cannot_be_retried(self) -> None:
        response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
            },
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job_id"]

        process_image_generation_job(
            job_id,
            session_factory=self.SessionLocal,
            client_factory=FakeFailingImageGenerationClient,
        )

        first_poll_response = self.client.get(f"/api/media/ai-render/{job_id}")
        self.assertEqual(first_poll_response.status_code, 200)
        first_payload = first_poll_response.json()
        self.assertEqual(first_payload["status"], "failed")
        self.assertEqual(first_payload["error_code"], "image_provider_outcome_uncertain")
        self.assertFalse(first_payload["can_retry"])
        self.assertIn("执行结果暂时无法确认", first_payload["error"])
        with self.SessionLocal() as db:
            job = db.get(AIImageGenerationJob, job_id)
            self.assertIsNotNone(job)
            assert job is not None
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.attempt_count, 1)
            self.assertEqual(job.provider_execution_status, "uncertain")
            self.assertIsNone(job.locked_at)
            self.assertIsNotNone(job.completed_at)
            claimed_ids = claim_pending_image_generation_jobs(db)
            self.assertEqual(claimed_ids, [])

        retry_response = self.client.post(f"/api/media/ai-render/{job_id}/retry")
        self.assertEqual(retry_response.status_code, 400)

    def test_startup_recovery_preserves_fresh_running_job_and_marks_stale_attempt_uncertain(self) -> None:
        fresh_response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "新鲜运行中番茄炒蛋",
            },
        )
        stale_response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
            },
        )
        self.assertEqual(fresh_response.status_code, 202)
        self.assertEqual(stale_response.status_code, 202)
        fresh_job_id = fresh_response.json()["job_id"]
        stale_job_id = stale_response.json()["job_id"]
        fresh_locked_at = utcnow()
        stale_locked_at = utcnow() - JOB_LOCK_STALE_AFTER - timedelta(minutes=1)
        with self.SessionLocal() as db:
            fresh_job = db.get(AIImageGenerationJob, fresh_job_id)
            stale_job = db.get(AIImageGenerationJob, stale_job_id)
            self.assertIsNotNone(fresh_job)
            self.assertIsNotNone(stale_job)
            assert fresh_job is not None and stale_job is not None
            fresh_job.status = "running"
            fresh_job.attempt_count = 1
            fresh_job.locked_at = fresh_locked_at
            fresh_job.started_at = fresh_locked_at

            stale_job.status = "running"
            stale_job.error = "worker interrupted"
            stale_job.attempt_count = 1
            stale_job.locked_at = stale_locked_at
            stale_job.started_at = stale_locked_at
            db.commit()

        worker = ImageGenerationWorker(session_factory=self.SessionLocal)
        worker._recover_startup_jobs()

        with self.SessionLocal() as db:
            fresh_job = db.get(AIImageGenerationJob, fresh_job_id)
            stale_job = db.get(AIImageGenerationJob, stale_job_id)
            assert fresh_job is not None and stale_job is not None
            self.assertEqual(fresh_job.status, "running")
            self.assertIsNotNone(fresh_job.locked_at)
            self.assertIsNone(fresh_job.error_code)

            self.assertEqual(stale_job.status, "failed")
            self.assertEqual(stale_job.error_code, "image_provider_outcome_uncertain")
            self.assertEqual(stale_job.provider_execution_status, "uncertain")
            self.assertEqual(stale_job.attempt_count, 1)
            self.assertIsNone(stale_job.locked_at)
            self.assertIsNotNone(stale_job.completed_at)
            claimed_ids = claim_pending_image_generation_jobs(db)
            self.assertEqual(claimed_ids, [])

    def test_recovery_fails_interrupted_ai_render_after_max_attempts(self) -> None:
        response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
            },
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job_id"]
        locked_at = utcnow() - timedelta(minutes=30)
        with self.SessionLocal() as db:
            job = db.get(AIImageGenerationJob, job_id)
            self.assertIsNotNone(job)
            assert job is not None
            job.status = "running"
            job.error = "worker interrupted"
            job.attempt_count = MAX_ATTEMPTS
            job.locked_at = locked_at
            job.started_at = locked_at
            db.commit()

        with self.SessionLocal() as db:
            recovered_count = recover_interrupted_image_generation_jobs(db)
            self.assertEqual(recovered_count, 1)

        poll_response = self.client.get(f"/api/media/ai-render/{job_id}")
        self.assertEqual(poll_response.status_code, 200)
        payload = poll_response.json()
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["error_code"], "image_provider_outcome_uncertain")
        self.assertFalse(payload["can_retry"])
        self.assertIn("执行结果暂时无法确认", payload["error"])

        with self.SessionLocal() as db:
            job = db.get(AIImageGenerationJob, job_id)
            self.assertIsNotNone(job)
            assert job is not None
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.provider_execution_status, "uncertain")
            self.assertIsNone(job.locked_at)
            self.assertIsNotNone(job.completed_at)
            claimed_ids = claim_pending_image_generation_jobs(db)
            self.assertEqual(claimed_ids, [])

    def test_ai_render_binds_target_when_entity_has_no_user_image(self) -> None:
        with self.SessionLocal() as db:
            food = Food(
                id="food-target",
                family_id="family-test",
                name="番茄炒蛋",
                type="dish",
                category="家常菜",
                created_by="user-test",
                updated_by="user-test",
            )
            db.add(food)
            db.commit()

        response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
                "target_entity_type": "food",
                "target_entity_id": "food-target",
            },
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job_id"]

        process_image_generation_job(
            job_id,
            session_factory=self.SessionLocal,
            client_factory=FakeImageGenerationClient,
        )

        payload = self.client.get(f"/api/media/ai-render/{job_id}").json()
        self.assertEqual(payload["bind_status"], "bound")
        generated_asset_id = payload["generated_asset"]["id"]
        with self.SessionLocal() as db:
            generated = db.get(MediaAsset, generated_asset_id)
            self.assertIsNotNone(generated)
            assert generated is not None
            self.assertEqual(generated.entity_type, "food")
            self.assertEqual(generated.entity_id, "food-target")

    def test_ai_render_skips_target_bind_when_user_uploaded_image_during_wait(self) -> None:
        with self.SessionLocal() as db:
            food = Food(
                id="food-with-upload",
                family_id="family-test",
                name="番茄炒蛋",
                type="dish",
                category="家常菜",
                created_by="user-test",
                updated_by="user-test",
            )
            user_asset = MediaAsset(
                id="photo-user",
                family_id="family-test",
                name="user.png",
                url="/media/family-test/user.png",
                file_path="family-test/user.png",
                source=MediaSource.UPLOAD,
                alt="用户上传图",
                entity_type="food",
                entity_id="food-with-upload",
                created_by="user-test",
            )
            db.add_all([food, user_asset])
            db.commit()

        response = self.client.post(
            "/api/media/ai-render",
            json={
                "mode": ImageGenerationMode.TEXT.value,
                "entity_type": MediaEntityType.FOOD.value,
                "title": "番茄炒蛋",
                "target_entity_type": "food",
                "target_entity_id": "food-with-upload",
            },
        )
        self.assertEqual(response.status_code, 202)
        job_id = response.json()["job_id"]

        process_image_generation_job(
            job_id,
            session_factory=self.SessionLocal,
            client_factory=FakeImageGenerationClient,
        )

        payload = self.client.get(f"/api/media/ai-render/{job_id}").json()
        self.assertEqual(payload["bind_status"], "skipped")
        generated_asset_id = payload["generated_asset"]["id"]
        with self.SessionLocal() as db:
            generated = db.get(MediaAsset, generated_asset_id)
            self.assertIsNotNone(generated)
            assert generated is not None
            self.assertIsNone(generated.entity_type)
            self.assertIsNone(generated.entity_id)

    def test_raw_object_key_route_is_not_public(self) -> None:
        response = self.client.get("/media/family-test/private.png")

        self.assertEqual(response.status_code, 404)

    def test_media_content_without_capability_is_unauthorized(self) -> None:
        response = self.client.get("/api/media/photo-private/content?variant=original")

        self.assertEqual(response.status_code, 401)

    def test_other_family_cannot_issue_media_access(self) -> None:
        response = self.client.get(
            "/api/media/photo-private/access",
            headers={"Authorization": "Bearer other-family"},
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["detail"], "Media asset not found")

    def test_expired_media_capability_is_unauthorized(self) -> None:
        now = utcnow()
        token = jwt.encode(
            {
                "aud": MEDIA_ACCESS_AUDIENCE,
                "typ": "media_access",
                "media_id": "photo-private",
                "family_id": "family-test",
                "variant": "original",
                "jti": "expired-media-ticket",
                "iat": now - timedelta(minutes=2),
                "exp": now - timedelta(seconds=1),
            },
            "media-ticket-test-secret-at-least-32-bytes",
            algorithm="HS256",
        )

        response = self.client.get(
            f"/api/media/photo-private/content?variant=original&ticket={token}"
        )

        self.assertEqual(response.status_code, 401)

    def test_deleted_media_is_not_readable_with_unexpired_capability(self) -> None:
        access_response = self.client.get("/api/media/photo-private/access")
        self.assertEqual(access_response.status_code, 200)
        signed_url = access_response.json()["url"]
        with self.SessionLocal() as db:
            asset = db.get(MediaAsset, "photo-private")
            assert asset is not None
            db.delete(asset)
            db.commit()

        response = self.client.get(signed_url)

        self.assertEqual(response.status_code, 404)

    def test_signed_media_id_url_reads_selected_asset_without_exposing_object_key(self) -> None:
        fixed_now = utcnow()
        with patch("app.services.access_tickets.utcnow", return_value=fixed_now):
            access_response = self.client.get("/api/media/photo-private/access")
            second_access = self.client.get("/api/media/photo-private/access")

        self.assertEqual(access_response.status_code, 200)
        self.assertEqual(second_access.status_code, 200)
        payload = access_response.json()
        self.assertEqual(second_access.json()["url"], payload["url"])
        self.assertIn("/api/media/photo-private/content", payload["url"])
        self.assertNotIn("family-test/private.png", payload["url"])
        self.assertIn("variant=card", payload["variants"]["card"]["url"])
        from app.services.media_storage import MediaContentStream

        with patch(
            "app.api.media.open_media_object_stream",
            return_value=MediaContentStream(
                chunks=iter((b"p", b"ng")),
                content_type="image/png",
                content_length=3,
            ),
        ) as open_stream:
            response = self.client.get(payload["url"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"png")
        self.assertEqual(response.headers["content-type"], "image/png")
        self.assertEqual(response.headers["content-length"], "3")
        cache_control = response.headers["cache-control"]
        self.assertTrue(cache_control.startswith("private, max-age="), cache_control)
        self.assertTrue(cache_control.endswith(", immutable"), cache_control)
        self.assertNotIn("public", cache_control)
        etag = response.headers["etag"]
        self.assertTrue(etag.startswith('"') and etag.endswith('"'), etag)
        self.assertNotIn("family-test/private.png", etag)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        open_stream.assert_called_once_with("family-test/private.png")

        with patch("app.api.media.open_media_object_stream") as stream_on_304:
            not_modified = self.client.get(payload["url"], headers={"If-None-Match": etag})
            weak_not_modified = self.client.get(payload["url"], headers={"If-None-Match": f"W/{etag}"})
        self.assertEqual(not_modified.status_code, 304)
        self.assertEqual(not_modified.headers["etag"], etag)
        self.assertEqual(weak_not_modified.status_code, 304)
        stream_on_304.assert_not_called()

        # Deleting the DB asset immediately revokes even conditional 304 requests.
        with self.SessionLocal() as db:
            asset = db.get(MediaAsset, "photo-private")
            assert asset is not None
            db.delete(asset)
            db.commit()
        revoked = self.client.get(payload["url"], headers={"If-None-Match": etag})
        self.assertEqual(revoked.status_code, 404)


if __name__ == "__main__":
    unittest.main()
