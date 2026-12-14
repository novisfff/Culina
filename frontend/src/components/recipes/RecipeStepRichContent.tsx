import type { ReactNode } from 'react';
import {
  parseRecipeStepContent,
  type StepInlineToken,
} from './recipeStepContentModel';

function renderInlineTokens(
  tokens: readonly StepInlineToken[],
  options: {
    interactiveTimers: boolean;
    onStartDurationTimer?: (seconds: number, label: string) => void;
    keyPrefix: string;
  },
): ReactNode[] {
  return tokens.map((token, idx) => {
    const key = `${options.keyPrefix}-${idx}`;
    if (token.kind === 'text') {
      return <span key={key}>{token.text}</span>;
    }
    if (token.kind === 'bold') {
      return (
        <strong key={key} className="recipe-step-bold">
          {token.text}
        </strong>
      );
    }
    if (options.interactiveTimers && options.onStartDurationTimer) {
      return (
        <button
          key={key}
          type="button"
          className={`recipe-step-duration-chip${token.bold ? ' is-bold' : ''}`}
          onClick={() => options.onStartDurationTimer?.(token.seconds, token.text)}
          title={`点击开始 ${token.text} 倒计时`}
          aria-label={`开始 ${token.text} 倒计时`}
        >
          <svg
            viewBox="0 0 16 16"
            className="recipe-step-duration-chip-icon"
            aria-hidden="true"
            focusable="false"
          >
            <circle cx="8" cy="8.5" r="5.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
            <path d="M8 5.7v3l2 1.2M6.2 1.8h3.6" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <span>{token.text}</span>
        </button>
      );
    }
    return (
      <span key={key} className={`recipe-step-duration-text${token.bold ? ' is-bold' : ''}`}>
        {token.text}
      </span>
    );
  });
}

export function RecipeStepRichContent(props: {
  text: string;
  variant: 'cook' | 'detail' | 'preview';
  mode?: 'auto' | 'raw';
  checkedSubstepIndices?: readonly number[];
  onToggleSubstep?: (substepIndex: number) => void;
  onStartDurationTimer?: (seconds: number, label: string) => void;
  onToggleMode?: () => void;
}) {
  const mode = props.mode ?? 'auto';
  const parsed = parseRecipeStepContent(props.text, { mode });
  const interactiveTimers = props.variant === 'cook' && Boolean(props.onStartDurationTimer);
  const canCheckSubsteps = props.variant === 'cook' && Boolean(props.onToggleSubstep);
  const checkedSet = new Set(props.checkedSubstepIndices ?? []);

  if (parsed.blocks.length === 0) {
    return null;
  }

  return (
    <div
      className={`recipe-step-rich is-${props.variant}${parsed.format === 'auto-split' ? ' is-auto-split' : ''}`}
      data-step-format={parsed.format}
    >
      {props.variant === 'cook' && parsed.hasAutoSplit && props.onToggleMode ? (
        <div className="recipe-step-auto-split-bar">
          <span className="recipe-step-auto-split-hint">
            {mode === 'raw' ? '当前显示原文段落' : `已自动拆成 ${parsed.substepCount} 小步，点序号可勾选进度`}
          </span>
          <button
            type="button"
            className="recipe-step-auto-split-toggle"
            onClick={props.onToggleMode}
          >
            {mode === 'raw' ? '恢复分步阅读' : '查看原文'}
          </button>
        </div>
      ) : null}

      <div className="recipe-step-blocks">
        {parsed.blocks.map((block, blockIndex) => {
          if (block.kind === 'substep') {
            const isChecked = canCheckSubsteps && checkedSet.has(block.substepIndex);
            const displayNumber = block.substepIndex + 1;
            return (
              <div
                key={`substep-${blockIndex}`}
                className={`recipe-step-substep${isChecked ? ' is-checked' : ''}`}
              >
                <div className="recipe-step-substep-main">
                  {canCheckSubsteps ? (
                    <button
                      type="button"
                      role="checkbox"
                      aria-checked={isChecked}
                      aria-label={isChecked ? `取消勾选第 ${displayNumber} 小步` : `标记第 ${displayNumber} 小步完成`}
                      className={`recipe-step-substep-marker is-interactive${isChecked ? ' is-checked' : ''}${block.ordered ? '' : ' is-bullet'}`}
                      onClick={() => props.onToggleSubstep?.(block.substepIndex)}
                    >
                      <span className="recipe-step-substep-badge" aria-hidden="true">
                        {isChecked ? (
                          <svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">
                            <path
                              d="M3.5 8.4 6.6 11.4 12.6 5"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                            />
                          </svg>
                        ) : block.ordered ? (
                          displayNumber
                        ) : (
                          <span className="recipe-step-substep-dot" />
                        )}
                      </span>
                    </button>
                  ) : (
                    <span
                      className={`recipe-step-substep-marker${block.ordered ? '' : ' is-bullet'}`}
                      aria-hidden="true"
                    >
                      {block.ordered ? displayNumber : <span className="recipe-step-substep-dot" />}
                    </span>
                  )}

                  <div className="recipe-step-substep-body">
                    <div className="recipe-step-substep-text">
                      {renderInlineTokens(block.tokens, {
                        interactiveTimers,
                        onStartDurationTimer: props.onStartDurationTimer,
                        keyPrefix: `b${blockIndex}-t`,
                      })}
                    </div>
                    {block.notes.length > 0 ? (
                      <div className="recipe-step-substep-notes">
                        {block.notes.map((noteTokens, noteIdx) => (
                          <p key={`note-${blockIndex}-${noteIdx}`} className="recipe-step-note">
                            {renderInlineTokens(noteTokens, {
                              interactiveTimers,
                              onStartDurationTimer: props.onStartDurationTimer,
                              keyPrefix: `b${blockIndex}-n${noteIdx}`,
                            })}
                          </p>
                        ))}
                      </div>
                    ) : null}
                  </div>
                </div>
              </div>
            );
          }

          if (block.kind === 'note') {
            return (
              <p key={`note-${blockIndex}`} className="recipe-step-note is-standalone">
                {renderInlineTokens(block.tokens, {
                  interactiveTimers,
                  onStartDurationTimer: props.onStartDurationTimer,
                  keyPrefix: `n${blockIndex}`,
                })}
              </p>
            );
          }

          return (
            <p key={`para-${blockIndex}`} className="recipe-step-paragraph">
              {renderInlineTokens(block.tokens, {
                interactiveTimers,
                onStartDurationTimer: props.onStartDurationTimer,
                keyPrefix: `p${blockIndex}`,
              })}
            </p>
          );
        })}
      </div>
    </div>
  );
}
