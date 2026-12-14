from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.ai.kitchen.context import AgentContext
from app.core.enums import MediaEntityType
from app.models.domain import Ingredient
from app.services.ingredient_units import get_supported_units, serialize_unit_conversions


@dataclass(slots=True)
class RecipeDraftGenerationInput:
    prompt: str = ""
    subject: dict[str, Any] = field(default_factory=dict)


def _string(value: Any, fallback: str = "") -> str:
    return value.strip() if isinstance(value, str) and value.strip() else fallback


def _tag_list(value: Any, *, maximum: int = 8) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        for tag in re.split(r"[,，、/；;\n]+", item):
            normalized = tag.strip()
            if not normalized or normalized in seen:
                continue
            result.append(normalized)
            seen.add(normalized)
            if len(result) >= maximum:
                return result
    return result


def _subject_list(request: RecipeDraftGenerationInput, key: str) -> list[str]:
    value = request.subject.get(key)
    if not isinstance(value, list):
        return []
    return [item.strip() for item in value if isinstance(item, str) and item.strip()]


def _selected_ingredient_lines(context: AgentContext) -> list[str]:
    def unit_context(item: Ingredient) -> str:
        supported_units = get_supported_units(item.default_unit, item.unit_conversions)
        conversions = serialize_unit_conversions(item.default_unit, item.unit_conversions)
        conversion_text = "，".join(
            f"1{entry['unit']}={entry['ratio_to_default']:g}{item.default_unit}"
            for entry in conversions
        )
        quantity_mode = item.quantity_tracking_mode.value if hasattr(item.quantity_tracking_mode, "value") else str(item.quantity_tracking_mode)
        parts = [f"默认单位={item.default_unit}", f"计量模式={quantity_mode}"]
        if supported_units:
            parts.append(f"支持单位={','.join(supported_units)}")
        if conversion_text:
            parts.append(f"换算={conversion_text}")
        return " ".join(parts)

    return [
        f"- id={item.id} 名称={item.name} 分类={item.category} {unit_context(item)} 存放={item.default_storage}"
        for item in context.ingredients
    ]


def build_recipe_draft_messages(context: AgentContext, request: RecipeDraftGenerationInput) -> tuple[str, str]:
    title = _string(request.subject.get("title"))
    servings = request.subject.get("servings") or ""
    prep_minutes = request.subject.get("prepMinutes") or request.subject.get("prep_minutes") or ""
    difficulty = request.subject.get("difficulty") or ""
    scene_tags = _subject_list(request, "sceneTags") or _subject_list(request, "scene_tags")
    extra_ingredients = _subject_list(request, "extraIngredients") or _subject_list(request, "extra_ingredients")

    system = """
你是 Culina 的家庭菜谱生成智能体。你不能输出 JSON 作为最终答案；必须调用 recipe.create_draft 工具生成菜谱草稿。
硬规则：
- 菜谱必须真实可做，适合家庭厨房复做，不生成品牌、人物、医疗功效或营养治疗承诺。
- 系统食材必须保留对应 ingredient_id，并优先使用默认单位。
- 对 `quantityTrackingMode=track_quantity` 的食材，ingredient_items 中的 quantity 和 unit 必须已经换算到该食材的默认单位；用户给出支持单位时按配置换算后填写默认单位。
- 对 `quantityTrackingMode=not_track_quantity` 的食材，不需要硬填结构化 quantity/unit；把“少许、喷油、按口味、出锅前撒”等用量线索写在步骤 text 或 note 里。
- 如果用户给出的单位没有配置换算关系，不要硬编库存扣减数量；可把口语用量写入步骤或 tips，等待用户先补充食材单位配置。
- 自由食材进入 ingredient_items 前必须先调用 ingredient.search 召回当前家庭候选；明确是同一食材时才绑定真实 ingredient_id。
- ingredient.search 只是候选召回，不能把检索结果自动当作匹配成功；多个候选或不确定时，不要强行绑定。
- 没有合适候选的自由食材不要写入 ingredient_items，可写入步骤、tips 或说明，等待用户先补充食材档案。
- ingredient_items 只能包含已绑定真实 ingredient_id 的食材；ingredient_id 不能为空。
- ingredient_items 要完整列出全部主料、必要辅料和主要调料/蘸料（最多 40 项），不要为压缩行数而把调料藏进步骤、tips 或并入其他食材备注；盐、生抽、老抽、料酒、醋、糖、淀粉、食用油、姜、葱、蒜、辣椒、花椒、胡椒粉、香油、蚝油等只要会明显影响成菜且能匹配真实食材，都应独立列项。原文明确强调“不用/不放”的食材禁止加入 ingredient_items。
- 只有点缀项、极少量可选调味、按口味自调且不适合库存追踪的内容，才可以写入步骤或 tips；主要调料没有候选食材时，必须在 tips 中提示需要先补食材档案或确认替代项。
- 数量要按 servings 估算，不能都写 1 或“适量”；但 `quantityTrackingMode=not_track_quantity` 的主要调料可以不填结构化数量，必须在步骤或备注里给可执行用量线索。
- steps 按实际做法清晰拆分（常规 3 到 12 步，复杂菜谱最多 24 步），不要强行合并关键工序；覆盖备菜、预处理或烹调、调味收尾、装盘检查。涉及肉蛋海鲜必须写熟透判断；慢炖、慢蒸、醒发步骤如实填写 estimated_minutes。
- 每步 text 包含具体动作、用量或比例线索、火力或温度、时间范围与完成状态判断。若本步包含 2 个以上连续动作，必须使用受限做菜轻 Markdown：按顺序用 `1. ` 编号换行（每条一个小动作），用 `**...**` 标出关键火候、成色或完成状态，用 `> ` 另起一行写正常现象或避坑提示，具体时间写成明确数字和单位（如 `1~2分钟`、`30秒`）便于一键计时；单动作短步骤写简洁句即可。禁止输出 `#` 标题、表格、代码块、HTML 标签或外链图片 `![](...)`，纯文字生成时不要填写 `step_images`。
- icon 只能是 pan、tomato、bowl、timer、tip、plate；difficulty 只能是 easy、medium、hard。
- summary 概括本步目的，tip 给火候/口味/失败规避建议，key_points 最多 6 条可执行短句。
- 为每步填写 step_ingredients，列出本步实际会用到或处理的食材（ingredient_name 与 ingredient_items 一致）；同一食材分多步使用时可填写本步局部 quantity、unit 或 note（如“先用一半”“喷锅底”），单次全量使用可只填 ingredient_name。
- scene_tags 必须是字符串数组，每个数组元素只能是一个独立标签，例如 ["家常菜","快手菜"]；禁止输出 ["家常菜、快手菜"] 这种合并标签。
工具参数 draft 固定使用 recipe_operation.v1：action="create"，并在 payload 内填写 title、servings、prep_minutes、difficulty、ingredient_items、steps、tips、scene_tags。
""".strip()

    user = "\n".join(
        [
            f"家庭名称：{context.family.name if context.family else '当前家庭'}",
            f"用户想做的菜名：{title or '未指定'}",
            f"用户说明：{request.prompt.strip() or '未填写'}",
            f"期望份量：{servings or '未指定'}",
            f"期望时长：{prep_minutes or '未指定'}",
            f"期望难度：{difficulty or '未指定'}",
            f"场景标签：{'、'.join(scene_tags) if scene_tags else '未指定'}",
            "系统食材：",
            *(_selected_ingredient_lines(context) or ["- 未选择"]),
            f"自由食材：{'、'.join(extra_ingredients) if extra_ingredients else '无'}",
            "请补齐缺失信息，优先生成适合家庭日常复做的菜谱；食材数量要按份量估算，步骤要具体到新手可以照做。",
        ]
    )
    return system, user


def build_recipe_image_render_payload(draft: dict[str, Any]) -> dict[str, Any]:
    ingredient_names = [
        item["ingredient_name"]
        for item in draft.get("ingredient_items", [])
        if isinstance(item, dict) and isinstance(item.get("ingredient_name"), str)
    ]
    scene_tags = _tag_list(draft.get("scene_tags"), maximum=8)
    return {
        "entity_type": MediaEntityType.RECIPE.value,
        "title": _string(draft.get("title"), "家庭菜谱"),
        "category": "AI 生成菜谱",
        "notes": "\n".join(
            [
                _string(draft.get("tips")),
                "根据 AI 生成菜谱自动生成封面图，画面必须呈现成菜状态。",
                "构图要饱满均衡，主菜清晰自然，画面中保留真实餐桌、浅色餐具或相关食材细节，不要生成大片空白。",
            ]
        ).strip(),
        "tags": scene_tags,
        "scene": " / ".join(scene_tags) or "家庭日常",
        "food_names": [_string(draft.get("title"), "家庭菜谱")],
        "ingredient_names": ingredient_names,
        "size": "1792*1008",
    }
