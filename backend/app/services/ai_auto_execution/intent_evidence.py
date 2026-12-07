from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import re
import unicodedata
from typing import Any

from fastapi.encoders import jsonable_encoder

from app.services.ai_auto_execution.policy_types import (
    CriticalEvidenceRequirement,
    IntentClarity,
    IntentEvidenceValidation,
    TrustedResolutionSource,
)
from app.services.clock import today_for_family


_CLARITY_VALUES = {
    "explicit_complete",
    "explicit_context_resolved",
    "explicit_incomplete",
    "inferred",
}
_READ_TOOL_NAMES = {
    "food.search",
    "food.read_by_id",
    "ingredient.search",
    "ingredient.read_by_id",
    "inventory.read",
    "meal_log.read_recent",
    "meal_plan.read_existing",
    "shopping.read",
}
_RESOLUTION_TOOL_NAMES = {
    "catalog.resolve",
}
_PURCHASABLE_DRAFT_TYPES: frozenset[str] = frozenset({"shopping_list"})
_MEAL_LOG_DRAFT_TYPES: frozenset[str] = frozenset({"meal_log"})
_IDENTITY_ONLY_TOOL_NAMES = {
    "inventory.read",
}
_ARTIFACT_READ_TOOL_NAME = "workspace.read_artifact"
_PLANNING_SNAPSHOT_TOOL_NAME = "kitchen.read_planning_snapshot"
_FAMILY_CONTEXT_TOOL_NAME = "family.read_context"
TRUSTED_EVIDENCE_TOOL_NAMES: frozenset[str] = frozenset(
    _READ_TOOL_NAMES
    | _RESOLUTION_TOOL_NAMES
    | _IDENTITY_ONLY_TOOL_NAMES
    | {_ARTIFACT_READ_TOOL_NAME, _PLANNING_SNAPSHOT_TOOL_NAME, _FAMILY_CONTEXT_TOOL_NAME}
)
_COLLECTIVE_PARTICIPANT_PATTERN = re.compile(r"全家(?:人)?|一家人|大家都|全员")
_SOLO_PARTICIPANT_PATTERN = re.compile(r"我自己|我一个人|一个人吃|独自|就我一个|只有我|仅我")
_PARTICIPANT_EXCLUSION_PATTERN = re.compile(
    r"除了|不含|不算|不包括|没吃|没有吃|没来|没有来|没参加|没一起|不在家|不在这|不在场|不在一起|没在家|出差|缺席|"
    r"不记|别记|不要记|不用记|不用算|别算|不要算|不参加|去掉|排除|除外"
)
_PARTICIPANT_POST_NEGATION_PATTERN = re.compile(
    r"^\s*(?:今天|昨天|前天|早上|中午|晚上|刚才|这顿|这餐|这次)?\s*"
    r"(?:不|别|没|不用|无需|不必|不在家|出差|缺席|没来|没吃)"
)
_PLAN_LINK_EXCLUSION_PATTERN = re.compile(
    r"(?:不是|不算|不按|别按|不要按|别消|不要消|不用消|别改|不要改|不用改|不要动|别动|不动|"
    r"保留|别勾|不要勾|别划|不要划|别完成|不要完成|别核销|不要核销|不影响|不关联|不要关联|别关联|额外吃|另外吃)"
    r".{0,8}(?:计划|菜单)|"
    r"(?:计划|菜单).{0,6}(?:保留|不动|别动|不要动|无关|不消|别消|别勾|别划|别完成|别核销)|"
    r"(?:不是|不算|非)(?:按)?计划|额外(?:加餐|吃)"
)
_SHOPPING_COMPLETE_STOCKING_GUARD_PATTERN = re.compile(
    r"库存|冰箱|冷冻|冷藏|入.{0,3}库|保质期|过期|临期|到期"
)
_NEGATIVE_FAVORITE_PATTERNS = (
    r"(?:取消|不要|别|不再|不)\s*收藏",
    r"移出收藏",
    r"从.{0,8}收藏.{0,8}移出",
)
_MEAL_LOG_ACTION_PHRASES = ("记录这餐", "记录一下", "记下这餐", "记一笔", "新增餐食记录", "添加餐食记录")
_MEAL_PLAN_ACTION_PHRASES = ("安排到计划", "加入计划", "加到计划", "添加到计划", "制定计划", "安排这餐")
_NEGATION_PREFIX_PATTERN = re.compile(
    r"(?:不要|别|无需|不用|取消|撤销|停止|放弃|不再|不想|不必|不应|不能|不可|不该|不给|不把)"
    r"(?:再|要)?(?:给|把)?[^，,。；;]{0,24}$|不\s*$"
)
_DELETE_TARGET_NEGATION_PREFIX_PATTERN = re.compile(
    r"(?:不要|别|无需|不用|撤销|停止|放弃|不再|不想|不必|不应|不能|不可|不该|不给|不把)"
    r"(?:再|要)?(?:给|把)?[^，,。；;]{0,24}$|不\s*$"
)
_CLAUSE_SPLIT_PATTERN = re.compile(r"(?:但是|不过|然后|但)|[，,。；;！!\r\n]")
_ITEM_BOUNDARY_DELIMITER_PATTERN = re.compile(
    r"(?:以及|还有|另外|顺便|同时|加上|或者|和|与|及|或|[、,，。；;！!\r\n])"
)
_ITEM_TRAILING_BOUNDARY = r"(?:\s*(?:加入|添加到|加到|放进|放到)(?:购物|待买)?清单)?\s*[。.!！?？)）]*$"
_ITEM_ENTITY_TO_QTY_CONNECTOR = (
    r"(?:\s*(?:再|多|各)?\s*(?:买|购买|要|来|添加|加入|补货|补|改成|调整为|改为|数量改为|数量调为)?)?\s*"
)
_UNIT_ALIASES = {
    "公斤": "kg",
    "千克": "kg",
    "kg": "kg",
    "克": "g",
    "g": "g",
    "毫升": "ml",
    "ml": "ml",
    "升": "l",
    "l": "l",
}
_NUMBER_TOKEN_SOURCE = r"[0-9]+(?:\.\d+)?|[零〇一二两三四五六七八九十半]+"
_UNIT_TOKEN_SOURCE = r"公斤|千克|毫升|kg|ml|盒|个|袋|瓶|包|斤|克|升|份|碗|罐|条|棵|颗|块|片|卷|提|抽|支|把|套|双|只|桶|张|根"
_UNIT_PATTERN = re.compile(rf"({_UNIT_TOKEN_SOURCE})", re.IGNORECASE)
_QUANTITY_UNIT_PAIR_PATTERN = re.compile(
    rf"(?P<number>{_NUMBER_TOKEN_SOURCE})\s*(?P<unit>{_UNIT_TOKEN_SOURCE})",
    re.IGNORECASE,
)
_QUANTITY_VERB_NUMBER_PATTERN = re.compile(
    rf"(?:数量|买|改成|调整为)\s*(?P<number>{_NUMBER_TOKEN_SOURCE})(?![\d-])"
)
_SERVINGS_PATTERN = re.compile(rf"(?P<number>{_NUMBER_TOKEN_SOURCE})\s*(?:人?份)")
_LEADING_QUANTITY_UNIT_PATTERN = re.compile(
    rf"^\s*(?:{_NUMBER_TOKEN_SOURCE})\s*(?:{_UNIT_TOKEN_SOURCE})\s*",
    re.IGNORECASE,
)
_RATING_TOKEN_PATTERN = re.compile(
    r"(?<![0-9.+\-＋－﹣−])(?P<number>[0-9]+(?:\.[0-9]+)?)"
    r"(?![0-9.+\-＋－﹣−])\s*分(?![0-9.+\-＋－﹣−])"
)
_RATING_ACTION_PATTERN = re.compile(r"(?:打|评分(?:为)?|评为|评(?=\s*[0-9]))")
_RATING_CANCELLATION_PATTERNS = (
    r"(?:取消|清除|删除|去掉).{0,12}(?:评分|打分)",
    r"(?:评分|打分).{0,8}(?:清空|取消|删除)",
)
_ACTION_REQUEST_PREFIX_PATTERN = re.compile(
    r"^(?:请帮(?:我|忙)|请(?:你|您)?|帮(?:我|忙)|麻烦(?:你|您)?|劳驾|给我)\s*"
)
_POLITE_WANT_PREFIX_PATTERN = re.compile(r"^(?:我|我们)想(?:要)?\s*")
_ACTION_QUESTION_PATTERN = re.compile(
    r"[?？]|请问|为什么|为何|凭什么|干嘛|怎么|怎样|如何|是否|有没有|"
    r"能否|可否|能不能|可不可以|要不要|是不是|什么|谁|哪(?:个|些|里|儿)?|"
    r"几(?:个|次|分)?|吗|呢|还是|好不好|行不行|多少"
)
_ACTION_CONDITION_OR_DEFER_PATTERN = re.compile(
    r"如果|要是|假如|假设|倘若|万一|一旦|只要|除非|若(?:是)?|的话|看情况|视情况|"
    r"等.{0,10}(?:再|后|回|到)"
)
_ACTION_META_OR_REPORTED_PATTERN = re.compile(
    r"复述|总结|翻译|解释|举例|比如|例如|测试|演示|"
    r"[「『“\"‘'][^」』”\"’']+[」』”\"’']|"
    r"(?:妈妈|爸爸|老婆|老公|孩子|朋友|同事|他|她|别人|微信|消息|网上|书上).{0,8}(?:说|问|写|发|提到|讲|看到)"
)
_ACTION_INTENT_DESCRIPTION_PATTERN = re.compile(
    r"打算|准备|可能|也许|或许|考虑|希望|"
    r"计划(?:以后|之后|将来|稍后|晚点)|(?:以后|之后|将来|稍后|晚点|回头|有空|下次|改天|过两天)再"
)
_ACTION_WANT_TOKEN_PATTERN = re.compile(r"(?:我|我们)想(?:要)?")
_ACTION_RETROSPECT_OR_HEDGE_WANT_PATTERN = re.compile(
    r"(?:不太|有点|有些|昨天|刚才|本来|原本|之前|曾经|一直|其实|偶尔|突然).{0,4}想|"
    r"想(?:问|了解|知道|查|看)|"
    r"(?:我|我们).{0,6}想.{0,24}(?:但是|不过|但|先看看|再说|算了|纠结|犹豫|先不)"
)
_ACTION_HEDGE_OR_RETROSPECT_PATTERN = re.compile(
    r"本来|原本|之前|曾经|一直|其实|但是|不过|但|先看看|再说|算了|纠结|犹豫|先不|不太|有点|有些"
)
_ACTION_GLOBAL_CANCEL_PATTERN = re.compile(
    r"算了|算啦|先别|别买了|不要买了|不买了|先不|还是别|还是不要|先算了|暂不|"
    r"不用买了|不用了|不需要了|别记了|不要记了|别安排了|不要安排了|别收藏了|不要收藏了|"
    r"别打了|不要打了|别评了|不要评了|不评了|别改了|不要改了|不改了|别调了|不要调了|别恢复了|不要恢复了|"
    r"别删了|不要删了|不删了|别划了|不要划了|不划了|别勾了|不要勾了|不勾了|"
    r"别跳了|不要跳了|不跳了|别挪了|不要挪了|不挪了|别换了|不要换了|"
    r"(?:^|[，,。；;！!\r\n])\s*(?:那|还是|先|就|都)?取消吧|撤回吧|作罢"
)
_ACTION_STATE_DESCRIPTION_PATTERN = re.compile(
    r"已经|早已|本来就|原本就|目前|当前|刚刚|刚才|早就|仍然|依然|"
    r"上次|平时|一般|每次|通常|经常|以前|过去|"
    r"现在(?:是|已经|还|仍|处于)|"
    r"还没|还未|没有|没\s*(?:把|将|给|打|评|收藏|买|购买|打分|评分|安排|记录|记|改|修改|调整|恢复)|忘了|忘记|差点忘"
)
_COMPLETED_ACTION_DESCRIPTION_PATTERN = re.compile(
    r"^(?:(?:收藏|取消收藏|买|购买|记录|记下|安排|制定|修改|调整|恢复|"
    r"取消完成|重新加入|划掉|勾掉|勾选|标记完成|设为完成|删除|删掉|移除|移出|去掉|跳过|略过|挪到|换到|换成|取消计划)|"
    r"给.{0,24}打|(?:取消|清除|删除|去掉).{0,12}(?:评分|打分)|"
    r"(?:评分|打分).{0,8}(?:清空|取消|删除))"
    r".{0,32}(?:了|过|着)(?:吧|啊|呀)?$"
)
# Non-^-anchored completed-aspect guard inside the matched action clause so
# entity-first statements like "西红柿炒蛋收藏了", "番茄炒蛋收藏好了",
# "番茄炒蛋打5分了", "给番茄炒蛋打了5分", "昨天在盒马买2盒牛奶花了30元",
# "明天晚餐安排番茄炒蛋了！" always fail closed.
_COMPLETED_ACTION_IN_CLAUSE_PATTERN = re.compile(
    r"(?:收藏|取消收藏|移出收藏)(?:好了|完了|起来\s*(?:了|过)|\s*(?:了|过|着))(?:吧|啊|呀)?|"
    r"(?:买了|买过|购买了|购买过|加入了|添加到了|加到了|花了|花费了|付了)|"
    r"昨天.{0,12}(?:买|购买)|"
    r"(?:加入|添加到|加到|放进|放到)(?:购物|待买)?清单\s*(?:了|过)|"
    r"(?:买|购买)[^，,。；;！!]{1,18}(?:了|过)(?:吧|啊|呀)?$|"
    r"(?:记录了|记下了|记过了|记下来了|记录下来了|(?:记一笔|记一下|记录一下|记下来|记录下来)\s*(?:了|过))|"
    r"(?:安排了|安排过|制定了|制定过)|"
    r"(?:安排|制定)[^，,。；;！!]{1,24}(?:了|过)(?:吧|啊|呀)?$|"
    r"(?:修改了|修改过|调整了|调整过|改成了|改为了|调成了|调为了|改到了|调到了|改回了|设为了|"
    r"重新启用了|重新恢复了|重新开启了|恢复了|恢复过|取消完成了|重新加入了|"
    r"划掉了|勾掉了|勾选了|标记完成了|标记为?已完成了|标为?已完成了|标成已完成了|标记为完成了|标为完成了|标成完成了|"
    r"标记为?已买了|标为?已买了|标成已买了|标记为?已买过|标为?已买过|标成已买过|设为完成了|设为已完成了|"
    r"删掉了|删除了|移除了|移出了|去掉了|跳过了|略过了|挪到了|换到了|换成了|取消了|"
    r"改到过|调到过|改回过|设为过|划掉过|勾掉过|勾选过|删掉过|删除过|移除过|移出过|去掉过|"
    r"跳过过|略过过|挪到过|换到过|换成过|取消过)|"
    r"(?:修改|调整|改成|改为|调成|调为|改到|调到|改回|设为|重新启用|重新恢复|重新开启|"
    r"恢复|划掉|勾掉|勾选|删除|删掉|移除|移出|去掉|跳过|略过|挪到|换到|换成|取消)[^，,。；;！!]{1,16}(?:了|过)(?:吧|啊|呀)?$|"
    r"(?:打|评为|评分(?:为)?|评)\s*[0-5](?:\.[0-9]+)?\s*分\s*(?:了|过)|"
    r"(?:打了|评了|评分了|评为了)\s*[0-5](?:\.[0-9]+)?\s*分|"
    r"(?:取消|清除|删除|去掉).{0,12}(?:评分|打分).{0,4}(?:了|过)|"
    r"(?:评分|打分).{0,8}(?:清空|取消|删除).{0,4}(?:了|过)"
)
_SENTENCE_CLAUSE_DELIMITER_PATTERN = re.compile(r"(?:但是|不过|然后|但)|[，,。；;！!\r\n]")
_INVENTORY_OR_SHOPPING_BACKGROUND_PATTERN = re.compile(
    r"还剩|剩余|库存|冰箱|买了|购买|购物清单|待买|过期|临期"
)
_WEEKDAY_MAP = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
}
_FORBIDDEN_WEEKDAY_PATTERN = re.compile(
    r"上周|前周|下下周|每周|周末|星期[一二三四五六日天末]|(?<![这本下])周[一二三四五六日天]"
)
_RELATIVE_WEEKDAY_PATTERN = re.compile(
    r"(?<![上下前每])(?P<prefix>这周|本周|下周)(?P<weekday>[一二三四五六日天])(?!末)"
)
_MONTH_DAY_RANGE_PATTERN = re.compile(
    r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]?\s*(?:[-~～至到、和/]|或者?)\s*\d"
)
_FORBIDDEN_MONTH_DAY_YEAR_PREFIX_PATTERN = re.compile(
    r"(?:去年|前年|明年|后年|(?<!\d)\d{2}\s*年)\s*\d{1,2}\s*月\s*\d{1,2}\s*[日号]"
)
_MONTH_DAY_PATTERN = re.compile(
    r"(?:(?P<year>\d{4})\s*年\s*)?(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*[日号]"
)
_PLAN_TIME_PREFIX_SOURCE = (
    r"(?:今天|今日|明天|大后天|后天|今晚|明晚|今早|明早|今午|明午|"
    r"(?:这周|本周|下周)[一二三四五六日天]|"
    r"(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]|\d{4}-\d{2}-\d{2})"
)
_PLAN_MEAL_PREFIX_SOURCE = r"(?:早餐|早饭|早上|午餐|午饭|中午|晚餐|晚饭|晚上|夜宵|加餐|下午茶)"
_PLAN_UPDATE_DIRECTION_SPLIT_PATTERN = re.compile(
    r"(?:修改为|修改成|修改到|调整为|调整成|调整到|改到|挪到|调到|换到|换成|改成|改为)"
)
_PLAN_UPDATE_DEST_AMBIGUITY_PATTERN = re.compile(
    r"或者|(?<![A-Za-z])或(?![A-Za-z])|不是|不要|而非|(?:^|[，,、\s])别"
)
_TARGET_LOCAL_KEEP_PATTERN = re.compile(
    r"留着|保留|别动|不要动|不动|还没买|还要买|没买|没有买|未买|正常吃|"
    r"不删|别删|不要删|不用删|不划|别划|不要划|不勾|别勾|不要勾|不跳|别跳|不要跳|别改|不要改|不改|别挪|不要挪|不挪"
)
_TARGET_ITEM_SPLIT_PATTERN = re.compile(r"(?:以及|还有|另外|或者|和|与|及|、)")
_ENTITY_BEFORE_BOUNDARY_PATTERN = re.compile(
    rf"(?:^|[\s,，。；;！!？?、:：()（）\[\]【】/\\\-~～]|"
    rf"(?:把|将|给|从|的|和|与|及|或|买|购买|删除|删掉|移除|移出|去掉|划掉|勾掉|勾选|"
    rf"标记|标为|标成|设为|跳过|略过|取消|恢复|修改|调整|改到|挪到|调到|换到|换成|改成|改为|改回|"
    rf"重新启用|重新恢复|重新开启|安排|记录|记下|里|中|天|日|号|早|午|晚|餐|饭|周[一二三四五六日天]|"
    rf"(?:{_NUMBER_TOKEN_SOURCE})\s*(?:{_UNIT_TOKEN_SOURCE})))$",
    re.IGNORECASE,
)
_ENTITY_AFTER_BOUNDARY_PATTERN = re.compile(
    r"^(?:$|[\s,，。；;！!？?、:：()（）\[\]【】/\\\-~～]|"
    r"(?:的|和|与|及|或|都|也|先|再|给|把|将|从|里|中|这|那|吧|啊|呀|呢|了|"
    r"计划|菜单|清单|待买|备注|原因|名称|标题|数量|状态|"
    r"直接|顺便|一并|全部|一起|重新|修改|调整|取消|恢复|标记|标为|标成|设为|"
    r"划掉|勾掉|勾选|删除|删掉|移除|移出|去掉|跳过|略过|"
    r"改到|挪到|调到|换到|换成|改成|改为|改回|买|购买|加入|添加|加到|放进|放到))"
)
_GENERIC_PLAN_SLOT_STRIP_PATTERN = re.compile(
    r"(?:请帮(?:我|忙)|请(?:你|您)?|帮(?:我|忙)|麻烦(?:你|您)?|劳驾|给我|"
    r"(?:我|我们)想(?:要)?|"
    r"\d{4}-\d{2}-\d{2}|(?:\d{4}\s*年\s*)?\d{1,2}\s*月\s*\d{1,2}\s*[日号]|"
    r"(?:这周|本周|下周)[一二三四五六日天]|大后天|后天|明天|今天|今日|昨天|"
    r"今早|明早|昨早|今午|明午|昨午|今晚|明晚|昨晚|"
    r"早餐|早饭|早上|午餐|午饭|中午|晚餐|晚饭|晚上|夜宵|加餐|下午茶|"
    r"菜单计划|餐食计划|计划项|计划|菜单|"
    r"重新启用|重新恢复|重新开启|修改为|修改成|修改到|调整为|调整成|调整到|"
    r"删掉|删除|移除|移出|去掉|取消|跳过|略过|改到|挪到|调到|换到|换成|改成|改为|改回|修改|调整|恢复|设为|待做|"
    r"把|将|的|这|那|条|个|份|全部|都|也|从|里|中|吧|啊|呀|[\s,，。；;！!？?、])"
)
_PURE_ANAPHORIC_TARGET_ACTION_STRIP_PATTERN = re.compile(
    r"(?:请帮(?:我|忙)|请(?:你|您)?|帮(?:我|忙)|麻烦(?:你|您)?|劳驾|给我|"
    r"(?:我|我们)想(?:要)?|"
    r"从(?:购物|待买|菜单|餐食)?(?:清单|计划)(?:里|中)?|"
    r"标记为?已完成|标为?已完成|标成已完成|标记为?已买|标为?已买|标成已买|设为完成|设为已完成|标记完成|"
    r"设为已?跳过|标记为?已?跳过|标为?已?跳过|"
    r"恢复(?:为|成)?(?:待做|计划中?)|恢复(?:菜单|餐食)?计划|改回(?:待做|计划中?)|设为(?:待做|计划中?)|"
    r"重新(?:启用|恢复|开启)(?:(?:菜单|餐食)?计划)?|"
    r"取消(?:餐食|菜单)?计划|"
    r"划掉|勾掉|勾选|删除|删掉|移除|移出|去掉|跳过|略过|取消|"
    r"把|将|给|它|它们|这(?:个|条|项|些)?|那(?:个|条|项|些)?|一下|都|也|先|直接|吧|啊|呀|[\s,，。；;！!？?、])"
)


def normalize_intent_text(value: Any) -> str:
    text = unicodedata.normalize("NFC", str(value or ""))
    return " ".join(text.split())


def validate_intent_evidence(
    *,
    evidence: dict[str, Any] | None,
    current_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    trusted_sources: dict[str, TrustedResolutionSource],
    draft_type: str | None = None,
) -> IntentEvidenceValidation:
    normalized_evidence = deepcopy(evidence) if isinstance(evidence, dict) else {}
    raw_clarity = str(normalized_evidence.get("intentClarity") or "")
    clarity: IntentClarity = raw_clarity if raw_clarity in _CLARITY_VALUES else "inferred"  # type: ignore[assignment]
    if not normalized_evidence:
        return IntentEvidenceValidation(
            clarity=clarity,
            normalized_evidence={},
            verified_fields=frozenset(),
            verified_values={},
            reason_codes=("intent_evidence_missing",),
        )

    reason_codes: list[str] = []
    message = normalize_intent_text(current_message)
    quotes = [item for item in normalized_evidence.get("sourceQuotes") or [] if isinstance(item, dict)]
    sources = [item for item in normalized_evidence.get("resolutionSources") or [] if isinstance(item, dict)]
    defaulted_fields = {
        str(item)
        for item in normalized_evidence.get("defaultedFields") or []
        if isinstance(item, str) and item
    }

    quote_containment: dict[int, bool] = {}
    for quote in quotes:
        quote_text = normalize_intent_text(quote.get("text"))
        matched = bool(quote_text) and quote_text in message
        quote_containment[id(quote)] = matched
        if not matched:
            _append_reason(reason_codes, "source_quote_mismatch")

    eligible_trusted_sources = {
        ref_id: trusted
        for ref_id, trusted in trusted_sources.items()
        if trusted.allowed_draft_types is None
        or (draft_type is not None and draft_type in trusted.allowed_draft_types)
    }
    source_trust: dict[int, TrustedResolutionSource | None] = {}
    for source in sources:
        trusted = _resolve_trusted_source(
            source=source,
            family_id=family_id,
            trusted_sources=trusted_sources,
            draft_type=draft_type,
        )
        source_trust[id(source)] = trusted
        if trusted is None:
            _append_reason(reason_codes, "resolution_source_untrusted")

    verified_values: dict[str, Any] = {}
    for requirement in requirements:
        if requirement.field in defaulted_fields:
            _append_reason(reason_codes, "critical_default_used")
            continue

        claimed_quotes = [quote for quote in quotes if requirement.field in _claimed_fields(quote)]
        claimed_sources = [source for source in sources if requirement.field in _claimed_fields(source)]
        if not claimed_quotes and not claimed_sources:
            _append_reason(reason_codes, "intent_evidence_missing")
            continue

        verified = False
        for quote in claimed_quotes:
            if not quote_containment.get(id(quote), False):
                continue
            canonical = _canonical_from_quote(
                matcher_key=requirement.matcher_key,
                field=requirement.field,
                expected_value=requirement.expected_value,
                quote=normalize_intent_text(quote.get("text")),
                current_message=message,
                raw_message=unicodedata.normalize("NFC", str(current_message or "")),
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=eligible_trusted_sources,
                draft_type=draft_type,
            )
            if canonical is _UNVERIFIABLE:
                _append_reason(reason_codes, "source_value_unverifiable")
                continue
            if not _canonical_values_equal(requirement.matcher_key, canonical, requirement.expected_value):
                _append_reason(reason_codes, "source_value_mismatch")
                continue
            verified = True

        for source in claimed_sources:
            trusted = source_trust.get(id(source))
            if trusted is None:
                continue
            canonical = _canonical_from_resolution_source(
                matcher_key=requirement.matcher_key,
                field=requirement.field,
                source=source,
                trusted=trusted,
            )
            if canonical is _UNVERIFIABLE:
                _append_reason(reason_codes, "source_value_unverifiable")
                continue
            if not _canonical_values_equal(requirement.matcher_key, canonical, requirement.expected_value):
                _append_reason(reason_codes, "source_value_mismatch")
                continue
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field.startswith("participantUserIds[")
            ):
                display_name = normalize_intent_text(
                    (trusted.entity_values.get(str(canonical)) or {}).get("text")
                )
                if not participant_mentioned_in_message(
                    raw_message=unicodedata.normalize("NFC", str(current_message or "")),
                    display_name=display_name,
                    family_id=family_id,
                    requirements=requirements,
                    draft_type=draft_type,
                ):
                    _append_reason(reason_codes, "source_value_unverifiable")
                    continue
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field == "planItemId"
                and _PLAN_LINK_EXCLUSION_PATTERN.search(message)
            ):
                _append_reason(reason_codes, "source_value_unverifiable")
                continue
            raw_nfc_message = unicodedata.normalize("NFC", str(current_message or ""))
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field.endswith(".targetId")
                and trusted.kind == "tool_result"
                and not _target_id_grounded_in_message(
                    field=requirement.field,
                    entity_id=str(canonical),
                    trusted=trusted,
                    raw_message=raw_nfc_message,
                    family_id=family_id,
                    requirements=requirements,
                    sources=sources,
                    source_trust=source_trust,
                    trusted_sources=eligible_trusted_sources,
                )
            ):
                _append_reason(reason_codes, "source_value_unverifiable")
                continue
            if (
                requirement.matcher_key == "entity_id"
                and requirement.field.endswith(".payload.foodId")
                and trusted.kind != "conversation_artifact"
                and _scope_action_key(requirement.field, requirements) == "meal_plan.update"
                and not _meal_plan_update_food_grounded_in_dest(
                    field=requirement.field,
                    entity_id=str(canonical),
                    trusted=trusted,
                    raw_message=raw_nfc_message,
                    family_id=family_id,
                    requirements=requirements,
                    sources=sources,
                    source_trust=source_trust,
                    trusted_sources=eligible_trusted_sources,
                )
            ):
                _append_reason(reason_codes, "source_value_unverifiable")
                continue
            verified = True

        if verified:
            verified_values[requirement.field] = requirement.expected_value

    if normalized_evidence.get("ambiguityCodes"):
        _append_reason(reason_codes, "ambiguity_present")

    return IntentEvidenceValidation(
        clarity=clarity,
        normalized_evidence=normalized_evidence,
        verified_fields=frozenset(verified_values),
        verified_values=verified_values,
        reason_codes=tuple(reason_codes),
    )


def intent_evidence_validation_record(validation: IntentEvidenceValidation) -> dict[str, Any]:
    return jsonable_encoder(
        {
            "clarity": validation.clarity,
            "normalized_evidence": deepcopy(validation.normalized_evidence),
            "verified_fields": sorted(validation.verified_fields),
            "verified_values": deepcopy(validation.verified_values),
            "reason_codes": list(validation.reason_codes),
        },
        custom_encoder={Decimal: str},
    )


def trusted_sources_from_current_ui_subject(
    *,
    subject: dict[str, Any],
    family_id: str,
) -> dict[str, TrustedResolutionSource]:
    entity_ids: list[str] = []
    for key in ("food_id", "recipe_id"):
        value = str(subject.get(key) or "").strip()
        if value:
            entity_ids.append(value)
    ingredient_ids = subject.get("ingredient_ids")
    if isinstance(ingredient_ids, list):
        entity_ids.extend(str(item).strip() for item in ingredient_ids if str(item).strip())
    entity_ids = list(dict.fromkeys(entity_ids))
    if not entity_ids:
        return {}
    reference_id = "current-ui-context"
    return {
        reference_id: TrustedResolutionSource(
            kind="current_ui_context",
            reference_id=reference_id,
            family_id=family_id,
            entity_versions={entity_id: None for entity_id in entity_ids},
            entity_values={entity_id: {"entity_id": entity_id} for entity_id in entity_ids},
        )
    }


def trusted_sources_from_human_input_result(
    *,
    artifact: dict[str, Any],
    family_id: str,
) -> dict[str, TrustedResolutionSource]:
    """Trust only entities explicitly selected from the original options."""

    if artifact.get("type") != "human.input_result" or artifact.get("status") != "completed":
        return {}
    payload = artifact.get("payload") if isinstance(artifact.get("payload"), dict) else {}
    request = payload.get("request") if isinstance(payload.get("request"), dict) else {}
    options = request.get("options") if isinstance(request.get("options"), list) else []
    option_ids = {
        str(option.get("id") or "").strip()
        for option in options
        if isinstance(option, dict) and str(option.get("id") or "").strip()
    }
    selected = payload.get("selectedOptionIds") if isinstance(payload.get("selectedOptionIds"), list) else []
    selected_ids = list(dict.fromkeys(
        str(option_id).strip()
        for option_id in selected
        if str(option_id).strip() and str(option_id).strip() in option_ids
    ))
    reference_id = str(artifact.get("id") or "").strip()
    if not reference_id or not selected_ids:
        return {}
    return {
        reference_id: TrustedResolutionSource(
            kind="conversation_artifact",
            reference_id=reference_id,
            family_id=family_id,
            entity_versions={entity_id: None for entity_id in selected_ids},
            entity_values={
                entity_id: {"entity_id": entity_id, "targetId": entity_id}
                for entity_id in selected_ids
            },
        )
    }


def trusted_sources_from_tool_output(
    *,
    tool_name: str,
    tool_call_id: str | None,
    output: dict[str, Any],
    family_id: str,
) -> dict[str, TrustedResolutionSource]:
    if tool_name == _ARTIFACT_READ_TOOL_NAME:
        artifact = output.get("artifact") if isinstance(output.get("artifact"), dict) else None
        if artifact is None:
            return {}
        reference_ids = [str(artifact.get("id") or "").strip()]
        if tool_call_id:
            reference_ids.append(str(tool_call_id))
        reference_ids = list(dict.fromkeys(item for item in reference_ids if item))
        versions, values = _artifact_facts(artifact)
        if not reference_ids or not versions:
            return {}
        return {
            reference_id: TrustedResolutionSource(
                kind="conversation_artifact",
                reference_id=reference_id,
                family_id=family_id,
                entity_versions=deepcopy(versions),
                entity_values=deepcopy(values),
            )
            for reference_id in reference_ids
        }

    if not tool_call_id:
        return {}
    if tool_name == _PLANNING_SNAPSHOT_TOOL_NAME:
        # Strictly scope snapshot provenance to pending shopping items only so
        # narrow-window food/meal/plan slices cannot bypass catalog.resolve
        # disambiguation or leak historical meal dates into auto-execution.
        pending_shopping = (
            output.get("pendingShopping")
            if isinstance(output.get("pendingShopping"), dict)
            else {}
        )
        raw_items = pending_shopping.get("items")
        pending_count = pending_shopping.get("pendingCount")
        if (
            not isinstance(raw_items, list)
            or not isinstance(pending_count, int)
            or isinstance(pending_count, bool)
            or pending_count > len(raw_items)
        ):
            # Fail closed when pendingShopping is missing count metadata or
            # truncated by itemLimit so same-title duplicates outside the slice
            # cannot be mistaken for an unambiguous match.
            return {}
        versions: dict[str, int | str | None] = {}
        values: dict[str, dict[str, Any]] = {}
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            entity_id = str(item.get("id") or "").strip()
            if not entity_id:
                continue
            if "rowVersion" in item:
                version = item.get("rowVersion")
            elif "row_version" in item:
                version = item.get("row_version")
            else:
                version = None
            versions[entity_id] = version
            title = normalize_intent_text(item.get("title"))
            values[entity_id] = {
                "entity_id": entity_id,
                **({"text": title} if title else {}),
            }
        return _trusted_tool_source(
            reference_id=str(tool_call_id),
            family_id=family_id,
            versions=versions,
            values=values,
            allowed_draft_types=_PURCHASABLE_DRAFT_TYPES,
        )
    if tool_name == _FAMILY_CONTEXT_TOOL_NAME:
        raw_members = output.get("members")
        if not isinstance(raw_members, list):
            return {}
        versions: dict[str, int | str | None] = {}
        values: dict[str, dict[str, Any]] = {}
        for member in raw_members:
            if not isinstance(member, dict):
                continue
            member_user_id = str(member.get("userId") or "").strip()
            if not member_user_id:
                continue
            display_name = normalize_intent_text(member.get("displayName"))
            versions[member_user_id] = None
            values[member_user_id] = {
                "entity_id": member_user_id,
                **({"text": display_name} if display_name else {}),
            }
        return _trusted_tool_source(
            reference_id=str(tool_call_id),
            family_id=family_id,
            versions=versions,
            values=values,
            allowed_draft_types=_MEAL_LOG_DRAFT_TYPES,
        )
    if tool_name in _RESOLUTION_TOOL_NAMES:
        # Fail closed: narrowed `foodTypes` filters are model-chosen and cannot
        # disambiguate ambiguous same-name foods on behalf of the user.
        if output.get("filteredByFoodTypes") is True:
            return {}
        allowed_draft_types: frozenset[str] | None = None
        is_purchasable_resolve = False
        if tool_name == "catalog.resolve":
            resolve_kind = output.get("kind")
            if resolve_kind == "purchasable":
                # Fail closed: `purchasable` implicitly subsets Foods to
                # PURCHASABLE_FOOD_TYPES and must not disambiguate non-shopping
                # food drafts (e.g. food_profile, meal_log, meal_plan).
                allowed_draft_types = _PURCHASABLE_DRAFT_TYPES
                is_purchasable_resolve = True
            elif resolve_kind not in {"ingredient", "food"}:
                return {}
        versions: dict[str, int | str | None] = {}
        values: dict[str, dict[str, Any]] = {}
        missing_names: set[str] = set()
        for result in output.get("results") or []:
            if not isinstance(result, dict):
                continue
            status = result.get("status")
            if is_purchasable_resolve and status == "missing":
                raw_candidates = result.get("candidates")
                if not raw_candidates:
                    missing_name = normalize_intent_text(result.get("name"))
                    if missing_name:
                        missing_names.add(missing_name)
                continue
            # Fail closed: only unambiguous single exact matches may become
            # trusted auto-execution identities; semantic/ambiguous candidates
            # must require explicit user confirmation.
            if status != "exact":
                continue
            candidates = [
                candidate
                for candidate in (result.get("candidates") or [])
                if isinstance(candidate, dict)
            ]
            if len(candidates) != 1:
                continue
            candidate = candidates[0]
            if candidate.get("matchType") != "exact":
                continue
            entity_id = str(candidate.get("id") or "").strip()
            if entity_id:
                if "rowVersion" in candidate:
                    version = candidate.get("rowVersion")
                elif "row_version" in candidate:
                    version = candidate.get("row_version")
                else:
                    version = None
                versions[entity_id] = version
                candidate_name = normalize_intent_text(candidate.get("name"))
                values[entity_id] = {
                    "entity_id": entity_id,
                    **({"text": candidate_name} if candidate_name else {}),
                }
        return _trusted_tool_source(
            reference_id=str(tool_call_id),
            family_id=family_id,
            versions=versions,
            values=values,
            allowed_draft_types=allowed_draft_types,
            missing_names=frozenset(missing_names),
        )
    if tool_name not in _READ_TOOL_NAMES:
        return {}
    items: list[dict[str, Any]] = []
    if isinstance(output.get("item"), dict):
        items.append(output["item"])
    if isinstance(output.get("items"), list):
        items.extend(item for item in output["items"] if isinstance(item, dict))
    versions: dict[str, int | str | None] = {}
    values: dict[str, dict[str, Any]] = {}
    for item in items:
        _collect_tool_item_facts(
            item,
            versions=versions,
            values=values,
            identity_only=tool_name in _IDENTITY_ONLY_TOOL_NAMES,
        )
    return _trusted_tool_source(
        reference_id=str(tool_call_id),
        family_id=family_id,
        versions=versions,
        values=values,
    )


def _resolve_trusted_source(
    *,
    source: dict[str, Any],
    family_id: str,
    trusted_sources: dict[str, TrustedResolutionSource],
    draft_type: str | None = None,
) -> TrustedResolutionSource | None:
    reference_id = str(source.get("referenceId") or "")
    entity_id = str(source.get("entityId") or "")
    trusted = trusted_sources.get(reference_id)
    if trusted is None:
        return None
    if trusted.reference_id != reference_id or trusted.family_id != family_id:
        return None
    if trusted.allowed_draft_types is not None and (
        draft_type is None or draft_type not in trusted.allowed_draft_types
    ):
        return None
    if trusted.kind != source.get("kind") or entity_id not in trusted.entity_versions:
        return None
    trusted_version = trusted.entity_versions.get(entity_id)
    declared_version = source.get("rowVersion")
    if trusted_version is not None:
        # rowVersion is server provenance, not a model-authored fact.  Accept
        # an omitted/null declaration and persist the trusted value back into
        # the normalized evidence.  A non-null declaration remains checked so
        # the model cannot forge a version boundary.
        if declared_version is None:
            source["rowVersion"] = trusted_version
        elif not _versions_equal(declared_version, trusted_version):
            return None
    elif declared_version is not None:
        # A source that has no server version (for example a candidate
        # resolver or current UI identity) cannot be upgraded by the model.
        return None
    return trusted


def _versions_equal(left: Any, right: Any) -> bool:
    """Compare provenance versions without rejecting JSON number/string forms."""
    if type(left) is int and type(right) is int:
        return left == right
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if isinstance(left, str) and type(right) is int and left.strip().isdigit():
        return int(left.strip()) == right
    if type(left) is int and isinstance(right, str) and right.strip().isdigit():
        return left == int(right.strip())
    return left == right


def _canonical_from_resolution_source(
    *,
    matcher_key: str,
    field: str,
    source: dict[str, Any],
    trusted: TrustedResolutionSource,
) -> Any:
    entity_id = str(source.get("entityId") or "")
    facts = trusted.entity_values.get(entity_id) or {}
    if matcher_key == "entity_id":
        if trusted.kind == "conversation_artifact":
            return facts.get(field, _UNVERIFIABLE)
        return entity_id
    if matcher_key in {"explicit_action", "missing_purchasable", "plan_status"}:
        return _UNVERIFIABLE
    if field in facts:
        return facts[field]
    if trusted.kind == "tool_result" and field.startswith("payload.") and field.count(".") == 1:
        return facts.get(_field_leaf(field), facts.get(matcher_key, _UNVERIFIABLE))
    if trusted.kind != "tool_result" or "." in field or "[" in field:
        return _UNVERIFIABLE
    if matcher_key in facts:
        return facts[matcher_key]
    field_name = _field_leaf(field)
    return facts.get(field_name, _UNVERIFIABLE)


def _canonical_from_quote(
    *,
    matcher_key: str,
    field: str,
    expected_value: Any,
    quote: str,
    current_message: str,
    raw_message: str | None = None,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
    draft_type: str | None = None,
) -> Any:
    clause_source = raw_message if raw_message is not None else current_message
    if matcher_key == "explicit_action":
        return _explicit_action_value(
            quote,
            str(expected_value),
            request_context=clause_source,
        )
    if matcher_key == "entity_id":
        return _UNVERIFIABLE
    if matcher_key == "missing_purchasable":
        if not _quote_allowed_in_action_clause(
            quote=quote,
            current_message=clause_source,
            requirements=requirements,
        ):
            return _UNVERIFIABLE
        expected_name = normalize_intent_text(expected_value)
        if not expected_name or expected_name not in quote:
            return _UNVERIFIABLE
        all_trusted = [
            trusted
            for trusted in (trusted_sources or {}).values()
            if trusted is not None and trusted.family_id == family_id
        ]
        if not any(expected_name in trusted.missing_names for trusted in all_trusted):
            return _UNVERIFIABLE
        if any(
            normalize_intent_text(facts.get("text")) == expected_name
            for trusted in all_trusted
            for facts in trusted.entity_values.values()
        ):
            return _UNVERIFIABLE
        cleaned_quote = _strip_trailing_sentence_punct(quote)
        if _ITEM_BOUNDARY_DELIMITER_PATTERN.search(cleaned_quote.replace(expected_name, " ")):
            return _UNVERIFIABLE
        name_index = quote.find(expected_name)
        if name_index >= 0 and _NEGATION_PREFIX_PATTERN.search(quote[:name_index]):
            return _UNVERIFIABLE
        return expected_name
    if matcher_key == "boolean_direction":
        if _ACTION_GLOBAL_CANCEL_PATTERN.search(current_message):
            return _UNVERIFIABLE
        polarity = _command_polarity(
            current_message or quote,
            positive_patterns=(
                r"收藏",
                r"设为完成",
                r"设为已完成",
                r"标记完成",
                r"标记为?已完成",
                r"标为?已完成",
                r"标成已完成",
                r"标记为?已买",
                r"标为?已买",
                r"标成已买",
                r"划掉",
                r"勾掉",
                r"勾选",
                r"开启",
            ),
            negative_patterns=(
                *_NEGATIVE_FAVORITE_PATTERNS,
                r"取消完成",
                r"恢复未完成",
                r"恢复待买",
                r"重新加入",
                r"设为未完成",
                r"关闭",
            ),
        )
        if polarity == "negative":
            return False
        if polarity == "positive":
            return True
        return _UNVERIFIABLE
    if matcher_key == "plan_status":
        if _ACTION_GLOBAL_CANCEL_PATTERN.search(current_message):
            return _UNVERIFIABLE
        polarity = _command_polarity(
            current_message or quote,
            positive_patterns=(
                r"恢复(?:为|成)?(?:待做|计划中?)",
                r"恢复[^，,。；;:：！!\r\n]{0,20}(?:餐食|菜单)?计划",
                r"改回(?:待做|计划中?)",
                r"设为(?:待做|计划中?)",
                r"重新(?:启用|恢复|开启)(?:(?:菜单|餐食)?计划)?",
            ),
            negative_patterns=(
                r"跳过",
                r"略过",
                r"设为已?跳过",
                r"标记为?已?跳过",
                r"标为?已?跳过",
            ),
        )
        if polarity == "positive":
            return "planned"
        if polarity == "negative":
            return "skipped"
        return _UNVERIFIABLE
    if matcher_key == "rating":
        if expected_value is None:
            return (
                None
                if _is_explicit_rating_cancellation(quote, request_context=clause_source)
                else _UNVERIFIABLE
            )
        if not _quote_allowed_in_action_clause(
            quote=quote,
            current_message=clause_source,
            requirements=requirements,
        ):
            return _UNVERIFIABLE
        parsed_rating = _parse_rating_token(quote)
        return parsed_rating[0] if parsed_rating is not None else _UNVERIFIABLE
    if matcher_key == "quantity":
        if _concrete_item_scope(field) is not None:
            if not _quote_allowed_in_action_clause(
                quote=quote,
                current_message=clause_source,
                requirements=requirements,
            ):
                return _UNVERIFIABLE
            return _canonical_from_bound_item_tuple(
                field=field,
                matcher_key=matcher_key,
                quote=quote,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
        number = _quantity_value(quote)
        return number if number is not None else _UNVERIFIABLE
    if matcher_key == "unit":
        if _concrete_item_scope(field) is not None:
            if not _quote_allowed_in_action_clause(
                quote=quote,
                current_message=clause_source,
                requirements=requirements,
            ):
                return _UNVERIFIABLE
            return _canonical_from_bound_item_tuple(
                field=field,
                matcher_key=matcher_key,
                quote=quote,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
        matches = {_normalize_unit(value) for value in _UNIT_PATTERN.findall(quote)}
        return next(iter(matches)) if len(matches) == 1 else _UNVERIFIABLE
    if matcher_key == "date":
        if _scope_action_key(field, requirements) == "meal_plan.update":
            split = _resolve_meal_plan_update_split(
                field=field,
                raw_message=clause_source,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources or {},
            )
            if split is None:
                return _UNVERIFIABLE
            _, _, dest_side = split
            if not _quote_in_clause(quote, dest_side):
                return _UNVERIFIABLE
            quote_date = _date_value(quote, family_id=family_id)
            if quote_date is _UNVERIFIABLE:
                return _UNVERIFIABLE
            dest_date = _date_value(dest_side, family_id=family_id)
            if (
                dest_date is _UNVERIFIABLE
                or dest_date != quote_date
                or not _date_quote_has_unwrapped_occurrence(quote, dest_side)
            ):
                return _UNVERIFIABLE
            return quote_date
        allowed_clauses = _allowed_clauses_for_meal_context(
            matcher_key="date",
            quote=quote,
            current_message=clause_source,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
        )
        if not allowed_clauses:
            return _UNVERIFIABLE
        quote_date = _date_value(quote, family_id=family_id)
        if quote_date is _UNVERIFIABLE:
            return _UNVERIFIABLE
        for clause in allowed_clauses:
            clause_candidates = _date_candidates(clause, family_id=family_id)
            if (
                clause_candidates is None
                or quote_date not in clause_candidates
                or not _date_quote_has_unwrapped_occurrence(quote, clause)
            ):
                return _UNVERIFIABLE
        return quote_date
    if matcher_key == "meal_type":
        if _scope_action_key(field, requirements) == "meal_plan.update":
            split = _resolve_meal_plan_update_split(
                field=field,
                raw_message=clause_source,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources or {},
            )
            if split is None:
                return _UNVERIFIABLE
            _, _, dest_side = split
            if not _quote_in_clause(quote, dest_side):
                return _UNVERIFIABLE
            quote_meal = _meal_type_value(quote)
            dest_meal = _meal_type_value(dest_side)
            if quote_meal is _UNVERIFIABLE or dest_meal is _UNVERIFIABLE or quote_meal != dest_meal:
                return _UNVERIFIABLE
            return quote_meal
        if not _allowed_clauses_for_meal_context(
            matcher_key="meal_type",
            quote=quote,
            current_message=clause_source,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
        ):
            return _UNVERIFIABLE
        return _meal_type_value(quote)
    if matcher_key == "servings":
        if not _allowed_clauses_for_meal_context(
            matcher_key="servings",
            quote=quote,
            current_message=clause_source,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
        ):
            return _UNVERIFIABLE
        matches = {
            parsed
            for match in _SERVINGS_PATTERN.finditer(quote)
            if (parsed := _number_value(match.group("number"))) is not None
        }
        return next(iter(matches)) if len(matches) == 1 else _UNVERIFIABLE
    if matcher_key == "text":
        if not _quote_allowed_in_action_clause(
            quote=quote,
            current_message=clause_source,
            requirements=requirements,
        ):
            return _UNVERIFIABLE
        plan_update_dest: str | None = None
        if _scope_action_key(field, requirements) == "meal_plan.update":
            split = _resolve_meal_plan_update_split(
                field=field,
                raw_message=clause_source,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources or {},
            )
            if split is None:
                return _UNVERIFIABLE
            update_clause, _, plan_update_dest = split
            if not _quote_in_clause(quote, update_clause):
                return _UNVERIFIABLE
        scope = _concrete_item_scope(field)
        if scope is not None and any(
            req.matcher_key in {"entity_id", "missing_purchasable"} and _concrete_item_scope(req.field) == scope
            for req in requirements
        ):
            result_text = _canonical_from_bound_item_text(
                field=field,
                quote=quote,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
        else:
            result_text = _text_value(quote)
        if plan_update_dest is not None:
            if result_text is _UNVERIFIABLE or normalize_intent_text(result_text) not in plan_update_dest:
                return _UNVERIFIABLE
        return result_text
    return _UNVERIFIABLE


def _resolve_bound_item_names(
    *,
    field: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
) -> tuple[str, set[str]] | None:
    scope = _concrete_item_scope(field)
    if scope is None:
        return None
    all_trusted_sources: list[TrustedResolutionSource] = [
        trusted
        for trusted in (trusted_sources or {}).values()
        if trusted is not None and trusted.family_id == family_id
    ]
    seen_trusted_ids = {id(trusted) for trusted in all_trusted_sources}
    for trusted in source_trust.values():
        if trusted is not None and trusted.family_id == family_id and id(trusted) not in seen_trusted_ids:
            all_trusted_sources.append(trusted)
            seen_trusted_ids.add(id(trusted))

    identity_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "entity_id" and _concrete_item_scope(requirement.field) == scope
    ]
    missing_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "missing_purchasable" and _concrete_item_scope(requirement.field) == scope
    ]
    if identity_requirements and missing_requirements:
        return None

    if missing_requirements:
        if len(missing_requirements) != 1:
            return None
        canonical_name = normalize_intent_text(missing_requirements[0].expected_value)
        if not canonical_name:
            return None
        if not any(canonical_name in trusted.missing_names for trusted in all_trusted_sources):
            return None
        if any(
            normalize_intent_text(facts.get("text")) == canonical_name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
        ):
            return None
        other_trusted_names = {
            name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
            if (name := normalize_intent_text(facts.get("text"))) and name != canonical_name
        } | {
            other_missing
            for trusted in all_trusted_sources
            for other_missing in trusted.missing_names
            if other_missing != canonical_name
        }
        return canonical_name, other_trusted_names

    entity_ids = {str(requirement.expected_value) for requirement in identity_requirements}
    if len(identity_requirements) != 1 or len(entity_ids) != 1:
        return None
    identity_field = identity_requirements[0].field
    entity_id = next(iter(entity_ids))
    canonical_names: set[str] = set()
    for source in sources:
        if identity_field not in _claimed_fields(source) or str(source.get("entityId") or "") != entity_id:
            continue
        trusted = source_trust.get(id(source))
        if trusted is None:
            continue
        name = normalize_intent_text((trusted.entity_values.get(entity_id) or {}).get("text"))
        if name:
            canonical_names.add(name)
    if len(canonical_names) != 1:
        return None
    canonical_name = next(iter(canonical_names))
    matching_entity_ids = {
        candidate_id
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if normalize_intent_text(facts.get("text")) == canonical_name
    }
    if matching_entity_ids != {entity_id}:
        return None
    other_trusted_names = {
        name
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if candidate_id != entity_id
        and (name := normalize_intent_text(facts.get("text")))
        and name != canonical_name
    } | {
        other_missing
        for trusted in all_trusted_sources
        for other_missing in trusted.missing_names
        if other_missing != canonical_name
    }
    return canonical_name, other_trusted_names


def _canonical_from_bound_item_text(
    *,
    field: str,
    quote: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
) -> Any:
    resolved = _resolve_bound_item_names(
        field=field,
        family_id=family_id,
        requirements=requirements,
        sources=sources,
        source_trust=source_trust,
        trusted_sources=trusted_sources,
    )
    if resolved is None:
        return _UNVERIFIABLE
    canonical_name, other_trusted_names = resolved
    if not canonical_name or canonical_name not in quote:
        return _UNVERIFIABLE
    for other_name in other_trusted_names:
        if other_name and other_name not in canonical_name and other_name in quote:
            return _UNVERIFIABLE
    cleaned_quote = _strip_trailing_sentence_punct(quote)
    if _ITEM_BOUNDARY_DELIMITER_PATTERN.search(cleaned_quote.replace(canonical_name, " ")):
        return _UNVERIFIABLE
    name_index = cleaned_quote.find(canonical_name)
    if name_index >= 0 and _NEGATION_PREFIX_PATTERN.search(cleaned_quote[:name_index]):
        return _UNVERIFIABLE
    escaped_name = re.escape(canonical_name)
    bound_field_match = re.fullmatch(
        rf"(?:请帮(?:我|忙)|请(?:你|您)?|帮(?:我|忙)|麻烦(?:你|您)?|劳驾|给我)?\s*"
        rf"(?:把|将|给)?\s*{escaped_name}\s*(?:的)?\s*(?:名称|标题|备注|原因)\s*"
        rf"(?:修改为|改成|改为|调整为|设为|是|为)\s*(.+)",
        cleaned_quote,
    )
    if bound_field_match is None:
        return _UNVERIFIABLE
    raw_value = bound_field_match.group(1).strip()
    if not raw_value or _NEGATION_PREFIX_PATTERN.search(cleaned_quote[: bound_field_match.start(1)]):
        return _UNVERIFIABLE
    return _text_value(raw_value)


def _canonical_from_bound_item_tuple(
    *,
    field: str,
    matcher_key: str,
    quote: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource] | None = None,
) -> Any:
    scope = _concrete_item_scope(field)
    if scope is None:
        return _UNVERIFIABLE
    all_trusted_sources: list[TrustedResolutionSource] = [
        trusted
        for trusted in (trusted_sources or {}).values()
        if trusted is not None and trusted.family_id == family_id
    ]
    seen_trusted_ids = {id(trusted) for trusted in all_trusted_sources}
    for trusted in source_trust.values():
        if trusted is not None and trusted.family_id == family_id and id(trusted) not in seen_trusted_ids:
            all_trusted_sources.append(trusted)
            seen_trusted_ids.add(id(trusted))

    identity_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "entity_id" and _concrete_item_scope(requirement.field) == scope
    ]
    missing_requirements = [
        requirement
        for requirement in requirements
        if requirement.matcher_key == "missing_purchasable" and _concrete_item_scope(requirement.field) == scope
    ]

    if identity_requirements and missing_requirements:
        return _UNVERIFIABLE

    if missing_requirements:
        if len(missing_requirements) != 1:
            return _UNVERIFIABLE
        canonical_name = normalize_intent_text(missing_requirements[0].expected_value)
        if not canonical_name:
            return _UNVERIFIABLE
        if not any(canonical_name in trusted.missing_names for trusted in all_trusted_sources):
            return _UNVERIFIABLE
        if any(
            normalize_intent_text(facts.get("text")) == canonical_name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
        ):
            return _UNVERIFIABLE
        other_trusted_names = {
            name
            for trusted in all_trusted_sources
            for facts in trusted.entity_values.values()
            if (name := normalize_intent_text(facts.get("text"))) and name != canonical_name
        } | {
            other_missing
            for trusted in all_trusted_sources
            for other_missing in trusted.missing_names
            if other_missing != canonical_name
        }
        bound = _bound_item_quantity_unit(
            quote,
            canonical_name=canonical_name,
            other_trusted_names=other_trusted_names,
        )
        if bound is None:
            return _UNVERIFIABLE
        quantity, unit = bound
        return quantity if matcher_key == "quantity" else unit

    entity_ids = {str(requirement.expected_value) for requirement in identity_requirements}
    if len(identity_requirements) != 1 or len(entity_ids) != 1:
        return _UNVERIFIABLE

    identity_field = identity_requirements[0].field
    entity_id = next(iter(entity_ids))
    canonical_names: set[str] = set()
    for source in sources:
        if identity_field not in _claimed_fields(source) or str(source.get("entityId") or "") != entity_id:
            continue
        trusted = source_trust.get(id(source))
        if trusted is None:
            continue
        name = normalize_intent_text((trusted.entity_values.get(entity_id) or {}).get("text"))
        if name:
            canonical_names.add(name)
    if len(canonical_names) != 1:
        return _UNVERIFIABLE

    canonical_name = next(iter(canonical_names))
    matching_entity_ids = {
        candidate_id
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if normalize_intent_text(facts.get("text")) == canonical_name
    }
    if matching_entity_ids != {entity_id}:
        return _UNVERIFIABLE

    other_trusted_names = {
        name
        for trusted in all_trusted_sources
        for candidate_id, facts in trusted.entity_values.items()
        if candidate_id != entity_id
        and (name := normalize_intent_text(facts.get("text")))
        and name != canonical_name
    } | {
        other_missing
        for trusted in all_trusted_sources
        for other_missing in trusted.missing_names
        if other_missing != canonical_name
    }
    bound = _bound_item_quantity_unit(
        quote,
        canonical_name=canonical_name,
        other_trusted_names=other_trusted_names,
    )
    if bound is None:
        return _UNVERIFIABLE
    quantity, unit = bound
    return quantity if matcher_key == "quantity" else unit


def _concrete_item_scope(field: str) -> str | None:
    match = re.search(r"^(.*?\[\d+\])(?:\.|$)", field)
    return match.group(1) if match is not None else None


def _bound_item_quantity_unit(
    quote: str,
    *,
    canonical_name: str,
    other_trusted_names: set[str],
) -> tuple[Decimal, str] | None:
    """Bind a single (quantity, unit) pair to one resolved entity within one item phrase.

    Allows natural Chinese prefix modifiers and word order (e.g. "1 盒有机牛奶",
    "牛奶买 1 盒", "1 斤澳洲和牛") while failing closed on:
    - absent target name or compound-noun suffix mismatch (e.g. "牛肉干" != "牛肉");
    - multi-item conjunction/clause delimiters outside the target name (e.g. "买牛奶和 1 盒草莓");
    - competing trusted entities anywhere in the run's same-family trusted sources;
    - multiple quantity/unit pairs or negation prefixes.
    """
    if not canonical_name or canonical_name not in quote:
        return None
    for other_name in other_trusted_names:
        if other_name and other_name not in canonical_name and other_name in quote:
            return None
    cleaned_quote = _strip_trailing_sentence_punct(quote)
    if _ITEM_BOUNDARY_DELIMITER_PATTERN.search(cleaned_quote.replace(canonical_name, " ")):
        return None
    pairs = _extract_quantity_unit_pairs(quote)
    if len(pairs) != 1:
        return None
    quantity, unit, span = pairs[0]
    escaped_name = re.escape(canonical_name)
    qty_before_entity = re.compile(
        rf"(?:^|[\s:：]|买|购买|添加|加入|把|将)\s*"
        rf"(?P<number>{_NUMBER_TOKEN_SOURCE})\s*(?P<unit>{_UNIT_TOKEN_SOURCE})\s*"
        rf"[^\s和与及或、,，。；;：:]{{0,8}}?"
        rf"{escaped_name}{_ITEM_TRAILING_BOUNDARY}",
        re.IGNORECASE,
    )
    entity_before_qty = re.compile(
        rf"(?:^|[\s:：]|买|购买|添加|加入|把|将|给)\s*"
        rf"[^\s和与及或、,，。；;：:]{{0,6}}?"
        rf"{escaped_name}{_ITEM_ENTITY_TO_QTY_CONNECTOR}"
        rf"(?P<number>{_NUMBER_TOKEN_SOURCE})\s*(?P<unit>{_UNIT_TOKEN_SOURCE}){_ITEM_TRAILING_BOUNDARY}",
        re.IGNORECASE,
    )
    if qty_before_entity.search(quote) is None and entity_before_qty.search(quote) is None:
        return None
    if _NEGATION_PREFIX_PATTERN.search(quote[: span[0]]):
        return None
    name_index = quote.find(canonical_name)
    if name_index >= 0 and _NEGATION_PREFIX_PATTERN.search(quote[:name_index]):
        return None
    return quantity, unit


_FAVORITE_IMPERATIVE_PATTERNS: tuple[str, ...] = (
    r"收藏",
    r"(?:取消|不要|别|不再|不)\s*收藏",
    r"移出收藏",
    r"从.{0,8}收藏.{0,8}移出",
    r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:收藏|移出收藏)",
    r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:收藏(?:一下|起来)?|加入收藏|添加到收藏|取消收藏|移出收藏|不要收藏|别收藏|不再收藏)",
)
_RATING_IMPERATIVE_PATTERNS: tuple[str, ...] = (
    r"给[^\s，,。；;:：！!想没不]{1,20}\s*(?:打分|评分(?:为)?|评为|(?:打|评)\s*[0-5](?:\.[0-9]+)?\s*分)",
    r"(?:打分|评分(?:为)?|评为)",
    r"[^\s，,。；;:：！!想没不]{0,20}\s*(?:打|评分(?:为)?|评为|评)\s*[0-5](?:\.[0-9]+)?\s*分",
    *_RATING_CANCELLATION_PATTERNS,
    r"(?:把|将)?[^\s，,。；;:：！!想没不]{1,20}\s*(?:取消|清除|删除|去掉).{0,12}(?:评分|打分)",
    r"(?:把|将)?[^\s，,。；;:：！!想没不]{1,20}\s*(?:评分|打分).{0,8}(?:清空|取消|删除)",
)
_POSITIVE_ACTION_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "meal_log.simple_create": (
        (
            r"(?:记录|记下|记一笔|记一下|添加餐食记录|新增餐食记录)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:记录下来|记下来|记下|记一下|记一笔|记到餐食记录|添加到餐食记录)",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:记录一下|记一下|记一笔|记录下来|记下来)",
        ),
        (
            *(re.escape(phrase) for phrase in _MEAL_LOG_ACTION_PHRASES),
            r"(?:记录|记下|记一笔|记一下)",
            r"把.{1,24}(?:记录下来|记下来|记下|记一下|记一笔)",
        ),
        (
            r"(?:取消|撤销|删除)(?:餐食)?记录",
            r"(?:不要|别|无需|不用|停止|放弃|不再)\s*(?:记录|记下|记一笔|记一下)",
        ),
    ),
    "meal_plan.simple_create": (
        (
            r"(?:安排|制定)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:安排到计划|安排到|安排在|加入计划|加到计划|添加到计划)",
            rf"(?:{_PLAN_TIME_PREFIX_SOURCE}\s*{_PLAN_MEAL_PREFIX_SOURCE}?|{_PLAN_MEAL_PREFIX_SOURCE})\s*(?:安排|制定|加入计划|加到计划|添加到计划)",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:安排到计划|加入(?:餐食|菜单)?计划|加到(?:餐食|菜单)?计划|添加到(?:餐食|菜单)?计划)",
        ),
        (
            *(re.escape(phrase) for phrase in _MEAL_PLAN_ACTION_PHRASES),
            r"(?:安排|制定)",
        ),
        (
            r"(?:取消|撤销)(?:安排|计划)",
            r"(?:不要|别|无需|不用|停止|放弃|不再)\s*(?:安排|制定|加入计划|加到计划|添加到计划)",
        ),
    ),
    "shopping_list.create": (
        (
            r"(?:再|多)?(?:买|购买|加入(?:购物|待买)?清单|添加到(?:购物|待买)?清单|加到(?:购物|待买)?清单)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:加入|添加到|加到|放进|放到)(?:购物|待买)?清单",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:加入|添加到|加到|放进|放到)(?:购物|待买)?清单",
            rf"[^\s，,。；;:：！!想没不]{{1,12}}\s*(?:买|购买)\s*(?:{_NUMBER_TOKEN_SOURCE})",
        ),
        (
            r"加入(?:购物|待买)?清单",
            r"添加到(?:购物|待买)?清单",
            r"加到(?:购物|待买)?清单",
            r"放进(?:购物|待买)?清单",
            r"放到(?:购物|待买)?清单",
            r"购买",
            r"买",
        ),
        (r"(?:取消|撤销)(?:购买|买|加入(?:购物|待买)?清单|添加到(?:购物|待买)?清单|加到(?:购物|待买)?清单)",),
    ),
    "update": (
        (
            r"(?:修改|调整|改成|改为|调成|调为)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:修改|调整|改成|改为|调成|调为)",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:数量)?(?:修改为|修改成|修改|调整为|调整成|调整|改成|改为|调成|调为)",
        ),
        (r"修改", r"改成", r"改为", r"调整", r"调成", r"调为"),
        (r"(?:取消|撤销)(?:修改|调整)",),
    ),
    "restore": (
        (
            r"(?:恢复|取消完成|重新加入|设为未完成)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:恢复|取消完成|重新加入|设为未完成)",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:恢复(?:待买|未完成)?|取消完成|重新加入(?:购物|待买)?清单|设为未完成)",
        ),
        (r"恢复", r"取消完成", r"重新加入", r"设为未完成"),
        (),
    ),
    "set_done:true": (
        (
            r"(?:划掉|勾掉|勾选|标记为?已完成|标为?已完成|标成已完成|标记为?已买|标为?已买|标成已买|设为完成|设为已完成|标记完成)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:划掉|勾掉|勾选|标记为?已完成|标为?已完成|标成已完成|标记为?已买|标为?已买|标成已买|设为完成|设为已完成|标记完成)",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:划掉|勾掉|勾选|标记为?已完成|标为?已完成|标成已完成|标记为?已买|标为?已买|标成已买|设为完成|设为已完成|标记完成)",
        ),
        (
            r"划掉",
            r"勾掉",
            r"勾选",
            r"标记为?已完成",
            r"标为?已完成",
            r"标成已完成",
            r"标记为?已买",
            r"标为?已买",
            r"标成已买",
            r"设为完成",
            r"设为已完成",
            r"标记完成",
        ),
        (
            r"取消完成",
            r"恢复待买",
            r"恢复未完成",
            r"设为未完成",
        ),
    ),
    "shopping_list.delete": (
        (
            r"(?:删除|删掉|移除|移出|去掉)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,28}(?:删除|删掉|移除|移出|去掉)",
            r"[^\s，,。；;:：！!想没不]{1,24}\s*(?:从(?:购物|待买)?清单(?:里|中)?)?(?:删除|删掉|移除|移出|去掉)",
        ),
        (r"删除", r"删掉", r"移除", r"移出", r"去掉"),
        (r"(?:恢复|保留|别删|不要删|不用删)",),
    ),
    "meal_plan.update": (
        (
            r"(?:修改|调整|改到|挪到|调到|换到|换成|改成|改为)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,28}(?:修改|调整|改到|挪到|调到|换到|换成|改成|改为)",
            r"[^\s，,。；;:：！!想没不]{1,24}\s*(?:改到|挪到|调到|换到|换成|改成|改为|修改为|修改成|修改到|调整为|调整成|调整到)",
        ),
        (r"修改", r"调整", r"改到", r"挪到", r"调到", r"换到", r"换成", r"改成", r"改为"),
        (r"(?:取消|撤销)(?:修改|调整)",),
    ),
    "meal_plan.set_status:skipped": (
        (
            r"(?:跳过|略过|设为已?跳过|标记为?已?跳过|标为?已?跳过)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,28}(?:跳过|略过|设为已?跳过|标记为?已?跳过|标为?已?跳过)",
            r"[^\s，,。；;:：！!想没不]{1,24}\s*(?:跳过|略过|设为已?跳过|标记为?已?跳过|标为?已?跳过)",
        ),
        (r"跳过", r"略过", r"设为已?跳过", r"标记为?已?跳过", r"标为?已?跳过"),
        (
            r"恢复(?:为|成)?(?:待做|计划中?)",
            r"恢复(?:菜单|餐食)?计划",
            r"改回(?:待做|计划中?)",
            r"重新(?:启用|恢复|开启)",
        ),
    ),
    "meal_plan.set_status:planned": (
        (
            r"(?:恢复(?:为|成)?(?:待做|计划中?)|恢复[^，,。；;:：！!\r\n]{0,20}(?:餐食|菜单)?计划|改回(?:待做|计划中?)|设为(?:待做|计划中?)|重新(?:启用|恢复|开启)(?:(?:菜单|餐食)?计划)?)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,28}(?:恢复(?:为|成)?(?:待做|计划中?)|恢复(?:菜单|餐食)?计划|改回(?:待做|计划中?)|设为(?:待做|计划中?)|重新(?:启用|恢复|开启))",
            r"[^\s，,。；;:：！!想没不]{1,24}\s*(?:恢复(?:为|成)?(?:待做|计划中?)|恢复(?:菜单|餐食)?计划|改回(?:待做|计划中?)|设为(?:待做|计划中?)|重新(?:启用|恢复|开启)(?:(?:菜单|餐食)?计划)?)",
        ),
        (
            r"恢复(?:为|成)?(?:待做|计划中?)",
            r"恢复[^，,。；;:：！!\r\n]{0,20}(?:餐食|菜单)?计划",
            r"改回(?:待做|计划中?)",
            r"设为(?:待做|计划中?)",
            r"重新(?:启用|恢复|开启)(?:(?:菜单|餐食)?计划)?",
        ),
        (r"跳过", r"略过"),
    ),
    "meal_plan.delete": (
        (
            r"(?:删除|删掉|移除|移出|去掉)",
            r"取消(?!\s*(?:跳过|略过|备注|原因|收藏|评分|打分|完成|修改|调整|删除|删掉))[^，,。；;:：！!\r\n]{0,20}(?:餐食|菜单)?计划",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,28}(?:删除|删掉|移除|移出|去掉)",
            r"(?:把|将)[^，,。；;:：！!\r\n]{1,28}取消(?:(?:餐食|菜单)?计划)?(?:吧|啊|呀)?$",
            r"[^\s，,。；;:：！!想没不]{1,24}\s*(?:从(?:菜单|餐食)?计划(?:里|中)?)?(?:删除|删掉|移除|移出|去掉)",
            r"[^\s，,。；;:：！!想没不]{1,24}(?:餐食|菜单)?计划\s*取消(?:吧|啊|呀)?$",
            r"[^\s，,。；;:：！!想没不]{1,24}\s*取消(?:餐食|菜单)?计划(?:吧|啊|呀)?$",
        ),
        (r"删除", r"删掉", r"移除", r"移出", r"去掉", r"取消"),
        (
            r"(?:恢复|保留|别删|不要删|不用删)",
            r"取消\s*(?:跳过|略过|备注|原因|收藏|评分|打分|完成|修改|调整|删除|删掉)",
        ),
    ),
}
_POSITIVE_ACTION_SPECS["create"] = _POSITIVE_ACTION_SPECS["shopping_list.create"]
_POSITIVE_ACTION_SPECS["set_done:false"] = _POSITIVE_ACTION_SPECS["restore"]


def _split_message_clause_spans(text: str) -> list[tuple[str, int, int]]:
    if not text or not text.strip():
        return []
    # Split on sentence/clause delimiters including `!`/`！`/newlines, but NEVER
    # split on `:` / `：` so colon-wrapped headers/meta prompts cannot skip
    # the prefix before colon.
    spans: list[tuple[str, int, int]] = []
    start = 0
    for delim in _SENTENCE_CLAUSE_DELIMITER_PATTERN.finditer(text):
        end = delim.start()
        normalized = normalize_intent_text(text[start:end])
        if normalized:
            spans.append((normalized, start, end))
        start = delim.end()
    if start < len(text):
        normalized = normalize_intent_text(text[start:])
        if normalized:
            spans.append((normalized, start, len(text)))
    return spans


def _split_message_clauses(text: str) -> list[str]:
    return [clause for clause, _, _ in _split_message_clause_spans(text)]


def _fails_top_level_action_guard(full_message: str) -> bool:
    if not full_message:
        return True
    if _ACTION_QUESTION_PATTERN.search(full_message):
        return True
    if _ACTION_CONDITION_OR_DEFER_PATTERN.search(full_message):
        return True
    if _ACTION_META_OR_REPORTED_PATTERN.search(full_message):
        return True
    if _ACTION_INTENT_DESCRIPTION_PATTERN.search(full_message):
        return True
    if _ACTION_GLOBAL_CANCEL_PATTERN.search(full_message):
        return True
    if _ACTION_RETROSPECT_OR_HEDGE_WANT_PATTERN.search(full_message):
        return True
    if _ACTION_WANT_TOKEN_PATTERN.search(full_message) and _ACTION_HEDGE_OR_RETROSPECT_PATTERN.search(
        full_message
    ):
        return True
    return False


def _strip_clause_request_prefix(clause: str, *, allow_polite_want: bool) -> tuple[str, bool]:
    body = clause.strip()
    while prefix_match := _ACTION_REQUEST_PREFIX_PATTERN.match(body):
        body = body[prefix_match.end() :].lstrip("：:，,")
    used_polite_want = False
    if allow_polite_want:
        want_match = _POLITE_WANT_PREFIX_PATTERN.match(body)
        if want_match is not None:
            body = body[want_match.end() :].lstrip("，,")
            used_polite_want = True
            while prefix_match := _ACTION_REQUEST_PREFIX_PATTERN.match(body):
                body = body[prefix_match.end() :].lstrip("：:，,")
    return body, used_polite_want


def _clause_matches_imperative(
    clause: str,
    *,
    imperative_patterns: tuple[str, ...],
    full_message_has_want: bool,
) -> bool:
    stripped = clause.strip()
    if not stripped:
        return False
    # Never treat colon-bearing clauses (e.g. "备忘：买牛奶", "备注：冰箱还剩2盒牛奶")
    # as executable imperative clauses.
    if ":" in stripped or "：" in stripped:
        return False
    if _ACTION_STATE_DESCRIPTION_PATTERN.search(stripped):
        return False
    body, used_polite_want = _strip_clause_request_prefix(
        stripped,
        allow_polite_want=full_message_has_want,
    )
    body = body.rstrip("。.!！~～ ")
    if not body:
        return False
    # If the full message used "我想/我想要", only allow it as a leading polite
    # request prefix directly on this action clause (never buried inside a clause).
    if "想" in body:
        return False
    if full_message_has_want and not used_polite_want and _ACTION_WANT_TOKEN_PATTERN.search(stripped):
        return False
    if _COMPLETED_ACTION_DESCRIPTION_PATTERN.match(body):
        return False
    if _COMPLETED_ACTION_IN_CLAUSE_PATTERN.search(body):
        return False
    return any(re.match(pattern, body) is not None for pattern in imperative_patterns)


def _imperative_patterns_for_expected_action(expected: str) -> tuple[str, ...] | None:
    if expected.startswith("set_favorite:"):
        return _FAVORITE_IMPERATIVE_PATTERNS
    if expected in {"rate_food", "meal_log.rate_food"}:
        return _RATING_IMPERATIVE_PATTERNS
    spec = _POSITIVE_ACTION_SPECS.get(expected)
    return spec[0] if spec is not None else None


def _matching_action_clause_indices(
    *,
    full_message: str,
    imperative_patterns: tuple[str, ...],
    quote: str | None = None,
) -> list[int]:
    if _fails_top_level_action_guard(full_message):
        return []
    clauses = _split_message_clauses(full_message)
    if not clauses:
        return []
    full_message_has_want = bool(_ACTION_WANT_TOKEN_PATTERN.search(full_message))
    matched: list[int] = []
    for idx, clause in enumerate(clauses):
        if not _clause_matches_imperative(
            clause,
            imperative_patterns=imperative_patterns,
            full_message_has_want=full_message_has_want,
        ):
            continue
        if quote is not None and not (quote in clause or clause in quote):
            continue
        matched.append(idx)
    # If the full message used "我想/我想要", it must belong to one of the
    # matched action clauses, not an unrelated background clause.
    if full_message_has_want and not any(
        _ACTION_WANT_TOKEN_PATTERN.search(clauses[idx]) for idx in matched
    ):
        return []
    return matched


def _resolve_action_clause_spans(
    *,
    current_message: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
) -> tuple[list[tuple[str, int, int]], list[int]]:
    clause_spans = _split_message_clause_spans(current_message)
    if len(clause_spans) <= 1:
        return clause_spans, [0] if clause_spans else []
    action_requirements = [req for req in requirements if req.matcher_key == "explicit_action"]
    if action_requirements:
        indices: set[int] = set()
        for req in action_requirements:
            patterns = _imperative_patterns_for_expected_action(str(req.expected_value))
            if patterns is None:
                continue
            indices.update(
                _matching_action_clause_indices(
                    full_message=current_message,
                    imperative_patterns=patterns,
                )
            )
        return clause_spans, sorted(indices)
    all_patterns = (
        _FAVORITE_IMPERATIVE_PATTERNS
        + _RATING_IMPERATIVE_PATTERNS
        + tuple(
            pattern
            for spec in _POSITIVE_ACTION_SPECS.values()
            for pattern in spec[0]
        )
    )
    indices_list = _matching_action_clause_indices(
        full_message=current_message,
        imperative_patterns=all_patterns,
    )
    return clause_spans, indices_list


def _strip_trailing_sentence_punct(text: str) -> str:
    return text.rstrip("。.!！ ")


def _quote_in_clause(quote: str, clause: str) -> bool:
    cleaned = _strip_trailing_sentence_punct(quote)
    return bool(cleaned) and cleaned in clause


def _date_quote_has_unwrapped_occurrence(quote: str, clause: str) -> bool:
    cleaned = _strip_trailing_sentence_punct(quote)
    if not cleaned:
        return False
    starts_with_digit = cleaned[0].isdigit()
    starts_with_houtian = cleaned.startswith("后天")
    starts_with_week = cleaned.startswith(("周", "这周", "本周", "下周"))
    for match in re.finditer(re.escape(cleaned), clause):
        prefix = clause[: match.start()]
        suffix = clause[match.end() :]
        if starts_with_digit and re.search(r"(?:[0-9]|年\s*)$", prefix):
            continue
        if starts_with_houtian and prefix.endswith("大"):
            continue
        if starts_with_week and re.search(r"[上下前每]\s*$", prefix):
            continue
        if re.match(r"^[0-9日号]", suffix):
            continue
        return True
    return False


def _quote_allowed_in_action_clause(
    *,
    quote: str,
    current_message: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
) -> bool:
    clause_spans, action_indices = _resolve_action_clause_spans(
        current_message=current_message,
        requirements=requirements,
    )
    if len(clause_spans) <= 1:
        if clause_spans and (":" in clause_spans[0][0] or "：" in clause_spans[0][0]):
            # Do not allow smuggling values from after a colon note/header.
            colon_pos = min(
                (pos for sep in (":", "：") if (pos := clause_spans[0][0].find(sep)) >= 0),
                default=-1,
            )
            if colon_pos >= 0 and _quote_in_clause(quote, clause_spans[0][0][colon_pos + 1 :]):
                prefix_before_colon = clause_spans[0][0][:colon_pos].strip()
                if not _ACTION_REQUEST_PREFIX_PATTERN.fullmatch(prefix_before_colon):
                    return False
        return True
    if not action_indices:
        return False
    return any(_quote_in_clause(quote, clause_spans[idx][0]) for idx in action_indices)


def _is_pure_anaphoric_meal_log_clause(clause: str, *, family_id: str) -> bool:
    if _date_value(clause, family_id=family_id) is not _UNVERIFIABLE:
        return False
    if _meal_type_value(clause) is not _UNVERIFIABLE:
        return False
    if _SERVINGS_PATTERN.search(clause):
        return False
    return True


def _allowed_clauses_for_meal_context(
    *,
    matcher_key: str,
    quote: str,
    current_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    draft_type: str | None,
) -> tuple[str, ...]:
    clause_spans, action_indices = _resolve_action_clause_spans(
        current_message=current_message,
        requirements=requirements,
    )
    if len(clause_spans) <= 1:
        if clause_spans and (":" in clause_spans[0][0] or "：" in clause_spans[0][0]):
            colon_pos = min(
                (pos for sep in (":", "：") if (pos := clause_spans[0][0].find(sep)) >= 0),
                default=-1,
            )
            if colon_pos >= 0 and _quote_in_clause(quote, clause_spans[0][0][colon_pos + 1 :]):
                prefix_before_colon = clause_spans[0][0][:colon_pos].strip()
                if not _ACTION_REQUEST_PREFIX_PATTERN.fullmatch(prefix_before_colon):
                    return ()
        return (clause_spans[0][0],) if clause_spans else (quote,)
    matching_action_clauses = tuple(
        clause_spans[idx][0]
        for idx in action_indices
        if _quote_in_clause(quote, clause_spans[idx][0])
    )
    if matching_action_clauses:
        return matching_action_clauses

    is_meal_log = draft_type == "meal_log" or any(
        req.matcher_key == "explicit_action" and str(req.expected_value) == "meal_log.simple_create"
        for req in requirements
    )
    if not is_meal_log or len(action_indices) != 1:
        return ()
    action_idx = action_indices[0]
    if action_idx == 0:
        return ()
    action_clause, _, action_end = clause_spans[action_idx]
    prev_clause, prev_start, _ = clause_spans[action_idx - 1]
    if ":" in prev_clause or "：" in prev_clause:
        return ()
    if not _is_pure_anaphoric_meal_log_clause(action_clause, family_id=family_id):
        return ()
    if _INVENTORY_OR_SHOPPING_BACKGROUND_PATTERN.search(prev_clause):
        return ()
    # Quote MUST fall strictly inside the exact character span covering only
    # the immediately preceding meal clause and the pure anaphoric action clause.
    allowed_window = normalize_intent_text(current_message[prev_start:action_end])
    if not _quote_in_clause(quote, allowed_window):
        return ()
    normalized_full = normalize_intent_text(current_message)
    if matcher_key == "date":
        if _date_value(normalized_full, family_id=family_id) is _UNVERIFIABLE:
            return ()
        return (allowed_window,)
    if matcher_key == "meal_type":
        if _meal_type_value(normalized_full) is _UNVERIFIABLE:
            return ()
        return (allowed_window,)
    if matcher_key == "servings":
        all_servings = {
            parsed
            for match in _SERVINGS_PATTERN.finditer(normalized_full)
            if (parsed := _number_value(match.group("number"))) is not None
        }
        return (allowed_window,) if len(all_servings) == 1 else ()
    return ()


def _explicit_action_value(
    quote: str,
    expected: str,
    *,
    request_context: str,
) -> Any:
    full_message = (request_context or quote).strip()
    if expected.startswith("set_favorite:"):
        if not _is_explicit_action_request(
            quote,
            request_context=request_context,
            imperative_patterns=_FAVORITE_IMPERATIVE_PATTERNS,
        ):
            return _UNVERIFIABLE
        quote_polarity = _command_polarity(
            quote,
            positive_patterns=(r"收藏",),
            negative_patterns=_NEGATIVE_FAVORITE_PATTERNS,
        )
        full_polarity = _command_polarity(
            full_message,
            positive_patterns=(r"收藏",),
            negative_patterns=_NEGATIVE_FAVORITE_PATTERNS,
        )
        if quote_polarity is None or quote_polarity != full_polarity:
            return _UNVERIFIABLE
        if full_polarity == "negative":
            return "set_favorite:false"
        if full_polarity == "positive":
            return "set_favorite:true"
        return _UNVERIFIABLE
    if expected in {"rate_food", "meal_log.rate_food"}:
        if not _is_explicit_action_request(
            quote,
            request_context=request_context,
            imperative_patterns=_RATING_IMPERATIVE_PATTERNS,
        ):
            return _UNVERIFIABLE
        if _is_explicit_rating_cancellation(quote, request_context=request_context):
            return expected
        parsed_rating = _parse_rating_token(quote)
        if parsed_rating is None:
            return _UNVERIFIABLE
        action_span = _rating_action_span(quote, rating_span=parsed_rating[1])
        if action_span is None:
            return _UNVERIFIABLE
        positive_rating_patterns = (re.escape(quote[action_span[0] : action_span[1]]),)
        negative_rating_patterns = (r"(?:取消|撤销)(?:评分|打分)", *_RATING_CANCELLATION_PATTERNS)
        quote_polarity = _command_polarity(
            quote,
            positive_patterns=positive_rating_patterns,
            negative_patterns=negative_rating_patterns,
        )
        full_polarity = _command_polarity(
            full_message,
            positive_patterns=positive_rating_patterns,
            negative_patterns=negative_rating_patterns,
        )
        return expected if quote_polarity == "positive" and full_polarity == "positive" else _UNVERIFIABLE
    spec = _POSITIVE_ACTION_SPECS.get(expected)
    if spec is None:
        return _UNVERIFIABLE
    if expected == "set_done:true" and _SHOPPING_COMPLETE_STOCKING_GUARD_PATTERN.search(full_message):
        return _UNVERIFIABLE
    imperative_patterns, positive_patterns, negative_patterns = spec
    if not _is_explicit_action_request(
        quote,
        request_context=request_context,
        imperative_patterns=imperative_patterns,
    ):
        return _UNVERIFIABLE
    quote_polarity = _command_polarity(
        quote,
        positive_patterns=positive_patterns,
        negative_patterns=negative_patterns,
    )
    full_polarity = _command_polarity(
        full_message,
        positive_patterns=positive_patterns,
        negative_patterns=negative_patterns,
    )
    return expected if quote_polarity == "positive" and full_polarity == "positive" else _UNVERIFIABLE


def _is_explicit_action_request(
    quote: str,
    *,
    request_context: str | None = None,
    imperative_patterns: tuple[str, ...],
) -> bool:
    full_message = (request_context or quote).strip()
    if not full_message:
        return False
    return bool(
        _matching_action_clause_indices(
            full_message=full_message,
            imperative_patterns=imperative_patterns,
            quote=quote.strip() or None,
        )
    )


def _command_polarity(
    quote: str,
    *,
    positive_patterns: tuple[str, ...],
    negative_patterns: tuple[str, ...] = (),
) -> str | None:
    polarities: set[str] = set()
    for clause in (part.strip() for part in _CLAUSE_SPLIT_PATTERN.split(quote)):
        if not clause:
            continue
        negative_spans = [
            match.span()
            for pattern in negative_patterns
            for match in re.finditer(pattern, clause)
        ]
        if negative_spans:
            polarities.add("negative")
        for pattern in positive_patterns:
            for match in re.finditer(pattern, clause):
                if any(_spans_overlap(match.span(), negative_span) for negative_span in negative_spans):
                    continue
                prefix = clause[: match.start()]
                polarities.add("negative" if _NEGATION_PREFIX_PATTERN.search(prefix) else "positive")
    if len(polarities) != 1:
        return None
    return next(iter(polarities))


def _spans_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
    return left[0] < right[1] and right[0] < left[1]


def _parse_rating_token(quote: str) -> tuple[Decimal, tuple[int, int]] | None:
    matches = list(_RATING_TOKEN_PATTERN.finditer(quote))
    if len(matches) != 1:
        return None
    match = matches[0]
    value = Decimal(match.group("number"))
    if value < Decimal("0") or value > Decimal("5"):
        return None
    return value, match.span()


def _is_explicit_rating_cancellation(
    quote: str,
    *,
    request_context: str | None = None,
) -> bool:
    full_message = (request_context or quote).strip()
    if not _is_explicit_action_request(
        quote,
        request_context=request_context,
        imperative_patterns=(
            *_RATING_CANCELLATION_PATTERNS,
            r"(?:把|将)?[^，,。；;:：]{1,24}(?:取消|清除|删除|去掉).{0,12}(?:评分|打分)",
            r"(?:把|将)?[^，,。；;:：]{1,24}(?:评分|打分).{0,8}(?:清空|取消|删除)",
        ),
    ):
        return False
    if _RATING_TOKEN_PATTERN.search(full_message):
        return False
    cancellation_spans = [
        match.span()
        for pattern in _RATING_CANCELLATION_PATTERNS
        for match in re.finditer(pattern, full_message)
    ]
    if not cancellation_spans:
        return False
    polarity = _command_polarity(
        full_message,
        positive_patterns=_RATING_CANCELLATION_PATTERNS,
    )
    if polarity != "positive":
        return False
    return not any(
        not any(_spans_overlap(action_match.span(), cancellation_span) for cancellation_span in cancellation_spans)
        for action_match in _RATING_ACTION_PATTERN.finditer(full_message)
    )


def _rating_action_span(quote: str, *, rating_span: tuple[int, int]) -> tuple[int, int] | None:
    for action_match in reversed(list(_RATING_ACTION_PATTERN.finditer(quote))):
        if action_match.end() > rating_span[0]:
            continue
        between = quote[action_match.end() : rating_span[0]]
        if len(between) <= 12 and not re.search(r"[，,。；;：:]", between):
            return action_match.start(), rating_span[1]
    return None


def _date_candidates(quote: str, *, family_id: str) -> set[str] | None:
    if _MONTH_DAY_RANGE_PATTERN.search(quote):
        return None
    if _FORBIDDEN_MONTH_DAY_YEAR_PREFIX_PATTERN.search(quote):
        return None
    if _FORBIDDEN_WEEKDAY_PATTERN.search(quote):
        return None

    candidates: set[str] = set()
    for direct in re.findall(r"\b(\d{4}-\d{2}-\d{2})\b", quote):
        try:
            candidates.add(date.fromisoformat(direct).isoformat())
        except ValueError:
            return None
    today = today_for_family(family_id)
    if "大后天" in quote:
        candidates.add((today + timedelta(days=3)).isoformat())
    if re.search(r"(?<!大)后天", quote):
        candidates.add((today + timedelta(days=2)).isoformat())
    if any(token in quote for token in ("明天", "明早", "明午", "明晚")):
        candidates.add((today + timedelta(days=1)).isoformat())
    if any(token in quote for token in ("昨天", "昨早", "昨午", "昨晚")):
        candidates.add((today - timedelta(days=1)).isoformat())
    if any(token in quote for token in ("今天", "今日", "今早", "今午", "今晚")):
        candidates.add(today.isoformat())

    window_start = today - timedelta(days=14)
    window_end = today + timedelta(days=30)
    for md_match in _MONTH_DAY_PATTERN.finditer(quote):
        month = int(md_match.group("month"))
        day = int(md_match.group("day"))
        raw_year = md_match.group("year")
        if raw_year is not None:
            try:
                parsed_date = date(int(raw_year), month, day)
            except ValueError:
                return None
            candidates.add(parsed_date.isoformat())
        else:
            matched_dates: list[date] = []
            for candidate_year in (today.year - 1, today.year, today.year + 1):
                try:
                    candidate_date = date(candidate_year, month, day)
                except ValueError:
                    continue
                if window_start <= candidate_date <= window_end:
                    matched_dates.append(candidate_date)
            if len(matched_dates) != 1:
                return None
            candidates.add(matched_dates[0].isoformat())

    monday = today - timedelta(days=today.weekday())
    for wd_match in _RELATIVE_WEEKDAY_PATTERN.finditer(quote):
        target_wd = _WEEKDAY_MAP[wd_match.group("weekday")]
        offset = 7 + target_wd if wd_match.group("prefix") == "下周" else target_wd
        candidates.add((monday + timedelta(days=offset)).isoformat())

    return candidates


def _date_value(quote: str, *, family_id: str) -> Any:
    candidates = _date_candidates(quote, family_id=family_id)
    return next(iter(candidates)) if candidates is not None and len(candidates) == 1 else _UNVERIFIABLE


def _meal_type_candidates(text: str) -> set[str]:
    candidates: set[str] = set()
    if any(token in text for token in ("夜宵", "加餐", "下午茶")):
        candidates.add("snack")
    if any(token in text for token in ("早餐", "早饭", "早上", "今早", "明早", "昨早")):
        candidates.add("breakfast")
    if any(token in text for token in ("午餐", "午饭", "中午", "今午", "明午", "昨午")):
        candidates.add("lunch")
    if any(token in text for token in ("晚餐", "晚饭", "晚上", "今晚", "明晚", "昨晚")):
        candidates.add("dinner")
    return candidates


def _meal_type_value(quote: str) -> Any:
    candidates = _meal_type_candidates(quote)
    return next(iter(candidates)) if len(candidates) == 1 else _UNVERIFIABLE


def _scope_action_key(
    field: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
) -> str | None:
    scope = _concrete_item_scope(field)
    if scope is None:
        return None
    action_req = next(
        (
            req
            for req in requirements
            if req.matcher_key == "explicit_action" and _concrete_item_scope(req.field) == scope
        ),
        None,
    )
    return str(action_req.expected_value or "") if action_req is not None else None


def _collect_longer_entity_names(
    *,
    target_name: str,
    entity_id: str | None,
    trusted_sources: dict[str, TrustedResolutionSource],
    extra_trusted: TrustedResolutionSource | None = None,
) -> list[str]:
    if not target_name:
        return []
    sources_to_scan = list(trusted_sources.values())
    if extra_trusted is not None and all(id(src) != id(extra_trusted) for src in sources_to_scan):
        sources_to_scan.append(extra_trusted)
    longer: set[str] = set()
    for src in sources_to_scan:
        for other_id, other_facts in src.entity_values.items():
            if entity_id is not None and other_id == entity_id:
                continue
            other_name = normalize_intent_text(other_facts.get("text"))
            if other_name and target_name in other_name and other_name != target_name:
                longer.add(other_name)
        for missing_name in src.missing_names:
            normalized_missing = normalize_intent_text(missing_name)
            if normalized_missing and target_name in normalized_missing and normalized_missing != target_name:
                longer.add(normalized_missing)
    return sorted(longer, key=len, reverse=True)


def _find_grounded_entity_spans(
    text: str,
    *,
    target_name: str,
    longer_names: list[str],
    allow_cancel_verb: bool = False,
) -> list[tuple[int, int]]:
    if not text or not target_name:
        return []
    masked = text
    for longer in longer_names:
        masked = masked.replace(longer, " " * len(longer))
    negation_pattern = (
        _DELETE_TARGET_NEGATION_PREFIX_PATTERN
        if allow_cancel_verb
        else _NEGATION_PREFIX_PATTERN
    )
    spans: list[tuple[int, int]] = []
    for match in re.finditer(re.escape(target_name), masked):
        start, end = match.span()
        prefix = masked[:start]
        suffix = masked[end:]
        if not _ENTITY_BEFORE_BOUNDARY_PATTERN.search(prefix):
            continue
        if not _ENTITY_AFTER_BOUNDARY_PATTERN.match(suffix):
            continue
        if negation_pattern.search(text[:start]):
            continue
        segment_tail = _TARGET_ITEM_SPLIT_PATTERN.split(text[end:], maxsplit=1)[0]
        if _TARGET_LOCAL_KEEP_PATTERN.search(segment_tail):
            continue
        spans.append((start, end))
    return spans


def _is_generic_plan_slot_phrase(text: str) -> bool:
    residual = _GENERIC_PLAN_SLOT_STRIP_PATTERN.sub("", text).strip()
    return residual == ""


def _meal_plan_target_grounded_in_text(
    *,
    entity_id: str,
    trusted: TrustedResolutionSource,
    text: str,
    family_id: str,
    trusted_sources: dict[str, TrustedResolutionSource],
    allow_cancel_verb: bool = False,
) -> bool:
    if not text:
        return False
    facts = trusted.entity_values.get(entity_id) or {}
    target_name = normalize_intent_text(facts.get("text"))
    target_date = str(facts.get("date") or "").strip()
    target_meal_type = str(facts.get("meal_type") or "").strip()

    text_dates = _date_candidates(text, family_id=family_id)
    if text_dates is None:
        return False
    text_meals = _meal_type_candidates(text)

    sub_phrases = [
        part.strip()
        for part in _TARGET_ITEM_SPLIT_PATTERN.split(text)
        if part.strip()
    ] or [text]

    if target_name:
        longer_names = _collect_longer_entity_names(
            target_name=target_name,
            entity_id=entity_id,
            trusted_sources=trusted_sources,
            extra_trusted=trusted,
        )
        for sub in sub_phrases:
            if not _find_grounded_entity_spans(
                sub,
                target_name=target_name,
                longer_names=longer_names,
                allow_cancel_verb=allow_cancel_verb,
            ):
                continue
            sub_dates = _date_candidates(sub, family_id=family_id)
            if sub_dates is None:
                return False
            sub_meals = _meal_type_candidates(sub)
            if sub_dates:
                effective_dates = sub_dates
            elif len(text_dates) <= 1:
                effective_dates = text_dates
            else:
                continue
            if sub_meals:
                effective_meals = sub_meals
            elif len(text_meals) <= 1:
                effective_meals = text_meals
            else:
                continue
            if effective_dates and (not target_date or target_date not in effective_dates):
                continue
            if effective_meals and (not target_meal_type or target_meal_type not in effective_meals):
                continue
            return True

    # Slot-only grounding (when user specifies slot without naming any dish, e.g. "把明天午餐的计划删掉"):
    # require EVERY sub-phrase of `text` to be a generic plan slot phrase (so dish-named clauses
    # like "把明天午餐和后天晚餐的番茄炒蛋删掉" never leak into slot-only grounding for another dish)
    # and require a single unambiguous (date, mealType) pair inside one sub-phrase.
    negation_pattern = (
        _DELETE_TARGET_NEGATION_PREFIX_PATTERN
        if allow_cancel_verb
        else _NEGATION_PREFIX_PATTERN
    )
    if target_date and target_meal_type and all(_is_generic_plan_slot_phrase(sub) for sub in sub_phrases):
        for sub in sub_phrases:
            if _TARGET_LOCAL_KEEP_PATTERN.search(sub) or negation_pattern.search(sub):
                continue
            sub_dates = _date_candidates(sub, family_id=family_id)
            if sub_dates is None:
                continue
            sub_meals = _meal_type_candidates(sub)
            if (
                len(sub_dates) == 1
                and len(sub_meals) == 1
                and target_date in sub_dates
                and target_meal_type in sub_meals
            ):
                return True
    return False


def _is_pure_anaphoric_target_action_clause(clause: str) -> bool:
    return _PURE_ANAPHORIC_TARGET_ACTION_STRIP_PATTERN.sub("", clause).strip() == ""


def _matched_action_clauses_for_key(
    *,
    raw_message: str,
    action_key: str,
    allow_prev_anaphoric_clause: bool = False,
) -> list[str]:
    patterns = _imperative_patterns_for_expected_action(action_key)
    if patterns is None:
        return []
    clauses = _split_message_clauses(raw_message)
    indices = _matching_action_clause_indices(
        full_message=raw_message,
        imperative_patterns=patterns,
    )
    matched = [clauses[idx] for idx in indices if 0 <= idx < len(clauses)]
    if (
        allow_prev_anaphoric_clause
        and len(indices) == 1
        and indices[0] > 0
        and _is_pure_anaphoric_target_action_clause(clauses[indices[0]])
    ):
        prev_clause = clauses[indices[0] - 1]
        if (
            ":" not in prev_clause
            and "：" not in prev_clause
            and not _TARGET_LOCAL_KEEP_PATTERN.search(prev_clause)
            and not _NEGATION_PREFIX_PATTERN.search(prev_clause)
        ):
            matched.append(prev_clause)
    return matched


def _resolve_meal_plan_update_split(
    *,
    field: str,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource],
) -> tuple[str, str, str] | None:
    scope = _concrete_item_scope(field)
    if scope is None:
        return None
    matched_clauses = _matched_action_clauses_for_key(
        raw_message=raw_message,
        action_key="meal_plan.update",
    )
    if not matched_clauses:
        return None
    splits: list[tuple[str, str, str]] = []
    for clause in matched_clauses:
        matches = list(_PLAN_UPDATE_DIRECTION_SPLIT_PATTERN.finditer(clause))
        if len(matches) != 1:
            return None
        match = matches[0]
        source_side = clause[: match.start()].strip()
        dest_side = clause[match.end() :].strip()
        if not source_side or not dest_side or _PLAN_UPDATE_DEST_AMBIGUITY_PATTERN.search(dest_side):
            return None
        splits.append((clause, source_side, dest_side))

    target_field = f"{scope}.targetId"
    target_req = next((req for req in requirements if req.field == target_field), None)
    if target_req is None:
        return None
    target_id = str(target_req.expected_value or "")
    target_trusted_list = [
        trusted
        for source in sources
        if target_field in _claimed_fields(source)
        and str(source.get("entityId") or "") == target_id
        and (trusted := source_trust.get(id(source))) is not None
    ]
    if not target_trusted_list:
        return None

    matching_splits = [
        split
        for split in splits
        if any(
            _meal_plan_target_grounded_in_text(
                entity_id=target_id,
                trusted=target_trusted,
                text=split[1],
                family_id=family_id,
                trusted_sources=trusted_sources,
            )
            for target_trusted in target_trusted_list
        )
    ]
    return matching_splits[0] if len(matching_splits) == 1 else None


def _meal_plan_update_food_grounded_in_dest(
    *,
    field: str,
    entity_id: str,
    trusted: TrustedResolutionSource,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource],
) -> bool:
    split = _resolve_meal_plan_update_split(
        field=field,
        raw_message=raw_message,
        family_id=family_id,
        requirements=requirements,
        sources=sources,
        source_trust=source_trust,
        trusted_sources=trusted_sources,
    )
    if split is None:
        return False
    _, _, dest_side = split
    food_name = normalize_intent_text((trusted.entity_values.get(entity_id) or {}).get("text"))
    if not food_name:
        return False
    longer_names = _collect_longer_entity_names(
        target_name=food_name,
        entity_id=entity_id,
        trusted_sources=trusted_sources,
        extra_trusted=trusted,
    )
    if not _find_grounded_entity_spans(
        dest_side,
        target_name=food_name,
        longer_names=longer_names,
    ):
        return False
    # Fail closed if any competing trusted entity is also grounded in dest_side.
    competing_names: set[str] = set()
    sources_to_scan = list(trusted_sources.values())
    if all(id(src) != id(trusted) for src in sources_to_scan):
        sources_to_scan.append(trusted)
    for src in sources_to_scan:
        for other_id, other_facts in src.entity_values.items():
            if other_id == entity_id:
                continue
            other_name = normalize_intent_text(other_facts.get("text"))
            if other_name and other_name != food_name and other_name not in food_name:
                competing_names.add(other_name)
    for other_name in competing_names:
        other_longer = _collect_longer_entity_names(
            target_name=other_name,
            entity_id=None,
            trusted_sources=trusted_sources,
            extra_trusted=trusted,
        )
        if _find_grounded_entity_spans(
            dest_side,
            target_name=other_name,
            longer_names=other_longer,
        ):
            return False
    return True


def _target_id_grounded_in_message(
    *,
    field: str,
    entity_id: str,
    trusted: TrustedResolutionSource,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    sources: list[dict[str, Any]],
    source_trust: dict[int, TrustedResolutionSource | None],
    trusted_sources: dict[str, TrustedResolutionSource],
) -> bool:
    action_key = _scope_action_key(field, requirements)
    if action_key is None:
        return True
    if action_key == "meal_plan.update":
        return (
            _resolve_meal_plan_update_split(
                field=field,
                raw_message=raw_message,
                family_id=family_id,
                requirements=requirements,
                sources=sources,
                source_trust=source_trust,
                trusted_sources=trusted_sources,
            )
            is not None
        )
    if action_key in {"shopping_list.delete", "set_done:true"}:
        facts = trusted.entity_values.get(entity_id) or {}
        target_name = normalize_intent_text(facts.get("text"))
        if not target_name:
            return False
        matched_clauses = _matched_action_clauses_for_key(
            raw_message=raw_message,
            action_key=action_key,
            allow_prev_anaphoric_clause=True,
        )
        if not matched_clauses:
            return False
        longer_names = _collect_longer_entity_names(
            target_name=target_name,
            entity_id=entity_id,
            trusted_sources=trusted_sources,
            extra_trusted=trusted,
        )
        return any(
            bool(
                _find_grounded_entity_spans(
                    clause,
                    target_name=target_name,
                    longer_names=longer_names,
                )
            )
            for clause in matched_clauses
        )
    if action_key in {
        "meal_plan.delete",
        "meal_plan.set_status:skipped",
        "meal_plan.set_status:planned",
    }:
        matched_clauses = _matched_action_clauses_for_key(
            raw_message=raw_message,
            action_key=action_key,
            allow_prev_anaphoric_clause=True,
        )
        if not matched_clauses:
            return False
        return any(
            _meal_plan_target_grounded_in_text(
                entity_id=entity_id,
                trusted=trusted,
                text=clause,
                family_id=family_id,
                trusted_sources=trusted_sources,
                allow_cancel_verb=(action_key == "meal_plan.delete"),
            )
            for clause in matched_clauses
        )
    return True


def _canonical_values_equal(matcher_key: str, actual: Any, expected: Any) -> bool:
    if matcher_key in {"rating", "quantity", "servings"}:
        if matcher_key == "rating" and actual is None and expected is None:
            return True
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except InvalidOperation:
            return False
    if matcher_key == "unit":
        return _normalize_unit(str(actual)) == _normalize_unit(str(expected))
    if matcher_key in {"text", "missing_purchasable"}:
        return normalize_intent_text(actual) == normalize_intent_text(expected)
    return actual == expected


def _text_value(quote: str) -> Any:
    normalized = normalize_intent_text(quote)
    quoted_mentions = [
        normalize_intent_text(value)
        for value in re.findall(r"[「“\"]([^」”\"]+)[」”\"]", normalized)
        if normalize_intent_text(value)
    ]
    if quoted_mentions:
        return next(iter(quoted_mentions)) if len(quoted_mentions) == 1 else _UNVERIFIABLE

    content = normalized
    action_match = re.fullmatch(
        r"(?:请|帮我|给我|麻烦)?\s*(?:买|购买|加入购物清单|添加到购物清单)\s*(.+)",
        content,
    )
    field_match = re.fullmatch(
        r"(?:请|帮我|给我|麻烦)?\s*(?:把)?(?:名称|标题|备注|原因)"
        r"(?:修改为|改成|改为|调整为|设为|是|为)\s*(.+)",
        content,
    )
    if action_match is not None:
        content = action_match.group(1)
    elif field_match is not None:
        content = field_match.group(1)
    elif re.search(r"(?:买|购买|加入购物清单|添加到购物清单|修改为|改成|调整为)", content):
        return _UNVERIFIABLE

    candidates = [
        _strip_quantity_unit_prefix(part)
        for part in re.split(r"(?:以及|还有|或者|和|与|或|、|，|,|；|;)", content)
        if _strip_quantity_unit_prefix(part)
    ]
    return next(iter(candidates)) if len(candidates) == 1 else _UNVERIFIABLE


def _strip_quantity_unit_prefix(value: str) -> str:
    stripped = _LEADING_QUANTITY_UNIT_PATTERN.sub("", normalize_intent_text(value), count=1)
    return stripped.strip(" \t\r\n。.!！?？")


def _collect_tool_item_facts(
    item: dict[str, Any],
    *,
    versions: dict[str, int | str | None],
    values: dict[str, dict[str, Any]],
    identity_only: bool = False,
) -> None:
    entity_id = str(item.get("id") or "").strip()
    if "rowVersion" in item:
        version = item.get("rowVersion")
    elif "row_version" in item:
        version = item.get("row_version")
    elif "updatedAt" in item:
        version = item.get("updatedAt")
    else:
        version = item.get("updated_at")
    if entity_id:
        versions[entity_id] = version
        values[entity_id] = (
            {"entity_id": entity_id}
            if identity_only
            else _allowlisted_facts(item, entity_id=entity_id)
        )
    for linked_key in ("foodId", "ingredientId", "recipeId"):
        linked_id = str(item.get(linked_key) or "").strip()
        if linked_id:
            versions.setdefault(linked_id, None)
            values.setdefault(linked_id, {"entity_id": linked_id})
    for collection_key in ("foods", "foodEntries"):
        if identity_only:
            break
        collection = item.get(collection_key)
        if not isinstance(collection, list):
            continue
        for entry in collection:
            if not isinstance(entry, dict):
                continue
            entry_id = str(entry.get("id") or "").strip()
            food_id = str(entry.get("foodId") or "").strip()
            if entry_id:
                versions[entry_id] = version
                values[entry_id] = _allowlisted_facts(entry, entity_id=entry_id)
            if food_id:
                versions.setdefault(food_id, None)
                food_values = values.setdefault(food_id, {"entity_id": food_id})
                for key in ("rating", "servings"):
                    if key in entry:
                        food_values[key] = entry[key]


def _allowed_meal_participant_clauses(
    *,
    raw_message: str,
    family_id: str,
    requirements: tuple[CriticalEvidenceRequirement, ...],
    draft_type: str | None,
) -> tuple[str, ...]:
    clause_spans, action_indices = _resolve_action_clause_spans(
        current_message=raw_message,
        requirements=requirements,
    )

    def _strip_disallowed_colon(clause: str) -> str | None:
        if ":" not in clause and "：" not in clause:
            return clause
        colon_pos = min(
            (pos for sep in (":", "：") if (pos := clause.find(sep)) >= 0),
            default=-1,
        )
        if colon_pos >= 0:
            prefix_before_colon = clause[:colon_pos].strip()
            if not _ACTION_REQUEST_PREFIX_PATTERN.fullmatch(prefix_before_colon):
                return None
        return clause

    if len(clause_spans) <= 1:
        clause = clause_spans[0][0] if clause_spans else normalize_intent_text(raw_message)
        cleaned = _strip_disallowed_colon(clause)
        return (cleaned,) if cleaned else ()

    if not action_indices:
        return ()

    is_meal_log = draft_type == "meal_log" or any(
        req.matcher_key == "explicit_action" and str(req.expected_value) == "meal_log.simple_create"
        for req in requirements
    )
    allowed: list[str] = []
    if is_meal_log and len(action_indices) == 1:
        action_idx = action_indices[0]
        action_clause = clause_spans[action_idx][0]
        if action_idx > 0 and _is_pure_anaphoric_meal_log_clause(action_clause, family_id=family_id):
            prev_clause = clause_spans[action_idx - 1][0]
            if (
                ":" not in prev_clause
                and "：" not in prev_clause
                and not _INVENTORY_OR_SHOPPING_BACKGROUND_PATTERN.search(prev_clause)
            ):
                allowed.append(prev_clause)
    for idx in action_indices:
        cleaned = _strip_disallowed_colon(clause_spans[idx][0])
        if cleaned:
            allowed.append(cleaned)
    return tuple(allowed)


def participant_mentioned_in_message(
    current_message: str | None = None,
    *,
    display_name: str,
    raw_message: str | None = None,
    family_id: str = "",
    requirements: tuple[CriticalEvidenceRequirement, ...] = (),
    draft_type: str | None = "meal_log",
) -> bool:
    """Verify a non-actor meal participant is explicitly mentioned in the meal clause without exclusion."""
    source_text = raw_message if raw_message is not None else str(current_message or "")
    normalized_message = normalize_intent_text(source_text)
    if not normalized_message:
        return False
    if _PARTICIPANT_EXCLUSION_PATTERN.search(normalized_message):
        return False
    normalized_name = normalize_intent_text(display_name)
    if normalized_name:
        for match in re.finditer(re.escape(normalized_name), normalized_message):
            if _NEGATION_PREFIX_PATTERN.search(normalized_message[: match.start()]):
                return False
            if _PARTICIPANT_POST_NEGATION_PATTERN.match(normalized_message[match.end() :]):
                return False

    if requirements:
        allowed_clauses = _allowed_meal_participant_clauses(
            raw_message=source_text,
            family_id=family_id,
            requirements=requirements,
            draft_type=draft_type,
        )
    else:
        allowed_clauses = (normalized_message,)

    if not allowed_clauses:
        return False
    if _SOLO_PARTICIPANT_PATTERN.search(normalized_message):
        return False

    if normalized_name and any(normalized_name in clause for clause in allowed_clauses):
        return True
    return any(_COLLECTIVE_PARTICIPANT_PATTERN.search(clause) for clause in allowed_clauses)


def _trusted_tool_source(
    *,
    reference_id: str,
    family_id: str,
    versions: dict[str, int | str | None],
    values: dict[str, dict[str, Any]],
    allowed_draft_types: frozenset[str] | None = None,
    missing_names: frozenset[str] = frozenset(),
) -> dict[str, TrustedResolutionSource]:
    if not versions and not missing_names:
        return {}
    return {
        reference_id: TrustedResolutionSource(
            kind="tool_result",
            reference_id=reference_id,
            family_id=family_id,
            entity_versions=versions,
            entity_values=values,
            allowed_draft_types=allowed_draft_types,
            missing_names=missing_names,
        )
    }


def _artifact_facts(artifact: dict[str, Any]) -> tuple[dict[str, int | str | None], dict[str, dict[str, Any]]]:
    artifact_version = artifact.get("version") or artifact.get("draftVersion")
    payload = artifact.get("payload")
    if not isinstance(payload, dict):
        initial_values = artifact.get("initialValues")
        if isinstance(initial_values, dict):
            payload_candidates = [item for item in initial_values.values() if isinstance(item, dict)]
            payload = payload_candidates[0] if payload_candidates else None
    if not isinstance(payload, dict):
        return {}, {}
    versions: dict[str, int | str | None] = {}
    values: dict[str, dict[str, Any]] = {}

    def add(
        entity_id: Any,
        record: dict[str, Any],
        *,
        path_prefix: str | None = None,
        identity_path: str | None = None,
    ) -> None:
        normalized_id = str(entity_id or "").strip()
        if not normalized_id:
            return
        versions[normalized_id] = artifact_version
        path_facts = _allowlisted_path_facts(record, path_prefix=path_prefix) if path_prefix else {}
        if identity_path:
            path_facts[identity_path] = normalized_id
        values[normalized_id] = {
            **values.get(normalized_id, {}),
            **_allowlisted_facts(record, entity_id=normalized_id),
            **path_facts,
        }

    add(
        payload.get("targetId"),
        payload.get("payload") if isinstance(payload.get("payload"), dict) else payload,
        path_prefix="payload",
        identity_path="targetId",
    )
    for index, item in enumerate(payload.get("foods") or []):
        if isinstance(item, dict):
            add(
                item.get("foodId"),
                item,
                path_prefix=f"foods[{index}]",
                identity_path=f"foods[{index}].foodId",
            )
    for index, item in enumerate(payload.get("items") or []):
        if isinstance(item, dict):
            identity_key = next(
                (
                    key
                    for key in ("foodId", "ingredient_id", "ingredientId")
                    if item.get(key)
                ),
                None,
            )
            add(
                item.get(identity_key) if identity_key else None,
                item,
                path_prefix=f"items[{index}]",
                identity_path=f"items[{index}].{identity_key}" if identity_key else None,
            )
    nested_payload = payload.get("payload") if isinstance(payload.get("payload"), dict) else {}
    for index, item in enumerate(nested_payload.get("foodEntryRatings") or []):
        if isinstance(item, dict):
            add(
                item.get("id"),
                item,
                path_prefix=f"payload.foodEntryRatings[{index}]",
                identity_path=f"payload.foodEntryRatings[{index}].id",
            )
    for index, operation in enumerate(payload.get("operations") or []):
        if not isinstance(operation, dict):
            continue
        operation_payload = operation.get("payload") if isinstance(operation.get("payload"), dict) else {}
        operation_identity_key = next(
            (
                key
                for key in ("food_id", "foodId", "ingredient_id", "ingredientId")
                if operation_payload.get(key)
            ),
            None,
        )
        operation_target_id = operation.get("targetId")
        add(
            operation_target_id
            or (operation_payload.get(operation_identity_key) if operation_identity_key else None),
            operation_payload,
            path_prefix=f"operations[{index}].payload",
            identity_path=(
                f"operations[{index}].targetId"
                if operation_target_id
                else (
                    f"operations[{index}].payload.{operation_identity_key}"
                    if operation_identity_key
                    else None
                )
            ),
        )
    return versions, values


def _allowlisted_facts(record: dict[str, Any], *, entity_id: str) -> dict[str, Any]:
    facts: dict[str, Any] = {"entity_id": entity_id}
    aliases = {
        "quantity": ("quantity",),
        "unit": ("unit", "stockUnit"),
        "date": ("date",),
        "meal_type": ("mealType", "meal_type"),
        "rating": ("rating",),
        "servings": ("servings",),
        "boolean_direction": ("favorite", "done"),
        "text": ("title", "name", "foodName"),
    }
    for fact_key, record_keys in aliases.items():
        for record_key in record_keys:
            if record_key in record and record[record_key] is not None:
                facts[fact_key] = record[record_key]
                break
    return facts


def _allowlisted_path_facts(record: dict[str, Any], *, path_prefix: str) -> dict[str, Any]:
    facts: dict[str, Any] = {}
    for field_name in (
        "quantity",
        "unit",
        "date",
        "mealType",
        "rating",
        "servings",
        "favorite",
        "done",
        "title",
        "name",
    ):
        if field_name in record and record[field_name] is not None:
            facts[f"{path_prefix}.{field_name}"] = record[field_name]
    return facts


def _claimed_fields(record: dict[str, Any]) -> set[str]:
    return {str(item) for item in record.get("fields") or [] if isinstance(item, str)}


def _field_leaf(field: str) -> str:
    return field.rsplit(".", 1)[-1]


def _append_reason(reason_codes: list[str], reason: str) -> None:
    if reason not in reason_codes:
        reason_codes.append(reason)


def _normalize_unit(value: str) -> str:
    cleaned = value.strip().lower()
    return _UNIT_ALIASES.get(cleaned, cleaned)


def _extract_quantity_unit_pairs(text: str) -> list[tuple[Decimal, str, tuple[int, int]]]:
    pairs: list[tuple[Decimal, str, tuple[int, int]]] = []
    for match in _QUANTITY_UNIT_PAIR_PATTERN.finditer(text):
        parsed = _number_value(match.group("number"))
        if parsed is None:
            continue
        pairs.append((parsed, _normalize_unit(match.group("unit")), match.span()))
    return pairs


def _quantity_value(text: str) -> Decimal | None:
    matches = {quantity for quantity, _, _ in _extract_quantity_unit_pairs(text)}
    if not matches:
        matches = {
            parsed
            for match in _QUANTITY_VERB_NUMBER_PATTERN.finditer(text)
            if (parsed := _number_value(match.group("number"))) is not None
        }
    return next(iter(matches)) if len(matches) == 1 else None


def _number_value(text: str) -> Decimal | None:
    if re.fullmatch(r"[0-9]+(?:\.\d+)?", text):
        return Decimal(text)
    if text in {"半", "一半"}:
        return Decimal("0.5")
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    if text.endswith("半") and "半" not in text[:-1]:
        prefix = _number_value(text[:-1])
        return prefix + Decimal("0.5") if prefix is not None else None
    if "半" in text:
        return None
    if text == "十":
        return Decimal(10)
    if "十" in text:
        left, right = text.split("十", 1)
        if (left and left not in digits) or (right and right not in digits):
            return None
        return Decimal((digits.get(left, 1) * 10) + digits.get(right, 0))
    value = 0
    for character in text:
        digit = digits.get(character)
        if digit is None:
            return None
        value = value * 10 + digit
    return Decimal(value)


class _Unverifiable:
    pass


_UNVERIFIABLE = _Unverifiable()
