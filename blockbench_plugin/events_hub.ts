import type { LiveEvent, LiveEventPayloads } from './types.ts';

const HISTORY_SIZE = 256;

export class EventHub {
  seq = 0;
  private readonly events: (LiveEvent | undefined)[] = Array(HISTORY_SIZE);
  private oldestSeq = 1;
  private waiters = new Set<() => void>();
  private suppressOutgoingDepth = 0;

  get suppressed(): boolean { return this.suppressOutgoingDepth > 0; }

  withSuppressedOutgoing<T>(fn: () => T): T {
    this.suppressOutgoingDepth++;
    try { return fn(); }
    finally { this.suppressOutgoingDepth--; }
  }

  resetHistory(): void {
    this.events.fill(undefined);
    this.oldestSeq = this.seq + 1;
  }

  emit<K extends keyof LiveEventPayloads>(type: K, payload: LiveEventPayloads[K]): void {
    if (this.suppressed) return;
    const seq = ++this.seq;
    this.events[(seq - 1) % HISTORY_SIZE] = { seq, type, payload, ts: Date.now() } as LiveEvent;
    this.oldestSeq = Math.max(this.oldestSeq, seq - HISTORY_SIZE + 1);
    for (const wake of this.waiters) wake();
  }

  poll(since: number, timeoutMs: number, signal: AbortSignal) {
    const result = () => {
      const events: LiveEvent[] = [];
      for (let seq = Math.max(since + 1, this.oldestSeq); seq <= this.seq; seq++) {
        const event = this.events[(seq - 1) % HISTORY_SIZE];
        if (event) events.push(event);
      }
      return {
        seq: this.seq,
        events,
        ...(since < this.oldestSeq - 1 && { history_lost: true }),
      };
    };
    if (signal.aborted || since !== this.seq || timeoutMs === 0) return Promise.resolve(result());
    return new Promise<ReturnType<typeof result>>(resolve => {
      const finish = () => {
        clearTimeout(timer);
        this.waiters.delete(finish);
        signal.removeEventListener('abort', finish);
        resolve(result());
      };
      const timer = setTimeout(finish, timeoutMs);
      this.waiters.add(finish);
      signal.addEventListener('abort', finish, { once: true });
    });
  }
}
