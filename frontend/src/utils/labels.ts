import type {
  AssetFlag,
  CloudOperationType,
  CloudProvider,
  CollectionKind,
  MediaType,
  SearchMode,
  SpreadTemplate,
  XmpExportMode,
} from '../api/types';

function titleCaseFallback(raw: string): string {
  return raw
    .replace(/[_-]+/g, ' ')
    .trim()
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function formatQualitySharpness(val: string): string {
  switch (val.toLowerCase()) {
    case 'sharp':
      return 'Sharp';
    case 'slightly_soft':
      return 'Slightly Soft';
    case 'motion_blur':
      return 'Motion Blur';
    case 'out_of_focus':
      return 'Out of Focus';
    default:
      return titleCaseFallback(val);
  }
}

export function formatQualityExposure(val: string): string {
  switch (val.toLowerCase()) {
    case 'balanced':
      return 'Balanced';
    case 'underexposed':
      return 'Underexposed';
    case 'overexposed':
      return 'Overexposed';
    case 'high_contrast':
      return 'High Contrast';
    default:
      return titleCaseFallback(val);
  }
}

export function formatQualityFraming(val: string): string {
  switch (val.toLowerCase()) {
    case 'strong':
      return 'Strong';
    case 'adequate':
      return 'Adequate';
    case 'clipped_subject':
      return 'Clipped Subject';
    case 'tilted_horizon':
      return 'Tilted Horizon';
    case 'cluttered':
      return 'Cluttered';
    default:
      return titleCaseFallback(val);
  }
}

export function formatMediaType(val: MediaType | string): string {
  switch (val.toLowerCase()) {
    case 'photo':
      return 'Photo';
    case 'video':
      return 'Video';
    case 'animated':
      return 'Animated';
    case 'live_photo_motion':
      return 'Live Photo';
    default:
      return titleCaseFallback(val);
  }
}

export function formatFlagLabel(val: AssetFlag | string): string {
  switch (val.toLowerCase()) {
    case 'pick':
      return 'Picked';
    case 'reject':
      return 'Rejected';
    case 'none':
      return 'Unflagged';
    default:
      return titleCaseFallback(val);
  }
}

export function formatSearchMode(mode: SearchMode | string): string {
  switch (mode.toLowerCase()) {
    case 'hybrid':
      return 'Smart';
    case 'keyword':
      return 'Keywords';
    case 'semantic':
      return 'Meaning';
    default:
      return titleCaseFallback(mode);
  }
}

export function formatCollectionKind(kind: CollectionKind | string): string {
  switch (kind.toLowerCase()) {
    case 'manual':
      return 'Manual';
    case 'smart':
      return 'Smart';
    case 'trip':
      return 'Trip';
    case 'ai_curated':
      return 'AI Curated';
    default:
      return titleCaseFallback(kind);
  }
}

export function formatSpreadTemplate(template: SpreadTemplate | string): string {
  switch (template.toLowerCase()) {
    case 'cover':
      return 'Cover';
    case 'title':
      return 'Title Page';
    case 'chapter_opener':
      return 'Chapter Opener';
    case '1up_full_bleed':
      return '1-Photo Full Bleed';
    case '2up_asymmetric':
      return '2-Photo Asymmetric';
    case '4up_grid':
      return '4-Photo Grid';
    default:
      return titleCaseFallback(template);
  }
}

export function formatCloudOperation(op: CloudOperationType | string): string {
  switch (op.toLowerCase()) {
    case 'cloud_burst_score':
      return 'Pick Best Burst Shot';
    case 'cloud_edit_propose':
      return 'Suggest Photo Edits';
    case 'cloud_cleanup_nano':
      return 'Remove Distraction';
    case 'cloud_book_curate':
      return 'Curate Photo Book';
    case 'cloud_synthesize_best':
      return 'Synthesize Best Photo (Best Take)';
    case 'cloud_ask':
      return 'Ask Mirrormere (Cloud AI)';
    case 'cloud_vlm_tag':
      return 'Cloud AI Tagging';
    default:
      return titleCaseFallback(op);
  }
}

export function formatCloudProvider(provider: CloudProvider | string | null | undefined): string {
  switch ((provider ?? 'gemini').toLowerCase()) {
    case 'gemini':
      return 'Google Gemini';
    case 'openai_compat':
      return 'OpenAI-Compatible';
    case 'anthropic':
      return 'Anthropic Claude';
    default:
      return titleCaseFallback(String(provider ?? 'Cloud AI'));
  }
}

export function formatCloudModelName(modelId: string): string {
  switch (modelId) {
    case 'gemini-4-neon':
      return 'Gemini 4 Neon';
    case 'gemini-4-carbon':
      return 'Gemini 4 Carbon';
    case 'gemini-3.8-flash':
      return 'Gemini 3.8 Flash';
    case 'gemini-nano-banana-3':
      return 'Nano Banana 3';
    case 'gemini-3-pro-image':
      return 'Gemini 3 Pro Image';
    case 'claude-haiku-4-5':
      return 'Claude Haiku 4.5';
    case 'claude-sonnet-4-6':
      return 'Claude Sonnet 4.6';
    case 'claude-sonnet-4-5':
      return 'Claude Sonnet 4.5';
    case 'claude-opus-4-6':
      return 'Claude Opus 4.6';
    default:
      return modelId;
  }
}

export function formatCloudStatus(status: string): string {
  switch (status.toLowerCase()) {
    case 'succeeded':
    case 'consumed':
      return 'Completed';
    case 'queued':
      return 'Queued';
    case 'running':
      return 'Running';
    case 'blocked_offline':
      return 'Blocked (Offline Mode)';
    case 'blocked_budget':
      return 'Blocked (Budget Limit)';
    case 'blocked_no_key':
      return 'Blocked (No API Key)';
    case 'failed':
      return 'Failed';
    default:
      return titleCaseFallback(status);
  }
}

export function formatProposalTrack(track: string): string {
  switch (track.toLowerCase()) {
    case 'parametric':
      return 'Light & Color Edit';
    case 'generative_cleanup':
      return 'AI Distraction Cleanup';
    default:
      return titleCaseFallback(track);
  }
}

export function formatVariantType(variantType: string): string {
  switch (variantType.toLowerCase()) {
    case 'rendered_export':
      return 'Edited Version';
    case 'generative_cleanup':
      return 'AI Cleanup';
    case 'best_take_synthesis':
      return 'Best Take';
    default:
      return titleCaseFallback(variantType);
  }
}

export function formatProposalStatus(status: string): string {
  switch (status.toLowerCase()) {
    case 'proposed':
      return 'Ready to Review';
    case 'accepted':
      return 'Applied';
    case 'rejected':
      return 'Dismissed';
    default:
      return titleCaseFallback(status);
  }
}

export function formatUndoAction(actionType: string): string {
  switch (actionType.toLowerCase()) {
    case 'merge_people':
      return 'person merge';
    case 'split_person':
      return 'person split';
    case 'assign_face':
      return 'face assignment';
    case 'confirm_face':
      return 'face confirmation';
    case 'confirm_all':
    case 'confirm_all_suggestions':
      return 'confirming all suggestions';
    case 'confirm_suggestions':
      return 'confirming selected suggestions';
    case 'reject_face':
      return 'face rejection';
    case 'reject_suggestions':
      return 'rejecting selected suggestions';
    case 'reject_all_suggestions':
      return 'rejecting all suggestions';
    case 'ignore_face':
      return 'hiding non-face';
    case 'name_cluster':
      return 'naming face group';
    case 'ignore_cluster':
      return 'hiding face group';
    case 'unignore_cluster':
      return 'restoring hidden face group';
    default:
      return titleCaseFallback(actionType).toLowerCase();
  }
}

export function formatThemeSource(source: string): string {
  switch (source.toLowerCase()) {
    case 'omarchy_live':
      return 'Omarchy Desktop Theme (Live)';
    case 'tokyo_night_fallback':
    case 'fallback':
      return 'Built-in Dark Theme';
    case 'dark':
      return 'Dark Theme';
    case 'light':
      return 'Light Theme';
    default:
      return titleCaseFallback(source);
  }
}

export function formatLaneLabel(lane: string): string {
  switch (lane.toLowerCase()) {
    case 'ui_urgent':
      return 'Quick Previews';
    case 'ingest_fast':
      return 'Photo Import & Info';
    case 'thumbs':
      return 'Thumbnails';
    case 'face_cpu':
      return 'Face Detection';
    case 'visual_embed_cpu':
      return 'Visual Search Index';
    case 'ocr_cpu':
      return 'Text Recognition (OCR)';
    case 'audio_cpu':
      return 'Video Speech Transcription';
    case 'vlm_local':
      return 'Local AI Tagging';
    case 'cloud_optin':
      return 'Cloud AI (Opt-In)';
    default:
      return titleCaseFallback(lane);
  }
}

export function formatJobType(jobType: string): string {
  switch (jobType.toLowerCase()) {
    case 'vlm_tag':
      return 'AI Photo Tagging';
    case 'thumb_gen':
    case 'thumbnail':
      return 'Thumbnail Preview';
    case 'face_detect':
    case 'face_embed':
      return 'Face Detection';
    case 'visual_embed':
      return 'Visual Search Index';
    case 'ocr_extract':
      return 'Text Recognition (OCR)';
    case 'video_keyframes':
      return 'Video Scene Indexing';
    case 'video_transcribe':
      return 'Speech Transcription';
    case 'ingest':
    case 'scan_file':
      return 'Photo Import';
    case 'cloud_burst_score':
      return 'Cloud Burst Scoring';
    case 'cloud_edit_propose':
      return 'Cloud Edit Suggestion';
    case 'cloud_cleanup_nano':
      return 'Cloud Cleanup';
    case 'cloud_book_curate':
      return 'Cloud Book Curation';
    case 'cloud_synthesize_best':
      return 'Best Take Synthesis';
    case 'cloud_ask':
      return 'Ask Mirrormere (Cloud AI)';
    case 'cloud_vlm_tag':
      return 'Cloud AI Tagging';
    default:
      return titleCaseFallback(jobType);
  }
}

export function formatErrorCode(code: string | null | undefined): string {
  if (!code) return 'Failed';
  switch (code.toUpperCase()) {
    case 'SCHEMA_INVALID':
      return 'Unexpected AI response';
    case 'DECODE_ERROR':
      return 'Unreadable image file';
    case 'LLAMA_UNREACHABLE':
      return 'Local AI server offline';
    case 'LLAMA_MODEL_MISMATCH':
      return 'Different local AI model loaded';
    case 'HANDLER_ERROR':
      return 'Processing error';
    case 'TIMEOUT':
      return 'Timed out';
    default:
      return titleCaseFallback(code);
  }
}

export function formatXmpMode(mode: XmpExportMode | string): string {
  switch (mode) {
    case 'export_bundle':
      return 'Export to Separate Folder';
    case 'sidecar_tree':
      return 'Sidecar Files Only';
    case 'in_place':
      return 'Save Next to Originals';
    default:
      return titleCaseFallback(mode);
  }
}

export function formatVlmPolicy(policy: string): string {
  switch (policy) {
    case 'prefer_loaded_vision':
      return 'Auto (use currently loaded model)';
    case 'fast_overnight':
      return 'Fast Overnight (Qwen 3.5 4B)';
    case 'pinned':
    case 'pinned_model':
      return 'Pinned Model';
    default:
      return titleCaseFallback(policy);
  }
}

export function formatPerfProfile(profile: string): string {
  switch (profile) {
    case 'auto':
      return 'Automatic';
    case 'balanced':
      return 'Balanced';
    case 'quiet':
      return 'Quiet (Low Fan / Heat)';
    case 'overnight':
      return 'Overnight Max Speed';
    case 'custom':
      return 'Custom';
    default:
      return titleCaseFallback(profile);
  }
}

export function formatBookVendorProfile(profile: string): string {
  switch (profile.toLowerCase()) {
    case 'standard':
      return 'Standard PDF';
    case 'blurb':
      return 'Blurb — PDF to Book';
    case 'saal_digital':
      return 'Saal Digital — sRGB';
    case 'whitewall':
      return 'WhiteWall — Gallery Print';
    case 'artifact_uprising':
      return 'Artifact Uprising — 300 DPI Pages';
    default:
      return titleCaseFallback(profile);
  }
}

export function formatMaskType(maskType: string): string {
  switch (maskType.toLowerCase()) {
    case 'subject':
      return 'Subject';
    case 'background':
      return 'Background';
    case 'sky':
      return 'Sky';
    case 'depth_foreground':
      return 'Foreground';
    case 'depth_background':
      return 'Depth Background';
    default:
      return titleCaseFallback(maskType);
  }
}

export function formatTimestampMmSs(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '00:00';
  const total = Math.floor(sec);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) {
    return `${h}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
  }
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}
