import type { CookingVoiceEngineCallbacks, CookingVoiceWakeEngine } from './types';

/**
 * Dynamic import boundary keeping all voice-engine runtime code (CacheStorage
 * downloader, WAV encoder, AudioWorklet host, Worker launcher, chime player)
 * out of the static `eat` route bundle.
 */
export async function createBrowserCookingVoiceEngine(
  callbacks: CookingVoiceEngineCallbacks,
): Promise<CookingVoiceWakeEngine> {
  const { BrowserWasmWakeEngine } = await import('./browserWasmWakeEngine');
  return new BrowserWasmWakeEngine(callbacks);
}
