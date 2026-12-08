import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { loadAiApproval, loadAiDebug, loadAiHumanInput, loadAiMarkdown } from '.';

describe('AI secondary entries', () => {
  it('loads heavy views through explicit entry points', async () => {
    const [markdown, approval, humanInput, debug] = await Promise.all([
      loadAiMarkdown(),
      loadAiApproval(),
      loadAiHumanInput(),
      loadAiDebug(),
    ]);
    expect(markdown.default).toBeTypeOf('function');
    expect(approval.default).toBeTypeOf('function');
    expect(humanInput.default).toBeTypeOf('function');
    expect(debug.default).toBeTypeOf('function');
  });

  it('keeps human-input entry independent from the conversation route', () => {
    const source = readFileSync(resolve(__dirname, 'AiHumanInputEntry.tsx'), 'utf8');
    expect(source).not.toContain('AiConversationThread');
    expect(source).toContain('AiHumanInputRequestPanel');
  });

  it('prevents main AI chunk files from statically importing or re-exporting secondary approval/human-input modules', () => {
    const guardedFiles = [
      '../timeline/AiResultCards.tsx',
      '../timeline/AiConversationThread.tsx',
      '../workspace/AiWorkspace.tsx',
      '../workspace/useAiWorkspaceController.ts',
      '../workspace/AiDesktopWorkspaceView.tsx',
      '../workspace/AiMobilePage.tsx',
      '../workspace/AiSharedThreadAndComposer.tsx',
    ];
    for (const fileName of guardedFiles) {
      const source = readFileSync(resolve(__dirname, fileName), 'utf8');
      expect(source).not.toMatch(/^\s*(import|export)\s+(?!type\b)[^;]*?from\s+['"][^'"]*\/AiApprovalPanel['"]/m);
      expect(source).not.toMatch(/^\s*(import|export)\s+(?!type\b)[^;]*?from\s+['"][^'"]*\/AiHumanInputRequestPanel['"]/m);
    }
  });
});
