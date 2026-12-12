import { useEffect, useRef, useState } from "react";
import type { AuditEvent } from "@/api/types";
import { BASE, authHeaders } from "@/api/client";

/**
 * Subscribes to `GET /api/runs/{threadId}/events` (§9.14.2's SSE stream).
 *
 * Not `EventSource`, for two reasons. The browser's `EventSource` cannot set request
 * headers, so it cannot carry the bearer token the hosted API requires (ADR 0010) — and its
 * `onerror` is the only failure signal, which the previous version swallowed: a stream that
 * never connected rendered as "No events yet", indistinguishable from a run that had not
 * emitted anything. This reads the stream with `fetch`, so the token goes in a header and a
 * failure is reported to the caller instead of looking like silence.
 *
 * Reconnect is explicit too: the last `seq` seen goes back as `Last-Event-ID`, so a dropped
 * connection resumes rather than replaying the whole history.
 */
export interface AuditStream {
  events: AuditEvent[];
  /** Null while connected or idle; a message when the stream could not be read. */
  error: string | null;
}

const RETRY_DELAY_MS = 2000;

export function useAuditEvents(threadId: string | undefined): AuditStream {
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const seenThread = useRef<string | undefined>(undefined);

  useEffect(() => {
    if (!threadId) return;
    if (seenThread.current !== threadId) {
      seenThread.current = threadId;
      setEvents([]);
      setError(null);
    }

    const abort = new AbortController();
    let lastEventId: string | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;

    const consume = async (): Promise<void> => {
      const url = `${BASE}/runs/${encodeURIComponent(threadId)}/events`;
      const headers: Record<string, string> = {
        Accept: "text/event-stream",
        ...(await authHeaders()),
      };
      if (lastEventId) headers["Last-Event-ID"] = lastEventId;

      const res = await fetch(url, { headers, signal: abort.signal });
      if (!res.ok || !res.body) {
        throw new Error(`stream returned ${res.status} ${res.statusText}`);
      }
      setError(null);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      for (;;) {
        const { done, value } = await reader.read();
        if (done) return;
        buffer += decoder.decode(value, { stream: true });

        // SSE frames are separated by a blank line; a partial frame stays in the buffer.
        let split: number;
        while ((split = buffer.indexOf("\n\n")) !== -1) {
          const frame = buffer.slice(0, split);
          buffer = buffer.slice(split + 2);
          let eventName = "message";
          const dataLines: string[] = [];
          for (const line of frame.split("\n")) {
            if (line.startsWith("id:")) lastEventId = line.slice(3).trim();
            else if (line.startsWith("event:")) eventName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          if (eventName !== "audit" || dataLines.length === 0) continue;
          try {
            const event = JSON.parse(dataLines.join("\n")) as AuditEvent;
            setEvents((prev) =>
              prev.some((p) => p.seq === event.seq) ? prev : [...prev, event],
            );
          } catch {
            /* a truncated frame: the next read completes it */
          }
        }
      }
    };

    const run = async (): Promise<void> => {
      while (!stopped) {
        try {
          await consume();
          if (stopped) return;
        } catch (err) {
          if (stopped || abort.signal.aborted) return;
          setError(err instanceof Error ? err.message : String(err));
        }
        // The server closes the stream when the run reaches a terminal state, so a clean
        // end is normal — wait before reconnecting either way rather than spinning.
        await new Promise<void>((resolve) => {
          retryTimer = setTimeout(resolve, RETRY_DELAY_MS);
        });
      }
    };

    void run();
    return () => {
      stopped = true;
      abort.abort();
      if (retryTimer) clearTimeout(retryTimer);
    };
  }, [threadId]);

  return { events, error };
}
