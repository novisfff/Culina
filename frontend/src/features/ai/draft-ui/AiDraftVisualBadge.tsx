import type { ReactNode } from 'react';
import { MediaWithPlaceholder } from '../../../components/MediaPlaceholder';
import type { AiResourceOption } from '../approvals/AiApprovalFields';

export type AiDraftIconKind =
  | 'changeset'
  | 'meal_plan'
  | 'shopping_list'
  | 'shopping_other'
  | 'recipe'
  | 'recipe_cook'
  | 'meal_log'
  | 'food_profile'
  | 'ingredient_profile'
  | 'inventory_intake'
  | 'inventory_consume'
  | 'inventory_dispose'
  | 'inventory_operation'
  | 'family_memory'
  | 'tracking_transition'
  | 'meal_composition'
  | 'missing';

export type AiDraftVisualTone = 'warm' | 'accent' | 'plan' | 'warning' | 'danger' | 'success' | 'neutral';

export const AI_DRAFT_ENTITY_PLACEHOLDER = '/assets/ai-food-ingredient-placeholder.png';

export function isRealResourcePhoto(url?: string | null): url is string {
  return Boolean(url && url.trim() && url !== AI_DRAFT_ENTITY_PLACEHOLDER);
}

export function findResourceOption(
  options: readonly AiResourceOption[] | undefined,
  target: { id?: string | null; name?: string | null },
): AiResourceOption | undefined {
  if (!options || options.length === 0) return undefined;
  const id = (target.id ?? '').trim();
  if (id) {
    const byId = options.find((option) => option.id === id);
    if (byId) return byId;
  }
  const name = (target.name ?? '').trim();
  if (name) {
    const byName = options.find((option) => option.label.trim() === name);
    if (byName) return byName;
  }
  return undefined;
}

export function findResourceImageUrl(
  options: readonly AiResourceOption[] | undefined,
  target: { id?: string | null; name?: string | null },
): string | undefined {
  return findResourceOption(options, target)?.imageUrl;
}

export type AiDraftEntityPlaceholderKind =
  | 'veg'
  | 'egg'
  | 'dairy'
  | 'meat'
  | 'seafood'
  | 'fruit'
  | 'seasoning'
  | 'soup'
  | 'dish'
  | 'pantry';

export function inferEntityPlaceholderKind(
  categoryOrDescription?: string | null,
  name?: string | null,
): AiDraftEntityPlaceholderKind {
  const rawDesc = (categoryOrDescription ?? '').trim();
  const rawName = (name ?? '').trim();
  const cleanedDesc = rawDesc
    .replace(/家常菜|硬菜|快手菜|凉菜|热菜|主菜|配菜|汤羹|主食|甜品|自制食物|成品|半成品/g, ' ')
    .trim();
  const combined = `${cleanedDesc} ${rawName}`.trim();

  if (!combined && !rawDesc) return 'pantry';
  if (/汤|粥|羹|米线|拉面|汤面|拌面|乌冬|意面/.test(rawName) || /汤羹/.test(rawDesc)) {
    return 'soup';
  }
  if (/牛(?!奶|乳|油)|猪|羊|鸡(?!蛋)|鸭(?!蛋)|鹅|排骨|五花|里脊|肉|肥牛|牛腩|培根|火腿|香肠|禽/.test(combined)) {
    return 'meat';
  }
  if (/水产|海鲜|鱼|虾|蟹|贝|蛤|蛎|鱿|三文鱼|鳕鱼|带鱼/.test(combined)) {
    return 'seafood';
  }
  if (
    /家常菜|硬菜|快手菜|热菜|主菜|配菜|凉菜|自制食物/.test(rawDesc)
    || /炒|炖|烧|焖|煎|烤|蒸|卤|拌|煲|盖饭|便当|炒饭/.test(rawName)
  ) {
    return 'dish';
  }
  if (/蛋/.test(rawName)) {
    return 'egg';
  }
  if (/奶|乳|酸奶|芝士|奶酪|黄油|奶油|淡奶/.test(combined)) {
    return 'dairy';
  }
  if (/蛋/.test(combined)) {
    return 'egg';
  }
  if (/果(?!干|仁)|苹果|香蕉|草莓|蓝莓|橙|橘|柑|梨|桃|葡萄|西瓜|芒果|猕猴桃|柠檬|樱桃|柚/.test(combined)) {
    return 'fruit';
  }
  if (/蔬|生菜|番茄|西红柿|西兰花|青菜|菠菜|黄瓜|萝卜|土豆|洋葱|青椒|芹菜|菌|菇|裙带菜|海带|绿叶|豆苗|小葱|香葱|香菜|蒜苗|韭菜/.test(combined)) {
    return 'veg';
  }
  if (/调味|调料|味噌|酱|油|盐|醋|糖|香料|花椒|八角|胡椒|料酒|蚝油|老抽|生抽|葱|姜|蒜/.test(combined)) {
    return 'seasoning';
  }
  return 'pantry';
}

export function inferEntityPlaceholderCategory(
  categoryOrDescription?: string | null,
  name?: string | null,
): string {
  switch (inferEntityPlaceholderKind(categoryOrDescription, name)) {
    case 'veg':
      return '蔬菜';
    case 'egg':
    case 'dairy':
      return '蛋奶';
    case 'meat':
      return '肉类';
    case 'seafood':
      return '水产';
    case 'fruit':
      return '水果';
    case 'seasoning':
      return '调味';
    default:
      return '常备';
  }
}

export function draftTypeToIconKind(draftType: string): AiDraftIconKind {
  switch (draftType) {
    case 'meal_plan':
      return 'meal_plan';
    case 'shopping_list':
      return 'shopping_list';
    case 'recipe':
      return 'recipe';
    case 'recipe_cook':
      return 'recipe_cook';
    case 'meal_log':
      return 'meal_log';
    case 'food_profile':
      return 'food_profile';
    case 'ingredient_profile':
      return 'ingredient_profile';
    case 'inventory_intake':
      return 'inventory_intake';
    case 'inventory_operation':
      return 'inventory_operation';
    case 'family_memory':
      return 'family_memory';
    default:
      return 'changeset';
  }
}

export function AiDraftDomainIcon({
  kind,
  size = 16,
}: {
  kind: AiDraftIconKind;
  size?: number;
}) {
  const common = {
    viewBox: '0 0 24 24',
    width: size,
    height: size,
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true as const,
  };

  switch (kind) {
    case 'changeset':
      return (
        <svg {...common}>
          <path d="m12 3 8 4.5-8 4.5-8-4.5L12 3Z" />
          <path d="m4 12 8 4.5 8-4.5" />
          <path d="m4 16.5 8 4.5 8-4.5" />
        </svg>
      );
    case 'meal_plan':
      return (
        <svg {...common}>
          <rect x="4" y="5.5" width="16" height="14.5" rx="3" />
          <path d="M8 3.5v3.5M16 3.5v3.5M4 10h16" />
          <path d="M9 14.5h6" />
        </svg>
      );
    case 'shopping_list':
      return (
        <svg {...common}>
          <path d="M6 7h1.5l1.3 8.2h8.1l1.4-5.7H8.2" />
          <circle cx="10.2" cy="18.2" r="1.2" />
          <circle cx="16.2" cy="18.2" r="1.2" />
        </svg>
      );
    case 'shopping_other':
      return (
        <svg {...common}>
          <path d="M6.5 8h11l1 11.5a1.5 1.5 0 0 1-1.5 1.5H7a1.5 1.5 0 0 1-1.5-1.5L6.5 8Z" />
          <path d="M9 8V6.5a3 3 0 0 1 6 0V8" />
        </svg>
      );
    case 'recipe':
      return (
        <svg {...common}>
          <path d="M4.5 5.5A2.5 2.5 0 0 1 7 3h12.5v16.5H7a2.5 2.5 0 0 0-2.5 2.5V5.5Z" />
          <path d="M8.5 7.5h7M8.5 11.5h5" />
          <path d="M7 19.5h12.5" />
        </svg>
      );
    case 'recipe_cook':
      return (
        <svg {...common}>
          <path d="M5 12h14v4.5A3.5 3.5 0 0 1 15.5 20h-7A3.5 3.5 0 0 1 5 16.5V12Z" />
          <path d="M3.5 12h17" />
          <path d="M9 7.5c0-1 .7-1.7.7-2.7M12 7.5c0-1 .7-1.7.7-2.7M15 7.5c0-1 .7-1.7.7-2.7" />
        </svg>
      );
    case 'meal_log':
    case 'meal_composition':
      return (
        <svg {...common}>
          <path d="M7 4v16M4.8 4v5.2A2.2 2.2 0 0 0 7 11.4a2.2 2.2 0 0 0 2.2-2.2V4" />
          <path d="M15.2 4.5c2.4.8 3.8 2.7 3.8 5.4 0 2.2-1 4-2.7 4.9V20" />
        </svg>
      );
    case 'food_profile':
      return (
        <svg {...common}>
          <path d="M4.5 13h15a7.5 7.5 0 0 1-15 0Z" />
          <path d="M3 13h18" />
          <path d="M9.5 8.5c0-1 .6-1.5.6-2.5M14.5 8.5c0-1 .6-1.5.6-2.5" />
        </svg>
      );
    case 'ingredient_profile':
      return (
        <svg {...common}>
          <path d="M19 5c-6 0-11 3.5-12.5 9.5C5.8 17 6 19 6 19s2 .2 4.5-.5C16.5 17 19 11.5 19 5Z" />
          <path d="M6 19c2.5-3 6-6 10-8.5" />
        </svg>
      );
    case 'inventory_intake':
      return (
        <svg {...common}>
          <path d="M4.5 9.5h15v9.5a1.5 1.5 0 0 1-1.5 1.5H6A1.5 1.5 0 0 1 4.5 19V9.5Z" />
          <path d="M6.5 9.5 8.5 5h7l2 4.5" />
          <path d="M12 12.5v5M9.5 15h5" />
        </svg>
      );
    case 'inventory_consume':
    case 'inventory_operation':
      return (
        <svg {...common}>
          <path d="M4.5 9.5h15v9.5a1.5 1.5 0 0 1-1.5 1.5H6A1.5 1.5 0 0 1 4.5 19V9.5Z" />
          <path d="M6.5 9.5 8.5 5h7l2 4.5" />
          <path d="M9.5 15h5" />
        </svg>
      );
    case 'inventory_dispose':
      return (
        <svg {...common}>
          <path d="M4.5 7h15" />
          <path d="M9.5 7V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2" />
          <path d="M6.5 7l1 12.5A1.5 1.5 0 0 0 9 21h6a1.5 1.5 0 0 0 1.5-1.5L17.5 7" />
          <path d="M10 11v6M14 11v6" />
        </svg>
      );
    case 'family_memory':
      return (
        <svg {...common}>
          <path d="M12 3.5 14 8.5l5 2-5 2-2 5-2-5-5-2 5-2 2-5Z" />
          <path d="M18.5 15.5 19.3 17.5l2 .8-2 .8-.8 2-.8-2-2-.8 2-.8.8-2Z" />
        </svg>
      );
    case 'tracking_transition':
      return (
        <svg {...common}>
          <path d="M7 7h11l-2.5-2.5M17 17H6l2.5 2.5" />
          <path d="M18 7l-2.5 2.5M6 17l2.5-2.5" />
        </svg>
      );
    case 'missing':
      return (
        <svg {...common}>
          <circle cx="12" cy="12" r="8.5" />
          <path d="M12 8.2v4.5M12 15.8h.01" />
        </svg>
      );
  }
}

export function AiDraftEntityPlaceholderIcon({
  kind,
  size,
}: {
  kind: AiDraftEntityPlaceholderKind;
  size: number;
}) {
  const common = {
    viewBox: '0 0 24 24',
    width: size,
    height: size,
    fill: 'none',
    stroke: 'currentColor',
    strokeWidth: 2,
    strokeLinecap: 'round' as const,
    strokeLinejoin: 'round' as const,
    'aria-hidden': true as const,
  };

  switch (kind) {
    case 'veg':
      return (
        <svg {...common}>
          <path d="M11.5 19A6.2 6.2 0 0 1 10.4 6.8C15.2 5.9 16.8 5.3 18.8 3.5c.9 1.8 1.7 3.7 1.7 7 0 4.8-4.1 8.5-9 8.5Z" />
          <path d="M4.5 20.5c.2-2.6 1.8-4.5 4.6-5.2 2.2-.5 4.2-1.8 5.4-3.1" />
        </svg>
      );
    case 'egg':
      return (
        <svg {...common}>
          <path d="M12 3.5c-3.7 0-6.5 5.1-6.5 10.2a6.5 6.5 0 0 0 13 0C18.5 8.6 15.7 3.5 12 3.5Z" />
          <path d="M9.3 11.8c.2-1.8.8-3.4 1.6-4.5" />
        </svg>
      );
    case 'dairy':
      return (
        <svg {...common}>
          <path d="M9 3.5h6" />
          <path d="M10 3.5V6l-2.8 3.4a2 2 0 0 0-.45 1.26V18.5a2 2 0 0 0 2 2h6.5a2 2 0 0 0 2-2v-7.84a2 2 0 0 0-.45-1.26L14 6V3.5" />
          <path d="M6.75 13.5c1.8-.9 3.5.9 5.25 0s3.45.9 5.25 0" />
        </svg>
      );
    case 'meat':
      return (
        <svg {...common}>
          <path d="M4.8 13.6c0-5.2 4.2-9 10-9 3.2 0 5.2 1.6 5.2 4.2 0 3.1-2.1 4.8-3.6 7-1.4 2.1-3.1 3.8-6.4 3.8-3.1 0-5.2-2.4-5.2-6Z" />
          <circle cx="14.4" cy="9.2" r="2" />
        </svg>
      );
    case 'seafood':
      return (
        <svg {...common}>
          <path d="M3.8 12c2.8-4.2 7.2-5.7 11.7-3.4L20 5.5v13l-4.5-3.1C11 17.7 6.6 16.2 3.8 12Z" />
          <path d="M12.2 8.7c-1.1 2-1.1 4.6 0 6.6" />
          <circle cx="8" cy="11.3" r="1.15" fill="currentColor" stroke="none" />
        </svg>
      );
    case 'fruit':
      return (
        <svg {...common}>
          <path d="M12 8.2c-2.6-1.1-6 .4-6.6 4.1-.6 3.7 1.6 7.6 4.4 8.1 1 .2 1.6-.4 2.2-.4s1.2.6 2.2.4c2.8-.5 5-4.4 4.4-8.1-.6-3.7-4-5.2-6.6-4.1Z" />
          <path d="M12 8.2V6c0-1.1.8-2.1 2.2-2.4" />
          <path d="M11.6 6.2c-1.5-.2-2.8-1-3.4-2.2" />
        </svg>
      );
    case 'seasoning':
      return (
        <svg {...common}>
          <path d="M8.5 3.5h7" />
          <path d="M9.5 3.5v2.8L7 9a2 2 0 0 0-.5 1.33V18.5a2 2 0 0 0 2 2h7a2 2 0 0 0 2-2v-8.17A2 2 0 0 0 17 9l-2.5-2.7V3.5" />
          <path d="M6.5 13h11M6.5 16.5h11" />
        </svg>
      );
    case 'soup':
      return (
        <svg {...common}>
          <path d="M4.5 12h15a7.5 7.5 0 0 1-15 0Z" />
          <path d="M8.5 19.8h7" />
          <path d="M8.5 8.5c0-1.1.7-1.7.7-2.8M12 8c0-1.1.7-1.7.7-2.8M15.5 8.5c0-1.1.7-1.7.7-2.8" />
        </svg>
      );
    case 'dish':
      return (
        <svg {...common}>
          <path d="M4 16h16" />
          <path d="M5.5 16a6.5 6.5 0 0 1 13 0" />
          <path d="M12 9.5V7" />
          <path d="M10.2 7h3.6" />
          <path d="M7 19h10" />
        </svg>
      );
    case 'pantry':
      return (
        <svg {...common}>
          <rect x="6" y="7.5" width="12" height="12.5" rx="2.5" />
          <path d="M8.5 7.5V6a2 2 0 0 1 2-2h3a2 2 0 0 1 2 2v1.5" />
          <path d="M6 11.5h12" />
          <path d="M10 15.5h4" />
        </svg>
      );
  }
}

export function AiDraftEntityThumb({
  imageUrl,
  category,
  name,
  size = 'md',
  tone = 'warm',
}: {
  imageUrl?: string | null;
  category?: string | null;
  name?: string | null;
  size?: 'sm' | 'md';
  tone?: AiDraftVisualTone;
}) {
  const placeholderKind = inferEntityPlaceholderKind(category, name);
  const placeholderCategory = inferEntityPlaceholderCategory(category, name);
  if (isRealResourcePhoto(imageUrl)) {
    const isInlineAsset = imageUrl.startsWith('/assets/') || imageUrl.startsWith('data:');
    return (
      <span className={`ai-draft-visual-badge is-photo size-${size} tone-${tone}`} aria-hidden="true">
        {isInlineAsset ? (
          <img className="ai-draft-visual-img" src={imageUrl} alt="" />
        ) : (
          <MediaWithPlaceholder
            className="ai-draft-visual-media"
            imageClassName="ai-draft-visual-img"
            src={imageUrl}
            category={placeholderCategory}
            alt=""
            showLabel={false}
            ariaHidden
          />
        )}
      </span>
    );
  }
  return (
    <span
      className={`ai-draft-visual-badge is-placeholder size-${size} cat-${placeholderKind} tone-${tone}`}
      aria-hidden="true"
    >
      <AiDraftEntityPlaceholderIcon kind={placeholderKind} size={size === 'sm' ? 14 : 19} />
    </span>
  );
}

export function AiDraftVisualBadge({
  photoUrl,
  assetUrl,
  icon,
  customIcon,
  tone = 'warm',
  size = 'md',
}: {
  photoUrl?: string | null;
  assetUrl?: string;
  icon?: AiDraftIconKind;
  customIcon?: ReactNode;
  tone?: AiDraftVisualTone;
  size?: 'sm' | 'md';
}) {
  const hasRealPhoto = isRealResourcePhoto(photoUrl);
  if (hasRealPhoto) {
    return (
      <AiDraftEntityThumb imageUrl={photoUrl} size={size} tone={tone} />
    );
  }

  if (assetUrl) {
    return (
      <span className={`ai-draft-visual-badge is-asset size-${size} tone-${tone}`} aria-hidden="true">
        <img className="ai-draft-visual-img" src={assetUrl} alt="" />
      </span>
    );
  }

  return (
    <span className={`ai-draft-visual-badge is-icon size-${size} tone-${tone}`} aria-hidden="true">
      {customIcon ?? (icon ? <AiDraftDomainIcon kind={icon} size={size === 'sm' ? 14 : 16} /> : null)}
    </span>
  );
}
