import { useId, useRef, useState } from 'react';
import type { AiMessageImagePartData } from '../../../api/types';
import { MediaWithPlaceholder } from '../../../components/MediaPlaceholder';
import { OverlayCloseButton, WorkspaceOverlayFrame } from '../../../components/ui-kit';
import { resolveAssetUrl } from '../../../lib/assets';

type Props = {
  images: AiMessageImagePartData[];
};

function resolveMessageImageUrl(image: AiMessageImagePartData, variant: 'thumb' | 'card' | 'large' | 'original' = 'thumb') {
  const asset = image.asset;
  if (variant !== 'original') {
    const variantUrl = asset.variants?.[variant]?.url;
    if (variantUrl) return resolveAssetUrl(variantUrl);
  }
  return resolveAssetUrl(asset.variants?.thumb?.url)
    ?? resolveAssetUrl(asset.variants?.card?.url)
    ?? resolveAssetUrl(asset.variants?.large?.url)
    ?? resolveAssetUrl(asset.url);
}

export function AiMessageImageGrid({ images }: Props) {
  const [previewImage, setPreviewImage] = useState<{ src: string; alt: string } | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const captionId = useId();

  if (images.length === 0) return null;

  return (
    <>
      <div className="ai-message-image-grid" data-count={images.length}>
        {images.map((image) => {
          const thumbnailUrl = resolveMessageImageUrl(image, 'thumb');
          const fullUrl = resolveMessageImageUrl(image, 'large') ?? thumbnailUrl;
          if (!thumbnailUrl) return null;
          const label = image.alt || '查看上传图片';
          return (
            <button
              key={image.media_id}
              type="button"
              className="ai-message-image-link"
              aria-label={label}
              onClick={(event) => {
                triggerRef.current = event.currentTarget;
                setPreviewImage({ src: fullUrl ?? thumbnailUrl, alt: image.alt || '上传图片' });
              }}
            >
              <MediaWithPlaceholder
                src={thumbnailUrl}
                alt={image.alt || '上传图片'}
                loading="lazy"
                className="ai-message-image-media"
                showLabel={false}
              />
            </button>
          );
        })}
      </div>

      {previewImage ? (
        <WorkspaceOverlayFrame
          portal
          onClose={() => setPreviewImage(null)}
          labelledBy={captionId}
          initialFocusRef={closeButtonRef}
          restoreFocusTo={triggerRef.current}
          rootClassName="ai-image-lightbox-root"
          backdropClassName="ai-image-lightbox-backdrop"
        >
          <div className="ai-image-lightbox-card" data-workspace-overlay-panel="true">
            <img
              className="ai-image-lightbox-img"
              src={previewImage.src}
              alt={previewImage.alt}
            />
            <div className="ai-image-lightbox-caption">
              <span id={captionId}>{previewImage.alt}</span>
              <OverlayCloseButton
                ref={closeButtonRef}
                surface="dark"
                edgeAlign="inline"
                className="ai-image-lightbox-close"
                aria-label="关闭大图预览"
                onClick={() => setPreviewImage(null)}
              />
            </div>
          </div>
        </WorkspaceOverlayFrame>
      ) : null}
    </>
  );
}
