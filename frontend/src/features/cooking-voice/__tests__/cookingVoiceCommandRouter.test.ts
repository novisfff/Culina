import { describe, expect, it, vi } from 'vitest';
import type { RecipeStep } from '../../../api/types/recipe';
import type { CookingAssistantActionHandlers } from '../../../components/recipes/cookingAssistantModel';
import {
  parseChineseDurationSeconds,
  parseChineseInteger,
  routeCookingVoiceCommand,
  stripWakeWordPrefix,
} from '../cookingVoiceCommandRouter';

const STEPS: RecipeStep[] = [
  { id: 's1', title: '备菜切丝', text: '把青椒和土豆切细丝，泡水去淀粉。', tip: '切均匀受热更快' },
  { id: 's2', title: '热锅滑油', text: '锅热倒油，下葱姜蒜爆香。', estimated_minutes: 2 },
  { id: 's3', title: '大火快炒', text: '放入土豆丝大火翻炒两分钟，加醋出锅。', estimated_minutes: 3 },
];

function createMockActions(): CookingAssistantActionHandlers {
  return {
    goNextStep: vi.fn(),
    goPreviousStep: vi.fn(),
    jumpToStep: vi.fn(),
    switchTab: vi.fn(),
    startTimer: vi.fn(),
    pauseTimer: vi.fn(),
    resetTimer: vi.fn(),
    addTimerSeconds: vi.fn(),
    setTimer: vi.fn(),
    resetCookSession: vi.fn(),
    deleteTimer: vi.fn(),
    finishCooking: vi.fn(),
    openShoppingDialog: vi.fn(),
  };
}

const BASE_CTX = {
  currentStepIndex: 1,
  stepCount: STEPS.length,
  cookSteps: STEPS,
  isPhoneViewport: true,
};

describe('cookingVoiceCommandRouter helpers', () => {
  it('strips wake word prefixes and common homophone fragments cleanly', () => {
    expect(stripWakeWordPrefix('小灶小灶，下一步')).toBe('下一步');
    expect(stripWakeWordPrefix('小早小早 帮我计时五分钟。')).toBe('帮我计时五分钟');
    expect(stripWakeWordPrefix('喂，小照，油烧到几成热？')).toBe('油烧到几成热');
    expect(stripWakeWordPrefix('灶，倒计时三分钟')).toBe('倒计时三分钟');
    expect(stripWakeWordPrefix('造下一步')).toBe('下一步');
    expect(stripWakeWordPrefix('到，这一步火候怎么判断')).toBe('这一步火候怎么判断');
    // Ordinary sentences starting with 早/到 must NOT be corrupted
    expect(stripWakeWordPrefix('早上吃什么')).toBe('早上吃什么');
    expect(stripWakeWordPrefix('到锅里煮多久')).toBe('到锅里煮多久');
    expect(stripWakeWordPrefix('小灶小灶')).toBe('');
  });

  it('parses Chinese and Arabic integers', () => {
    expect(parseChineseInteger('1')).toBe(1);
    expect(parseChineseInteger('一')).toBe(1);
    expect(parseChineseInteger('两')).toBe(2);
    expect(parseChineseInteger('十')).toBe(10);
    expect(parseChineseInteger('十二')).toBe(12);
    expect(parseChineseInteger('二十三')).toBe(23);
    expect(parseChineseInteger('无效')).toBeNull();
  });

  it('parses spoken Chinese durations including decimals, hundreds, and X个半小时 within [1s, 180min]', () => {
    expect(parseChineseDurationSeconds('计时五分钟')).toBe(300);
    expect(parseChineseDurationSeconds('倒计时两分半')).toBe(150);
    expect(parseChineseDurationSeconds('定时 1 分 30 秒')).toBe(90);
    expect(parseChineseDurationSeconds('半分钟')).toBe(30);
    expect(parseChineseDurationSeconds('45秒')).toBe(45);
    expect(parseChineseDurationSeconds('一小时二十分钟')).toBe(4800);
    expect(parseChineseDurationSeconds('半小时')).toBe(1800);
    expect(parseChineseDurationSeconds('一个半小时')).toBe(5400);
    expect(parseChineseDurationSeconds('两个半小时')).toBe(9000);
    expect(parseChineseDurationSeconds('1.5分钟')).toBe(90);
    expect(parseChineseDurationSeconds('0.5分钟')).toBe(30);
    expect(parseChineseDurationSeconds('一百二十秒')).toBe(120);
    expect(parseChineseDurationSeconds('五小时')).toBeNull(); // > 180min rejected
    expect(parseChineseDurationSeconds('0秒')).toBeNull();
  });
});

describe('routeCookingVoiceCommand', () => {
  it('detects empty wake-word-only utterance without calling AI', () => {
    const decision = routeCookingVoiceCommand('小灶小灶', BASE_CTX);
    expect(decision.kind).toBe('empty_wake_only');
    if (decision.kind === 'empty_wake_only') {
      expect(decision.speechText).toContain('我在');
    }
  });

  it('routes deterministic step navigation commands and enforces step boundaries', () => {
    const actions = createMockActions();
    const next = routeCookingVoiceCommand('小灶小灶，好了下一步', BASE_CTX);
    expect(next.kind).toBe('local_action');
    if (next.kind === 'local_action') {
      expect(next.action).toBe('next_step');
      next.execute(actions);
      expect(actions.goNextStep).toHaveBeenCalledTimes(1);
      expect(next.speechText).toContain('第 3 步');
      expect(next.speechText).toContain('大火快炒');
    }

    const nextNatural = routeCookingVoiceCommand('到下一步。', BASE_CTX);
    expect(nextNatural.kind).toBe('local_action');
    if (nextNatural.kind === 'local_action') {
      expect(nextNatural.action).toBe('next_step');
    }

    const nextCut = routeCookingVoiceCommand('切到下一步', BASE_CTX);
    expect(nextCut.kind).toBe('local_action');
    if (nextCut.kind === 'local_action') {
      expect(nextCut.action).toBe('next_step');
    }

    // Last step must NOT trigger silent goNextStep/finish dialog.
    const nextAtEnd = routeCookingVoiceCommand('下一步', { ...BASE_CTX, currentStepIndex: 2 });
    expect(nextAtEnd.kind).toBe('local_action');
    if (nextAtEnd.kind === 'local_action') {
      nextAtEnd.execute(actions);
      expect(actions.goNextStep).toHaveBeenCalledTimes(1); // unchanged
      expect(nextAtEnd.speechText).toContain('最后一步');
    }

    const prev = routeCookingVoiceCommand('回到上一步', BASE_CTX);
    expect(prev.kind).toBe('local_action');
    if (prev.kind === 'local_action') {
      prev.execute(actions);
      expect(actions.goPreviousStep).toHaveBeenCalledTimes(1);
    }

    const jump = routeCookingVoiceCommand('跳到第一步', BASE_CTX);
    expect(jump.kind).toBe('local_action');
    if (jump.kind === 'local_action') {
      jump.execute(actions);
      expect(actions.jumpToStep).toHaveBeenCalledWith(0);
    }

    const outOfBounds = routeCookingVoiceCommand('跳到第 9 步', BASE_CTX);
    expect(outOfBounds.kind).toBe('local_action');
    if (outOfBounds.kind === 'local_action') {
      outOfBounds.execute(actions);
      expect(actions.jumpToStep).toHaveBeenCalledTimes(1); // unchanged
      expect(outOfBounds.speechText).toContain('一共 3 步');
    }
  });

  it('routes reread current step directly to TTS without LLM', () => {
    const decision = routeCookingVoiceCommand('再念一遍', { ...BASE_CTX, currentStepIndex: 0 });
    expect(decision.kind).toBe('local_action');
    if (decision.kind === 'local_action') {
      expect(decision.action).toBe('reread_step');
      expect(decision.speechText).toContain('备菜切丝');
      expect(decision.speechText).toContain('切均匀受热更快');
    }
  });

  it('routes timer set, add, start, pause, and reset commands deterministically', () => {
    const actions = createMockActions();

    const setTimer = routeCookingVoiceCommand('小灶小灶，帮我计时五分钟', BASE_CTX);
    expect(setTimer.kind).toBe('local_action');
    if (setTimer.kind === 'local_action') {
      expect(setTimer.action).toBe('set_timer');
      expect(setTimer.timerSeconds).toBe(300);
      setTimer.execute(actions);
      expect(actions.setTimer).toHaveBeenCalledWith(undefined, 300);
      expect(actions.startTimer).toHaveBeenCalledTimes(1);
    }

    const addTimer = routeCookingVoiceCommand('再加 30 秒', BASE_CTX);
    expect(addTimer.kind).toBe('local_action');
    if (addTimer.kind === 'local_action') {
      expect(addTimer.action).toBe('add_timer');
      addTimer.execute(actions);
      expect(actions.addTimerSeconds).toHaveBeenCalledWith(undefined, 30);
    }

    const pause = routeCookingVoiceCommand('暂停计时', BASE_CTX);
    expect(pause.kind).toBe('local_action');
    if (pause.kind === 'local_action') {
      pause.execute(actions);
      expect(actions.pauseTimer).toHaveBeenCalledTimes(1);
    }

    const reset = routeCookingVoiceCommand('重置计时器', BASE_CTX);
    expect(reset.kind).toBe('local_action');
    if (reset.kind === 'local_action') {
      reset.execute(actions);
      expect(actions.resetTimer).toHaveBeenCalledTimes(1);
    }
  });

  it('routes mobile view switch and voice self-control commands', () => {
    const actions = createMockActions();

    const ing = routeCookingVoiceCommand('看看用料', BASE_CTX);
    expect(ing.kind).toBe('local_action');
    if (ing.kind === 'local_action') {
      ing.execute(actions);
      expect(actions.switchTab).toHaveBeenCalledWith('ingredients');
    }

    const stop = routeCookingVoiceCommand('别念了', BASE_CTX);
    expect(stop.kind).toBe('local_action');
    if (stop.kind === 'local_action') {
      expect(stop.action).toBe('stop_speaking');
    }

    const pauseVoice = routeCookingVoiceCommand('先关麦', BASE_CTX);
    expect(pauseVoice.kind).toBe('local_action');
    if (pauseVoice.kind === 'local_action') {
      expect(pauseVoice.action).toBe('pause_voice');
    }
  });

  it('blocks high-risk cooking actions from silent execution', () => {
    const finish = routeCookingVoiceCommand('小灶小灶，我做完了', BASE_CTX);
    expect(finish.kind).toBe('high_risk_guard');
    if (finish.kind === 'high_risk_guard') {
      expect(finish.riskAction).toBe('finish_cooking');
    }

    const resetSession = routeCookingVoiceCommand('重置做菜进度', BASE_CTX);
    expect(resetSession.kind).toBe('high_risk_guard');
    if (resetSession.kind === 'high_risk_guard') {
      expect(resetSession.riskAction).toBe('reset_cook_session');
    }

    const delTimer = routeCookingVoiceCommand('删除计时器', BASE_CTX);
    expect(delTimer.kind).toBe('high_risk_guard');
    if (delTimer.kind === 'high_risk_guard') {
      expect(delTimer.riskAction).toBe('delete_timer');
    }

    const shop = routeCookingVoiceCommand('把缺的加入购物清单', BASE_CTX);
    expect(shop.kind).toBe('high_risk_guard');
    if (shop.kind === 'high_risk_guard') {
      expect(shop.riskAction).toBe('open_shopping_dialog');
    }
  });

  it('sends question-phrased prompts to AI fallback instead of falsely executing local commands', () => {
    expect(routeCookingVoiceCommand('下一步要先准备什么？', BASE_CTX)).toEqual({
      kind: 'ai_fallback',
      cleanedText: '下一步要先准备什么',
    });
    expect(routeCookingVoiceCommand('这一步做到什么程度？', BASE_CTX)).toEqual({
      kind: 'ai_fallback',
      cleanedText: '这一步做到什么程度',
    });
    expect(routeCookingVoiceCommand('油烧到几成热？', BASE_CTX)).toEqual({
      kind: 'ai_fallback',
      cleanedText: '油烧到几成热',
    });
    expect(routeCookingVoiceCommand('没有料酒可以用什么代替', BASE_CTX)).toEqual({
      kind: 'ai_fallback',
      cleanedText: '没有料酒可以用什么代替',
    });
    // Question marks and negated/contextual duration phrases must NOT hijack timer controls.
    expect(routeCookingVoiceCommand('定时五分钟？', BASE_CTX)).toEqual({
      kind: 'ai_fallback',
      cleanedText: '定时五分钟',
    });
    expect(routeCookingVoiceCommand('不用计时五分钟了', BASE_CTX)).toEqual({
      kind: 'ai_fallback',
      cleanedText: '不用计时五分钟了',
    });
    expect(routeCookingVoiceCommand('加点水焖五分钟', BASE_CTX)).toEqual({
      kind: 'ai_fallback',
      cleanedText: '加点水焖五分钟',
    });
    const pauseNamedTimer = routeCookingVoiceCommand('暂停三分钟的倒计时', BASE_CTX);
    expect(pauseNamedTimer.kind).toBe('local_action');
    if (pauseNamedTimer.kind === 'local_action') {
      expect(pauseNamedTimer.action).toBe('pause_timer');
    }
    const deleteNamedTimer = routeCookingVoiceCommand('把五分钟的计时删掉', BASE_CTX);
    expect(deleteNamedTimer.kind).toBe('high_risk_guard');
    if (deleteNamedTimer.kind === 'high_risk_guard') {
      expect(deleteNamedTimer.riskAction).toBe('delete_timer');
    }
    // Countup mode must report honestly instead of claiming to extend a countdown.
    const actions = createMockActions();
    const addInCountup = routeCookingVoiceCommand('加两分钟', { ...BASE_CTX, activeTimerMode: 'countup' });
    expect(addInCountup.kind).toBe('local_action');
    if (addInCountup.kind === 'local_action') {
      addInCountup.execute(actions);
      expect(actions.addTimerSeconds).not.toHaveBeenCalled();
      expect(addInCountup.toastText).toContain('正计时');
    }
  });
});
