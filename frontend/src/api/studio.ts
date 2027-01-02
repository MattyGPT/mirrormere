import { apiRequest, ApiError } from './client';
import type {
  AiDenoiseRequest,
  AiDenoiseStatus,
  AssetMaskOut,
  AutoHorizonRequest,
  AutoHorizonResponse,
  BatchAiDenoiseRequest,
  BatchAiDenoiseResponse,
  BatchAutoEnhanceRequest,
  BatchAutoEnhanceResponse,
  BatchCommitEditsRequest,
  BatchCommitEditsResponse,
  BatchEditRequest,
  BatchEditResponse,
  BatchExportStatusResponse,
  BatchExportToLibraryRequest,
  BatchExportToLibraryResponse,
  BatchLensOpticsRequest,
  BatchLensOpticsResponse,
  EditPresetCreateRequest,
  EditPresetOut,
  ExportLinearDngRequest,
  ExportLinearDngResponse,
  GpuWorkerStatusOut,
  LocalDupCheckRequest,
  LocalDupCheckResponse,
  LocalImportFinalizeRequest,
  LocalImportFinalizeResponse,
  LocalModelOut,
  LocalUploadFileRequest,
  LocalUploadFileResponse,
  LutInfoOut,
  ModelRemoveResponse,
  ModelsListResponse,
  ModelsVerifyResponse,
  PointSelectMaskRequest,
  ReferenceMatchLutRequest,
  SdImportExecuteRequest,
  SdImportExecuteResponse,
  SdImportScanRequest,
  SdImportScanResponse,
  VirtualCopyCreateRequest,
  VirtualCopyOut,
  VolumesListResponse,
} from './types';

export const studioApi = {
  // Batch Develop, Auto-Horizon & Presets
  async batchEditAssets(payload: BatchEditRequest): Promise<BatchEditResponse> {
    return apiRequest<BatchEditResponse>('/api/assets/batch-edits', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async batchAutoHorizon(payload: AutoHorizonRequest): Promise<AutoHorizonResponse> {
    return apiRequest<AutoHorizonResponse>('/api/assets/batch-auto-horizon', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async batchAutoEnhance(payload: BatchAutoEnhanceRequest): Promise<BatchAutoEnhanceResponse> {
    return apiRequest<BatchAutoEnhanceResponse>('/api/assets/batch-auto-enhance', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async batchLensOptics(payload: BatchLensOpticsRequest): Promise<BatchLensOpticsResponse> {
    return apiRequest<BatchLensOpticsResponse>('/api/assets/batch-lens-optics', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async batchCommitEdits(payload: BatchCommitEditsRequest): Promise<BatchCommitEditsResponse> {
    return apiRequest<BatchCommitEditsResponse>('/api/assets/batch-commit-edits', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  // DeepPRIME-class RAW AI Denoise & Linear DNG Export
  async requestAiDenoise(
    assetId: number,
    payload: AiDenoiseRequest = {},
  ): Promise<AiDenoiseStatus> {
    return apiRequest<AiDenoiseStatus>(
      `/api/assets/${encodeURIComponent(String(assetId))}/denoise`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async getAiDenoiseStatus(assetId: number): Promise<AiDenoiseStatus> {
    return apiRequest<AiDenoiseStatus>(
      `/api/assets/${encodeURIComponent(String(assetId))}/denoise/status`,
    );
  },

  async batchAiDenoise(payload: BatchAiDenoiseRequest): Promise<BatchAiDenoiseResponse> {
    return apiRequest<BatchAiDenoiseResponse>('/api/assets/batch-denoise', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async exportLinearDng(
    assetId: number,
    payload: ExportLinearDngRequest = {},
  ): Promise<ExportLinearDngResponse> {
    return apiRequest<ExportLinearDngResponse>(
      `/api/assets/${encodeURIComponent(String(assetId))}/export-dng`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  // WebGL2 3D LUT Texture (98,304 RGB8 bytes for 32x32x32 sampler3D) & Reference Match
  async getLutTextureBytes(lutId: string, signal?: AbortSignal): Promise<{
    bytes: Uint8Array;
    size: number;
  }> {
    const response = await fetch(`/api/luts/${encodeURIComponent(lutId)}/texture`, {
      method: 'GET',
      credentials: 'same-origin',
      signal,
    });
    if (!response.ok) {
      throw new ApiError(response.status, `Failed to load LUT texture (${response.status})`);
    }
    const size = Number(response.headers.get('X-LUT-Size') ?? '32') || 32;
    const buf = await response.arrayBuffer();
    return { bytes: new Uint8Array(buf), size };
  },

  async matchReferenceLut(payload: ReferenceMatchLutRequest): Promise<LutInfoOut> {
    return apiRequest<LutInfoOut>('/api/luts/match-reference', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  // Virtual Copies
  async listVirtualCopies(assetId: number): Promise<VirtualCopyOut[]> {
    return apiRequest<VirtualCopyOut[]>(
      `/api/assets/${encodeURIComponent(String(assetId))}/virtual-copies`,
    );
  },

  async createVirtualCopy(
    assetId: number,
    payload: VirtualCopyCreateRequest,
  ): Promise<VirtualCopyOut> {
    return apiRequest<VirtualCopyOut>(
      `/api/assets/${encodeURIComponent(String(assetId))}/virtual-copies`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  async activateVirtualCopy(assetId: number, copyId: number): Promise<VirtualCopyOut> {
    return apiRequest<VirtualCopyOut>(
      `/api/assets/${encodeURIComponent(String(assetId))}/virtual-copies/${encodeURIComponent(String(copyId))}/activate`,
      { method: 'POST' },
    );
  },

  async deleteVirtualCopy(assetId: number, copyId: number): Promise<{ deleted: boolean }> {
    return apiRequest<{ deleted: boolean }>(
      `/api/assets/${encodeURIComponent(String(assetId))}/virtual-copies/${encodeURIComponent(String(copyId))}`,
      { method: 'DELETE' },
    );
  },

  // Edit Presets & House Style
  async listEditPresets(): Promise<EditPresetOut[]> {
    return apiRequest<EditPresetOut[]>('/api/presets');
  },

  async createEditPreset(payload: EditPresetCreateRequest): Promise<EditPresetOut> {
    return apiRequest<EditPresetOut>('/api/presets', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async deleteEditPreset(presetId: number): Promise<{ deleted: boolean }> {
    return apiRequest<{ deleted: boolean }>(
      `/api/presets/${encodeURIComponent(String(presetId))}`,
      { method: 'DELETE' },
    );
  },

  // Interactive Click-to-Select Local Mask
  async pointSelectMask(
    assetId: number,
    payload: PointSelectMaskRequest,
  ): Promise<AssetMaskOut> {
    return apiRequest<AssetMaskOut>(
      `/api/assets/${encodeURIComponent(String(assetId))}/masks/point-select`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
    );
  },

  // Local AI Model Manager
  async listLocalModels(category?: string): Promise<ModelsListResponse> {
    const qs = category ? `?category=${encodeURIComponent(category)}` : '';
    return apiRequest<ModelsListResponse>(`/api/models${qs}`);
  },

  async installLocalModel(modelId: string): Promise<LocalModelOut> {
    return apiRequest<LocalModelOut>(
      `/api/models/${encodeURIComponent(modelId)}/install`,
      { method: 'POST' },
    );
  },

  async removeLocalModel(modelId: string): Promise<ModelRemoveResponse> {
    return apiRequest<ModelRemoveResponse>(
      `/api/models/${encodeURIComponent(modelId)}`,
      { method: 'DELETE' },
    );
  },

  async verifyLocalModels(): Promise<ModelsVerifyResponse> {
    return apiRequest<ModelsVerifyResponse>('/api/models/verify', { method: 'POST' });
  },

  // SD Card / Camera Shoot Importer
  async listImportVolumes(): Promise<VolumesListResponse> {
    return apiRequest<VolumesListResponse>('/api/import/volumes');
  },

  async scanImportSource(payload: SdImportScanRequest): Promise<SdImportScanResponse> {
    return apiRequest<SdImportScanResponse>('/api/import/scan', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async executeCardImport(payload: SdImportExecuteRequest): Promise<SdImportExecuteResponse> {
    return apiRequest<SdImportExecuteResponse>('/api/import/execute', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async checkLocalImportDuplicates(
    payload: LocalDupCheckRequest,
  ): Promise<LocalDupCheckResponse> {
    return apiRequest<LocalDupCheckResponse>('/api/import/check-local-duplicates', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async uploadLocalImportFile(
    payload: LocalUploadFileRequest,
  ): Promise<LocalUploadFileResponse> {
    const params = new URLSearchParams();
    params.set('filename', payload.file.name);
    params.set('target_library_id', String(payload.target_library_id));
    params.set('target_subfolder', payload.target_subfolder ?? '');
    params.set('folder_template', payload.folder_template ?? '');
    params.set('shoot_name', payload.shoot_name ?? '');
    params.set('normalize_filenames', payload.normalize_filenames ? 'true' : 'false');
    if (
      typeof payload.last_modified_ms === 'number' &&
      Number.isFinite(payload.last_modified_ms) &&
      payload.last_modified_ms > 0
    ) {
      params.set('last_modified_ms', String(Math.round(payload.last_modified_ms)));
    }
    params.set('skip_duplicates', payload.skip_duplicates === false ? 'false' : 'true');
    params.set('enqueue_downstream', payload.enqueue_downstream === false ? 'false' : 'true');
    return apiRequest<LocalUploadFileResponse>(
      `/api/import/upload-file?${params.toString()}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: payload.file,
      },
    );
  },

  async finalizeLocalImport(
    payload: LocalImportFinalizeRequest,
  ): Promise<LocalImportFinalizeResponse> {
    return apiRequest<LocalImportFinalizeResponse>('/api/import/finalize-local', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  // Batch Export to Library (Deferred RAW AI Denoise) & Remote GPU Worker Status
  async getGpuWorkerStatus(): Promise<GpuWorkerStatusOut> {
    return apiRequest<GpuWorkerStatusOut>('/api/gpu-worker/status');
  },

  async batchExportToLibrary(
    payload: BatchExportToLibraryRequest,
  ): Promise<BatchExportToLibraryResponse> {
    return apiRequest<BatchExportToLibraryResponse>('/api/export/batch-to-library', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  },

  async getBatchExportStatus(batchId: string): Promise<BatchExportStatusResponse> {
    return apiRequest<BatchExportStatusResponse>(
      `/api/export/batch/${encodeURIComponent(batchId)}`,
    );
  },
};
