/**
 * Pure, XSS-safe restricted light Markdown parser and legacy long-paragraph auto-splitter
 * for Culina recipe cooking steps.
 *
 * Supported whitelist syntax:
 * - Ordered substeps: `1. ` / `1、` / `1) `
 * - Unordered substeps: `- ` / `* ` / `• `
 * - Inline emphasis: `**...**`
 * - Soft note / caution quote: `> ...`
 * - Line breaks
 *
 * Disallowed constructs (raw HTML, external `![](url)` images, tables, code blocks, headings)
 * are never evaluated as HTML or external media; they safely degrade to plain text.
 */

export type StepInlineToken =
  | { kind: 'text'; text: string }
  | { kind: 'bold'; text: string }
  | { kind: 'duration'; text: string; seconds: number; bold?: boolean };

export type StepContentBlock =
  | {
      kind: 'substep';
      substepIndex: number;
      ordered: boolean;
      tokens: StepInlineToken[];
      notes: StepInlineToken[][];
    }
  | {
      kind: 'paragraph';
      tokens: StepInlineToken[];
    }
  | {
      kind: 'note';
      tokens: StepInlineToken[];
    };

export interface ParsedRecipeStepContent {
  format: 'markdown' | 'auto-split' | 'plain';
  blocks: StepContentBlock[];
  substepCount: number;
  hasAutoSplit: boolean;
}

const AUTO_SPLIT_MIN_LENGTH = 65;
const LONG_PARENTHETICAL_NOTE_MIN_LENGTH = 10;
const MIN_TIMER_SECONDS = 5;
const MAX_TIMER_SECONDS = 8 * 3600;

const ORDERED_LIST_RE = /^\s*(\d+)[.、)]\s+(.*)$/;
const UNORDERED_LIST_RE = /^\s*[-*•]\s+(.*)$/;
const QUOTE_LINE_RE = /^\s*>\s?(.*)$/;
const HEADING_PREFIX_RE = /^\s*#{1,6}\s+/;
const MARKDOWN_IMAGE_RE = /!\[([^\]]*)\]\([^)]+\)/g;
const MARKDOWN_LINK_RE = /\[([^\]]+)\]\([^)]+\)/g;

const CHINESE_SMALL_DURATION_MAP: Record<string, number> = {
  半分钟: 30,
  半小时: 1800,
  半个小时: 1800,
  一分钟: 60,
  两分钟: 120,
  三分钟: 180,
  五分钟: 300,
  十分钟: 600,
  一两分钟: 120,
  两三分钟: 180,
  三五分钟: 300,
  一两小时: 7200,
};

const DURATION_PATTERN =
  /(?:(?:\d+(?:\.\d+)?)\s*(?:[~～\-－—到至]\s*\d+(?:\.\d+)?)\s*(?:小时|个小时|钟头|分钟|分(?![熟满热之成层开])|秒钟|秒)|(?:\d+(?:\.\d+)?)\s*(?:分多钟|分半钟?|小时|个小时|钟头|分钟|秒钟|秒)|半\s*(?:个)?小时|半分钟|一两分钟|两三分钟|三五分钟|一两小时|一分钟|两分钟|三分钟|五分钟|十分钟)/g;

const RANGE_DURATION_RE =
  /^(\d+(?:\.\d+)?)\s*[~～\-－—到至]\s*(\d+(?:\.\d+)?)\s*(小时|个小时|钟头|分钟|分(?![熟满热之成层开])|秒钟|秒)$/;
const EXTRA_MINUTE_RE = /^(\d+(?:\.\d+)?)\s*(?:分多钟|分半钟?)$/;
const SINGLE_DURATION_RE = /^(\d+(?:\.\d+)?)\s*(小时|个小时|钟头|分钟|秒钟|秒)$/;

function unitToSeconds(unit: string): number {
  if (unit === '小时' || unit === '个小时' || unit === '钟头') return 3600;
  if (unit === '分钟' || unit === '分') return 60;
  if (unit === '秒钟' || unit === '秒') return 1;
  return 0;
}

function clampTimerSeconds(seconds: number): number | null {
  if (!Number.isFinite(seconds)) return null;
  const rounded = Math.round(seconds);
  if (rounded < MIN_TIMER_SECONDS || rounded > MAX_TIMER_SECONDS) return null;
  return rounded;
}

export function parseInlineDurationSeconds(raw: string): number | null {
  const compact = raw.replace(/\s+/g, '');
  if (compact in CHINESE_SMALL_DURATION_MAP) {
    return CHINESE_SMALL_DURATION_MAP[compact];
  }
  const rangeMatch = compact.match(RANGE_DURATION_RE);
  if (rangeMatch) {
    const start = Number(rangeMatch[1]);
    const end = Number(rangeMatch[2]);
    const unitSec = unitToSeconds(rangeMatch[3]);
    const target = Math.max(start, end);
    return clampTimerSeconds(target * unitSec);
  }
  const extraMinMatch = compact.match(EXTRA_MINUTE_RE);
  if (extraMinMatch) {
    const base = Number(extraMinMatch[1]);
    return clampTimerSeconds((base + 0.5) * 60);
  }
  const singleMatch = compact.match(SINGLE_DURATION_RE);
  if (singleMatch) {
    const value = Number(singleMatch[1]);
    const unitSec = unitToSeconds(singleMatch[2]);
    return clampTimerSeconds(value * unitSec);
  }
  return null;
}

function sanitizeLineDisallowedSyntax(line: string): string {
  return line
    .replace(HEADING_PREFIX_RE, '')
    .replace(MARKDOWN_IMAGE_RE, (_m, alt: string) => (alt.trim() ? alt.trim() : ''))
    .replace(MARKDOWN_LINK_RE, '$1');
}

function tokenizeDurationsInText(text: string, bold = false): StepInlineToken[] {
  if (!text) return [];
  const tokens: StepInlineToken[] = [];
  let lastIndex = 0;
  DURATION_PATTERN.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = DURATION_PATTERN.exec(text)) !== null) {
    const matchedText = match[0];
    const seconds = parseInlineDurationSeconds(matchedText);
    if (!seconds) continue;
    if (match.index > lastIndex) {
      const prefix = text.slice(lastIndex, match.index);
      tokens.push(bold ? { kind: 'bold', text: prefix } : { kind: 'text', text: prefix });
    }
    tokens.push({ kind: 'duration', text: matchedText, seconds, ...(bold ? { bold: true } : {}) });
    lastIndex = match.index + matchedText.length;
  }
  if (lastIndex < text.length) {
    const rest = text.slice(lastIndex);
    tokens.push(bold ? { kind: 'bold', text: rest } : { kind: 'text', text: rest });
  }
  return tokens;
}

export function tokenizeStepInline(raw: string): StepInlineToken[] {
  const cleaned = sanitizeLineDisallowedSyntax(raw);
  if (!cleaned) return [];
  const tokens: StepInlineToken[] = [];
  const boldRe = /\*\*([^*\n]+?)\*\*/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = boldRe.exec(cleaned)) !== null) {
    if (match.index > lastIndex) {
      tokens.push(...tokenizeDurationsInText(cleaned.slice(lastIndex, match.index), false));
    }
    const boldInner = match[1];
    if (boldInner) {
      tokens.push(...tokenizeDurationsInText(boldInner, true));
    }
    lastIndex = match.index + match[0].length;
  }
  if (lastIndex < cleaned.length) {
    tokens.push(...tokenizeDurationsInText(cleaned.slice(lastIndex), false));
  }
  return tokens;
}

function splitLegacySentences(text: string): string[] {
  const sentences: string[] = [];
  let buffer = '';
  let parenDepth = 0;
  let quoteOpen = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    buffer += ch;
    if (ch === '（' || ch === '(') {
      parenDepth += 1;
    } else if ((ch === '）' || ch === ')') && parenDepth > 0) {
      parenDepth -= 1;
    } else if (ch === '“') {
      quoteOpen = true;
    } else if (ch === '”') {
      quoteOpen = false;
    }

    const isBoundary = ch === '。' || ch === '；' || ch === '！' || ch === ';';
    if (isBoundary && parenDepth === 0 && !quoteOpen) {
      const trimmed = buffer.trim();
      if (trimmed) sentences.push(trimmed);
      buffer = '';
    }
  }
  const trailing = buffer.trim();
  if (trailing) {
    // Merge very short trailing fragments back into the last sentence to avoid awkward stubs.
    if (trailing.length < 8 && sentences.length > 0) {
      sentences[sentences.length - 1] = `${sentences[sentences.length - 1]}${trailing}`;
    } else {
      sentences.push(trailing);
    }
  }
  return sentences;
}

function extractLongParentheticalNotes(sentence: string): { mainText: string; notes: string[] } {
  const notes: string[] = [];
  const parentheticalRe = /[（(]([^()（）]+)[）)]/g;
  const mainText = sentence
    .replace(parentheticalRe, (full, inner: string) => {
      const cleaned = inner.trim();
      if (cleaned.length >= LONG_PARENTHETICAL_NOTE_MIN_LENGTH) {
        notes.push(cleaned);
        return '';
      }
      return full;
    })
    .replace(/\s*([，,。；;！!])/g, '$1')
    .replace(/^[，,、\s]+/, '')
    .trim();

  if (!mainText) {
    return { mainText: sentence.trim(), notes: [] };
  }
  return { mainText, notes };
}

function hasExplicitMarkdownStructure(normalized: string): boolean {
  if (normalized.includes('\n')) return true;
  if (ORDERED_LIST_RE.test(normalized) || UNORDERED_LIST_RE.test(normalized) || QUOTE_LINE_RE.test(normalized)) {
    return true;
  }
  if (/\*\*[^*\n]+?\*\*/.test(normalized)) return true;
  return false;
}

function parseExplicitMarkdown(normalized: string): ParsedRecipeStepContent {
  const lines = normalized.split('\n');
  const blocks: StepContentBlock[] = [];
  let substepIndex = 0;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) continue;

    const quoteMatch = trimmed.match(QUOTE_LINE_RE);
    if (quoteMatch) {
      const noteText = quoteMatch[1].trim();
      if (!noteText) continue;
      const noteTokens = tokenizeStepInline(noteText);
      const previous = blocks[blocks.length - 1];
      if (previous && previous.kind === 'substep') {
        previous.notes.push(noteTokens);
      } else {
        blocks.push({ kind: 'note', tokens: noteTokens });
      }
      continue;
    }

    const orderedMatch = trimmed.match(ORDERED_LIST_RE);
    if (orderedMatch) {
      const content = orderedMatch[2].trim();
      if (!content) continue;
      blocks.push({
        kind: 'substep',
        substepIndex,
        ordered: true,
        tokens: tokenizeStepInline(content),
        notes: [],
      });
      substepIndex += 1;
      continue;
    }

    const unorderedMatch = trimmed.match(UNORDERED_LIST_RE);
    if (unorderedMatch) {
      const content = unorderedMatch[1].trim();
      if (!content) continue;
      blocks.push({
        kind: 'substep',
        substepIndex,
        ordered: false,
        tokens: tokenizeStepInline(content),
        notes: [],
      });
      substepIndex += 1;
      continue;
    }

    blocks.push({
      kind: 'paragraph',
      tokens: tokenizeStepInline(trimmed),
    });
  }

  return {
    format: 'markdown',
    blocks,
    substepCount: substepIndex,
    hasAutoSplit: false,
  };
}

export function canAutoSplitStepText(rawText: string): boolean {
  const normalized = rawText.replace(/\r\n?/g, '\n').trim();
  if (!normalized) return false;
  if (hasExplicitMarkdownStructure(normalized)) return false;
  const compactLength = normalized.replace(/\s+/g, '').length;
  if (compactLength < AUTO_SPLIT_MIN_LENGTH) return false;
  return splitLegacySentences(normalized).length >= 2;
}

export function parseRecipeStepContent(
  rawText: string,
  options?: { mode?: 'auto' | 'raw' },
): ParsedRecipeStepContent {
  const normalized = (rawText ?? '').replace(/\r\n?/g, '\n').trim();
  if (!normalized) {
    return { format: 'plain', blocks: [], substepCount: 0, hasAutoSplit: false };
  }

  const autoSplittable = canAutoSplitStepText(normalized);
  if (options?.mode === 'raw') {
    return {
      format: 'plain',
      blocks: normalized
        .split('\n')
        .map((line) => line.trim())
        .filter(Boolean)
        .map((line) => ({ kind: 'paragraph' as const, tokens: tokenizeStepInline(line) })),
      substepCount: 0,
      hasAutoSplit: autoSplittable,
    };
  }

  if (hasExplicitMarkdownStructure(normalized)) {
    return parseExplicitMarkdown(normalized);
  }

  if (autoSplittable) {
    const sentences = splitLegacySentences(normalized);
    const blocks: StepContentBlock[] = sentences.map((sentence, idx) => {
      const { mainText, notes } = extractLongParentheticalNotes(sentence);
      return {
        kind: 'substep',
        substepIndex: idx,
        ordered: true,
        tokens: tokenizeStepInline(mainText),
        notes: notes.map((note) => tokenizeStepInline(note)),
      };
    });
    return {
      format: 'auto-split',
      blocks,
      substepCount: blocks.length,
      hasAutoSplit: true,
    };
  }

  return {
    format: 'plain',
    blocks: [{ kind: 'paragraph', tokens: tokenizeStepInline(normalized) }],
    substepCount: 0,
    hasAutoSplit: false,
  };
}

/**
 * Convert a single dense paragraph into explicit light Markdown (`1. ...` + `> ...`)
 * for the Recipe Editor "一键拆成小步" toolbar button.
 */
export function convertStepTextToLightMarkdown(rawText: string): string {
  const normalized = (rawText ?? '').replace(/\r\n?/g, '\n').trim();
  if (!normalized) return '';
  if (hasExplicitMarkdownStructure(normalized)) {
    return normalized;
  }
  const sentences = splitLegacySentences(normalized);
  if (sentences.length < 2) {
    return normalized;
  }
  const lines: string[] = [];
  sentences.forEach((sentence, index) => {
    const { mainText, notes } = extractLongParentheticalNotes(sentence);
    lines.push(`${index + 1}. ${mainText}`);
    for (const note of notes) {
      lines.push(`> ${note}`);
    }
  });
  return lines.join('\n');
}

/**
 * Strip light Markdown syntax to clean single-line text for compact previews / ARIA labels.
 */
export function stripStepMarkdownToPlainText(rawText: string): string {
  const normalized = (rawText ?? '').replace(/\r\n?/g, '\n').trim();
  if (!normalized) return '';
  return normalized
    .split('\n')
    .map((line) => {
      const stripped = sanitizeLineDisallowedSyntax(line)
        .replace(QUOTE_LINE_RE, '$1')
        .replace(ORDERED_LIST_RE, '$2')
        .replace(UNORDERED_LIST_RE, '$1')
        .replace(/\*\*([^*\n]+?)\*\*/g, '$1')
        .trim();
      return stripped;
    })
    .filter(Boolean)
    .join(' ');
}
