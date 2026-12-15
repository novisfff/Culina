import type { RecipeStep } from '../../api/types/recipe';
import type { CookingAssistantActionHandlers } from '../../components/recipes/cookingAssistantModel';
import { getRecipeStepSummary, getRecipeStepTitle } from '../../components/recipes/RecipeWorkspaceModel';

const MIN_TIMER_SECONDS = 1;
const MAX_TIMER_SECONDS = 180 * 60; // 180 minutes hard safety cap

const WAKE_WORD_PREFIX_RE = /^(?:[喂哎嗨嗯啊哦哈\s，,。、！？!?]*)(?:(?:小灶|小早|小照|小赵|小造){1,2})(?:[\s，,。、！？!?:：；;…~～-]*)/u;
// Single trailing wake-word syllable leaked by one-shot pre-roll (e.g. "灶，下一步" / "造下一步" / "到，倒计时").
const WAKE_TAIL_PUNCT_RE = /^(?:灶|造|早|照|赵|到|找)[\s，,。、！？!?:：；;…~～]+/u;
const WAKE_TAIL_DIRECT_RE = /^(?:灶|造|照|赵)(?=.{2,})/u;
const TRAILING_PUNCT_RE = /[\s，,。、！？!?:：；;…~～.-]+$/gu;
const LEADING_PUNCT_RE = /^[\s，,。、！？!?:：；;…~～.-]+/gu;

const QUESTION_GUARD_RE = /(?:怎么|为啥|为什么|什么|多少|多久|几成|几度|能用|代替|替代|可以吗|行不行|要不要|是不是|能不能|好不好|吗|呢|[？?])/u;
const NEGATION_GUARD_RE = /(?:不用|不要|别再?|取消|不需要|删掉|删除)/u;

// Valid spoken duration phrase anchored to the duration tokens only (supports decimals, hundreds, "一个半小时", "两分半", "1分30秒", "45秒").
const DURATION_EXPR_SRC = '(?:(?:半个?小时|[零〇一二两俩三四五六七八九十百\\d.]+(?:个半小时|个?小时半?))|(?:半分钟|[零〇一二两俩三四五六七八九十百\\d.]+(?:个半分钟|分钟?半?))|(?:[零〇一二两俩三四五六七八九十百\\d.]+秒钟?))+';
const ADD_TIMER_RE = new RegExp(`^(?:请|帮我)?(?:给?计时(?:器)?|倒计时|时间)?(?:再)?(?:加|延长|多加|增加)\\s*(${DURATION_EXPR_SRC})$`, 'u');
const SET_TIMER_RE = new RegExp(
  `^(?:请|帮我)?(?:(?:把|给)?计时(?:器)?(?:重新)?(?:设为|设成|调成|定为|改成)|(?:重新)?(?:设定|设置|设个?|定个?|来个?|开个?|开始)?(?:倒计时|定时|计时)(?:器)?(?:个|一下|设为|设成|定为|为)?)\\s*(${DURATION_EXPR_SRC})(?:的?(?:倒计时|定时|计时))?$`,
  'u',
);

const CHINESE_DIGITS: Record<string, number> = {
  零: 0,
  〇: 0,
  一: 1,
  二: 2,
  两: 2,
  俩: 2,
  三: 3,
  四: 4,
  五: 5,
  六: 6,
  七: 7,
  八: 8,
  九: 9,
};

export type CookingVoiceRouteContext = {
  currentStepIndex: number;
  stepCount: number;
  cookSteps: RecipeStep[];
  isPhoneViewport: boolean;
  activeTimerMode?: 'countup' | 'countdown';
};

export type CookingVoiceLocalActionKind =
  | 'next_step'
  | 'previous_step'
  | 'jump_step'
  | 'reread_step'
  | 'start_timer'
  | 'pause_timer'
  | 'reset_timer'
  | 'set_timer'
  | 'add_timer'
  | 'switch_tab_ingredients'
  | 'switch_tab_step'
  | 'stop_speaking'
  | 'pause_voice'
  | 'disable_voice';

export type CookingVoiceHighRiskKind =
  | 'finish_cooking'
  | 'reset_cook_session'
  | 'delete_timer'
  | 'open_shopping_dialog';

export type CookingVoiceRouteDecision =
  | {
      kind: 'empty_wake_only';
      cleanedText: '';
      toastText: string;
      speechText: string;
    }
  | {
      kind: 'local_action';
      action: CookingVoiceLocalActionKind;
      cleanedText: string;
      toastText: string;
      speechText: string;
      targetStepIndex?: number;
      timerSeconds?: number;
      /** Executes deterministic page state changes when applicable. */
      execute: (actions: CookingAssistantActionHandlers) => void;
    }
  | {
      kind: 'high_risk_guard';
      riskAction: CookingVoiceHighRiskKind;
      cleanedText: string;
      toastText: string;
      speechText: string;
    }
  | {
      kind: 'ai_fallback';
      cleanedText: string;
    };

export function stripWakeWordPrefix(raw: string): string {
  let cleaned = raw.trim().replace(LEADING_PUNCT_RE, '');
  // Strip up to 2 leading wake-word repetitions (e.g. pre-roll leftover).
  for (let pass = 0; pass < 2; pass += 1) {
    const next = cleaned.replace(WAKE_WORD_PREFIX_RE, '').trim();
    if (next === cleaned) break;
    cleaned = next;
  }
  cleaned = cleaned.replace(WAKE_TAIL_PUNCT_RE, '').replace(WAKE_TAIL_DIRECT_RE, '').trim();
  return cleaned.replace(LEADING_PUNCT_RE, '').replace(TRAILING_PUNCT_RE, '').trim();
}

export function parseChineseInteger(raw: string): number | null {
  const text = raw.trim();
  if (!text) return null;
  if (/^\d+$/.test(text)) {
    const parsed = Number.parseInt(text, 10);
    return Number.isSafeInteger(parsed) ? parsed : null;
  }

  let working = text;
  let total = 0;
  const hundredIndex = working.indexOf('百');
  if (hundredIndex !== -1) {
    const hundredsPart = working.slice(0, hundredIndex);
    const hundreds = hundredsPart === '' ? 1 : CHINESE_DIGITS[hundredsPart];
    if (hundreds === undefined) return null;
    total += hundreds * 100;
    working = working.slice(hundredIndex + 1);
    if (!working) return total;
    if (working.startsWith('零') || working.startsWith('〇')) {
      working = working.slice(1);
      if (!working) return total;
      if (working in CHINESE_DIGITS) {
        return total + CHINESE_DIGITS[working]!;
      }
    } else if (working in CHINESE_DIGITS) {
      // Spoken shorthand: "一百二" -> 120
      return total + CHINESE_DIGITS[working]! * 10;
    }
  }

  if (working in CHINESE_DIGITS) {
    return total + CHINESE_DIGITS[working]!;
  }
  if (working === '十') {
    return total + 10;
  }
  const tenIndex = working.indexOf('十');
  if (tenIndex !== -1) {
    const tensPart = working.slice(0, tenIndex);
    const onesPart = working.slice(tenIndex + 1);
    const tens = tensPart === '' ? 1 : CHINESE_DIGITS[tensPart];
    const ones = onesPart === '' ? 0 : CHINESE_DIGITS[onesPart];
    if (tens === undefined || ones === undefined) return null;
    return total + tens * 10 + ones;
  }
  return null;
}

function parseSpokenNumber(raw: string): number | null {
  const text = raw.trim();
  if (!text) return null;
  if (/^\d+(?:\.\d+)?$/.test(text)) {
    const parsed = Number.parseFloat(text);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return parseChineseInteger(text);
}

export function parseChineseDurationSeconds(raw: string): number | null {
  const text = raw.replace(/\s+/g, '');
  if (!text) return null;

  let remaining = text;
  let totalSeconds = 0;
  let matched = false;

  // 1. Hours: check "X个半小时" BEFORE "半小时" so "一个半小时" = 90min (not 30min).
  const hourHalfMatch = remaining.match(/([零〇一二两俩三四五六七八九十百\d]+)个半小时/);
  if (hourHalfMatch) {
    const hours = parseSpokenNumber(hourHalfMatch[1]!);
    if (hours === null || hours <= 0) return null;
    totalSeconds += Math.round(hours * 3600 + 1800);
    matched = true;
    remaining = remaining.replace(hourHalfMatch[0], '');
  } else {
    const hourMatch = remaining.match(/([零〇一二两俩三四五六七八九十百\d.]+)个?小时(半)?/);
    if (hourMatch) {
      const hours = parseSpokenNumber(hourMatch[1]!);
      if (hours === null || hours <= 0) return null;
      totalSeconds += Math.round(hours * 3600 + (hourMatch[2] ? 1800 : 0));
      matched = true;
      remaining = remaining.replace(hourMatch[0], '');
    } else if (/半个?小时/.test(remaining)) {
      totalSeconds += 1800;
      matched = true;
      remaining = remaining.replace(/半个?小时/, '');
    }
  }

  // 2. Minutes: check "X个半分钟" / "X分钟半" / "X.5分钟" BEFORE "半分钟".
  const minHalfMatch = remaining.match(/([零〇一二两俩三四五六七八九十百\d]+)个半分钟/);
  if (minHalfMatch) {
    const minutes = parseSpokenNumber(minHalfMatch[1]!);
    if (minutes === null || minutes <= 0) return null;
    totalSeconds += Math.round(minutes * 60 + 30);
    matched = true;
    remaining = remaining.replace(minHalfMatch[0], '');
  } else {
    const minuteMatch = remaining.match(/([零〇一二两俩三四五六七八九十百\d.]+)分(?:钟)?(半)?/);
    if (minuteMatch) {
      const minutes = parseSpokenNumber(minuteMatch[1]!);
      if (minutes === null || minutes < 0) return null;
      totalSeconds += Math.round(minutes * 60 + (minuteMatch[2] ? 30 : 0));
      matched = true;
      remaining = remaining.replace(minuteMatch[0], '');
    } else if (/半分钟/.test(remaining)) {
      totalSeconds += 30;
      matched = true;
      remaining = remaining.replace(/半分钟/, '');
    }
  }

  // 3. Seconds: supports decimals and hundreds (e.g. "一百二十秒").
  const secondMatch = remaining.match(/([零〇一二两俩三四五六七八九十百\d.]+)秒(?:钟)?/);
  if (secondMatch) {
    const seconds = parseSpokenNumber(secondMatch[1]!);
    if (seconds === null || seconds < 0) return null;
    totalSeconds += Math.round(seconds);
    matched = true;
  }

  if (!matched || totalSeconds < MIN_TIMER_SECONDS || totalSeconds > MAX_TIMER_SECONDS) {
    return null;
  }
  return totalSeconds;
}

function formatDurationChinese(seconds: number): string {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const rest = seconds % 60;
  const parts: string[] = [];
  if (hours > 0) parts.push(`${hours} 小时`);
  if (minutes > 0) parts.push(`${minutes} 分钟`);
  if (rest > 0) parts.push(`${rest} 秒`);
  return parts.join('') || `${seconds} 秒`;
}

function buildStepAnnouncement(steps: RecipeStep[], index: number, detailed: boolean): string {
  const step = steps[index];
  if (!step) return `第 ${index + 1} 步`;
  const title = getRecipeStepTitle(step, index);
  const summary = getRecipeStepSummary(step);
  if (!detailed) {
    return summary && summary !== title
      ? `第 ${index + 1} 步，${title}。${summary}`
      : `第 ${index + 1} 步，${title}`;
  }
  const parts = [`第 ${index + 1} 步，${title}。${step.text || summary}`];
  if (step.tip?.trim()) {
    parts.push(`小贴士：${step.tip.trim()}`);
  }
  return parts.join(' ');
}

function detectHighRiskAction(text: string): CookingVoiceHighRiskKind | null {
  if (/(?:做完了|结束烹饪|完成烹饪|退出做菜|退出烹饪)/.test(text)) {
    return 'finish_cooking';
  }
  if (/(?:重置做菜|重置烹饪|重置进度|重新开始做菜|重新开始烹饪)/.test(text)) {
    return 'reset_cook_session';
  }
  if (/(?:删除.*计时|删掉.*计时|移除.*计时|把.*计时.*删)/.test(text)) {
    return 'delete_timer';
  }
  if (/(?:加入购物清单|加到购物清单|去采购|采购缺的|缺的.*购物清单)/.test(text)) {
    return 'open_shopping_dialog';
  }
  return null;
}

export function routeCookingVoiceCommand(
  rawText: string,
  context: CookingVoiceRouteContext,
): CookingVoiceRouteDecision {
  // Capture trailing question mark BEFORE stripWakeWordPrefix trims punctuation.
  const rawAfterWake = rawText.trim().replace(LEADING_PUNCT_RE, '').replace(WAKE_WORD_PREFIX_RE, '').trim();
  const hasExplicitQuestionMark = /[？?]/.test(rawAfterWake);
  const cleaned = stripWakeWordPrefix(rawText);

  if (!cleaned || /^(?:在吗|在不在|你好|嗨|喂|哎)$/.test(cleaned)) {
    return {
      kind: 'empty_wake_only',
      cleanedText: '',
      toastText: '我在，请说指令',
      speechText: '我在，请说',
    };
  }

  // 1. Voice self-control commands always take priority.
  if (/^(?:请|帮我)?(?:停止播报|停一下|别念了|别说了|安静|闭嘴|取消播报)$/.test(cleaned)) {
    return {
      kind: 'local_action',
      action: 'stop_speaking',
      cleanedText: cleaned,
      toastText: '已停止播报',
      speechText: '',
      execute: () => undefined,
    };
  }
  if (/^(?:请|帮我)?(?:暂停语音|暂停唤醒|先关麦|静音|暂停监听)$/.test(cleaned)) {
    return {
      kind: 'local_action',
      action: 'pause_voice',
      cleanedText: cleaned,
      toastText: '免提唤醒已暂停',
      speechText: '',
      execute: () => undefined,
    };
  }
  if (/^(?:请|帮我)?(?:关闭语音|关闭唤醒|退出语音|关闭免提)$/.test(cleaned)) {
    return {
      kind: 'local_action',
      action: 'disable_voice',
      cleanedText: cleaned,
      toastText: '已关闭免提唤醒',
      speechText: '',
      execute: () => undefined,
    };
  }

  // 2. High-risk actions MUST NOT silently execute via voice.
  const highRisk = detectHighRiskAction(cleaned);
  if (highRisk) {
    return {
      kind: 'high_risk_guard',
      riskAction: highRisk,
      cleanedText: cleaned,
      toastText: '该操作需要点击屏幕确认',
      speechText: '这项操作需要点一下屏幕确认',
    };
  }

  // 3. Explicit reread-current-step commands (allowed before question guard).
  if (
    /^(?:请|帮我)?(?:重读|再念|再读|再说)(?:一遍|一下)?$/.test(cleaned)
    || /^(?:请|帮我)?(?:朗读|念一下|读一下)(?:这|当前)?一步$/.test(cleaned)
    || /^(?:这|当前)一步(?:是|做)什么$/.test(cleaned)
  ) {
    const speechText = buildStepAnnouncement(context.cookSteps, context.currentStepIndex, true);
    return {
      kind: 'local_action',
      action: 'reread_step',
      cleanedText: cleaned,
      toastText: `正在重读第 ${context.currentStepIndex + 1} 步`,
      speechText,
      execute: () => undefined,
    };
  }

  // 4. Question guard: any question mark or interrogative phrase routes to AI.
  if (hasExplicitQuestionMark || QUESTION_GUARD_RE.test(cleaned)) {
    return {
      kind: 'ai_fallback',
      cleanedText: cleaned,
    };
  }

  // 5. Step navigation fast commands.
  if (/^(?:好了|可以了|弄好了|请|帮我)?(?:到|切到|切换到|跳到|去|进入|继续)?(?:下[一1]?步|下[一1]?项)$/.test(cleaned)) {
    const nextIndex = context.currentStepIndex + 1;
    if (nextIndex >= context.stepCount) {
      return {
        kind: 'local_action',
        action: 'next_step',
        cleanedText: cleaned,
        toastText: '已经是最后一步，完成后请点击屏幕确认',
        speechText: '已经是最后一步了，完成后请点屏幕上的完成烹饪',
        execute: () => undefined,
      };
    }
    return {
      kind: 'local_action',
      action: 'next_step',
      cleanedText: cleaned,
      toastText: `已切到第 ${nextIndex + 1} 步`,
      speechText: buildStepAnnouncement(context.cookSteps, nextIndex, false),
      targetStepIndex: nextIndex,
      execute: (actions) => actions.goNextStep(),
    };
  }

  if (/^(?:请|帮我)?(?:回到|返回|退回|退到)?(?:上[一1]?步|前[一1]?步)$/.test(cleaned)) {
    const prevIndex = context.currentStepIndex - 1;
    if (prevIndex < 0) {
      return {
        kind: 'local_action',
        action: 'previous_step',
        cleanedText: cleaned,
        toastText: '已经是第一步',
        speechText: '已经是第一步了',
        execute: () => undefined,
      };
    }
    return {
      kind: 'local_action',
      action: 'previous_step',
      cleanedText: cleaned,
      toastText: `已回到第 ${prevIndex + 1} 步`,
      speechText: buildStepAnnouncement(context.cookSteps, prevIndex, false),
      targetStepIndex: prevIndex,
      execute: (actions) => actions.goPreviousStep(),
    };
  }

  const jumpMatch = cleaned.match(/^(?:请|帮我)?(?:跳到|跳至|回到|切到|切换到|看|去)?第\s*([零〇一二两俩三四五六七八九十\d]+)\s*步$/);
  if (jumpMatch) {
    const targetNumber = parseChineseInteger(jumpMatch[1]!);
    if (targetNumber !== null) {
      if (targetNumber < 1 || targetNumber > context.stepCount) {
        return {
          kind: 'local_action',
          action: 'jump_step',
          cleanedText: cleaned,
          toastText: `共 ${context.stepCount} 步，没有第 ${targetNumber} 步`,
          speechText: `这道菜一共 ${context.stepCount} 步，没有第 ${targetNumber} 步`,
          execute: () => undefined,
        };
      }
      const targetIndex = targetNumber - 1;
      return {
        kind: 'local_action',
        action: 'jump_step',
        cleanedText: cleaned,
        toastText: `已跳到第 ${targetNumber} 步`,
        speechText: buildStepAnnouncement(context.cookSteps, targetIndex, false),
        targetStepIndex: targetIndex,
        execute: (actions) => actions.jumpToStep(targetIndex),
      };
    }
  }

  // 6. Timer fast commands (check pause/reset/start first, reject negations, anchor duration clauses).
  if (/^(?:请|帮我)?(?:暂停|停一下|停止)(?:.*)?(?:计时(?:器)?|倒计时)$/.test(cleaned)) {
    return {
      kind: 'local_action',
      action: 'pause_timer',
      cleanedText: cleaned,
      toastText: '已暂停计时',
      speechText: '已暂停计时',
      execute: (actions) => actions.pauseTimer(),
    };
  }

  if (/^(?:请|帮我)?(?:重置|清零|归零)(?:.*)?(?:计时(?:器)?|倒计时)$/.test(cleaned)) {
    return {
      kind: 'local_action',
      action: 'reset_timer',
      cleanedText: cleaned,
      toastText: '已重置计时器',
      speechText: '已重置计时器',
      execute: (actions) => actions.resetTimer(),
    };
  }

  if (!NEGATION_GUARD_RE.test(cleaned)) {
    const compact = cleaned.replace(/\s+/g, '');
    const addMatch = compact.match(ADD_TIMER_RE);
    if (addMatch) {
      const seconds = parseChineseDurationSeconds(addMatch[1]!);
      if (seconds !== null) {
        if (context.activeTimerMode === 'countup') {
          return {
            kind: 'local_action',
            action: 'add_timer',
            cleanedText: cleaned,
            toastText: '当前为正计时模式，仅倒计时支持延长',
            speechText: '当前是正计时模式，请先说计时几分钟开启倒计时',
            execute: () => undefined,
          };
        }
        const label = formatDurationChinese(seconds);
        return {
          kind: 'local_action',
          action: 'add_timer',
          cleanedText: cleaned,
          toastText: `计时器已延长 ${label}`,
          speechText: `已延长 ${label}`,
          timerSeconds: seconds,
          execute: (actions) => actions.addTimerSeconds(undefined, seconds),
        };
      }
    }

    const setMatch = compact.match(SET_TIMER_RE);
    if (setMatch) {
      const seconds = parseChineseDurationSeconds(setMatch[1]!);
      if (seconds !== null) {
        const label = formatDurationChinese(seconds);
        return {
          kind: 'local_action',
          action: 'set_timer',
          cleanedText: cleaned,
          toastText: `已开始倒计时 ${label}`,
          speechText: `好的，开始计时 ${label}`,
          timerSeconds: seconds,
          execute: (actions) => {
            actions.setTimer(undefined, seconds);
            actions.startTimer();
          },
        };
      }
    }

    if (/^(?:请|帮我)?(?:开始|启动|继续|打开)计时(?:器)?$/.test(cleaned)) {
      return {
        kind: 'local_action',
        action: 'start_timer',
        cleanedText: cleaned,
        toastText: '已开始计时',
        speechText: '已开始计时',
        execute: (actions) => actions.startTimer(),
      };
    }
  }

  // 7. Mobile/sidebar view switching.
  if (/^(?:请|帮我)?(?:看看|看一下|查看|切到|切换到|打开)?(?:食材|用料|配料)(?:清单)?$/.test(cleaned)) {
    return {
      kind: 'local_action',
      action: 'switch_tab_ingredients',
      cleanedText: cleaned,
      toastText: '已切换到用料清单',
      speechText: '',
      execute: (actions) => actions.switchTab('ingredients'),
    };
  }

  if (/^(?:请|帮我)?(?:回到|返回|看看|看一下|切到|切换到)?(?:步骤|做法)$/.test(cleaned)) {
    return {
      kind: 'local_action',
      action: 'switch_tab_step',
      cleanedText: cleaned,
      toastText: '已回到当前步骤',
      speechText: '',
      execute: (actions) => actions.switchTab('step'),
    };
  }

  // 8. Free-form cooking questions fall back to existing cooking_assistant AI stream.
  return {
    kind: 'ai_fallback',
    cleanedText: cleaned,
  };
}
