import type {
  FamilyDetail,
  Food,
  MealLog,
  Member,
  MembershipSummary,
  Recipe,
  ShoppingListItem,
  UserSummary,
} from '../api/types';
import type { FamilyActivityQueryState } from '../features/family/FamilyActivityViewerModel';
import type { FamilyStatCard } from '../features/family/FamilySettings';
import { businessDateKey as getBusinessDateKey } from '../lib/date';
import { getFoodCover } from '../lib/ui';

export function buildAppFamilyViewModel(input: FamilyActivityQueryState & {
  currentUserId?: string;
  weekHighlightCount?: number;
  businessDateKey?: string;
}) {
  const hasData = input.data !== undefined;
  const logs = input.data ?? [];
  const activityPhase: 'loading' | 'empty' | 'ready' | 'error' = hasData
    ? (logs.length === 0 ? 'empty' : 'ready')
    : input.isError
      ? 'error'
      : 'loading';
  const currentBusinessDateKey = input.businessDateKey ?? getBusinessDateKey();
  return {
    logs,
    activityPhase,
    hasRefreshError: hasData && input.isError,
    currentUserRecentLogs: hasData
      ? logs.filter(
          (log) =>
            log.actor_id === input.currentUserId &&
            getBusinessDateKey(new Date(log.created_at), 'Asia/Shanghai') ===
              currentBusinessDateKey
        ).length
      : null,
    weekActivityValue: input.weekHighlightCount ?? null,
  };
}

export function buildFamilyStatCards(input: {
  members: Member[];
  isOwner: boolean;
  pendingShoppingCount: number;
  currentUserRecentLogs: number | null;
  weekActivityValue: number | null;
  family?: FamilyDetail | null;
}): FamilyStatCard[] {
  return [
    {
      label: '家庭成员',
      value: input.members.length,
      unit: '人',
      detail: '一起管理厨房',
      icon: 'family',
      tone: 'green',
    },
    {
      label: input.isOwner ? '待采购' : '我的记录',
      value: input.isOwner
        ? input.pendingShoppingCount
        : (input.currentUserRecentLogs ?? '暂无'),
      unit: input.isOwner || input.currentUserRecentLogs !== null ? (input.isOwner ? '项' : '次') : '',
      detail: input.isOwner ? '等待家人确认' : '今日参与协作',
      icon: input.isOwner ? 'mail' : 'edit',
      tone: 'orange',
    },
    {
      label: '本周协作',
      value: input.weekActivityValue ?? '暂无',
      unit: input.weekActivityValue === null ? '' : '次',
      detail: '做菜、采购和记录',
      icon: 'bar-chart',
      tone: 'yellow',
    },
    {
      label: '家庭信息',
      value: input.family?.location || '未填写位置',
      unit: '',
      detail: input.family?.motto || '补充家庭口号和所在位置',
      icon: 'map-pin',
      tone: 'purple',
    },
  ];
}

export function useAppFamilyViewModel(args: {
  activityQuery: FamilyActivityQueryState;
  user: UserSummary | null;
  membership?: MembershipSummary | null;
  family?: FamilyDetail | null;
  members: Member[];
  shoppingItems: ShoppingListItem[];
  mealLogs: MealLog[];
  foods: Food[];
  recipes: Recipe[];
  weekHighlightCount?: number;
  businessDateKey: string;
}) {
  const isOwner = args.membership?.role === 'Owner';
  const pendingShoppingCount = args.shoppingItems.filter((item) => !item.done).length;
  const activityModel = buildAppFamilyViewModel({
    ...args.activityQuery,
    currentUserId: args.user?.id,
    weekHighlightCount: args.weekHighlightCount,
    businessDateKey: args.businessDateKey,
  });
  const familyOwnerMember =
    args.members.find((member) => member.role === 'Owner' && member.status === 'active')
    ?? args.members.find((member) => member.role === 'Owner')
    ?? args.members[0];
  const recentMeals = [...args.mealLogs].slice(0, 6);
  const familyHeroImageUrl =
    args.family?.image?.url ??
    recentMeals.find((item) => item.photos[0])?.photos[0]?.url ??
    args.foods.map((food) => getFoodCover(food, args.recipes)).find(Boolean) ??
    '/images/family-kitchen-cover.jpg';
  const familyStatCards = buildFamilyStatCards({
    members: args.members,
    isOwner,
    pendingShoppingCount,
    currentUserRecentLogs: activityModel.currentUserRecentLogs,
    weekActivityValue: activityModel.weekActivityValue,
    family: args.family,
  });

  return {
    ...activityModel,
    isOwner,
    pendingShoppingCount,
    familyOwnerMember,
    familyHeroImageUrl,
    familyStatCards,
  };
}
