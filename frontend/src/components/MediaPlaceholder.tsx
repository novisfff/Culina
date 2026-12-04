import { useEffect, useRef, useState } from 'react';
import { mediaAccessReferenceFromUrl, renewMediaUrl, shouldRenewMediaUrl } from '../lib/assets';

export type MediaPlaceholderState = 'empty' | 'loading' | 'error';

type CategoryPlaceholderTone =
  | 'veg'
  | 'dairy'
  | 'meat'
  | 'seafood'
  | 'fruit'
  | 'seasoning'
  | 'pantry';

const CATEGORY_TONE_CLASS_MAP: Record<CategoryPlaceholderTone, string> = {
  veg: 'ui-media-placeholder-tone-veg',
  dairy: 'ui-media-placeholder-tone-dairy',
  meat: 'ui-media-placeholder-tone-meat',
  seafood: 'ui-media-placeholder-tone-seafood',
  fruit: 'ui-media-placeholder-tone-fruit',
  seasoning: 'ui-media-placeholder-tone-seasoning',
  pantry: 'ui-media-placeholder-tone-pantry',
};

function resolveCategoryPlaceholderTone(category?: string | null): CategoryPlaceholderTone | null {
  const normalized = (category ?? '').trim();
  if (!normalized) return null;
  if (/蔬|菜|菌|菇|绿叶|豆苗/.test(normalized)) return 'veg';
  if (/蛋|奶|乳|芝士|黄油/.test(normalized)) return 'dairy';
  if (/肉|禽|牛|猪|羊|鸡|鸭|熟食/.test(normalized)) return 'meat';
  if (/水产|海|鱼|虾|蟹|贝/.test(normalized)) return 'seafood';
  if (/果(?!干)/.test(normalized)) return 'fruit';
  if (/调料|调味|酱|油|盐|醋|香料/.test(normalized)) return 'seasoning';
  return 'pantry';
}

function CategoryPlaceholderIcon({ tone }: { tone: CategoryPlaceholderTone }) {
  if (tone === 'veg') {
    return (
      <svg viewBox="0 0 64 64" focusable="false" className="media-placeholder-category-icon">
        <path d="M18 46c2-18 14-28 28-28-1 16-11 27-28 28Z" />
        <path d="M18 46c7-8 14-14 23-20" />
        <path d="M27 36v-8M34 32h7" />
      </svg>
    );
  }
  if (tone === 'dairy') {
    return (
      <svg viewBox="0 0 64 64" focusable="false" className="media-placeholder-category-icon">
        <path d="M24 16h12l2 7v23a4 4 0 0 1-4 4h-8a4 4 0 0 1-4-4V23l2-7Z" />
        <path d="M23 27h14" />
        <path d="M44 31c4.5 0 7.5 6 7.5 11.5A7.5 7.5 0 0 1 36.5 42.5C36.5 37 39.5 31 44 31Z" />
      </svg>
    );
  }
  if (tone === 'meat') {
    return (
      <svg viewBox="0 0 64 64" focusable="false" className="media-placeholder-category-icon">
        <path d="M19 36c0-10 8-18 19-18 6 0 10 3 10 8 0 6-4 9-7 13-3 5-6 9-13 9-6 0-9-5-9-12Z" />
        <circle cx="38" cy="27" r="4" />
      </svg>
    );
  }
  if (tone === 'seafood') {
    return (
      <svg viewBox="0 0 64 64" focusable="false" className="media-placeholder-category-icon">
        <path d="M16 32c6-9 17-12 28-6l7-6v24l-7-6c-11 6-22 3-28-6Z" />
        <circle cx="25" cy="30" r="1.8" />
        <path d="M33 25c-2 4-2 10 0 14" />
      </svg>
    );
  }
  if (tone === 'fruit') {
    return (
      <svg viewBox="0 0 64 64" focusable="false" className="media-placeholder-category-icon">
        <circle cx="32" cy="36" r="14" />
        <path d="M32 22c0-4 3-7 7-7" />
        <path d="M31 22c-3-4-7-5-10-4 1 4 4 6 10 4Z" />
      </svg>
    );
  }
  if (tone === 'seasoning') {
    return (
      <svg viewBox="0 0 64 64" focusable="false" className="media-placeholder-category-icon">
        <path d="M27 16h10v6l5 6v18a4 4 0 0 1-4 4H26a4 4 0 0 1-4-4V28l5-6v-6Z" />
        <path d="M25 16h14M22 34h20" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 64 64" focusable="false" className="media-placeholder-category-icon">
      <path d="M16 33h32a16 16 0 0 1-32 0Z" />
      <path d="M24 49h16M25 25c0-3 2-5 2-8M32 25c0-3 2-5 2-8M39 25c0-3 2-5 2-8" />
    </svg>
  );
}

const DEFAULT_MEDIA_PLACEHOLDER_LABELS: Record<MediaPlaceholderState, string> = {
  empty: '还没有图片',
  loading: '图片加载中',
  error: '图片加载失败',
};

function LoadingPlaceholderIcon() {
  return (
    <svg viewBox="0 0 72 72" focusable="false" className="media-placeholder-loading-icon">
      <rect className="media-placeholder-frame" x="13" y="15" width="46" height="42" rx="12" />
      <circle className="media-placeholder-sun" cx="47" cy="27" r="4" />
      <path className="media-placeholder-hill" d="m19 49 11-12 8 8 6-6 9 10" />
      <path className="media-placeholder-leaf" d="M27 31c-1-7 4-12 12-13 0 8-4 13-12 13Z" />
      <path className="media-placeholder-leaf-line" d="M28 30c3-4 6-7 10-10" />
    </svg>
  );
}

function EmptyPlaceholderIcon() {
  return (
    <svg viewBox="0 0 72 72" focusable="false" className="media-placeholder-empty-icon">
      <rect className="media-placeholder-frame" x="13" y="15" width="46" height="42" rx="12" />
      <circle className="media-placeholder-sun" cx="47" cy="27" r="4" />
      <path className="media-placeholder-hill" d="m19 49 11-12 8 8 6-6 9 10" />
      <path className="media-placeholder-leaf" d="M27 31c-1-7 4-12 12-13 0 8-4 13-12 13Z" />
      <path className="media-placeholder-leaf-line" d="M28 30c3-4 6-7 10-10" />
      <path className="media-placeholder-empty-slash-backdrop" d="M17 18 55 56" />
      <path className="media-placeholder-empty-slash" d="M17 18 55 56" />
    </svg>
  );
}

function ErrorPlaceholderIcon() {
  return (
    <svg viewBox="0 0 72 72" focusable="false" className="media-placeholder-error-icon">
      <path className="media-placeholder-error-frame" d="M56 47v-18c0-8-6-14-14-14H28c-8 0-14 6-14 14v15c0 8 6 14 14 14h18" />
      <path className="media-placeholder-error-hill" d="m20 49 11-12 8 8 6-6 8 9" />
      <path className="media-placeholder-error-leaf" d="M27 31c-1-7 4-12 12-13 0 8-4 13-12 13Z" />
      <path className="media-placeholder-error-leaf-line" d="M28 30c3-4 6-7 10-10" />
      <path className="media-placeholder-error-crack" d="M44 15l8 9-5 7 7 7-2 10" />
      <circle className="media-placeholder-error-badge" cx="51" cy="51" r="9" />
      <path className="media-placeholder-error-mark" d="M51 46v6" />
      <circle className="media-placeholder-error-mark" cx="51" cy="56" r="1.2" />
    </svg>
  );
}

function MediaPlaceholderIcon({
  state,
  categoryTone,
}: {
  state: MediaPlaceholderState;
  categoryTone: CategoryPlaceholderTone | null;
}) {
  if (state === 'loading') return <LoadingPlaceholderIcon />;
  if (state === 'error') return <ErrorPlaceholderIcon />;
  if (categoryTone) return <CategoryPlaceholderIcon tone={categoryTone} />;
  return <EmptyPlaceholderIcon />;
}

export function MediaPlaceholder(props: {
  className?: string;
  state?: MediaPlaceholderState;
  label?: string;
  showLabel?: boolean;
  category?: string | null;
}) {
  const state = props.state ?? 'empty';
  const categoryTone = state === 'empty' ? resolveCategoryPlaceholderTone(props.category) : null;
  const label = props.label ?? DEFAULT_MEDIA_PLACEHOLDER_LABELS[state];
  const className = [
    'media-placeholder',
    `state-${state}`,
    categoryTone ? 'ui-media-placeholder-category' : undefined,
    categoryTone ? CATEGORY_TONE_CLASS_MAP[categoryTone] : undefined,
    props.className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <span className={className} aria-hidden="true" data-state={state}>
      {state === 'loading' && <span className="media-placeholder-glow" />}
      <MediaPlaceholderIcon state={state} categoryTone={categoryTone} />
      {props.showLabel !== false && <span className="media-placeholder-label">{label}</span>}
      {state === 'loading' && (
        <>
          <span className="media-placeholder-spark media-placeholder-spark-a" />
          <span className="media-placeholder-spark media-placeholder-spark-b" />
        </>
      )}
    </span>
  );
}

export function MediaWithPlaceholder(props: {
  src?: string | null;
  alt: string;
  className?: string;
  imageClassName?: string;
  srcSet?: string;
  sizes?: string;
  fallbackSrc?: string | null;
  loading?: 'eager' | 'lazy';
  decoding?: 'async' | 'auto' | 'sync';
  showLabel?: boolean;
  emptyLabel?: string;
  loadingLabel?: string;
  errorLabel?: string;
  category?: string | null;
  ariaHidden?: boolean;
  onLoadError?: () => void;
}) {
  const [activeSrc, setActiveSrc] = useState(props.src ?? null);
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const renewalAttempted = useRef(false);
  const sourceGeneration = useRef(0);
  const imageLoading = props.loading ?? 'lazy';

  const applyTerminalFailure = () => {
    if (props.fallbackSrc && activeSrc !== props.fallbackSrc) {
      setActiveSrc(props.fallbackSrc);
      setLoaded(false);
      return;
    }
    setLoaded(false);
    setFailed(true);
    props.onLoadError?.();
  };

  const renewActiveSource = async (source: string, generation: number): Promise<boolean> => {
    if (renewalAttempted.current || !mediaAccessReferenceFromUrl(source)) return false;
    renewalAttempted.current = true;
    try {
      const renewed = await renewMediaUrl(source);
      if (generation !== sourceGeneration.current) return true;
      if (!renewed || renewed === source) return false;
      setActiveSrc(renewed);
      setFailed(false);
      setLoaded(false);
      return true;
    } catch {
      return generation !== sourceGeneration.current;
    }
  };

  useEffect(() => {
    const generation = sourceGeneration.current + 1;
    sourceGeneration.current = generation;
    const source = props.src ?? null;
    renewalAttempted.current = false;
    const img = imgRef.current;
    const alreadyLoaded = Boolean(
      source &&
        img &&
        img.getAttribute('src') === source &&
        img.complete &&
        img.naturalWidth > 0,
    );
    setActiveSrc(source);
    setFailed(false);
    setLoaded(alreadyLoaded);
    if (source && imageLoading === 'eager' && shouldRenewMediaUrl(source)) {
      void renewActiveSource(source, generation).then((renewed) => {
        if (!renewed) applyTerminalFailure();
      });
    }
    return () => {
      if (sourceGeneration.current === generation) {
        sourceGeneration.current += 1;
      }
    };
  }, [imageLoading, props.src]);

  useEffect(() => {
    const img = imgRef.current;
    if (
      activeSrc &&
      !failed &&
      !loaded &&
      img &&
      img.getAttribute('src') === activeSrc &&
      img.complete &&
      img.naturalWidth > 0
    ) {
      setLoaded(true);
    }
  }, [activeSrc, failed, loaded]);

  const state: MediaPlaceholderState | 'loaded' = !activeSrc ? 'empty' : failed ? 'error' : loaded ? 'loaded' : 'loading';
  const label =
    state === 'empty'
      ? props.emptyLabel
      : state === 'loading'
        ? props.loadingLabel
        : state === 'error'
          ? props.errorLabel
          : undefined;
  const wrapperClassName = [
    'media-with-placeholder',
    `is-${state}`,
    props.className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <span className={wrapperClassName} data-state={state}>
      {state !== 'loaded' && (
        <MediaPlaceholder
          state={state}
          label={label}
          showLabel={props.showLabel}
          category={props.category}
        />
      )}
      {activeSrc && !failed && (
        <img
          ref={imgRef}
          src={activeSrc}
          srcSet={activeSrc === props.src ? props.srcSet : undefined}
          sizes={activeSrc === props.src ? props.sizes : undefined}
          alt={props.alt}
          className={props.imageClassName}
          loading={imageLoading}
          decoding={props.decoding}
          aria-hidden={props.ariaHidden}
          onLoad={() => setLoaded(true)}
          onError={() => {
            if (mediaAccessReferenceFromUrl(activeSrc) && !renewalAttempted.current) {
              void renewActiveSource(activeSrc, sourceGeneration.current).then((renewed) => {
                if (!renewed) applyTerminalFailure();
              });
              return;
            }
            applyTerminalFailure();
          }}
        />
      )}
    </span>
  );
}
