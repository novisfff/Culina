import { useEffect, useRef, useState } from 'react';
import { mediaApi } from '../../api/mediaApi';
import type { MediaAsset } from '../../api/types/media';
import { resolveMediaUrl } from '../../lib/assets';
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
    return () => {
      onUploadingChangeRef.current?.(false);
    };
  }, []);

  async function handleFilesSelected(fileList: FileList | null) {
    if (!fileList || fileList.length === 0 || props.disabled) return;
    setError(null);

    const files = Array.from(fileList).slice(0, remainingSlots);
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
    try {
      const uploaded: RecipeStepImageDraftItem[] = [];
      for (const file of files) {
        const asset = await mediaApi.uploadMedia(file, 'upload', `${props.stepLabel}参考图`);
        uploaded.push({
          media_id: asset.id,
          caption: '',
          image: asset,
        });
      }
      const existingIds = new Set(props.images.map((item) => item.media_id));
      const merged = [
        ...props.images,
        ...uploaded.filter((item) => !existingIds.has(item.media_id)),
      ].slice(0, MAX_STEP_IMAGES);
      props.onChange(merged);
    } catch (uploadError) {
      setError(uploadError instanceof Error ? uploadError.message : '参考图上传失败，请重试');
    } finally {
      setUploadingCount((count) => Math.max(0, count - files.length));
      if (inputRef.current) {
        inputRef.current.value = '';
      }
    }
  }

  function updateCaption(index: number, caption: string) {
    props.onChange(
      props.images.map((item, idx) =>
        idx === index ? { ...item, caption: caption.slice(0, MAX_STEP_IMAGE_CAPTION_LENGTH) } : item,
      ),
    );
  }

  function removeImage(index: number) {
    setError(null);
    props.onChange(props.images.filter((_, idx) => idx !== index));
  }

  function moveImage(index: number, delta: -1 | 1) {
    const target = index + delta;
    if (target < 0 || target >= props.images.length) return;
    const next = [...props.images];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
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
          className="recipe-editor-step-image-file-input"
          aria-label={`${props.stepLabel}上传步骤参考图`}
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
                    <img src={thumbUrl} alt={item.caption || `${props.stepLabel}参考图 ${index + 1}`} />
                  ) : (
                    <span className="recipe-editor-step-image-fallback">已关联参考图</span>
                  )}
                  <div className="recipe-editor-step-image-actions">
                    {props.images.length > 1 ? (
                      <>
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
                      </>
                    ) : null}
                    <button
                      type="button"
                      className="recipe-editor-step-image-icon-btn is-danger"
                      disabled={props.disabled}
                      onClick={() => removeImage(index)}
                      aria-label={`移除第 ${index + 1} 张参考图`}
                      title="移除"
                    >
                      ×
                    </button>
                  </div>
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
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
