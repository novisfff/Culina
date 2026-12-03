// @vitest-environment jsdom

import { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { MediaAsset } from '../../api/types';
import { MealPhotoLightbox } from './MealLogEnrichment';

let root: Root | null = null;
let container: HTMLDivElement | null = null;

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const photo: MediaAsset = {
  id: 'photo-1',
  name: '晚餐.jpg',
  url: '/media/dinner.jpg',
  source: 'upload',
  alt: '家庭晚餐',
  created_at: '2026-07-15T10:00:00Z',
};

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  document.querySelectorAll('.meal-photo-lightbox').forEach((node) => node.remove());
  root = null;
  container = null;
});

function renderLightbox(onClose = vi.fn()) {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(<MealPhotoLightbox photo={photo} title="家庭晚餐" onClose={onClose} />);
  });
  return { onClose };
}

describe('MealPhotoLightbox', () => {
  it('moves initial focus to the close action and closes on Escape', async () => {
    const { onClose } = renderLightbox();

    await act(async () => {
      await new Promise((resolve) => requestAnimationFrame(() => resolve(undefined)));
    });

    expect(document.activeElement).toBe(document.querySelector('.meal-photo-lightbox-close'));
    act(() => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('keeps background content inert and traps Tab inside the viewer', async () => {
    renderLightbox();
    const dialog = document.querySelector<HTMLElement>('.meal-photo-lightbox');
    const first = dialog?.querySelector<HTMLElement>('.meal-photo-lightbox-download');
    const focusable = Array.from(dialog?.querySelectorAll<HTMLElement>('a[href], button:not([disabled]):not([tabindex="-1"])') ?? []);
    const last = focusable[focusable.length - 1];
    expect(container?.hasAttribute('inert')).toBe(true);
    expect(first).not.toBeNull();
    expect(last).not.toBeNull();

    act(() => last?.focus());
    act(() => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }));
    });
    expect(document.activeElement).toBe(first);

    act(() => first?.focus());
    act(() => {
      document.dispatchEvent(new KeyboardEvent('keydown', {
        key: 'Tab',
        shiftKey: true,
        bubbles: true,
        cancelable: true,
      }));
    });
    expect(document.activeElement).toBe(last);
  });

  it('restores focus to the opener after closing', async () => {
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);

    function Harness() {
      const [open, setOpen] = useState(false);
      return (
        <>
          <button type="button" id="open-lightbox" onClick={() => setOpen(true)}>查看照片</button>
          {open ? <MealPhotoLightbox photo={photo} title="家庭晚餐" onClose={() => setOpen(false)} /> : null}
        </>
      );
    }

    act(() => root?.render(<Harness />));
    const opener = document.querySelector<HTMLButtonElement>('#open-lightbox');
    act(() => opener?.focus());
    act(() => opener?.click());
    await act(async () => {
      await new Promise((resolve) => requestAnimationFrame(() => resolve(undefined)));
    });
    act(() => document.querySelector<HTMLButtonElement>('.meal-photo-lightbox-close')?.click());
    expect(document.activeElement).toBe(opener);
  });

  it('supports multi-photo button and keyboard navigation, resets zoom, and falls back on broken image', async () => {
    const secondPhoto: MediaAsset = {
      id: 'photo-2',
      name: '加餐.jpg',
      url: '/media/snack.jpg',
      source: 'upload',
      alt: '水果盘',
      created_at: '2026-07-15T10:05:00Z',
    };
    const photos = [photo, secondPhoto];

    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);

    function Harness() {
      const [active, setActive] = useState<MediaAsset>(photo);
      return (
        <MealPhotoLightbox
          photo={active}
          photos={photos}
          title="家庭晚餐"
          onSelectPhoto={setActive}
          onClose={vi.fn()}
        />
      );
    }

    act(() => root?.render(<Harness />));
    expect(document.querySelector('.meal-photo-lightbox-counter')?.textContent).toContain('1 / 2');

    const zoomInButton = document.querySelector<HTMLButtonElement>('button[aria-label="放大"]');
    act(() => zoomInButton?.click());
    expect(document.querySelector('.meal-photo-lightbox-scale-text')?.textContent).toBe('125%');

    act(() => document.querySelector<HTMLButtonElement>('button[aria-label="下一张照片"]')?.click());
    expect(document.querySelector('.meal-photo-lightbox-counter')?.textContent).toContain('2 / 2');
    expect(document.querySelector('.meal-photo-lightbox-scale-text')?.textContent).toBe('100%');

    // Double-clicking nav or toolbar controls must not bubble to viewport zoom.
    act(() => {
      document.querySelector<HTMLButtonElement>('button[aria-label="下一张照片"]')?.dispatchEvent(
        new MouseEvent('dblclick', { bubbles: true }),
      );
      document.querySelector<HTMLElement>('.meal-photo-lightbox-toolbar')?.dispatchEvent(
        new MouseEvent('dblclick', { bubbles: true }),
      );
    });
    expect(document.querySelector('.meal-photo-lightbox-scale-text')?.textContent).toBe('100%');

    act(() => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }));
    });
    expect(document.querySelector('.meal-photo-lightbox-counter')?.textContent).toContain('1 / 2');

    const img = document.querySelector<HTMLImageElement>('.meal-photo-lightbox-viewport img');
    expect(img).not.toBeNull();
    act(() => {
      img?.dispatchEvent(new Event('error'));
    });
    expect(document.querySelector('.meal-photo-lightbox-error')?.textContent).toContain('照片加载失败');
  });
});
