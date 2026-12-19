import { useCallback, useEffect, useState } from 'react';
import {
  Check,
  Cloud,
  Copy,
  Crown,
  ExternalLink,
  EyeOff,
  RefreshCw,
  ShieldCheck,
  Slash,
  Sparkles,
  Users,
  Wand2,
  ZoomIn,
} from 'lucide-react';
import { apiClient } from '../api/client';
import type {
  AssetSummary,
  AssetVariantOut,
  DuplicateFilterType,
  DuplicateGroupMemberOut,
  DuplicateGroupOut,
  DuplicateGroupType,
  DuplicateResolveAction,
  FaceDetectionOut,
} from '../api/types';
import { BeforeAfterSlider } from '../components/BeforeAfterSlider';
import {
  type CloudApprovalLaunch,
  CloudApprovalModal,
} from '../components/CloudApprovalModal';
import { FacesZoomStrip } from '../components/FacesZoomStrip';
import { formatCloudModelName } from '../utils/labels';

interface DuplicatesViewProps {
  onOpenLoupeWithAssets?: (list: AssetSummary[], index: number) => void;
  onOpenCloudApproval?: (launch: CloudApprovalLaunch) => void;
}

function formatBytes(bytes?: number | null): string {
  if (bytes === undefined || bytes === null || !Number.isFinite(bytes)) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function formatSharpness(score?: number | null): { label: string; tone: string } | null {
  if (score === undefined || score === null || !Number.isFinite(score)) return null;
  if (score >= 0.75) {
    return {
      label: `Sharp (${score.toFixed(2)})`,
      tone: 'border-[var(--mm-success)]/45 bg-[var(--mm-success)]/12 text-[var(--mm-success)]',
    };
  }
  if (score >= 0.45) {
    return {
      label: `Moderate (${score.toFixed(2)})`,
      tone: 'border-[var(--mm-border)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)]',
    };
  }
  return {
    label: `Soft (${score.toFixed(2)})`,
    tone: 'border-[var(--mm-warning)]/45 bg-[var(--mm-warning)]/12 text-[var(--mm-warning)]',
  };
}

function formatGroupTypeLabel(groupType: DuplicateGroupType): string {
  switch (groupType) {
    case 'exact':
      return 'Exact Copies';
    case 'near':
      return 'Near Duplicates';
    case 'mixed':
      return 'Exact & Near Copies';
  }
}

function defaultSelectedIdsForGroup(group: DuplicateGroupOut): number[] {
  const recommended = group.recommended_best_id;
  const ids = group.members.map((m) => m.id);
  if (ids.length <= 6) return ids;
  const picked: number[] = [];
  if (ids.includes(recommended)) picked.push(recommended);
  for (const id of ids) {
    if (picked.length >= 6) break;
    if (!picked.includes(id)) picked.push(id);
  }
  return picked;
}

export function DuplicatesView({
  onOpenLoupeWithAssets,
  onOpenCloudApproval,
}: DuplicatesViewProps = {}) {
  const [filterType, setFilterType] = useState<DuplicateFilterType>('all');
  const [groups, setGroups] = useState<DuplicateGroupOut[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [scanning, setScanning] = useState(false);
  const [busyGroupKey, setBusyGroupKey] = useState<string | null>(null);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  // Per-group interactive state: selected member IDs for synthesis, base framing ID, optional guidance
  const [selectedByGroup, setSelectedByGroup] = useState<Record<string, number[]>>({});
  const [baseByGroup, setBaseByGroup] = useState<Record<string, number>>({});
  const [guidanceByGroup, setGuidanceByGroup] = useState<Record<string, string>>({});
  const [facesStripOpenByGroup, setFacesStripOpenByGroup] = useState<Record<string, boolean>>({});
  const [facesByAsset, setFacesByAsset] = useState<Record<number, FaceDetectionOut[]>>({});
  const [loadingFacesAssetIds, setLoadingFacesAssetIds] = useState<Record<number, boolean>>({});

  // Standalone fallback modal when rendered without App-level onOpenCloudApproval
  const [localCloudLaunch, setLocalCloudLaunch] = useState<CloudApprovalLaunch | null>(null);

  const fetchGroups = useCallback(async (type: DuplicateFilterType) => {
    setLoading(true);
    setErrorMessage(null);
    try {
      const res = await apiClient.getDuplicateGroups({ type, limit: 30, offset: 0 });
      const loaded = res.items ?? [];
      setGroups(loaded);
      setTotalCount(res.total_count ?? loaded.length);
      setSelectedByGroup((prev) => {
        const next: Record<string, number[]> = { ...prev };
        for (const g of loaded) {
          if (!next[g.group_key]) {
            next[g.group_key] = defaultSelectedIdsForGroup(g);
          }
        }
        return next;
      });
      setBaseByGroup((prev) => {
        const next: Record<string, number> = { ...prev };
        for (const g of loaded) {
          if (!next[g.group_key]) {
            next[g.group_key] = g.recommended_best_id ?? g.members[0]?.id ?? 0;
          }
        }
        return next;
      });
    } catch (err) {
      setGroups([]);
      setTotalCount(0);
      setErrorMessage(`Could not load similar photos: ${String(err)}`);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void fetchGroups(filterType);
  }, [filterType, fetchGroups]);

  const handleScanForDuplicates = async () => {
    setScanning(true);
    setStatusMessage(null);
    setErrorMessage(null);
    try {
      await apiClient.recomputeBursts({ sync: true });
      await fetchGroups(filterType);
      setStatusMessage('Scan complete — similar and duplicate photo groups are up to date.');
    } catch (err) {
      setErrorMessage(`Scan failed: ${String(err)}`);
    } finally {
      setScanning(false);
    }
  };

  const launchCloudModal = (launch: CloudApprovalLaunch) => {
    if (onOpenCloudApproval) {
      onOpenCloudApproval(launch);
    } else {
      setLocalCloudLaunch(launch);
    }
  };

  const toggleMemberSelected = (group: DuplicateGroupOut, memberId: number) => {
    setSelectedByGroup((prev) => {
      const current = prev[group.group_key] ?? defaultSelectedIdsForGroup(group);
      const exists = current.includes(memberId);
      const nextIds = exists
        ? current.filter((id) => id !== memberId)
        : [...current, memberId];
      return { ...prev, [group.group_key]: nextIds };
    });
  };

  const toggleGroupFacesStrip = (group: DuplicateGroupOut) => {
    const nextOpen = !facesStripOpenByGroup[group.group_key];
    setFacesStripOpenByGroup((prev) => ({ ...prev, [group.group_key]: nextOpen }));
    if (!nextOpen) return;

    const toFetch = group.members.filter(
      (m) => m.face_count > 0 && facesByAsset[m.id] === undefined && !loadingFacesAssetIds[m.id],
    );
    if (toFetch.length === 0) return;

    setLoadingFacesAssetIds((prev) => {
      const next = { ...prev };
      for (const m of toFetch) next[m.id] = true;
      return next;
    });

    for (const member of toFetch) {
      apiClient
        .getAssetFaces(member.id)
        .then((res) => {
          setFacesByAsset((prev) => ({ ...prev, [member.id]: res.faces ?? [] }));
        })
        .catch(() => {
          setFacesByAsset((prev) => ({ ...prev, [member.id]: [] }));
        })
        .finally(() => {
          setLoadingFacesAssetIds((prev) => ({ ...prev, [member.id]: false }));
        });
    }
  };

  const handlePickBest = async (
    group: DuplicateGroupOut,
    bestMember: DuplicateGroupMemberOut,
    labelPrefix = 'Kept',
  ) => {
    setBusyGroupKey(group.group_key);
    setErrorMessage(null);
    try {
      const res = await apiClient.pickBestInDuplicateGroup({
        asset_ids: group.members.map((m) => m.id),
        best_asset_id: bestMember.id,
        hide_others: true,
        mark_pick: true,
      });
      setGroups((prev) => prev.filter((g) => g.group_key !== group.group_key));
      setTotalCount((c) => Math.max(0, c - 1));
      const hiddenCount = res.hidden_asset_ids.length;
      setStatusMessage(
        `${labelPrefix} ${bestMember.filename} as Pick and hid ${hiddenCount} redundant ${
          hiddenCount === 1 ? 'copy' : 'copies'
        } in catalog. Originals on disk remain untouched.`,
      );
    } catch (err) {
      setErrorMessage(`Could not update group: ${String(err)}`);
    } finally {
      setBusyGroupKey(null);
    }
  };

  const handleResolveGroupPairs = async (
    group: DuplicateGroupOut,
    action: DuplicateResolveAction,
  ) => {
    setBusyGroupKey(group.group_key);
    setErrorMessage(null);
    try {
      await Promise.all(
        group.pair_ids.map((pairId) => apiClient.resolveDuplicate(pairId, action)),
      );
      setGroups((prev) => prev.filter((g) => g.group_key !== group.group_key));
      setTotalCount((c) => Math.max(0, c - 1));
      setStatusMessage(
        action === 'keep_both'
          ? 'Kept all photos in this group visible in your catalog.'
          : 'Ignored this group — it will no longer appear in review.',
      );
    } catch (err) {
      setErrorMessage(`Could not update group: ${String(err)}`);
    } finally {
      setBusyGroupKey(null);
    }
  };

  const handleAskAiPickBest = (group: DuplicateGroupOut) => {
    const selectedIds = selectedByGroup[group.group_key] ?? defaultSelectedIdsForGroup(group);
    const chosenAssets =
      selectedIds.length >= 2
        ? group.members.filter((m) => selectedIds.includes(m.id))
        : group.members;
    launchCloudModal({
      operationType: 'cloud_burst_score',
      assets: chosenAssets,
    });
  };

  const handleSynthesizeBest = (group: DuplicateGroupOut) => {
    const selectedIds = selectedByGroup[group.group_key] ?? defaultSelectedIdsForGroup(group);
    const selectedMembers = group.members.filter((m) => selectedIds.includes(m.id));
    if (selectedMembers.length < 2 || selectedMembers.length > 6) return;

    const currentBase = baseByGroup[group.group_key];
    const effectiveBaseId =
      currentBase && selectedIds.includes(currentBase)
        ? currentBase
        : selectedIds.includes(group.recommended_best_id)
          ? group.recommended_best_id
          : selectedMembers[0]!.id;

    const guidance = (guidanceByGroup[group.group_key] ?? '').trim();

    launchCloudModal({
      operationType: 'cloud_synthesize_best',
      assets: selectedMembers,
      baseAssetId: effectiveBaseId,
      instruction: guidance || undefined,
      syncExecute: true,
      onCompleted: (approval) => {
        if (approval.variant_id && approval.variant_url) {
          const newVariant: AssetVariantOut = {
            id: approval.variant_id,
            asset_id: effectiveBaseId,
            variant_type: 'best_take_synthesis',
            model_id: approval.model_id,
            prompt_text: guidance || null,
            source_asset_ids: selectedMembers.map((m) => m.id),
            is_active: true,
            variant_url: approval.variant_url,
            created_at: new Date().toISOString(),
          };
          setGroups((prev) =>
            prev.map((g) =>
              g.group_key === group.group_key
                ? {
                    ...g,
                    existing_synthesized_variants: [
                      newVariant,
                      ...g.existing_synthesized_variants.filter((v) => v.id !== newVariant.id),
                    ],
                  }
                : g,
            ),
          );
          setStatusMessage(
            'Synthesized Best Photo ready! Compare it side-by-side below before deciding what to keep.',
          );
        }
      },
    });
  };

  const tabs: Array<{ id: DuplicateFilterType; label: string }> = [
    { id: 'all', label: 'All' },
    { id: 'exact', label: 'Exact Copies' },
    { id: 'near', label: 'Near Duplicates' },
  ];

  return (
    <div
      className="flex flex-col h-full w-full bg-[var(--mm-bg)] text-[var(--mm-fg)]"
      data-testid="duplicates-view"
    >
      {/* Header */}
      <header className="shrink-0 min-h-12 px-4 py-2 border-b border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/70 flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-1.5">
            <Copy className="w-4 h-4 text-[var(--mm-accent)]" />
            <h1 className="text-sm font-semibold">Similar &amp; Duplicate Photos</h1>
            <span className="font-mono-tabular text-xs text-[var(--mm-fg-muted)]">
              {totalCount.toLocaleString()} {totalCount === 1 ? 'group' : 'groups'}
            </span>
          </div>

          <div className="flex items-center gap-1" role="tablist" aria-label="Duplicate filter">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={filterType === tab.id}
                onClick={() => setFilterType(tab.id)}
                className={`px-2.5 py-1 text-[11px] font-medium mm-radius border ${
                  filterType === tab.id
                    ? 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/20 text-[var(--mm-accent)]'
                    : 'border-transparent text-[var(--mm-fg-muted)] hover:text-[var(--mm-fg)]'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>

        <button
          type="button"
          disabled={scanning}
          onClick={() => void handleScanForDuplicates()}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${scanning ? 'animate-spin' : ''}`} />
          <span>{scanning ? 'Scanning…' : 'Scan for Duplicates'}</span>
        </button>
      </header>

      {/* Non-Destructive Reassurance Banner */}
      <div className="shrink-0 px-4 py-2 border-b border-[var(--mm-success)]/30 bg-[var(--mm-success)]/10 text-xs text-[var(--mm-success)] flex items-center gap-2">
        <ShieldCheck className="w-4 h-4 shrink-0" />
        <span>
          Originals on disk are never deleted or modified. Choosing a best photo only hides extra
          copies in Mirrormere&apos;s catalog, and synthesized Best Take photos are saved as
          separate versions.
        </span>
      </div>

      {/* Feedback Notices */}
      {statusMessage && (
        <div
          data-testid="duplicates-status-notice"
          className="shrink-0 px-4 py-2 border-b border-[var(--mm-accent)]/35 bg-[var(--mm-accent)]/10 text-xs text-[var(--mm-accent)] flex items-center justify-between gap-2"
        >
          <span>{statusMessage}</span>
          <button
            type="button"
            onClick={() => setStatusMessage(null)}
            className="text-[11px] opacity-80 hover:opacity-100"
          >
            Dismiss
          </button>
        </div>
      )}

      {errorMessage && (
        <div className="shrink-0 px-4 py-2 border-b border-[var(--mm-danger)]/40 bg-[var(--mm-danger)]/12 text-xs text-[var(--mm-danger)]">
          {errorMessage}
        </div>
      )}

      {/* Group Feed */}
      <div className="flex-1 overflow-y-auto p-4 space-y-5">
        {loading ? (
          <div className="text-xs font-mono-tabular text-[var(--mm-fg-muted)] py-10 text-center">
            Loading similar photo groups…
          </div>
        ) : groups.length === 0 ? (
          <div className="max-w-md mx-auto mt-12 p-6 border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/60 mm-radius text-center space-y-3">
            <p className="text-sm font-medium">No similar or duplicate photo groups found</p>
            <p className="text-xs text-[var(--mm-fg-muted)]">
              Click &ldquo;Scan for Duplicates&rdquo; to find exact copies and near-duplicate bursts
              for safe side-by-side comparison and Best Take synthesis.
            </p>
            <button
              type="button"
              disabled={scanning}
              onClick={() => void handleScanForDuplicates()}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium border border-[var(--mm-accent)]/60 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/25 mm-radius"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${scanning ? 'animate-spin' : ''}`} />
              <span>{scanning ? 'Scanning…' : 'Scan for Duplicates'}</span>
            </button>
          </div>
        ) : (
          groups.map((group) => {
            const isBusy = busyGroupKey === group.group_key;
            const selectedIds =
              selectedByGroup[group.group_key] ?? defaultSelectedIdsForGroup(group);
            const selectedCount = selectedIds.length;
            const canSynthesize = selectedCount >= 2 && selectedCount <= 6;
            const currentBaseId =
              baseByGroup[group.group_key] &&
              selectedIds.includes(baseByGroup[group.group_key]!)
                ? baseByGroup[group.group_key]!
                : selectedIds.includes(group.recommended_best_id)
                  ? group.recommended_best_id
                  : (selectedIds[0] ?? group.members[0]?.id ?? 0);
            const guidanceDraft = guidanceByGroup[group.group_key] ?? '';

            const latestVariant = group.existing_synthesized_variants[0] ?? null;
            const variantBaseMember = latestVariant
              ? (group.members.find((m) => m.id === latestVariant.asset_id) ??
                group.members.find((m) => m.id === group.recommended_best_id) ??
                group.members[0] ??
                null)
              : null;
            const variantBaseIndex = variantBaseMember
              ? Math.max(
                  0,
                  group.members.findIndex((m) => m.id === variantBaseMember.id),
                )
              : 0;

            return (
              <article
                key={group.group_key}
                data-testid={`duplicate-group-${group.group_key}`}
                className="border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)]/65 mm-radius overflow-hidden"
              >
                {/* Group Header */}
                <div className="px-3.5 py-2.5 border-b border-[var(--mm-border)]/70 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={`px-2 py-0.5 text-[10px] font-semibold uppercase rounded border ${
                        group.group_type === 'exact'
                          ? 'border-[var(--mm-warning)]/50 bg-[var(--mm-warning)]/15 text-[var(--mm-warning)]'
                          : 'border-[var(--mm-accent)]/50 bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                      }`}
                    >
                      {formatGroupTypeLabel(group.group_type)}
                    </span>
                    <span className="font-mono-tabular text-[11px] font-medium">
                      {group.members.length} photos
                    </span>
                    {group.min_distance !== null && group.min_distance !== undefined && (
                      <span className="text-[11px] text-[var(--mm-fg-muted)]">
                        {group.min_distance === 0
                          ? 'Identical match'
                          : group.min_distance <= 3
                            ? 'Very close match'
                            : 'Similar framing'}
                      </span>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5">
                    {group.members.some((m) => m.face_count > 0) && (
                      <button
                        type="button"
                        aria-pressed={Boolean(facesStripOpenByGroup[group.group_key])}
                        onClick={() => toggleGroupFacesStrip(group)}
                        className={`inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border mm-radius transition-colors ${
                          facesStripOpenByGroup[group.group_key]
                            ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)]/15 text-[var(--mm-accent)]'
                            : 'border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg)] text-[var(--mm-fg)]'
                        }`}
                      >
                        <ZoomIn className="w-3 h-3" />
                        <span>Faces Close-Up</span>
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => void handleResolveGroupPairs(group, 'keep_both')}
                      className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-success)] bg-[var(--mm-bg)] text-[var(--mm-fg)] mm-radius disabled:opacity-50"
                    >
                      <Check className="w-3 h-3 text-[var(--mm-success)]" />
                      <span>Keep All</span>
                    </button>
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => void handleResolveGroupPairs(group, 'ignore_pair')}
                      className="inline-flex items-center gap-1 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-fg-muted)] bg-[var(--mm-bg)] text-[var(--mm-fg-muted)] mm-radius disabled:opacity-50"
                    >
                      <Slash className="w-3 h-3" />
                      <span>Ignore Group</span>
                    </button>
                  </div>
                </div>

                {/* Multi-Photo Side-by-Side Grid */}
                <div className="p-3.5 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-3">
                  {group.members.map((member, memberIdx) => {
                    const isChecked = selectedIds.includes(member.id);
                    const isBase = member.id === currentBaseId && isChecked;
                    const sharpness = formatSharpness(member.sharpness_score);

                    return (
                      <div
                        key={member.id}
                        data-testid={`duplicate-member-${member.id}`}
                        className={`flex flex-col border mm-radius overflow-hidden bg-[var(--mm-bg)]/80 transition-colors ${
                          member.is_recommended
                            ? 'border-[var(--mm-warning)]/60'
                            : isChecked
                              ? 'border-[var(--mm-accent)]/45'
                              : 'border-[var(--mm-border)] opacity-75'
                        }`}
                      >
                        {/* Thumbnail Header with Checkbox + Badges */}
                        <div className="relative aspect-[4/3] bg-[var(--mm-bg)] overflow-hidden group">
                          {member.grid_url || member.micro_url ? (
                            <img
                              src={member.grid_url || member.micro_url || ''}
                              alt={member.filename}
                              onClick={() => onOpenLoupeWithAssets?.(group.members, memberIdx)}
                              className={`w-full h-full object-cover ${
                                onOpenLoupeWithAssets ? 'cursor-pointer' : ''
                              }`}
                            />
                          ) : (
                            <div className="w-full h-full flex items-center justify-center text-[11px] text-[var(--mm-fg-muted)]">
                              No preview
                            </div>
                          )}

                          {/* Include in Best Take Checkbox */}
                          <label
                            className="absolute top-2 left-2 inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-black/75 text-white text-[10px] cursor-pointer select-none border border-white/15"
                            title="Include this photo in AI tools"
                          >
                            <input
                              type="checkbox"
                              checked={isChecked}
                              onChange={() => toggleMemberSelected(group, member.id)}
                              aria-label={`Include ${member.filename} in synthesis`}
                              className="accent-[var(--mm-accent)]"
                            />
                            <span>Select</span>
                          </label>

                          {/* Recommended Best Badge */}
                          {member.is_recommended && (
                            <span
                              title={member.recommended_reason ?? 'Highest quality photo in group'}
                              className="absolute top-2 right-2 inline-flex items-center gap-1 px-2 py-0.5 rounded bg-[var(--mm-warning)] text-[#11121a] text-[10px] font-semibold shadow"
                            >
                              <Crown className="w-3 h-3" />
                              <span>Recommended Best</span>
                            </span>
                          )}

                          {/* Base Framing Pill */}
                          {isBase && canSynthesize && (
                            <span className="absolute bottom-2 left-2 px-1.5 py-0.5 rounded bg-[var(--mm-accent)] text-[#11121a] text-[10px] font-semibold shadow">
                              Base Framing
                            </span>
                          )}
                        </div>

                        {/* Metadata & Quality Pills */}
                        <div className="p-2.5 flex-1 flex flex-col justify-between gap-2 text-xs">
                          <div className="space-y-1.5">
                            <div className="font-medium truncate" title={member.filename}>
                              {member.filename}
                            </div>

                            {member.is_recommended && member.recommended_reason && (
                              <div className="text-[11px] text-[var(--mm-warning)]">
                                {member.recommended_reason}
                              </div>
                            )}

                            {/* Quality Pills */}
                            <div className="flex flex-wrap items-center gap-1 font-mono-tabular text-[10px]">
                              <span className="px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)]">
                                {member.width && member.height
                                  ? `${member.width} × ${member.height}`
                                  : 'Unknown size'}
                              </span>
                              <span className="px-1.5 py-0.5 rounded border border-[var(--mm-border)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg-muted)]">
                                {formatBytes(member.file_size ?? member.byte_size)}
                              </span>
                              {sharpness && (
                                <span className={`px-1.5 py-0.5 rounded border ${sharpness.tone}`}>
                                  {sharpness.label}
                                </span>
                              )}
                              {member.face_count > 0 && (
                                <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/10 text-[var(--mm-accent)]">
                                  <Users className="w-2.5 h-2.5" />
                                  <span>
                                    {member.face_count}{' '}
                                    {member.face_count === 1 ? 'face' : 'faces'}
                                  </span>
                                </span>
                              )}
                            </div>
                          </div>

                          {/* 1-Click Keep This One */}
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void handlePickBest(group, member)}
                            className={`w-full inline-flex items-center justify-center gap-1.5 py-1.5 px-2.5 text-[11px] font-medium mm-radius border transition-colors disabled:opacity-50 ${
                              member.is_recommended
                                ? 'border-[var(--mm-accent)] bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90'
                                : 'border-[var(--mm-accent)]/55 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)] hover:bg-[var(--mm-accent)]/22'
                            }`}
                          >
                            <Check className="w-3.5 h-3.5" />
                            <span>Keep This One</span>
                          </button>
                        </div>

                        {facesStripOpenByGroup[group.group_key] && member.face_count > 0 && (
                          <FacesZoomStrip
                            compact
                            faces={facesByAsset[member.id] ?? []}
                            loading={Boolean(loadingFacesAssetIds[member.id])}
                            onSelectFace={() => onOpenLoupeWithAssets?.(group.members, memberIdx)}
                          />
                        )}
                      </div>
                    );
                  })}
                </div>

                {/* Group Action Bar: Ask Cloud AI + Best Take Synthesis */}
                <div className="px-3.5 py-3 border-t border-[var(--mm-border)]/70 bg-[var(--mm-bg)]/50 space-y-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--mm-fg-muted)]">
                      <span className="font-medium text-[var(--mm-fg)]">
                        {selectedCount} of {group.members.length} photos selected
                      </span>
                      {!canSynthesize && (
                        <span className="text-[var(--mm-warning)]">
                          Select 2–6 photos to combine with Best Take
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        disabled={isBusy || group.members.length < 2}
                        onClick={() => handleAskAiPickBest(group)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius disabled:opacity-45"
                      >
                        <Cloud className="w-3.5 h-3.5 text-[var(--mm-accent)]" />
                        <span>Ask Cloud AI to Pick Best</span>
                      </button>

                      <button
                        type="button"
                        disabled={isBusy || !canSynthesize}
                        onClick={() => handleSynthesizeBest(group)}
                        className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-[var(--mm-accent)] text-[#11121a] hover:opacity-90 disabled:opacity-40 mm-radius"
                      >
                        <Wand2 className="w-3.5 h-3.5" />
                        <span>Synthesize Best Photo (Best Take)</span>
                      </button>
                    </div>
                  </div>

                  {/* Base Framing & Optional Guidance Controls for Best Take */}
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-2 text-xs">
                    <label className="flex items-center gap-2">
                      <span className="text-[11px] text-[var(--mm-fg-muted)] shrink-0">
                        Base framing:
                      </span>
                      <select
                        aria-label={`Base framing for ${group.group_key}`}
                        value={currentBaseId}
                        disabled={!canSynthesize}
                        onChange={(e) =>
                          setBaseByGroup((prev) => ({
                            ...prev,
                            [group.group_key]: Number(e.target.value),
                          }))
                        }
                        className="flex-1 h-7 px-2 text-[11px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] mm-radius disabled:opacity-50"
                      >
                        {group.members
                          .filter((m) => selectedIds.includes(m.id))
                          .map((m) => (
                            <option key={m.id} value={m.id}>
                              {m.filename}
                              {m.is_recommended ? ' (Recommended)' : ''}
                            </option>
                          ))}
                      </select>
                    </label>

                    <input
                      type="text"
                      aria-label={`Best Take guidance for ${group.group_key}`}
                      value={guidanceDraft}
                      onChange={(e) =>
                        setGuidanceByGroup((prev) => ({
                          ...prev,
                          [group.group_key]: e.target.value,
                        }))
                      }
                      placeholder="Optional guidance (e.g., Everyone smiling with eyes open, natural lighting)"
                      className="md:col-span-2 h-7 px-2.5 text-[11px] bg-[var(--mm-bg-elevated)] border border-[var(--mm-border)] focus:border-[var(--mm-accent)] focus:outline-none mm-radius"
                    />
                  </div>
                </div>

                {/* Inline Synthesized Best Photo Preview */}
                {latestVariant && variantBaseMember && (
                  <div
                    data-testid={`synthesized-preview-${group.group_key}`}
                    className="p-4 border-t border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/6 space-y-3"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 text-xs">
                        <Sparkles className="w-4 h-4 text-[var(--mm-accent)]" />
                        <span className="font-semibold">Synthesized Best Photo (Best Take)</span>
                        {latestVariant.model_id && (
                          <span className="px-1.5 py-0.5 text-[10px] rounded border border-[var(--mm-accent)]/40 bg-[var(--mm-accent)]/12 text-[var(--mm-accent)]">
                            {formatCloudModelName(latestVariant.model_id)}
                          </span>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {onOpenLoupeWithAssets && (
                          <button
                            type="button"
                            onClick={() =>
                              onOpenLoupeWithAssets(group.members, variantBaseIndex)
                            }
                            className="inline-flex items-center gap-1.5 px-2.5 py-1 text-[11px] border border-[var(--mm-border)] hover:border-[var(--mm-accent)] bg-[var(--mm-bg-elevated)] text-[var(--mm-fg)] mm-radius"
                          >
                            <ExternalLink className="w-3 h-3" />
                            <span>Open in Viewer</span>
                          </button>
                        )}
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void handlePickBest(
                              group,
                              variantBaseMember,
                              'Kept synthesized photo on',
                            )
                          }
                          className="inline-flex items-center gap-1.5 px-3 py-1 text-[11px] font-medium bg-[var(--mm-success)] text-[#11121a] hover:opacity-90 disabled:opacity-50 mm-radius"
                        >
                          <EyeOff className="w-3 h-3" />
                          <span>Keep Synthesized &amp; Hide Redundant Copies</span>
                        </button>
                      </div>
                    </div>

                    <div className="flex justify-center">
                      <BeforeAfterSlider
                        originalSrc={variantBaseMember.grid_url || variantBaseMember.micro_url || ''}
                        variantSrc={latestVariant.variant_url}
                        alt={variantBaseMember.filename}
                        originalLabel="Base Original"
                        variantLabel="Synthesized Best Photo"
                      />
                    </div>
                  </div>
                )}
              </article>
            );
          })
        )}
      </div>

      {/* Standalone Cloud Approval Modal Fallback */}
      {!onOpenCloudApproval && (
        <CloudApprovalModal
          launch={localCloudLaunch}
          onClose={() => setLocalCloudLaunch(null)}
        />
      )}
    </div>
  );
}
