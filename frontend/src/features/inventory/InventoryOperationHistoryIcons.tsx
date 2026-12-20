import type { InventoryHistoryIconKey } from './inventoryOperationHistoryModel';

type IconProps = {
  size?: number;
  className?: string;
};

function SvgIcon(props: IconProps & { children: React.ReactNode }) {
  const size = props.size ?? 16;
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.9"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={props.className}
    >
      {props.children}
    </svg>
  );
}

export function OperationTypeIcon(props: IconProps & { iconKey: InventoryHistoryIconKey }) {
  switch (props.iconKey) {
    case 'cart':
      return (
        <SvgIcon size={props.size} className={props.className}>
          <circle cx="9" cy="19" r="1.5" />
          <circle cx="17" cy="19" r="1.5" />
          <path d="M3 5h2.5l2.2 10h10.8l2-7H6.5" />
        </SvgIcon>
      );
    case 'clipboard':
      return (
        <SvgIcon size={props.size} className={props.className}>
          <path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2" />
          <rect x="9" y="3" width="6" height="4" rx="1" />
          <path d="m9.5 13 2 2 3.5-4" />
        </SvgIcon>
      );
    case 'trash':
      return (
        <SvgIcon size={props.size} className={props.className}>
          <path d="M4 7h16" />
          <path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
          <path d="M7 7l1 12a2 2 0 0 0 2 2h4a2 2 0 0 0 2-2l1-12" />
        </SvgIcon>
      );
    case 'minus':
      return (
        <SvgIcon size={props.size} className={props.className}>
          <circle cx="12" cy="12" r="8.5" />
          <path d="M8.5 12h7" />
        </SvgIcon>
      );
    case 'plus':
      return (
        <SvgIcon size={props.size} className={props.className}>
          <circle cx="12" cy="12" r="8.5" />
          <path d="M12 8.5v7" />
          <path d="M8.5 12h7" />
        </SvgIcon>
      );
    case 'calendar':
      return (
        <SvgIcon size={props.size} className={props.className}>
          <rect x="4" y="5" width="16" height="15" rx="2" />
          <path d="M8 3v4" />
          <path d="M16 3v4" />
          <path d="M4 10h16" />
        </SvgIcon>
      );
    case 'cook':
      return (
        <SvgIcon size={props.size} className={props.className}>
          <path d="M4 12h16v3a5 5 0 0 1-5 5H9a5 5 0 0 1-5-5v-3Z" />
          <path d="M2 12h20" />
          <path d="M9 8c0-1.5 1.5-1.5 1.5-3" />
          <path d="M14 8c0-1.5 1.5-1.5 1.5-3" />
        </SvgIcon>
      );
    case 'sliders':
    default:
      return (
        <SvgIcon size={props.size} className={props.className}>
          <path d="M4 8h16" />
          <path d="M4 16h16" />
          <circle cx="9" cy="8" r="2" fill="currentColor" stroke="none" />
          <circle cx="15" cy="16" r="2" fill="currentColor" stroke="none" />
        </SvgIcon>
      );
  }
}

export function HistoryClockIcon(props: IconProps) {
  return (
    <SvgIcon size={props.size ?? 15} className={props.className}>
      <circle cx="12" cy="12" r="8.5" />
      <path d="M12 7.5v4.5l3 2" />
    </SvgIcon>
  );
}

export function HistoryUndoIcon(props: IconProps) {
  return (
    <SvgIcon size={props.size ?? 15} className={props.className}>
      <path d="M7 8.5A6.5 6.5 0 1 1 6.7 15" />
      <path d="M7 5v3.5h3.5" />
    </SvgIcon>
  );
}

export function HistoryBackIcon(props: IconProps) {
  return (
    <SvgIcon size={props.size ?? 18} className={props.className}>
      <path d="M15 6 9 12l6 6" />
    </SvgIcon>
  );
}

export function HistoryAlertIcon(props: IconProps) {
  return (
    <SvgIcon size={props.size ?? 15} className={props.className}>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 8v4.5" />
      <circle cx="12" cy="16.2" r="0.9" fill="currentColor" stroke="none" />
    </SvgIcon>
  );
}

export function HistoryChevronIcon(props: IconProps) {
  return (
    <SvgIcon size={props.size ?? 16} className={props.className}>
      <path d="m9 6 6 6-6 6" />
    </SvgIcon>
  );
}
