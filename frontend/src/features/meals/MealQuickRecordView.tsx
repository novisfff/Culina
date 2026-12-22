import { createPortal } from 'react-dom';
import type { MealLogCandidate, MealType, MediaAsset, RecordMealTarget } from '../../api/types/meal';
import {
  ActionButton,
  FormActions,
  WorkspaceModal,
  WorkspaceOverlayFrame,
} from '../../components/ui-kit';
import { MediaWithPlaceholder } from '../../components/MediaPlaceholder';
import { buildMediaSizes, buildMediaSrcSet, resolveMediaUrl } from '../../lib/assets';
import { MealCandidateSelector } from './MealCandidateSelector';
import { MealDateStrip, MealTypeSegment } from './MealSlotPickers';
import type { MealComposerFood } from './MealComposerModel';

export type MealQuickRecordPrefilledFood = {
  food_id: string;
  name: string;
  cover?: MediaAsset | null;
  servings?: number;
};

export type MealQuickRecordViewProps = {
  open: boolean;
  prefilledFood: MealQuickRecordPrefilledFood;
  date: string;
  mealType: MealType;
  dateOptions: string[];
  candidates: MealLogCandidate[];
  selectedCandidateId: string | null;
  candidateMode: 'none' | 'single' | 'multi';
  target: RecordMealTarget;
  busy?: boolean;
  submitDisabled?: boolean;
  error?: string | null;
  statusMessage?: string | null;
  /** When true, date/mealType controls are fixed (plan-sourced complete). */
  slotLocked?: boolean;
  overlayRootClassName?: string;
  secondaryStockActions?: {
    onDirectDeduct?: () => void;
    onDisposeStock?: () => void;
  };
  onClose: () => void;
  onDateChange: (date: string) => void;
  onMealTypeChange: (mealType: MealType) => void;
  onTargetChange: (target: RecordMealTarget, selectedCandidateId?: string | null) => void;
  onSubmit: () => void;
};

export function MealQuickRecordView(props: MealQuickRecordViewProps) {
  if (!props.open) {
    return null;
  }

  const busy = Boolean(props.busy);
  const submitDisabled = Boolean(props.submitDisabled);
  const slotLocked = Boolean(props.slotLocked);
  const formId = 'meal-quick-record-form';
  const draftFoods: MealComposerFood[] = [
    {
      kind: 'existing',
      food_id: props.prefilledFood.food_id,
      name: props.prefilledFood.name,
      servings: props.prefilledFood.servings ?? 1,
      cover: props.prefilledFood.cover ?? null,
    },
  ];
  const cover = props.prefilledFood.cover ?? null;

  function closeIfAllowed() {
    if (!busy) {
      props.onClose();
    }
  }

  return createPortal(
    <WorkspaceOverlayFrame
      rootClassName={props.overlayRootClassName ?? 'meal-quick-record-overlay-root'}
      onClose={closeIfAllowed}
      closeOnBackdrop={!busy}
      busy={busy}
    >
      <WorkspaceModal
        title="记录这顿"
        description="确认日期和餐次，点一下即可记录"
        eyebrow="快速记录"
        className="meal-quick-record-modal"
        onClose={closeIfAllowed}
        busy={busy}
        footerActions={
          <FormActions
            className="meal-quick-record-actions"
            primaryLabel="记下这餐"
            primaryType="submit"
            primaryForm={formId}
            primaryDisabled={submitDisabled}
            isSubmitting={busy}
            submittingLabel="正在记录…"
            secondaryLabel="取消"
            onSecondary={closeIfAllowed}
          />
        }
      >
        <form
          id={formId}
          className="meal-quick-record-form"
          onSubmit={(event) => {
            event.preventDefault();
            if (!busy && !submitDisabled) {
              props.onSubmit();
            }
          }}
        >
          <div className="meal-quick-record-hero">
            <span className="meal-quick-record-cover">
              <MediaWithPlaceholder
                src={resolveMediaUrl(cover, 'card')}
                srcSet={buildMediaSrcSet(cover)}
                sizes={buildMediaSizes('thumb')}
                alt={cover?.alt?.trim() || props.prefilledFood.name}
                showLabel={false}
              />
            </span>
            <span className="meal-quick-record-copy">
              <strong>{props.prefilledFood.name}</strong>
              <small>确认后记到这一餐</small>
            </span>
          </div>

          <div className="meal-quick-record-field">
            <span>日期</span>
            <MealDateStrip
              open={props.open}
              date={props.date}
              dateOptions={props.dateOptions}
              disabled={busy}
              locked={slotLocked}
              className="meal-quick-record-date-strip"
              optionClassName="meal-quick-record-date-option"
              onChange={props.onDateChange}
            />
          </div>

          <div className="meal-quick-record-field">
            <span>餐次</span>
            <MealTypeSegment
              mealType={props.mealType}
              disabled={busy}
              locked={slotLocked}
              className="meal-quick-record-segments"
              segmentClassName="meal-quick-record-segment"
              onChange={props.onMealTypeChange}
            />
          </div>

          <MealCandidateSelector
            mode={props.candidateMode}
            mealType={props.mealType}
            candidates={props.candidates}
            selectedCandidateId={props.selectedCandidateId}
            target={props.target}
            draftFoods={draftFoods}
            disabled={busy || submitDisabled}
            className="meal-quick-record-candidates"
            onTargetChange={props.onTargetChange}
          />

          {props.secondaryStockActions &&
          (props.secondaryStockActions.onDirectDeduct ||
            props.secondaryStockActions.onDisposeStock) ? (
            <div className="meal-quick-record-stock-fallback">
              <div className="meal-quick-record-stock-fallback-copy">
                <strong>不记这顿餐食？</strong>
                <span>可直接扣减成品库存，或登记变质、开封过期等损耗。</span>
              </div>
              <div className="meal-quick-record-stock-fallback-actions">
                {props.secondaryStockActions.onDirectDeduct ? (
                  <ActionButton
                    tone="secondary"
                    type="button"
                    disabled={busy}
                    onClick={props.secondaryStockActions.onDirectDeduct}
                  >
                    仅扣减库存
                  </ActionButton>
                ) : null}
                {props.secondaryStockActions.onDisposeStock ? (
                  <ActionButton
                    tone="danger-soft"
                    type="button"
                    disabled={busy}
                    onClick={props.secondaryStockActions.onDisposeStock}
                  >
                    丢弃损耗
                  </ActionButton>
                ) : null}
              </div>
            </div>
          ) : null}

          {props.statusMessage && !props.error ? (
            <p className="meal-quick-record-status" role="status">
              {props.statusMessage}
            </p>
          ) : null}

          {props.error ? (
            <p className="meal-quick-record-error" role="alert">
              {props.error}
            </p>
          ) : null}
        </form>
      </WorkspaceModal>
    </WorkspaceOverlayFrame>,
    document.body,
  );
}
