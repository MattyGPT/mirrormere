import { useEffect, useRef, useState } from 'react';
import {
  BookOpen,
  BookmarkPlus,
  Check,
  Cloud,
  Cpu,
  Film,
  LayoutGrid,
  Send,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AskHistoryMessage,
  AskProposedBook,
  AskProposedCollection,
  AssetSummary,
} from '../api/types';
import { formatCloudProvider, formatTimestampMmSs } from '../utils/labels';
import type { CloudApprovalLaunch } from './CloudApprovalModal';

interface AskChatTurn {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  sourceQuestion?: string;
  providerUsed?: string;
  citedAssets?: AssetSummary[];
  proposedCollection?: AskProposedCollection | null;
  proposedBook?: AskProposedBook | null;
  toolCallsSummary?: string[];
  savedCollectionName?: string | null;
  createdBookTitle?: string | null;
  createdBookId?: number | null;
}

interface AskDrawerProps {
  open: boolean;
  onClose: () => void;
  onOpenAsset: (assets: AssetSummary[], index: number) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
  onSavedSmartCollection?: () => void;
  onCreatedBook?: (bookId?: number) => void;
  onViewAssetsInGrid?: (assetIds: number[], title: string) => void;
  cloudProvider?: string | null;
  initialPrompt?: string | null;
  onConsumeInitialPrompt?: () => void;
}

const QUICK_PROMPTS = [
  'Sharpest photos from our last trip',
  'Find screenshots with receipts or text',
  'Draft a 12-photo highlight book',
] as const;

function formatProviderLabel(providerUsed?: string, activeCloudProvider?: string | null): string {
  if (!providerUsed) return 'Local AI';
  const low = providerUsed.toLowerCase();
  if (low.includes('openai')) {
    return `Cloud AI (${formatCloudProvider('openai_compat')})`;
  }
  if (low.includes('anthropic') || low.includes('claude')) {
    return `Cloud AI (${formatCloudProvider('anthropic')})`;
  }
  if (low.includes('gemini')) {
    return `Cloud AI (${formatCloudProvider('gemini')})`;
  }
  if (low.includes('cloud')) {
    return `Cloud AI (${formatCloudProvider(activeCloudProvider)})`;
  }
  return 'Local AI (Private)';
}

export function AskDrawer({
  open,
  onClose,
  onOpenAsset,
  onOpenCloudApproval,
  onSavedSmartCollection,
  onCreatedBook,
  onViewAssetsInGrid,
  cloudProvider,
  initialPrompt,
  onConsumeInitialPrompt,
}: AskDrawerProps) {
  const [provider, setProvider] = useState<'local' | 'cloud'>('local');
  const [turns, setTurns] = useState<AskChatTurn[]>([]);
  const [draft, setDraft] = useState('');
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);

  const inputRef = useRef<HTMLInputElement | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setTimeout(() => inputRef.current?.focus(), 0);
  }, [open]);

  useEffect(() => {
    if (!open || !initialPrompt) return;
    setDraft(initialPrompt);
    onConsumeInitialPrompt?.();
  }, [open, initialPrompt, onConsumeInitialPrompt]);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'end' });
  }, [turns.length, asking]);

  if (!open) return null;

  const cloudProviderDisplay = formatCloudProvider(cloudProvider);

  const buildHistory = (existing: AskChatTurn[]): AskHistoryMessage[] =>
    existing.slice(-8).map((t) => ({ role: t.role, content: t.content }));

  const executeAsk = async (
    question: string,
    targetProvider: 'local' | 'cloud',
    approvalId?: number | null,
  ) => {
    const trimmed = question.trim();
    if (!trimmed) return;

    const historySnapshot = buildHistory(turns);
    const userTurn: AskChatTurn = {
      id: `u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      role: 'user',
      content: trimmed,
    };

    setTurns((prev) => [...prev, userTurn]);
    setDraft('');
    setError(null);
    setAsking(true);

    try {
      const res = await apiClient.askMirrormere({
        question: trimmed,
        history: historySnapshot,
        provider: targetProvider,
        approval_id: targetProvider === 'cloud' ? (approvalId ?? null) : null,
      });

      const assistantTurn: AskChatTurn = {
        id: `a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        role: 'assistant',
        content: res.answer,
        sourceQuestion: trimmed,
        providerUsed: res.provider_used,
        citedAssets: res.cited_assets ?? [],
        proposedCollection: res.proposed_collection ?? null,
        proposedBook: res.proposed_book ?? null,
        toolCallsSummary: res.tool_calls_summary ?? [],
      };
      setTurns((prev) => [...prev, assistantTurn]);
    } catch (err) {
      setError(`Could not answer right now: ${String(err)}`);
    } finally {
      setAsking(false);
    }
  };

  const handleSubmitQuestion = (questionText: string) => {
    const trimmed = questionText.trim();
    if (!trimmed || asking) return;

    if (provider === 'cloud') {
      if (!onOpenCloudApproval) {
        setError('Cloud AI approval is not available in this view. Switch to Local AI instead.');
        return;
      }
      onOpenCloudApproval({
        operationType: 'cloud_ask',
        assets: [],
        instruction: trimmed,
        onCompleted: (approval) => {
          void executeAsk(trimmed, 'cloud', approval.approval_id);
        },
      });
      return;
    }

    void executeAsk(trimmed, 'local', null);
  };

  const handleFormSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    handleSubmitQuestion(draft);
  };

  const handleSaveProposedCollection = async (turnId: string, proposed: AskProposedCollection) => {
    const actionKey = `col-${turnId}`;
    setBusyActionId(actionKey);
    setError(null);
    try {
      await apiClient.createCollection({
        name: proposed.name,
        kind: 'smart',
        smart_query_json: proposed.smart_query,
      });
      setTurns((prev) =>
        prev.map((t) => (t.id === turnId ? { ...t, savedCollectionName: proposed.name } : t)),
      );
      onSavedSmartCollection?.();
    } catch (err) {
      setError(`Could not save Smart Collection: ${String(err)}`);
    } finally {
      setBusyActionId(null);
    }
  };

  const handleCreateProposedBook = async (turnId: string, proposed: AskProposedBook) => {
    const actionKey = `book-${turnId}`;
    setBusyActionId(actionKey);
    setError(null);
    try {
      const created = await apiClient.createBook({
        title: proposed.title,
        subtitle: proposed.subtitle ?? undefined,
        asset_ids: proposed.asset_ids,
      });
      if (
        created &&
        created.slot_count === 0 &&
        created.spreads.length > 0 &&
        proposed.asset_ids.length > 0
      ) {
        try {
          await apiClient.assignBookSlot(created.id, created.spreads[0]!.id, {
            slot_index: 0,
            asset_id: proposed.asset_ids[0]!,
          });
        } catch {
          // ignore if slot auto-seed fails
        }
      }
      setTurns((prev) =>
        prev.map((t) =>
          t.id === turnId
            ? {
                ...t,
                createdBookTitle: proposed.title,
                createdBookId: created?.id ?? null,
              }
            : t,
        ),
      );
    } catch (err) {
      setError(`Could not create Photo Book draft: ${String(err)}`);
    } finally {
      setBusyActionId(null);
    }
  };

  return (
    <div
      className="fixed inset-0 z-40 flex justify-end bg-black/45"
      role="dialog"
      aria-modal="true"
      aria-label="Ask Mirrormere"
      data-testid="ask-drawer"
      onClick={onClose}
    >
      <aside
        className="w-full max-w-md h-full border-l border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl flex flex-col text-xs"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drawer Header */}
        <div className="shrink-0 px-4 py-3 border-b border-[var(--mm-border)] space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <div className="w-6 h-6 rounded-md border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] flex items-center justify-center shrink-0">
                <Sparkles className="w-3.5 h-3.5" />
              </div>
              <div className="min-w-0">
                <h2 className="text-sm font-semibold text-[var(--mm-fg)] leading-tight">
                  Ask Mirrormere
                </h2>
                <p className="text-[10px] text-[var(--mm-fg-muted)] truncate">
                  Find photos, search spoken moments, or draft collections &amp; books
                </p>
              </div>
            </div>

            <div className="flex items-center gap-1 shrink-0">
              {turns.length > 0 && (
                <button
                  type="button"
                  onClick={() => {
                    setTurns([]);
                    setError(null);
                  }}
                  aria-label="Clear conversation"
                  title="Clear conversation"
                  className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              )}
              <button
                type="button"
                onClick={onClose}
                aria-label="Close Ask Mirrormere"
                className="p-1.5 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          </div>

          {/* Local vs Opt-In Cloud Toggle */}
          <div className="space-y-1">
            <div
              role="group"
              aria-label="AI provider"
              className="grid grid-cols-2 gap-1 p-0.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] mm-radius"
            >
              <button
                type="button"
                aria-pressed={provider === 'local'}
                onClick={() => setProvider('local')}
                data-testid="ask-provider-local"
                className={`inline-flex items-center justify-center gap-1.5 py-1.5 px-2 text-[11px] font-medium rounded transition-colors ${
                  provider === 'local'
                    ? 'bg-[var(--mm-accent)] text-[#11121a]'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <Cpu className="w-3 h-3 shrink-0" />
                <span className="truncate">Local AI (Private, Free)</span>
              </button>
              <button
                type="button"
                aria-pressed={provider === 'cloud'}
                onClick={() => setProvider('cloud')}
                data-testid="ask-provider-cloud"
                className={`inline-flex items-center justify-center gap-1.5 py-1.5 px-2 text-[11px] font-medium rounded transition-colors ${
                  provider === 'cloud'
                    ? 'bg-[var(--mm-accent)] text-[#11121a]'
                    : 'text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                <Cloud className="w-3 h-3 shrink-0" />
                <span className="truncate">Cloud AI ({cloudProviderDisplay})</span>
              </button>
            </div>
            {provider === 'cloud' && (
              <p className="text-[10px] text-[var(--mm-fg-muted)] px-0.5">
                Opt-in: each Cloud AI question asks for your cost &amp; privacy approval before
                sending.
              </p>
            )}
          </div>
        </div>

        {/* Conversation Feed */}
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {turns.length === 0 ? (
            <div className="space-y-4 pt-2">
              <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius space-y-1.5">
                <p className="text-xs font-medium text-[var(--mm-fg)]">
                  Ask in plain English about your library
                </p>
                <p className="text-[11px] text-[var(--mm-fg-muted)] leading-relaxed">
                  Everything runs privately on your computer by default. Pick an example below or
                  type your own question.
                </p>
              </div>

              <div className="space-y-1.5" data-testid="ask-quick-prompts">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                  Try asking
                </div>
                <div className="flex flex-col gap-1.5">
                  {QUICK_PROMPTS.map((prompt) => (
                    <button
                      key={prompt}
                      type="button"
                      onClick={() => handleSubmitQuestion(prompt)}
                      className="text-left px-3 py-2 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)]/80 hover:bg-[var(--mm-accent)]/10 text-[var(--mm-fg)] mm-radius transition-colors flex items-center gap-2"
                    >
                      <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)] shrink-0" />
                      <span>{prompt}</span>
                    </button>
                  ))}
                </div>
              </div>
            </div>
          ) : (
            turns.map((turn) => (
              <div
                key={turn.id}
                data-testid={turn.role === 'assistant' ? 'ask-assistant-message' : 'ask-user-message'}
                className={turn.role === 'user' ? 'flex justify-end' : 'space-y-2.5'}
              >
                {turn.role === 'user' ? (
                  <div className="max-w-[85%] px-3 py-2 bg-[var(--mm-accent)]/20 border border-[var(--mm-accent)]/40 text-[var(--mm-fg)] mm-radius">
                    {turn.content}
                  </div>
                ) : (
                  <div className="p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/75 mm-radius space-y-3">
                    <div className="flex items-center justify-between gap-2 text-[10px] text-[var(--mm-fg-muted)]">
                      <span className="inline-flex items-center gap-1 font-medium text-[var(--mm-accent)]">
                        <Sparkles className="w-3 h-3" />
                        <span>Mirrormere</span>
                      </span>
                      <span className="px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]">
                        {formatProviderLabel(turn.providerUsed, cloudProvider)}
                      </span>
                    </div>

                    <p className="text-xs leading-relaxed text-[var(--mm-fg)] whitespace-pre-wrap">
                      {turn.content}
                    </p>

                    {turn.toolCallsSummary && turn.toolCallsSummary.length > 0 && (
                      <div className="flex flex-wrap gap-1">
                        {turn.toolCallsSummary.map((note, idx) => (
                          <span
                            key={`${note}-${idx}`}
                            className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]"
                          >
                            {note}
                          </span>
                        ))}
                      </div>
                    )}

                    {/* Cited Assets Thumbnail Grid */}
                    {turn.citedAssets && turn.citedAssets.length > 0 && (
                      <div className="space-y-1.5" data-testid="ask-cited-assets">
                        <div className="flex items-center justify-between gap-2">
                          <div className="text-[10px] font-semibold uppercase tracking-wider text-[var(--mm-fg-muted)]">
                            Matching Photos &amp; Videos ({turn.citedAssets.length})
                          </div>
                          {onViewAssetsInGrid && (
                            <button
                              type="button"
                              data-testid="ask-view-all-in-grid"
                              onClick={() =>
                                onViewAssetsInGrid(
                                  (turn.citedAssets ?? []).map((a) => a.id),
                                  turn.sourceQuestion || 'Ask Mirrormere results',
                                )
                              }
                              className="inline-flex items-center gap-1 px-2 py-0.5 text-[10px] font-medium border border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
                            >
                              <LayoutGrid className="w-3 h-3" />
                              <span>View All in Grid</span>
                            </button>
                          )}
                        </div>
                        <div className="grid grid-cols-3 gap-1.5">
                          {turn.citedAssets.map((asset, idx) => {
                            const thumb = asset.micro_url || asset.grid_url;
                            return (
                              <button
                                key={asset.id}
                                type="button"
                                data-testid={`ask-cited-asset-${asset.id}`}
                                onClick={() => onOpenAsset(turn.citedAssets ?? [], idx)}
                                title={
                                  asset.matched_timestamp_sec != null
                                    ? `${asset.filename} — jump to ${formatTimestampMmSs(asset.matched_timestamp_sec)}`
                                    : asset.filename
                                }
                                className="group relative aspect-square overflow-hidden mm-radius border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-left"
                              >
                                {thumb ? (
                                  <img
                                    src={thumb}
                                    alt={asset.filename}
                                    className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                                  />
                                ) : (
                                  <div className="w-full h-full flex items-center justify-center p-1 text-[9px] font-mono-tabular text-[var(--mm-fg-muted)] text-center truncate">
                                    {asset.filename}
                                  </div>
                                )}

                                {asset.media_type === 'video' && (
                                  <span className="absolute top-1 left-1 inline-flex items-center gap-0.5 px-1 py-0.5 text-[9px] font-mono-tabular bg-black/80 text-white rounded">
                                    <Film className="w-2.5 h-2.5" />
                                    {asset.matched_timestamp_sec != null
                                      ? formatTimestampMmSs(asset.matched_timestamp_sec)
                                      : 'Video'}
                                  </span>
                                )}

                                <span className="absolute inset-x-0 bottom-0 px-1 py-0.5 bg-gradient-to-t from-black/85 to-transparent text-[9px] text-white truncate">
                                  {asset.location_short || asset.filename}
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    )}

                    {/* Proposed Smart Collection 1-Click Action */}
                    {turn.proposedCollection && (
                      <div
                        data-testid="ask-proposed-collection"
                        className="p-2.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 mm-radius flex items-center justify-between gap-2"
                      >
                        <div className="min-w-0">
                          <div className="text-[10px] uppercase tracking-wider text-[var(--mm-accent)] font-semibold">
                            Suggested Smart Collection
                          </div>
                          <div className="text-xs font-medium text-[var(--mm-fg)] truncate">
                            {turn.proposedCollection.name}
                          </div>
                        </div>
                        {turn.savedCollectionName ? (
                          <span className="inline-flex items-center gap-1 px-2 py-1 text-[11px] font-medium text-[var(--mm-success)] shrink-0">
                            <Check className="w-3.5 h-3.5" />
                            <span>Saved</span>
                          </span>
                        ) : (
                          <button
                            type="button"
                            disabled={busyActionId === `col-${turn.id}`}
                            onClick={() =>
                              void handleSaveProposedCollection(turn.id, turn.proposedCollection!)
                            }
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius shrink-0"
                          >
                            <BookmarkPlus className="w-3.5 h-3.5" />
                            <span>Save as Smart Collection</span>
                          </button>
                        )}
                      </div>
                    )}

                    {/* Proposed Photo Book Draft 1-Click Action */}
                    {turn.proposedBook && (
                      <div
                        data-testid="ask-proposed-book"
                        className="p-2.5 border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 mm-radius flex flex-wrap items-center justify-between gap-2"
                      >
                        <div className="min-w-0">
                          <div className="text-[10px] uppercase tracking-wider text-[var(--mm-accent)] font-semibold">
                            Suggested Photo Book ({turn.proposedBook.asset_ids.length} photos)
                          </div>
                          <div className="text-xs font-medium text-[var(--mm-fg)] truncate">
                            {turn.proposedBook.title}
                          </div>
                          {turn.proposedBook.subtitle && (
                            <div className="text-[10px] text-[var(--mm-fg-muted)] truncate">
                              {turn.proposedBook.subtitle}
                            </div>
                          )}
                        </div>
                        {turn.createdBookTitle ? (
                          <div className="flex items-center gap-1.5 shrink-0">
                            <span className="inline-flex items-center gap-1 px-1.5 py-1 text-[11px] font-medium text-[var(--mm-success)]">
                              <Check className="w-3.5 h-3.5" />
                              <span>Draft Created</span>
                            </span>
                            {turn.createdBookId != null && (
                              <button
                                type="button"
                                data-testid={`ask-open-book-${turn.createdBookId}`}
                                onClick={() => onCreatedBook?.(turn.createdBookId!)}
                                className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
                              >
                                <BookOpen className="w-3 h-3" />
                                <span>Open in Photo Books</span>
                              </button>
                            )}
                          </div>
                        ) : (
                          <button
                            type="button"
                            disabled={busyActionId === `book-${turn.id}`}
                            onClick={() =>
                              void handleCreateProposedBook(turn.id, turn.proposedBook!)
                            }
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 text-[11px] font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius shrink-0"
                          >
                            <BookOpen className="w-3.5 h-3.5" />
                            <span>Create Photo Book Draft</span>
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                )}
              </div>
            ))
          )}

          {asking && (
            <div className="px-3 py-2 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius text-[11px] text-[var(--mm-fg-muted)] flex items-center gap-2">
              <Sparkles className="w-3.5 h-3.5 text-[var(--mm-accent)] animate-pulse" />
              <span>Searching your library and composing an answer…</span>
            </div>
          )}

          {error && (
            <div
              data-testid="ask-error-banner"
              className="p-2.5 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius"
            >
              {error}
            </div>
          )}

          <div ref={endRef} />
        </div>

        {/* Bottom Chat Composer */}
        <form
          onSubmit={handleFormSubmit}
          className="shrink-0 p-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/70 flex items-center gap-2"
        >
          <input
            ref={inputRef}
            type="text"
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="Ask about your photos, trips, or videos…"
            aria-label="Ask Mirrormere question"
            disabled={asking}
            className="flex-1 h-8 px-2.5 text-xs bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none text-[var(--mm-fg)] placeholder:text-[var(--mm-fg-muted)] mm-radius"
          />
          <button
            type="submit"
            disabled={!draft.trim() || asking}
            aria-label="Send question"
            className="inline-flex items-center gap-1.5 px-3 h-8 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius shrink-0"
          >
            <Send className="w-3.5 h-3.5" />
            <span>Ask</span>
          </button>
        </form>
      </aside>
    </div>
  );
}
