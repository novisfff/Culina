import { useEffect, useState } from 'react';

const TABLET_VIEWPORT_QUERY = '(min-width: 768px) and (max-width: 1023px)';

function getIsTabletViewport() {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(TABLET_VIEWPORT_QUERY).matches
    : false;
}

export function useTabletViewport(override?: boolean) {
  const [matched, setMatched] = useState(getIsTabletViewport);

  useEffect(() => {
    if (override !== undefined) return undefined;
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mediaQuery = window.matchMedia(TABLET_VIEWPORT_QUERY);
    const handleChange = () => setMatched(mediaQuery.matches);
    handleChange();
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, [override]);

  return override !== undefined ? override : matched;
}
