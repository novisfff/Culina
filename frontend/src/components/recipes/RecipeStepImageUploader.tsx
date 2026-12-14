import { useEffect, useRef, useState } from 'react';
import { mediaApi } from '../../api/mediaApi';
import type { MediaAsset } from '../../api/types/media';
import { resolveMediaUrl } from '../../lib/assets';
import { MediaWithPlaceholder } from '../MediaPlaceholder';
import { MAX_STEP_IMAGE_CAPTION_LENGTH, MAX_STEP_IMAGES } from './RecipeWorkspaceOptions';

export type RecipeStepImageDraftItem = {
  media_id: string;
  caption: string;
  image: MediaAsset | null;
};

const MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
const ALLOWED_IMAGE_TYPES = new Set(['image/jpeg', 'image/jpg', 'image/png', 'image/webp', 'image/gif']);

export function RecipeStepImageUploader(props: {
  stepLabel: string;
  images: readonly RecipeStepImageDraftItem[];
  onChange: (next: RecipeStepImageDraftItem[]) => void;
  onUploadingChange?: (isUploading: boolean) => void;
  disabled?: boolean;
}) {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const mountedRef = useRef(true);
  const uploadingRef = useRef(false);
  const latestImagesRef = useRef<readonly RecipeStepImageDraftItem[]>(props.images);
  latestImagesRef.current = props.images;
  const onChangeRef = useRef(props.onChange);
  onChangeRef.current = props.onChange;
  const onUploadingChangeRef = useRef(props.onUploadingChange);
  onUploadingChangeRef.current = props.onUploadingChange;
  const [uploadingCount, setUploadingCount] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const remainingSlots = Math.max(0, MAX_STEP_IMAGES - props.images.length);
  const isUploading = uploadingCount > 0;

  useEffect(() => {
    onUploadingChangeRef.current?.(isUploading);
  }, [isUploading]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      onUploadingChangeRef.current?.(false);
    };
  }, []);

  async function handleFilesSelected(fileList: FileList | null) {
    if (!fileList || fileList.length === 0 || props.disabled || uploadingRef.current) return;
    setError(null);
    uploadingRef.current = true;

    try {
      const availableSlots = Math.max(0, MAX_STEP_IMAGES - latestImagesRef.current.length);
      const files = Array.from(fileList).slice(0, availableSlots);
      if (files.length === 0) {
        setError(`每步最多上传 ${MAX_STEP_IMAGES} 张参考图`);
        return;
      }

      for (const file of files) {
        if (file.type && !ALLOWED_IMAGE_TYPES.has(file.type.toLowerCase())) {
          setError('仅支持 JPG、PNG、WebP 或 GIF 图片格式');
          return;
        }
        if (file.size > MAX_UPLOAD_BYTES) {
          setError('单张参考图不能超过 10MB，请压缩后重试');
          return;
        }
      }

      setUploadingCount((count) => count + files.length);
      let failedCount = 0;
      let lastErrorMessage = '参考图上传失败，请重试';

      for (const file of files) {
        if (!mountedRef.current) break;
        try {
          const asset = await mediaApi.uploadMedia(file, 'upload', `${props.stepLabel}参考图`);
          if (!mountedRef.current) break;
          const currentImages = latestImagesRef.current;
          if (currentImages.length >= MAX_STEP_IMAGES) continue;
          if (currentImages.some((item) => item.media_id === asset.id)) continue;
          const nextImages: RecipeStepImageDraftItem[] = [
            ...currentImages,
            {
              media_id: asset.id,
              caption: '',
              image: asset,
            },
          ].slice(0, MAX_STEP_IMAGES);
          latestImagesRef.current = nextImages;
          onChangeRef.current(nextImages);
        } catch (uploadError) {
          if (!mountedRef.current) break;
          failedCount += 1;
          if (uploadError instanceof Error && uploadError.message) {
            lastErrorMessage = uploadError.message;
          }
        } finally {
          if (mountedRef.current) {
            setUploadingCount((count) => Math.max(0, count - 1));
          }
        }
      }
      if (mountedRef.current && failedCount > 0) {
        const succeededCount = files.length - failedCount;
        setError(
          succeededCount > 0
            ? `已保留成功上传的 ${succeededCount} 张图片，另有 ${failedCount} 张上传失败：${lastErrorMessage}`
            : lastErrorMessage,
        );
      }
    } finally {
      uploadingRef.current = false;
      if (mountedRef.current && inputRef.current) {
        inputRef.current.value = '';
      }
    }
  }

  function updateCaption(index: number, caption: string) {
    const next = latestImagesRef.current.map((item, idx) =>
      idx === index ? { ...item, caption: caption.slice(0, MAX_STEP_IMAGE_CAPTION_LENGTH) } : item,
    );
    latestImagesRef.current = next;
    props.onChange(next);
  }

  function removeImage(index: number) {
    setError(null);
    const next = latestImagesRef.current.filter((_, idx) => idx !== index);
    latestImagesRef.current = next;
    props.onChange(next);
  }

  function moveImage(index: number, delta: -1 | 1) {
    const current = latestImagesRef.current;
    const target = index + delta;
    if (target < 0 || target >= current.length) return;
    const next = [...current];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    latestImagesRef.current = next;
    props.onChange(next);
  }

  return (
    <div className="recipe-editor-step-images">
      <div className="recipe-editor-step-images-head">
        <div className="recipe-editor-step-images-title">
          <strong>步骤参考图（可选）</strong>
          <small>
            {props.images.length}/{MAX_STEP_IMAGES} 张 · 拍下火候、浓稠度或切配状态，做菜时点开对照
          </small>
        </div>
        {remainingSlots > 0 ? (
          <button
            type="button"
            className="recipe-editor-step-image-add-btn"
            disabled={props.disabled || isUploading}
            aria-busy={isUploading}
            onClick={() => inputRef.current?.click()}
          >
            {isUploading ? '上传中…' : '+ 添加参考图'}
          </button>
        ) : null}
        <input
          ref={inputRef}
          type="file"
          accept="image/jpeg,image/png,image/webp,image/gif"
          multiple={remainingSlots > 1}
          disabled={props.disabled || isUploading || remainingSlots === 0}
          tabIndex={-1}
          aria-hidden="true"
          className="recipe-editor-step-image-file-input"
          onChange={(event) => void handleFilesSelected(event.target.files)}
        />
      </div>

      {error ? (
        <p className="recipe-editor-step-images-error" role="alert">
          {error}
        </p>
      ) : null}

      {props.images.length > 0 ? (
        <div className="recipe-editor-step-images-grid">
          {props.images.map((item, index) => {
            const thumbUrl = item.image
              ? resolveMediaUrl(item.image, 'thumb') ?? resolveMediaUrl(item.image, 'card') ?? resolveMediaUrl(item.image, 'original')
              : undefined;
            return (
              <div key={`${item.media_id}-${index}`} className="recipe-editor-step-image-card">
                <div className="recipe-editor-step-image-thumb">
                  {thumbUrl ? (
                    <MediaWithPlaceholder
                      src={thumbUrl}
                      alt={item.caption || `${props.stepLabel}参考图 ${index + 1}`}
                      loading="lazy"
                      decoding="async"
                      showLabel={false}
                    />
                  ) : (
                    <span className="recipe-editor-step-image-fallback">已关联参考图</span>
                  )}
                </div>
                <input
                  type="text"
                  className="text-input recipe-editor-step-image-caption"
                  value={item.caption}
                  maxLength={MAX_STEP_IMAGE_CAPTION_LENGTH}
                  disabled={props.disabled}
                  placeholder="可选短图注（如：肉片起胶发黏状态）"
                  aria-label={`第 ${index + 1} 张步骤参考图图注`}
                  onChange={(event) => updateCaption(index, event.target.value)}
                />
                <div className="recipe-editor-step-image-actions">
                  {props.images.length > 1 ? (
                    <div className="recipe-editor-step-image-order-group">
                      <button
                        type="button"
                        className="recipe-editor-step-image-icon-btn"
                        disabled={props.disabled || index === 0}
                        onClick={() => moveImage(index, -1)}
                        aria-label={`将第 ${index + 1} 张参考图前移`}
                        title="前移"
                      >
                        ←
                      </button>
                      <button
                        type="button"
                        className="recipe-editor-step-image-icon-btn"
                        disabled={props.disabled || index === props.images.length - 1}
                        onClick={() => moveImage(index, 1)}
                        aria-label={`将第 ${index + 1} 张参考图后移`}
                        title="后移"
                      >
                        →
                      </button>
                    </div>
                  ) : null}
                  <button
                    type="button"
                    className="recipe-editor-step-image-icon-btn is-danger"
                    disabled={props.disabled}
                    onClick={() => removeImage(index)}
                    aria-label={`移除第 ${index + 1} 张参考图`}
                    title="移除"
                  >
                    移除
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
