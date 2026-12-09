export type CookStepActionKind = 'tomato' | 'pan' | 'tip' | 'timer' | 'bowl' | 'plate';

export type CookStepActionMeta = {
  kind: CookStepActionKind;
  label: string;
  toneClass: string;
};

const STEP_ACTION_META_MAP: Record<CookStepActionKind, CookStepActionMeta> = {
  tomato: { kind: 'tomato', label: '备菜切配', toneClass: 'ui-media-placeholder-category ui-media-placeholder-tone-veg' },
  pan: { kind: 'pan', label: '热锅翻炒', toneClass: 'ui-media-placeholder-category ui-media-placeholder-tone-dish' },
  tip: { kind: 'tip', label: '火候要领', toneClass: 'ui-media-placeholder-category ui-media-placeholder-tone-dairy' },
  timer: { kind: 'timer', label: '焖煮计时', toneClass: 'ui-media-placeholder-category ui-media-placeholder-tone-seafood' },
  bowl: { kind: 'bowl', label: '调味裹汁', toneClass: 'ui-media-placeholder-category ui-media-placeholder-tone-seasoning' },
  plate: { kind: 'plate', label: '出锅装盘', toneClass: 'ui-media-placeholder-category ui-media-placeholder-tone-meat' },
};

export function resolveCookStepActionMeta(icon?: string | null): CookStepActionMeta {
  const normalized = (icon ?? '').trim().toLowerCase();
  if (normalized === 'tomato' || normalized === 'prep' || normalized === 'leaf') return STEP_ACTION_META_MAP.tomato;
  if (normalized === 'tip' || normalized === 'sparkle' || normalized === 'flame') return STEP_ACTION_META_MAP.tip;
  if (normalized === 'timer' || normalized === 'clock' || normalized === 'simmer') return STEP_ACTION_META_MAP.timer;
  if (normalized === 'bowl' || normalized === 'seasoning') return STEP_ACTION_META_MAP.bowl;
  if (normalized === 'plate' || normalized === 'serve') return STEP_ACTION_META_MAP.plate;
  return STEP_ACTION_META_MAP.pan;
}

export function RecipeStepActionIllustration({ icon, className }: { icon?: string | null; className?: string }) {
  const { kind } = resolveCookStepActionMeta(icon);
  const svgClass = className ? `cook-step-illus-svg ${className}` : 'cook-step-illus-svg';

  if (kind === 'tomato') {
    return (
      <svg className={svgClass} viewBox="0 0 80 80" fill="none" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <ellipse cx="40" cy="65" rx="24" ry="3.2" fill="var(--media-placeholder-accent)" opacity="0.24" />
        <rect x="13" y="39" width="54" height="21" rx="7" fill="var(--media-placeholder-cream)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M14.5 52 H65.5 V53 A6 6 0 0 1 59.5 59 H20.5 A6 6 0 0 1 14.5 53 Z" fill="var(--media-placeholder-tint)" opacity="0.75" />
        <circle cx="21" cy="49.5" r="2.6" fill="var(--media-placeholder-bg-1)" stroke="var(--media-placeholder-ink)" strokeWidth="1.8" />
        <circle cx="34" cy="48.5" r="5" fill="var(--media-placeholder-tint)" stroke="var(--media-placeholder-ink)" strokeWidth="2" />
        <circle cx="34" cy="48.5" r="1.8" fill="var(--media-placeholder-cream)" />
        <circle cx="43.5" cy="51.5" r="4.2" fill="var(--media-placeholder-accent)" opacity="0.72" stroke="var(--media-placeholder-ink)" strokeWidth="1.9" />
        <path d="M36 33 L54 16 C57 19 59 25 55 31 L42 42 Z" fill="var(--surface)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M40 36 L52 24" stroke="var(--media-placeholder-tint)" strokeWidth="2.4" opacity="0.9" />
        <path d="M54 16 L63 10.5 C65 9.5 67 11.5 65.8 13.5 L57 22 Z" fill="var(--media-placeholder-accent)" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
        <circle cx="26" cy="26" r="2.3" fill="var(--media-placeholder-accent)" />
      </svg>
    );
  }

  if (kind === 'tip') {
    return (
      <svg className={svgClass} viewBox="0 0 80 80" fill="none" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <ellipse cx="40" cy="64.5" rx="22" ry="3.2" fill="var(--media-placeholder-accent)" opacity="0.24" />
        <path d="M40 15 C48 24 57 33 57 44 C57 53.5 49.5 60 40 60 C30.5 60 23 53.5 23 44 C23 36.5 27.5 30 32.5 25 C32.2 29.5 34.5 32 36.5 32.5 C35 26 37 19.5 40 15 Z" fill="var(--media-placeholder-tint)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M40 31 C45 36.5 48.5 41.5 48.5 47 C48.5 52.5 44.7 56.5 40 56.5 C35.3 56.5 31.5 52.5 31.5 47 C31.5 42.5 34.8 37.5 40 31 Z" fill="var(--media-placeholder-cream)" stroke="var(--media-placeholder-ink)" strokeWidth="1.9" />
        <path d="M20 62 H60" stroke="var(--media-placeholder-ink)" strokeWidth="2.4" />
        <path d="M26 62 L24 65.5 M54 62 L56 65.5" stroke="var(--media-placeholder-ink)" strokeWidth="2" />
        <path d="M61 15 L62.6 19.2 L66.8 20.8 L62.6 22.4 L61 26.6 L59.4 22.4 L55.2 20.8 L59.4 19.2 Z" fill="var(--media-placeholder-accent)" stroke="var(--media-placeholder-ink)" strokeWidth="1.3" />
      </svg>
    );
  }

  if (kind === 'timer') {
    return (
      <svg className={svgClass} viewBox="0 0 80 80" fill="none" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <ellipse cx="38" cy="64" rx="22" ry="3.2" fill="var(--media-placeholder-accent)" opacity="0.24" />
        <path d="M29 24 C27.5 20.5 31 18 29.5 14.5" stroke="var(--media-placeholder-accent)" strokeWidth="2.1" />
        <path d="M40 22 C38.5 18.5 42 16 40.5 12.5" stroke="var(--media-placeholder-accent)" strokeWidth="2.1" />
        <path d="M33 27.5 C33 24.5 39 24.5 39 27.5" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
        <path d="M16 36 C16 30.5 24 27.5 36 27.5 C48 27.5 56 30.5 56 36 Z" fill="var(--media-placeholder-tint)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M15.5 36 H12.5 C10.8 36 10.5 39.5 12.5 40 H16.5" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
        <path d="M56.5 36 H59.5 C61.2 36 61.5 39.5 59.5 40 H55.5" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
        <path d="M17 36 H55 V51 C55 56.5 49.5 60 36 60 C22.5 60 17 56.5 17 51 Z" fill="var(--media-placeholder-cream)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M22 44 H42" stroke="var(--media-placeholder-tint)" strokeWidth="3" />
        <circle cx="56.5" cy="51.5" r="12.5" fill="var(--media-placeholder-cream)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M56.5 51.5 L56.5 43.5 A8 8 0 0 1 63.5 55.5 Z" fill="var(--media-placeholder-tint)" />
        <path d="M56.5 44.5 V51.5 L61.5 54" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
        <path d="M54 36.5 H59" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
      </svg>
    );
  }

  if (kind === 'bowl') {
    return (
      <svg className={svgClass} viewBox="0 0 80 80" fill="none" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <ellipse cx="40" cy="64" rx="21" ry="3.2" fill="var(--media-placeholder-accent)" opacity="0.24" />
        <path d="M47 36 L63 18.5 C65 16.5 68 19 66 21.2 L51 39" fill="var(--media-placeholder-accent)" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
        <path d="M35 23 C35 23 39 28.5 39 31.2 A4 4 0 0 1 31 31.2 C31 28.5 35 23 35 23 Z" fill="var(--media-placeholder-accent)" stroke="var(--media-placeholder-ink)" strokeWidth="1.9" />
        <ellipse cx="39" cy="40" rx="23" ry="6.5" fill="var(--media-placeholder-tint)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M28 40 C32 38.2 44 38.2 49 40" stroke="var(--surface)" strokeWidth="2" opacity="0.85" />
        <path d="M16 40 C17.5 53 26 60 39 60 C52 60 60.5 53 62 40 C56 44.5 48 46.5 39 46.5 C30 46.5 22 44.5 16 40 Z" fill="var(--media-placeholder-cream)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M21 49.5 C26.5 52.5 33 53.8 39 53.8 C45 53.8 51.5 52.5 57 49.5" stroke="var(--media-placeholder-tint)" strokeWidth="2.4" />
        <path d="M30 60 H48 L49.5 63.2 H28.5 Z" fill="var(--media-placeholder-tint)" stroke="var(--media-placeholder-ink)" strokeWidth="2" />
      </svg>
    );
  }

  if (kind === 'plate') {
    return (
      <svg className={svgClass} viewBox="0 0 80 80" fill="none" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <ellipse cx="40" cy="62.5" rx="25" ry="3.4" fill="var(--media-placeholder-accent)" opacity="0.24" />
        <path d="M31 24 C29.5 20.5 33 17.8 31.5 14" stroke="var(--media-placeholder-accent)" strokeWidth="2" />
        <path d="M47 23 C45.5 19.5 49 16.8 47.5 13" stroke="var(--media-placeholder-accent)" strokeWidth="2" />
        <path d="M20 46 C22 33 30 27 40 27 C50 27 58 33 60 46 Z" fill="var(--media-placeholder-tint)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M26 42 C29 35.5 34 32.5 40 32" stroke="var(--surface)" strokeWidth="2.3" opacity="0.9" />
        <path d="M39 27.5 C35 22 39.5 18 44.5 21.5 C44.5 25.8 42 27.8 39 27.5 Z" fill="var(--success-soft)" stroke="var(--success)" strokeWidth="1.8" />
        <path d="M43 27.5 C46.5 22.5 52 24 50 28.5 C47.5 30.2 44.5 29.8 43 27.5 Z" fill="var(--success-soft)" stroke="var(--success)" strokeWidth="1.7" />
        <path d="M12 46 H68 C66.2 54.5 56 59 40 59 C24 59 13.8 54.5 12 46 Z" fill="var(--media-placeholder-cream)" stroke="var(--media-placeholder-ink)" strokeWidth="2.2" />
        <path d="M22 52 H58" stroke="var(--media-placeholder-accent)" strokeWidth="2.1" opacity="0.72" />
        <path d="M62 20 L63.3 23.2 L66.5 24.5 L63.3 25.8 L62 29 L60.7 25.8 L57.5 24.5 L60.7 23.2 Z" fill="var(--media-placeholder-accent)" />
      </svg>
    );
  }

  return (
    <svg className={svgClass} viewBox="0 0 80 80" fill="none" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
      <path d="M31 63 C29 59 32 56 33 54 C35 56 37 59 35 63 Z" fill="var(--warning)" stroke="var(--media-placeholder-ink)" strokeWidth="1.7" />
      <path d="M43 64 C40.5 59 44 55 46 52 C48.5 55 51 59 48.5 64 Z" fill="var(--accent)" stroke="var(--media-placeholder-ink)" strokeWidth="1.7" />
      <circle cx="31" cy="25" r="3.6" fill="var(--success-soft)" stroke="var(--success)" strokeWidth="1.8" />
      <ellipse cx="44" cy="21" rx="4.4" ry="2.8" transform="rotate(-22 44 21)" fill="var(--butter-soft)" stroke="var(--media-placeholder-ink)" strokeWidth="1.8" />
      <path d="M52 28 C55 25 58 26 57 30" stroke="var(--media-placeholder-accent)" strokeWidth="2" />
      <path d="M21 38 L10.5 32.5 C8.8 31.6 8.6 29.2 10.2 28.1 C11.4 27.2 13 27.5 14.5 28.4 L24 34 Z" fill="var(--media-placeholder-accent)" stroke="var(--media-placeholder-ink)" strokeWidth="2.1" />
      <path d="M19 36 H66 C64 49 54.5 55 42.5 55 C30.5 55 21 49 19 36 Z" fill="var(--media-placeholder-tint)" stroke="var(--media-placeholder-ink)" strokeWidth="2.3" />
      <path d="M21 36 H64 C62.5 41.5 54 43 42.5 43 C31 43 22.5 41.5 21 36 Z" fill="var(--media-placeholder-cream)" stroke="var(--media-placeholder-ink)" strokeWidth="1.8" />
      <path d="M27 45.5 C31 49.2 37 50.8 43 50.8" stroke="var(--surface)" strokeWidth="2.2" opacity="0.9" />
    </svg>
  );
}
