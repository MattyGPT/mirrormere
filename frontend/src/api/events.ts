import type { SseEventName } from './types';

export type SseListener<T = unknown> = (payload: T) => void;

const EVENT_NAMES: SseEventName[] = [
  'theme_updated',
  'pipeline_progress',
  'asset_updated',
  'asset_deleted',
  'exif_write_progress',
  'people_updated',
  'scan_progress',
  'settings_updated',
];

export class MirrormereEventBus {
  private source: EventSource | null = null;
  private listeners = new Map<SseEventName, Set<SseListener>>();
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private closed = false;
  private url: string;

  constructor(url = '/api/events') {
    this.url = url;
  }

  connect(): void {
    if (typeof EventSource === 'undefined') return;
    if (this.source || this.closed) return;

    const es = new EventSource(this.url);
    this.source = es;

    for (const eventName of EVENT_NAMES) {
      es.addEventListener(eventName, (event) => {
        const msg = event as MessageEvent<string>;
        let parsed: unknown = msg.data;
        if (typeof msg.data === 'string' && msg.data.length > 0) {
          try {
            parsed = JSON.parse(msg.data);
          } catch {
            parsed = msg.data;
          }
        }
        this.emit(eventName, parsed);
      });
    }

    es.onerror = () => {
      if (this.source) {
        this.source.close();
        this.source = null;
      }
      if (!this.closed && !this.reconnectTimer) {
        this.reconnectTimer = setTimeout(() => {
          this.reconnectTimer = null;
          this.connect();
        }, 3000);
      }
    };
  }

  disconnect(): void {
    this.closed = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.source) {
      this.source.close();
      this.source = null;
    }
  }

  on<T = unknown>(eventName: SseEventName, listener: SseListener<T>): () => void {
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

  emit(eventName: SseEventName, payload: unknown): void {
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
