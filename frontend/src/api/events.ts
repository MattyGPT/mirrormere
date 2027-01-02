import type { SseEventName } from './types';
import type { SseConnectionStatus } from '../stores/appStore';

export type ExtendedSseEventName = SseEventName | 'denoise_progress' | 'import_progress';
export type SseListener<T = unknown> = (payload: T) => void;
export type SseStatusListener = (status: SseConnectionStatus) => void;

const EVENT_NAMES: ExtendedSseEventName[] = [
  'theme_updated',
  'pipeline_progress',
  'asset_updated',
  'asset_deleted',
  'exif_write_progress',
  'people_updated',
  'scan_progress',
  'settings_updated',
  'denoise_progress',
  'import_progress',
];

export const SSE_BROADCAST_CHANNEL_NAME = 'mirrormere-sse';
const LEADER_STORAGE_KEY = 'mm_sse_leader_v5';
const LAST_EVENT_ID_STORAGE_KEY = 'mm_sse_last_event_id';
const LEADER_STALE_MS = 6_000;
const LEADER_HEARTBEAT_MS = 2_500;
const FOLLOWER_WATCHDOG_MS = 4_500;

type BroadcastMsg =
  | {
      type: 'sse_event';
      tabId: string;
      eventName: ExtendedSseEventName;
      payload: unknown;
      lastEventId: string | null;
    }
  | {
      type: 'leader_claim';
      tabId: string;
      ts: number;
      lastEventId: string | null;
    }
  | {
      type: 'heartbeat';
      tabId: string;
      ts: number;
      lastEventId: string | null;
    }
  | {
      type: 'leader_leaving';
      tabId: string;
      lastEventId: string | null;
    }
  | {
      type: 'hello';
      tabId: string;
    };

function makeTabId(): string {
  const rand = Math.random().toString(36).slice(2, 10);
  return `tab_${Date.now().toString(36)}_${rand}`;
}

function readStoredLastEventId(): string | null {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return null;
    const val = window.sessionStorage.getItem(LAST_EVENT_ID_STORAGE_KEY);
    return val && val.trim().length > 0 ? val.trim() : null;
  } catch {
    return null;
  }
}

function writeStoredLastEventId(id: string | null): void {
  try {
    if (typeof window === 'undefined' || !window.sessionStorage) return;
    if (id) {
      window.sessionStorage.setItem(LAST_EVENT_ID_STORAGE_KEY, id);
    }
  } catch {
    // ignore storage errors
  }
}

let inMemoryLeaderLease: { tabId: string; ts: number } | null = null;

function readLeaderLease(): { tabId: string; ts: number } | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const raw = window.localStorage.getItem(LEADER_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as { tabId?: unknown; ts?: unknown };
        if (typeof parsed.tabId === 'string' && typeof parsed.ts === 'number') {
          return { tabId: parsed.tabId, ts: parsed.ts };
        }
      }
    }
  } catch {
    // ignore restricted storage errors
  }
  return inMemoryLeaderLease;
}

function writeLeaderLease(tabId: string, ts: number): void {
  inMemoryLeaderLease = { tabId, ts };
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(LEADER_STORAGE_KEY, JSON.stringify({ tabId, ts }));
    }
  } catch {
    // ignore restricted storage errors
  }
}

function clearLeaderLeaseIfOwner(tabId: string): void {
  if (inMemoryLeaderLease && inMemoryLeaderLease.tabId === tabId) {
    inMemoryLeaderLease = null;
  }
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const raw = window.localStorage.getItem(LEADER_STORAGE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as { tabId?: unknown };
        if (parsed.tabId === tabId) {
          window.localStorage.removeItem(LEADER_STORAGE_KEY);
        }
      }
    }
  } catch {
    // ignore restricted storage errors
  }
}

export class MirrormereEventBus {
  private source: EventSource | null = null;
  private channel: BroadcastChannel | null = null;
  private listeners = new Map<ExtendedSseEventName, Set<SseListener>>();
  private statusListeners = new Set<SseStatusListener>();
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  private watchdogTimer: ReturnType<typeof setTimeout> | null = null;
  private closed = false;
  private isLeader = false;
  private status: SseConnectionStatus = 'disconnected';
  private lastEventId: string | null = readStoredLastEventId();
  private readonly tabId = makeTabId();
  private url: string;
  private beforeUnloadHandler: (() => void) | null = null;

  constructor(url = '/api/events') {
    this.url = url;
  }

  getStatus(): SseConnectionStatus {
    return this.status;
  }

  getLastEventId(): string | null {
    return this.lastEventId;
  }

  isTabLeader(): boolean {
    return this.isLeader;
  }

  onStatusChange(listener: SseStatusListener): () => void {
    this.statusListeners.add(listener);
    return () => {
      this.statusListeners.delete(listener);
    };
  }

  private setStatus(next: SseConnectionStatus): void {
    if (this.status === next) return;
    this.status = next;
    for (const listener of this.statusListeners) {
      try {
        listener(next);
      } catch {
        // isolate subscriber errors
      }
    }
  }

  private updateLastEventId(id: string | null | undefined): void {
    if (!id || typeof id !== 'string') return;
    const cleaned = id.trim();
    if (!cleaned) return;
    const prevNum = this.lastEventId !== null ? Number(this.lastEventId) : NaN;
    const nextNum = Number(cleaned);
    if (Number.isFinite(prevNum) && Number.isFinite(nextNum) && nextNum <= prevNum) {
      return;
    }
    this.lastEventId = cleaned;
    writeStoredLastEventId(cleaned);
  }

  private buildStreamUrl(): string {
    if (!this.lastEventId) return this.url;
    const sep = this.url.includes('?') ? '&' : '?';
    return `${this.url}${sep}last_event_id=${encodeURIComponent(this.lastEventId)}`;
  }

  private postChannel(msg: BroadcastMsg): void {
    try {
      this.channel?.postMessage(msg);
    } catch {
      // ignore closed channel errors
    }
  }

  private setupBroadcastChannel(): void {
    if (this.channel || typeof BroadcastChannel === 'undefined') return;
    try {
      const ch = new BroadcastChannel(SSE_BROADCAST_CHANNEL_NAME);
      this.channel = ch;
      ch.onmessage = (ev: MessageEvent<BroadcastMsg>) => {
        const msg = ev.data;
        if (!msg || typeof msg !== 'object' || msg.tabId === this.tabId) return;

        if (msg.type === 'sse_event') {
          this.updateLastEventId(msg.lastEventId);
          this.emit(msg.eventName, msg.payload);
          if (!this.isLeader) {
            this.resetFollowerWatchdog();
          }
          return;
        }

        if (msg.type === 'heartbeat') {
          this.updateLastEventId(msg.lastEventId);
          if (this.isLeader && msg.tabId < this.tabId) {
            this.demoteToFollower();
          } else if (!this.isLeader) {
            this.setStatus('shared');
            this.resetFollowerWatchdog();
          }
          return;
        }

        if (msg.type === 'leader_claim') {
          this.updateLastEventId(msg.lastEventId);
          if (this.isLeader) {
            // Deterministic tie-breaker: lexicographically smaller tabId stays leader
            if (msg.tabId < this.tabId) {
              this.demoteToFollower();
            } else {
              const now = Date.now();
              writeLeaderLease(this.tabId, now);
              this.postChannel({
                type: 'heartbeat',
                tabId: this.tabId,
                ts: now,
                lastEventId: this.lastEventId,
              });
            }
          } else {
            this.setStatus('shared');
            this.resetFollowerWatchdog();
          }
          return;
        }

        if (msg.type === 'hello') {
          if (this.isLeader) {
            const now = Date.now();
            writeLeaderLease(this.tabId, now);
            this.postChannel({
              type: 'heartbeat',
              tabId: this.tabId,
              ts: now,
              lastEventId: this.lastEventId,
            });
          }
          return;
        }

        if (msg.type === 'leader_leaving') {
          this.updateLastEventId(msg.lastEventId);
          if (!this.isLeader && !this.closed) {
            this.promoteToLeader();
          }
        }
      };
    } catch {
      this.channel = null;
    }
  }

  private resetFollowerWatchdog(): void {
    if (this.watchdogTimer) {
      clearTimeout(this.watchdogTimer);
      this.watchdogTimer = null;
    }
    if (this.closed || this.isLeader) return;
    this.watchdogTimer = setTimeout(() => {
      this.watchdogTimer = null;
      if (this.closed || this.isLeader) return;
      const lease = readLeaderLease();
      if (!lease || Date.now() - lease.ts > LEADER_STALE_MS) {
        this.promoteToLeader();
      } else {
        this.resetFollowerWatchdog();
      }
    }, FOLLOWER_WATCHDOG_MS);
  }

  private startLeaderHeartbeat(): void {
    if (this.heartbeatTimer) return;
    this.heartbeatTimer = setInterval(() => {
      if (this.closed || !this.isLeader) return;
      const now = Date.now();
      writeLeaderLease(this.tabId, now);
      this.postChannel({
        type: 'heartbeat',
        tabId: this.tabId,
        ts: now,
        lastEventId: this.lastEventId,
      });
    }, LEADER_HEARTBEAT_MS);
  }

  private stopLeaderHeartbeat(): void {
    if (this.heartbeatTimer) {
      clearInterval(this.heartbeatTimer);
      this.heartbeatTimer = null;
    }
  }

  private demoteToFollower(): void {
    this.isLeader = false;
    this.stopLeaderHeartbeat();
    clearLeaderLeaseIfOwner(this.tabId);
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.source) {
      this.source.close();
      this.source = null;
    }
    this.setStatus('shared');
    this.resetFollowerWatchdog();
  }

  private promoteToLeader(): void {
    if (this.closed) return;
    if (this.watchdogTimer) {
      clearTimeout(this.watchdogTimer);
      this.watchdogTimer = null;
    }
    this.isLeader = true;
    const now = Date.now();
    writeLeaderLease(this.tabId, now);
    this.postChannel({
      type: 'leader_claim',
      tabId: this.tabId,
      ts: now,
      lastEventId: this.lastEventId,
    });
    this.startLeaderHeartbeat();
    this.openEventSource();
  }

  private openEventSource(): void {
    if (typeof EventSource === 'undefined') return;
    if (this.source || this.closed || !this.isLeader) return;

    this.setStatus(this.lastEventId ? 'reconnecting' : 'connecting');
    const es = new EventSource(this.buildStreamUrl());
    this.source = es;

    es.onopen = () => {
      this.setStatus('connected');
    };

    for (const eventName of EVENT_NAMES) {
      es.addEventListener(eventName, (event) => {
        const msg = event as MessageEvent<string>;
        if (msg.lastEventId) {
          this.updateLastEventId(msg.lastEventId);
        }
        this.setStatus('connected');
        let parsed: unknown = msg.data;
        if (typeof msg.data === 'string' && msg.data.length > 0) {
          try {
            parsed = JSON.parse(msg.data);
          } catch {
            parsed = msg.data;
          }
        }
        this.emit(eventName, parsed);
        this.postChannel({
          type: 'sse_event',
          tabId: this.tabId,
          eventName,
          payload: parsed,
          lastEventId: this.lastEventId,
        });
      });
    }

    es.onerror = () => {
      if (this.source) {
        this.source.close();
        this.source = null;
      }
      if (!this.closed && this.isLeader) {
        this.setStatus('reconnecting');
        if (!this.reconnectTimer) {
          this.reconnectTimer = setTimeout(() => {
            this.reconnectTimer = null;
            if (!this.closed && this.isLeader) {
              this.openEventSource();
            }
          }, 3000);
        }
      }
    };
  }

  connect(): void {
    if (typeof EventSource === 'undefined') return;
    if (this.closed) {
      this.closed = false;
    }
    if (this.source || (this.channel && !this.isLeader && this.status === 'shared')) return;

    this.setupBroadcastChannel();

    if (typeof window !== 'undefined' && !this.beforeUnloadHandler) {
      this.beforeUnloadHandler = () => {
        if (this.isLeader) {
          clearLeaderLeaseIfOwner(this.tabId);
          this.postChannel({
            type: 'leader_leaving',
            tabId: this.tabId,
            lastEventId: this.lastEventId,
          });
        }
      };
      window.addEventListener('beforeunload', this.beforeUnloadHandler);
    }

    // If another tab holds a fresh leader lease and BroadcastChannel is available, join as follower
    const existingLease = readLeaderLease();
    if (
      this.channel &&
      existingLease &&
      existingLease.tabId !== this.tabId &&
      Date.now() - existingLease.ts < LEADER_STALE_MS
    ) {
      this.isLeader = false;
      this.setStatus('shared');
      this.postChannel({ type: 'hello', tabId: this.tabId });
      this.resetFollowerWatchdog();
      return;
    }

    // Otherwise claim leader immediately and open EventSource synchronously
    this.promoteToLeader();
  }

  disconnect(): void {
    const wasLeader = this.isLeader;
    this.closed = true;
    this.isLeader = false;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.watchdogTimer) {
      clearTimeout(this.watchdogTimer);
      this.watchdogTimer = null;
    }
    this.stopLeaderHeartbeat();
    if (this.source) {
      this.source.close();
      this.source = null;
    }
    if (wasLeader) {
      clearLeaderLeaseIfOwner(this.tabId);
      this.postChannel({
        type: 'leader_leaving',
        tabId: this.tabId,
        lastEventId: this.lastEventId,
      });
    }
    if (this.channel) {
      try {
        this.channel.close();
      } catch {
        // ignore
      }
      this.channel = null;
    }
    if (typeof window !== 'undefined' && this.beforeUnloadHandler) {
      window.removeEventListener('beforeunload', this.beforeUnloadHandler);
      this.beforeUnloadHandler = null;
    }
    this.setStatus('disconnected');
  }

  on<T = unknown>(eventName: ExtendedSseEventName, listener: SseListener<T>): () => void {
    let set = this.listeners.get(eventName);
    if (!set) {
      set = new Set();
      this.listeners.set(eventName, set);
    }
    set.add(listener as SseListener);
    return () => {
      set?.delete(listener as SseListener);
    };
  }

  emit(eventName: ExtendedSseEventName, payload: unknown): void {
    const set = this.listeners.get(eventName);
    if (!set) return;
    for (const listener of set) {
      try {
        listener(payload);
      } catch {
        // isolate subscriber errors
      }
    }
  }
}
