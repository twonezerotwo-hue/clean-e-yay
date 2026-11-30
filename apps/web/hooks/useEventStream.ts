"use client";

import { useEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";

import { qk } from "@/lib/queries/keys";
import { showSystemNotification } from "@/lib/systemNotify";

type StreamPayload = Record<string, unknown>;

function payload(event: Event): StreamPayload {
  try {
    const parsed = JSON.parse((event as MessageEvent<string>).data ?? "{}") as StreamPayload;
    // Bus zarfı {type, data} ya da düz yük olabilir.
    return (parsed.data && typeof parsed.data === "object" ? parsed.data : parsed) as StreamPayload;
  } catch {
    return {};
  }
}

const str = (v: unknown): string => (typeof v === "string" ? v : v == null ? "" : String(v));

/**
 * SSE — tek EventSource bağlantısı. Backend agent event'lerini push'lar,
 * burada ilgili react-query cache'leri invalidate edilir → panel'ler kendi
 * verilerini hemen yeniden çeker. Polling kapatılmıyor (fallback olarak
 * kalıyor); sadece dakikada 30+ boşa istek yerine event-driven çağrı.
 *
 * Aynı sayfada iki kere mount edilmesin diye GlobalChrome içinden bir kez
 * çağrılıyor.
 */
export function useEventStream() {
  const qc = useQueryClient();
  const retryRef = useRef(0);
  // dp_bus: son görülen olay kimliği — yeniden bağlanınca kaçırılanlar sunucudan gelir.
  const lastIdRef = useRef<string | null>(null);

  useEffect(() => {
    let es: EventSource | null = null;
    let cancelled = false;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;

    const connect = () => {
      if (cancelled) return;
      // Same-origin: Next rewrite /api/* → backend SSE endpoint.
      const resume = lastIdRef.current ? `?last_event_id=${encodeURIComponent(lastIdRef.current)}` : "";
      es = new EventSource(`/api/v1/stream${resume}`);

      es.addEventListener("open", () => {
        retryRef.current = 0;
      });

      const track = (event: Event) => {
        const id = (event as MessageEvent).lastEventId;
        if (id) lastIdRef.current = id;
      };
      for (const kind of ["tick.complete", "notification.new", "position.opened", "position.closed"]) {
        es.addEventListener(kind, track);
      }

      es.addEventListener("tick.complete", () => {
        // Agent cycle bitti — UI durumunu canlı tutmak için en sıcak
        // panel verileri:
        qc.invalidateQueries({ queryKey: qk.cockpitBrief });
        qc.invalidateQueries({ queryKey: qk.systemHealth });
        qc.invalidateQueries({ queryKey: qk.dashboardState });
        qc.invalidateQueries({ queryKey: qk.paperTradingState });
        qc.invalidateQueries({ queryKey: qk.tradeTickets });
        qc.invalidateQueries({ queryKey: qk.decisionMatrix });
        qc.invalidateQueries({ queryKey: qk.agentMatrix });
        qc.invalidateQueries({ queryKey: qk.agentBriefing });
      });

      es.addEventListener("notification.new", (event) => {
        qc.invalidateQueries({ queryKey: qk.notifications });
        // Ses ve mobil: kritik/yüksek bildirim işletim sistemi bildirimine düşer (owner açtıysa).
        const p = payload(event);
        if (p.priority === "critical" || p.priority === "high") {
          void showSystemNotification(str(p.title) || "E-yAy", str(p.body_short), `notif-${str(p.id)}`);
        }
      });

      // Pozisyon masası: açılış/kapanış anında defter ve kitap tazelenir.
      const onPosition = (kind: "opened" | "closed") => (event: Event) => {
        qc.invalidateQueries({ queryKey: qk.paperTradingState });
        qc.invalidateQueries({ queryKey: qk.decisionMatrix });
        qc.invalidateQueries({ queryKey: qk.manualReady });
        const p = payload(event);
        const head = `${str(p.symbol)} ${str(p.side).toUpperCase()} ${str(p.timeframe)}`.trim();
        void showSystemNotification(
          kind === "opened" ? `Paper açıldı · ${head}` : `Paper kapandı · ${head}`,
          kind === "opened" ? `Boyut $${str(p.size_usd)}` : `PnL $${str(p.pnl_usd)} · ${str(p.reason)}`,
          `pos-${kind}-${str(p.id)}`,
        );
      };
      es.addEventListener("position.opened", onPosition("opened"));
      es.addEventListener("position.closed", onPosition("closed"));

      es.addEventListener("error", () => {
        // Bağlantı koptu — exponential backoff (max 30sn).
        es?.close();
        es = null;
        if (cancelled) return;
        const delay = Math.min(30_000, 1000 * 2 ** retryRef.current);
        retryRef.current += 1;
        reconnectTimer = setTimeout(connect, delay);
      });
    };

    connect();

    return () => {
      cancelled = true;
      if (reconnectTimer) clearTimeout(reconnectTimer);
      es?.close();
    };
  }, [qc]);
}
