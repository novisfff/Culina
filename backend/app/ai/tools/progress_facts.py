"""Deterministic verifiable progress descriptions derived directly from actual tool outputs (Spec §6.4)."""

from __future__ import annotations

from typing import Any


def _list_len(container: Any, *keys: str) -> int | None:
    if not isinstance(container, dict):
        return None
    for key in keys:
        value = container.get(key)
        if isinstance(value, list):
            return len(value)
    return None


def _count_or_list_len(container: Any, *, count_keys: tuple[str, ...], list_keys: tuple[str, ...]) -> int | None:
    if not isinstance(container, dict):
        return None
    for key in count_keys:
        value = container.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return _list_len(container, *list_keys)


def verifiable_tool_progress_message(
    *,
    tool_name: str,
    display_name: str,
    side_effect: str,
    status: str,
    output: Any = None,
) -> str:
    """Build a concrete, tool-output-verified progress string for visible timeline activities."""
    if tool_name == "human.request_input" and status not in {"failed", "circuit_open"}:
        return "等待用户补充信息"
    if status == "circuit_open":
        return f"「{display_name}」参数多次异常，已停止调用"
    if status == "failed":
        return f"「{display_name}」调用失败"
    if status != "completed" or not isinstance(output, dict) or output.get("error"):
        if side_effect == "draft":
            return f"生成「{display_name}」"
        return f"调用「{display_name}」"

    if tool_name == "kitchen.read_planning_snapshot":
        inv = output.get("inventory") if isinstance(output.get("inventory"), dict) else {}
        shopping = (
            output.get("pendingShopping")
            if isinstance(output.get("pendingShopping"), dict)
            else (output.get("shopping") if isinstance(output.get("shopping"), dict) else {})
        )
        avail = _count_or_list_len(
            inv,
            count_keys=("availableCount",),
            list_keys=("availableHighlights", "availableItems", "items"),
        )
        expiring = _count_or_list_len(
            inv,
            count_keys=("expiringCount",),
            list_keys=("expiringItems", "expiringSoon"),
        )
        open_shop = _count_or_list_len(
            shopping,
            count_keys=("pendingCount", "openCount"),
            list_keys=("items", "openItems"),
        )
        facts: list[str] = []
        if avail is not None:
            facts.append(f"可用库存 {avail} 项")
        if expiring is not None:
            facts.append(f"临期 {expiring} 项")
        if open_shop is not None:
            facts.append(f"待买 {open_shop} 项")
        if facts:
            return f"已读取家庭规划快照（{'、'.join(facts)}）"

    if tool_name == "inventory.read":
        focus = str(output.get("queryFocus") or "")
        if focus == "overview":
            avail = output.get("availableCount")
            expiring = output.get("expiringCount")
            if isinstance(avail, int) and not isinstance(avail, bool):
                extra = f"（临期 {expiring} 项）" if isinstance(expiring, int) and not isinstance(expiring, bool) else ""
                return f"已读取家庭库存概览（可用 {avail} 项{extra}）"
        focus_labels = {
            "available": "可用库存",
            "expiring": "临期库存",
            "expired": "过期库存",
            "low_stock": "低库存",
        }
        count = _count_or_list_len(output, count_keys=("count",), list_keys=("items", "availableItems", "expiringItems"))
        if count is not None:
            return f"已读取{focus_labels.get(focus, '家庭库存')} {count} 项"

    if tool_name == "inventory.read_available_items":
        count = _list_len(output, "items", "availableItems")
        if count is not None:
            return f"已读取可用库存 {count} 项"

    if tool_name == "inventory.read_expiring_items":
        count = _list_len(output, "items", "expiringItems")
        if count is not None:
            return f"已读取临期库存 {count} 项"

    if tool_name == "recipe.batch_preview_cook":
        items = output.get("items") if isinstance(output.get("items"), list) else output.get("results")
        if isinstance(items, list):
            conversion_errors = sum(
                1
                for item in items
                if isinstance(item, dict) and bool(item.get("conversionError"))
            )
            shortage_recipes = sum(
                1
                for item in items
                if isinstance(item, dict)
                and not bool(item.get("conversionError"))
                and (
                    (isinstance(item.get("shortageCount"), int) and item["shortageCount"] > 0)
                    or (isinstance(item.get("shortages"), list) and len(item["shortages"]) > 0)
                )
            )
            if conversion_errors > 0:
                return f"已核对 {len(items)} 道菜谱，{shortage_recipes} 道存在缺料，{conversion_errors} 道换算受阻"
            return f"已核对 {len(items)} 道菜谱，{shortage_recipes} 道存在缺料"

    if tool_name in {"catalog.resolve", "ingredient.batch_resolve", "food.batch_resolve"}:
        results = output.get("results")
        if isinstance(results, list):
            if isinstance(output.get("exactCount"), int) and not isinstance(output.get("exactCount"), bool):
                matched = int(output["exactCount"])
            else:
                matched = sum(
                    1
                    for item in results
                    if isinstance(item, dict)
                    and (
                        item.get("status") == "exact"
                        or bool(item.get("matched"))
                        or bool(item.get("exactMatch"))
                        or bool(item.get("candidates"))
                    )
                )
            return f"已解析 {len(results)} 个名称（匹配 {matched} 项）"

    if tool_name == "meal_plan.read_existing":
        count = _list_len(output, "items", "plans", "mealPlans")
        if count is not None:
            return f"已读取现有餐食计划 {count} 条"

    if tool_name == "shopping.read":
        count = _count_or_list_len(output, count_keys=("count",), list_keys=("items", "openItems"))
        if count is not None:
            return f"已读取购物清单 {count} 项"

    if tool_name in {"shopping.read_pending", "shopping_list.read_open"}:
        count = _count_or_list_len(output, count_keys=("count",), list_keys=("items", "openItems"))
        if count is not None:
            return f"已读取当前待买清单 {count} 项"

    if tool_name == "family_memory.read":
        count = _count_or_list_len(output, count_keys=("count",), list_keys=("items",))
        if count is not None:
            return f"已读取有效记忆 {count} 条"

    if tool_name == "workspace.read_tape_entry":
        seq = output.get("tapeSeq")
        if isinstance(seq, int):
            return f"已回读执行记录 #{seq}"

    if tool_name == "plan.update":
        plan = output.get("plan") if isinstance(output.get("plan"), dict) else {}
        completed = plan.get("completedCount")
        total = plan.get("totalCount")
        if isinstance(completed, int) and isinstance(total, int) and total > 0:
            return f"已更新任务进度（已完成 {completed}/{total} 步）"

    if tool_name == "changeset.update_item":
        seq = output.get("seq")
        dry_status = str(output.get("dryRunStatus") or "valid")
        status_note = "存在冲突需调整" if dry_status == "error" else ("有提醒" if dry_status == "warning" else "校验通过")
        if isinstance(seq, int):
            return f"已更新组合方案第 {seq} 项（{status_note}）"
        return f"已更新组合方案暂存项（{status_note}）"

    if tool_name == "changeset.remove_item":
        remaining = output.get("remainingItemCount")
        if isinstance(remaining, int):
            return f"已移除方案项（剩余 {remaining} 项）"
        return "已移除组合方案暂存项"

    if tool_name == "changeset.submit":
        count = output.get("itemCount")
        if isinstance(count, int):
            return f"已打包组合方案单（共 {count} 项，等待确认）"
        return "已提交组合方案单等待确认"

    if side_effect == "draft":
        if output.get("staged") is True:
            item_count = output.get("itemCount")
            if isinstance(item_count, int):
                return f"已暂存「{display_name}」（方案篮共 {item_count} 项）"
            return f"已暂存「{display_name}」到组合方案篮"
        return f"生成「{display_name}」"
    return f"调用「{display_name}」"
