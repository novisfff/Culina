import { describe, expect, it } from 'vitest';
import { normalizeMultilineText, parseStructuredNote, toInlineSummaryText } from './noteText';

describe('noteText helpers', () => {
  it('converts literal escaped newlines into real line breaks', () => {
    const raw = '1. 煎豆腐不粘不碎秘诀：大火热锅。\\n2. 调味核心：小火炒出红油。\\r\\n来源：抖音';
    expect(normalizeMultilineText(raw)).toBe(
      '1. 煎豆腐不粘不碎秘诀：大火热锅。\n2. 调味核心：小火炒出红油。\n来源：抖音',
    );
    expect(toInlineSummaryText(raw)).toBe(
      '1. 煎豆腐不粘不碎秘诀：大火热锅。 2. 调味核心：小火炒出红油。 来源：抖音',
    );
  });

  it('parses numbered tips, source lines, and links cleanly without leaking literal escapes', () => {
    const raw = [
      '1. 煎豆腐不粘不碎秘诀：空锅大火烤至冒烟再倒油。',
      '2. 调味核心：1勺郫县豆瓣酱最小火炒出红油。',
      '3. 勾芡要点：淀粉水抄底搅匀分两次淋入。',
      '4. 食用建议：连豆腐带浓芡汁拌大米饭更香。',
      '来源：抖音博主「村驴」《家常小炒》合集，原视频：https://www.douyin.com/video/7472954108231942。',
    ].join('\\n');

    const parsed = parseStructuredNote(raw);

    expect(parsed.normalized).not.toContain('\\n');
    expect(parsed.numberedCount).toBe(4);
    expect(parsed.hasSourceLink).toBe(true);
    expect(parsed.isLong).toBe(true);
    expect(parsed.blocks[0]).toEqual({
      kind: 'numbered',
      index: '1',
      heading: '煎豆腐不粘不碎秘诀',
      text: '空锅大火烤至冒烟再倒油。',
      url: undefined,
    });
    expect(parsed.blocks[4]).toEqual({
      kind: 'source',
      text: '来源：抖音博主「村驴」《家常小炒》合集，原视频',
      url: 'https://www.douyin.com/video/7472954108231942',
    });
  });

  it('merges a standalone link line into the preceding source block', () => {
    const raw = '来源：家常小炒合集\nhttps://www.douyin.com/video/74729541';
    const parsed = parseStructuredNote(raw);

    expect(parsed.blocks).toEqual([
      {
        kind: 'source',
        text: '来源：家常小炒合集',
        url: 'https://www.douyin.com/video/74729541',
      },
    ]);
  });
});
