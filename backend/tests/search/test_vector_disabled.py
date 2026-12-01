from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.enums import (
    FamilyModelProviderStatus,
    FamilyModelSearchProfileStatus,
    ModelUsageCapability,
)
from app.models.domain import Family, Ingredient, SearchDocument, SearchIndexJob
from app.models.family_model_settings import (
    FamilyModelCapabilityBinding,
    FamilyModelConfigRevision,
    FamilyModelProviderProfile,
    FamilyModelProviderProfileVersion,
    FamilyModelSettings,
    FamilySearchProfile,
    FamilySearchProfileDocument,
)
from app.services.family_model_settings.status import project_member_safe_ai_status
from app.services.search.hybrid import hybrid_search
from app.services.search.indexing import delete_search_document
from app.services.search.jobs import (
    SEARCH_DOCUMENT_DELETE_PENDING,
    SEARCH_PROFILE_POINT_DELETE_PENDING,
    enqueue_document_for_family_profiles,
    process_search_index_job,
)


def _disabled_vector_settings() -> SimpleNamespace:
    return SimpleNamespace(
        search_hybrid_enabled=True,
        search_vector_backend="disabled",
        qdrant_url="",
        qdrant_api_key="",
        qdrant_timeout_seconds=10.0,
    )


def _seed_family_with_active_profile(db: Session) -> tuple[FamilySearchProfile, SearchDocument]:
    family = Family(id="fam-vec-off", name="纯关键词家庭", motto="", location="")
    provider = FamilyModelProviderProfile(
        id="prov-vec-off",
        family_id=family.id,
        display_name="Embedding",
        credential_scope_checksum="scope-vec-off",
        status=FamilyModelProviderStatus.ACTIVE,
        created_by="owner-1",
        updated_by="owner-1",
    )
    provider_version = FamilyModelProviderProfileVersion(
        id="pver-vec-off",
        family_id=family.id,
        profile_id=provider.id,
        version_number=1,
        adapter_kind="openai_compatible_http",
        auth_mode="no_auth",
        api_base_url="https://example.com/v1",
        credential_scope_checksum="scope-vec-off",
        endpoint_fingerprint="fp-vec-off",
        created_by="owner-1",
    )
    provider.current_profile_version_id = provider_version.id
    revision = FamilyModelConfigRevision(
        id="rev-vec-off",
        family_id=family.id,
        version_number=1,
        config_checksum="cfg-vec-off",
        change_note="init",
        published_by="owner-1",
    )
    profile = FamilySearchProfile(
        id="sprof-vec-off",
        family_id=family.id,
        provider_profile_id=provider.id,
        provider_profile_version_id=provider_version.id,
        adapter_kind="openai_compatible_http",
        embedding_model="embed-v1",
        dimensions=2,
        distance="Cosine",
        document_builder_version="v1",
        index_identity_checksum="chk-vec-off",
        qdrant_collection="culina_fsp_vec_off",
        status=FamilyModelSearchProfileStatus.ACTIVE,
    )
    revision.search_profile_id = profile.id
    settings = FamilyModelSettings(
        family_id=family.id,
        active_config_revision_id=revision.id,
        active_price_version_id="price-vec-off",
        active_search_profile_id=profile.id,
    )
    binding = FamilyModelCapabilityBinding(
        id="bind-vec-off-emb",
        family_id=family.id,
        config_revision_id=revision.id,
        capability=ModelUsageCapability.EMBEDDING,
        variant_key="search",
        enabled=True,
        provider_profile_id=provider.id,
        provider_profile_version_id=provider_version.id,
        requested_model="embed-v1",
        billing_scheme_key="embedding-v1",
        identity_checksum="bind-chk-vec-off",
        options_json={},
    )
    ingredient = Ingredient(
        id="ing-vec-off",
        family_id=family.id,
        name="西红柿",
        category="蔬菜",
        default_unit="个",
    )
    document = SearchDocument(
        id="sdoc-vec-off",
        family_id=family.id,
        entity_type="ingredient",
        entity_id=ingredient.id,
        title_text="西红柿",
        keyword_text="西红柿 番茄",
        detail_text="新鲜西红柿",
        semantic_text="食材：西红柿",
        metadata_json={},
        content_hash="h" * 64,
        document_builder_version="v1",
    )
    db.add_all(
        (
            family,
            provider,
            provider_version,
            revision,
            profile,
            settings,
            binding,
            ingredient,
            document,
        )
    )
    db.flush()
    return profile, document


def test_vector_disabled_skips_profile_fanout_and_preexisting_profile_embedding_calls(
    model_usage_db: Session,
) -> None:
    profile, document = _seed_family_with_active_profile(model_usage_db)
    profile_doc = FamilySearchProfileDocument(
        id="spdoc-vec-off",
        family_id=profile.family_id,
        search_profile_id=profile.id,
        search_document_id=document.id,
        content_hash=document.content_hash,
        generation=1,
        status="pending",
    )
    preexisting_job = SearchIndexJob(
        id="job-preexisting-profile",
        family_id=profile.family_id,
        search_profile_id=profile.id,
        config_revision_id="rev-vec-off",
        price_version_id="price-vec-off",
        document_generation=1,
        user_id="owner-1",
        status="queued",
        entity_type=document.entity_type,
        entity_id=document.entity_id,
        target_name=document.title_text,
        vector_status="pending",
    )
    model_usage_db.add_all((profile_doc, preexisting_job))
    model_usage_db.commit()

    class _ExplodingEmbeddingClient:
        def embed_text(self, *args, **kwargs):
            raise AssertionError("embedding provider must not be called when vector backend is disabled")

    factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    with patch(
        "app.services.search.vector_store.get_settings",
        return_value=_disabled_vector_settings(),
    ):
        fanned = enqueue_document_for_family_profiles(
            model_usage_db,
            document,
            user_id="owner-1",
        )
        assert fanned == ()

        process_search_index_job(
            preexisting_job.id,
            session_factory=factory,
            embedding_client=_ExplodingEmbeddingClient(),  # type: ignore[arg-type]
        )

    model_usage_db.expire_all()
    done = model_usage_db.get(SearchIndexJob, preexisting_job.id)
    assert done is not None
    assert done.status == "succeeded"
    assert done.vector_status == "skipped"


def test_vector_disabled_deletes_canonical_document_and_drains_delete_jobs_without_qdrant(
    model_usage_db: Session,
) -> None:
    profile, document = _seed_family_with_active_profile(model_usage_db)
    profile_doc = FamilySearchProfileDocument(
        id="spdoc-del-1",
        family_id=profile.family_id,
        search_profile_id=profile.id,
        search_document_id=document.id,
        content_hash=document.content_hash,
        generation=1,
        status="indexed",
    )
    model_usage_db.add(profile_doc)
    model_usage_db.commit()

    with patch(
        "app.services.search.vector_store.get_settings",
        return_value=_disabled_vector_settings(),
    ):
        delete_search_document(
            model_usage_db,
            family_id=profile.family_id,
            entity_type=document.entity_type,
            entity_id=document.entity_id,
            delete_vector=True,
            user_id="owner-1",
        )
        model_usage_db.commit()

    assert model_usage_db.get(SearchDocument, document.id) is None
    assert model_usage_db.get(FamilySearchProfileDocument, profile_doc.id) is None

    # Pre-queued deletion jobs left over from before switching to disabled must also drain cleanly.
    doc2 = SearchDocument(
        id="sdoc-vec-off-2",
        family_id=profile.family_id,
        entity_type="ingredient",
        entity_id="ing-vec-off-2",
        title_text="黄瓜",
        keyword_text="黄瓜",
        detail_text="",
        semantic_text="食材：黄瓜",
        metadata_json={},
        content_hash="g" * 64,
        document_builder_version="v1",
    )
    pdoc2 = FamilySearchProfileDocument(
        id="spdoc-del-2",
        family_id=profile.family_id,
        search_profile_id=profile.id,
        search_document_id=doc2.id,
        content_hash=doc2.content_hash,
        generation=1,
        status="indexed",
    )
    doc_del_job = SearchIndexJob(
        id="job-doc-del-off",
        family_id=profile.family_id,
        search_profile_id=None,
        user_id="owner-1",
        status="queued",
        entity_type=doc2.entity_type,
        entity_id=doc2.entity_id,
        target_name="黄瓜",
        vector_status=SEARCH_DOCUMENT_DELETE_PENDING,
    )
    point_del_job = SearchIndexJob(
        id="job-point-del-off",
        family_id=profile.family_id,
        search_profile_id=profile.id,
        user_id="owner-1",
        status="queued",
        entity_type="ingredient",
        entity_id="ing-vec-off-3",
        target_name="茄子",
        vector_status=SEARCH_PROFILE_POINT_DELETE_PENDING,
    )
    model_usage_db.add_all((doc2, pdoc2, doc_del_job, point_del_job))
    model_usage_db.commit()
    doc2_id = doc2.id
    doc_del_job_id = doc_del_job.id
    point_del_job_id = point_del_job.id

    factory = sessionmaker(bind=model_usage_db.get_bind(), expire_on_commit=False)
    with patch(
        "app.services.search.vector_store.get_settings",
        return_value=_disabled_vector_settings(),
    ):
        process_search_index_job(doc_del_job_id, session_factory=factory)
        process_search_index_job(point_del_job_id, session_factory=factory)

    model_usage_db.expire_all()
    assert model_usage_db.get(SearchDocument, doc2_id) is None
    assert model_usage_db.get(SearchIndexJob, doc_del_job_id).status == "succeeded"  # type: ignore[union-attr]
    assert model_usage_db.get(SearchIndexJob, point_del_job_id).status == "succeeded"  # type: ignore[union-attr]


def test_vector_disabled_hybrid_search_not_degraded_and_ai_status_marks_embedding_unavailable(
    model_usage_db: Session,
) -> None:
    profile, _document = _seed_family_with_active_profile(model_usage_db)
    model_usage_db.commit()

    disabled = _disabled_vector_settings()
    with (
        patch("app.services.search.hybrid.get_settings", return_value=disabled),
        patch("app.services.search.vector_store.get_settings", return_value=disabled),
    ):
        response = hybrid_search(
            model_usage_db,
            family_id=profile.family_id,
            query="西红柿",
            scopes=["ingredient"],
            limit=10,
            offset=0,
        )
        assert response.degraded is False
        assert response.degradation_code is None
        assert [item.entity_id for item in response.items] == ["ing-vec-off"]

        status_payload = project_member_safe_ai_status(
            model_usage_db,
            family_id=profile.family_id,
        )
        assert status_payload["capabilities"]["embedding"] == "unavailable"
