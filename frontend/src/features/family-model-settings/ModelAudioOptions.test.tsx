import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ModelAudioOptions } from './ModelAudioOptions';
import { createEmptyFamilyModelDraft } from './familyModelSettingsModel';

describe('ModelAudioOptions', () => {
  it('shows the adapter default voice and 0.5x-2.0x speed slider for TTS', () => {
    const binding = createEmptyFamilyModelDraft().bindings.find((item) => item.capability === 'tts')!;
    const onChange = vi.fn();
    const { rerender } = render(<ModelAudioOptions binding={binding} dashscope={false} disabled={false} onChange={onChange} />);
    expect(screen.getByLabelText('音色')).toHaveAttribute('placeholder', '默认 alloy');
    const slider = screen.getByLabelText('播报语速');
    fireEvent.change(slider, { target: { value: '1.3' } });
    expect(onChange).toHaveBeenCalledWith({ speed: 1.3 });

    rerender(<ModelAudioOptions binding={binding} dashscope disabled={false} onChange={onChange} />);
    expect(screen.getByLabelText('音色')).toHaveAttribute('placeholder', '默认 Cherry');
  });

  it.each([
    ['cosyvoice-v3-plus', '默认 longanyang'],
    ['cosyvoice-v2', '默认 longxiaochun'],
    ['qwen3-tts-flash', '默认 Cherry'],
  ])('shows the native TTS default for %s', (model, placeholder) => {
    const original = createEmptyFamilyModelDraft().bindings.find((item) => item.capability === 'tts')!;
    render(<ModelAudioOptions binding={{ ...original, requested_model: model }} dashscope disabled={false} onChange={vi.fn()} />);
    expect(screen.getByLabelText('音色')).toHaveAttribute('placeholder', placeholder);
  });

  it.each(['qwen3-tts-flash', 'qwen3-tts-flash-2025-11-27', 'qwen-tts'])('shows fixed WAV for native %s while offering OPUS on OpenAI compatible', async (model) => {
    const user = userEvent.setup();
    const binding = createEmptyFamilyModelDraft().bindings.find((item) => item.capability === 'tts')!;
    const onChange = vi.fn();
    const { rerender } = render(<ModelAudioOptions binding={{ ...binding, requested_model: model }} dashscope disabled={false} onChange={onChange} />);
    expect(screen.getByRole('button', { name: '音频格式' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '音频格式' })).toHaveTextContent('WAV');
    expect(screen.getByText('当前 Qwen 播报模型固定返回 WAV。')).toBeInTheDocument();
    expect(onChange).not.toHaveBeenCalled();

    rerender(<ModelAudioOptions binding={{ ...binding, requested_model: model }} dashscope={false} disabled={false} onChange={onChange} />);
    const opusButton = screen.getByRole('button', { name: 'OPUS' });
    expect(opusButton).toBeEnabled();
    await user.click(opusButton);
    expect(onChange).toHaveBeenCalledWith({ output_format: 'opus' });
  });

  it('offers Cantonese language preset and universal hotwords for both OpenAI and DashScope STT', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    const binding = createEmptyFamilyModelDraft().bindings.find((item) => item.capability === 'stt')!;
    const { rerender } = render(<ModelAudioOptions binding={binding} dashscope={false} disabled={false} onChange={onChange} />);

    await user.click(screen.getByRole('button', { name: '粤语' }));
    expect(onChange).toHaveBeenCalledWith({ language_hint: 'yue' });

    const openaiHotwords = screen.getByLabelText('识别热词');
    await user.type(openaiHotwords, '蚝油、陈皮');
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith({ hotwords: ['蚝油', '陈皮'] });

    onChange.mockClear();
    rerender(<ModelAudioOptions binding={binding} dashscope disabled={false} onChange={onChange} />);
    const input = screen.getByLabelText('识别热词');
    await user.clear(input);
    await user.type(input, '藜麦、藜麦、鹰嘴豆');
    expect(onChange).not.toHaveBeenCalled();
    await user.tab();
    expect(onChange).toHaveBeenLastCalledWith({ hotwords: ['藜麦', '鹰嘴豆'] });

    onChange.mockClear();
    await user.clear(input);
    await user.type(input, 'a'.repeat(81));
    await user.tab();
    expect(onChange).not.toHaveBeenCalled();
    expect(input).toHaveAttribute('aria-invalid', 'true');
  });
});
