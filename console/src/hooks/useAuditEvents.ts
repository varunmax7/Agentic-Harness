import { useEffect, useRef, useState } from "react";
import type { AuditEvent } from "@/api/types";

/**
 * Subscribes to `GET /api/runs/{threadId}/events` (§9.14.2's SSE stream). The browser's
 * `EventSource` sends `Last-Event-ID` automatically on reconnect, so a dropped connection
 * resumes from the last `seq` seen rather than replaying the whole history.
 */
export function useAuditEvents(threadId: string | undefined): AuditEvent[] {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const seenThread = useRef<string | undefined>(undefined);

  useEffect(() => {
    if (!threadId) return;
    if (seenThread.current !== threadId) {
      seenThread.current = threadId;
      setEvents([]);
    }

    const source = new EventSource(`/api/runs/${encodeURIComponent(threadId)}/events`);
    source.addEventListener("audit", (e: MessageEvent<string>) => {
      const event = JSON.parse(e.data) as AuditEvent;
      setEvents((prev) => (prev.some((p) => p.seq === event.seq) ? prev : [...prev, event]));
    });
    source.onerror = () => {
      // EventSource retries on its own; nothing to do here beyond not crashing the page.
    };
    return () => source.close();
  }, [threadId]);

  return events;
}
