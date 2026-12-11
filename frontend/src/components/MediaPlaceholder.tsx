import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  mediaAccessReferenceFromUrl,
  renewMediaAsset,
  resolveMediaUrl,
  shouldRenewMediaUrl,
} from '../lib/assets';

export type MediaPlaceholderState = 'empty' | 'loading' | 'error';

type CategoryPlaceholderTone =
  | 'veg'
  | 'dairy'
  | 'meat'
  | 'seafood'
  | 'fruit'
  | 'seasoning'
  | 'pantry'
  | 'dish'
  | 'snack';

const CATEGORY_TONE_CLASS_MAP: Record<CategoryPlaceholderTone, string> = {
  veg: 'ui-media-placeholder-tone-veg',
  dairy: 'ui-media-placeholder-tone-dairy',
  meat: 'ui-media-placeholder-tone-meat',
  seafood: 'ui-media-placeholder-tone-seafood',
  fruit: 'ui-media-placeholder-tone-fruit',
  seasoning: 'ui-media-placeholder-tone-seasoning',
  pantry: 'ui-media-placeholder-tone-pantry',
  dish: 'ui-media-placeholder-tone-dish',
  snack: 'ui-media-placeholder-tone-snack',
};

export function resolveCategoryPlaceholderTone(category?: string | null): CategoryPlaceholderTone | null {
  const normalized = (category ?? '').trim();
  if (!normalized) return null;
  if (/家常菜|快手菜|下饭菜|成品菜|预制菜|菜品|热菜|凉菜|熟食|外卖|便当|成品|速食|简餐|汤羹|汤品/.test(normalized)) {
    return 'dish';
  }
  if (/零食|饮品|饮料|咖啡|茶|烘焙|甜点|点心|饼干|蛋糕|糖果|雪糕|冰淇淋|奶茶|果汁/.test(normalized)) {
    return 'snack';
  }
  if (/罐头|腌菜|干货|坚果|果干/.test(normalized)) {
    return 'pantry';
  }
  if (/蔬|菜|菌|菇|绿叶|豆苗/.test(normalized)) return 'veg';
  if (/蛋|奶|乳|芝士|黄油|酸奶|奶酪/.test(normalized)) return 'dairy';
  if (/肉|禽|牛|猪|羊|鸡|鸭|鹅|排骨|培根|火腿|香肠/.test(normalized)) return 'meat';
  if (/水产|海|鱼|虾|蟹|贝|螺|鱿|鲍/.test(normalized)) return 'seafood';
  if (/果(?!干)/.test(normalized)) return 'fruit';
  if (/调料|调味|酱|油|盐|醋|香料|料酒/.test(normalized)) return 'seasoning';
  return 'pantry';
}

function CategoryPlaceholderIcon({ tone }: { tone: CategoryPlaceholderTone }) {
  if (tone === 'veg') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <ellipse cx="41" cy="65" rx="19" ry="3.2" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
        <path d="M35 55 C21 53 15 41 18 28 C29 29 37 37 38 49 Z" fill="var(--media-placeholder-tint)" strokeWidth="2.1" />
        <path d="M33 49 C28 43 24 38 22 33" strokeWidth="1.7" opacity="0.72" />
        <path d="M27 57 C28 34 42 18 62 17 C61 38 48 55 27 57 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M29 55 C39 46 50 35 60 19 C59 37 47 52 29 55 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.72" />
        <path d="M22 62 C26 56 38 41 53 26" strokeWidth="2.1" />
        <path d="M36 45 C36 39 37 35 39 31" strokeWidth="1.8" opacity="0.8" />
        <path d="M42 39 C47 39 51 38 54 36" strokeWidth="1.8" opacity="0.8" />
        <circle cx="49" cy="25" r="2.2" fill="#FFFFFF" stroke="none" opacity="0.92" />
      </svg>
    );
  }
  if (tone === 'dairy') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <ellipse cx="41" cy="64.5" rx="22" ry="3.4" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
        <path d="M26 16 H39 L40 22.5 C43.5 25 45 28.5 45 33 V55 A6 6 0 0 1 39 61 H26 A6 6 0 0 1 20 55 V33 C20 28.5 21.5 25 25 22.5 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M21.2 35 C25.5 33 30 37 35.5 35 C39 33.8 41.8 34.4 43.8 35.4 V55 A4.8 4.8 0 0 1 39 59.8 H26 A4.8 4.8 0 0 1 21.2 55 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.82" />
        <rect x="23.5" y="40.5" width="18" height="11" rx="3.5" fill="#FFFFFF" strokeWidth="1.6" opacity="0.92" />
        <path d="M27.5 46 H37.5" stroke="var(--media-placeholder-accent)" strokeWidth="2.1" />
        <rect x="24" y="13.5" width="17" height="5" rx="2.4" fill="var(--media-placeholder-accent)" strokeWidth="2" />
        <path d="M24.2 31 V36.5" stroke="#FFFFFF" strokeWidth="2.2" opacity="0.9" />
        <path d="M52.5 35 C58.5 35 63.5 44.5 63.5 51.5 C63.5 57.6 58.6 62 52.5 62 C46.4 62 41.5 57.6 41.5 51.5 C41.5 44.5 46.5 35 52.5 35 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M55 37.5 C59.8 41 62 47 62 51.5 C62 56.8 57.8 60.5 52.5 60.5 C49.5 60.5 46.8 59.3 45 57.3 C51.2 57.8 57.2 53.6 57.4 45.8 C57.5 42.6 56.6 39.8 55 37.5 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.85" />
        <path d="M47 45.5 C47.6 43 49 41 50.6 39.8" stroke="#FFFFFF" strokeWidth="2.2" opacity="0.95" />
      </svg>
    );
  }
  if (tone === 'meat') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <ellipse cx="40" cy="64" rx="22" ry="3.4" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
        <path d="M17 45 C17 55.5 24 61 36 61 C47.5 61 52.5 55.5 57 49.5 C61 44.5 64 41 64 35.5 V30.5 C64 23 57.5 18 48.5 18 C34 18 17 28 17 40.5 Z" fill="var(--media-placeholder-accent)" fillOpacity="0.58" strokeWidth="2.2" />
        <path d="M17 40.5 C17 50.2 24 55.2 35.5 55.2 C46.5 55.2 51.5 50.2 56 44.5 C60 39.6 64 36.2 64 30.5 C64 23 57.5 18 48.5 18 C34 18 17 28 17 40.5 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M22.2 40.2 C22.2 46.8 27.5 50.5 35.5 50.5 C44.2 50.5 48.5 46.3 52.5 41.3 C55.8 37.2 59 34.4 59 30.4 C59 25.4 54.4 22.4 48.2 22.4 C36.6 22.4 22.2 30.4 22.2 40.2 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.92" />
        <circle cx="48" cy="31.5" r="6.2" fill="var(--media-placeholder-cream)" strokeWidth="2" />
        <circle cx="48" cy="31.5" r="2.2" fill="var(--media-placeholder-accent)" stroke="none" />
        <path d="M29 44 C32.5 41.5 35.5 41.5 39 43" stroke="#FFFFFF" strokeWidth="2" opacity="0.92" />
        <path d="M28 37 C31 35 34.2 34.4 37.5 35.2" stroke="#FFFFFF" strokeWidth="1.9" opacity="0.88" />
      </svg>
    );
  }
  if (tone === 'seafood') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <path d="M18 62.5 Q25.5 59.5 33 62.5 T48 62.5 T63 62.5" stroke="var(--media-placeholder-accent)" strokeWidth="2" opacity="0.62" />
        <path d="M31 27.5 C36 20 45 19.5 50 26.5 Z" fill="var(--media-placeholder-tint)" strokeWidth="2" />
        <path d="M36 52.5 C39.5 57 44.5 57 47.5 52 Z" fill="var(--media-placeholder-tint)" strokeWidth="1.9" />
        <path d="M54.5 40 L65.5 29 C67 34.5 67 45.5 65.5 51 Z" fill="var(--media-placeholder-tint)" strokeWidth="2.1" />
        <path d="M15 40.5 C21.5 27.5 42 24.5 56 38.5 C57.2 39.7 57.2 41.3 56 42.5 C42 56.5 21.5 53.5 15 40.5 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M17.2 39.5 C24 28.5 42 26.4 54.4 39 C45 41.8 29 41.6 17.2 39.5 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.72" />
        <path d="M32 32.5 C29.5 37 29.5 44 32 48.5" strokeWidth="2" />
        <path d="M39.5 36.5 C38 39 38 42 39.5 44.5" strokeWidth="1.7" opacity="0.58" />
        <path d="M45.5 37.2 C44.2 39.2 44.2 41.8 45.5 43.8" strokeWidth="1.7" opacity="0.58" />
        <circle cx="24.2" cy="38.2" r="2.6" fill="currentColor" stroke="none" />
        <circle cx="23.5" cy="37.4" r="0.9" fill="#FFFFFF" stroke="none" />
        <circle cx="15" cy="28" r="2.6" fill="var(--media-placeholder-cream)" strokeWidth="1.6" />
        <circle cx="20.5" cy="22.5" r="1.7" fill="var(--media-placeholder-tint)" strokeWidth="1.4" />
      </svg>
    );
  }
  if (tone === 'fruit') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <ellipse cx="40" cy="64.5" rx="18" ry="3.2" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
        <path d="M41.5 25 C45 16.5 54 14.5 60.5 18 C57 25.5 49 28 41.5 25 Z" fill="#CFE5CC" stroke="#4D804F" strokeWidth="2" />
        <path d="M40 27.5 C39.5 21.5 41 17 44 14.5" strokeWidth="2.2" />
        <path d="M40 28 C34 24.5 22 26.5 20.5 39 C19 51 28 62.2 37 61.5 C38.8 61.3 39.5 60.5 40 60.5 C40.5 60.5 41.2 61.3 43 61.5 C52 62.2 61 51 59.5 39 C58 26.5 46 24.5 40 28 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M44 27.8 C52 27.8 58 33.2 58.2 40.4 C58.4 49.8 50.8 60 42.6 60 C39.8 60 38.2 59.2 36.8 58.5 C46.5 57 52.8 48.2 52 38.5 C51.5 33.4 48.5 29.8 44 27.8 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.88" />
        <path d="M35.5 29.5 Q40 31.8 44.5 29.5" strokeWidth="1.6" opacity="0.55" />
        <path d="M26.5 39.5 C26.8 35.5 29 32.5 32 31.2" stroke="#FFFFFF" strokeWidth="2.4" opacity="0.95" />
        <circle cx="26.5" cy="44.2" r="1.4" fill="#FFFFFF" stroke="none" opacity="0.95" />
      </svg>
    );
  }
  if (tone === 'seasoning') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <ellipse cx="40.5" cy="64" rx="22.5" ry="3.3" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
        <rect x="26" y="13.5" width="11" height="5.5" rx="2.2" fill="var(--media-placeholder-accent)" strokeWidth="2" />
        <path d="M27.5 19 H35.5 V25 L41.5 32.5 C42.8 34.2 43.5 36.2 43.5 38.5 V55.5 A5.5 5.5 0 0 1 38 61 H25 A5.5 5.5 0 0 1 19.5 55.5 V38.5 C19.5 36.2 20.2 34.2 21.5 32.5 L27.5 25 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M20.8 40 C26 38.4 31 41.6 36.5 40 C39.2 39.2 41 39.5 42.2 40.2 V55.5 A4.2 4.2 0 0 1 38 59.7 H25 A4.2 4.2 0 0 1 20.8 55.5 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.9" />
        <rect x="24" y="42" width="15" height="11" rx="3" fill="#FFFFFF" strokeWidth="1.6" />
        <path d="M27.5 46 H35.5 M29 49.5 H34" stroke="var(--media-placeholder-accent)" strokeWidth="1.7" />
        <path d="M26 24.5 H37" strokeWidth="2" />
        <path d="M47 41 H59 C60.8 41 62 42.5 62 44.5 V56 A5 5 0 0 1 57 61 H49 A5 5 0 0 1 44 56 V44.5 C44 42.5 45.2 41 47 41 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.1" />
        <path d="M45.2 50 H60.8 V56 A3.8 3.8 0 0 1 57 59.8 H49 A3.8 3.8 0 0 1 45.2 56 Z" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.72" />
        <path d="M46 41 C46 36 49 33.5 53 33.5 C57 33.5 60 36 60 41 Z" fill="var(--media-placeholder-accent)" fillOpacity="0.88" strokeWidth="2" />
        <circle cx="50.5" cy="37.4" r="0.9" fill="#FFFFFF" stroke="none" />
        <circle cx="53" cy="36.6" r="0.9" fill="#FFFFFF" stroke="none" />
        <circle cx="55.5" cy="37.4" r="0.9" fill="#FFFFFF" stroke="none" />
      </svg>
    );
  }
  if (tone === 'dish') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <ellipse cx="40" cy="63.5" rx="23" ry="3.4" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
        <path d="M33 23.5 C31.2 20.2 34.8 17.5 33 14" stroke="var(--media-placeholder-accent)" strokeWidth="2" opacity="0.82" />
        <path d="M47 23.5 C45.2 20.2 48.8 17.5 47 14" stroke="var(--media-placeholder-accent)" strokeWidth="2" opacity="0.82" />
        <circle cx="40" cy="26.5" r="4" fill="var(--media-placeholder-cream)" strokeWidth="2.1" />
        <path d="M18 49 C18 36 27.8 29.5 40 29.5 C52.2 29.5 62 36 62 49 Z" fill="var(--media-placeholder-tint)" strokeWidth="2.2" />
        <path d="M24.5 43.5 C26.2 38 30.2 34.8 35 33.8" stroke="#FFFFFF" strokeWidth="2.4" opacity="0.92" />
        <path d="M17.5 49 H14.5 C12.8 49 12 50.2 12.5 51.8 C13 53.2 14.5 53.8 16.5 53.8 H18.5" strokeWidth="2.1" />
        <path d="M62.5 49 H65.5 C67.2 49 68 50.2 67.5 51.8 C67 53.2 65.5 53.8 63.5 53.8 H61.5" strokeWidth="2.1" />
        <path d="M16.5 49 H63.5 C62.5 56.5 55.8 60.5 40 60.5 C24.2 60.5 17.5 56.5 16.5 49 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <path d="M24 54.5 H56" stroke="var(--media-placeholder-accent)" strokeWidth="2" opacity="0.72" />
      </svg>
    );
  }
  if (tone === 'snack') {
    return (
      <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
        <ellipse cx="41" cy="64" rx="22.5" ry="3.3" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
        <path d="M31 24 C29.5 21 32.5 18.5 31 15.5" stroke="var(--media-placeholder-accent)" strokeWidth="1.9" opacity="0.8" />
        <path d="M38.5 23 C37 20 40 17.5 38.5 14.5" stroke="var(--media-placeholder-accent)" strokeWidth="1.9" opacity="0.8" />
        <path d="M22.5 35.5 H18.5 C15.2 35.5 13.5 38 13.5 41.5 C13.5 45 15.2 47.5 18.5 47.5 H22.5" strokeWidth="2.2" />
        <path d="M22.5 30 H47.5 V50.5 C47.5 56.5 42.8 61 35 61 C27.2 61 22.5 56.5 22.5 50.5 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.2" />
        <rect x="23.7" y="38.5" width="22.6" height="12.5" fill="var(--media-placeholder-tint)" stroke="none" opacity="0.82" />
        <path d="M23.5 38.5 H46.5 M23.5 51 H46.5" strokeWidth="1.4" opacity="0.35" />
        <circle cx="53.5" cy="50" r="11.5" fill="var(--media-placeholder-tint)" strokeWidth="2.2" />
        <circle cx="53.5" cy="50" r="8.4" fill="var(--media-placeholder-cream)" stroke="none" opacity="0.58" />
        <circle cx="50" cy="46.5" r="1.5" fill="currentColor" stroke="none" />
        <circle cx="56.8" cy="47.5" r="1.4" fill="currentColor" stroke="none" />
        <circle cx="52.8" cy="53.2" r="1.6" fill="currentColor" stroke="none" />
        <circle cx="57.2" cy="53" r="1.1" fill="currentColor" stroke="none" opacity="0.72" />
      </svg>
    );
  }
  return (
    <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-category-icon">
      <ellipse cx="40" cy="64" rx="20" ry="3.2" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.24" />
      <path d="M31 24 C29.5 21 32.5 18.5 31 15.5" stroke="var(--media-placeholder-accent)" strokeWidth="1.9" opacity="0.78" />
      <path d="M40 22 C38.5 19 41.5 16.5 40 13.5" stroke="var(--media-placeholder-accent)" strokeWidth="1.9" opacity="0.78" />
      <path d="M40 35.5 L62 21.5" strokeWidth="2.1" />
      <path d="M44.5 37.5 L64 28" strokeWidth="2.1" />
      <path d="M21 40 C22.5 30 30.5 25.5 40 25.5 C49.5 25.5 57.5 30 59 40 Z" fill="var(--media-placeholder-cream)" strokeWidth="2.1" />
      <path d="M32 32.5 H34 M40 30.5 H42.5 M45.5 35 H47.5 M35.5 36.2 H37.5" stroke="var(--media-placeholder-accent)" strokeWidth="2" opacity="0.8" />
      <path d="M16.5 39.5 H63.5 C62.5 51.5 53.5 58.8 40 58.8 C26.5 58.8 17.5 51.5 16.5 39.5 Z" fill="var(--media-placeholder-tint)" strokeWidth="2.2" />
      <path d="M19.2 45.2 H60.8" stroke="var(--media-placeholder-cream)" strokeWidth="3.2" opacity="0.82" />
      <path d="M19.2 45.2 H60.8" strokeWidth="1.4" opacity="0.35" />
      <path d="M31 58.5 H49 L50.5 62.5 H29.5 Z" fill="var(--media-placeholder-cream)" strokeWidth="2" />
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
    <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-loading-icon">
      <ellipse cx="40" cy="64.5" rx="21" ry="3.2" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.22" />
      <rect className="media-placeholder-frame" x="17" y="20" width="46" height="40" rx="10.5" strokeWidth="2.2" />
      <circle className="media-placeholder-sun" cx="50" cy="31.5" r="5" strokeWidth="1.8" />
      <path className="media-placeholder-hill-fill" d="M18.2 51.5 L30.5 39.5 C32 38 34.2 38 35.7 39.5 L42.5 46.2 L47.2 42 C48.7 40.7 51 40.7 52.4 42.1 L61.8 51.5 V52.5 A7.5 7.5 0 0 1 54.3 58.8 H25.7 A7.5 7.5 0 0 1 18.2 52.5 Z" stroke="none" />
      <path className="media-placeholder-hill" d="M18.5 51.5 L30.5 39.5 C32 38 34.2 38 35.7 39.5 L42.5 46.2 L47.2 42 C48.7 40.7 51 40.7 52.4 42.1 L61.5 51.5" strokeWidth="1.9" />
      <path className="media-placeholder-leaf" d="M25.5 34.5 C25 27.5 30 23.8 37.5 23.5 C37 30.8 32.2 34.8 25.5 34.5 Z" strokeWidth="1.8" />
      <path className="media-placeholder-loading-star" d="M64 14 L65.4 17.6 L69 19 L65.4 20.4 L64 24 L62.6 20.4 L59 19 L62.6 17.6 Z" stroke="none" />
    </svg>
  );
}

function EmptyPlaceholderIcon() {
  return (
    <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-empty-icon">
      <ellipse cx="40" cy="64.5" rx="22" ry="3.2" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.22" />
      <rect className="media-placeholder-back-frame" x="19" y="17" width="44" height="39" rx="10" transform="rotate(-5 41 36.5)" strokeWidth="1.8" />
      <rect className="media-placeholder-frame" x="17" y="20" width="46" height="40" rx="10.5" strokeWidth="2.2" />
      <circle className="media-placeholder-sun" cx="50" cy="31.5" r="4.8" strokeWidth="1.7" />
      <path className="media-placeholder-hill-fill" d="M18.2 51.5 L30.5 39.5 C32 38 34.2 38 35.7 39.5 L42.5 46.2 L47.2 42 C48.7 40.7 51 40.7 52.4 42.1 L61.8 51.5 V52.5 A7.5 7.5 0 0 1 54.3 58.8 H25.7 A7.5 7.5 0 0 1 18.2 52.5 Z" stroke="none" />
      <path className="media-placeholder-hill" d="M18.5 51.5 L30.5 39.5 C32 38 34.2 38 35.7 39.5 L42.5 46.2 L47.2 42 C48.7 40.7 51 40.7 52.4 42.1 L61.5 51.5" strokeWidth="1.9" />
      <path className="media-placeholder-leaf" d="M25.5 34.5 C25 27.5 30 23.8 37.5 23.5 C37 30.8 32.2 34.8 25.5 34.5 Z" strokeWidth="1.8" />
      <path className="media-placeholder-leaf-line" d="M26.5 33.8 C29.2 30.8 32 28.2 35.5 26" strokeWidth="1.5" />
    </svg>
  );
}

function ErrorPlaceholderIcon() {
  return (
    <svg viewBox="0 0 80 80" focusable="false" className="media-placeholder-error-icon">
      <ellipse cx="38" cy="64.5" rx="20" ry="3.2" fill="var(--media-placeholder-accent)" stroke="none" opacity="0.22" />
      <path className="media-placeholder-error-frame" d="M58 43 V29.5 A9.5 9.5 0 0 0 48.5 20 H25.5 A9.5 9.5 0 0 0 16 29.5 V49.5 A9.5 9.5 0 0 0 25.5 59 H44" strokeWidth="2.2" />
      <path className="media-placeholder-error-hill-fill" d="M17.2 51.5 L29 40 C30.4 38.6 32.6 38.6 34 40 L40 46 L44.5 42 L45 57.8 H25.5 A8.2 8.2 0 0 1 17.2 51.5 Z" stroke="none" />
      <path className="media-placeholder-error-hill" d="M17.4 51.5 L29 40 C30.4 38.6 32.6 38.6 34 40 L40 46 L44.5 42" strokeWidth="1.9" />
      <path className="media-placeholder-error-crack" d="M44 20 L48.5 27.5 L44.2 33.5 L49 39" strokeWidth="2" />
      <circle className="media-placeholder-error-badge" cx="54.5" cy="52.5" r="10.5" strokeWidth="2.2" />
      <path className="media-placeholder-error-mark" d="M54.5 47.8 V53.2" strokeWidth="2.4" />
      <circle className="media-placeholder-error-dot" cx="54.5" cy="57" r="1.4" stroke="none" />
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

const COMPACT_PLACEHOLDER_THRESHOLD_PX = 72;

export function MediaPlaceholder(props: {
  className?: string;
  state?: MediaPlaceholderState;
  label?: string;
  showLabel?: boolean;
  category?: string | null;
}) {
  const rootRef = useRef<HTMLSpanElement | null>(null);
  const [isCompact, setIsCompact] = useState(false);

  useLayoutEffect(() => {
    const element = rootRef.current;
    if (!element) return;
    const updateCompact = () => {
      const rect = element.getBoundingClientRect();
      if (rect.width === 0 && rect.height === 0) return;
      const nextCompact =
        rect.width <= COMPACT_PLACEHOLDER_THRESHOLD_PX || rect.height <= COMPACT_PLACEHOLDER_THRESHOLD_PX;
      setIsCompact((previous) => (previous === nextCompact ? previous : nextCompact));
    };
    updateCompact();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(updateCompact);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const state = props.state ?? 'empty';
  const categoryTone = state === 'empty' ? resolveCategoryPlaceholderTone(props.category) : null;
  const label = props.label ?? DEFAULT_MEDIA_PLACEHOLDER_LABELS[state];
  const className = [
    'media-placeholder',
    `state-${state}`,
    isCompact ? 'is-compact' : undefined,
    categoryTone ? 'ui-media-placeholder-category' : undefined,
    categoryTone ? CATEGORY_TONE_CLASS_MAP[categoryTone] : undefined,
    props.className,
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <span ref={rootRef} className={className} aria-hidden="true" data-state={state}>
      {state === 'loading' && <span className="media-placeholder-glow" />}
      <span className="media-placeholder-stage">
        <MediaPlaceholderIcon state={state} categoryTone={categoryTone} />
      </span>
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

function isSameMediaVariant(a?: string | null, b?: string | null): boolean {
  if (!a || !b) return false;
  if (a === b) return true;
  const refA = mediaAccessReferenceFromUrl(a);
  const refB = mediaAccessReferenceFromUrl(b);
  return Boolean(refA && refB && refA.mediaId === refB.mediaId && refA.variant === refB.variant);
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
  const [srcSetDisabled, setSrcSetDisabled] = useState(false);
  const [failed, setFailed] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const renewalAttempted = useRef(false);
  const fallbackAttemptedRef = useRef(false);
  const renewedFallbackSrcRef = useRef<string | null>(null);
  const inFlightRenewalGenRef = useRef<number | null>(null);
  const fallbackSrcRef = useRef<string | null>(props.fallbackSrc ?? null);
  fallbackSrcRef.current = props.fallbackSrc ?? null;
  const sourceGeneration = useRef(0);
  const imageLoading = props.loading ?? 'lazy';

  const applyTerminalFailure = (failedSource: string | null) => {
    const fallbackSrc = fallbackSrcRef.current;
    if (!fallbackAttemptedRef.current) {
      if (fallbackSrc && !isSameMediaVariant(failedSource, fallbackSrc)) {
        fallbackAttemptedRef.current = true;
        setSrcSetDisabled(true);
        const preferredFallback = renewedFallbackSrcRef.current ?? fallbackSrc;
        if (!renewedFallbackSrcRef.current) {
          renewalAttempted.current = false;
        }
        setActiveSrc(preferredFallback);
        setFailed(false);
        setLoaded(false);
        return;
      }
      if (!srcSetDisabled && props.srcSet) {
        fallbackAttemptedRef.current = true;
        setSrcSetDisabled(true);
        setFailed(false);
        setLoaded(false);
        return;
      }
    }
    setLoaded(false);
    setFailed(true);
    props.onLoadError?.();
  };

  const renewActiveSource = async (source: string, generation: number): Promise<boolean> => {
    const sourceRef = mediaAccessReferenceFromUrl(source);
    if (renewalAttempted.current || !sourceRef) return false;
    renewalAttempted.current = true;
    inFlightRenewalGenRef.current = generation;
    try {
      const asset = await renewMediaAsset(source);
      if (generation !== sourceGeneration.current) return true;
      const fallbackRef = mediaAccessReferenceFromUrl(fallbackSrcRef.current);
      if (asset && fallbackRef && fallbackRef.mediaId === sourceRef.mediaId) {
        renewedFallbackSrcRef.current = resolveMediaUrl(asset, fallbackRef.variant) ?? null;
      }
      const renewed = asset ? resolveMediaUrl(asset, sourceRef.variant) : undefined;
      if (!renewed || renewed === source) return false;
      setSrcSetDisabled(true);
      setActiveSrc(renewed);
      setFailed(false);
      setLoaded(false);
      return true;
    } catch {
      return generation !== sourceGeneration.current;
    } finally {
      if (inFlightRenewalGenRef.current === generation) {
        inFlightRenewalGenRef.current = null;
      }
    }
  };

  useEffect(() => {
    const generation = sourceGeneration.current + 1;
    sourceGeneration.current = generation;
    const source = props.src ?? null;
    renewalAttempted.current = false;
    fallbackAttemptedRef.current = false;
    renewedFallbackSrcRef.current = null;
    inFlightRenewalGenRef.current = null;
    const img = imgRef.current;
    const alreadyLoaded = Boolean(
      source &&
        img &&
        img.getAttribute('src') === source &&
        img.complete &&
        img.naturalWidth > 0,
    );
    setActiveSrc(source);
    setSrcSetDisabled(false);
    setFailed(false);
    setLoaded(alreadyLoaded);
    if (source && imageLoading === 'eager' && shouldRenewMediaUrl(source)) {
      void renewActiveSource(source, generation).then((renewed) => {
        if (!renewed) applyTerminalFailure(source);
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
  const useSrcSet = !srcSetDisabled && activeSrc === props.src;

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
          srcSet={useSrcSet ? props.srcSet : undefined}
          sizes={useSrcSet ? props.sizes : undefined}
          alt={props.alt}
          className={props.imageClassName}
          loading={imageLoading}
          decoding={props.decoding}
          aria-hidden={props.ariaHidden}
          onLoad={() => setLoaded(true)}
          onError={() => {
            if (inFlightRenewalGenRef.current === sourceGeneration.current) {
              return;
            }
            if (mediaAccessReferenceFromUrl(activeSrc) && !renewalAttempted.current) {
              void renewActiveSource(activeSrc, sourceGeneration.current).then((renewed) => {
                if (!renewed) applyTerminalFailure(activeSrc);
              });
              return;
            }
            applyTerminalFailure(activeSrc);
          }}
        />
      )}
    </span>
  );
}
