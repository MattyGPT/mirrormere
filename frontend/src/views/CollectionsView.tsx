import { useEffect, useState } from 'react';
import {
  ArrowLeft,
  FolderKanban,
  Globe,
  Plus,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetSummary,
  CollectionOut,
  SmartQueryAst,
  SmartRule,
  SmartRuleField,
  SmartRuleOp,
} from '../api/types';
import { StaticGalleryModal } from '../components/StaticGalleryModal';
import {
  formatCollectionKind,
  formatFlagLabel,
  formatMediaType,
  formatQualityExposure,
  formatQualityFraming,
  formatQualitySharpness,
} from '../utils/labels';

interface CollectionsViewProps {
  onOpenLoupeWithAssets: (assets: AssetSummary[], index: number) => void;
  refreshSignal?: number;
}

const RULE_FIELDS: Array<{
  value: SmartRuleField;
  label: string;
  type: 'text' | 'number' | 'select';
  options?: Array<{ value: string; label: string }>;
  allowedOps: SmartRuleOp[];
  defaultOp: SmartRuleOp;
}> = [
  { value: 'rating', label: 'Rating (0–5)', type: 'number', allowedOps: ['eq', 'neq', 'gte', 'lte'], defaultOp: 'gte' },
  {
    value: 'flag',
    label: 'Flag',
    type: 'select',
    options: ['pick', 'reject', 'none'].map((v) => ({ value: v, label: formatFlagLabel(v) })),
    allowedOps: ['eq', 'neq'],
    defaultOp: 'eq',
  },
  {
    value: 'media_type',
    label: 'Media Type',
    type: 'select',
    options: ['photo', 'video', 'animated'].map((v) => ({ value: v, label: formatMediaType(v) })),
    allowedOps: ['eq', 'neq'],
    defaultOp: 'eq',
  },
  { value: 'country', label: 'Country', type: 'text', allowedOps: ['eq', 'neq', 'contains'], defaultOp: 'eq' },
  { value: 'region', label: 'Region / State', type: 'text', allowedOps: ['eq', 'neq', 'contains'], defaultOp: 'eq' },
  { value: 'city', label: 'City', type: 'text', allowedOps: ['eq', 'neq', 'contains'], defaultOp: 'eq' },
  { value: 'camera_model', label: 'Camera Model', type: 'text', allowedOps: ['eq', 'neq', 'contains'], defaultOp: 'eq' },
  { value: 'lens_model', label: 'Lens Model', type: 'text', allowedOps: ['eq', 'neq', 'contains'], defaultOp: 'eq' },
  { value: 'year', label: 'Year', type: 'number', allowedOps: ['eq', 'neq', 'gte', 'lte'], defaultOp: 'gte' },
  { value: 'tag', label: 'AI Tag', type: 'text', allowedOps: ['eq', 'neq', 'contains'], defaultOp: 'eq' },
  {
    value: 'quality_sharpness',
    label: 'Sharpness',
    type: 'select',
    options: ['sharp', 'slightly_soft', 'motion_blur', 'out_of_focus'].map((v) => ({
      value: v,
      label: formatQualitySharpness(v),
    })),
    allowedOps: ['eq', 'neq'],
    defaultOp: 'eq',
  },
  {
    value: 'quality_exposure',
    label: 'Exposure',
    type: 'select',
    options: ['balanced', 'underexposed', 'overexposed', 'high_contrast'].map((v) => ({
      value: v,
      label: formatQualityExposure(v),
    })),
    allowedOps: ['eq', 'neq'],
    defaultOp: 'eq',
  },
  {
    value: 'quality_framing',
    label: 'Framing',
    type: 'select',
    options: ['strong', 'adequate', 'clipped_subject', 'tilted_horizon', 'cluttered'].map((v) => ({
      value: v,
      label: formatQualityFraming(v),
    })),
    allowedOps: ['eq', 'neq'],
    defaultOp: 'eq',
  },
  { value: 'text', label: 'Text / Scene Search', type: 'text', allowedOps: ['contains', 'eq'], defaultOp: 'contains' },
];

const RULE_OPS: Array<{ value: SmartRuleOp; label: string }> = [
  { value: 'eq', label: 'is' },
  { value: 'neq', label: 'is not' },
  { value: 'gte', label: 'at least (≥)' },
  { value: 'lte', label: 'at most (≤)' },
  { value: 'contains', label: 'contains' },
];

function createDefaultRule(): SmartRule {
  return { field: 'rating', op: 'gte', value: 4 };
}

export function CollectionsView({ onOpenLoupeWithAssets, refreshSignal = 0 }: CollectionsViewProps) {
  const [collections, setCollections] = useState<CollectionOut[]>([]);
  const [loading, setLoading] = useState(true);
  const [kindFilter, setKindFilter] = useState<'all' | 'manual' | 'smart'>('all');
  const [selectedCollection, setSelectedCollection] = useState<CollectionOut | null>(null);
  const [detailAssets, setDetailAssets] = useState<AssetSummary[]>([]);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [galleryModalOpen, setGalleryModalOpen] = useState(false);

  // New Collection Modal State
  const [createOpen, setCreateOpen] = useState(false);
  const [newKind, setNewKind] = useState<'manual' | 'smart'>('manual');
  const [newName, setNewName] = useState('');
  const [newDesc, setNewDesc] = useState('');
  const [smartMatch, setSmartMatch] = useState<'all' | 'any'>('all');
  const [smartRules, setSmartRules] = useState<SmartRule[]>([createDefaultRule()]);
  const [submitting, setSubmitting] = useState(false);

  const loadCollections = async () => {
    setLoading(true);
    try {
      const res = await apiClient.getCollections();
      const nonTrips = (res.items ?? []).filter((c) => c.kind === 'manual' || c.kind === 'smart');
      setCollections(nonTrips);
    } catch {
      setCollections([]);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadCollections();
  }, [refreshSignal]);

  const openCollection = async (col: CollectionOut) => {
    setSelectedCollection(col);
    setLoadingDetail(true);
    try {
      const res = await apiClient.getCollectionAssets(col.id, { limit: 120 });
      setDetailAssets(res.items ?? []);
    } catch {
      setDetailAssets([]);
    } finally {
      setLoadingDetail(false);
    }
  };

  const handleCreateSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = newName.trim();
    if (!name) return;
    setSubmitting(true);
    try {
      const payload =
        newKind === 'smart'
          ? {
              name,
              description: newDesc.trim() || undefined,
              kind: 'smart' as const,
              smart_query_json: {
                match: smartMatch,
                rules: smartRules.map((r) => {
                  const meta = RULE_FIELDS.find((f) => f.value === r.field);
                  return {
                    field: r.field,
                    op: r.op,
                    value: meta?.type === 'number' ? Number(r.value) : r.value,
                  };
                }),
              } satisfies SmartQueryAst,
            }
          : {
              name,
              description: newDesc.trim() || undefined,
              kind: 'manual' as const,
            };

      const created = await apiClient.createCollection(payload);
      setCollections((prev) => [created, ...prev]);
      setCreateOpen(false);
      setNewName('');
      setNewDesc('');
      setSmartRules([createDefaultRule()]);
      setSmartMatch('all');
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteCollection = async (id: number) => {
    await apiClient.deleteCollection(id);
    setCollections((prev) => prev.filter((c) => c.id !== id));
    if (selectedCollection?.id === id) {
      setSelectedCollection(null);
      setDetailAssets([]);
    }
  };

  const handleRemoveItem = async (assetId: number) => {
    if (!selectedCollection) return;
    await apiClient.removeCollectionItem(selectedCollection.id, assetId);
    setDetailAssets((prev) => prev.filter((a) => a.id !== assetId));
    setCollections((prev) =>
      prev.map((c) =>
        c.id === selectedCollection.id ? { ...c, asset_count: Math.max(0, c.asset_count - 1) } : c,
      ),
    );
  };

  const visible = collections.filter((c) => (kindFilter === 'all' ? true : c.kind === kindFilter));

  if (selectedCollection) {
    return (
      <div className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]">
        <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => setSelectedCollection(null)}
              className="flex items-center gap-1 px-2 py-1 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Collections</span>
            </button>
            <h1 className="text-sm font-semibold truncate">{selectedCollection.name}</h1>
            <span className="px-1.5 py-0.5 text-[10px] font-medium rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-accent)]">
              {formatCollectionKind(selectedCollection.kind)}
            </span>
            <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
              {detailAssets.length} photos
            </span>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              data-testid="collection-export-gallery-btn"
              onClick={() => setGalleryModalOpen(true)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
            >
              <Globe className="w-3.5 h-3.5" />
              <span>Export Web Gallery</span>
            </button>
            <button
              type="button"
              onClick={() => void handleDeleteCollection(selectedCollection.id)}
              className="inline-flex items-center gap-1 px-2.5 py-1 text-xs border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/12 mm-radius"
            >
              <Trash2 className="w-3.5 h-3.5" />
              <span>Delete</span>
            </button>
          </div>
        </header>

        <div className="flex-1 overflow-y-auto p-4">
          {loadingDetail ? (
            <div className="text-xs text-[var(--mm-fg-muted)] py-8 text-center">
              Loading collection photos…
            </div>
          ) : detailAssets.length === 0 ? (
            <div className="text-center py-12 text-xs text-[var(--mm-fg-muted)]">
              No photos in this collection yet.
            </div>
          ) : (
            <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-6 gap-2.5">
              {detailAssets.map((asset, idx) => (
                <div
                  key={asset.id}
                  onClick={() => onOpenLoupeWithAssets(detailAssets, idx)}
                  className="group relative aspect-square overflow-hidden mm-radius border border-[var(--mm-border)]/70 hover:border-[var(--mm-accent)] cursor-pointer bg-[var(--mm-bg-elevated)]"
                >
                  {asset.grid_url || asset.micro_url ? (
                    <img
                      src={asset.grid_url || asset.micro_url || ''}
                      alt={asset.filename}
                      className="w-full h-full object-cover"
                    />
                  ) : (
                    <div className="w-full h-full flex items-center justify-center text-[11px] font-mono-tabular text-[var(--mm-fg-muted)] px-2">
                      {asset.filename}
                    </div>
                  )}
                  {selectedCollection.kind === 'manual' && (
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleRemoveItem(asset.id);
                      }}
                      title="Remove from collection"
                      className="absolute top-1.5 right-1.5 p-1 rounded bg-black/75 text-white opacity-0 group-hover:opacity-100 transition-opacity"
                    >
                      <X className="w-3 h-3" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <StaticGalleryModal
          open={galleryModalOpen}
          collection={selectedCollection}
          onClose={() => setGalleryModalOpen(false)}
        />
      </div>
    );
  }

  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="collections-view"
    >
      <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex items-center gap-1.5">
            <FolderKanban className="w-4 h-4 text-[var(--mm-accent)]" />
            <h1 className="text-sm font-semibold">Collections</h1>
          </div>
          <div className="flex items-center gap-1">
            {(['all', 'manual', 'smart'] as const).map((k) => (
              <button
                key={k}
                type="button"
                onClick={() => setKindFilter(k)}
                className={`px-2 py-0.5 text-[11px] capitalize mm-radius border ${
                  kindFilter === k
                    ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                    : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                {k}
              </button>
            ))}
          </div>
        </div>

        <button
          type="button"
          onClick={() => setCreateOpen(true)}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 mm-radius"
        >
          <Plus className="w-3.5 h-3.5" />
          <span>New Collection</span>
        </button>
      </header>

      <div className="flex-1 overflow-y-auto p-4">
        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading collections…
          </div>
        ) : visible.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-3">
            <p className="text-sm font-medium">No collections yet</p>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Group photos manually or create a Smart Collection that updates automatically from
              your rules.
            </p>
            <button
              type="button"
              onClick={() => setCreateOpen(true)}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Create Collection</span>
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
            {visible.map((col) => (
              <div
                key={col.id}
                data-testid={`collection-card-${col.id}`}
                onClick={() => void openCollection(col)}
                className="group border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)]/70 mm-radius overflow-hidden cursor-pointer transition-colors"
              >
                {/* 2x2 Cover Mosaic */}
                <div className="aspect-[16/10] grid grid-cols-2 grid-rows-2 gap-0.5 bg-[var(--mm-bg)]">
                  {[0, 1, 2, 3].map((slot) => {
                    const url = col.cover_urls[slot];
                    return url ? (
                      <img key={slot} src={url} alt="" className="w-full h-full object-cover" />
                    ) : (
                      <div
                        key={slot}
                        className="w-full h-full bg-[var(--mm-bg-elevated)]/60"
                      />
                    );
                  })}
                </div>

                <div className="p-3 flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <h2 className="text-xs font-semibold truncate">{col.name}</h2>
                      <span
                        className={`px-1.5 py-0.5 text-[9px] font-mono-tabular uppercase rounded border shrink-0 ${
                          col.kind === 'smart'
                            ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                            : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
                        }`}
                      >
                        {col.kind === 'smart' ? 'SMART' : 'MANUAL'}
                      </span>
                    </div>
                    {col.description && (
                      <p className="text-[11px] text-[var(--mm-fg-muted)] truncate mt-0.5">
                        {col.description}
                      </p>
                    )}
                    <div className="font-mono-tabular text-[11px] text-[var(--mm-fg-muted)] mt-1">
                      {col.asset_count.toLocaleString()} photos
                    </div>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* New Collection Modal (Manual + Smart Rule Builder) */}
      {createOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-xs p-4"
          role="dialog"
          aria-modal="true"
          aria-label="New Collection"
          onClick={() => setCreateOpen(false)}
        >
          <form
            onSubmit={(e) => void handleCreateSubmit(e)}
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-xl border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden text-xs"
          >
            <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
              <div className="flex items-center gap-2 text-sm font-semibold">
                <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
                <span>New Collection</span>
              </div>
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                aria-label="Close modal"
                className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-4 space-y-4">
              {/* Kind Switcher */}
              <div className="flex gap-2">
                {(['manual', 'smart'] as const).map((kind) => (
                  <button
                    key={kind}
                    type="button"
                    onClick={() => setNewKind(kind)}
                    className={`flex-1 py-2 px-3 font-medium border mm-radius transition-colors ${
                      newKind === kind
                        ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                        : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
                    }`}
                  >
                    {kind === 'manual' ? 'Manual Collection' : 'Smart Collection (Rules)'}
                  </button>
                ))}
              </div>

              <div className="space-y-2">
                <input
                  type="text"
                  required
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  placeholder="Collection name"
                  aria-label="Collection name"
                  className="w-full px-3 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
                <input
                  type="text"
                  value={newDesc}
                  onChange={(e) => setNewDesc(e.target.value)}
                  placeholder="Optional description"
                  aria-label="Collection description"
                  className="w-full px-3 py-1.5 bg-[var(--mm-bg)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                />
              </div>

              {/* Smart Collection Rule Builder */}
              {newKind === 'smart' && (
                <div
                  className="space-y-2.5 p-3 border border-[var(--mm-border)] bg-[var(--mm-bg)]/60 mm-radius"
                  data-testid="smart-rule-builder"
                >
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">Match</span>
                      <select
                        aria-label="Smart rule match mode"
                        value={smartMatch}
                        onChange={(e) => setSmartMatch(e.target.value as 'all' | 'any')}
                        className="px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                      >
                        <option value="all">ALL rules</option>
                        <option value="any">ANY rule</option>
                      </select>
                    </div>
                    <button
                      type="button"
                      onClick={() => setSmartRules((prev) => [...prev, createDefaultRule()])}
                      className="inline-flex items-center gap-1 px-2 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                    >
                      <Plus className="w-3 h-3" />
                      <span>Add Rule</span>
                    </button>
                  </div>

                  <div className="space-y-2">
                    {smartRules.map((rule, idx) => {
                      const fieldMeta =
                        RULE_FIELDS.find((f) => f.value === rule.field) ?? RULE_FIELDS[0]!;
                      return (
                        <div key={idx} className="flex items-center gap-1.5">
                          <select
                            aria-label={`Rule ${idx + 1} field`}
                            value={rule.field}
                            onChange={(e) => {
                              const nextField = e.target.value as SmartRuleField;
                              const nextMeta =
                                RULE_FIELDS.find((f) => f.value === nextField) ?? RULE_FIELDS[0]!;
                              const defaultVal =
                                nextMeta.type === 'number'
                                  ? nextField === 'year'
                                    ? 2024
                                    : 4
                                  : nextMeta.options?.[0]?.value ?? '';
                              setSmartRules((prev) =>
                                prev.map((r, i) =>
                                  i === idx
                                    ? {
                                        field: nextField,
                                        op: nextMeta.allowedOps.includes(r.op)
                                          ? r.op
                                          : nextMeta.defaultOp,
                                        value: defaultVal,
                                      }
                                    : r,
                                ),
                              );
                            }}
                            className="w-36 px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          >
                            {RULE_FIELDS.map((f) => (
                              <option key={f.value} value={f.value}>
                                {f.label}
                              </option>
                            ))}
                          </select>

                          <select
                            aria-label={`Rule ${idx + 1} operator`}
                            value={rule.op}
                            onChange={(e) =>
                              setSmartRules((prev) =>
                                prev.map((r, i) =>
                                  i === idx ? { ...r, op: e.target.value as SmartRuleOp } : r,
                                ),
                              )
                            }
                            className="w-24 px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          >
                            {RULE_OPS.filter((op) => fieldMeta.allowedOps.includes(op.value)).map(
                              (op) => (
                                <option key={op.value} value={op.value}>
                                  {op.label}
                                </option>
                              ),
                            )}
                          </select>

                          {fieldMeta.type === 'select' && fieldMeta.options ? (
                            <select
                              aria-label={`Rule ${idx + 1} value`}
                              value={String(rule.value)}
                              onChange={(e) =>
                                setSmartRules((prev) =>
                                  prev.map((r, i) =>
                                    i === idx ? { ...r, value: e.target.value } : r,
                                  ),
                                )
                              }
                              className="flex-1 px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            >
                              {fieldMeta.options.map((opt) => (
                                <option key={opt.value} value={opt.value}>
                                  {opt.label}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <input
                              type={fieldMeta.type === 'number' ? 'number' : 'text'}
                              aria-label={`Rule ${idx + 1} value`}
                              value={String(rule.value)}
                              onChange={(e) =>
                                setSmartRules((prev) =>
                                  prev.map((r, i) =>
                                    i === idx
                                      ? {
                                          ...r,
                                          value:
                                            fieldMeta.type === 'number'
                                              ? Number(e.target.value)
                                              : e.target.value,
                                        }
                                      : r,
                                  ),
                                )
                              }
                              placeholder="Value"
                              className="flex-1 px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                            />
                          )}

                          {smartRules.length > 1 && (
                            <button
                              type="button"
                              aria-label={`Remove rule ${idx + 1}`}
                              onClick={() =>
                                setSmartRules((prev) => prev.filter((_, i) => i !== idx))
                              }
                              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-danger)]"
                            >
                              <X className="w-3.5 h-3.5" />
                            </button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>

            <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/50 flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setCreateOpen(false)}
                className="px-3 py-1.5 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)]"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={submitting || !newName.trim()}
                className="px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[#11121a] mm-radius disabled:opacity-40"
              >
                {submitting ? 'Creating…' : 'Create Collection'}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
