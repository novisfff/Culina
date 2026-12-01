from __future__ import annotations

from collections import defaultdict

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain import MediaAsset
from app.services.media import active_media_asset_condition


def get_media_assets_for_family(db: Session, family_id: str) -> list[MediaAsset]:
    statement = select(MediaAsset).where(
        MediaAsset.family_id == family_id,
        active_media_asset_condition(),
    )
    return list(db.scalars(statement))


def get_media_assets_for_entities(
    db: Session,
    *,
    family_id: str,
    entity_type: str,
    entity_ids: list[str],
) -> list[MediaAsset]:
    ids = list(dict.fromkeys(entity_ids))
    if not ids:
        return []
    statement = select(MediaAsset).where(
        MediaAsset.family_id == family_id,
        MediaAsset.entity_type == entity_type,
        MediaAsset.entity_id.in_(ids),
    )
    return list(db.scalars(statement))


def build_media_map(assets: list[MediaAsset]) -> dict[tuple[str, str], list[MediaAsset]]:
    media_map: dict[tuple[str, str], list[MediaAsset]] = defaultdict(list)
    for asset in assets:
        if asset.entity_type and asset.entity_id:
            media_map[(asset.entity_type, asset.entity_id)].append(asset)
    return media_map
