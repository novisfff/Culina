import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import { defaultIngredientForm } from './ingredientWorkspaceForms';
import {
  readPersistedIngredientWorkspaceState,
  useIngredientWorkspaceState,
} from './useIngredientWorkspaceState';

describe('useIngredientWorkspaceState quick detail ownership', () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  it('does not open a catalog quick detail when navigating into and back from full detail', () => {
    const { result } = renderHook(() =>
      useIngredientWorkspaceState({
        persistedWorkspaceState: {},
        ingredientIds: ['ingredient-milk'],
        editingIngredientId: null,
        ingredientForm: defaultIngredientForm(),
      }),
    );

    act(() => result.current.toggleCatalogCard('ingredient-milk'));
    expect(result.current.expandedCatalogIngredientId).toBe('ingredient-milk');

    act(() => result.current.openDetailView('ingredient-milk'));

    expect(result.current.workspaceView).toBe('detail');
    expect(result.current.expandedCatalogIngredientId).toBeNull();

    act(() => result.current.goBackToWorkspace());

    expect(result.current.workspaceView).toBe('hub');
    expect(result.current.expandedCatalogIngredientId).toBeNull();
  });

  it('does not persist or restore transient search strings across reloads and clears them on navigation', () => {
    window.localStorage.setItem(
      'culina-ingredient-workspace-state-v1',
      JSON.stringify({
        workspaceView: 'detail',
        activePanel: 'catalog',
        selectedIngredientId: 'ingredient-chicken',
        catalogSearch: '牛奶',
        inventorySearch: '鸡蛋',
      }),
    );

    const persisted = readPersistedIngredientWorkspaceState();
    expect(persisted.workspaceView).toBe('detail');
    expect(persisted.selectedIngredientId).toBe('ingredient-chicken');
    expect('catalogSearch' in persisted).toBe(false);
    expect('inventorySearch' in persisted).toBe(false);

    type NavRequest = { target: 'detail'; ingredientId: string; requestId: number } | null;
    const { result, rerender } = renderHook(
      ({ navigationRequest }: { navigationRequest?: NavRequest }) =>
        useIngredientWorkspaceState({
          persistedWorkspaceState: persisted,
          ingredientIds: ['ingredient-chicken', 'ingredient-milk'],
          navigationRequest,
          editingIngredientId: null,
          ingredientForm: defaultIngredientForm(),
        }),
      { initialProps: { navigationRequest: null as NavRequest } },
    );

    expect(result.current.catalogSearch).toBe('');
    expect(result.current.inventorySearch).toBe('');

    act(() => {
      result.current.setCatalogSearch('牛奶');
      result.current.setInventorySearch('鸡蛋');
    });

    const saved = JSON.parse(window.localStorage.getItem('culina-ingredient-workspace-state-v1') || '{}');
    expect(saved.catalogSearch).toBeUndefined();
    expect(saved.inventorySearch).toBeUndefined();

    rerender({ navigationRequest: { target: 'detail', ingredientId: 'ingredient-chicken', requestId: 1 } });
    expect(result.current.catalogSearch).toBe('');
    expect(result.current.inventorySearch).toBe('');
  });

  it('defaults inventoryStorageFocus to all and inventoryEntryFilter to stocked when entering inventory', () => {
    const { result } = renderHook(() =>
      useIngredientWorkspaceState({
        persistedWorkspaceState: {},
        ingredientIds: ['ingredient-milk'],
        editingIngredientId: null,
        ingredientForm: defaultIngredientForm(),
      }),
    );

    expect(result.current.inventoryStorageFocus).toBe('all');
    expect(result.current.inventoryEntryFilter).toBe('stocked');
    expect(result.current.inventoryViewMode).toBe('grid');

    act(() => {
      result.current.setInventoryStorageFocus('冷冻');
      result.current.setInventoryEntryFilter('pending');
      result.current.setInventoryViewMode('list');
    });
    expect(result.current.inventoryStorageFocus).toBe('冷冻');
    expect(result.current.inventoryEntryFilter).toBe('pending');
    expect(result.current.inventoryViewMode).toBe('list');

    act(() => result.current.openWorkspacePanel('inventory'));
    expect(result.current.inventoryStorageFocus).toBe('all');
    expect(result.current.inventoryEntryFilter).toBe('stocked');
    expect(result.current.inventoryViewMode).toBe('list');
  });
});
