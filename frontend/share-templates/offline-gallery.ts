import './offline-gallery.css';

interface OfflineGalleryItem {
  index?: number;
  width?: number;
  height?: number;
  caption?: string;
  date?: string;
  thumb_src?: string;
  image_src?: string;
  thumb_b64?: string;
  image_b64?: string;
  thumb_enc?: string;
  image_enc?: string;
}

interface OfflineGalleryManifest {
  title?: string;
  subtitle?: string;
  generated_at?: string;
  items?: OfflineGalleryItem[];
}

interface EncryptedEnvelope {
  v?: number;
  kdf?: string;
  iterations?: number;
  cipher?: string;
  salt_b64: string;
  iv_b64: string;
  ciphertext_b64: string;
}

interface EncryptedGalleryConfig {
  v?: number;
  manifest_src: string;
  kdf?: string;
  iterations?: number;
  cipher?: string;
}

declare global {
  interface Window {
    __MM_OFFLINE_ENVELOPE?: EncryptedEnvelope;
    ENCRYPTED_GALLERY_CONFIG?: EncryptedGalleryConfig;
  }
}

function b64ToBytes(b64: string): Uint8Array<ArrayBuffer> {
  const bin = atob(b64);
  const buf = new ArrayBuffer(bin.length);
  const out = new Uint8Array(buf);
  for (let i = 0; i < bin.length; i += 1) {
    out[i] = bin.charCodeAt(i);
  }
  return out;
}

function readJsonScript<T>(id: string): T | null {
  const el = document.getElementById(id);
  if (!el || !el.textContent) return null;
  try {
    return JSON.parse(el.textContent) as T;
  } catch {
    return null;
  }
}

async function decryptBinaryBlobUrl(
  url: string,
  aesKey: CryptoKey,
  cache: Map<string, string>,
): Promise<string> {
  const existing = cache.get(url);
  if (existing) return existing;
  const resp = await fetch(url);
  if (!resp.ok) throw new Error('Failed to fetch encrypted media');
  const raw = new Uint8Array(await resp.arrayBuffer());
  const iv = raw.slice(0, 12);
  const ct = raw.slice(12);
  const plain = await window.crypto.subtle.decrypt({ name: 'AES-GCM', iv }, aesKey, ct);
  const blobUrl = URL.createObjectURL(new Blob([plain], { type: 'image/webp' }));
  cache.set(url, blobUrl);
  return blobUrl;
}

async function deriveAesKeyFromEnvelope(
  password: string,
  envelope: EncryptedEnvelope,
): Promise<CryptoKey> {
  if (!window.crypto || !window.crypto.subtle) {
    throw new Error('WebCrypto API requires a secure context (localhost or secure origin).');
  }
  const enc = new TextEncoder();
  const baseKey = await window.crypto.subtle.importKey(
    'raw',
    enc.encode(password),
    'PBKDF2',
    false,
    ['deriveKey'],
  );
  return window.crypto.subtle.deriveKey(
    {
      name: 'PBKDF2',
      salt: b64ToBytes(envelope.salt_b64),
      iterations: envelope.iterations || 200000,
      hash: 'SHA-256',
    },
    baseKey,
    { name: 'AES-GCM', length: 256 },
    false,
    ['decrypt'],
  );
}

async function decryptEnvelopeManifest(
  password: string,
  envelope: EncryptedEnvelope,
): Promise<{ manifest: OfflineGalleryManifest; aesKey: CryptoKey }> {
  const aesKey = await deriveAesKeyFromEnvelope(password, envelope);
  const plainBuf = await window.crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: b64ToBytes(envelope.iv_b64) },
    aesKey,
    b64ToBytes(envelope.ciphertext_b64),
  );
  const manifest = JSON.parse(new TextDecoder().decode(plainBuf)) as OfflineGalleryManifest;
  return { manifest, aesKey };
}

function renderGalleryView(manifest: OfflineGalleryManifest, aesKey: CryptoKey | null): void {
  const root = document.getElementById('gallery-root');
  const titleEl = document.getElementById('gallery-title');
  const subEl = document.getElementById('gallery-subtitle');
  const metaEl = document.getElementById('gallery-meta');
  const gridEl = document.getElementById('gallery-grid');
  const lb = document.getElementById('lightbox');
  const lbImg = document.getElementById('lb-img') as HTMLImageElement | null;
  const lbCaption = document.getElementById('lb-caption');
  const lbCounter = document.getElementById('lb-counter');

  if (!root || !titleEl || !subEl || !metaEl || !gridEl || !lb || !lbImg || !lbCaption || !lbCounter) {
    return;
  }

  document.title = manifest.title || 'Photo Gallery';
  titleEl.textContent = manifest.title || 'Photo Gallery';
  if (manifest.subtitle) {
    subEl.textContent = manifest.subtitle;
    subEl.classList.remove('hidden');
  } else {
    subEl.classList.add('hidden');
  }

  const items = Array.isArray(manifest.items) ? manifest.items : [];
  metaEl.textContent = `${items.length}${items.length === 1 ? ' photo' : ' photos'}`;
  gridEl.innerHTML = '';

  const blobCache = new Map<string, string>();
  window.addEventListener('beforeunload', () => {
    for (const u of blobCache.values()) {
      URL.revokeObjectURL(u);
    }
  });

  let activeIndex = -1;

  async function resolveFullSrc(it: OfflineGalleryItem): Promise<string> {
    if (it.image_enc && aesKey) {
      return decryptBinaryBlobUrl(it.image_enc, aesKey, blobCache);
    }
    if (it.image_b64) {
      return `data:image/webp;base64,${it.image_b64}`;
    }
    return it.image_src || '';
  }

  async function openAt(idx: number): Promise<void> {
    if (!items.length || !lb || !lbImg || !lbCaption || !lbCounter) return;
    activeIndex = (idx + items.length) % items.length;
    const myIdx = activeIndex;
    const it = items[activeIndex];
    if (!it) return;
    lbImg.alt = it.caption || `Photo ${activeIndex + 1}`;
    const parts: string[] = [];
    if (it.caption) parts.push(it.caption);
    if (it.date) parts.push(it.date);
    lbCaption.textContent = parts.join(' \u00B7 ');
    lbCounter.textContent = `${activeIndex + 1} / ${items.length}`;
    lb.classList.add('open');
    try {
      const srcUrl = await resolveFullSrc(it);
      if (activeIndex === myIdx && srcUrl) {
        lbImg.src = srcUrl;
      }
    } catch {
      // Ignore individual image decrypt failure
    }
  }

  function closeLb(): void {
    lb?.classList.remove('open');
    activeIndex = -1;
  }

  const observer =
    aesKey && typeof IntersectionObserver !== 'undefined'
      ? new IntersectionObserver(
          (entries) => {
            for (const entry of entries) {
              if (!entry.isIntersecting) continue;
              const img = entry.target as HTMLImageElement;
              observer?.unobserve(img);
              const encSrc = img.dataset.thumbEnc;
              if (encSrc && aesKey) {
                decryptBinaryBlobUrl(encSrc, aesKey, blobCache)
                  .then((u) => {
                    img.src = u;
                  })
                  .catch(() => {
                    // Ignore thumbnail decrypt failure
                  });
              }
            }
          },
          { rootMargin: '240px' },
        )
      : null;

  items.forEach((it, idx) => {
    const card = document.createElement('article');
    card.className = 'card';
    card.tabIndex = 0;
    const img = document.createElement('img');
    img.alt = it.caption || `Photo ${idx + 1}`;

    if (it.thumb_enc && aesKey) {
      img.dataset.thumbEnc = it.thumb_enc;
      if (observer) {
        observer.observe(img);
      } else {
        decryptBinaryBlobUrl(it.thumb_enc, aesKey, blobCache)
          .then((u) => {
            img.src = u;
          })
          .catch(() => {
            // Ignore thumbnail decrypt failure
          });
      }
    } else if (it.thumb_b64) {
      img.loading = 'lazy';
      img.src = `data:image/webp;base64,${it.thumb_b64}`;
    } else if (it.thumb_src) {
      img.loading = 'lazy';
      img.src = it.thumb_src;
    }
    card.appendChild(img);

    if (it.caption || it.date) {
      const body = document.createElement('div');
      body.className = 'card-body';
      if (it.caption) {
        const cap = document.createElement('p');
        cap.className = 'card-caption';
        cap.textContent = it.caption;
        body.appendChild(cap);
      }
      if (it.date) {
        const dt = document.createElement('div');
        dt.className = 'card-date';
        dt.textContent = it.date;
        body.appendChild(dt);
      }
      card.appendChild(body);
    }

    card.addEventListener('click', () => {
      void openAt(idx);
    });
    card.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        void openAt(idx);
      }
    });
    gridEl.appendChild(card);
  });

  const prevBtn = document.getElementById('lb-prev');
  const nextBtn = document.getElementById('lb-next');
  const closeBtn = document.getElementById('lb-close');
  if (prevBtn) {
    prevBtn.onclick = () => {
      void openAt(activeIndex - 1);
    };
  }
  if (nextBtn) {
    nextBtn.onclick = () => {
      void openAt(activeIndex + 1);
    };
  }
  if (closeBtn) closeBtn.onclick = closeLb;

  lb.addEventListener('click', (ev) => {
    if (ev.target === lb) closeLb();
  });
  document.addEventListener('keydown', (ev) => {
    if (!lb.classList.contains('open')) return;
    if (ev.key === 'Escape') closeLb();
    else if (ev.key === 'ArrowLeft') void openAt(activeIndex - 1);
    else if (ev.key === 'ArrowRight') void openAt(activeIndex + 1);
  });

  root.classList.remove('hidden');
}

function initOfflineGallery(): void {
  // Mode 1: Unencrypted offline gallery manifest
  const plainManifest = readJsonScript<OfflineGalleryManifest>('mm-offline-manifest');
  if (plainManifest) {
    renderGalleryView(plainManifest, null);
    return;
  }

  // Mode 2 & 3: Encrypted gallery (per-file manifest.enc OR inline AES-256-GCM envelope)
  const encConfig =
    readJsonScript<EncryptedGalleryConfig>('mm-offline-config') || window.ENCRYPTED_GALLERY_CONFIG || null;
  const inlineEnvelope =
    readJsonScript<EncryptedEnvelope>('mm-offline-envelope') || window.__MM_OFFLINE_ENVELOPE || null;

  const form = document.getElementById('unlock-form');
  const pwInput = document.getElementById('pw-input') as HTMLInputElement | null;
  const errEl = document.getElementById('lock-err');
  const btn = document.getElementById('unlock-btn') as HTMLButtonElement | null;
  const lockScreen = document.getElementById('lock-screen');

  if (!form || !pwInput || !errEl || !btn || !lockScreen) return;

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const pw = pwInput.value;
    errEl.textContent = '';
    btn.disabled = true;
    btn.textContent = 'Decrypting...';
    try {
      let envelope: EncryptedEnvelope;
      if (inlineEnvelope) {
        envelope = inlineEnvelope;
      } else if (encConfig && encConfig.manifest_src) {
        const envResp = await fetch(encConfig.manifest_src);
        if (!envResp.ok) throw new Error('Failed to load encrypted manifest');
        envelope = (await envResp.json()) as EncryptedEnvelope;
      } else {
        throw new Error('Missing encrypted gallery configuration');
      }

      const { manifest, aesKey } = await decryptEnvelopeManifest(pw, envelope);
      lockScreen.classList.add('hidden');
      renderGalleryView(manifest, inlineEnvelope ? null : aesKey);
    } catch {
      errEl.textContent = 'Incorrect password or corrupted gallery payload.';
    } finally {
      btn.disabled = false;
      btn.textContent = 'Unlock Gallery';
    }
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initOfflineGallery, { once: true });
} else {
  initOfflineGallery();
}
