import { describe, expect, it } from 'vitest';
import { filterConversations, filterConversationsByQuery, groupConversationsByDate } from './AiConversationHistory';
import { conversation } from './aiWorkspaceTestFixtures';

function todayAt(hour: number) {
  const date = new Date();
  date.setHours(hour, 0, 0, 0);
  return date.toISOString();
}

describe('groupConversationsByDate', () => {
  it('sorts each date group by latest message time without mutating the input', () => {
    const older = conversation({ id: 'older', title: '旧消息', last_message_at: todayAt(1) });
    const newer = conversation({ id: 'newer', title: '新消息', last_message_at: todayAt(2) });
    const input = [older, newer];

    const groups = groupConversationsByDate(input);

    expect(groups[0]?.items.map((item) => item.id)).toEqual(['newer', 'older']);
    expect(input.map((item) => item.id)).toEqual(['older', 'newer']);
  });

  it('falls back to created time when last message time is missing or invalid', () => {
    const older = conversation({ id: 'older', last_message_at: null, created_at: todayAt(1) });
    const newer = conversation({ id: 'newer', last_message_at: 'not-a-date', created_at: todayAt(2) });

    expect(groupConversationsByDate([older, newer])[0]?.items.map((item) => item.id)).toEqual(['newer', 'older']);
  });
});

describe('filterConversationsByQuery', () => {
  it('filters conversations case-insensitively by title, summary, prompt, and owner name', () => {
    const items = [
      conversation({ id: 'c1', title: '今晚临期番茄晚餐', summary: '推荐番茄炒蛋', owner_display_name: '林妈妈' }),
      conversation({ id: 'c2', title: '周三买菜入库核对', summary: '牛奶和鸡蛋', owner_display_name: '林爸爸' }),
    ];

    expect(filterConversationsByQuery(items, '  ').map((item) => item.id)).toEqual(['c1', 'c2']);
    expect(filterConversationsByQuery(items, '番茄').map((item) => item.id)).toEqual(['c1']);
    expect(filterConversationsByQuery(items, '林爸爸').map((item) => item.id)).toEqual(['c2']);
    expect(filterConversationsByQuery(items, '不存在')).toEqual([]);
  });
});

describe('filterConversations', () => {
  it('combines query search with waiting and family visibility filters', () => {
    const items = [
      conversation({ id: 'c1', title: '今晚番茄晚餐', visibility: 'family' }),
      conversation({ id: 'c2', title: '记录宝宝忌口', visibility: 'private' }),
      conversation({ id: 'c3', title: '周三买菜入库核对', visibility: 'family' }),
    ];
    const waitingKeys = new Set(['c2']);

    expect(filterConversations(items, { query: '', filter: 'all', waitingConversationKeys: waitingKeys }).map((item) => item.id)).toEqual(['c1', 'c2', 'c3']);
    expect(filterConversations(items, { query: '', filter: 'waiting', waitingConversationKeys: waitingKeys }).map((item) => item.id)).toEqual(['c2']);
    expect(filterConversations(items, { query: '', filter: 'family', waitingConversationKeys: waitingKeys }).map((item) => item.id)).toEqual(['c1', 'c3']);
    expect(filterConversations(items, { query: '番茄', filter: 'family', waitingConversationKeys: waitingKeys }).map((item) => item.id)).toEqual(['c1']);
    expect(filterConversations(items, { query: '番茄', filter: 'waiting', waitingConversationKeys: waitingKeys })).toEqual([]);
  });
});
