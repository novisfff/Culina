from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping


CATALOG_VERSION = "auto-execution.v1"


@dataclass(frozen=True, slots=True)
class AutoExecutionActionDefinition:
    key: str
    label: str
    description: str
    exclusions: str
    member_opt_in_required: bool
    family_policy_required: bool
    limits: Mapping[str, int]


def _definition(
    key: str,
    label: str,
    description: str,
    exclusions: str,
    member_opt_in_required: bool,
    family_policy_required: bool,
    limits: dict[str, int],
) -> AutoExecutionActionDefinition:
    return AutoExecutionActionDefinition(
        key=key,
        label=label,
        description=description,
        exclusions=exclusions,
        member_opt_in_required=member_opt_in_required,
        family_policy_required=family_policy_required,
        limits=MappingProxyType(limits),
    )


AUTO_EXECUTION_CATALOG = MappingProxyType({
    item.key: item
    for item in (
        _definition("food.set_favorite", "收藏状态", "收藏或取消收藏一个已有食物", "不修改食物资料或图片", True, False, {}),
        _definition("meal_log.rate_food", "餐食评分", "一次评分或取消评分最多 5 个食物项", "不修改餐食组成、参与人或图片", True, False, {"items": 5}),
        _definition("shopping_list.safe_write", "购物清单安全操作", "新增、修改、恢复、划掉杂项或删除待买最多 5 项", "不标记目录食材/食物买到、不入库、不删已完成项", True, True, {"add_or_restore_items": 5, "update_items": 5, "delete_items": 5}),
        _definition("meal_log.simple_create", "简单餐食记录", "使用最多 5 个已有食物新增一餐（可关联同日同餐计划）", "不扣库存、不添加图片", True, False, {"foods": 5}),
        _definition("meal_plan.simple_create", "餐食计划安全操作", "新增、修改、切换状态或删除最多 5 条餐食计划", "不标记已做、不联动购物清单、不删已关联餐食记录的计划", True, False, {"items": 5}),
    )
})
