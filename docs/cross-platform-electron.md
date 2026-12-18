# Cross-Platform Packaging Blueprint (Thin Electron Wrapper)

Mirrormere's UI and backend are **100% shell-agnostic**: every interaction travels over `http://127.0.0.1:<port>` (REST + SSE + immutable WebP proxies + HTTP `Range` video). On Omarchy Linux and developer machines, `mirrormere open` launches the host's native Chromium/Chrome/Edge `--app` window with zero duplicate browser overhead.

When distributing double-click consumer installers (`.dmg` for macOS, `.exe` / `.msi` for Windows, `.AppImage` for generic Linux), you can wrap the *exact same* backend and built SPA in a thin ~120-line Electron shell — maintaining **one single rendering engine (Blink / Skia / V8)** across all three operating systems with zero UI or backend rewrites.

---

## Packaging Topology

```text
Mirrormere.app / Mirrormere.exe / Mirrormere.AppImage
├── resources/
│   ├── backend/          # PyInstaller / standalone uv-bundled Python 3.12 + mirrormere + pyvips-binary
│   ├── static/           # Built frontend/dist/ SPA bundle served by FastAPI
│   └── bin/              # Optional bundled exiftool & ffmpeg binaries
└── electron/
    ├── package.json
    └── main.cjs          # ~120-line shell: spawns `mirrormere serve` + `mirrormere worker`, opens BrowserWindow
```

### Cross-OS Runtime Guarantees Already Built Into Mirrormere

1. **OS-native directories (`platformdirs`):** Automatically uses XDG on Linux, `~/Library/Application Support/Mirrormere` on macOS, and `%LOCALAPPDATA%\Mirrormere` on Windows.
2. **OS-native secret storage (`keyring`):** Maps to Secret Service on Linux, macOS Keychain, and Windows Credential Locker (with `0600` fallback).
3. **POSIX relative paths & move detection:** `assets.rel_path` stores normalized forward slashes; cross-FS/NTFS/SMB moves fall back from `(dev_id, inode)` to `(file_size, quick_hash_64, sha256)`.
4. **Adaptive theming:** Follows Omarchy `colors.toml` via inotify on Omarchy, and Mirrormere Dark / Light / OS `prefers-color-scheme` on macOS, Windows, and other Linux desktops.

---

## Thin Electron Main Process (`electron/main.cjs`)

```javascript
const { app, BrowserWindow, shell } = require('electron');
const { spawn } = require('child_process');
const net = require('net');
const path = require('path');

let apiProc = null;
let workerProc = null;
let mainWin = null;

function findFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
    srv.on('error', reject);
  });
}

async function waitForBootstrap(url, timeoutMs = 15000) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(`${url}/api/bootstrap`);
      if (res.ok) return;
    } catch (_) {
      // backend still booting
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  throw new Error('Timed out waiting for Mirrormere backend');
}

function backendExecutable() {
  const ext = process.platform === 'win32' ? '.exe' : '';
  return path.join(process.resourcesPath, 'backend', `mirrormere${ext}`);
}

async function createWindow() {
  const port = await findFreePort();
  const baseUrl = `http://127.0.0.1:${port}`;
  const bin = backendExecutable();
  const env = { ...process.env, MIRRORMERE_BIND_HOST: '127.0.0.1', MIRRORMERE_PORT: String(port) };

  apiProc = spawn(bin, ['serve', '--host', '127.0.0.1', '--port', String(port)], { env, stdio: 'inherit' });
  workerProc = spawn(bin, ['worker'], { env, stdio: 'inherit' });

  await waitForBootstrap(baseUrl);

  mainWin = new BrowserWindow({
    width: 1520,
    height: 960,
    minWidth: 1024,
    minHeight: 680,
    backgroundColor: '#1a1b26',
    titleBarStyle: process.platform === 'darwin' ? 'hiddenInset' : 'default',
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });

  mainWin.setMenuBarVisibility(false);
  mainWin.webContents.setWindowOpenHandler(({ url }) => {
    if (!url.startsWith(baseUrl)) {
      shell.openExternal(url);
      return { action: 'deny' };
    }
    return { action: 'allow' };
  });

  await mainWin.loadURL(baseUrl);
}

function shutdownChildren() {
  if (workerProc && !workerProc.killed) workerProc.kill('SIGTERM');
  if (apiProc && !apiProc.killed) apiProc.kill('SIGTERM');
}

app.whenReady().then(createWindow);
app.on('before-quit', shutdownChildren);
app.on('window-all-closed', () => {
  shutdownChildren();
  app.quit();
});
```

### Build Steps (Future Consumer Release)

1. Build the frontend SPA (`cd frontend && pnpm build`) and copy `frontend/dist/` into `backend/mirrormere/static/`.
2. Bundle the Python 3.12 backend with `pyvips-binary` (Windows/macOS wheels) via PyInstaller or Nuitka into `resources/backend/mirrormere`.
3. Package with `electron-builder` targeting `dmg` (macOS universal), `nsis` (Windows x64), and `AppImage` (Linux x64).
