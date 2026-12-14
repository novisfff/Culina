import { BrowserWasmWakeEngine } from './browserWasmWakeEngine';
import { routeCookingVoiceCommand } from './cookingVoiceCommandRouter';
import type { CookingVoiceEngineCallbacks, CookingVoiceWakeEngine } from './types';

export function createEngine(callbacks: CookingVoiceEngineCallbacks): CookingVoiceWakeEngine {
  return new BrowserWasmWakeEngine(callbacks);
}

export const routeCommand = routeCookingVoiceCommand;
