import { useEffect, useRef, useState } from 'react';
import type { CSSProperties } from 'react';

export type FlashTone = 'success' | 'accent';

export interface FlashNumberProps {
  value: number;
  tone?: FlashTone;
  onlyOnIncrease?: boolean;
  durationMs?: number;
  className?: string;
  style?: CSSProperties;
  'data-testid'?: string;
}

/**
 * Renders a locale-formatted tabular number that plays a brief, tasteful highlight
 * fade whenever its numeric value changes (skipping the initial mount).
 */
export function FlashNumber({
  value,
  tone = 'accent',
  onlyOnIncrease = false,
  durationMs = 700,
  className,
  style,
  'data-testid': testId,
}: FlashNumberProps) {
  const prevRef = useRef<number>(value);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [flashing, setFlashing] = useState(false);

  useEffect(() => {
    const prev = prevRef.current;
    prevRef.current = value;

    if (prev === value) return;
    if (onlyOnIncrease && value <= prev) return;

    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }

    setFlashing(true);
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      setFlashing(false);
    }, durationMs);
  }, [value, onlyOnIncrease, durationMs]);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  const flashClass = flashing ? `mm-num-flash mm-num-flash--${tone}` : '';
  const mergedClass = ['mm-num-flash-base', 'tabular-nums', flashClass, className]
    .filter(Boolean)
    .join(' ');

  return (
    <span
      data-testid={testId}
      data-flashing={flashing ? 'true' : 'false'}
      data-flash-tone={tone}
      className={mergedClass}
      style={style}
    >
      {value.toLocaleString()}
    </span>
  );
}
