// @vitest-environment jsdom

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { Recipe } from '../../api/types';
import { CookingAssistantPanel } from './CookingAssistantPanel';
import type { RecipeCookSessionState } from './RecipeWorkspaceModel';
import type { RecipeCardViewModel } from './workspaceModel';

vi.mock('../../features/ai/workspace/AiVoiceInputButton', () => ({
  AiVoiceInputButton: () => <button type="button" aria-label="语音输入">mic</button>,
}));

const speakSpy = vi.fn();
const stopPlaybackSpy = vi.fn();

vi.mock('../../hooks/useVoicePlayback', () => ({
  useVoicePlayback: (options?: { available?: boolean }) => {
    const available = options?.available ?? true;
    return {
      isEnabled: available,
      available,
      setIsEnabled: vi.fn(),
      isSpeaking: false,
      error: '',
      errorCode: null,
      speak: speakSpy,
      stop: stopPlaybackSpy,
    };
  },
}));

const clearMessagesSpy = vi.fn();
const sendMessageSpy = vi.fn();
let capturedOnReplyComplete: ((text: string) => void) | undefined;

vi.mock('./useCookingAssistantStream', () => ({
  useCookingAssistantStream: (args: {
    initialMessages: unknown[];
    onReplyComplete?: (text: string) => void;
  }) => {
    capturedOnReplyComplete = args.onReplyComplete;
    return {
      messages: args.initialMessages,
      isSending: false,
      progressText: '',
      cancellationPhase: 'idle',
      cancellationError: '',
      sendMessage: sendMessageSpy,
      stop: vi.fn(),
      clearMessages: clearMessagesSpy,
    };
  },
}));

function makeRecipe(): Recipe {
  return {
    id: 'recipe-1',
    family_id: 'family-1',
    title: '番茄炒蛋',
    servings: 2,
    prep_minutes: 15,
    difficulty: 'easy',
    ingredient_items: [],
    steps: [{ id: 'step-1', title: '炒鸡蛋', text: '炒至蓬松。', key_points: [] }],
    tips: '',
    images: [],
    cook_logs: [],
    row_version: 1,
    created_at: '2026-07-01T00:00:00.000Z',
    updated_at: '2026-07-01T00:00:00.000Z',
  };
}

function makeCard(): RecipeCardViewModel {
  const recipe = makeRecipe();
  return {
    recipe,
    availability: 'ready',
    availabilityLabel: '食材已备齐',
    availabilityDetail: '',
    availabilityScore: 1,
    shortages: [],
    ingredientAvailability: [],
    ingredientPreview: [],
    hiddenIngredientCount: 0,
    linkedFood: null,
    mealUsageCount: 0,
    lastUsedAt: null,
    searchText: recipe.title,
    updatedAt: recipe.updated_at,
  };
}

function makeSession(): RecipeCookSessionState {
  return {
    currentStepIndex: 0,
    checkedIngredientIds: [],
    completedStepIds: [],
    timers: [],
    activeTimerId: 'timer-1',
    servings: '2',
    date: '2026-07-14',
    mealType: 'dinner',
    planItemId: null,
    adjustments: '',
    resultNote: '',
    rating: '',
    aiAssistantMessages: [
      { id: 'msg-1', role: 'user', text: '火候多大合适？' },
      { id: 'msg-2', role: 'assistant', text: '中大火快炒 30 秒即可。' },
    ],
  };
}

describe('CookingAssistantPanel', () => {
  it('marks collapsed panel inert, provides accessible composer labels, avoids live region on message history, and uses ConfirmDialog to clear', async () => {
    const onMessagesChange = vi.fn();
    const card = makeCard();
    card.recipe.steps[0]!.estimated_minutes = 3;
    const view = render(
      <CookingAssistantPanel
        activeCookCard={card}
        cookSession={makeSession()}
        cookSteps={card.recipe.steps}
        currentCookStep={card.recipe.steps[0]!}
        cookPreview={null}
        timers={[]}
        activeTimerId="timer-1"
        activeMobileTab="step"
        actions={{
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
        }}
        onMessagesChange={onMessagesChange}
      />,
    );

    const panel = view.container.querySelector<HTMLElement>('.recipe-cook-ai-panel');
    expect(panel?.hasAttribute('inert')).toBe(true);
    expect(view.container.querySelector('.recipe-cook-ai-messages')?.getAttribute('aria-live')).toBeNull();
    expect(view.container.querySelector('.recipe-cook-ai-voice-pending')).toBeNull();

    // Open panel
    await userEvent.click(screen.getByRole('button', { name: /小灶/ }));
    expect(panel?.hasAttribute('inert')).toBe(false);
    expect(screen.getByLabelText('向小灶提问')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '发送给小灶' })).toBeInTheDocument();

    // Clear uses shared ConfirmDialog portaled outside the transformed assistant shell
    await userEvent.click(screen.getByRole('button', { name: '清除小灶对话记录' }));
    const confirmDialog = screen.getByRole('dialog');
    expect(view.container.querySelector('.recipe-cook-ai-assistant')?.contains(confirmDialog)).toBe(false);
    expect(within(confirmDialog).getByText('清除小灶对话？')).toBeInTheDocument();
    await userEvent.click(within(confirmDialog).getByRole('button', { name: '清除' }));
    expect(clearMessagesSpy).toHaveBeenCalledTimes(1);

    // Completed assistant replies trigger standard TTS playback via useVoicePlayback.speak
    speakSpy.mockClear();
    capturedOnReplyComplete?.('中大火快炒 30 秒即可。');
    expect(speakSpy).toHaveBeenCalledWith('中大火快炒 30 秒即可。');

    // Switching recipe / cook session stops active voice playback
    stopPlaybackSpy.mockClear();
    const otherCard = makeCard();
    otherCard.recipe.id = 'recipe-2';
    view.rerender(
      <CookingAssistantPanel
        activeCookCard={otherCard}
        cookSession={makeSession()}
        cookSteps={otherCard.recipe.steps}
        currentCookStep={otherCard.recipe.steps[0]!}
        cookPreview={null}
        timers={[]}
        activeTimerId="timer-1"
        activeMobileTab="step"
        actions={{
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
        }}
        onMessagesChange={onMessagesChange}
      />,
    );
    expect(stopPlaybackSpy).toHaveBeenCalledTimes(1);
  });

  it('supports docked mode with footer trigger, upward drawer, and quick prompt chips', async () => {
    sendMessageSpy.mockClear();
    const card = makeCard();
    card.recipe.steps[0]!.estimated_minutes = 3;
    const view = render(
      <CookingAssistantPanel
        activeCookCard={card}
        cookSession={makeSession()}
        cookSteps={card.recipe.steps}
        currentCookStep={card.recipe.steps[0]!}
        cookPreview={null}
        timers={[]}
        activeTimerId="timer-1"
        activeMobileTab="step"
        dockMode="docked"
        actions={{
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
        }}
        onMessagesChange={vi.fn()}
      />,
    );

    expect(view.container.querySelector('.recipe-cook-ai-assistant.is-docked')).not.toBeNull();
    const dockTrigger = view.container.querySelector<HTMLButtonElement>('.recipe-cook-ai-toggle.is-docked-trigger');
    expect(dockTrigger).not.toBeNull();
    expect(dockTrigger?.textContent).toContain('问小灶');

    await userEvent.click(dockTrigger!);
    expect(view.container.querySelector('.recipe-cook-ai-assistant.is-docked.open')).not.toBeNull();

    const quickChips = view.container.querySelectorAll<HTMLButtonElement>('.recipe-cook-ai-quick-chip');
    expect(quickChips).toHaveLength(3);
    await userEvent.click(quickChips[0]!);
    expect(sendMessageSpy).toHaveBeenCalledWith(quickChips[0]!.textContent);
  });

  it('disables voice toggle with unconfigured tooltip and skips TTS speak when ttsAvailable is false', async () => {
    speakSpy.mockClear();
    const card = makeCard();
    const view = render(
      <CookingAssistantPanel
        activeCookCard={card}
        cookSession={makeSession()}
        cookSteps={card.recipe.steps}
        currentCookStep={card.recipe.steps[0]!}
        cookPreview={null}
        timers={[]}
        activeTimerId="timer-1"
        activeMobileTab="step"
        ttsAvailable={false}
        actions={{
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
        }}
        onMessagesChange={vi.fn()}
      />,
    );

    const toggleBtn = view.container.querySelector<HTMLButtonElement>('.recipe-cook-ai-toggle');
    await userEvent.click(toggleBtn!);

    const voiceBtn = screen.getByRole('button', { name: '语音播报暂未配置' });
    expect(voiceBtn).toBeDisabled();
    expect(voiceBtn).toHaveAttribute('title', '语音播报暂未配置');

    capturedOnReplyComplete?.('中火炒香番茄。');
    expect(speakSpy).not.toHaveBeenCalled();
  });

  it('shows manual_mic pause copy without resume button and routes mute/quick-prompt stop through voiceControl.stopSpeaking', async () => {
    const card = makeCard();
    const stopSpeaking = vi.fn();
    const view = render(
      <CookingAssistantPanel
        activeCookCard={card}
        cookSession={makeSession()}
        cookSteps={card.recipe.steps}
        currentCookStep={card.recipe.steps[0]!}
        cookPreview={null}
        timers={[]}
        activeTimerId="timer-1"
        activeMobileTab="step"
        voiceControl={{
          state: 'paused',
          isActive: true,
          sttAvailable: true,
          sensitivity: 'standard',
          pauseReason: 'manual_mic',
          loadProgress: null,
          level: 0,
          errorCode: null,
          errorMessage: '',
          feedback: null,
          enable: vi.fn(async () => undefined),
          disable: vi.fn(),
          pause: vi.fn(),
          resume: vi.fn(async () => undefined),
          stopSpeaking,
          setSensitivity: vi.fn(),
          pauseForManualMic: vi.fn(),
          resumeFromManualMic: vi.fn(),
          dismissFeedback: vi.fn(),
        }}
        actions={{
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
        }}
        onMessagesChange={vi.fn()}
      />,
    );

    const toggleBtn = view.container.querySelector<HTMLButtonElement>('.recipe-cook-ai-toggle');
    await userEvent.click(toggleBtn!);

    expect(view.container.querySelector('.recipe-cook-voice-panel-text')?.textContent).toBe('手动录音中，结束后自动恢复免提监听');
    expect(screen.queryByRole('button', { name: '恢复' })).toBeNull();

    // Clicking the speaker mute button must disarm followup via voiceControl.stopSpeaking()
    await userEvent.click(screen.getByRole('button', { name: '关闭小灶播报' }));
    expect(stopSpeaking).toHaveBeenCalledTimes(1);

    // Clicking a quick prompt chip also stops/disarms via voiceControl.stopSpeaking()
    const quickChip = view.container.querySelector<HTMLButtonElement>('.recipe-cook-ai-quick-chip');
    await userEvent.click(quickChip!);
    expect(stopSpeaking).toHaveBeenCalledTimes(2);
  });
});
