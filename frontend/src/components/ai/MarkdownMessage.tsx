import { memo, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

function CodeBlock({ className, children, ...props }: { className?: string; children: ReactNode }) {
  const [copied, setCopied] = useState(false);
  const copyTimerRef = useRef<number | null>(null);
  const match = /language-(\w+)/.exec(className || '');
  const language = match ? match[1] : '';
  const codeString = String(children).replace(/\n$/, '');

  useEffect(() => () => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
  }, []);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(codeString);
      setCopied(true);
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
      copyTimerRef.current = window.setTimeout(() => {
        setCopied(false);
        copyTimerRef.current = null;
      }, 2000);
    } catch (err) {
      console.error('Failed to copy text: ', err);
    }
  };

  const isInline = !match && !codeString.includes('\n');

  if (isInline) {
    return (
      <code className={className} {...props}>
        {children}
      </code>
    );
  }

  return (
    <div className="ai-code-block-container">
      <div className="ai-code-block-header">
        <span className="ai-code-block-lang">{language || 'code'}</span>
        <button className="ai-code-block-copy-btn" onClick={handleCopy} type="button">
          {copied ? (
            <span className="copied-status">
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round" style={{ marginRight: '4px', display: 'inline-block', verticalAlign: 'middle' }}><polyline points="20 6 9 17 4 12"></polyline></svg>
              已复制
            </span>
          ) : (
            <span>
              <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ marginRight: '4px', display: 'inline-block', verticalAlign: 'middle' }}><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
              复制
            </span>
          )}
        </button>
      </div>
      <pre className="ai-code-block-pre">
        <code className={className} {...props}>
          {children}
        </code>
      </pre>
    </div>
  );
}

/**
 * Stabilize incomplete inline Markdown syntax on the active trailing block
 * while streaming so users don't see raw `**` / `` ` `` / `~~` / `[text](url`
 * flicker before closing tokens arrive.
 */
export function stabilizeStreamingInline(value: string): string {
  if (!value) return value;
  let result = value;

  // Replace an incomplete trailing markdown link `[label](https://...` with plain label.
  result = result.replace(/\[([^\]\n]+)\]\([^\s)\n]*$/, '$1');

  // If there is an odd number of backticks, close the trailing inline code span
  // unless the line ends with a lone opening backtick.
  const backticks = result.match(/`/g)?.length ?? 0;
  if (backticks % 2 === 1) {
    if (result.endsWith('`')) {
      result = result.slice(0, -1);
    } else {
      result = `${result}\``;
    }
    // Don't auto-close bold/strikethrough inside an unclosed code span.
    return result;
  }

  // Mask completed inline code spans when counting outer ** / ~~ markers.
  const outsideCode = result.replace(/`[^`]*`/g, '');
  const boldMarkers = outsideCode.match(/\*\*/g)?.length ?? 0;
  if (boldMarkers % 2 === 1) {
    if (result.endsWith('**')) {
      result = result.slice(0, -2);
    } else if (result.endsWith('*') && !result.endsWith('**')) {
      result = `${result}*`;
    } else {
      result = `${result}**`;
    }
  }

  const strikeMarkers = outsideCode.match(/~~/g)?.length ?? 0;
  if (strikeMarkers % 2 === 1) {
    if (result.endsWith('~~')) {
      result = result.slice(0, -2);
    } else {
      result = `${result}~~`;
    }
  }

  return result;
}

function inlineMarkdown(value: string, stabilize = false): ReactNode[] {
  const source = stabilize ? stabilizeStreamingInline(value) : value;
  const nodes: ReactNode[] = [];
  const pattern = /(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|\*[^*]+\*|_[^_]+_|~~[^~]+~~|\[[^\]]+\]\([^\s)]+\))/g;
  let cursor = 0;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(source))) {
    if (match.index > cursor) nodes.push(source.slice(cursor, match.index));
    const token = match[0];
    if (token.startsWith('`')) nodes.push(<code key={`${match.index}-code`}>{token.slice(1, -1)}</code>);
    else if (token.startsWith('**') || token.startsWith('__')) nodes.push(<strong key={`${match.index}-strong`}>{token.slice(2, -2)}</strong>);
    else if (token.startsWith('~~')) nodes.push(<del key={`${match.index}-del`}>{token.slice(2, -2)}</del>);
    else if (token.startsWith('*') || token.startsWith('_')) nodes.push(<em key={`${match.index}-em`}>{token.slice(1, -1)}</em>);
    else {
      const link = /^\[([^\]]+)\]\(([^\s)]+)\)$/.exec(token);
      if (link && /^(https?:|mailto:)/.test(link[2])) nodes.push(<a key={`${match.index}-link`} href={link[2]} target="_blank" rel="noreferrer">{link[1]}</a>);
      else nodes.push(token);
    }
    cursor = match.index + token.length;
  }
  if (cursor < source.length) nodes.push(source.slice(cursor));
  return nodes;
}

type TableAlign = 'left' | 'center' | 'right' | undefined;

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, '').replace(/\|$/, '');
  const cells: string[] = [];
  let current = '';
  for (let i = 0; i < trimmed.length; i += 1) {
    if (trimmed[i] === '\\' && trimmed[i + 1] === '|') {
      current += '|';
      i += 1;
    } else if (trimmed[i] === '|') {
      cells.push(current.trim());
      current = '';
    } else {
      current += trimmed[i];
    }
  }
  cells.push(current.trim());
  return cells;
}

function parseTableSeparator(line: string): TableAlign[] | null {
  if (!line.includes('|')) return null;
  const cells = splitTableRow(line);
  if (cells.length === 0) return null;
  const aligns: TableAlign[] = [];
  for (const cell of cells) {
    if (!/^:?-{3,}:?$/.test(cell)) return null;
    if (cell.startsWith(':') && cell.endsWith(':')) aligns.push('center');
    else if (cell.endsWith(':')) aligns.push('right');
    else if (cell.startsWith(':')) aligns.push('left');
    else aligns.push(undefined);
  }
  return aligns;
}

function isTableStart(lines: string[], index: number, isStreaming: boolean) {
  if (index + 1 >= lines.length) return false;
  if (!lines[index].includes('|')) return false;
  const headerCells = splitTableRow(lines[index]);
  if (headerCells.length === 0) return false;
  const aligns = parseTableSeparator(lines[index + 1]);
  if (aligns && aligns.length === headerCells.length) return true;
  // While streaming, treat a partially typed separator line at the end of the
  // document (e.g. `| ---` or `| --- | --`) as a table start so the header
  // doesn't jump between <p> and <table>.
  if (
    isStreaming
    && index + 1 === lines.length - 1
    && /^\s*\|?[\s:|-]+$/.test(lines[index + 1])
    && lines[index + 1].includes('-')
  ) {
    return true;
  }
  return false;
}

export type MarkdownBlock =
  | { key: string; kind: 'code'; startIndex: number; language: string; code: string; raw: string }
  | { key: string; kind: 'table'; startIndex: number; headers: string[]; aligns: TableAlign[]; rows: string[][]; raw: string }
  | { key: string; kind: 'heading'; startIndex: number; level: 1 | 2 | 3 | 4 | 5 | 6; text: string; raw: string }
  | { key: string; kind: 'hr'; startIndex: number; raw: string }
  | { key: string; kind: 'quote'; startIndex: number; text: string; raw: string }
  | { key: string; kind: 'list'; startIndex: number; ordered: boolean; items: Array<{ lineIndex: number; text: string }>; raw: string }
  | { key: string; kind: 'paragraph'; startIndex: number; text: string; raw: string };

export function parseMarkdownBlocks(text: string, isStreaming = false): MarkdownBlock[] {
  const lines = text.replace(/\r\n?/g, '\n').split('\n');
  const blocks: MarkdownBlock[] = [];
  let index = 0;
  while (index < lines.length) {
    const startIndex = index;
    const line = lines[index];
    if (!line.trim()) {
      index += 1;
      continue;
    }
    if (line.startsWith('```')) {
      const language = line.slice(3).trim();
      const codeLines: string[] = [];
      index += 1;
      while (index < lines.length && !lines[index].startsWith('```')) {
        codeLines.push(lines[index]);
        index += 1;
      }
      if (index < lines.length) index += 1;
      const code = `${codeLines.join('\n')}\n`;
      blocks.push({
        key: `code-${startIndex}`,
        kind: 'code',
        startIndex,
        language,
        code,
        raw: lines.slice(startIndex, index).join('\n'),
      });
      continue;
    }
    if (isTableStart(lines, index, isStreaming)) {
      const headers = splitTableRow(lines[index]);
      const aligns = parseTableSeparator(lines[index + 1]) ?? headers.map(() => undefined);
      index += 2;
      const rows: string[][] = [];
      while (index < lines.length && lines[index].trim() && lines[index].includes('|')) {
        rows.push(splitTableRow(lines[index]));
        index += 1;
      }
      blocks.push({
        key: `table-${startIndex}`,
        kind: 'table',
        startIndex,
        headers,
        aligns,
        rows,
        raw: lines.slice(startIndex, index).join('\n'),
      });
      continue;
    }
    const heading = /^(#{1,6})\s+(.+)$/.exec(line);
    if (heading) {
      const level = heading[1].length as 1 | 2 | 3 | 4 | 5 | 6;
      blocks.push({
        key: `heading-${startIndex}`,
        kind: 'heading',
        startIndex,
        level,
        text: heading[2],
        raw: line,
      });
      index += 1;
      continue;
    }
    if (/^[-*_]{3,}\s*$/.test(line)) {
      blocks.push({
        key: `hr-${startIndex}`,
        kind: 'hr',
        startIndex,
        raw: line,
      });
      index += 1;
      continue;
    }
    if (/^>\s?/.test(line)) {
      const quote: string[] = [];
      while (index < lines.length && /^>\s?/.test(lines[index])) {
        quote.push(lines[index].replace(/^>\s?/, ''));
        index += 1;
      }
      blocks.push({
        key: `quote-${startIndex}`,
        kind: 'quote',
        startIndex,
        text: quote.join('\n'),
        raw: lines.slice(startIndex, index).join('\n'),
      });
      continue;
    }
    if (/^\s*[-*+]\s+\S/.test(line) || /^\s*\d+[.)]\s+\S/.test(line)) {
      const ordered = /^\s*\d+[.)]\s+\S/.test(line);
      const items: Array<{ lineIndex: number; text: string }> = [];
      while (index < lines.length) {
        const item = ordered ? /^\s*\d+[.)]\s+(.+)$/.exec(lines[index]) : /^\s*[-*+]\s+(.+)$/.exec(lines[index]);
        if (!item) break;
        items.push({ lineIndex: index, text: item[1] });
        index += 1;
      }
      if (items.length > 0) {
        blocks.push({
          key: `${ordered ? 'ol' : 'ul'}-${startIndex}`,
          kind: 'list',
          startIndex,
          ordered,
          items,
          raw: lines.slice(startIndex, index).join('\n'),
        });
        continue;
      }
    }
    const paragraph: string[] = [line];
    index += 1;
    while (
      index < lines.length
      && lines[index].trim()
      && !isTableStart(lines, index, isStreaming)
      && !/^(#{1,6})\s|^```|^\s*[-*+]\s+\S|^\s*\d+[.)]\s+\S|^>\s?/.test(lines[index])
    ) {
      paragraph.push(lines[index]);
      index += 1;
    }
    blocks.push({
      key: `p-${startIndex}`,
      kind: 'paragraph',
      startIndex,
      text: paragraph.join('\n'),
      raw: lines.slice(startIndex, index).join('\n'),
    });
  }
  return blocks;
}

const MarkdownBlockView = memo(function MarkdownBlockView({
  block,
  isStreamingTail,
}: {
  block: MarkdownBlock;
  isStreamingTail: boolean;
}) {
  if (block.kind === 'code') {
    return (
      <CodeBlock className={block.language ? `language-${block.language}` : undefined}>
        {block.code}
      </CodeBlock>
    );
  }
  if (block.kind === 'table') {
    return (
      <div className="ai-markdown-table-wrap">
        <table className="ai-markdown-table">
          <thead>
            <tr>
              {block.headers.map((cell, cellIndex) => (
                <th key={`${block.key}-h-${cellIndex}`} style={block.aligns[cellIndex] ? { textAlign: block.aligns[cellIndex] } : undefined}>
                  {inlineMarkdown(cell, isStreamingTail && block.rows.length === 0)}
                </th>
              ))}
            </tr>
          </thead>
          {block.rows.length > 0 ? (
            <tbody>
              {block.rows.map((row, rowIndex) => {
                const isLastRow = isStreamingTail && rowIndex === block.rows.length - 1;
                const activeCellIndex = Math.min(row.length, block.headers.length) - 1;
                return (
                  <tr key={`${block.key}-r-${rowIndex}`}>
                    {block.headers.map((_, cellIndex) => (
                      <td key={`${block.key}-r-${rowIndex}-c-${cellIndex}`} style={block.aligns[cellIndex] ? { textAlign: block.aligns[cellIndex] } : undefined}>
                        {inlineMarkdown(row[cellIndex] ?? '', isLastRow && activeCellIndex >= 0 && cellIndex === activeCellIndex)}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          ) : null}
        </table>
      </div>
    );
  }
  if (block.kind === 'heading') {
    const Tag = `h${block.level}` as keyof JSX.IntrinsicElements;
    return <Tag>{inlineMarkdown(block.text, isStreamingTail)}</Tag>;
  }
  if (block.kind === 'hr') {
    return <hr />;
  }
  if (block.kind === 'quote') {
    return <blockquote>{inlineMarkdown(block.text, isStreamingTail)}</blockquote>;
  }
  if (block.kind === 'list') {
    const ListTag = block.ordered ? 'ol' : 'ul';
    return (
      <ListTag>
        {block.items.map((item, itemIdx) => (
          <li key={`li-${item.lineIndex}`}>
            {inlineMarkdown(item.text, isStreamingTail && itemIdx === block.items.length - 1)}
          </li>
        ))}
      </ListTag>
    );
  }
  return <p>{inlineMarkdown(block.text, isStreamingTail)}</p>;
}, (prev, next) => (
  prev.isStreamingTail === next.isStreamingTail
  && prev.block.key === next.block.key
  && prev.block.raw === next.block.raw
));

export default function MarkdownMessage({
  text,
  isStreaming = false,
  compact = false,
}: {
  text: string;
  isStreaming?: boolean;
  compact?: boolean;
}) {
  const blocks = useMemo(() => parseMarkdownBlocks(text, isStreaming), [isStreaming, text]);
  const lastIndex = blocks.length - 1;
  return (
    <div className={compact ? 'ai-message-markdown is-compact' : 'ai-message-markdown'}>
      {blocks.map((block, idx) => (
        <MarkdownBlockView
          key={block.key}
          block={block}
          isStreamingTail={isStreaming && idx === lastIndex}
        />
      ))}
    </div>
  );
}
