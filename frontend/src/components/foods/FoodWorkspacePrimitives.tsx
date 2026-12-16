import { AppLogoIcon } from '../../app/shellIcons';

export type FoodIconName =
  | 'bell'
  | 'bookOpen'
  | 'bowl'
  | 'calendar'
  | 'cloche'
  | 'edit'
  | 'heart'
  | 'heartFilled'
  | 'home'
  | 'clock'
  | 'package'
  | 'pin'
  | 'play'
  | 'plus'
  | 'receipt'
  | 'search'
  | 'list'
  | 'logo'
  | 'star'
  | 'refresh'
  | 'arrowLeft'
  | 'arrowRight'
  | 'check'
  | 'clipboard'
  | 'moon'
  | 'save'
  | 'sun'
  | 'tag'
  | 'trash';

const ICON_PATHS: Partial<Record<FoodIconName, string>> = {
  bowl: 'M5 12h14a7 7 0 0 1-14 0ZM8 19h8M8 8c-.7-.8-.7-1.6 0-2.4M12 8c-.7-.8-.7-1.6 0-2.4M16 8c-.7-.8-.7-1.6 0-2.4',
  bookOpen: 'M4 5.5A2.5 2.5 0 0 1 6.5 3H11v17H6.5A2.5 2.5 0 0 0 4 22V5.5ZM20 5.5A2.5 2.5 0 0 0 17.5 3H13v17h4.5A2.5 2.5 0 0 1 20 22V5.5Z',
  bell: 'M6 9a6 6 0 0 1 12 0c0 7 3 6 3 8H3c0-2 3-1 3-8M10 20a2 2 0 0 0 4 0',
  calendar: 'M7 3v4M17 3v4M8 11h8',
  cloche: 'M4 17h16M6 17a6 6 0 0 1 12 0M12 8V5M9.5 5h5M3 20h18',
  edit: 'M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z',
  package: 'M21 8l-9-5-9 5v8l9 5 9-5V8ZM3.3 7.3 12 12l8.7-4.7M12 22V12',
  pin: 'M12 21s-6-5.3-6-10a6 6 0 1 1 12 0c0 4.7-6 10-6 10Z',
  play: 'M8 5v14l11-7Z',
  heart: 'M20.4 5.6a5 5 0 0 0-7.1 0L12 6.9l-1.3-1.3a5 5 0 0 0-7.1 7.1L12 21l8.4-8.3a5 5 0 0 0 0-7.1Z',
  heartFilled: 'M20.4 5.6a5 5 0 0 0-7.1 0L12 6.9l-1.3-1.3a5 5 0 0 0-7.1 7.1L12 21l8.4-8.3a5 5 0 0 0 0-7.1Z',
  home: 'm3 11 9-8 9 8M5 10v10h14V10M10 20v-6h4v6',
  clock: 'M12 7v5l3.5 2',
  plus: 'M12 8v8M8 12h8',
  receipt: 'M6 3h12v18l-3-2-3 2-3-2-3 2V3ZM9 8h6M9 12h3M15.5 13.5 17 15l3-3',
  search: 'm16 16 4 4',
  list: 'M9 7h10M9 12h10M9 17h10M5 7h.01M5 12h.01M5 17h.01',
  star: 'm12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2-5.6-3-5.6 3 1.1-6.2L3 9.6l6.2-.9L12 3Z',
  refresh: 'M20 11a8 8 0 0 0-14.4-4.7L4 8M4 4v4h4M4 13a8 8 0 0 0 14.4 4.7L20 16M20 20v-4h-4',
  arrowLeft: 'M19 12H5M12 19l-7-7 7-7',
  arrowRight: 'M5 12h14M12 5l7 7-7 7',
  check: 'm5 12 4 4L19 6',
  clipboard: 'M9 4h6l1 2h2a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h2l1-2ZM9 4h6v4H9zM9 13h6M9 17h4',
  moon: 'M20 14.5A7.5 7.5 0 0 1 9.5 4 8 8 0 1 0 20 14.5Z',
  save: 'M5 4h12l2 2v14H5V4ZM8 4v6h8V4M8 20v-6h8v6',
  sun: 'M12 2v2M12 20v2M4.93 4.93l1.42 1.42M17.65 17.65l1.42 1.42M2 12h2M20 12h2M4.93 19.07l1.42-1.42M17.65 6.35l1.42-1.42',
  tag: 'M20 13.5 13.5 20 4 10.5V4h6.5L20 13.5Z',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 14h10l1-14M9 7V4h6v3',
};

const ICON_CIRCLES: Partial<Record<FoodIconName, [number, number, number]>> = {
  clock: [12, 12, 9],
  plus: [12, 12, 9],
  search: [11, 11, 6.5],
  sun: [12, 12, 4],
  tag: [8.5, 8.5, 1],
  pin: [12, 11, 2.2],
};

export function FoodUiIcon(props: { name: FoodIconName; className?: string }) {
  if (props.name === 'logo') {
    return <AppLogoIcon className={props.className} />;
  }

  const circle = ICON_CIRCLES[props.name];
  const path = ICON_PATHS[props.name];
  const isFilled = props.name === 'heartFilled' || props.name === 'play';

  return (
    <svg
      width={20}
      height={20}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={props.name === 'play' ? 1.5 : 2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={props.className}
    >
      {props.name === 'calendar' && <rect x="4" y="6" width="16" height="14" rx="2" />}
      {circle && <circle cx={circle[0]} cy={circle[1]} r={circle[2]} />}
      {path && <path d={path} fill={isFilled ? 'currentColor' : undefined} />}
    </svg>
  );
}
