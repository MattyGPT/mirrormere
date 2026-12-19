import { AlertTriangle, Eye, Smile, User, X } from 'lucide-react';
import type { FaceDetectionOut } from '../api/types';

interface FacesZoomStripProps {
  faces: FaceDetectionOut[];
  activeFaceId?: number | null;
  loading?: boolean;
  compact?: boolean;
  onSelectFace?: (face: FaceDetectionOut) => void;
  onClose?: () => void;
}

export const SHARP_EYE_LAPLACIAN_THRESHOLD = 25;

export function getFaceEyeStatus(
  face: FaceDetectionOut,
): 'blinking' | 'sharp' | 'soft' | null {
  if (face.is_blinking === true) {
    return 'blinking';
  }
  if (face.eye_sharpness !== undefined && face.eye_sharpness !== null) {
    return face.eye_sharpness >= SHARP_EYE_LAPLACIAN_THRESHOLD ? 'sharp' : 'soft';
  }
  if (face.is_blinking === false) {
    return 'sharp';
  }
  return null;
}

export function isFaceSmiling(face: FaceDetectionOut): boolean {
  return (
    face.smile_score !== undefined &&
    face.smile_score !== null &&
    Number.isFinite(face.smile_score) &&
    face.smile_score >= 0.5
  );
}

export function FacesZoomStrip({
  faces,
  activeFaceId = null,
  loading = false,
  compact = false,
  onSelectFace,
  onClose,
}: FacesZoomStripProps) {
  const visibleFaces = faces.filter((f) => f.assignment_state !== 'ignored_non_face');
  const blinkCount = visibleFaces.filter((f) => f.is_blinking === true).length;

  return (
    <div
      data-testid="faces-zoom-strip"
      className={`shrink-0 border-t border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/95 ${
        compact ? 'px-2.5 py-2' : 'px-3 py-2.5'
      } space-y-2`}
    >
      <div className="flex items-center justify-between gap-2 text-xs">
        <div className="flex items-center gap-2 min-w-0">
          <span className="font-semibold text-[var(--mm-fg)]">Faces Close-Up</span>
          <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
            {visibleFaces.length} {visibleFaces.length === 1 ? 'person' : 'people'}
          </span>
          {blinkCount > 0 && (
            <span className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]">
              <AlertTriangle className="w-2.5 h-2.5" />
              <span>
                {blinkCount} {blinkCount === 1 ? 'blink detected' : 'blinks detected'}
              </span>
            </span>
          )}
        </div>
        {onClose && (
          <button
            type="button"
            onClick={onClose}
            aria-label="Hide Faces Close-Up strip"
            title="Hide Faces Close-Up (z)"
            className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        )}
      </div>

      {loading ? (
        <div className="text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] py-2">
          Loading face close-ups…
        </div>
      ) : visibleFaces.length === 0 ? (
        <div className="text-[11px] text-[var(--mm-fg-muted)] py-1">
          No faces detected in this photo.
        </div>
      ) : (
        <div className="flex items-stretch gap-2.5 overflow-x-auto pb-0.5">
          {visibleFaces.map((face) => {
            const eyeStatus = getFaceEyeStatus(face);
            const smiling = isFaceSmiling(face);
            const isSelected = activeFaceId === face.id;
            const displayName =
              face.person_name ||
              (face.suggested_person_name
                ? `${face.suggested_person_name}?`
                : 'Unknown Person');

            return (
              <button
                key={face.id}
                type="button"
                data-testid={`face-zoom-card-${face.id}`}
                onClick={() => onSelectFace?.(face)}
                className={`group shrink-0 flex flex-col items-center text-left p-1.5 border mm-radius transition-all bg-[var(--mm-bg)]/85 ${
                  compact ? 'w-24' : 'w-28'
                } ${
                  isSelected
                    ? 'border-[var(--mm-accent)] ring-2 ring-[var(--mm-accent)]/70'
                    : face.is_blinking
                      ? 'border-[var(--mm-warning)]/60 hover:border-[var(--mm-warning)]'
                      : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)]/70'
                }`}
              >
                {/* 1:1 Crisp Square Face Crop */}
                <div
                  className={`relative w-full aspect-square overflow-hidden mm-radius bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)]/60 ${
                    compact ? 'mb-1' : 'mb-1.5'
                  }`}
                >
                  {face.crop_url ? (
                    <img
                      src={face.crop_url}
                      alt={displayName}
                      className="w-full h-full object-cover transition-transform duration-150 group-hover:scale-105"
                    />
                  ) : (
                    <div className="w-full h-full flex items-center justify-center text-[var(--mm-fg-muted)]">
                      <User className="w-6 h-6 opacity-60" />
                    </div>
                  )}
                </div>

                {/* Person Name */}
                <div
                  className="w-full text-[11px] font-medium text-[var(--mm-fg)] truncate text-center"
                  title={displayName}
                >
                  {displayName}
                </div>

                {/* Quality / Expression Badges */}
                <div className="w-full flex flex-wrap items-center justify-center gap-1 mt-1">
                  {eyeStatus === 'blinking' && (
                    <span
                      data-testid={`face-badge-blinking-${face.id}`}
                      className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-warning)]/60 bg-[var(--mm-warning)]/18 text-[var(--mm-warning)]"
                    >
                      <AlertTriangle className="w-2.5 h-2.5" />
                      <span>Blinking</span>
                    </span>
                  )}
                  {eyeStatus === 'sharp' && (
                    <span
                      data-testid={`face-badge-sharp-${face.id}`}
                      className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-success)]/50 bg-[var(--mm-success)]/15 text-[var(--mm-success)]"
                    >
                      <Eye className="w-2.5 h-2.5" />
                      <span>Sharp Eyes</span>
                    </span>
                  )}
                  {eyeStatus === 'soft' && (
                    <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]">
                      <span>Soft Eyes</span>
                    </span>
                  )}
                  {smiling && (
                    <span
                      data-testid={`face-badge-smiling-${face.id}`}
                      className="inline-flex items-center gap-0.5 px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]"
                    >
                      <Smile className="w-2.5 h-2.5" />
                      <span>Smiling</span>
                    </span>
                  )}
                </div>
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}
