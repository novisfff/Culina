import { useId, useRef, useState, type FormEvent, type ReactNode } from 'react';
import { ShellIcon } from '../app/shellIcons';
import { useAuth } from '../auth/AuthContext';

export function AuthStatusScreen({
  eyebrow,
  title,
  description,
  children,
}: {
  eyebrow?: string;
  title: string;
  description: string;
  children?: ReactNode;
}) {
  return (
    <main className="login-shell">
      <section className="login-card">
        {eyebrow && (
          <div className="app-login-brand">
            <span className="app-login-brand-mark" aria-hidden="true">
              <ShellIcon name="logo" />
            </span>
            <p className="eyebrow">{eyebrow}</p>
          </div>
        )}
        <h1 className="app-login-title">{title}</h1>
        <p className="subtle">{description}</p>
        {children}
      </section>
    </main>
  );
}

function PasswordVisibilityIcon({ visible }: { visible: boolean }) {
  if (visible) {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M3 3l18 18" />
        <path d="M10.58 10.58a2 2 0 1 0 2.83 2.83" />
        <path d="M9.88 5.09A10.94 10.94 0 0 1 12 4.9c5.18 0 8.9 3.74 10 7.1a11.77 11.77 0 0 1-3.16 4.56" />
        <path d="M6.61 6.61A11.76 11.76 0 0 0 2 12c1.1 3.36 4.82 7.1 10 7.1 1.61 0 3.12-.36 4.46-1.01" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M2 12s3.72-7.1 10-7.1S22 12 22 12s-3.72 7.1-10 7.1S2 12 2 12Z" />
      <circle cx="12" cy="12" r="2.6" />
    </svg>
  );
}

export function LoginScreen() {
  const { login, isLoading } = useAuth();
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState('');
  const [invalidField, setInvalidField] = useState<'username' | 'password' | 'both' | null>(null);
  const usernameRef = useRef<HTMLInputElement | null>(null);
  const passwordRef = useRef<HTMLInputElement | null>(null);
  const usernameId = useId();
  const passwordId = useId();
  const errorId = useId();

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmedUsername = username.trim();
    if (!trimmedUsername) {
      setError('请输入用户名。');
      setInvalidField('username');
      usernameRef.current?.focus();
      return;
    }
    if (!password) {
      setError('请输入密码。');
      setInvalidField('password');
      passwordRef.current?.focus();
      return;
    }
    try {
      setError('');
      setInvalidField(null);
      await login(trimmedUsername, password);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '登录失败，请稍后再试');
      setInvalidField('both');
    }
  }

  const usernameInvalid = invalidField === 'username' || invalidField === 'both';
  const passwordInvalid = invalidField === 'password' || invalidField === 'both';

  return (
    <AuthStatusScreen
      eyebrow="Culina 家庭厨房"
      title="登录家庭厨房"
      description="使用家庭管理员或家庭成员账号登录。"
    >
      <form className="form-grid" onSubmit={handleSubmit} noValidate>
        <div className="app-login-field span-two">
          <label htmlFor={usernameId}>用户名</label>
          <input
            ref={usernameRef}
            id={usernameId}
            name="username"
            className="text-input"
            autoComplete="username"
            required
            aria-invalid={usernameInvalid || undefined}
            aria-describedby={usernameInvalid && error ? errorId : undefined}
            value={username}
            onChange={(event) => {
              setUsername(event.target.value);
              if (error) {
                setError('');
                setInvalidField(null);
              }
            }}
          />
        </div>
        <div className="app-login-field span-two">
          <label htmlFor={passwordId}>密码</label>
          <div className="app-login-password-field">
            <input
              ref={passwordRef}
              id={passwordId}
              name="password"
              className="text-input"
              type={showPassword ? 'text' : 'password'}
              autoComplete="current-password"
              required
              aria-invalid={passwordInvalid || undefined}
              aria-describedby={passwordInvalid && error ? errorId : undefined}
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
                if (error) {
                  setError('');
                  setInvalidField(null);
                }
              }}
            />
            <button
              type="button"
              className="app-login-password-toggle"
              aria-label={showPassword ? '隐藏明文' : '显示明文'}
              aria-pressed={showPassword}
              onClick={() => setShowPassword((current) => !current)}
            >
              <PasswordVisibilityIcon visible={showPassword} />
            </button>
          </div>
        </div>
        {error && (
          <p id={errorId} className="error-text span-two" role="alert">
            {error}
          </p>
        )}
        <button className="solid-button app-login-submit span-two" type="submit" disabled={isLoading} aria-busy={isLoading || undefined}>
          {isLoading ? '登录中…' : '进入家庭厨房'}
        </button>
      </form>
    </AuthStatusScreen>
  );
}
