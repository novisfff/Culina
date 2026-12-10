export type StructuredNoteBlock =
  | {
      kind: 'numbered';
      index: string;
      heading?: string;
      text: string;
      url?: string;
    }
  | {
      kind: 'source';
      text: string;
      url?: string;
    }
  | {
      kind: 'paragraph';
      text: string;
      url?: string;
    };

export type ParsedStructuredNote = {
  normalized: string;
  blocks: StructuredNoteBlock[];
  numberedCount: number;
  hasSourceLink: boolean;
  isLong: boolean;
};

const URL_PATTERN = /(https?:\/\/[^\s\u4e00-\u9fff<>]+)/i;
const TRAILING_URL_PUNCTUATION = /[.,;!?，。；！？、）)】》'"」』]+$/;
const NUMBERED_LINE_PATTERN = /^(\d{1,2})\s*[.、)]\s*(.+)$/;
const HEADING_SPLIT_PATTERN = /^([^：:]{2,16})[：:]\s*(.+)$/;
const SOURCE_LINE_PATTERN = /^(?:来源|出处|原视频|参考|视频)[：:]/;

export function normalizeMultilineText(raw: string | null | undefined): string {
  if (!raw) return '';
  return raw
    .replace(/\r\n/g, '\n')
    .replace(/\r/g, '\n')
    .replace(/\\r\\n/g, '\n')
    .replace(/\\n/g, '\n')
    .replace(/\\r/g, '\n')
    .split('\n')
    .map((line) => line.replace(/[ \t]+$/g, ''))
    .join('\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

export function toInlineSummaryText(raw: string | null | undefined): string {
  const normalized = normalizeMultilineText(raw);
  if (!normalized) return '';
  return normalized.replace(/\s+/g, ' ').trim();
}

function extractUrlAndCleanText(line: string): { text: string; url?: string } {
  const match = line.match(URL_PATTERN);
  if (!match) {
    return { text: line.trim() };
  }
  const rawUrl = match[1];
  const cleanUrl = rawUrl.replace(TRAILING_URL_PUNCTUATION, '');
  const before = line.slice(0, match.index ?? 0).trim();
  const after = line.slice((match.index ?? 0) + rawUrl.length).trim();
  const combined = [before, after]
    .filter(Boolean)
    .join(' ')
    .replace(/[，,：:\s]+$/g, '')
    .trim();
  return {
    text: combined,
    url: /^https?:\/\//i.test(cleanUrl) ? cleanUrl : undefined,
  };
}

export function parseStructuredNote(raw: string | null | undefined): ParsedStructuredNote {
  const normalized = normalizeMultilineText(raw);
  if (!normalized) {
    return {
      normalized: '',
      blocks: [],
      numberedCount: 0,
      hasSourceLink: false,
      isLong: false,
    };
  }

  const rawLines = normalized
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean);

  const blocks: StructuredNoteBlock[] = [];
  let numberedCount = 0;
  let hasSourceLink = false;

  for (const line of rawLines) {
    const { text, url } = extractUrlAndCleanText(line);
    if (url) {
      hasSourceLink = true;
    }

    if (!text && url) {
      const previous = blocks[blocks.length - 1];
      if (previous && !previous.url && previous.kind === 'source') {
        previous.url = url;
      } else {
        blocks.push({ kind: 'source', text: '来源链接', url });
      }
      continue;
    }

    const numberedMatch = text.match(NUMBERED_LINE_PATTERN);
    if (numberedMatch) {
      numberedCount += 1;
      const body = numberedMatch[2].trim();
      const headingMatch = body.match(HEADING_SPLIT_PATTERN);
      blocks.push({
        kind: 'numbered',
        index: numberedMatch[1],
        heading: headingMatch ? headingMatch[1].trim() : undefined,
        text: headingMatch ? headingMatch[2].trim() : body,
        url,
      });
      continue;
    }

    if (SOURCE_LINE_PATTERN.test(text) || Boolean(url)) {
      blocks.push({
        kind: 'source',
        text: text || '来源链接',
        url,
      });
      continue;
    }

    blocks.push({ kind: 'paragraph', text, url });
  }

  const isLong = blocks.length >= 4 || normalized.length > 160;
  return {
    normalized,
    blocks,
    numberedCount,
    hasSourceLink,
    isLong,
  };
}
