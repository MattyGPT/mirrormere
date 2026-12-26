import { Star } from 'lucide-react';

interface StarRatingBadgeProps {
  rating?: number | null;
  testId?: string;
  className?: string;
}

/**
 * Crisp superimposed star-rating pill for grid photo tiles.
 * Renders strictly when `rating > 0` (never shows blank/unrated stars).
 */
export function StarRatingBadge({ rating, testId, className = '' }: StarRatingBadgeProps) {
  const count = Math.min(5, Math.max(0, Math.round(rating ?? 0)));
  if (count <= 0) return null;

  return (
    <div
      data-testid={testId}
      aria-label={`Rated ${count} ${count === 1 ? 'star' : 'stars'}`}
      title={`Rated ${count} ${count === 1 ? 'star' : 'stars'}`}
      className={`pointer-events-none inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded-full bg-black/75 backdrop-blur-[2px] border border-white/15 shadow-md ${className}`}
    >
      {Array.from({ length: count }).map((_, idx) => (
        <Star
          key={idx}
          className="w-3 h-3 fill-amber-400 text-amber-400 drop-shadow-[0_1px_1px_rgba(0,0,0,0.85)]"
        />
      ))}
    </div>
  );
}
