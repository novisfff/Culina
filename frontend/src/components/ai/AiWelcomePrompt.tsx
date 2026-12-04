import { AI_WELCOME_SUGGESTIONS, type AiWelcomeSuggestionIcon } from './AiWorkspaceOptions';

function WelcomeSuggestionIcon({ name }: { name: AiWelcomeSuggestionIcon }) {
  switch (name) {
    case 'leaf':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M5 19c1-8 6-13 14-14-1 8-6 13-14 14Z" />
          <path d="M5 19c3-4 6-7 10-10" />
        </svg>
      );
    case 'box':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" />
          <path d="m3.3 7 8.7 5 8.7-5" />
          <path d="M12 22V12" />
        </svg>
      );
    case 'calendar':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <rect x="3" y="4" width="18" height="17" rx="2.5" />
          <path d="M8 2v4M16 2v4M3 10h18" />
        </svg>
      );
    case 'cart':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <circle cx="9" cy="20" r="1.5" />
          <circle cx="17" cy="20" r="1.5" />
          <path d="M3 4h2l2.2 10.5a2 2 0 0 0 2 1.5h7.8a2 2 0 0 0 1.9-1.5L21 7H6" />
        </svg>
      );
    case 'pot':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M4 11h16v4a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5v-4Z" />
          <path d="M2 11h20M9 7V5M15 7V5" />
        </svg>
      );
    case 'meal':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M4 13a8 8 0 0 0 16 0H4Z" />
          <path d="M9 21h6M8 9c0-1.5 1-2.5 1-4M12 9c0-1.5 1-2.5 1-4M16 9c0-1.5 1-2.5 1-4" />
        </svg>
      );
    case 'flame':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 3c2.5 3 5 5.6 5 9.5a5 5 0 0 1-10 0c0-1.8.8-3.5 2-4.8.2 1.3.9 2.3 1.8 2.8-.3-2.5.4-5.2 1.2-7.5Z" />
        </svg>
      );
  }
}

export function AiWelcomePrompt(props: { onPickSuggestion: (value: string) => void }) {
  return (
    <div className="ai-empty-prompt">
      <section className="ai-welcome-card">
        <div className="ai-welcome-visual" aria-hidden="true">
          <img
            src="/assets/bot_area.webp"
            alt=""
            className="ai-bot-visual-img"
          />
        </div>
        <div className="ai-welcome-copy">
          <strong>你好，我是你的 AI 厨房助手</strong>
          <span>我可以帮你根据现有食材推荐菜谱、安排晚餐、分析临期食材，生成采购清单草稿，确认后再保存。</span>
        </div>
      </section>
      <div className="ai-welcome-grid" aria-label="快捷问题">
        {AI_WELCOME_SUGGESTIONS.map((suggestion) => (
          <button
            key={suggestion.title}
            type="button"
            className="ai-suggestion-grid-card"
            onClick={() => props.onPickSuggestion(suggestion.prompt)}
          >
            <div className="ai-suggestion-grid-card-head">
              <span className="ai-suggestion-grid-card-icon" aria-hidden="true">
                <WelcomeSuggestionIcon name={suggestion.icon} />
              </span>
              <strong>{suggestion.title}</strong>
            </div>
            <span>{suggestion.desc}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
