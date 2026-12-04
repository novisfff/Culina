import { useCallback, useEffect, useRef, useState } from 'react';
import type {
  Food,
  MealLogCandidate,
  MealType,
  Recipe,
  RecordMealPayload,
  RecordMealResponse,
  RecordMealTarget,
} from '../../api/types';
import { getFoodCoverAsset } from '../../lib/ui';
import {
  buildRecordMealPayload,
  canSubmitWithCandidateResolution,
  deriveCandidatePresentation,
  type MealCandidateResolution,
} from './MealComposerModel';
import { extractMealRecordErrorCode, messageFromMealRecordReason } from './mealRecordErrors';
import type { MealQuickRecordViewProps } from './MealQuickRecordView';

export function createCompactMealRecordClientRequestId(prefix = 'meal-record'): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

export type CompactMealRecordState<TMeta = undefined> = {
  food: Food;
  date: string;
  mealType: MealType;
  target: RecordMealTarget;
  selectedCandidateId: string | null;
  candidateMode: 'none' | 'single' | 'multi';
  candidates: MealLogCandidate[];
  candidateResolution: MealCandidateResolution;
  targetTouchedByUser: boolean;
  clientRequestId: string;
  busy: boolean;
  error: string | null;
  meta: TMeta;
};

export type OpenCompactMealRecordInput<TMeta = undefined> = {
  food: Food;
  date: string;
  mealType: MealType;
  meta?: TMeta;
  clientRequestIdPrefix?: string;
  initialResolution?: MealCandidateResolution;
};

export function createInitialCompactMealRecordState<TMeta = undefined>(
  input: OpenCompactMealRecordInput<TMeta>,
): CompactMealRecordState<TMeta> {
  return {
    food: input.food,
    date: input.date,
    mealType: input.mealType,
    target: { kind: 'new' },
    selectedCandidateId: null,
    candidateMode: 'none',
    candidates: [],
    candidateResolution: input.initialResolution ?? { status: 'loading' },
    targetTouchedByUser: false,
    clientRequestId: createCompactMealRecordClientRequestId(input.clientRequestIdPrefix),
    busy: false,
    error: null,
    meta: input.meta as TMeta,
  };
}

export type ExternalMealCandidatesSource = {
  enabled: boolean;
  candidates: MealLogCandidate[];
  resolution: MealCandidateResolution;
  refetch: () => Promise<MealLogCandidate[]>;
};

export type UseCompactMealRecordControllerArgs<TMeta = undefined> = {
  recipes: Recipe[];
  recordMeal?: (payload: RecordMealPayload) => Promise<RecordMealResponse>;
  loadMealCandidates?: (date: string, mealType: MealType) => Promise<MealLogCandidate[]>;
  externalCandidates?: ExternalMealCandidatesSource;
  initialRecord?: CompactMealRecordState<TMeta> | null;
  slotLocked?: boolean;
  clearOnSuccess?: boolean;
  clientRequestIdPrefix?: string;
  onRecordSuccess?: (response: RecordMealResponse) => void;
  onSuccess?: (response: RecordMealResponse, submitted: CompactMealRecordState<TMeta>) => void;
};

export function useCompactMealRecordController<TMeta = undefined>(
  args: UseCompactMealRecordControllerArgs<TMeta>,
) {
  const {
    recipes,
    recordMeal,
    loadMealCandidates,
    externalCandidates,
    initialRecord = null,
    slotLocked = false,
    clearOnSuccess = true,
    clientRequestIdPrefix = 'meal-record',
    onRecordSuccess,
    onSuccess,
  } = args;

  const [record, setRecord] = useState<CompactMealRecordState<TMeta> | null>(initialRecord);
  const [slotEpoch, setSlotEpoch] = useState(0);
  const recordRef = useRef<CompactMealRecordState<TMeta> | null>(record);
  recordRef.current = record;
  const externalCandidatesRef = useRef<ExternalMealCandidatesSource | undefined>(externalCandidates);
  externalCandidatesRef.current = externalCandidates;
  const sessionGenerationRef = useRef(0);
  const submittingRef = useRef(false);

  const resolveInitialCandidateResolution = useCallback((): MealCandidateResolution => {
    const ext = externalCandidatesRef.current;
    if (ext) return ext.resolution;
    return loadMealCandidates ? { status: 'loading' } : { status: 'ready' };
  }, [loadMealCandidates]);

  const open = useCallback(
    (input: Omit<OpenCompactMealRecordInput<TMeta>, 'clientRequestIdPrefix' | 'initialResolution'>) => {
      sessionGenerationRef.current += 1;
      submittingRef.current = false;
      setSlotEpoch((epoch) => epoch + 1);
      setRecord(
        createInitialCompactMealRecordState<TMeta>({
          ...input,
          clientRequestIdPrefix,
          initialResolution: resolveInitialCandidateResolution(),
        }),
      );
    },
    [clientRequestIdPrefix, resolveInitialCandidateResolution],
  );

  const close = useCallback(() => {
    const current = recordRef.current;
    if (!current || current.busy || submittingRef.current) return;
    sessionGenerationRef.current += 1;
    setRecord(null);
  }, []);

  const syncSlot = useCallback(
    (date: string, mealType: MealType) => {
      if (!recordRef.current) return;
      sessionGenerationRef.current += 1;
      submittingRef.current = false;
      setSlotEpoch((epoch) => epoch + 1);
      setRecord((current) => {
        if (!current) return current;
        return {
          ...current,
          date,
          mealType,
          target: { kind: 'new' },
          selectedCandidateId: null,
          candidateMode: 'none',
          candidates: [],
          candidateResolution: resolveInitialCandidateResolution(),
          targetTouchedByUser: false,
          busy: false,
          error: null,
        };
      });
    },
    [resolveInitialCandidateResolution],
  );

  const changeDate = useCallback(
    (date: string) => {
      const current = recordRef.current;
      if (slotLocked || !current || current.busy || submittingRef.current || current.date === date) {
        return;
      }
      sessionGenerationRef.current += 1;
      setSlotEpoch((epoch) => epoch + 1);
      setRecord((prev) =>
        prev
          ? {
              ...prev,
              date,
              target: { kind: 'new' },
              selectedCandidateId: null,
              candidateMode: 'none',
              candidates: [],
              candidateResolution: resolveInitialCandidateResolution(),
              targetTouchedByUser: false,
              error: null,
            }
          : prev,
      );
    },
    [resolveInitialCandidateResolution, slotLocked],
  );

  const changeMealType = useCallback(
    (mealType: MealType) => {
      const current = recordRef.current;
      if (
        slotLocked ||
        !current ||
        current.busy ||
        submittingRef.current ||
        current.mealType === mealType
      ) {
        return;
      }
      sessionGenerationRef.current += 1;
      setSlotEpoch((epoch) => epoch + 1);
      setRecord((prev) =>
        prev
          ? {
              ...prev,
              mealType,
              target: { kind: 'new' },
              selectedCandidateId: null,
              candidateMode: 'none',
              candidates: [],
              candidateResolution: resolveInitialCandidateResolution(),
              targetTouchedByUser: false,
              error: null,
            }
          : prev,
      );
    },
    [resolveInitialCandidateResolution, slotLocked],
  );

  const changeTarget = useCallback(
    (target: RecordMealTarget, selectedCandidateId?: string | null) => {
      const current = recordRef.current;
      if (!current || current.busy || submittingRef.current) return;
      setRecord((prev) =>
        prev
          ? {
              ...prev,
              target,
              selectedCandidateId:
                selectedCandidateId ?? (target.kind === 'existing' ? target.meal_log_id : null),
              targetTouchedByUser: true,
              error: null,
            }
          : prev,
      );
    },
    [],
  );

  const setError = useCallback((error: string | null) => {
    setRecord((current) => (current ? { ...current, error } : current));
  }, []);

  const setBusy = useCallback((busy: boolean) => {
    submittingRef.current = busy;
    setRecord((current) => (current ? { ...current, busy } : current));
  }, []);

  // Mode 1: imperative candidate loader (Home / Food / Ingredient).
  const hasExternalCandidates = Boolean(externalCandidates);
  useEffect(() => {
    if (hasExternalCandidates) return;
    const active = recordRef.current;
    if (!active) return;
    let cancelled = false;
    const { food, date, mealType } = active;
    const requestGeneration = sessionGenerationRef.current;

    if (!loadMealCandidates) {
      setRecord((current) =>
        current && current.food.id === food.id && current.date === date && current.mealType === mealType
          ? {
              ...current,
              candidates: [],
              candidateMode: 'none',
              candidateResolution: { status: 'ready' },
            }
          : current,
      );
      return;
    }

    setRecord((current) =>
      current && current.food.id === food.id && current.date === date && current.mealType === mealType
        ? { ...current, candidateResolution: { status: 'loading' }, error: null }
        : current,
    );

    void (async () => {
      try {
        const candidates = await loadMealCandidates(date, mealType);
        if (cancelled || sessionGenerationRef.current !== requestGeneration) return;
        const presentation = deriveCandidatePresentation(candidates, mealType);
        setRecord((current) => {
          if (
            !current ||
            current.food.id !== food.id ||
            current.date !== date ||
            current.mealType !== mealType
          ) {
            return current;
          }
          return {
            ...current,
            candidates,
            candidateMode: presentation.mode,
            candidateResolution: { status: 'ready' },
            ...(current.targetTouchedByUser
              ? {}
              : {
                  target: presentation.target,
                  selectedCandidateId: presentation.selectedCandidateId,
                }),
          };
        });
      } catch (reason) {
        if (cancelled || sessionGenerationRef.current !== requestGeneration) return;
        const message =
          reason instanceof Error && reason.message.trim()
            ? reason.message
            : '暂时无法加载可选餐食，请重试';
        setRecord((current) =>
          current && current.food.id === food.id && current.date === date && current.mealType === mealType
            ? {
                ...current,
                candidateResolution: { status: 'error', message },
                error: message,
              }
            : current,
        );
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [
    hasExternalCandidates,
    record?.food.id,
    record?.date,
    record?.mealType,
    slotEpoch,
    loadMealCandidates,
  ]);

  // Mode 2: external React Query candidate source (EatPrefixedMealCreateBody).
  const externalCandidateIdsKey = externalCandidates
    ? externalCandidates.candidates
        .map((candidate) => `${candidate.meal_log_id}:${candidate.row_version}`)
        .join(',')
    : '';
  const externalResolutionStatus = externalCandidates?.resolution.status;
  const externalResolutionMessage =
    externalCandidates?.resolution.status === 'error'
      ? externalCandidates.resolution.message
      : undefined;
  const externalEnabled = Boolean(externalCandidates?.enabled);

  useEffect(() => {
    if (!externalCandidates) return;
    if (!externalEnabled) {
      setRecord((current) =>
        current
          ? {
              ...current,
              candidates: [],
              candidateMode: 'none',
              candidateResolution: { status: 'ready' },
            }
          : current,
      );
      return;
    }

    if (externalResolutionStatus !== 'ready') {
      setRecord((current) =>
        current
          ? {
              ...current,
              candidateResolution: externalCandidates.resolution,
            }
          : current,
      );
      return;
    }

    setRecord((current) => {
      if (!current) return current;
      const presentation = deriveCandidatePresentation(externalCandidates.candidates, current.mealType);
      return {
        ...current,
        candidates: externalCandidates.candidates,
        candidateMode: presentation.mode,
        candidateResolution: { status: 'ready' },
        ...(current.targetTouchedByUser
          ? {}
          : {
              target: presentation.target,
              selectedCandidateId: presentation.selectedCandidateId,
            }),
      };
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    hasExternalCandidates,
    externalEnabled,
    externalCandidateIdsKey,
    externalResolutionStatus,
    externalResolutionMessage,
    record?.food.id,
    record?.date,
    record?.mealType,
    record?.targetTouchedByUser,
    slotEpoch,
  ]);

  const submit = useCallback(async () => {
    const current = recordRef.current;
    if (!current || current.busy || submittingRef.current) return;

    if (!recordMeal) {
      setRecord((state) => (state ? { ...state, error: '记录功能暂不可用，请稍后再试。' } : state));
      return;
    }

    const ext = externalCandidatesRef.current;
    const effectiveResolution = ext
      ? ext.enabled
        ? ext.resolution
        : ({ status: 'ready' } as const)
      : current.candidateResolution;

    if (!canSubmitWithCandidateResolution(effectiveResolution)) {
      setRecord((state) =>
        state
          ? {
              ...state,
              error:
                effectiveResolution.status === 'error'
                  ? effectiveResolution.message || '暂时无法加载可选餐食，请重试'
                  : '正在查找可加入的餐食…',
            }
          : state,
      );
      return;
    }

    let payload: RecordMealPayload;
    try {
      payload = buildRecordMealPayload({
        clientRequestId: current.clientRequestId,
        date: current.date,
        mealType: current.mealType,
        target: current.target,
        foods: [
          {
            kind: 'existing',
            food_id: current.food.id,
            name: current.food.name,
            servings: 1,
            cover: getFoodCoverAsset(current.food, recipes) ?? null,
          },
        ],
      });
    } catch (reason) {
      setRecord((state) =>
        state
          ? {
              ...state,
              error:
                reason instanceof Error && reason.message.trim()
                  ? reason.message
                  : '餐食记录失败，请重试',
            }
          : state,
      );
      return;
    }

    const submitGeneration = sessionGenerationRef.current;
    submittingRef.current = true;
    setRecord((state) => (state ? { ...state, busy: true, error: null } : state));

    try {
      const response = await recordMeal(payload);
      if (sessionGenerationRef.current !== submitGeneration) return;
      submittingRef.current = false;
      if (clearOnSuccess) {
        sessionGenerationRef.current += 1;
        setRecord(null);
      } else {
        setRecord((state) => (state ? { ...state, busy: false } : state));
      }
      onRecordSuccess?.(response);
      onSuccess?.(response, current);
    } catch (reason) {
      if (sessionGenerationRef.current !== submitGeneration) return;
      const code = extractMealRecordErrorCode(reason);
      const latestExt = externalCandidatesRef.current;
      const refresher = latestExt
        ? latestExt.refetch
        : loadMealCandidates
          ? () => loadMealCandidates(current.date, current.mealType)
          : null;

      if (code === 'meal_log_stale' && refresher) {
        try {
          const refreshed = await refresher();
          if (sessionGenerationRef.current !== submitGeneration) return;
          submittingRef.current = false;
          const presentation = deriveCandidatePresentation(refreshed, current.mealType);
          setRecord((state) =>
            state
              ? {
                  ...state,
                  busy: false,
                  candidates: refreshed,
                  candidateMode: presentation.mode,
                  candidateResolution: { status: 'ready' },
                  target: presentation.target,
                  selectedCandidateId: presentation.selectedCandidateId,
                  targetTouchedByUser: false,
                  error: '这顿饭刚被家人更新，请重新确认',
                }
              : state,
          );
          return;
        } catch {
          if (sessionGenerationRef.current !== submitGeneration) return;
          // Fall through to normal error message.
        }
      }

      submittingRef.current = false;
      if (code === 'idempotency_key_reused' || code === 'record_operation_reverted') {
        setRecord((state) =>
          state
            ? {
                ...state,
                busy: false,
                clientRequestId: createCompactMealRecordClientRequestId(clientRequestIdPrefix),
                error:
                  code === 'record_operation_reverted'
                    ? '上次记录已撤销，请再试一次'
                    : '记录内容已变化，请再试一次',
              }
            : state,
        );
        return;
      }

      setRecord((state) =>
        state
          ? {
              ...state,
              busy: false,
              error: messageFromMealRecordReason(reason, '餐食记录失败，请重试'),
            }
          : state,
      );
    }
  }, [
    clearOnSuccess,
    clientRequestIdPrefix,
    loadMealCandidates,
    onRecordSuccess,
    onSuccess,
    recipes,
    recordMeal,
  ]);

  return {
    record,
    open,
    close,
    syncSlot,
    changeDate,
    changeMealType,
    changeTarget,
    setBusy,
    setError,
    submit,
  };
}

export function buildMealQuickRecordViewProps<TMeta = undefined>(args: {
  record: CompactMealRecordState<TMeta>;
  recipes: Recipe[];
  dateOptions: string[];
  overlayRootClassName: string;
  isSubmitting?: boolean;
  slotLocked?: boolean;
  onClose: () => void;
  onDateChange: (date: string) => void;
  onMealTypeChange: (mealType: MealType) => void;
  onTargetChange: (target: RecordMealTarget, selectedCandidateId?: string | null) => void;
  onSubmit: () => void;
}): MealQuickRecordViewProps {
  const { record } = args;
  const candidatesPending = !canSubmitWithCandidateResolution(record.candidateResolution);
  return {
    open: true,
    prefilledFood: {
      food_id: record.food.id,
      name: record.food.name,
      cover: getFoodCoverAsset(record.food, args.recipes) ?? null,
      servings: 1,
    },
    date: record.date,
    mealType: record.mealType,
    dateOptions: args.dateOptions,
    candidates: record.candidates,
    selectedCandidateId: record.selectedCandidateId,
    candidateMode: record.candidateMode,
    target: record.target,
    busy: record.busy || Boolean(args.isSubmitting),
    submitDisabled: candidatesPending,
    error:
      record.error ??
      (record.candidateResolution.status === 'error' ? record.candidateResolution.message : null),
    statusMessage:
      !record.error && record.candidateResolution.status === 'loading'
        ? '正在查找可加入的餐食…'
        : null,
    slotLocked: args.slotLocked,
    overlayRootClassName: args.overlayRootClassName,
    onClose: args.onClose,
    onDateChange: args.onDateChange,
    onMealTypeChange: args.onMealTypeChange,
    onTargetChange: args.onTargetChange,
    onSubmit: args.onSubmit,
  };
}
