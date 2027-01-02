import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { studioApi } from '../../api/studio';
import type { LocalModelOut } from '../../api/types';
import { ModelsManagerPanel } from '../../components/ModelsManagerPanel';

const SAMPLE_MODELS: LocalModelOut[] = [
  {
    id: 'rawnind-utnet2-bayer',
    name: 'RawNIND UtNet2 Bayer',
    category: 'denoise',
    filename: 'rawnind_utnet2_bayer.onnx',
    download_url: 'https://example.com/rawnind.onnx',
    sha256: '5111f19a66a9377002e2ff4ca87de8e3303085b33e6dc11746e42ce811bf6cc1',
    size_bytes: 32_505_856,
    license_name: 'CC-BY-4.0',
    commercial_ok: true,
    description: 'Joint Bayer demosaic + RAW AI denoise model.',
    manifest_spec: null,
    installed: true,
    installed_path: '/data/models/denoise/rawnind_utnet2_bayer.onnx',
    installed_size_bytes: 32_505_856,
    installed_sha256: '5111f19a66a9377002e2ff4ca87de8e3303085b33e6dc11746e42ce811bf6cc1',
    verified: true,
    manifest_path: null,
    is_custom: false,
  },
  {
    id: 'birefnet-lite',
    name: 'BiRefNet Lite',
    category: 'masks',
    filename: 'birefnet_lite.onnx',
    download_url: 'https://example.com/birefnet.onnx',
    sha256: null,
    size_bytes: 176_000_000,
    license_name: 'MIT',
    commercial_ok: true,
    description: 'High-resolution subject/background segmentation mask model.',
    manifest_spec: null,
    installed: false,
    installed_path: null,
    installed_size_bytes: null,
    installed_sha256: null,
    verified: null,
    manifest_path: null,
    is_custom: false,
  },
  {
    id: 'buffalo-l-faces',
    name: 'InsightFace Buffalo-L',
    category: 'faces',
    filename: 'buffalo_l.onnx',
    download_url: 'https://example.com/buffalo.onnx',
    sha256: null,
    size_bytes: 280_000_000,
    license_name: 'Non-Commercial',
    commercial_ok: false,
    description: 'Local CPU face detection and identity embeddings.',
    manifest_spec: null,
    installed: true,
    installed_path: '/data/models/faces/buffalo_l.onnx',
    installed_size_bytes: 280_000_000,
    installed_sha256: 'abcdef1234567890abcdef1234567890',
    verified: null,
    manifest_path: null,
    is_custom: false,
  },
  {
    id: 'yolo11n-pet',
    name: 'YOLO11n Pet Detector',
    category: 'pets',
    filename: 'yolo11n_pet.onnx',
    download_url: 'https://example.com/yolo11n.onnx',
    sha256: null,
    size_bytes: 10_800_000,
    license_name: 'AGPL-3.0',
    commercial_ok: false,
    description: 'Dog and cat detector for local pet recognition.',
    manifest_spec: null,
    installed: false,
    installed_path: null,
    installed_size_bytes: null,
    installed_sha256: null,
    verified: null,
    manifest_path: null,
    is_custom: false,
  },
  {
    id: 'clip-vit-b32-vision',
    name: 'CLIP ViT-B/32 Vision',
    category: 'vision',
    filename: 'clip_vit_b32_vision.onnx',
    download_url: 'https://example.com/clip.onnx',
    sha256: null,
    size_bytes: 351_000_000,
    license_name: 'MIT',
    commercial_ok: true,
    description: 'Visual search semantic embedding encoder.',
    manifest_spec: null,
    installed: false,
    installed_path: null,
    installed_size_bytes: null,
    installed_sha256: null,
    verified: null,
    manifest_path: null,
    is_custom: false,
  },
  {
    id: 'experimental-upscaler',
    name: 'Experimental 2x Upscaler',
    category: 'upscale_custom',
    filename: 'upscale_2x.onnx',
    download_url: 'https://example.com/upscale.onnx',
    sha256: null,
    size_bytes: 1_288_490_188,
    license_name: 'Apache-2.0',
    commercial_ok: true,
    description: 'Custom category fallback test model.',
    manifest_spec: null,
    installed: false,
    installed_path: null,
    installed_size_bytes: null,
    installed_sha256: null,
    verified: null,
    manifest_path: null,
    is_custom: true,
  },
];

describe('ModelsManagerPanel', () => {
  const writeTextMock = vi.fn().mockResolvedValue(undefined);

  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: writeTextMock },
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('groups models by category (including fallback category), displays human-readable sizes, licenses, commercial_ok, and SHA-256 badges', async () => {
    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({
      offline_mode: false,
      models: SAMPLE_MODELS,
    });

    render(<ModelsManagerPanel />);

    // Known categories + unknown fallback category rendered
    const denoiseSection = await screen.findByTestId('models-category-denoise');
    expect(denoiseSection).toHaveTextContent('RAW AI Denoise');
    expect(within(denoiseSection).getByTestId('model-card-rawnind-utnet2-bayer')).toHaveTextContent(
      '31.0 MB',
    );
    expect(screen.getByTestId('model-license-rawnind-utnet2-bayer')).toHaveTextContent('CC-BY-4.0');
    expect(screen.getByTestId('model-commercial-rawnind-utnet2-bayer')).toHaveTextContent(
      'Commercial OK',
    );
    expect(screen.getByTestId('model-verify-badge-rawnind-utnet2-bayer')).toHaveTextContent(
      'SHA-256 Verified',
    );

    expect(screen.getByTestId('models-category-masks')).toHaveTextContent('Segmentation & Masks');
    expect(screen.getByTestId('models-category-faces')).toHaveTextContent('Faces');
    expect(screen.getByTestId('model-verify-badge-buffalo-l-faces')).toHaveTextContent(
      'Installed · Unverified',
    );

    const petsSection = screen.getByTestId('models-category-pets');
    expect(petsSection).toHaveTextContent('Pets');
    expect(screen.getByTestId('model-license-yolo11n-pet')).toHaveTextContent('AGPL-3.0');
    expect(screen.getByTestId('model-commercial-yolo11n-pet')).toHaveTextContent('Non-Commercial');

    // Backend 'vision' maps cleanly to 'Embeddings'
    const embeddingsSection = screen.getByTestId('models-category-embeddings');
    expect(embeddingsSection).toHaveTextContent('Embeddings');
    expect(embeddingsSection).toHaveTextContent('CLIP ViT-B/32 Vision');

    // Unknown backend category falls back gracefully to Title Case
    const fallbackSection = screen.getByTestId('models-category-upscale_custom');
    expect(fallbackSection).toHaveTextContent('Upscale Custom');
    expect(fallbackSection).toHaveTextContent('1.20 GB');
  });

  it('installs and removes models via 1-click buttons and notifies onModelsChanged', async () => {
    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({
      offline_mode: false,
      models: [SAMPLE_MODELS[0]!, SAMPLE_MODELS[1]!],
    });
    const installSpy = vi.spyOn(studioApi, 'installLocalModel').mockResolvedValue({
      ...SAMPLE_MODELS[1]!,
      installed: true,
      installed_path: '/data/models/masks/birefnet_lite.onnx',
      installed_size_bytes: 176_000_000,
      installed_sha256: 'deadbeef12345678',
      verified: true,
    });
    const removeSpy = vi.spyOn(studioApi, 'removeLocalModel').mockResolvedValue({
      id: 'rawnind-utnet2-bayer',
      category: 'denoise',
      removed: true,
      freed_bytes: 32_505_856,
    });
    const onModelsChanged = vi.fn();

    render(<ModelsManagerPanel onModelsChanged={onModelsChanged} />);

    // Install BiRefNet Lite
    const installBtn = await screen.findByTestId('model-install-birefnet-lite');
    fireEvent.click(installBtn);

    await waitFor(() => {
      expect(installSpy).toHaveBeenCalledWith('birefnet-lite');
    });
    expect(await screen.findByTestId('model-remove-birefnet-lite')).toBeInTheDocument();
    expect(screen.getByTestId('model-verify-badge-birefnet-lite')).toHaveTextContent(
      'SHA-256 Verified',
    );
    expect(onModelsChanged).toHaveBeenCalledTimes(1);

    // Remove RawNIND UtNet2 Bayer
    fireEvent.click(screen.getByTestId('model-remove-rawnind-utnet2-bayer'));
    await waitFor(() => {
      expect(removeSpy).toHaveBeenCalledWith('rawnind-utnet2-bayer');
    });
    expect(await screen.findByTestId('model-install-rawnind-utnet2-bayer')).toBeInTheDocument();
    expect(screen.getByTestId('model-verify-badge-rawnind-utnet2-bayer')).toHaveTextContent(
      'Not Installed',
    );
    expect(onModelsChanged).toHaveBeenCalledTimes(2);
  });

  it('guards downloads in Global Offline Mode (disables Install and displays notice)', async () => {
    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({
      offline_mode: true,
      models: [SAMPLE_MODELS[0]!, SAMPLE_MODELS[1]!],
    });
    const installSpy = vi.spyOn(studioApi, 'installLocalModel');

    render(<ModelsManagerPanel offlineMode={true} />);

    expect(await screen.findByTestId('models-offline-notice')).toHaveTextContent(
      /Global Offline Mode is enabled/i,
    );

    const installBtn = screen.getByTestId('model-install-birefnet-lite');
    expect(installBtn).toBeDisabled();
    fireEvent.click(installBtn);
    expect(installSpy).not.toHaveBeenCalled();

    // Remove remains available for already-installed models
    expect(screen.getByTestId('model-remove-rawnind-utnet2-bayer')).toBeEnabled();
  });

  it('runs Verify All Integrity and highlights verified vs corrupt SHA-256 models', async () => {
    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({
      offline_mode: false,
      models: [SAMPLE_MODELS[0]!, SAMPLE_MODELS[2]!],
    });
    const verifySpy = vi.spyOn(studioApi, 'verifyLocalModels').mockResolvedValue({
      ok: false,
      checked_count: 2,
      valid_count: 1,
      corrupt_count: 1,
      results: [
        {
          id: 'rawnind-utnet2-bayer',
          category: 'denoise',
          path: '/data/models/denoise/rawnind_utnet2_bayer.onnx',
          expected_sha256: '5111f19a',
          actual_sha256: '5111f19a',
          valid: true,
          status: 'verified',
        },
        {
          id: 'buffalo-l-faces',
          category: 'faces',
          path: '/data/models/faces/buffalo_l.onnx',
          expected_sha256: 'aaaa',
          actual_sha256: 'bbbb',
          valid: false,
          status: 'corrupt',
        },
      ],
    });

    render(<ModelsManagerPanel />);

    await screen.findByTestId('model-card-rawnind-utnet2-bayer');
    fireEvent.click(screen.getByTestId('models-verify-all-btn'));

    await waitFor(() => {
      expect(verifySpy).toHaveBeenCalledTimes(1);
    });

    const summary = await screen.findByTestId('models-verify-summary');
    expect(summary).toHaveTextContent('Integrity check flagged 1 corrupt model');
    expect(summary).toHaveTextContent('Checked: 2 · Verified: 1 · Corrupt: 1');
    expect(screen.getByTestId('model-verify-badge-rawnind-utnet2-bayer')).toHaveTextContent(
      'SHA-256 Verified',
    );
    expect(screen.getByTestId('model-verify-badge-buffalo-l-faces')).toHaveTextContent(
      'Corrupt (SHA-256 Mismatch)',
    );
  });

  it('renders copyable Local MCP Server (mirrormere mcp) snippet card with --allow-edits toggle', async () => {
    vi.spyOn(studioApi, 'listLocalModels').mockResolvedValue({
      offline_mode: false,
      models: [],
    });

    render(<ModelsManagerPanel />);

    const mcpCard = await screen.findByTestId('mcp-setup-card');
    expect(mcpCard).toHaveTextContent('Local MCP Server (mirrormere mcp)');

    const snippetEl = screen.getByTestId('mcp-snippet-code');
    expect(snippetEl.textContent).toContain('"command": "mirrormere"');
    expect(snippetEl.textContent).toContain('"mcp"');
    expect(snippetEl.textContent).not.toContain('--allow-edits');

    // Toggle --allow-edits updates JSON snippet
    fireEvent.click(screen.getByTestId('mcp-allow-edits-toggle'));
    expect(snippetEl.textContent).toContain('--allow-edits');

    // 1-click Copy copies JSON snippet to clipboard
    fireEvent.click(screen.getByTestId('mcp-copy-snippet-btn'));
    await waitFor(() => {
      expect(writeTextMock).toHaveBeenCalledWith(expect.stringContaining('"--allow-edits"'));
    });
    expect(screen.getByTestId('mcp-copy-snippet-btn')).toHaveTextContent('Copied!');
  });
});
