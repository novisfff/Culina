// @vitest-environment jsdom

import { act } from 'react';
import type { ReactElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { SearchableResourceSelect } from './SearchableResourceSelect';

describe('SearchableResourceSelect', () => {
  let container: HTMLDivElement | null = null;
  let root: Root | null = null;
  const actEnvironment = globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean };
  const previousActEnvironment = actEnvironment.IS_REACT_ACT_ENVIRONMENT;

  beforeAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = previousActEnvironment;
  });

  afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    root = null;
    container = null;
  });

  function renderSelect(element: ReactElement) {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    act(() => {
      root?.render(element);
    });
    return container;
  }

  it('selects an existing resource id from the unified option row', () => {
    const onChange = vi.fn();
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query=""
        onQueryChange={vi.fn()}
        onChange={onChange}
        options={[{ id: 'ingredient-1', label: '番茄', description: '蔬菜 · 默认 个' }]}
      />,
    );

    const option = Array.from(view.querySelectorAll<HTMLButtonElement>('[role="option"]')).find((button) => button.textContent?.includes('番茄'));
    act(() => option?.click());
    expect(onChange).toHaveBeenCalledWith('ingredient-1');
  });

  it('wraps option media and copy in stable ui-kit slots', () => {
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query=""
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
        options={[{
          id: 'ingredient-1',
          label: '番茄',
          description: '蔬菜 · 默认 个',
          image: <span data-testid="tomato-thumb" />,
        }]}
      />,
    );

    expect(view.querySelector('.ui-searchable-resource-select')).not.toBeNull();
    expect(view.querySelector('.ui-searchable-resource-select-option-media [data-testid="tomato-thumb"]')).not.toBeNull();
    expect(view.querySelector('.ui-searchable-resource-select-option-copy strong')?.textContent).toBe('番茄');
    expect(view.querySelector('.ui-searchable-resource-select-option-copy small')?.textContent).toBe('蔬菜 · 默认 个');
  });

  it('can render only the resource list when search is controlled by an external input', () => {
    const onChange = vi.fn();
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query="番茄"
        showSearch={false}
        onQueryChange={vi.fn()}
        onChange={onChange}
        options={[{ id: 'ingredient-1', label: '番茄' }]}
      />,
    );

    expect(view.querySelector('[role="searchbox"]')).toBeNull();
    const option = view.querySelector<HTMLButtonElement>('[role="option"]');
    act(() => option?.click());
    expect(onChange).toHaveBeenCalledWith('ingredient-1');
  });

  it('marks the list as a popover when the resource selector is used as a dropdown', () => {
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query=""
        presentation="popover"
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
        options={[{ id: 'ingredient-1', label: '番茄' }]}
      />,
    );

    const list = document.querySelector('.ui-searchable-resource-select-list');
    expect(list?.classList.contains('is-popover')).toBe(true);
    expect(list?.classList.contains('is-portaled')).toBe(true);
    expect(list?.parentElement).toBe(document.body);
  });

  it('can keep the search input mounted while the popover list is closed', () => {
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query="番茄"
        presentation="popover"
        listOpen={false}
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
        options={[{ id: 'ingredient-1', label: '番茄' }]}
      />,
    );

    expect(view.querySelector('[role="searchbox"]')).not.toBeNull();
    expect(document.querySelector('.ui-searchable-resource-select-list')).toBeNull();
  });

  it('shows a loading status instead of the empty state before initial options arrive', () => {
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query="番茄"
        loading
        hasMore
        emptyText="没有匹配项"
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
        options={[]}
      />,
    );

    expect(view.textContent).toContain('正在加载选项…');
    expect(view.textContent).not.toContain('没有匹配项');
    expect(view.textContent).not.toContain('加载更多');
  });

  it('can suppress the clear action when the visible query represents a selected resource', () => {
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value="ingredient-1"
        query="番茄"
        options={[]}
        listOpen={false}
        showClear={false}
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
      />,
    );

    expect(view.querySelector<HTMLInputElement>('[role="searchbox"]')?.value).toBe('番茄');
    expect(view.querySelector('.ui-search-field-clear')).toBeNull();
  });

  it('keeps inline initial loading compact instead of mounting an empty result list', () => {
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query="番茄"
        loading
        presentation="inline"
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
        options={[]}
      />,
    );

    expect(view.querySelector('[role="listbox"]')).toBeNull();
    expect(view.querySelector('.ui-searchable-resource-select-loading[role="status"]')?.textContent).toBe('正在加载选项…');
    expect(view.querySelectorAll('[role="status"]')).toHaveLength(1);
  });

  it('only reports search blur after focus leaves the whole resource control', () => {
    const onSearchBlur = vi.fn();
    const view = renderSelect(
      <>
        <SearchableResourceSelect
          ariaLabel="选择食材"
          placeholder="搜索已有食材"
          value=""
          query=""
          onQueryChange={vi.fn()}
          onChange={vi.fn()}
          onSearchBlur={onSearchBlur}
          options={[{ id: 'ingredient-1', label: '番茄' }]}
        />
        <button type="button">下一字段</button>
      </>,
    );

    const search = view.querySelector<HTMLInputElement>('[role="searchbox"]');
    const option = view.querySelector<HTMLButtonElement>('[role="option"]');
    const nextField = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent === '下一字段');

    act(() => {
      search?.focus();
      option?.focus();
    });
    expect(onSearchBlur).not.toHaveBeenCalled();

    act(() => nextField?.focus());
    expect(onSearchBlur).toHaveBeenCalledTimes(1);
  });

  it('reports an external pointer down while resource candidates are open', () => {
    const onSearchBlur = vi.fn();
    const view = renderSelect(
      <>
        <SearchableResourceSelect
          ariaLabel="选择食材"
          placeholder="搜索已有食材"
          value=""
          query=""
          onQueryChange={vi.fn()}
          onChange={vi.fn()}
          onSearchBlur={onSearchBlur}
          options={[{ id: 'ingredient-1', label: '番茄' }]}
        />
        <button type="button">下一字段</button>
      </>,
    );

    const nextField = Array.from(view.querySelectorAll<HTMLButtonElement>('button')).find((button) => button.textContent === '下一字段');
    act(() => nextField?.dispatchEvent(new Event('pointerdown', { bubbles: true })));

    expect(onSearchBlur).toHaveBeenCalledTimes(1);
  });

  it('requests more options when the list is scrolled near the bottom', () => {
    const onLoadMore = vi.fn();
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query=""
        hasMore
        onLoadMore={onLoadMore}
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
        options={[{ id: 'ingredient-1', label: '番茄' }]}
      />,
    );

    const list = view.querySelector<HTMLDivElement>('.ui-searchable-resource-select-list');
    expect(list).not.toBeNull();
    Object.defineProperty(list, 'scrollHeight', { value: 100, configurable: true });
    Object.defineProperty(list, 'clientHeight', { value: 50, configurable: true });
    Object.defineProperty(list, 'scrollTop', { value: 46, configurable: true });

    act(() => {
      list?.dispatchEvent(new Event('scroll', { bubbles: true }));
    });

    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it('does not repeat a load request while the same bottom edge remains active', () => {
    const onLoadMore = vi.fn();
    const render = (options: Array<{ id: string; label: string }>) => (
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query=""
        hasMore
        onLoadMore={onLoadMore}
        onQueryChange={vi.fn()}
        onChange={vi.fn()}
        options={options}
      />
    );
    const view = renderSelect(render([{ id: 'ingredient-1', label: '番茄' }]));
    const list = view.querySelector<HTMLDivElement>('.ui-searchable-resource-select-list');
    expect(list).not.toBeNull();
    Object.defineProperty(list, 'scrollHeight', { value: 100, configurable: true });
    Object.defineProperty(list, 'clientHeight', { value: 50, configurable: true });
    Object.defineProperty(list, 'scrollTop', { value: 46, configurable: true, writable: true });

    act(() => {
      list?.dispatchEvent(new Event('scroll', { bubbles: true }));
      list?.dispatchEvent(new Event('scroll', { bubbles: true }));
      list?.dispatchEvent(new Event('scroll', { bubbles: true }));
    });

    expect(onLoadMore).toHaveBeenCalledTimes(1);

    act(() => {
      root?.render(render([
        { id: 'ingredient-1', label: '番茄' },
        { id: 'ingredient-2', label: '土豆' },
      ]));
    });
    expect(list?.scrollTop).toBe(46);

    Object.defineProperty(list, 'scrollHeight', { value: 180, configurable: true });
    if (list) list.scrollTop = 20;
    act(() => list?.dispatchEvent(new Event('scroll', { bubbles: true })));
    if (list) list.scrollTop = 126;
    act(() => list?.dispatchEvent(new Event('scroll', { bubbles: true })));

    expect(onLoadMore).toHaveBeenCalledTimes(2);
  });

  it('switches popover selects to inline presentation on compact mobile viewports', () => {
    const originalMatchMedia = window.matchMedia;
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: query === '(max-width: 767px)',
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    });
    try {
      const view = renderSelect(
        <SearchableResourceSelect
          ariaLabel="选择食材"
          placeholder="搜索已有食材"
          value=""
          query=""
          presentation="popover"
          listOpen
          onQueryChange={vi.fn()}
          onChange={vi.fn()}
          options={[{ id: 'ingredient-1', label: '番茄' }]}
        />,
      );

      const list = view.querySelector('.ui-searchable-resource-select-list');
      expect(list).not.toBeNull();
      expect(list?.classList.contains('is-inline')).toBe(true);
      expect(list?.classList.contains('is-portaled')).toBe(false);
    } finally {
      Object.defineProperty(window, 'matchMedia', {
        writable: true,
        configurable: true,
        value: originalMatchMedia,
      });
    }
  });

  it('dismisses an open list on Escape without bubbling and forwards search input clicks', () => {
    const onSearchBlur = vi.fn();
    const onSearchClick = vi.fn();
    const outerKeyDown = vi.fn();
    document.addEventListener('keydown', outerKeyDown);
    try {
      const view = renderSelect(
        <SearchableResourceSelect
          ariaLabel="选择食材"
          placeholder="搜索已有食材"
          value=""
          query=""
          listOpen
          onQueryChange={vi.fn()}
          onChange={vi.fn()}
          onSearchBlur={onSearchBlur}
          onSearchClick={onSearchClick}
          options={[{ id: 'ingredient-1', label: '番茄' }]}
        />,
      );

      const input = view.querySelector<HTMLInputElement>('[role="searchbox"]');
      act(() => input?.click());
      expect(onSearchClick).toHaveBeenCalledTimes(1);

      act(() => {
        document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      });
      expect(onSearchBlur).toHaveBeenCalledTimes(1);
      expect(outerKeyDown).not.toHaveBeenCalled();
    } finally {
      document.removeEventListener('keydown', outerKeyDown);
    }
  });

  it('keeps the list open across pointerdown + blur(relatedTarget: null) so WebKit option clicks and scrollbar drags succeed', () => {
    const onSearchBlur = vi.fn();
    const onChange = vi.fn();
    const view = renderSelect(
      <SearchableResourceSelect
        ariaLabel="选择食材"
        placeholder="搜索已有食材"
        value=""
        query=""
        listOpen
        onQueryChange={vi.fn()}
        onChange={onChange}
        onSearchBlur={onSearchBlur}
        options={[{ id: 'ingredient-1', label: '番茄' }]}
      />,
    );

    const search = view.querySelector<HTMLInputElement>('[role="searchbox"]');
    const option = view.querySelector<HTMLButtonElement>('[role="option"]');
    expect(search).not.toBeNull();
    expect(option).not.toBeNull();

    act(() => {
      search?.focus();
      option?.dispatchEvent(new Event('pointerdown', { bubbles: true }));
      search?.dispatchEvent(new FocusEvent('blur', { bubbles: true, relatedTarget: null }));
    });
    expect(onSearchBlur).not.toHaveBeenCalled();

    act(() => {
      option?.click();
      document.dispatchEvent(new Event('pointerup', { bubbles: true }));
    });
    expect(onChange).toHaveBeenCalledWith('ingredient-1');
  });
});
