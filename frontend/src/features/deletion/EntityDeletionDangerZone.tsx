import { ActionButton } from '../../components/ui-kit';

export type EntityDeletionDangerZoneProps = {
  title: string;
  description: string;
  actionLabel: string;
  loadingLabel?: string;
  disabled?: boolean;
  isLoading?: boolean;
  errorMessage?: string | null;
  className?: string;
  onTrigger: () => void;
};

export function EntityDeletionDangerZone(props: EntityDeletionDangerZoneProps) {
  return (
    <section
      className={['ui-danger-zone', props.className].filter(Boolean).join(' ')}
      aria-label={props.title}
    >
      <div className="ui-danger-zone-copy">
        <strong className="ui-danger-zone-title">{props.title}</strong>
        <p className="ui-danger-zone-description">{props.description}</p>
      </div>
      {props.errorMessage ? (
        <p className="ui-danger-zone-error" role="alert">
          {props.errorMessage}
        </p>
      ) : null}
      <div className="ui-danger-zone-actions">
        <ActionButton
          tone="danger-soft"
          type="button"
          disabled={Boolean(props.disabled || props.isLoading)}
          onClick={props.onTrigger}
        >
          {props.isLoading ? (props.loadingLabel ?? '正在检查…') : props.actionLabel}
        </ActionButton>
      </div>
    </section>
  );
}
