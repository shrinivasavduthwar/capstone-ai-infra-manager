import { useEffect, useRef, useState } from "react";
import { getToken, wsUrl } from "./api";
import type { StreamEvent } from "./types";

export type WsStatus = "connecting" | "open" | "closed" | "off";

/** Live event stream (/ws/events). Reconnects with backoff and backfills the gap via since_minutes. */
export function useEventStream(enabled: boolean, onEvent: (e: StreamEvent) => void) {
  const [status, setStatus] = useState<WsStatus>(enabled ? "connecting" : "off");
  const cb = useRef(onEvent);
  cb.current = onEvent;

  useEffect(() => {
    if (!enabled) {
      setStatus("off");
      return;
    }
    let ws: WebSocket | null = null;
    let stop = false;
    let retry = 0;
    let lastSeen = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const open = () => {
      const token = getToken();
      if (!token || stop) return;
      setStatus("connecting");
      const gapMin = lastSeen ? Math.min(30, (Date.now() - lastSeen) / 60000 + 0.5) : 0;
      ws = new WebSocket(wsUrl(`/ws/events?token=${encodeURIComponent(token)}&since_minutes=${gapMin.toFixed(2)}`));
      ws.onopen = () => {
        retry = 0;
        setStatus("open");
      };
      ws.onmessage = (m) => {
        lastSeen = Date.now();
        try {
          cb.current(JSON.parse(m.data) as StreamEvent);
        } catch {
          /* ignore malformed frame */
        }
      };
      ws.onclose = (ev) => {
        setStatus("closed");
        if (stop || ev.code === 4401) return;
        retry = Math.min(retry + 1, 6);
        timer = setTimeout(open, 500 * 2 ** retry);
      };
    };
    open();
    return () => {
      stop = true;
      clearTimeout(timer);
      ws?.close();
    };
  }, [enabled]);

  return status;
}
