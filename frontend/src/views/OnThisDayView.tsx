import { useEffect, useState } from 'react';
import { CalendarHeart, EyeOff } from 'lucide-react';
import { apiClient } from '../api/client';
import type { AssetSummary, OnThisDayResponse } from '../api/types';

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

export function OnThisDayView({ onOpenLoupeWithAssets }: OnThisDayViewProps) {
  const [data, setData] = useState<OnThisDayResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [dismissingKey, setDismissingKey] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    apiClient
      .getOnThisDay()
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
  }, []);

  const handleDismiss = async (memoryKey: string) => {
    setDismissingKey(memoryKey);
    try {
      await apiClient.dismissMemory(memoryKey);
      setData((prev) =>
        prev
          ? {
              ...prev,
              groups: prev.groups.filter((g) => g.memory_key !== memoryKey),
            }
          : prev,
      );
    } finally {
      setDismissingKey(null);
    }
  };

  const monthLabel = data ? (MONTH_NAMES[data.month - 1] ?? String(data.month)) : '';

  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="on-this-day-view"
    >
      <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between">
        <div className="flex items-center gap-2">
          <CalendarHeart className="w-4 h-4 text-[var(--mm-accent)]" />
          <h1 className="text-sm font-semibold">On This Day</h1>
          {data && (
            <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
              {monthLabel} {data.day}
            </span>
          )}
        </div>
      </header>

      <div className="flex-1 overflow-y-auto p-4 space-y-6">
        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading memories…
          </div>
        ) : !data || data.groups.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-2">
            <p className="text-sm font-medium">No memories for today</p>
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
                  onClick={() => void handleDismiss(group.memory_key)}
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
                    className="aspect-square overflow-hidden mm-radius border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] cursor-pointer text-left"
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
                  </button>
                ))}
              </div>
            </section>
          ))
        )}
      </div>
    </div>
  );
}
