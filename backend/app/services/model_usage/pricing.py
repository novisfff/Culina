from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.enums import (
    FamilyModelConfigRevisionStatus,
    FamilyModelSearchProfileStatus,
    ModelUsageCapability,
    ModelUsageMeterRole,
)
from app.models.model_usage import ModelUsagePriceVersion
from app.repos.family_model_settings.configurations import (
    get_config_revision,
    get_search_profile,
)
from app.repos.family_model_settings.profiles import lock_family_model_settings
from app.repos.model_usage.catalog import (
    get_candidate_search_price_version,
    get_complete_active_family_price_version,
    list_active_family_price_versions,
    price_rates_for_variant,
)
from app.services.model_usage.configured_variants import configured_usage_variants
from app.services.model_usage.errors import ModelUsageContractError
from app.services.model_usage.types import UsageContext


@dataclass(frozen=True, slots=True)
class ActiveModelPriceSnapshot:
    """The config/price pair observed while holding a family's settings lock."""

    family_id: str
    config_revision_id: str
    price_version_id: str
    search_profile_id: str | None


def _family_price_version_is_complete(
    db: Session,
    *,
    version: ModelUsagePriceVersion,
) -> bool:
    """Check full active-config coverage without relying on a mutable pointer."""

    if version.config_revision_id is None:
        return False
    variants = configured_usage_variants(
        db,
        family_id=version.family_id or "",
        config_revision_id=version.config_revision_id,
    )
    for variant in variants:
        rows = price_rates_for_variant(
            db,
            price_version_id=version.id,
            provider=variant.provider,
            billing_model=variant.billing_model,
            capability=variant.capability,
            variant_key=variant.variant_key,
        )
        available = {
            row.meter
            for row in rows
            if row.meter_role is ModelUsageMeterRole.BILLABLE
            and row.billing_scheme_key == variant.billing_scheme_key
            and row.unit_price_cny is not None
        }
        if available != variant.billable_meters:
            return False
    return True


def require_complete_active_price_version(
    db: Session,
    *,
    family_id: str,
    config_revision_id: str,
    price_version_id: str,
) -> ModelUsagePriceVersion:
    version = get_complete_active_family_price_version(
        db,
        family_id=family_id,
        config_revision_id=config_revision_id,
        price_version_id=price_version_id,
    )
    if version is None:
        raise ModelUsageContractError("family_model_price_version_not_found")
    if not _family_price_version_is_complete(db, version=version):
        raise ModelUsageContractError("family_model_price_incomplete")
    return version


def require_candidate_price_for_search_profile(
    db: Session,
    *,
    family_id: str,
    price_version_id: str,
    search_profile_id: str,
) -> ModelUsagePriceVersion:
    version = get_candidate_search_price_version(
        db,
        family_id=family_id,
        search_profile_id=search_profile_id,
        price_version_id=price_version_id,
    )
    if version is None:
        raise ModelUsageContractError("candidate_price_scope_mismatch")
    return version


def family_price_version_for_context(
    db: Session,
    context: UsageContext,
) -> ModelUsagePriceVersion | None:
    """Resolve a family/candidate price without falling back across scopes."""

    family_id = context.attribution.family_id
    if context.config_revision_id is None:
        if context.explicit_price_version_id is None:
            if context.search_profile_id is not None:
                raise ModelUsageContractError("candidate_price_scope_mismatch")
            return None
        if (
            context.search_profile_id is None
            or context.capability is not ModelUsageCapability.EMBEDDING
        ):
            raise ModelUsageContractError("candidate_price_scope_mismatch")
        return require_candidate_price_for_search_profile(
            db,
            family_id=family_id,
            price_version_id=context.explicit_price_version_id,
            search_profile_id=context.search_profile_id,
        )

    if context.explicit_price_version_id is not None:
        return require_complete_active_price_version(
            db,
            family_id=family_id,
            config_revision_id=context.config_revision_id,
            price_version_id=context.explicit_price_version_id,
        )

    settings = lock_family_model_settings(db, family_id=family_id)
    if settings.active_config_revision_id == context.config_revision_id:
        if settings.active_price_version_id is None:
            return None
        version = get_complete_active_family_price_version(
            db,
            family_id=family_id,
            config_revision_id=context.config_revision_id,
            price_version_id=settings.active_price_version_id,
        )
        if version is None:
            raise ModelUsageContractError("family_model_price_pointer_invalid")
        return version

    for version in list_active_family_price_versions(
        db,
        family_id=family_id,
        config_revision_id=context.config_revision_id,
    ):
        if _family_price_version_is_complete(db, version=version):
            return version
    return None


def lock_active_model_price_snapshot(
    db: Session,
    *,
    family_id: str,
) -> ActiveModelPriceSnapshot:
    """Lock and return the active config/price pair for durable active work."""

    settings = lock_family_model_settings(db, family_id=family_id)
    if (
        settings.active_config_revision_id is None
        or settings.active_price_version_id is None
    ):
        raise ModelUsageContractError("family_model_settings_not_configured")
    require_complete_active_price_version(
        db,
        family_id=family_id,
        config_revision_id=settings.active_config_revision_id,
        price_version_id=settings.active_price_version_id,
    )
    revision = get_config_revision(
        db,
        family_id=family_id,
        config_revision_id=settings.active_config_revision_id,
    )
    if revision is None or revision.status is not FamilyModelConfigRevisionStatus.PUBLISHED:
        raise ModelUsageContractError("family_model_config_pointer_invalid")
    if settings.active_search_profile_id is not None:
        profile = get_search_profile(
            db,
            family_id=family_id,
            search_profile_id=settings.active_search_profile_id,
        )
        if (
            profile is None
            or profile.status is not FamilyModelSearchProfileStatus.ACTIVE
            or revision.search_profile_id != profile.id
        ):
            raise ModelUsageContractError("family_model_search_profile_pointer_invalid")
    return ActiveModelPriceSnapshot(
        family_id=family_id,
        config_revision_id=settings.active_config_revision_id,
        price_version_id=settings.active_price_version_id,
        search_profile_id=settings.active_search_profile_id,
    )
