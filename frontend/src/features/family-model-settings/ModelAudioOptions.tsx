import { useEffect, useId, useState } from 'react';
import type { FamilyModelBindingDraft, FamilyModelTtsBindingDraft } from '../../api/types/modelUsage';
import { DEFAULT_TTS_SPEED } from './familyModelSettingsModel';
import { STT_LANGUAGE_PRESETS } from './familyModelSettingsOptions';

function voicePlaceholder(binding: FamilyModelBindingDraft, dashscope: boolean): string {
  if (!dashscope) return '默认 alloy';
  const model = binding.requested_model.trim().toLowerCase();
  if (model.startsWith('cosyvoice-')) {
    return model.startsWith('cosyvoice-v3') ? '默认 longanyang' : '默认 longxiaochun';
  }
  return '默认 Cherry';
}

export function ModelAudioOptions({ binding, dashscope, disabled, onChange, onValidityChange }: {
  binding: FamilyModelBindingDraft;
  dashscope: boolean;
  disabled: boolean;
  onChange: (patch: Partial<FamilyModelBindingDraft>) => void;
  onValidityChange?: (valid: boolean) => void;
}) {
  const hotwordsId = useId();
  const [hotwords, setHotwords] = useState(binding.capability === 'stt' ? binding.hotwords.join('、') : '');
  const savedWords = binding.capability === 'stt' ? binding.hotwords.join('、') : '';
  useEffect(() => { setHotwords(savedWords); }, [savedWords]);

  const parseHotwords = (raw: string) => [...new Set(raw.split(/[,，、\n]/).map((word) => word.trim()).filter(Boolean))];
  const isHotwordsValid = (items: string[]) => items.length <= 32 && items.every((word) => word.length <= 80);

  const words = parseHotwords(hotwords);
  const validWords = isHotwordsValid(words);
  const commitHotwordsList = (nextWords: string[]) => {
    setHotwords(nextWords.join('、'));
    const nextValid = isHotwordsValid(nextWords);
    onValidityChange?.(nextValid);
    if (nextValid) onChange({ hotwords: nextWords });
  };
  const model = binding.requested_model.trim().toLowerCase();
  const fixedWav = dashscope && binding.capability === 'tts'
    && (model.startsWith('qwen-tts') || model.startsWith('qwen3-tts')) && !model.includes('-realtime');

  if (binding.capability === 'stt') {
    const currentLanguage = (binding.language_hint ?? '').trim();
    const isCustomLanguage = currentLanguage.length > 0
      && !STT_LANGUAGE_PRESETS.some((preset) => preset.value === currentLanguage);

    return (
      <div className="family-model-settings-audio-stack">
        <div className="family-model-settings-field">
          <span>识别语言</span>
          <div className="family-model-settings-cap-pills" role="group" aria-label="识别语言">
            {STT_LANGUAGE_PRESETS.map((preset) => {
              const active = currentLanguage === preset.value;
              return (
                <button
                  key={preset.value || 'auto'}
                  type="button"
                  className={`family-model-settings-cap-pill ${active ? 'is-active' : ''}`}
                  aria-pressed={active}
                  disabled={disabled}
                  onClick={() => onChange({ language_hint: preset.value || null })}
                >
                  {preset.label}
                </button>
              );
            })}
            {isCustomLanguage ? (
              <span className="family-model-settings-cap-pill is-active" aria-label={`当前自定义语言 ${currentLanguage}`}>
                {currentLanguage}
              </span>
            ) : null}
          </div>
          <small>优先按所选语言识别厨房口语；选「自动识别」则由模型自行判断。</small>
        </div>

        <div className="family-model-settings-field family-model-settings-hotwords-field">
          <div className="family-model-settings-hotwords-head">
            <label htmlFor={hotwordsId}>识别热词</label>
            <div className="family-model-settings-hotwords-meta">
              {words.length > 0 && !disabled ? (
                <button
                  type="button"
                  className="family-model-settings-hotwords-clear"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={() => commitHotwordsList([])}
                >
                  清空
                </button>
              ) : null}
              <span
                className={`family-model-settings-hotwords-count ${!validWords ? 'is-invalid' : words.length > 0 ? 'is-filled' : ''}`}
                aria-live="polite"
              >
                {words.length} / 32
              </span>
            </div>
          </div>
          <textarea
            id={hotwordsId}
            className="family-model-settings-hotwords-input"
            aria-label="识别热词"
            rows={3}
            value={hotwords}
            disabled={disabled}
            aria-invalid={!validWords}
            placeholder="例如：藜麦、鹰嘴豆、干锅花菜（用逗号、顿号或换行分隔）"
            onChange={(event) => {
              const next = event.target.value;
              setHotwords(next);
              onValidityChange?.(isHotwordsValid(parseHotwords(next)));
            }}
            onBlur={() => {
              if (validWords && words.join('、') !== savedWords) onChange({ hotwords: words });
            }}
          />
          {words.length > 0 ? (
            <div className="family-model-settings-hotwords-tags" role="list" aria-label="已识别热词列表">
              {words.map((word) => {
                const tooLong = word.length > 80;
                return (
                  <span
                    key={word}
                    role="listitem"
                    className={`family-model-settings-hotword-chip ${tooLong ? 'is-too-long' : ''}`}
                  >
                    <span className="family-model-settings-hotword-chip-text">{word}</span>
                    {!disabled ? (
                      <button
                        type="button"
                        className="family-model-settings-hotword-chip-remove"
                        aria-label={`移除热词 ${word}`}
                        onMouseDown={(event) => event.preventDefault()}
                        onClick={() => commitHotwordsList(words.filter((item) => item !== word))}
                      >
                        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
                          <path d="M4.5 4.5 11.5 11.5M11.5 4.5 4.5 11.5" />
                        </svg>
                      </button>
                    ) : null}
                  </span>
                );
              })}
            </div>
          ) : null}
          <small role={validWords ? undefined : 'alert'}>
            {validWords
              ? '用逗号、顿号或换行分隔家中常说菜名与调料，最多 32 个；DashScope 与 OpenAI Whisper 均会自动生效。'
              : '最多 32 个热词，每个不超过 80 字；当前修改尚未保存。'}
          </small>
        </div>
      </div>
    );
  }

  if (binding.capability === 'tts') {
    const speed = typeof binding.speed === 'number' && Number.isFinite(binding.speed)
      ? binding.speed
      : DEFAULT_TTS_SPEED;
    const allowedFormats: readonly FamilyModelTtsBindingDraft['output_format'][] = fixedWav
      ? ['wav']
      : dashscope
        ? ['mp3', 'wav']
        : ['mp3', 'opus', 'wav', 'flac'];
    const displayFormats = fixedWav
      ? allowedFormats
      : ([...new Set([...allowedFormats, binding.output_format])] as FamilyModelTtsBindingDraft['output_format'][]);
    const activeFormat = fixedWav ? 'wav' : binding.output_format;

    return (
      <div className="family-model-settings-audio-stack">
        <div className="family-model-settings-form-grid">
          <label className="family-model-settings-field">
            <span>音色</span>
            <input
              aria-label="音色"
              value={binding.voice || ''}
              maxLength={80}
              disabled={disabled}
              placeholder={voicePlaceholder(binding, dashscope)}
              onChange={(event) => onChange({ voice: event.target.value.trim() || null })}
            />
            <small>填写当前模型支持的音色名称；留空使用默认音色。</small>
          </label>

          <div className="family-model-settings-field">
            <div className="family-model-settings-slider-head">
              <span>播报语速</span>
              <strong className="family-model-settings-slider-value">{speed.toFixed(1)}x</strong>
            </div>
            <div className="family-model-settings-slider-control">
              <span aria-hidden="true">慢</span>
              <input
                aria-label="播报语速"
                type="range"
                min={0.5}
                max={2.0}
                step={0.1}
                value={speed}
                disabled={disabled}
                onChange={(event) => onChange({ speed: Number(Number(event.target.value).toFixed(1)) })}
              />
              <span aria-hidden="true">快</span>
            </div>
            <small>支持 0.5x – 2.0x 调节，OpenAI 与百炼播报均生效。</small>
          </div>
        </div>

        <div className="family-model-settings-field">
          <span>音频格式</span>
          {fixedWav ? (
            <div className="family-model-settings-cap-pills">
              <button
                type="button"
                aria-label="音频格式"
                className="family-model-settings-cap-pill is-locked"
                disabled
              >
                WAV
              </button>
            </div>
          ) : (
            <div className="family-model-settings-cap-pills" role="group" aria-label="音频格式">
              {displayFormats.map((format) => {
                const active = activeFormat === format;
                return (
                  <button
                    key={format}
                    type="button"
                    className={`family-model-settings-cap-pill ${active ? 'is-active' : ''}`}
                    aria-pressed={active}
                    disabled={disabled}
                    onClick={() => onChange({ output_format: format })}
                  >
                    {format.toUpperCase()}
                  </button>
                );
              })}
            </div>
          )}
          <small>
            {fixedWav
              ? '当前 Qwen 播报模型固定返回 WAV。'
              : dashscope
                ? 'CosyVoice 支持 MP3 与 WAV，默认 MP3。'
                : '默认 MP3；OPUS 体积更小，WAV / FLAC 为无损格式。'}
          </small>
        </div>
      </div>
    );
  }

  return null;
}
