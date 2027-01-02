import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  FolderKanban,
  Globe,
  LayoutGrid,
  Pencil,
  Plus,
  Rows3,
  Share2,
  Sparkles,
  Trash2,
  X,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetFlag,
  AssetSummary,
  CollectionOut,
  SearchFacetsResponse,
  SmartQueryAst,
  SmartRule,
  SmartRuleField,
  SmartRuleOp,
} from '../api/types';
import type { BatchDeleteTarget } from '../components/BatchDeleteModal';
import { BatchDevelopBar } from '../components/BatchDevelopBar';
import { Dialog } from '../components/Dialog';
import { StaticGalleryModal } from '../components/StaticGalleryModal';
import { VirtualizedPhotoGrid } from '../components/VirtualizedPhotoGrid';
import { hasBlockingDialogOpen } from '../keyboard/useVimRouter';
import { useAppStore } from '../stores/appStore';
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
  onShareAssets?: (assetIds: number[], title?: string) => void;
  onCompareAssets?: (assets: AssetSummary[]) => void;
  onDeleteAssets?: (target: BatchDeleteTarget) => void;
}

type ExtendedRuleField = SmartRuleField | 'exclude_blinks' | 'exclude_clutter';

interface EditableRule {
  field: ExtendedRuleField;
  op: SmartRuleOp;
  value: string | number | boolean | string[];
}

type FacetSuggestionKey =
  | 'countries'
  | 'regions'
  | 'cities'
  | 'cameras'
  | 'lenses'
  | 'tags'
  | 'people';

interface RuleFieldMeta {
  value: ExtendedRuleField;
  label: string;
  type: 'text' | 'number' | 'select' | 'boolean';
  options?: Array<{ value: string; label: string }>;
  facetKey?: FacetSuggestionKey;
  allowedOps: SmartRuleOp[];
  defaultOp: SmartRuleOp;
  defaultValue?: string | number | boolean;
  min?: number;
  max?: number;
  step?: number;
}

const RULE_FIELDS: RuleFieldMeta[] = [
  {
    value: 'rating',
    label: 'Rating (0–5)',
    type: 'number',
    allowedOps: ['eq', 'neq', 'gte', 'lte'],
    defaultOp: 'gte',
    defaultValue: 4,
    min: 0,
    max: 5,
    step: 1,
  },
  {
    value: 'aesthetic_score',
    label: 'Aesthetic Score (1–10)',
    type: 'number',
    allowedOps: ['gte', 'lte', 'eq', 'neq'],
    defaultOp: 'gte',
    defaultValue: 7,
    min: 0,
    max: 10,
    step: 0.5,
  },
  {
    value: 'exclude_blinks',
    label: 'Exclude Blinks',
    type: 'boolean',
    allowedOps: ['eq'],
    defaultOp: 'eq',
    defaultValue: true,
    options: [
      { value: 'true', label: 'Yes (Hide blinking faces)' },
      { value: 'false', label: 'No' },
    ],
  },
  {
    value: 'exclude_clutter',
    label: 'Exclude Clutter',
    type: 'boolean',
    allowedOps: ['eq'],
    defaultOp: 'eq',
    defaultValue: true,
    options: [
      { value: 'true', label: 'Yes (Hide screenshots & clutter)' },
      { value: 'false', label: 'No' },
    ],
  },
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
  {
    value: 'country',
    label: 'Country',
    type: 'text',
    facetKey: 'countries',
    allowedOps: ['eq', 'neq', 'contains'],
    defaultOp: 'eq',
  },
  {
    value: 'region',
    label: 'Region / State',
    type: 'text',
    facetKey: 'regions',
    allowedOps: ['eq', 'neq', 'contains'],
    defaultOp: 'eq',
  },
  {
    value: 'city',
    label: 'City',
    type: 'text',
    facetKey: 'cities',
    allowedOps: ['eq', 'neq', 'contains'],
    defaultOp: 'eq',
  },
  {
    value: 'camera_model',
    label: 'Camera Model',
    type: 'text',
    facetKey: 'cameras',
    allowedOps: ['eq', 'neq', 'contains'],
    defaultOp: 'eq',
  },
  {
    value: 'lens_model',
    label: 'Lens Model',
    type: 'text',
    facetKey: 'lenses',
    allowedOps: ['eq', 'neq', 'contains'],
    defaultOp: 'eq',
  },
  {
    value: 'year',
    label: 'Year',
    type: 'number',
    allowedOps: ['eq', 'neq', 'gte', 'lte'],
    defaultOp: 'gte',
    defaultValue: 2024,
  },
  {
    value: 'tag',
    label: 'AI Tag',
    type: 'text',
    facetKey: 'tags',
    allowedOps: ['eq', 'neq', 'contains'],
    defaultOp: 'eq',
  },
  {
    value: 'person',
    label: 'Person',
    type: 'text',
    facetKey: 'people',
    allowedOps: ['eq', 'neq', 'contains'],
    defaultOp: 'eq',
  },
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
  {
    value: 'text',
    label: 'Text / Scene Search',
    type: 'text',
    allowedOps: ['contains', 'eq'],
    defaultOp: 'contains',
  },
];

const RULE_OPS: Array<{ value: SmartRuleOp; label: string }> = [
  { value: 'eq', label: 'is' },
  { value: 'neq', label: 'is not' },
  { value: 'gte', label: 'at least (≥)' },
  { value: 'lte', label: 'at most (≤)' },
  { value: 'contains', label: 'contains' },
];

function createDefaultRule(): EditableRule {
  return { field: 'rating', op: 'gte', value: 4 };
}

function parseSmartQueryAst(raw?: SmartQueryAst | string | null): {
  match: 'all' | 'any';
  rules: EditableRule[];
} {
  if (!raw) {
    return { match: 'all', rules: [createDefaultRule()] };
  }
  let parsed: unknown = raw;
  if (typeof raw === 'string') {
    try {
      parsed = JSON.parse(raw);
    } catch {
      return { match: 'all', rules: [createDefaultRule()] };
    }
  }
  if (!parsed || typeof parsed !== 'object') {
    return { match: 'all', rules: [createDefaultRule()] };
  }
  const obj = parsed as { match?: string; rules?: Array<Record<string, unknown>> };
  const match = obj.match === 'any' ? 'any' : 'all';
  const rawRules = Array.isArray(obj.rules) ? obj.rules : [];
  const rules: EditableRule[] = rawRules
    .filter((r) => r && typeof r.field === 'string' && typeof r.op === 'string')
    .map((r) => {
      const normalizedField = (
        r.field === 'min_aesthetic' ? 'aesthetic_score' : r.field
      ) as ExtendedRuleField;
      return {
        field: normalizedField,
        op: r.op as SmartRuleOp,
        value: (r.value ?? '') as string | number | boolean | string[],
      };
    });
  return { match, rules: rules.length > 0 ? rules : [createDefaultRule()] };
}

function getFacetSuggestions(
  facets: SearchFacetsResponse | null,
  facetKey?: FacetSuggestionKey,
): Array<{ value: string; label: string }> {
  if (!facets || !facetKey) return [];
  if (facetKey === 'people') {
    return (facets.people ?? []).map((p) => ({
      value: p.name,
      label: `${p.name} (${p.asset_count})`,
    }));
  }
  const list = facets[facetKey] ?? [];
  return list.map((item) => ({ value: item, label: item }));
}

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (target.isContentEditable) return true;
  return Boolean(target.closest('input, textarea, select, [contenteditable="true"]'));
}

export function CollectionsView({
  onOpenLoupeWithAssets,
  refreshSignal = 0,
  onShareAssets,
  onCompareAssets,
  onDeleteAssets,
}: CollectionsViewProps) {
  const [collections, setCollections] = useState<CollectionOut[]>([]);
  const [loading, setLoading] = useState(true);
  const [kindFilter, setKindFilter] = useState<'all' | 'manual' | 'smart'>('all');
  const [selectedCollection, setSelectedCollection] = useState<CollectionOut | null>(null);
  const [detailAssets, setDetailAssets] = useState<AssetSummary[]>([]);
  const [detailNextCursor, setDetailNextCursor] = useState<string | null>(null);
  const [detailTotalCount, setDetailTotalCount] = useState<number>(0);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [loadingMoreDetail, setLoadingMoreDetail] = useState(false);
  const [galleryModalOpen, setGalleryModalOpen] = useState(false);
  const [sharingAllBusy, setSharingAllBusy] = useState(false);

  // Grid & Multi-select state in detail view
  const [gridColumns, setGridColumns] = useState(5);
  const [focusedAssetIdx, setFocusedAssetIdx] = useState<number>(0);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const gridLayoutMode = useAppStore((s) => s.gridLayoutMode);
  const toggleGridLayoutMode = useAppStore((s) => s.toggleGridLayoutMode);

  // Inline Delete Confirmation State
  const [confirmingDeleteId, setConfirmingDeleteId] = useState<number | null>(null);
  const activeCollectionIdRef = useRef<number | null>(null);

  // Create / Edit Collection Modal State
  const [createOpen, setCreateOpen] = useState(false);
  const [editingCollection, setEditingCollection] = useState<CollectionOut | null>(null);
  const [newKind, setNewKind] = useState<'manual' | 'smart'>('manual');
  const [newName, setNewName] = useState('');
  const [newDesc, setNewDesc] = useState('');
  const [smartMatch, setSmartMatch] = useState<'all' | 'any'>('all');
  const [smartRules, setSmartRules] = useState<EditableRule[]>([createDefaultRule()]);
  const [submitting, setSubmitting] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);
  const [facets, setFacets] = useState<SearchFacetsResponse | null>(null);
  const [activeSuggestionRuleIdx, setActiveSuggestionRuleIdx] = useState<number | null>(null);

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

  useEffect(() => {
    if (!createOpen || newKind !== 'smart' || facets) return;
    let cancelled = false;
    apiClient
      .getSearchFacets()
      .then((res) => {
        if (!cancelled) setFacets(res);
      })
      .catch(() => {
        // graceful fallback to free-text input when facets unavailable
      });
    return () => {
      cancelled = true;
    };
  }, [createOpen, newKind, facets]);

  const openCollection = useCallback(async (col: CollectionOut) => {
    activeCollectionIdRef.current = col.id;
    setSelectedCollection(col);
    setConfirmingDeleteId(null);
    setFocusedAssetIdx(0);
    setSelectedIds(new Set());
    setDetailAssets([]);
    setDetailNextCursor(null);
    setDetailTotalCount(col.asset_count);
    setLoadingDetail(true);
    try {
      const res = await apiClient.getCollectionAssets(col.id, { limit: 120 });
      if (activeCollectionIdRef.current !== col.id) return;
      const items = res.items ?? [];
      setDetailAssets(items);
      setDetailNextCursor(res.next_cursor ?? null);
      setDetailTotalCount(res.total_count ?? items.length);
    } catch {
      if (activeCollectionIdRef.current !== col.id) return;
      setDetailAssets([]);
      setDetailNextCursor(null);
      setDetailTotalCount(0);
    } finally {
      if (activeCollectionIdRef.current === col.id) {
        setLoadingDetail(false);
      }
    }
  }, []);

  const loadMoreDetailAssets = useCallback(async () => {
    if (!selectedCollection || !detailNextCursor || loadingMoreDetail) return;
    const colId = selectedCollection.id;
    setLoadingMoreDetail(true);
    try {
      const res = await apiClient.getCollectionAssets(colId, {
        cursor: detailNextCursor,
        limit: 120,
      });
      if (activeCollectionIdRef.current !== colId) return;
      const incoming = res.items ?? [];
      setDetailAssets((prev) => {
        const seen = new Set(prev.map((a) => a.id));
        const unique = incoming.filter((a) => !seen.has(a.id));
        return [...prev, ...unique];
      });
      setDetailNextCursor(res.next_cursor ?? null);
      if (typeof res.total_count === 'number') {
        setDetailTotalCount(res.total_count);
      }
    } catch {
      // keep existing items loaded
    } finally {
      if (activeCollectionIdRef.current === colId) {
        setLoadingMoreDetail(false);
      }
    }
  }, [selectedCollection, detailNextCursor, loadingMoreDetail]);

  // Clamp focused index if detailAssets shrinks
  useEffect(() => {
    setFocusedAssetIdx((prev) => {
      if (detailAssets.length === 0) return 0;
      return Math.min(prev, detailAssets.length - 1);
    });
  }, [detailAssets.length]);

  const applyDetailAssetsPatch = useCallback(
    (assetIds: number[], patch: { rating?: number; flag?: AssetFlag }) => {
      const idSet = new Set(assetIds);
      setDetailAssets((prev) =>
        prev.map((item) =>
          idSet.has(item.id)
            ? {
                ...item,
                rating: patch.rating !== undefined ? patch.rating : item.rating,
                flag: patch.flag !== undefined ? patch.flag : item.flag,
              }
            : item,
        ),
      );
    },
    [],
  );

  const bumpDetailAssetsEditRev = useCallback((assetIds: number[]) => {
    const idSet = new Set(assetIds);
    setDetailAssets((prev) =>
      prev.map((item) =>
        idSet.has(item.id)
          ? { ...item, edit_proxy_rev: (item.edit_proxy_rev ?? 0) + 1 }
          : item,
      ),
    );
  }, []);

  // Cross-view Vim / Arrow keyboard navigation + Batch Rating/Flagging + Ctrl+A in Collection Detail Grid
  useEffect(() => {
    if (!selectedCollection || createOpen || galleryModalOpen || detailAssets.length === 0) return;

    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (isEditableElement(e.target) || isEditableElement(document.activeElement)) return;
      if (hasBlockingDialogOpen()) return;

      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'a') {
        e.preventDefault();
        setSelectedIds(new Set(detailAssets.map((a) => a.id)));
        return;
      }

      if (e.metaKey || e.ctrlKey || e.altKey) return;

      const cols = Math.max(1, gridColumns);
      const maxIdx = detailAssets.length - 1;

      if (e.key === 'Escape' && selectedIds.size > 0) {
        e.preventDefault();
        setSelectedIds(new Set());
        return;
      }

      if (selectedIds.size > 0) {
        const ids = Array.from(selectedIds);
        if (e.key >= '0' && e.key <= '5') {
          e.preventDefault();
          const rating = Number(e.key);
          applyDetailAssetsPatch(ids, { rating });
          void apiClient.batchPatchAssets({ asset_ids: ids, rating }).catch(() => {});
          return;
        }
        if (e.key === 'p' || e.key === 'x' || e.key === 'u') {
          e.preventDefault();
          const flag: AssetFlag = e.key === 'p' ? 'pick' : e.key === 'x' ? 'reject' : 'none';
          applyDetailAssetsPatch(ids, { flag });
          void apiClient.batchPatchAssets({ asset_ids: ids, flag }).catch(() => {});
          return;
        }
      }

      if (e.key === 'l' || e.key === 'ArrowRight') {
        e.preventDefault();
        setFocusedAssetIdx((idx) => Math.min(maxIdx, idx + 1));
      } else if (e.key === 'h' || e.key === 'ArrowLeft') {
        e.preventDefault();
        setFocusedAssetIdx((idx) => Math.max(0, idx - 1));
      } else if (e.key === 'j' || e.key === 'ArrowDown') {
        e.preventDefault();
        setFocusedAssetIdx((idx) => Math.min(maxIdx, idx + cols));
      } else if (e.key === 'k' || e.key === 'ArrowUp') {
        e.preventDefault();
        setFocusedAssetIdx((idx) => Math.max(0, idx - cols));
      } else if (e.key === 'Enter') {
        e.preventDefault();
        const safeIdx = Math.max(0, Math.min(focusedAssetIdx, maxIdx));
        onOpenLoupeWithAssets(detailAssets, safeIdx);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [
    selectedCollection,
    createOpen,
    galleryModalOpen,
    detailAssets,
    focusedAssetIdx,
    gridColumns,
    selectedIds,
    onOpenLoupeWithAssets,
    applyDetailAssetsPatch,
  ]);

  // Auto-load next page when keyboard focus advances near the end of loaded assets
  useEffect(() => {
    if (
      selectedCollection &&
      detailNextCursor &&
      !loadingMoreDetail &&
      detailAssets.length > 0 &&
      focusedAssetIdx > 0 &&
      focusedAssetIdx >= detailAssets.length - 6
    ) {
      void loadMoreDetailAssets();
    }
  }, [
    selectedCollection,
    detailNextCursor,
    loadingMoreDetail,
    detailAssets.length,
    focusedAssetIdx,
    loadMoreDetailAssets,
  ]);

  const handleShareFullCollection = useCallback(async () => {
    if (!selectedCollection || !onShareAssets || sharingAllBusy) return;
    setSharingAllBusy(true);
    try {
      const res = await apiClient.getAssetIds({ collection_id: selectedCollection.id });
      if (res && Array.isArray(res.asset_ids) && res.asset_ids.length > 0) {
        onShareAssets(res.asset_ids, selectedCollection.name);
        return;
      }
    } catch {
      // graceful fallback to loaded page IDs
    } finally {
      setSharingAllBusy(false);
    }
    if (detailAssets.length > 0) {
      onShareAssets(
        detailAssets.map((a) => a.id),
        selectedCollection.name,
      );
    }
  }, [selectedCollection, onShareAssets, sharingAllBusy, detailAssets]);

  const openCreateModal = () => {
    setEditingCollection(null);
    setNewKind('manual');
    setNewName('');
    setNewDesc('');
    setSmartMatch('all');
    setSmartRules([createDefaultRule()]);
    setModalError(null);
    setActiveSuggestionRuleIdx(null);
    setCreateOpen(true);
  };

  const openEditSmartModal = (col: CollectionOut) => {
    const parsed = parseSmartQueryAst(col.smart_query_json);
    setEditingCollection(col);
    setNewKind('smart');
    setNewName(col.name);
    setNewDesc(col.description ?? '');
    setSmartMatch(parsed.match);
    setSmartRules(parsed.rules);
    setModalError(null);
    setActiveSuggestionRuleIdx(null);
    setCreateOpen(true);
  };

  const closeModal = () => {
    setCreateOpen(false);
    setEditingCollection(null);
    setModalError(null);
    setActiveSuggestionRuleIdx(null);
  };

  const buildSmartAstPayload = (): SmartQueryAst => ({
    match: smartMatch,
    rules: smartRules.map((r) => {
      const meta = RULE_FIELDS.find((f) => f.value === r.field);
      let coercedValue: SmartRule['value'] = r.value;
      if (meta?.type === 'number') {
        coercedValue = Number(r.value);
      } else if (meta?.type === 'boolean') {
        coercedValue =
          typeof r.value === 'boolean' ? r.value : String(r.value).toLowerCase() === 'true';
      }
      return {
        field: r.field as SmartRuleField,
        op: r.op,
        value: coercedValue,
      };
    }),
  });

  const handleCreateOrEditSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = newName.trim();
    if (!name) return;
    setSubmitting(true);
    setModalError(null);
    try {
      if (editingCollection) {
        const updated = await apiClient.updateCollection(editingCollection.id, {
          name,
          description: newDesc.trim() || undefined,
          smart_query_json: buildSmartAstPayload(),
        });
        setCollections((prev) => prev.map((c) => (c.id === updated.id ? updated : c)));
        closeModal();
        if (selectedCollection?.id === updated.id) {
          void openCollection(updated);
        }
      } else {
        const payload =
          newKind === 'smart'
            ? {
                name,
                description: newDesc.trim() || undefined,
                kind: 'smart' as const,
                smart_query_json: buildSmartAstPayload(),
              }
            : {
                name,
                description: newDesc.trim() || undefined,
                kind: 'manual' as const,
              };

        const created = await apiClient.createCollection(payload);
        setCollections((prev) => [created, ...prev]);
        closeModal();
        setNewName('');
        setNewDesc('');
        setSmartRules([createDefaultRule()]);
        setSmartMatch('all');
      }
    } catch (err) {
      setModalError(`Could not save collection: ${String(err)}`);
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteCollection = async (id: number) => {
    await apiClient.deleteCollection(id);
    setConfirmingDeleteId(null);
    setCollections((prev) => prev.filter((c) => c.id !== id));
    if (selectedCollection?.id === id) {
      activeCollectionIdRef.current = null;
      setSelectedCollection(null);
      setDetailAssets([]);
      setDetailNextCursor(null);
      setDetailTotalCount(0);
      setSelectedIds(new Set());
    }
  };

  const handleRemoveItem = async (assetId: number) => {
    if (!selectedCollection) return;
    await apiClient.removeCollectionItem(selectedCollection.id, assetId);
    setDetailAssets((prev) => prev.filter((a) => a.id !== assetId));
    setSelectedIds((prev) => {
      if (!prev.has(assetId)) return prev;
      const next = new Set(prev);
      next.delete(assetId);
      return next;
    });
    setDetailTotalCount((prev) => Math.max(0, prev - 1));
    setCollections((prev) =>
      prev.map((c) =>
        c.id === selectedCollection.id ? { ...c, asset_count: Math.max(0, c.asset_count - 1) } : c,
      ),
    );
  };

  const manualCollections = collections.filter((c) => c.kind === 'manual');
  const visible = collections.filter((c) => (kindFilter === 'all' ? true : c.kind === kindFilter));

  const renderCreateEditModal = () => {
    const isEditing = Boolean(editingCollection);

    return (
      <Dialog
        open={createOpen}
        onClose={closeModal}
        ariaLabel={isEditing ? 'Edit Smart Collection' : 'New Collection'}
        className="w-full max-w-xl border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-2xl mm-radius overflow-hidden mm-text-xs"
      >
        <form onSubmit={(e) => void handleCreateOrEditSubmit(e)}>
          <div className="px-4 py-3 border-b border-[var(--mm-border)] flex items-center justify-between">
            <div className="flex items-center gap-2 mm-text-base font-semibold">
              <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
              <span>{isEditing ? 'Edit Smart Collection' : 'New Collection'}</span>
            </div>
            <button
              type="button"
              onClick={closeModal}
              aria-label="Close modal"
              className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]"
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <div className="p-4 space-y-4 max-h-[75vh] overflow-y-auto">
            {/* Kind Switcher (Create only) */}
            {!isEditing && (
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
            )}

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
                    <span className="mm-text-xs text-[var(--mm-fg-muted)]">Match</span>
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
                    className="inline-flex items-center gap-1 px-2 py-1 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] mm-radius"
                  >
                    <Plus className="w-3 h-3" />
                    <span>Add Rule</span>
                  </button>
                </div>

                <div className="space-y-2">
                  {smartRules.map((rule, idx) => {
                    const fieldMeta =
                      RULE_FIELDS.find((f) => f.value === rule.field) ?? RULE_FIELDS[0]!;
                    const facetSuggestions = getFacetSuggestions(facets, fieldMeta.facetKey);
                    const datalistId = `smart-rule-datalist-${idx}`;
                    const currentValStr = String(rule.value ?? '');
                    const filteredSuggestions =
                      facetSuggestions.length > 0
                        ? facetSuggestions
                            .filter(
                              (opt) =>
                                !currentValStr.trim() ||
                                opt.value
                                  .toLowerCase()
                                  .includes(currentValStr.trim().toLowerCase()),
                            )
                            .slice(0, 12)
                        : [];

                    return (
                      <div key={idx} className="flex items-center gap-1.5">
                        <select
                          aria-label={`Rule ${idx + 1} field`}
                          value={rule.field}
                          onChange={(e) => {
                            const nextField = e.target.value as ExtendedRuleField;
                            const nextMeta =
                              RULE_FIELDS.find((f) => f.value === nextField) ?? RULE_FIELDS[0]!;
                            const defaultVal =
                              nextMeta.defaultValue !== undefined
                                ? nextMeta.defaultValue
                                : nextMeta.type === 'number'
                                  ? nextField === 'year'
                                    ? 2024
                                    : 4
                                  : nextMeta.type === 'boolean'
                                    ? true
                                    : (nextMeta.options?.[0]?.value ?? '');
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
                          className="w-40 px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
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

                        {fieldMeta.type === 'boolean' && fieldMeta.options ? (
                          <select
                            aria-label={`Rule ${idx + 1} value`}
                            value={String(Boolean(rule.value))}
                            onChange={(e) =>
                              setSmartRules((prev) =>
                                prev.map((r, i) =>
                                  i === idx ? { ...r, value: e.target.value === 'true' } : r,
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
                        ) : fieldMeta.type === 'select' && fieldMeta.options ? (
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
                        ) : fieldMeta.type === 'number' ? (
                          <input
                            type="number"
                            min={fieldMeta.min}
                            max={fieldMeta.max}
                            step={fieldMeta.step ?? 1}
                            aria-label={`Rule ${idx + 1} value`}
                            value={String(rule.value)}
                            onChange={(e) =>
                              setSmartRules((prev) =>
                                prev.map((r, i) =>
                                  i === idx ? { ...r, value: Number(e.target.value) } : r,
                                ),
                              )
                            }
                            placeholder="Value"
                            className="flex-1 px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius"
                          />
                        ) : (
                          <div className="relative flex-1 min-w-0">
                            <input
                              type="text"
                              list={facetSuggestions.length > 0 ? datalistId : undefined}
                              aria-label={`Rule ${idx + 1} value`}
                              value={currentValStr}
                              onFocus={() => {
                                if (facetSuggestions.length > 0) {
                                  setActiveSuggestionRuleIdx(idx);
                                }
                              }}
                              onBlur={() => {
                                setTimeout(() => {
                                  setActiveSuggestionRuleIdx((cur) => (cur === idx ? null : cur));
                                }, 120);
                              }}
                              onChange={(e) =>
                                setSmartRules((prev) =>
                                  prev.map((r, i) =>
                                    i === idx ? { ...r, value: e.target.value } : r,
                                  ),
                                )
                              }
                              placeholder={
                                facetSuggestions.length > 0
                                  ? `Type or pick ${fieldMeta.label.toLowerCase()}…`
                                  : 'Value'
                              }
                              className="w-full px-2 py-1 bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                            />
                            {facetSuggestions.length > 0 && (
                              <datalist id={datalistId} data-testid={`rule-datalist-${idx}`}>
                                {facetSuggestions.map((opt) => (
                                  <option key={opt.value} value={opt.value}>
                                    {opt.label}
                                  </option>
                                ))}
                              </datalist>
                            )}
                            {activeSuggestionRuleIdx === idx && filteredSuggestions.length > 0 && (
                              <div
                                role="listbox"
                                aria-label={`${fieldMeta.label} suggestions`}
                                data-testid={`rule-facet-suggestions-${idx}`}
                                className="absolute left-0 right-0 top-full mt-1 z-30 max-h-40 overflow-y-auto border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] shadow-lg mm-radius py-0.5"
                              >
                                {filteredSuggestions.map((opt) => (
                                  <button
                                    key={opt.value}
                                    type="button"
                                    role="option"
                                    aria-selected={currentValStr === opt.value}
                                    onMouseDown={(e) => {
                                      e.preventDefault();
                                      setSmartRules((prev) =>
                                        prev.map((r, i) =>
                                          i === idx ? { ...r, value: opt.value } : r,
                                        ),
                                      );
                                      setActiveSuggestionRuleIdx(null);
                                    }}
                                    className="w-full text-left px-2.5 py-1 mm-text-xs hover:bg-[var(--mm-accent)]/20 hover:text-[var(--mm-accent)] truncate"
                                  >
                                    {opt.label}
                                  </button>
                                ))}
                              </div>
                            )}
                          </div>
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

            {modalError && (
              <div className="p-2 border border-[var(--mm-danger)]/50 bg-[var(--mm-danger)]/12 text-[var(--mm-danger)] mm-radius">
                {modalError}
              </div>
            )}
          </div>

          <div className="px-4 py-3 border-t border-[var(--mm-border)] bg-[var(--mm-bg)]/50 flex justify-end gap-2">
            <button
              type="button"
              onClick={closeModal}
              className="px-3 py-1.5 border border-[var(--mm-border)] mm-radius text-[var(--mm-fg-muted)]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || !newName.trim()}
              className="px-3.5 py-1.5 font-medium bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] mm-radius disabled:opacity-40"
            >
              {isEditing
                ? submitting
                  ? 'Saving…'
                  : 'Save Changes'
                : submitting
                  ? 'Creating…'
                  : 'Create Collection'}
            </button>
          </div>
        </form>
      </Dialog>
    );
  };

  if (selectedCollection) {
    const remainingCount = Math.max(0, detailTotalCount - detailAssets.length);
    const isConfirmingDelete = confirmingDeleteId === selectedCollection.id;

    return (
      <div className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]">
        <header className="shrink-0 h-11 px-4 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => {
                activeCollectionIdRef.current = null;
                setSelectedCollection(null);
                setConfirmingDeleteId(null);
                setSelectedIds(new Set());
              }}
              className="flex items-center gap-1 px-2 py-1 mm-text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] mm-radius"
            >
              <ArrowLeft className="w-3.5 h-3.5" />
              <span>Collections</span>
            </button>
            <h1 className="mm-text-base font-semibold truncate">{selectedCollection.name}</h1>
            <span className="px-1.5 py-0.5 text-[0.6875rem] font-medium rounded border border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-accent)]">
              {formatCollectionKind(selectedCollection.kind)}
            </span>
            <span
              data-testid="collection-detail-count"
              className="font-mono-tabular mm-text-xs text-[var(--mm-fg-muted)] shrink-0"
            >
              {detailTotalCount > detailAssets.length
                ? `${detailAssets.length.toLocaleString()} of ${detailTotalCount.toLocaleString()} photos`
                : `${detailAssets.length.toLocaleString()} photos`}
            </span>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={toggleGridLayoutMode}
              aria-label="Toggle collection grid layout"
              title="Toggle Justified / Square layout (V)"
              className="p-1.5 border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
            >
              {gridLayoutMode === 'justified' ? (
                <Rows3 className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
              ) : (
                <LayoutGrid className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
              )}
            </button>

            {selectedCollection.kind === 'smart' && (
              <button
                type="button"
                data-testid="collection-edit-rules-btn"
                onClick={() => openEditSmartModal(selectedCollection)}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius"
              >
                <Pencil className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                <span>Edit Rules</span>
              </button>
            )}

            {onShareAssets && detailAssets.length > 0 && (
              <button
                type="button"
                data-testid="collection-share-btn"
                disabled={sharingAllBusy}
                onClick={() => void handleShareFullCollection()}
                className="inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] hover:opacity-90 mm-radius disabled:opacity-50"
              >
                <Share2 className="w-3.5 h-3.5" />
                <span>{sharingAllBusy ? 'Loading…' : 'Share'}</span>
              </button>
            )}

            <button
              type="button"
              data-testid="collection-export-gallery-btn"
              onClick={() => setGalleryModalOpen(true)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 mm-text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22 mm-radius"
            >
              <Globe className="w-3.5 h-3.5" />
              <span>Export Web Gallery</span>
            </button>

            {isConfirmingDelete ? (
              <div
                className="inline-flex items-center gap-1.5"
                data-testid="collection-delete-confirm-bar"
              >
                <button
                  type="button"
                  data-testid="collection-confirm-delete-btn"
                  onClick={() => void handleDeleteCollection(selectedCollection.id)}
                  className="inline-flex items-center gap-1 px-2.5 py-1 mm-text-xs font-medium bg-[var(--mm-danger)] text-[var(--mm-danger-fg)] hover:opacity-90 mm-radius"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                  <span>Confirm Delete</span>
                </button>
                <button
                  type="button"
                  data-testid="collection-cancel-delete-btn"
                  onClick={() => setConfirmingDeleteId(null)}
                  className="px-2 py-1 mm-text-xs border border-[var(--mm-border)] text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)] mm-radius"
                >
                  Cancel
                </button>
              </div>
            ) : (
              <button
                type="button"
                data-testid="collection-delete-btn"
                onClick={() => setConfirmingDeleteId(selectedCollection.id)}
                className="inline-flex items-center gap-1 px-2.5 py-1 mm-text-xs border border-[var(--mm-danger)]/50 text-[var(--mm-danger)] hover:bg-[var(--mm-danger)]/12 mm-radius"
              >
                <Trash2 className="w-3.5 h-3.5" />
                <span>Delete</span>
              </button>
            )}
          </div>
        </header>

        <div className="flex-1 flex flex-col min-h-0 relative">
          {loadingDetail ? (
            <div className="mm-text-xs text-[var(--mm-fg-muted)] py-8 text-center">
              Loading collection photos…
            </div>
          ) : detailAssets.length === 0 ? (
            <div className="text-center py-12 mm-text-xs text-[var(--mm-fg-muted)]">
              No photos in this collection yet.
            </div>
          ) : (
            <VirtualizedPhotoGrid
              assets={detailAssets}
              selectedIndex={focusedAssetIdx}
              selectedIds={selectedIds}
              onSelectIndex={setFocusedAssetIdx}
              onOpenAsset={(idx) => {
                setFocusedAssetIdx(idx);
                onOpenLoupeWithAssets(detailAssets, idx);
              }}
              onSelectedIdsChange={setSelectedIds}
              columns={gridColumns}
              onColumnsChange={setGridColumns}
              groupByDay={false}
              selectionResetKey={String(selectedCollection.id)}
              hasMore={false}
              loadingMore={loadingMoreDetail}
              scrollerTestId="collection-detail-grid"
              tileTestIdPrefix="collection-asset-tile"
              selectTestIdPrefix="collection-tile-select"
              starTestIdPrefix="collection-tile-stars"
              renderTileExtraActions={
                selectedCollection.kind === 'manual'
                  ? (asset) => (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleRemoveItem(asset.id);
                        }}
                        title="Remove from collection"
                        aria-label={`Remove ${asset.filename} from collection`}
                        className="p-1 rounded bg-black/75 text-white opacity-0 group-hover:opacity-100 transition-opacity"
                      >
                        <X className="w-3 h-3" />
                      </button>
                    )
                  : undefined
              }
              footerSlot={
                detailNextCursor ? (
                  <div className="flex justify-center pt-4 pb-6">
                    <button
                      type="button"
                      data-testid="collection-load-more-btn"
                      disabled={loadingMoreDetail}
                      onClick={() => void loadMoreDetailAssets()}
                      className="px-4 py-1.5 mm-text-xs font-medium border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                    >
                      {loadingMoreDetail
                        ? 'Loading more photos…'
                        : remainingCount > 0
                          ? `Load More (${remainingCount.toLocaleString()} remaining)`
                          : 'Load More'}
                    </button>
                  </div>
                ) : null
              }
            />
          )}

          <BatchDevelopBar
            assets={detailAssets}
            selectedIds={selectedIds}
            totalMatchingCount={detailTotalCount}
            sourceContext="collections"
            onSelectAllLoaded={() => setSelectedIds(new Set(detailAssets.map((a) => a.id)))}
            onClearSelection={() => setSelectedIds(new Set())}
            onAssetsPatched={applyDetailAssetsPatch}
            onAssetsEdited={bumpDetailAssetsEditRev}
            manualCollections={manualCollections}
            onShareAssets={onShareAssets}
            onShareAllMatching={onShareAssets ? handleShareFullCollection : undefined}
            onCompareAssets={onCompareAssets}
            onDeleteAssets={
              onDeleteAssets
                ? (chosen) =>
                    onDeleteAssets({
                      kind: 'selection',
                      assetIds: chosen.map((a) => a.id),
                      loadedAssets: chosen,
                    })
                : undefined
            }
          />
        </div>

        <StaticGalleryModal
          open={galleryModalOpen}
          collection={selectedCollection}
          onClose={() => setGalleryModalOpen(false)}
        />

        {renderCreateEditModal()}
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
            <h1 className="mm-text-base font-semibold">Collections</h1>
          </div>
          <div className="flex items-center gap-1">
            {(['all', 'manual', 'smart'] as const).map((k) => (
              <button
                key={k}
                type="button"
                onClick={() => setKindFilter(k)}
                className={`px-2 py-0.5 mm-text-xs capitalize mm-radius border ${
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
          onClick={openCreateModal}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 mm-text-xs font-medium bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] hover:opacity-90 mm-radius"
        >
          <Plus className="w-3.5 h-3.5" />
          <span>New Collection</span>
        </button>
      </header>

      <div className="flex-1 overflow-y-auto p-4">
        {loading ? (
          <div className="mm-text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading collections…
          </div>
        ) : visible.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-3">
            <p className="mm-text-base font-medium">No collections yet</p>
            <p className="mm-text-xs text-[var(--mm-fg-muted)]">
              Group photos manually or create a Smart Collection that updates automatically from
              your rules.
            </p>
            <button
              type="button"
              onClick={openCreateModal}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 mm-text-xs font-medium bg-[var(--mm-accent)] text-[var(--mm-accent-fg)] mm-radius"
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
                      <div key={slot} className="w-full h-full bg-[var(--mm-bg-elevated)]/60" />
                    );
                  })}
                </div>

                <div className="p-3 flex items-start justify-between gap-2">
                  <div className="min-w-0">
                    <div className="flex items-center gap-1.5">
                      <h2 className="mm-text-sm font-semibold truncate">{col.name}</h2>
                      <span
                        className={`px-1.5 py-0.5 text-[0.6875rem] font-mono-tabular uppercase rounded border shrink-0 ${
                          col.kind === 'smart'
                            ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                            : 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]'
                        }`}
                      >
                        {col.kind === 'smart' ? 'SMART' : 'MANUAL'}
                      </span>
                    </div>
                    {col.description && (
                      <p className="mm-text-xs text-[var(--mm-fg-muted)] truncate mt-0.5">
                        {col.description}
                      </p>
                    )}
                    <div className="font-mono-tabular mm-text-xs text-[var(--mm-fg-muted)] mt-1">
                      {col.asset_count.toLocaleString()} photos
                    </div>
                  </div>

                  {col.kind === 'smart' && (
                    <button
                      type="button"
                      aria-label={`Edit rules for ${col.name}`}
                      title="Edit Rules"
                      onClick={(e) => {
                        e.stopPropagation();
                        openEditSmartModal(col);
                      }}
                      className="p-1 text-[var(--mm-fg-muted)] hover:text-[var(--mm-accent)] shrink-0"
                    >
                      <Pencil className="w-3.5 h-3.5" />
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {renderCreateEditModal()}
    </div>
  );
}
