// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../api/client';
import { ForcePasswordChangeModal } from './ForcePasswordChangeModal';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

afterEach(() => {
  act(() => root?.unmount());
  container?.remove();
  root = null;
  container = null;
  vi.restoreAllMocks();
});

function setInputValue(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

function renderModal(onLogout = vi.fn()) {
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
  act(() => {
    root?.render(
      <ForcePasswordChangeModal
        currentUser={{
          id: 'user-1',
          username: 'member_b',
          display_name: '张成员',
          avatar_seed: '张成员',
          must_change_password: true,
        }}
        onLogout={onLogout}
      />,
    );
  });
  return { view: container, onLogout };
}

describe('ForcePasswordChangeModal', () => {
  it('hides the close button and exposes mandatory password change form and logout', () => {
    const { view, onLogout } = renderModal();
    expect(view.textContent).toContain('请先修改登录密码');
    expect(view.querySelector('.workspace-overlay-close')).toBeNull();
    expect(view.querySelector('.workspace-overlay-drag-zone')).toBeNull();

    const logoutBtn = Array.from(view.querySelectorAll('button')).find(
      (btn) => btn.textContent?.trim() === '退出登录',
    );
    expect(logoutBtn).toBeDefined();
    act(() => logoutBtn?.click());
    expect(onLogout).toHaveBeenCalledTimes(1);
  });

  it('validates password strength and mismatch before calling api.updatePassword', async () => {
    const updateSpy = vi.spyOn(api, 'updatePassword').mockResolvedValue(undefined);
    const { view } = renderModal();
    const inputs = Array.from(view.querySelectorAll<HTMLInputElement>('input[type="password"]'));
    expect(inputs).toHaveLength(3);
    const form = view.querySelector<HTMLFormElement>('form')!;

    await act(async () => {
      setInputValue(inputs[0], 'TempPass123');
      setInputValue(inputs[1], 'weak');
      setInputValue(inputs[2], 'weak');
    });
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('8 位');
    expect(updateSpy).not.toHaveBeenCalled();

    await act(async () => {
      setInputValue(inputs[1], 'StrongPass123');
      setInputValue(inputs[2], 'DifferentPass123');
    });
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    expect(view.querySelector('[role="alert"]')?.textContent).toContain('不一致');
    expect(updateSpy).not.toHaveBeenCalled();

    await act(async () => {
      setInputValue(inputs[2], 'StrongPass123');
    });
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    expect(updateSpy).toHaveBeenCalledWith({
      current_password: 'TempPass123',
      new_password: 'StrongPass123',
    });
  });
});
