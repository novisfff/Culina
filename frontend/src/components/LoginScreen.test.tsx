// @vitest-environment jsdom

import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LoginScreen } from './LoginScreen';

const mockUseAuth = vi.fn();

vi.mock('../auth/AuthContext', () => ({
  useAuth: () => mockUseAuth(),
}));

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let container: HTMLDivElement | null = null;

function renderLogin() {
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
  act(() => {
    root?.render(<LoginScreen />);
  });
}

beforeEach(() => {
  mockUseAuth.mockReturnValue({
    login: vi.fn().mockResolvedValue(undefined),
    isLoading: false,
  });
});

afterEach(() => {
  act(() => root?.unmount());
  root = null;
  container?.remove();
  container = null;
  vi.clearAllMocks();
});

describe('LoginScreen', () => {
  it('wires autocomplete, explicit labels, and password visibility toggle without breaking label lookup', () => {
    renderLogin();

    const usernameInput = screen.getByLabelText('用户名') as HTMLInputElement;
    const passwordInput = screen.getByLabelText('密码') as HTMLInputElement;
    const toggleButton = screen.getByRole('button', { name: '显示明文' });

    expect(usernameInput.getAttribute('autocomplete')).toBe('username');
    expect(passwordInput.getAttribute('autocomplete')).toBe('current-password');
    expect(passwordInput.type).toBe('password');
    expect(toggleButton.getAttribute('aria-pressed')).toBe('false');

    act(() => {
      fireEvent.click(toggleButton);
    });

    expect(passwordInput.type).toBe('text');
    expect(screen.getByRole('button', { name: '隐藏明文' }).getAttribute('aria-pressed')).toBe('true');
  });

  it('validates empty username and password with alert semantics and focuses the missing field', () => {
    const login = vi.fn();
    mockUseAuth.mockReturnValue({ login, isLoading: false });
    renderLogin();

    const submit = screen.getByRole('button', { name: '进入家庭厨房' });
    act(() => {
      fireEvent.click(submit);
    });

    expect(login).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toBe('请输入用户名。');
    expect(document.activeElement).toBe(screen.getByLabelText('用户名'));
    expect(screen.getByLabelText('用户名').getAttribute('aria-invalid')).toBe('true');

    act(() => {
      fireEvent.change(screen.getByLabelText('用户名'), { target: { value: '  alice  ' } });
    });
    expect(screen.queryByRole('alert')).toBeNull();

    act(() => {
      fireEvent.click(submit);
    });
    expect(login).not.toHaveBeenCalled();
    expect(screen.getByRole('alert').textContent).toBe('请输入密码。');
    expect(document.activeElement).toBe(screen.getByLabelText('密码'));
    expect(screen.getByLabelText('密码').getAttribute('aria-invalid')).toBe('true');
  });

  it('trims username on submit and surfaces server error alerts', async () => {
    const login = vi.fn().mockRejectedValueOnce(new Error('账号或密码不正确'));
    mockUseAuth.mockReturnValue({ login, isLoading: false });
    renderLogin();

    act(() => {
      fireEvent.change(screen.getByLabelText('用户名'), { target: { value: '  alice  ' } });
      fireEvent.change(screen.getByLabelText('密码'), { target: { value: 'secret-123' } });
    });

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '进入家庭厨房' }));
      await Promise.resolve();
    });

    expect(login).toHaveBeenCalledWith('alice', 'secret-123');
    expect(screen.getByRole('alert').textContent).toBe('账号或密码不正确');
  });

  it('marks the submit button busy and disabled while loading', () => {
    mockUseAuth.mockReturnValue({ login: vi.fn(), isLoading: true });
    renderLogin();

    const submit = screen.getByRole('button', { name: '登录中…' }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(submit.getAttribute('aria-busy')).toBe('true');
  });
});
