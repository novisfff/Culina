import { describe, expect, it } from 'vitest';
import {
  canAutoSplitStepText,
  convertStepTextToLightMarkdown,
  parseInlineDurationSeconds,
  parseRecipeStepContent,
  stripStepMarkdownToPlainText,
} from './recipeStepContentModel';

const REAL_LEGACY_STEP_3 =
  '向带水的肉片中加入半茶勺盐和半茶勺食用小苏打，上手抓拌1分多钟，借助盐的渗透压让肉片把残余水分完全吃透，直至肉片起胶发黏、摸起来滑溜溜的。接着打入1个鸡蛋清，朝同一个方向不停搅拌1~2分钟，搅至蛋清被肉完全吸收、搅拌时有明显阻力（盆中出现少许白沫属正常现象，不用管）。最后加入1勺土豆淀粉（饭店常说的生粉），先上手抓匀，再朝同一个方向搅拌至彻底融合，腌好的肉片放一旁备用。';

describe('recipeStepContentModel', () => {
  it('auto-splits long single-paragraph legacy steps, extracts long parenthetical notes, and detects inline timers', () => {
    expect(canAutoSplitStepText(REAL_LEGACY_STEP_3)).toBe(true);

    const parsed = parseRecipeStepContent(REAL_LEGACY_STEP_3);
    expect(parsed.format).toBe('auto-split');
    expect(parsed.hasAutoSplit).toBe(true);
    expect(parsed.substepCount).toBe(3);
    expect(parsed.blocks).toHaveLength(3);

    const first = parsed.blocks[0];
    expect(first?.kind).toBe('substep');
    if (first?.kind === 'substep') {
      const duration = first.tokens.find((token) => token.kind === 'duration');
      expect(duration).toEqual({ kind: 'duration', text: '1分多钟', seconds: 90 });
      expect(first.notes).toHaveLength(0);
    }

    const second = parsed.blocks[1];
    expect(second?.kind).toBe('substep');
    if (second?.kind === 'substep') {
      const duration = second.tokens.find((token) => token.kind === 'duration');
      expect(duration).toEqual({ kind: 'duration', text: '1~2分钟', seconds: 120 });
      expect(second.notes).toHaveLength(1);
      expect(second.notes[0]?.map((t) => t.text).join('')).toBe('盆中出现少许白沫属正常现象，不用管');
    }

    const third = parsed.blocks[2];
    expect(third?.kind).toBe('substep');
    if (third?.kind === 'substep') {
      // Short parenthetical (< 7 chars) stays inline
      expect(third.tokens.map((t) => t.text).join('')).toContain('（饭店常说的生粉）');
      expect(third.notes).toHaveLength(0);
    }

    const raw = parseRecipeStepContent(REAL_LEGACY_STEP_3, { mode: 'raw' });
    expect(raw.format).toBe('plain');
    expect(raw.hasAutoSplit).toBe(true);
    expect(raw.blocks).toHaveLength(1);
    expect(raw.blocks[0]?.kind).toBe('paragraph');
  });

  it('parses restricted cooking light Markdown with ordered/unordered substeps, bold cues, and attached notes', () => {
    const markdown = [
      '1. 加入半茶勺盐抓拌1分多钟，直至**肉片起胶发黏**。',
      '2. 打入蛋清同向搅拌**1~2分钟**至完全吸收。',
      '> 盆中出现少许白沫属正常现象，不用管',
      '- 最后裹一层薄淀粉静置 30 秒。',
    ].join('\n');

    const parsed = parseRecipeStepContent(markdown);
    expect(parsed.format).toBe('markdown');
    expect(parsed.hasAutoSplit).toBe(false);
    expect(parsed.substepCount).toBe(3);

    const step1 = parsed.blocks[0];
    expect(step1?.kind).toBe('substep');
    if (step1?.kind === 'substep') {
      expect(step1.ordered).toBe(true);
      expect(step1.tokens.some((t) => t.kind === 'bold' && t.text === '肉片起胶发黏')).toBe(true);
      expect(step1.tokens.some((t) => t.kind === 'duration' && t.seconds === 90)).toBe(true);
    }

    const step2 = parsed.blocks[1];
    expect(step2?.kind).toBe('substep');
    if (step2?.kind === 'substep') {
      expect(step2.notes).toHaveLength(1);
      expect(step2.notes[0]?.map((t) => t.text).join('')).toBe('盆中出现少许白沫属正常现象，不用管');
      expect(step2.tokens.some((t) => t.kind === 'duration' && t.seconds === 120 && t.bold)).toBe(true);
    }

    const step3 = parsed.blocks[2];
    expect(step3?.kind).toBe('substep');
    if (step3?.kind === 'substep') {
      expect(step3.ordered).toBe(false);
      expect(step3.tokens.some((t) => t.kind === 'duration' && t.seconds === 30)).toBe(true);
    }
  });

  it('degrades disallowed headings, links, and external markdown images safely to plain text', () => {
    const untrusted = '## 标题\n![外链](https://evil.example/x.png) 查看 [参考](https://evil.example) <script>alert(1)</script>';
    const parsed = parseRecipeStepContent(untrusted);
    const renderedText = parsed.blocks
      .flatMap((block) => (block.kind === 'substep' ? block.tokens : block.tokens))
      .map((token) => token.text)
      .join(' ');
    expect(renderedText).not.toContain('https://evil.example');
    expect(renderedText).not.toContain('## ');
    expect(renderedText).toContain('标题');
    expect(renderedText).toContain('参考');
    // Raw HTML tags stay literal text tokens (React escapes them automatically)
    expect(renderedText).toContain('<script>alert(1)</script>');
  });

  it('parses culinary durations accurately without false positives on doneness or counts', () => {
    expect(parseInlineDurationSeconds('30秒')).toBe(30);
    expect(parseInlineDurationSeconds('1分多钟')).toBe(90);
    expect(parseInlineDurationSeconds('1~2分')).toBe(120);
    expect(parseInlineDurationSeconds('1~2分钟')).toBe(120);
    expect(parseInlineDurationSeconds('半小时')).toBe(1800);
    expect(parseInlineDurationSeconds('1.5小时')).toBe(5400);
    expect(parseInlineDurationSeconds('八分熟')).toBeNull();
    expect(parseInlineDurationSeconds('7~8分熟')).toBeNull();
    expect(parseInlineDurationSeconds('7-8分满')).toBeNull();
    expect(parseInlineDurationSeconds('8~9分热')).toBeNull();
    expect(parseInlineDurationSeconds('2个')).toBeNull();

    const shortStep = '牛肉煎至7~8分熟后盛出，碗装7-8分满，油温烧至8~9分热，放2勺生抽拌匀。';
    const parsed = parseRecipeStepContent(shortStep);
    expect(parsed.format).toBe('plain');
    const tokens = parsed.blocks[0]?.kind === 'paragraph' ? parsed.blocks[0].tokens : [];
    expect(tokens.some((t) => t.kind === 'duration')).toBe(false);
  });

  it('converts legacy dense steps to clean light Markdown and strips syntax for summaries', () => {
    const converted = convertStepTextToLightMarkdown(REAL_LEGACY_STEP_3);
    expect(converted).toContain('1. 向带水的肉片中加入半茶勺盐');
    expect(converted).toContain('2. 接着打入1个鸡蛋清');
    expect(converted).toContain('> 盆中出现少许白沫属正常现象，不用管');
    expect(converted).toContain('3. 最后加入1勺土豆淀粉（饭店常说的生粉）');

    expect(stripStepMarkdownToPlainText('1. **大火**翻炒 30 秒\n> 注意不要糊锅')).toBe('大火翻炒 30 秒 注意不要糊锅');
  });
});
