export type AiWelcomeSuggestionIcon =
  | 'dish'
  | 'leaf'
  | 'bag'
  | 'calendar'
  | 'meal'
  | 'flame'
  | 'cart'
  | 'edit';

export type AiWelcomeSuggestionTone = 'accent' | 'success' | 'warning' | 'plan';

export type AiWelcomeSuggestionAction = 'send' | 'fill';

export interface AiWelcomeSuggestion {
  icon: AiWelcomeSuggestionIcon;
  tone: AiWelcomeSuggestionTone;
  action: AiWelcomeSuggestionAction;
  title: string;
  desc: string;
  prompt: string;
}

export interface AiWelcomeSecondaryChip {
  icon: AiWelcomeSuggestionIcon;
  action: AiWelcomeSuggestionAction;
  title: string;
  prompt: string;
}

export function getWelcomeTimeGreeting(date: Date = new Date()): string {
  const hour = date.getHours();
  if (hour >= 5 && hour < 11) return '早上好，今天想怎么安排三餐？';
  if (hour >= 11 && hour < 14) return '中午好，这顿饭想吃点什么？';
  if (hour >= 14 && hour < 17) return '下午好，提前看看今晚吃什么？';
  if (hour >= 17 && hour < 23) return '晚上好，今天想怎么安排这顿饭？';
  return '夜深了，想先排一下明天的三餐吗？';
}

export const AI_WELCOME_SUGGESTIONS: AiWelcomeSuggestion[] = [
  {
    icon: 'dish',
    tone: 'accent',
    action: 'send',
    title: '今晚吃什么',
    desc: '根据现有食材，15 分钟安排一菜一汤',
    prompt: '帮我看看冰箱里现有食材，今晚 15 分钟内推荐两道清淡的家常菜。',
  },
  {
    icon: 'leaf',
    tone: 'success',
    action: 'send',
    title: '消耗临期食材',
    desc: '优先用掉快到期的食材，减少冰箱浪费',
    prompt: '帮我筛出 3 天内要到期的食材，优先给出消耗方案。',
  },
  {
    icon: 'bag',
    tone: 'warning',
    action: 'fill',
    title: '记刚买的菜',
    desc: '说一句话或拍小票，快速生成入库草稿',
    prompt: '把今天刚买的食材加入库存：',
  },
  {
    icon: 'calendar',
    tone: 'plan',
    action: 'fill',
    title: '安排下周晚餐',
    desc: '一次排好 5 天菜单，顺手整理补货清单',
    prompt: '帮我安排下周一到周五的晚餐，兼顾家里口味：',
  },
];

export const AI_WELCOME_SECONDARY_CHIPS: AiWelcomeSecondaryChip[] = [
  {
    icon: 'meal',
    action: 'fill',
    title: '记录今天吃了什么',
    prompt: '记录今晚吃了：',
  },
  {
    icon: 'flame',
    action: 'fill',
    title: '开始做一道菜',
    prompt: '准备开始做菜，帮我检查库存：',
  },
  {
    icon: 'cart',
    action: 'fill',
    title: '标记待买已完成',
    prompt: '把采购清单里已买到的食材标为完成：',
  },
  {
    icon: 'edit',
    action: 'fill',
    title: '修改现有菜谱',
    prompt: '帮我微调这道菜谱的份量或做法：',
  },
];
