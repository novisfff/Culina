from __future__ import annotations

import logging
from time import perf_counter

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload
from fastapi import APIRouter, Depends, HTTPException, Query, status

from app.core.deps import get_current_auth
from app.core.enums import UserRole
from app.core.utils import utcnow
from app.db.session import get_db
from app.db.transactions import commit_session
from app.models.domain import Food, FoodPlanItem, Ingredient, Recipe
from app.repos.media import build_media_map, get_food_media_map, get_media_assets_for_entities
from app.schemas.search import SearchIndexJobResponse, SearchResponseOut
from app.services.search.hybrid import HybridSearchResult, hybrid_search
from app.services.search.jobs import (
    get_search_index_job,
    list_active_search_index_jobs,
    retry_failed_search_index_job,
    search_index_job_can_retry,
)
from app.services.serializers import serialize_food, serialize_food_plan_item, serialize_ingredient, serialize_recipe

router = APIRouter(tags=["search"])
logger = logging.getLogger(__name__)

SEARCH_SCOPES = {
    "ingredients": "ingredient",
    "foods": "food",
    "recipes": "recipe",
    "meal_plans": "meal_plan",
    "food_plan": "meal_plan",
    "food_plan_items": "meal_plan",
    "ingredient": "ingredient",
    "food": "food",
    "recipe": "recipe",
    "meal_plan": "meal_plan",
}
DEFAULT_SCOPES = ["recipe", "food", "ingredient", "meal_plan"]


@router.get("/api/search", response_model=SearchResponseOut)
def search(
    q: str = Query(default="", max_length=100),
    scopes: str = Query(default="recipes,foods,ingredients,meal_plans"),
    limit: int = Query(default=20, ge=1, le=50),
    offset: int = Query(default=0, ge=0, le=200),
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    request_started_at = perf_counter()
    user, membership = auth
    query = q.strip()
    normalized_scopes = _parse_scopes(scopes)
    if not query:
        return {
            "items": [],
            "total": 0,
            "query": query,
            "search_mode": "hybrid",
            "degraded": False,
            "degradation_code": None,
        }

    hybrid_started_at = perf_counter()
    search_result = hybrid_search(
        db,
        family_id=membership.family_id,
        user_id=user.id,
        query=query,
        scopes=normalized_scopes,
        limit=limit,
        offset=offset,
    )
    hybrid_duration_ms = (perf_counter() - hybrid_started_at) * 1000
    entity_load_started_at = perf_counter()
    entity_payloads = _load_entities(
        db,
        family_id=membership.family_id,
        user_id=user.id,
        user_role=getattr(membership, "role", None),
        hits=search_result.items,
    )
    entity_load_duration_ms = (perf_counter() - entity_load_started_at) * 1000
    assembly_started_at = perf_counter()
    items = []
    for item in search_result.items:
        entity = entity_payloads.get((item.entity_type, item.entity_id))
        if entity is None:
            continue
        items.append(
            {
                "entity_type": item.entity_type,
                "entity_id": item.entity_id,
                "score": item.score,
                "keyword_score": item.keyword_score,
                "semantic_score": item.semantic_score,
                "business_score": item.business_score,
                "match_reason": item.match_reason,
                "entity": entity,
            }
        )
    assembly_duration_ms = (perf_counter() - assembly_started_at) * 1000
    logger.info(
        "Search API request completed",
        extra={
            "search_timing": {
                "hybrid_search_ms": round(hybrid_duration_ms, 3),
                "entity_load_ms": round(entity_load_duration_ms, 3),
                "response_assembly_ms": round(assembly_duration_ms, 3),
                "route_total_ms": round((perf_counter() - request_started_at) * 1000, 3),
                "result_count": len(items),
            }
        },
    )
    dropped = max(0, len(search_result.items) - len(items))
    adjusted_total = max(len(items), search_result.total - dropped)
    return {
        "items": items,
        "total": adjusted_total,
        "query": search_result.query,
        "search_mode": search_result.search_mode,
        "degraded": search_result.degraded,
        "degradation_code": search_result.degradation_code,
    }


def _parse_scopes(value: str) -> list[str]:
    scopes = []
    for raw_scope in value.split(","):
        normalized = raw_scope.strip().lower()
        if not normalized:
            continue
        scope = SEARCH_SCOPES.get(normalized)
        if scope is None:
            raise HTTPException(status_code=400, detail=f"不支持的搜索范围：{raw_scope.strip()}")
        if scope and scope not in scopes:
            scopes.append(scope)
    return scopes or list(DEFAULT_SCOPES)


def _load_entities(
    db: Session,
    *,
    family_id: str,
    user_id: str,
    user_role: UserRole | None = None,
    hits: list[HybridSearchResult],
) -> dict[tuple[str, str], dict]:
    ids_by_type: dict[str, list[str]] = {"ingredient": [], "food": [], "recipe": [], "meal_plan": []}
    for hit in hits:
        if hit.entity_id not in ids_by_type.get(hit.entity_type, []):
            ids_by_type[hit.entity_type].append(hit.entity_id)

    payloads: dict[tuple[str, str], dict] = {}
    if ids_by_type["ingredient"]:
        ingredients = list(
            db.scalars(
                select(Ingredient).where(
                    Ingredient.family_id == family_id,
                    Ingredient.id.in_(ids_by_type["ingredient"]),
                    Ingredient.archived_at.is_(None),
                )
            )
        )
        media_map = build_media_map(get_media_assets_for_entities(db, family_id=family_id, entity_type="ingredient", entity_ids=[item.id for item in ingredients]))
        payloads.update({("ingredient", item.id): serialize_ingredient(item, media_map) for item in ingredients})

    if ids_by_type["food"]:
        from app.services.food_inventory import load_food_stock_summaries

        foods = list(
            db.scalars(
                select(Food).where(
                    Food.family_id == family_id,
                    Food.id.in_(ids_by_type["food"]),
                    Food.archived_at.is_(None),
                )
            )
        )
        media_map = get_food_media_map(
            db,
            family_id=family_id,
            food_ids=[item.id for item in foods],
            foods=foods,
        )
        stock_summaries = load_food_stock_summaries(db, family_id=family_id, foods=foods)
        payloads.update(
            {
                ("food", item.id): serialize_food(
                    item,
                    media_map,
                    stock_summary=stock_summaries.get(item.id),
                )
                for item in foods
            }
        )

    if ids_by_type["recipe"]:
        recipes = list(
            db.scalars(
                select(Recipe)
                .where(
                    Recipe.family_id == family_id,
                    Recipe.id.in_(ids_by_type["recipe"]),
                    Recipe.archived_at.is_(None),
                )
                .options(selectinload(Recipe.ingredient_items), selectinload(Recipe.steps), selectinload(Recipe.cook_logs))
            )
        )
        media_map = build_media_map(get_media_assets_for_entities(db, family_id=family_id, entity_type="recipe", entity_ids=[item.id for item in recipes]))
        now = utcnow()
        payloads.update(
            {
                ("recipe", item.id): serialize_recipe(
                    item,
                    media_map,
                    user_id=user_id,
                    user_role=user_role,
                    now=now,
                )
                for item in recipes
            }
        )
    if ids_by_type["meal_plan"]:
        items = list(
            db.scalars(
                select(FoodPlanItem)
                .where(
                    FoodPlanItem.family_id == family_id,
                    FoodPlanItem.id.in_(ids_by_type["meal_plan"]),
                )
                .options(selectinload(FoodPlanItem.food).selectinload(Food.recipe))
            )
        )
        payloads.update({("meal_plan", item.id): serialize_food_plan_item(item) for item in items})
    return payloads


def _render_search_index_job_response(job, *, db: Session) -> dict:
    return {
        "job_id": job.id,
        "status": job.status,
        "error": job.error,
        "error_code": job.error_code,
        "can_retry": search_index_job_can_retry(db, job),
        "entity_type": job.entity_type,
        "entity_id": job.entity_id,
        "target_name": job.target_name,
        "vector_status": job.vector_status,
        "created_at": job.created_at,
        "completed_at": job.completed_at,
    }


@router.get("/api/search/index-jobs/active", response_model=list[SearchIndexJobResponse])
def list_active_search_index_job_notifications(
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> list[dict]:
    _, membership = auth
    return [
        _render_search_index_job_response(job, db=db)
        for job in list_active_search_index_jobs(db, family_id=membership.family_id)
    ]


@router.get("/api/search/index-jobs/{job_id}", response_model=SearchIndexJobResponse)
def get_search_index_job_notification(
    job_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    job = get_search_index_job(db, family_id=membership.family_id, job_id=job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Search index job not found")
    return _render_search_index_job_response(job, db=db)


@router.post("/api/search/index-jobs/{job_id}/retry", response_model=SearchIndexJobResponse)
def retry_search_index_job_notification(
    job_id: str,
    auth: tuple = Depends(get_current_auth),
    db: Session = Depends(get_db),
) -> dict:
    _, membership = auth
    try:
        job = retry_failed_search_index_job(db, family_id=membership.family_id, job_id=job_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Search index job not found")
    commit_session(db)
    return _render_search_index_job_response(job, db=db)
