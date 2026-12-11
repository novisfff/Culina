import { createContext, useContext, type ReactNode } from 'react';
import type { MediaAsset } from '../../../api/types';

const EMPTY_MEDIA_MAP: ReadonlyMap<string, MediaAsset> = new Map();

const AiConversationMediaContext = createContext<ReadonlyMap<string, MediaAsset>>(EMPTY_MEDIA_MAP);

export function AiConversationMediaProvider({
  mediaById,
  children,
}: {
  mediaById: ReadonlyMap<string, MediaAsset>;
  children: ReactNode;
}) {
  return (
    <AiConversationMediaContext.Provider value={mediaById}>
      {children}
    </AiConversationMediaContext.Provider>
  );
}

export function useAiConversationMediaMap(): ReadonlyMap<string, MediaAsset> {
  return useContext(AiConversationMediaContext);
}
