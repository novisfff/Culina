import type { CookingVoiceRouteContext, CookingVoiceRouteDecision } from './cookingVoiceCommandRouter';
import type { CookingVoiceEngineCallbacks, CookingVoiceWakeEngine } from './types';

export type CookingVoiceRuntimeBundle = {
  createEngine: (callbacks: CookingVoiceEngineCallbacks) => CookingVoiceWakeEngine;
  routeCommand: (rawText: string, context: CookingVoiceRouteContext) => CookingVoiceRouteDecision;
};

/**
 * Dynamic import boundary keeping all voice-engine runtime code (CacheStorage
 * downloader, WAV encoder, AudioWorklet host, Worker launcher, chime player,
 * and command router) in its own registered `cooking-voice-runtime` chunk.
 */
export async function loadCookingVoiceRuntime(): Promise<CookingVoiceRuntimeBundle> {
  const entry = await import('./cookingVoiceRuntimeEntry');
  return {
    createEngine: entry.createEngine,
    routeCommand: entry.routeCommand,
  };
}

export async function createBrowserCookingVoiceEngine(
  callbacks: CookingVoiceEngineCallbacks,
): Promise<CookingVoiceWakeEngine> {
  const runtime = await loadCookingVoiceRuntime();
  return runtime.createEngine(callbacks);
}
