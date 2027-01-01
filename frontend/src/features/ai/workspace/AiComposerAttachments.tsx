import { useId, useRef, useState } from 'react';
import type { AiComposerAttachment } from './useAiAttachmentState';
import { MediaWithPlaceholder } from '../../../components/MediaPlaceholder';
import { OverlayCloseButton, WorkspaceOverlayFrame } from '../../../components/ui-kit';

type Props = {
  attachments: AiComposerAttachment[];
  disabled?: boolean;
  onRemove: (clientAttachmentId: string) => void;
  onRetry?: (clientAttachmentId: string) => void;
};

function attachmentStatusLabel(attachment: AiComposerAttachment) {
  if (attachment.status === 'uploading') return '上传中';
  if (attachment.status === 'failed') return attachment.errorMessage || '上传失败';
  return '已添加';
}

export function AiComposerAttachments({ attachments, disabled = false, onRemove, onRetry }: Props) {
  const [previewItem, setPreviewItem] = useState<{ src: string; alt: string } | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const captionId = useId();

  if (attachments.length === 0) return null;

  const failedAttachments = attachments.filter((item) => item.status === 'failed');
  const firstFailed = failedAttachments[0] ?? null;
  const failedSummary = failedAttachments.length > 1
    ? `${failedAttachments.length} 张图片上传失败，请点击缩略图重试或移除`
    : firstFailed
      ? `「${firstFailed.fileName}」${firstFailed.errorMessage || '上传失败'}，请重试或移除`
      : '';

  return (
    <>
      <div className="ai-composer-attachments" aria-label="已添加的图片">
        <div className="ai-composer-attachments-row">
          {attachments.map((attachment) => {
            const statusText = attachmentStatusLabel(attachment);
            const isReady = attachment.status === 'ready';
            const isUploading = attachment.status === 'uploading';
            const isFailed = attachment.status === 'failed';
            return (
              <div
                key={attachment.clientAttachmentId}
                className={`ai-composer-attachment is-${attachment.status}`}
                title={isFailed ? statusText : attachment.fileName}
              >
                {isReady && attachment.previewUrl ? (
                  <button
                    type="button"
                    className="ai-composer-attachment-preview-trigger"
                    aria-label={`预览图片 ${attachment.fileName}`}
                    onClick={(event) => {
                      triggerRef.current = event.currentTarget;
                      setPreviewItem({ src: attachment.previewUrl, alt: attachment.fileName || '已添加图片' });
                    }}
                  >
                    <MediaWithPlaceholder
                      src={attachment.previewUrl}
                      alt=""
                      className="ai-composer-attachment-media"
                      showLabel={false}
                      ariaHidden
                    />
                  </button>
                ) : (
                  <MediaWithPlaceholder
                    src={attachment.previewUrl}
                    alt=""
                    className="ai-composer-attachment-media"
                    showLabel={false}
                    ariaHidden
                  />
                )}
                {isReady ? (
                  <span className="ai-composer-attachment-status is-sr-only">{statusText}</span>
                ) : isUploading ? (
                  <span className="ai-composer-attachment-status is-uploading">
                    <span className="ai-composer-attachment-spinner" aria-hidden="true" />
                    <span>{statusText}</span>
                  </span>
                ) : isFailed && onRetry ? (
                  <button
                    type="button"
                    className="ai-composer-attachment-retry"
                    aria-label={`重试上传 ${attachment.fileName}（${statusText}）`}
                    title={statusText}
                    disabled={disabled}
                    onClick={() => onRetry(attachment.clientAttachmentId)}
                  >
                    <span className="ai-composer-attachment-retry-glyph" aria-hidden="true">↻</span>
                    <span>重试</span>
                  </button>
                ) : (
                  <span className="ai-composer-attachment-status">{statusText}</span>
                )}
                <button
                  type="button"
                  className="ai-composer-attachment-remove"
                  aria-label={`移除 ${attachment.fileName}`}
                  title="移除图片"
                  disabled={disabled}
                  onClick={() => onRemove(attachment.clientAttachmentId)}
                >
                  <svg viewBox="0 0 24 24" width="11" height="11" fill="none" stroke="currentColor" strokeWidth="2.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <line x1="18" y1="6" x2="6" y2="18" />
                    <line x1="6" y1="6" x2="18" y2="18" />
                  </svg>
                </button>
              </div>
            );
          })}
        </div>

        {failedAttachments.length > 0 ? (
          <div className="ai-composer-attachment-error-bar" role="alert">
            <span className="ai-composer-attachment-error-text">{failedSummary}</span>
            {onRetry ? (
              <button
                type="button"
                className="ai-composer-attachment-error-retry"
                disabled={disabled}
                onClick={() => {
                  failedAttachments.forEach((item) => onRetry(item.clientAttachmentId));
                }}
              >
                {failedAttachments.length > 1 ? '全部重试' : '一键重试'}
              </button>
            ) : null}
          </div>
        ) : null}
      </div>

      {previewItem ? (
        <WorkspaceOverlayFrame
          portal
          onClose={() => setPreviewItem(null)}
          labelledBy={captionId}
          initialFocusRef={closeButtonRef}
          restoreFocusTo={triggerRef.current}
          rootClassName="ai-image-lightbox-root"
          backdropClassName="ai-image-lightbox-backdrop"
        >
          <div className="ai-image-lightbox-card" data-workspace-overlay-panel="true">
            <img
              className="ai-image-lightbox-img"
              src={previewItem.src}
              alt={previewItem.alt}
            />
            <div className="ai-image-lightbox-caption">
              <span id={captionId}>{previewItem.alt}</span>
              <OverlayCloseButton
                ref={closeButtonRef}
                surface="dark"
                edgeAlign="inline"
                className="ai-image-lightbox-close"
                aria-label="关闭大图预览"
                onClick={() => setPreviewItem(null)}
              />
            </div>
          </div>
        </WorkspaceOverlayFrame>
      ) : null}
    </>
  );
}
