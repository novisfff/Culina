export const AI_CACHE_SCOPES = [
  'food',
  'recipe',
  'meal_log',
  'meal_plan',
  'shopping_list',
  'inventory',
  'family_memories',
  'ai_conversation',
] as const;

export type AiCacheScope = (typeof AI_CACHE_SCOPES)[number];

export const AI_CACHE_SCOPE_SET: ReadonlySet<string> = new Set(AI_CACHE_SCOPES);

export function isAiCacheScope(value: unknown): value is AiCacheScope {
  return typeof value === 'string' && AI_CACHE_SCOPE_SET.has(value);
}
