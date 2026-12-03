// Server epoch anchored to this document's monotonic clock.
export function createReplayClock() {
  let offset = performance.timeOrigin;
  let latest = -Infinity;
  return {
    observe(serverMs: number | undefined, sent?: number, received = performance.now()) {
      if (serverMs === undefined || serverMs <= latest) return;
      latest = serverMs;
      offset = serverMs - (sent === undefined ? received : (sent + received) / 2);
    },
    now: (at = performance.now()) => offset + at,
    epochOffset: () => offset,
  };
}

export type ReplayClock = ReturnType<typeof createReplayClock>;

export function isCurrentSnapshot(previous: { revision: number; snapshot_at_ms?: number },
  incoming: { revision: number; snapshot_at_ms?: number }) {
  return incoming.revision > previous.revision || (incoming.revision === previous.revision &&
    (incoming.snapshot_at_ms ?? -Infinity) >= (previous.snapshot_at_ms ?? -Infinity));
}
