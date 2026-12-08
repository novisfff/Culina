import {
  AI_WELCOME_SECONDARY_CHIPS,
  AI_WELCOME_SUGGESTIONS,
  getWelcomeTimeGreeting,
  type AiWelcomeSuggestionAction,
  type AiWelcomeSuggestionIcon,
} from './AiWorkspaceOptions';

function WelcomeSuggestionIcon({ name }: { name: AiWelcomeSuggestionIcon }) {
  switch (name) {
    case 'dish':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M3 14h18" />
          <path d="M5 14a7 7 0 0 1 14 0" />
          <path d="M12 4v3" />
          <path d="M4 18h16" />
        </svg>
      );
    case 'leaf':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M5 19c1-8 6-13 14-14-1 8-6 13-14 14Z" />
          <path d="M5 19c3-4 6-7 10-10" />
        </svg>
      );
    case 'bag':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z" />
          <path d="M3 6h18" />
          <path d="M16 10a4 4 0 0 1-8 0" />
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
    case 'meal':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M4 13a8 8 0 0 0 16 0H4Z" />
          <path d="M9 21h6" />
        </svg>
      );
    case 'flame':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 3c2.5 3 5 5.6 5 9.5a5 5 0 0 1-10 0c0-1.8.8-3.5 2-4.8.2 1.3.9 2.3 1.8 2.8-.3-2.5.4-5.2 1.2-7.5Z" />
        </svg>
      );
    case 'edit':
      return (
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M12 20h9" />
          <path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z" />
        </svg>
      );
  }
}

export function AiWelcomePrompt(props: {
  onPickSuggestion: (value: string, mode?: AiWelcomeSuggestionAction) => void;
}) {
  const greeting = getWelcomeTimeGreeting();

  return (
    <div className="ai-empty-prompt">
      <section className="ai-welcome-card">
        <div className="ai-welcome-visual" aria-hidden="true">
          <img
            src="/assets/chatbot.webp"
            alt=""
            className="ai-bot-visual-img"
          />
        </div>
        <div className="ai-welcome-copy">
          <strong>{greeting}</strong>
          <span>结合家里现有食材、口味习惯与餐食计划，给你现成建议，确认后再保存。</span>
        </div>
      </section>

      <div className="ai-welcome-grid" aria-label="快捷问题">
        {AI_WELCOME_SUGGESTIONS.map((suggestion) => (
          <button
            key={suggestion.title}
            type="button"
            className="ai-suggestion-grid-card"
            onClick={() => props.onPickSuggestion(suggestion.prompt, suggestion.action)}
          >
            <span className={`ai-suggestion-grid-card-icon tone-${suggestion.tone}`} aria-hidden="true">
              <WelcomeSuggestionIcon name={suggestion.icon} />
            </span>
            <div className="ai-suggestion-grid-card-body">
              <div className="ai-suggestion-grid-card-head">
                <strong>{suggestion.title}</strong>
                <span className="ai-suggestion-grid-card-mode">
                  {suggestion.action === 'send' ? '直接问' : '填模板'}
                </span>
              </div>
              <span>{suggestion.desc}</span>
            </div>
          </button>
        ))}
      </div>

      <div className="ai-welcome-chips" aria-label="更多常用操作">
        {AI_WELCOME_SECONDARY_CHIPS.map((chip) => (
          <button
            key={chip.title}
            type="button"
            className="ai-welcome-chip"
            onClick={() => props.onPickSuggestion(chip.prompt, chip.action)}
          >
            <WelcomeSuggestionIcon name={chip.icon} />
            <span>{chip.title}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
