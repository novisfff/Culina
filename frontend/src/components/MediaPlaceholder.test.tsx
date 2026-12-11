// @vitest-environment jsdom

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { mediaApi } from '../api/mediaApi';
import { MediaWithPlaceholder, resolveCategoryPlaceholderTone } from './MediaPlaceholder';

vi.mock('../api/mediaApi', () => ({
  mediaApi: {
    getMediaAccess: vi.fn(),
  },
}));

describe('MediaWithPlaceholder', () => {
  let container: HTMLDivElement | null = null;
  const actEnvironment = globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean };
  const previousActEnvironment = actEnvironment.IS_REACT_ACT_ENVIRONMENT;

  beforeAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = true;
  });

  afterAll(() => {
    actEnvironment.IS_REACT_ACT_ENVIRONMENT = previousActEnvironment;
  });

  afterEach(() => {
    vi.mocked(mediaApi.getMediaAccess).mockReset();
    container?.remove();
    container = null;
  });

  it('shows an empty image state when no image URL is available', () => {
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(<MediaWithPlaceholder src={undefined} alt="测试菜品" />);
    });

    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('empty');
    expect(container.querySelector('.media-placeholder.state-empty')).not.toBeNull();
    expect(container.querySelector('.media-placeholder-stage')).not.toBeNull();
    expect(container.querySelector('.media-placeholder-empty-icon')).not.toBeNull();
    expect(container.querySelector('.media-placeholder-empty-slash')).toBeNull();
    expect(container.querySelector('.media-placeholder-glow')).toBeNull();
    expect(container.querySelector('.media-placeholder-spark')).toBeNull();
    expect(container.querySelector('.media-placeholder-label')?.textContent).toBe('还没有图片');
    expect(container.querySelector('img')).toBeNull();

    act(() => root.unmount());
  });

  it('shows a loading state while the image URL is pending', () => {
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(<MediaWithPlaceholder src="/loading-image.jpg" alt="测试菜品" />);
    });

    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('loading');
    expect(container.querySelector('.media-placeholder.state-loading')).not.toBeNull();
    expect(container.querySelector('.media-placeholder-loading-icon')).not.toBeNull();
    expect(container.querySelector('.media-placeholder-glow')).not.toBeNull();
    expect(container.querySelector('.media-placeholder-loader')).toBeNull();
    expect(container.querySelector('.media-placeholder-label')?.textContent).toBe('图片加载中');
    expect(container.querySelector('img')).not.toBeNull();

    act(() => root.unmount());
  });

  it('defaults media loading to lazy so large lists do not fetch every image at once', () => {
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(<MediaWithPlaceholder src="/loading-image.jpg" alt="测试菜品" />);
    });

    expect(container.querySelector('img')?.getAttribute('loading')).toBe('lazy');
    act(() => root.unmount());
  });

  it('keeps an error state visible when the image URL fails', () => {
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(<MediaWithPlaceholder src="/missing-image.jpg" alt="测试菜品" errorLabel="加载失败" />);
    });

    const image = container.querySelector('img');
    expect(image).not.toBeNull();

    act(() => {
      image?.dispatchEvent(new Event('error'));
    });

    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('error');
    expect(container.querySelector('.media-placeholder-error-icon')).not.toBeNull();
    expect(container.querySelector('.media-placeholder-glow')).toBeNull();
    expect(container.querySelector('.media-placeholder-spark')).toBeNull();
    expect(container.querySelector('.media-placeholder-label')?.textContent).toBe('加载失败');

    act(() => root.unmount());
  });

  it('removes the placeholder after the image loads', () => {
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(<MediaWithPlaceholder src="/loaded-image.jpg" alt="测试菜品" />);
    });

    const image = container.querySelector('img');
    expect(image).not.toBeNull();
    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('loading');
    expect(container.querySelector('.media-placeholder.state-loading')).not.toBeNull();

    act(() => {
      image?.dispatchEvent(new Event('load'));
    });

    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('loaded');
    expect(container.querySelector('img')).not.toBeNull();
    expect(container.querySelector('.media-placeholder')).toBeNull();

    act(() => root.unmount());
  });

  it('defers expired capability renewal until a lazy image is actually requested', async () => {
    vi.mocked(mediaApi.getMediaAccess).mockResolvedValue({
      id: 'photo-renew',
      name: 'renew.jpg',
      url: '/api/media/photo-renew/content?variant=original&ticket=fresh&expires_at=2026-06-11T00%3A10%3A00Z',
      source: 'upload',
      alt: '续签图片',
      created_at: '2026-06-11T00:00:00Z',
    });
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <MediaWithPlaceholder
          src="/api/media/photo-renew/content?variant=original&ticket=expired&expires_at=2020-01-01T00%3A00%3A00Z"
          alt="续签图片"
          loading="lazy"
        />
      );
      await Promise.resolve();
    });

    expect(mediaApi.getMediaAccess).not.toHaveBeenCalled();
    await act(async () => {
      container?.querySelector('img')?.dispatchEvent(new Event('error'));
      await Promise.resolve();
    });

    expect(mediaApi.getMediaAccess).toHaveBeenCalledWith('photo-renew');
    expect(container.querySelector('img')?.getAttribute('src')).toContain('ticket=fresh');
    act(() => root.unmount());
  });

  it('retries a failed capability once with a fresh signed URL', async () => {
    vi.mocked(mediaApi.getMediaAccess).mockResolvedValue({
      id: 'photo-retry',
      name: 'retry.jpg',
      url: '/api/media/photo-retry/content?variant=original&ticket=fresh&expires_at=2026-06-11T00%3A10%3A00Z',
      source: 'upload',
      alt: '重试图片',
      created_at: '2026-06-11T00:00:00Z',
    });
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(
        <MediaWithPlaceholder
          src="/api/media/photo-retry/content?variant=original&ticket=stale&expires_at=2099-01-01T00%3A00%3A00Z"
          alt="重试图片"
        />
      );
    });

    await act(async () => {
      container?.querySelector('img')?.dispatchEvent(new Event('error'));
      await Promise.resolve();
    });

    expect(mediaApi.getMediaAccess).toHaveBeenCalledTimes(1);
    expect(container.querySelector('img')?.getAttribute('src')).toContain('ticket=fresh');
    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('loading');
    act(() => root.unmount());
  });

  it('does not let an older renewal response replace a newer source', async () => {
    let resolveRenewal: ((asset: Awaited<ReturnType<typeof mediaApi.getMediaAccess>>) => void) | undefined;
    vi.mocked(mediaApi.getMediaAccess).mockReturnValue(
      new Promise((resolve) => {
        resolveRenewal = resolve;
      }),
    );
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(
        <MediaWithPlaceholder
          src="/api/media/photo-old/content?variant=original&ticket=expired&expires_at=2020-01-01T00%3A00%3A00Z"
          alt="旧图片"
        />
      );
    });
    act(() => {
      root.render(<MediaWithPlaceholder src="/new-image.jpg" alt="新图片" />);
    });
    await act(async () => {
      resolveRenewal?.({
        id: 'photo-old',
        name: 'old.jpg',
        url: '/api/media/photo-old/content?variant=original&ticket=fresh-old&expires_at=2099-01-01T00%3A00%3A00Z',
        source: 'upload',
        alt: '旧图片',
        created_at: '2026-06-11T00:00:00Z',
      });
      await Promise.resolve();
    });

    expect(container.querySelector('img')?.getAttribute('src')).toBe('/new-image.jpg');
    act(() => root.unmount());
  });

  it('marks cached/data-URI images that are already complete on mount as loaded instead of stuck loading', () => {
    const completeDescriptor = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'complete');
    const naturalWidthDescriptor = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'naturalWidth');
    Object.defineProperty(HTMLImageElement.prototype, 'complete', { configurable: true, get: () => true });
    Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', { configurable: true, get: () => 160 });

    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    try {
      act(() => {
        root.render(<MediaWithPlaceholder src="data:image/svg+xml,%3Csvg/%3E" alt="已缓存图片" loading="eager" />);
      });
      expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('loaded');
      expect(container.querySelector('.media-placeholder')).toBeNull();
    } finally {
      act(() => root.unmount());
      if (completeDescriptor) Object.defineProperty(HTMLImageElement.prototype, 'complete', completeDescriptor);
      else Reflect.deleteProperty(HTMLImageElement.prototype, 'complete');
      if (naturalWidthDescriptor) Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', naturalWidthDescriptor);
      else Reflect.deleteProperty(HTMLImageElement.prototype, 'naturalWidth');
    }
  });

  it('maps ingredient and food categories to distinct placeholder tones including dish and snack', () => {
    expect(resolveCategoryPlaceholderTone('蔬菜')).toBe('veg');
    expect(resolveCategoryPlaceholderTone('菌菇')).toBe('veg');
    expect(resolveCategoryPlaceholderTone('蛋奶')).toBe('dairy');
    expect(resolveCategoryPlaceholderTone('肉类')).toBe('meat');
    expect(resolveCategoryPlaceholderTone('水产')).toBe('seafood');
    expect(resolveCategoryPlaceholderTone('水果')).toBe('fruit');
    expect(resolveCategoryPlaceholderTone('调料')).toBe('seasoning');
    expect(resolveCategoryPlaceholderTone('主食')).toBe('pantry');
    expect(resolveCategoryPlaceholderTone('罐头腌菜')).toBe('pantry');
    expect(resolveCategoryPlaceholderTone('坚果果干')).toBe('pantry');
    expect(resolveCategoryPlaceholderTone('家常菜')).toBe('dish');
    expect(resolveCategoryPlaceholderTone('熟食')).toBe('dish');
    expect(resolveCategoryPlaceholderTone('外卖')).toBe('dish');
    expect(resolveCategoryPlaceholderTone('零食饮品')).toBe('snack');
    expect(resolveCategoryPlaceholderTone('烘焙食材')).toBe('snack');
    expect(resolveCategoryPlaceholderTone('')).toBeNull();
  });

  it('renders category placeholders inside the adaptive stage with harmonized tone classes', () => {
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    for (const [category, tone] of [
      ['蛋奶', 'dairy'],
      ['家常菜', 'dish'],
      ['零食饮品', 'snack'],
    ] as const) {
      act(() => {
        root.render(<MediaWithPlaceholder src={undefined} alt={category} category={category} />);
      });

      const placeholder = container.querySelector('.media-placeholder');
      expect(placeholder?.classList.contains('ui-media-placeholder-category')).toBe(true);
      expect(placeholder?.classList.contains(`ui-media-placeholder-tone-${tone}`)).toBe(true);
      expect(placeholder?.querySelector('.media-placeholder-stage .media-placeholder-category-icon')).not.toBeNull();
    }

    act(() => root.unmount());
  });

  it('uses frameless styling for generic states and proportional non-overflowing sizing for compact thumbnails', () => {
    const styles = readFileSync(resolve(__dirname, '../styles/legacy-primitives.css'), 'utf8');

    expect(styles).not.toMatch(/\.media-placeholder \{[^}]*container-type:/);
    expect(styles).toMatch(
      /\.media-placeholder:not\(\.ui-media-placeholder-category\) \.media-placeholder-stage \{[^}]*background: transparent;/,
    );
    expect(styles).toMatch(
      /\.media-placeholder\.is-compact \.media-placeholder-stage,[\s\S]*?\.media-placeholder\.is-compact:not\(\.ui-media-placeholder-category\) \.media-placeholder-stage \{[^}]*width: 100%;[^}]*height: 100%;[^}]*background: transparent;/,
    );
    expect(styles).toMatch(
      /\.media-placeholder\.is-compact \.media-placeholder-stage svg,[\s\S]*?\.media-placeholder\.is-compact:not\(\.ui-media-placeholder-category\) \.media-placeholder-stage svg \{[^}]*width: 82%;[^}]*height: 82%;/,
    );
  });

  it('marks placeholders at or below 72px as compact', () => {
    const rectSpy = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 40,
      height: 40,
      top: 0,
      left: 0,
      bottom: 40,
      right: 40,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    try {
      act(() => {
        root.render(<MediaWithPlaceholder src={undefined} alt="牛奶" category="蛋奶" />);
      });
      expect(container.querySelector('.media-placeholder')?.classList.contains('is-compact')).toBe(true);
    } finally {
      rectSpy.mockRestore();
      act(() => root.unmount());
    }
  });

  it('falls back to freshly renewed original URL with srcSet disabled when a variant fails after renewal', async () => {
    vi.mocked(mediaApi.getMediaAccess).mockResolvedValue({
      id: 'photo-variant',
      name: 'variant.jpg',
      url: '/api/media/photo-variant/content?variant=original&ticket=fresh-orig&expires_at=2099-01-01T00%3A00%3A00Z',
      variants: {
        card: {
          url: '/api/media/photo-variant/content?variant=card&ticket=fresh-card&expires_at=2099-01-01T00%3A00%3A00Z',
          width: 960,
          height: 720,
          content_type: 'image/jpeg',
          byte_size: 42000,
        },
      },
      source: 'upload',
      alt: '变体回退图片',
      created_at: '2026-06-11T00:00:00Z',
    });
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(
        <MediaWithPlaceholder
          src="/api/media/photo-variant/content?variant=card&ticket=stale-card&expires_at=2099-01-01T00%3A00%3A00Z"
          srcSet="/api/media/photo-variant/content?variant=thumb&ticket=stale-thumb&expires_at=2099-01-01T00%3A00%3A00Z 480w, /api/media/photo-variant/content?variant=card&ticket=stale-card&expires_at=2099-01-01T00%3A00%3A00Z 960w"
          fallbackSrc="/api/media/photo-variant/content?variant=original&ticket=stale-orig&expires_at=2099-01-01T00%3A00%3A00Z"
          alt="变体回退图片"
        />,
      );
    });

    // First error on card variant renews access once and retries card variant.
    await act(async () => {
      container?.querySelector('img')?.dispatchEvent(new Event('error'));
      await Promise.resolve();
    });
    expect(mediaApi.getMediaAccess).toHaveBeenCalledTimes(1);
    expect(container.querySelector('img')?.getAttribute('src')).toContain('variant=card');
    expect(container.querySelector('img')?.getAttribute('src')).toContain('ticket=fresh-card');

    // Second error (e.g. variant=card missing 404) switches to the freshly renewed original URL and strips srcSet without renewing again.
    await act(async () => {
      container?.querySelector('img')?.dispatchEvent(new Event('error'));
      await Promise.resolve();
    });
    expect(mediaApi.getMediaAccess).toHaveBeenCalledTimes(1);
    const fallbackImg = container.querySelector('img');
    expect(fallbackImg?.getAttribute('src')).toContain('variant=original');
    expect(fallbackImg?.getAttribute('src')).toContain('ticket=fresh-orig');
    expect(fallbackImg?.getAttribute('srcset')).toBeNull();

    // If original also errors, settles to error state without looping.
    await act(async () => {
      fallbackImg?.dispatchEvent(new Event('error'));
      await Promise.resolve();
    });
    expect(mediaApi.getMediaAccess).toHaveBeenCalledTimes(1);
    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('error');

    act(() => root.unmount());
  });

  it('waits for in-flight eager renewal instead of consuming stale fallbackSrc on an early img error', async () => {
    let resolveRenewal: ((asset: Awaited<ReturnType<typeof mediaApi.getMediaAccess>>) => void) | undefined;
    vi.mocked(mediaApi.getMediaAccess).mockReturnValue(
      new Promise((resolve) => {
        resolveRenewal = resolve;
      }),
    );
    container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);

    act(() => {
      root.render(
        <MediaWithPlaceholder
          src="/api/media/photo-eager/content?variant=card&ticket=expired-card&expires_at=2020-01-01T00%3A00%3A00Z"
          fallbackSrc="/api/media/photo-eager/content?variant=original&ticket=expired-orig&expires_at=2020-01-01T00%3A00%3A00Z"
          loading="eager"
          alt="急切加载回退图片"
        />,
      );
    });
    expect(mediaApi.getMediaAccess).toHaveBeenCalledTimes(1);

    // Simulate the initial expired card URL failing BEFORE getMediaAccess resolves.
    await act(async () => {
      container?.querySelector('img')?.dispatchEvent(new Event('error'));
      await Promise.resolve();
    });
    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('loading');
    expect(container.querySelector('img')?.getAttribute('src')).toContain('ticket=expired-card');

    // Renewal resolves with fresh card + fresh original URLs.
    await act(async () => {
      resolveRenewal?.({
        id: 'photo-eager',
        name: 'eager.jpg',
        url: '/api/media/photo-eager/content?variant=original&ticket=fresh-orig&expires_at=2099-01-01T00%3A00%3A00Z',
        variants: {
          card: {
            url: '/api/media/photo-eager/content?variant=card&ticket=fresh-card&expires_at=2099-01-01T00%3A00%3A00Z',
            width: 960,
            height: 720,
            content_type: 'image/jpeg',
            byte_size: 42000,
          },
        },
        source: 'upload',
        alt: '急切加载回退图片',
        created_at: '2026-06-11T00:00:00Z',
      });
      await Promise.resolve();
    });
    expect(container.querySelector('img')?.getAttribute('src')).toContain('ticket=fresh-card');

    // Fresh card variant 404s -> must still fall back to freshly renewed original URL.
    await act(async () => {
      container?.querySelector('img')?.dispatchEvent(new Event('error'));
      await Promise.resolve();
    });
    expect(container.querySelector('img')?.getAttribute('src')).toContain('variant=original');
    expect(container.querySelector('img')?.getAttribute('src')).toContain('ticket=fresh-orig');
    expect(container.querySelector('.media-with-placeholder')?.getAttribute('data-state')).toBe('loading');

    act(() => root.unmount());
  });
});
