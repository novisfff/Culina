import { request } from './request';
import type {
  CookRecipePreviewRequest,
  CookRecipePreviewResponse,
  CookRecipeRequest,
  CookRecipeResponse,
  CreateRecipePayload,
  FoodRecipeDeletionCheck,
  Recipe,
  RecipeAvailabilitySummary,
  RecipeDiscovery,
  RecipeStats,
  RevertRecipeCookLogResponse,
  UpdateRecipePayload,
} from './types';

export const recipesApi = {
  getRecipes: (
    params: {
      q?: string;
      scene?: string;
      difficulty?: Recipe['difficulty'];
      sort?: 'updated' | 'time' | 'difficulty' | 'availability' | string;
      availability?: 'ready' | 'partial' | 'missing' | string;
      include_archived?: boolean;
      limit?: number;
      offset?: number;
    } = {}
  ) => {
    const search = new URLSearchParams();
    if (params.q?.trim()) search.set('q', params.q.trim());
    if (params.scene?.trim()) search.set('scene', params.scene.trim());
    if (params.difficulty) search.set('difficulty', params.difficulty);
    if (params.sort) search.set('sort', params.sort);
    if (params.availability) search.set('availability', params.availability);
    if (params.include_archived) search.set('include_archived', 'true');
    if (params.limit !== undefined) search.set('limit', String(params.limit));
    if (params.offset !== undefined) search.set('offset', String(params.offset));
    const suffix = search.size > 0 ? `?${search.toString()}` : '';
    return request<Recipe[]>(`/api/recipes${suffix}`);
  },
  getRecipeDiscovery: (limit = 6) => request<RecipeDiscovery>(`/api/recipes/discovery?limit=${encodeURIComponent(String(limit))}`),
  getRecipeAvailability: (recipeId: string) => request<RecipeAvailabilitySummary>(`/api/recipes/${recipeId}/availability`),
  getRecipeStats: (dateFrom?: string, dateTo?: string, limit = 10) => {
    const params = new URLSearchParams({ limit: String(limit) });
    if (dateFrom) params.set('date_from', dateFrom);
    if (dateTo) params.set('date_to', dateTo);
    return request<RecipeStats>(`/api/recipes/stats?${params.toString()}`);
  },
  createRecipe: (payload: CreateRecipePayload) =>
    request<Recipe>('/api/recipes', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateRecipe: (recipeId: string, payload: UpdateRecipePayload) =>
    request<Recipe>(`/api/recipes/${recipeId}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    }),
  getRecipeDeletionCheck: (recipeId: string) =>
    request<FoodRecipeDeletionCheck>(`/api/recipes/${recipeId}/deletion-check`),
  deleteRecipe: (recipeId: string, expectedRowVersion: number) =>
    request<void>(
      `/api/recipes/${recipeId}?expected_row_version=${encodeURIComponent(String(expectedRowVersion))}`,
      {
        method: 'DELETE',
      },
    ),
  archiveRecipe: (recipeId: string, expectedRowVersion: number) =>
    request<Recipe>(`/api/recipes/${recipeId}/archive`, {
      method: 'POST',
      body: JSON.stringify({ expected_row_version: expectedRowVersion }),
    }),
  restoreRecipe: (recipeId: string, expectedRowVersion: number) =>
    request<Recipe>(`/api/recipes/${recipeId}/restore`, {
      method: 'POST',
      body: JSON.stringify({ expected_row_version: expectedRowVersion }),
    }),
  cookRecipe: (recipeId: string, payload: CookRecipeRequest) =>
    request<CookRecipeResponse>(`/api/recipes/${recipeId}/cook`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  previewCookRecipe: (recipeId: string, payload: CookRecipePreviewRequest) =>
    request<CookRecipePreviewResponse>(`/api/recipes/${recipeId}/cook-preview`, {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  revertRecipeCookLog: (cookLogId: string) =>
    request<RevertRecipeCookLogResponse>(`/api/recipes/cook-logs/${cookLogId}/revert`, {
      method: 'POST',
    }),
};
