import type { AiMessagePartType, AiResultCardType } from '../api/types';

export const AI_MESSAGE_PART_TYPES = ['text', 'reasoning', 'image', 'run_activity', 'plan_progress', 'result_card', 'draft', 'approval_request', 'human_input_request', 'error_recovery'] as const satisfies readonly AiMessagePartType[];
export const AI_RESULT_CARD_TYPES = [
  'today_recommendation',
  'approval_request',
  'error_recovery',
  'inventory_summary',
  'operation_result',
  'ui_actions',
  'recipe_shortage',
  'meal_idea_proposal',
] as const satisfies readonly AiResultCardType[];

export const AI_MESSAGE_PART_RENDERERS = {
  text: true,
  reasoning: true,
  image: true,
  run_activity: true,
  plan_progress: true,
  result_card: true,
  draft: true,
  approval_request: true,
  human_input_request: true,
  error_recovery: true,
} as const satisfies Record<AiMessagePartType, true>;

export const AI_RESULT_CARD_RENDERERS = {
  today_recommendation: true,
  approval_request: true,
  error_recovery: true,
  inventory_summary: true,
  operation_result: true,
  ui_actions: true,
  recipe_shortage: true,
  meal_idea_proposal: true,
} as const satisfies Record<AiResultCardType, true>;
