import { useEffect, useState } from 'react';

const MOBILE_VIEWPORT_QUERY = '(max-width: 767px)';
const TABLET_VIEWPORT_QUERY = '(min-width: 768px) and (max-width: 1023px)';

function getMatchesMediaQuery(query: string) {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(query).matches
    : false;
}

export function useMobileViewport(override?: boolean) {
  const [matched, setMatched] = useState(() => getMatchesMediaQuery(MOBILE_VIEWPORT_QUERY));

  useEffect(() => {
    if (override !== undefined) return undefined;
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mediaQuery = window.matchMedia(MOBILE_VIEWPORT_QUERY);
    const handleChange = () => setMatched(mediaQuery.matches);
    handleChange();
    mediaQuery.addEventListener('change', handleChange);
    return () => mediaQuery.removeEventListener('change', handleChange);
  }, [override]);

  return override !== undefined ? override : matched;
}

export function useTabletViewport(override?: boolean) {
  const [matched, setMatched] = useState(() => getMatchesMediaQuery(TABLET_VIEWPORT_QUERY));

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
