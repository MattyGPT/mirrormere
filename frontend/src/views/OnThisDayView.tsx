import { useEffect, useRef, useState } from 'react';
import { CalendarHeart, ChevronLeft, ChevronRight, EyeOff, RotateCcw, X } from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetSummary, OnThisDayResponse, OnThisDayYearGroup } from '../api/types';
import { StarRatingBadge } from '../components/StarRatingBadge';

interface OnThisDayViewProps {
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
}

const MONTH_NAMES = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
];

const DAYS_IN_MONTH = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];

function daysForMonth(month: number): number {
  return DAYS_IN_MONTH[month - 1] ?? 31;
}

function stepCalendarDay(month: number, day: number, delta: -1 | 1): { month: number; day: number } {
  const dt = new Date(Date.UTC(2024, month - 1, day + delta));
  return {
    month: dt.getUTCMonth() + 1,
    day: dt.getUTCDate(),
  };
}

interface DismissUndoEntry {
  group: OnThisDayYearGroup;
  month: number;
  day: number;
}

export function OnThisDayView({ onOpenLoupeWithAssets }: OnThisDayViewProps) {
  const [selectedDate, setSelectedDate] = useState<{ month: number; day: number } | null>(null);
  const [todayResetSeq, setTodayResetSeq] = useState(0);
  const [data, setData] = useState<OnThisDayResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [dismissingKey, setDismissingKey] = useState<string | null>(null);
  const [undoEntry, setUndoEntry] = useState<DismissUndoEntry | null>(null);
  const undoTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const req = selectedDate
      ? apiClient.getOnThisDay({ month: selectedDate.month, day: selectedDate.day })
      : apiClient.getOnThisDay();

    req
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch(() => {
        if (!cancelled) setData(null);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedDate, todayResetSeq]);

  useEffect(() => {
    return () => {
      if (undoTimerRef.current) {
        clearTimeout(undoTimerRef.current);
      }
    };
  }, []);

  const now = new Date();
  const activeMonth = selectedDate?.month ?? data?.month ?? now.getMonth() + 1;
  const activeDay = selectedDate?.day ?? data?.day ?? now.getDate();
  const monthLabel = MONTH_NAMES[activeMonth - 1] ?? String(activeMonth);
  const maxDay = daysForMonth(activeMonth);

  const handleStepDay = (delta: -1 | 1) => {
    setUndoEntry(null);
    setSelectedDate(stepCalendarDay(activeMonth, activeDay, delta));
  };

  const handleSelectMonth = (nextMonth: number) => {
    setUndoEntry(null);
    const clampedDay = Math.min(activeDay, daysForMonth(nextMonth));
    setSelectedDate({ month: nextMonth, day: clampedDay });
  };

  const handleSelectDay = (nextDay: number) => {
    setUndoEntry(null);
    setSelectedDate({ month: activeMonth, day: nextDay });
  };

  const handleResetToday = () => {
    setUndoEntry(null);
    setSelectedDate(null);
    setTodayResetSeq((s) => s + 1);
  };

  const handleDismiss = async (group: OnThisDayYearGroup) => {
    setDismissingKey(group.memory_key);
    try {
      await apiClient.dismissMemory(group.memory_key);
      const currentMonth = data?.month ?? activeMonth;
      const currentDay = data?.day ?? activeDay;
      setData((prev) =>
        prev
          ? {
              ...prev,
              groups: prev.groups.filter((g) => g.memory_key !== group.memory_key),
            }
          : prev,
      );
      if (undoTimerRef.current) {
        clearTimeout(undoTimerRef.current);
      }
      setUndoEntry({ group, month: currentMonth, day: currentDay });
      undoTimerRef.current = setTimeout(() => {
        setUndoEntry(null);
      }, 8000);
    } finally {
      setDismissingKey(null);
    }
  };

  const handleUndoDismiss = async () => {
    if (!undoEntry) return;
    if (undoTimerRef.current) {
      clearTimeout(undoTimerRef.current);
      undoTimerRef.current = null;
    }
    const entry = undoEntry;
    setUndoEntry(null);

    const maybeApi = apiClient as unknown as {
      undismissMemory?: (memoryKey: string) => Promise<unknown>;
    };
    if (typeof maybeApi.undismissMemory === 'function') {
      try {
        await maybeApi.undismissMemory(entry.group.memory_key);
      } catch {
        // still restore locally in the current view
      }
    }

    setData((prev) => {
      if (!prev || prev.month !== entry.month || prev.day !== entry.day) return prev;
      if (prev.groups.some((g) => g.memory_key === entry.group.memory_key)) return prev;
      const restored = [...prev.groups, entry.group].sort((a, b) => b.year - a.year);
      return {
        ...prev,
        groups: restored,
      };
    });
  };

  return (
    <div
      className="relative flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="on-this-day-view"
    >
      <header className="shrink-0 min-h-11 px-4 py-1.5 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <CalendarHeart className="w-4 h-4 text-[var(--mm-accent)]" />
          <h1 className="text-sm font-semibold">On This Day</h1>
          <span
            data-testid="otd-active-date"
            className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]"
          >
            {monthLabel} {activeDay}
          </span>
        </div>

        {/* Date Stepper Controls */}
        <div className="flex items-center gap-1.5 text-xs">
          <button
            type="button"
            data-testid="otd-prev-day"
            aria-label="Previous day"
            onClick={() => handleStepDay(-1)}
            className="inline-flex items-center gap-1 px-2 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
          >
            <ChevronLeft className="w-3.5 h-3.5" />
            <span>Prev Day</span>
          </button>

          <select
            aria-label="Select month"
            data-testid="otd-month-select"
            value={activeMonth}
            onChange={(e) => handleSelectMonth(Number(e.target.value))}
            className="h-7 px-2 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
          >
            {MONTH_NAMES.map((name, i) => (
              <option key={name} value={i + 1}>
                {name}
              </option>
            ))}
          </select>

          <select
            aria-label="Select day"
            data-testid="otd-day-select"
            value={Math.min(activeDay, maxDay)}
            onChange={(e) => handleSelectDay(Number(e.target.value))}
            className="h-7 px-2 font-mono-tabular bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
          >
            {Array.from({ length: maxDay }, (_, i) => i + 1).map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>

          <button
            type="button"
            data-testid="otd-today-btn"
            onClick={handleResetToday}
            disabled={selectedDate === null}
            className="px-2 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] disabled:opacity-45 mm-radius"
          >
            Today
          </button>

          <button
            type="button"
            data-testid="otd-next-day"
            aria-label="Next day"
            onClick={() => handleStepDay(1)}
            className="inline-flex items-center gap-1 px-2 py-1 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
          >
            <span>Next Day</span>
            <ChevronRight className="w-3.5 h-3.5" />
          </button>
        </div>
      </header>

      <div className="flex-1 overflow-y-auto p-4 space-y-6">
        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading memories…
          </div>
        ) : !data || data.groups.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-2">
            <p className="text-sm font-medium">
              {selectedDate ? `No memories for ${monthLabel} ${activeDay}` : 'No memories for today'}
            </p>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Photos taken on this date in previous years will appear here automatically.
            </p>
          </div>
        ) : (
          data.groups.map((group) => (
            <section
              key={group.memory_key}
              data-testid={`memory-group-${group.memory_key}`}
              className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/55 p-4 mm-radius space-y-3"
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-baseline gap-2">
                  <h2 className="text-sm font-semibold">
                    {group.years_ago === 1
                      ? '1 year ago'
                      : `${group.years_ago} years ago`}{' '}
                    — {monthLabel} {data.day}, {group.year}
                  </h2>
                  <span className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)]">
                    {group.total_count} photo{group.total_count === 1 ? '' : 's'}
                  </span>
                </div>

                <button
                  type="button"
                  disabled={dismissingKey === group.memory_key}
                  onClick={() => void handleDismiss(group)}
                  className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-fg-muted)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                >
                  <EyeOff className="w-3 h-3" />
                  <span>Dismiss</span>
                </button>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 md:grid-cols-6 lg:grid-cols-8 gap-2">
                {group.assets.map((asset, idx) => (
                  <button
                    key={asset.id}
                    type="button"
                    onClick={() => onOpenLoupeWithAssets(group.assets, idx)}
                    className="relative aspect-square overflow-hidden mm-radius border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] cursor-pointer text-left"
                  >
                    {asset.grid_url || asset.micro_url ? (
                      <img
                        src={asset.grid_url || asset.micro_url || ''}
                        alt={asset.filename}
                        className="w-full h-full object-cover"
                      />
                    ) : (
                      <div className="w-full h-full flex items-center justify-center text-[10px] font-mono-tabular text-[var(--mm-fg-muted)] px-1">
                        {asset.filename}
                      </div>
                    )}
                    {asset.rating > 0 && (
                      <StarRatingBadge
                        rating={asset.rating}
                        testId={`otd-tile-stars-${asset.id}`}
                        className="absolute bottom-1.5 right-1.5 z-10"
                      />
                    )}
                  </button>
                ))}
              </div>
            </section>
          ))
        )}
      </div>

      {/* Dismiss Undo Toast */}
      {undoEntry && (
        <div
          role="status"
          data-testid="otd-dismiss-undo-toast"
          className="fixed bottom-5 right-5 z-40 flex items-center gap-3 px-3.5 py-2.5 border border-[var(--mm-accent)]/50 bg-[var(--mm-bg-elevated)] shadow-xl mm-radius text-xs"
        >
          <span>
            Dismissed{' '}
            <strong>
              {MONTH_NAMES[undoEntry.month - 1] ?? undoEntry.month} {undoEntry.day},{' '}
              {undoEntry.group.year}
            </strong>{' '}
            memory
          </span>
          <button
            type="button"
            data-testid="otd-undo-dismiss-btn"
            onClick={() => void handleUndoDismiss()}
            className="inline-flex items-center gap-1 px-2.5 py-1 font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
          >
            <RotateCcw className="w-3 h-3" />
            <span>Undo</span>
          </button>
          <button
            type="button"
            aria-label="Close undo notification"
            onClick={() => setUndoEntry(null)}
            className="p-0.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      )}
    </div>
  );
}
