from __future__ import annotations
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import re
import sys
import unicodedata
from typing import Any

from app.services.ai_auto_execution.policy_types import (
    CriticalEvidenceRequirement,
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

_MEAL_LOG_ACTION_PHRASES = (
    "记录这餐",
    "记录一下",
    "记下这餐",
    "记一笔",
    "记一餐",
    "记一顿",
    "新增餐食记录",
    "添加餐食记录",
)

_MEAL_PLAN_ACTION_PHRASES = (
    "安排到计划",
    "安排到安排",
    "加入计划",
    "加到计划",
    "添加到计划",
    "加入安排",
    "加到安排",
    "添加到安排",
    "制定计划",
    "安排这餐",
)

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

_ITEM_TRAILING_BOUNDARY = (
    r"(?:\s*(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)"
    r"(?:购物|待买)?清单(?:里|中)?)?\s*(?:吧|啊|呀)?\s*[。.!！?？)）]*$"
)

_ITEM_ENTITY_TO_QTY_CONNECTOR = (
    r"(?:\s*(?:再|多|各)?\s*(?:买|购买|要|来|添加|加入|加进|记到|录入|补货|补|改成|调整为|改为|数量改为|数量调为)?)?\s*"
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

_RATING_END_PUNCT = r"\s，,。；;！!？?、)）\"”'’~～"

_RATING_BOUNDARY_AFTER = (
    rf"(?=$|[{_RATING_END_PUNCT}]|"
    rf"(?:(?:了|过)(?:吧|啊|呀|哦|哈|呢)?|(?:吧|啊|呀|哦|哈|呢))(?=$|[{_RATING_END_PUNCT}]))"
)

_RATING_TOKEN_BOUNDARY_AFTER = (
    rf"(?=$|[{_RATING_END_PUNCT}]|还是|或者|或|和|跟|与|到|至|"
    rf"(?:(?:了|过)(?:吧|啊|呀|哦|哈|呢)?|(?:吧|啊|呀|哦|哈|呢))(?=$|[{_RATING_END_PUNCT}]))"
)

_RATING_TOKEN_PATTERN = re.compile(
    rf"(?<![0-9.+\-＋－﹣−])(?P<number>[0-9]+(?:\.[0-9]+)?)"
    rf"(?![0-9.+\-＋－﹣−])\s*分{_RATING_TOKEN_BOUNDARY_AFTER}"
)

_RATING_ACTION_PATTERN = re.compile(
    rf"(?:打分(?:为)?|评分(?:为)?|评为|打|(?:评|给)(?=\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER}))"
)

_RATING_POSITIVE_POLARITY_PATTERN = (
    rf"(?:打分(?:为)?|评分(?:为)?|评为|打|给|评)\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER}"
)

_RATING_DOUBLE_OBJECT_POLARITY_PATTERN = (
    rf"给[^，,。；;:：\r\n]{{1,20}}\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER}"
)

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
    r"不用买了|不用了|不需要了|别记了|不要记了|不记了|不用记了|都不记|别安排了|不要安排了|不用安排了|别收藏了|不要收藏了|不收藏了|"
    r"别打了|不要打了|不打了|不用打了|都不打|别给了|不要给了|不给了|不用给了|都不给|别评了|不要评了|不评了|别改了|不要改了|不改了|别调了|不要调了|别恢复了|不要恢复了|"
    r"别删了|不要删了|不删了|别划了|不要划了|不划了|别勾了|不要勾了|不勾了|"
    r"别跳了|不要跳了|不跳了|别挪了|不要挪了|不挪了|别换了|不要换了|"
    r"不是这顿|不是这餐|不是这个|不是这道菜|不是这条|不是这项|搞错了|弄错了|"
    r"(?:^|[，,。；;！!\r\n])\s*(?:那|还是|先|就|都)?(?:取消|放弃|不要|不用|不对|不改|不记|不打|不给|别给|不评|不买|不加|不删|不安排)(?:了|吧|啦|啊|呀)?\s*(?:$|[，,。；;！!\r\n])|"
    r"(?:^|[，,。；;！!\r\n])\s*(?:那|还是|先|就|都)?取消吧|撤回吧|作罢"
)

_ACTION_STATE_DESCRIPTION_BASE_PATTERN = re.compile(
    r"已经|早已|本来就|原本就|目前|当前|早就|仍然|依然|"
    r"上次|平时|一般|每次|通常|经常|以前|过去|"
    r"现在(?:是|已经|还|仍|处于)|"
    r"还没|还未|没有|没\s*(?:把|将|给|打|评|吃|喝|收藏|买|购买|打分|评分|安排|记录|记|录入|改|修改|调整|恢复)|忘了|忘记|差点忘"
)

_RECENT_TEMPORAL_TOKEN_PATTERN = re.compile(r"刚刚|刚才")

_RECENT_MEAL_EVENT_MODIFIER_PATTERN = re.compile(
    r"(?:刚刚|刚才)\s*(?:(?:(?:早餐|早饭|早上|午餐|午饭|中午|晚餐|晚饭|晚上|夜宵|加餐|下午茶)\s*)?(?:吃(?:了|过|完|掉)?|喝(?:了|过|完|掉)?)|(?:这|那)(?:顿|餐)|"
    r"的(?:早餐|早饭|午餐|午饭|晚餐|晚饭|夜宵|加餐|下午茶|饭|餐|菜|那顿|这顿|那餐|这餐))"
)

_ACTION_STATE_DESCRIPTION_PATTERN = re.compile(
    r"已经|早已|本来就|原本就|目前|当前|刚刚|刚才|早就|仍然|依然|"
    r"上次|平时|一般|每次|通常|经常|以前|过去|"
    r"现在(?:是|已经|还|仍|处于)|"
    r"还没|还未|没有|没\s*(?:把|将|给|打|评|收藏|买|购买|打分|评分|安排|记录|记|录入|改|修改|调整|恢复)|忘了|忘记|差点忘"
)

_COMPLETED_ACTION_DESCRIPTION_PATTERN = re.compile(
    r"^(?:(?:收藏|取消收藏|买|购买|记录|记下|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|录入|安排|制定|修改|调整|恢复|"
    r"取消完成|重新加入|划掉|勾掉|勾选|标记完成|设为完成|删除|删掉|移除|移出|去掉|跳过|略过|挪到|换到|换成|取消计划)|"
    rf"给.{{0,24}}(?:打|评|给\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER})|"
    rf"给\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER}|"
    r"(?:取消|清除|删除|去掉).{0,12}(?:评分|打分)|"
    r"(?:评分|打分).{0,8}(?:清空|取消|删除))"
    r".{0,32}(?:了|过|着)(?:吧|啊|呀)?$"
)

# Non-^-anchored completed-aspect guard inside the matched action clause so
# entity-first statements like "西红柿炒蛋收藏了", "番茄炒蛋收藏好了",
# "番茄炒蛋打5分了", "给番茄炒蛋打了5分", "昨天在盒马买2盒牛奶花了30元",
# "明天晚餐安排番茄炒蛋了！" always fail closed.
_COMPLETED_ACTION_IN_CLAUSE_PATTERN = re.compile(
    r"(?:收藏|取消收藏|移出收藏)(?:好了|完了|起来\s*(?:了|过)|\s*(?:了|过|着))(?:吧|啊|呀)?|"
    r"(?:买了|买过|购买了|购买过|加入了|添加到了|加到了|加进了|放进了|放到了|记到了|记进了|录入了|录入过|花了|花费了|付了)|"
    r"昨天.{0,12}(?:买|购买)|"
    r"(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)(?:购物|待买)?清单(?:里|中)?\s*(?:了|过)|"
    r"(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)[^，,。；;！!]{0,16}(?:安排|计划|菜单)(?:里|中)?\s*(?:了|过)|"
    r"(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)[^，,。；;！!]{0,16}(?:餐食|用餐)?记录(?:里|中)?\s*(?:了|过)|"
    r"(?:买|购买)[^，,。；;！!]{1,18}(?:了|过)(?:吧|啊|呀)?$|"
    r"(?:记录了|记录过|记下了|记过了|记下来了|记录下来了|记(?:了|过)一?(?:餐|顿)|(?:记一笔|记一下|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|记录一下|记下来|记录下来)\s*(?:了|过))|"
    r"(?:记一(?:餐|顿)|记餐(?![费补饮具标厅桌]))[^，,。；;！!]{0,24}(?:了|过)(?:吧|啊|呀)?$|"
    r"(?:录入)[^，,。；;！!]{1,24}(?:了|过)(?:吧|啊|呀)?$|"
    r"(?:安排(?:好了|完了|了|过)|制定(?:好了|完了|了|过))|"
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
    rf"(?:打|给|评为|评分(?:为)?|评)\s*[0-5](?:\.[0-9]+)?\s*分\s*(?:了|过)(?=$|[{_RATING_END_PUNCT}]|(?:吧|啊|呀|哦|哈|呢)(?=$|[{_RATING_END_PUNCT}]))|"
    rf"(?:打了|给了|评了|评分了|评为了)\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER}|"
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

def _concrete_item_scope(field: str) -> str | None:
    match = re.search(r"^(.*?\[\d+\])(?:\.|$)", field)
    return match.group(1) if match is not None else None

_FAVORITE_IMPERATIVE_PATTERNS: tuple[str, ...] = (
    r"收藏",
    r"(?:取消|不要|别|不再|不)\s*收藏",
    r"移出收藏",
    r"从.{0,8}收藏.{0,8}移出",
    r"(?:把|将)[^，,。；;:：！!\r\n]{1,24}(?:收藏|移出收藏)",
    r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:收藏(?:一下|起来)?|加入收藏|添加到收藏|取消收藏|移出收藏|不要收藏|别收藏|不再收藏)",
)

_RATING_IMPERATIVE_PATTERNS: tuple[str, ...] = (
    rf"给[^\s，,。；;:：！!想没不别]{{1,20}}\s*(?:打分|评分(?:为)?|评为|(?:打|评|给)\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER})",
    r"(?:打分|评分(?:为)?|评为)",
    rf"[^\s，,。；;:：！!想没不别]{{0,20}}\s*(?:打|给|评分(?:为)?|评为|评)\s*[0-5](?:\.[0-9]+)?\s*分{_RATING_BOUNDARY_AFTER}",
    *_RATING_CANCELLATION_PATTERNS,
    r"(?:把|将)?[^\s，,。；;:：！!想没不别]{1,20}\s*(?:取消|清除|删除|去掉).{0,12}(?:评分|打分)",
    r"(?:把|将)?[^\s，,。；;:：！!想没不别]{1,20}\s*(?:评分|打分).{0,8}(?:清空|取消|删除)",
)

_POSITIVE_ACTION_SPECS: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = {
    "meal_log.simple_create": (
        (
            r"(?:记录|记下|记一笔|记一下|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|添加餐食记录|新增餐食记录|录入(?:餐食|用餐)?(?:记录)?|记到(?:餐食|用餐)?记录(?:里|中)?|记进(?:餐食|用餐)?记录(?:里|中)?)",
            r"(?:把|将|给)[^，,。；;:：！!\r\n]{1,24}(?:记录下来|记下来|记下|记一下|记一笔|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|记到(?:餐食|用餐)?记录(?:里|中)?|记进(?:餐食|用餐)?记录(?:里|中)?|添加到(?:餐食|用餐)?记录(?:里|中)?|录入(?:餐食|用餐)?记录(?:里|中)?)",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:记录一下|记一下|记一笔|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|记录下来|记下来|记到(?:餐食|用餐)?记录(?:里|中)?|记进(?:餐食|用餐)?记录(?:里|中)?)",
        ),
        (
            *(re.escape(phrase) for phrase in _MEAL_LOG_ACTION_PHRASES),
            r"(?:记录|记下|记一笔|记一下|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|录入(?:餐食|用餐)?(?:记录)?|记到(?:餐食|用餐)?记录(?:里|中)?|记进(?:餐食|用餐)?记录(?:里|中)?)",
            r"(?:把|将|给).{1,24}(?:记录下来|记下来|记下|记一下|记一笔|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|记到(?:餐食|用餐)?记录(?:里|中)?|记进(?:餐食|用餐)?记录(?:里|中)?|录入(?:餐食|用餐)?记录(?:里|中)?)",
        ),
        (
            r"(?:取消|撤销|删除)(?:餐食|用餐)?记录",
            r"(?:不要|别|无需|不用|停止|放弃|不再)\s*(?:记录|记下|记一笔|记一下|记一(?:餐|顿)|记餐(?![费补饮具标厅桌])|录入|记到|记进)",
        ),
    ),
    "meal_plan.simple_create": (
        (
            r"(?:安排|制定)",
            r"(?:把|将|给)[^，,。；;:：！!\r\n]{1,24}(?:安排到(?:计划|安排)|安排到|安排在|加入(?:餐食|菜单)?(?:计划|安排)|加到(?:餐食|菜单)?(?:计划|安排)|加进(?:餐食|菜单)?(?:计划|安排)|添加到(?:餐食|菜单)?(?:计划|安排)|记到(?:餐食|菜单)?(?:计划|安排)|记进(?:餐食|菜单)?(?:计划|安排)|录入(?:餐食|菜单)?(?:计划|安排)|(?:加到|加入|加进|添加到|放到|放进|记到|记进|录入)[^，,。；;:：！!\r\n]{0,16}(?:安排|计划|菜单)(?:里|中)?)",
            rf"(?:给)?(?:{_PLAN_TIME_PREFIX_SOURCE}\s*{_PLAN_MEAL_PREFIX_SOURCE}?|{_PLAN_MEAL_PREFIX_SOURCE})\s*(?:安排|制定|录入|(?:加入|加到|加进|添加到|放到|放进|记到|记进)(?:餐食|菜单)?(?:计划|安排)|(?:把|将)[^，,。；;:：！!\r\n]{{1,20}}(?:安排|加入|加到|加进|添加到|放到|放进|记到|记进|录入))",
            r"(?:还要|顺便|一并|也)?(?:加入|加到|加进|添加到|放到|放进|记到|记进|录入)[^，,。；;:：！!\r\n]{0,16}(?:餐食|菜单)?(?:安排|计划|菜单)(?:里|中)?",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:安排到(?:计划|安排)|(?:加入|加到|加进|添加到|放到|放进|记到|记进|录入)[^，,。；;:：！!\r\n]{0,16}(?:安排|计划|菜单)(?:里|中)?)",
        ),
        (
            *(re.escape(phrase) for phrase in _MEAL_PLAN_ACTION_PHRASES),
            r"(?:安排|制定)",
            r"(?:加入|加到|加进|添加到|放到|放进|记到|记进|录入)[^，,。；;:：！!\r\n]{0,16}(?:安排|计划|菜单)(?:里|中)?",
        ),
        (
            r"(?:取消|撤销)(?:安排|计划)",
            r"(?:不要|别|无需|不用|停止|放弃|不再)\s*(?:安排|制定|加入(?:餐食|菜单)?(?:计划|安排)|加到(?:餐食|菜单)?(?:计划|安排)|加进(?:餐食|菜单)?(?:计划|安排)|添加到(?:餐食|菜单)?(?:计划|安排)|记到(?:餐食|菜单)?(?:计划|安排)|记进(?:餐食|菜单)?(?:计划|安排)|录入(?:餐食|菜单)?(?:计划|安排)|(?:放到|放进|加进|记到|记进)[^，,。；;:：！!\r\n]{0,12}(?:安排|计划|菜单))",
        ),
    ),
    "shopping_list.create": (
        (
            r"(?:再|多)?(?:买|购买|(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)(?:购物|待买)?清单(?:里|中)?(?:吧|啊|呀)?)",
            r"(?:把|将|给)[^，,。；;:：！!\r\n]{1,24}(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)(?:购物|待买)?清单(?:里|中)?(?:吧|啊|呀)?",
            r"[^\s，,。；;:：！!想没不]{1,20}\s*(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)(?:购物|待买)?清单(?:里|中)?(?:吧|啊|呀)?",
            rf"[^\s，,。；;:：！!想没不]{{1,12}}\s*(?:买|购买)\s*(?:{_NUMBER_TOKEN_SOURCE})",
        ),
        (
            r"(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)(?:购物|待买)?清单(?:里|中)?",
            r"购买",
            r"买",
        ),
        (r"(?:取消|撤销)(?:购买|买|(?:加入|添加到|加到|加进|放进|放到|记到|记进|录入)(?:购物|待买)?清单(?:里|中)?)",),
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

def _strip_trailing_sentence_punct(text: str) -> str:
    return text.rstrip("。.!！ ")

def _spans_overlap(left: tuple[int, int], right: tuple[int, int]) -> bool:
    return left[0] < right[1] and right[0] < left[1]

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
    pkg = sys.modules.get("app.services.ai_auto_execution.intent_evidence")
    resolve_today = getattr(pkg, "today_for_family", today_for_family) if pkg is not None else today_for_family
    today = resolve_today(family_id)
    if "大后天" in quote:
        candidates.add((today + timedelta(days=3)).isoformat())
    if re.search(r"(?<!大)后天", quote):
        candidates.add((today + timedelta(days=2)).isoformat())
    if any(token in quote for token in ("明天", "明早", "明午", "明晚")):
        candidates.add((today + timedelta(days=1)).isoformat())
    if any(token in quote for token in ("昨天", "昨早", "昨午", "昨晚")):
        candidates.add((today - timedelta(days=1)).isoformat())
    if any(token in quote for token in ("今天", "今日", "今早", "今午", "今晚")) or _RECENT_MEAL_EVENT_MODIFIER_PATTERN.search(quote):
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

_FIELD_KEY_ALIASES: tuple[tuple[str, str], ...] = (
    ("ingredientId", "ingredient_id"),
    ("foodId", "food_id"),
)


def _expand_field_aliases(field: str) -> tuple[str, ...]:
    variants = [field]
    for camel, snake in _FIELD_KEY_ALIASES:
        if field == camel or field.endswith(f".{camel}"):
            variants.append(field[: -len(camel)] + snake)
        elif field == snake or field.endswith(f".{snake}"):
            variants.append(field[: -len(snake)] + camel)
    return tuple(dict.fromkeys(variants))


def _claimed_fields(record: dict[str, Any]) -> set[str]:
    expanded: set[str] = set()
    for item in record.get("fields") or []:
        if isinstance(item, str) and item:
            expanded.update(_expand_field_aliases(item))
    return expanded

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
