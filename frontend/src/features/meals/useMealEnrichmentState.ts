import { useEffect, useRef, useState } from 'react';
import { isApiError } from '../../api/request';
import type { MealLog, MediaAsset, UpdateMealLogPayload } from '../../api/types/meal';
import { useDirectImageUploader } from '../../hooks/useImageComposer';
import {
  buildMealEntryRatingDraft,
  buildMealTitle,
  buildUpdateMealLogPayload,
  hasMeaningfulMealLogInput,
  MAX_MEAL_PHOTOS,
  mergeMealEntryRatingDraft,
} from './MealLogEnrichmentModel';

export type MealEnrichmentStaleState = {
  message: string;
  current: MealLog | null;
};

function extractCurrentMeal(reason: unknown): MealLog | null {
  if (!isApiError(reason)) return null;
  const payload = reason.payload;
  if (!payload || typeof payload !== 'object') return null;
  const detail = (payload as { detail?: unknown }).detail;
  if (!detail || typeof detail !== 'object') return null;
  const current = (detail as { current?: unknown }).current;
  if (!current || typeof current !== 'object') return null;
  return current as MealLog;
}

export function useMealEnrichmentState(args: {
  meal: MealLog;
  isUpdating: boolean;
  updateMealLog: (mealLogId: string, payload: UpdateMealLogPayload) => Promise<unknown>;
  requireMeaningfulInput?: boolean;
  onInvalidSave?: () => void;
  onSaved?: () => void;
  onStale?: (state: MealEnrichmentStaleState) => void;
}) {
  const [notes, setNotes] = useState(args.meal.notes);
  const [entryRatings, setEntryRatings] = useState<Record<string, string>>(() => buildMealEntryRatingDraft(args.meal));
  const [participants, setParticipants] = useState(args.meal.participant_user_ids);
  const [photos, setPhotos] = useState<MediaAsset[]>(() => args.meal.photos.slice(0, MAX_MEAL_PHOTOS));
  const [activePhoto, setActivePhoto] = useState<MediaAsset | null>(null);
  const [baselineMeal, setBaselineMeal] = useState(args.meal);
  const [expectedRowVersion, setExpectedRowVersion] = useState(args.meal.row_version);
  const [staleMessage, setStaleMessage] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const savingRef = useRef(false);
  const mealIdRef = useRef(args.meal.id);
  const lastSyncedVersionRef = useRef(args.meal.row_version);
  const conflictVersionRef = useRef<number | null>(null);
  const dirtyFieldsRef = useRef<{
    notes: boolean;
    participants: boolean;
    photos: boolean;
    entryRatings: Set<string>;
  }>({
    notes: false,
    participants: false,
    photos: false,
    entryRatings: new Set(),
  });
  const photoUploader = useDirectImageUploader();

  useEffect(() => {
    if (mealIdRef.current === args.meal.id) {
      if (
        conflictVersionRef.current !== null
        && args.meal.row_version <= conflictVersionRef.current
      ) {
        return;
      }
      if (args.meal.row_version === lastSyncedVersionRef.current) {
        return;
      }
      lastSyncedVersionRef.current = args.meal.row_version;
      conflictVersionRef.current = null;
      setBaselineMeal(args.meal);
      if (!dirtyFieldsRef.current.notes) {
        setNotes(args.meal.notes);
      }
      if (!dirtyFieldsRef.current.participants) {
        setParticipants(args.meal.participant_user_ids);
      }
      if (!dirtyFieldsRef.current.photos) {
        const nextPhotos = args.meal.photos.slice(0, MAX_MEAL_PHOTOS);
        setPhotos(nextPhotos);
        setActivePhoto((current) =>
          current && nextPhotos.some((photo) => photo.id === current.id) ? current : null,
        );
      }
      setEntryRatings((current) =>
        Object.fromEntries(
          args.meal.food_entries.map((entry) => [
            entry.id,
            dirtyFieldsRef.current.entryRatings.has(entry.id)
            && Object.prototype.hasOwnProperty.call(current, entry.id)
              ? current[entry.id]
              : entry.rating == null
                ? ''
                : String(entry.rating),
          ]),
        ),
      );
      setExpectedRowVersion(args.meal.row_version);
      setStaleMessage(null);
      setSaveError(null);
      return;
    }
    mealIdRef.current = args.meal.id;
    lastSyncedVersionRef.current = args.meal.row_version;
    conflictVersionRef.current = null;
    dirtyFieldsRef.current = {
      notes: false,
      participants: false,
      photos: false,
      entryRatings: new Set(),
    };
    setBaselineMeal(args.meal);
    setNotes(args.meal.notes);
    setEntryRatings(buildMealEntryRatingDraft(args.meal));
    setParticipants(args.meal.participant_user_ids);
    setPhotos(args.meal.photos.slice(0, MAX_MEAL_PHOTOS));
    setActivePhoto(null);
    setExpectedRowVersion(args.meal.row_version);
    setStaleMessage(null);
    setSaveError(null);
    photoUploader.reset();
  }, [args.meal.id, args.meal.row_version]);

  function updateNotes(nextNotes: string) {
    dirtyFieldsRef.current.notes = true;
    setSaveError(null);
    setNotes(nextNotes);
  }

  function toggleParticipant(memberId: string, checked: boolean) {
    dirtyFieldsRef.current.participants = true;
    setSaveError(null);
    setParticipants((current) => (checked ? [...current, memberId] : current.filter((item) => item !== memberId)));
  }

  function updateEntryRating(entryId: string, value: string) {
    dirtyFieldsRef.current.entryRatings.add(entryId);
    setSaveError(null);
    setEntryRatings((current) => ({ ...current, [entryId]: value }));
  }

  async function save(includePhotos: boolean) {
    if (savingRef.current || args.isUpdating || photoUploader.state.isGenerating) {
      return;
    }
    const mediaIds = includePhotos ? photos.map((photo) => photo.id) : undefined;
    if (
      args.requireMeaningfulInput &&
      !hasMeaningfulMealLogInput({
        meal: baselineMeal,
        participants,
        notes,
        entryRatings,
        mediaIds,
      })
    ) {
      args.onInvalidSave?.();
      return;
    }

    const payload = buildUpdateMealLogPayload({
      meal: baselineMeal,
      participants,
      notes,
      entryRatings,
      expectedRowVersion,
      ...(mediaIds ? { mediaIds } : {}),
    });

    savingRef.current = true;
    setIsSaving(true);
    setSaveError(null);
    try {
      await args.updateMealLog(args.meal.id, payload);
      dirtyFieldsRef.current = {
        notes: false,
        participants: false,
        photos: false,
        entryRatings: new Set(),
      };
      conflictVersionRef.current = null;
      setStaleMessage(null);
      setSaveError(null);
      args.onSaved?.();
    } catch (reason) {
      if (isApiError(reason) && reason.status === 409) {
        const current = extractCurrentMeal(reason);
        // Keep the user's draft (notes/ratings/participants/photos). Advance the
        // server baseline & expected_row_version so a reviewed resubmit diffs
        // ratings against the latest server state and never drops local ratings.
        if (current) {
          conflictVersionRef.current = current.row_version;
          lastSyncedVersionRef.current = current.row_version;
          setBaselineMeal(current);
          setEntryRatings((draft) => mergeMealEntryRatingDraft({ meal: current, current: draft }));
          setExpectedRowVersion(current.row_version);
        }
        const message = '这餐已被其他人更新，请查看最新内容后再保存';
        setStaleMessage(message);
        args.onStale?.({ message, current });
        return;
      }
      setSaveError(reason instanceof Error && reason.message.trim() ? reason.message : '保存失败，请稍后重试');
    } finally {
      savingRef.current = false;
      setIsSaving(false);
    }
  }

  async function uploadPhotos(files: FileList | null) {
    if (!files || files.length === 0) return;
    setSaveError(null);
    const remainingCount = MAX_MEAL_PHOTOS - photos.length;
    if (remainingCount <= 0) {
      photoUploader.setError('最多只能添加 6 张照片');
      return;
    }

    const selectedFiles = Array.from(files).slice(0, remainingCount);
    const uploadedAssets = await photoUploader.uploadFiles(selectedFiles, buildMealTitle(args.meal));
    if (uploadedAssets.length === 0) return;

    dirtyFieldsRef.current.photos = true;
    setPhotos((current) => [...current, ...uploadedAssets].slice(0, MAX_MEAL_PHOTOS));
    if (files.length > remainingCount) {
      photoUploader.setError('已添加前 6 张照片，其余照片未上传');
    }
  }

  function removePhoto(photoId: string) {
    dirtyFieldsRef.current.photos = true;
    setSaveError(null);
    setPhotos((current) => current.filter((photo) => photo.id !== photoId));
  }

  return {
    notes,
    setNotes: updateNotes,
    entryRatings,
    participants,
    photos,
    activePhoto,
    setActivePhoto,
    expectedRowVersion,
    staleMessage,
    saveError,
    isSaving,
    isUploadingPhotos: photoUploader.state.isGenerating,
    photoState: photoUploader.state,
    isBusy: args.isUpdating || isSaving || photoUploader.state.isGenerating,
    hasPhotoCapacity: photos.length < MAX_MEAL_PHOTOS,
    toggleParticipant,
    updateEntryRating,
    save,
    uploadPhotos,
    removePhoto,
  };
}
