// Ses ve mobil (ui_voice): kritik/yüksek bildirimleri ve pozisyon açılış/kapanışını
// işletim sisteminin bildirimine düşürür (telefonda ngrok üzerinden açık sekme dahil).
// Owner açar; izin tarayıcıdan istenir. Android Chrome `new Notification` kabul etmez,
// bu yüzden bildirim varsa service worker kaydı üzerinden gösterilir (public/sw.js).
// Web Push (owner kararı 1 Aralık 2026): açılınca cihaz sunucuya kaydolur; sekme kapalıyken
// de aynı bildirimler gelir (aynı etiket → sekme açıkken üst üste binmez).

import { api } from "./api/client";

const KEY = "eyay.systemNotify";

export function systemNotifySupported(): boolean {
  return typeof window !== "undefined" && "Notification" in window;
}

function readFlag(): boolean {
  try {
    return window.localStorage.getItem(KEY) === "on";
  } catch {
    return false;
  }
}

function writeFlag(on: boolean): void {
  try {
    window.localStorage.setItem(KEY, on ? "on" : "off");
  } catch {
    // depolama kapalıysa yalnız bu oturumda geçerli
  }
}

export function systemNotifyEnabled(): boolean {
  return systemNotifySupported() && Notification.permission === "granted" && readFlag();
}

async function registration(): Promise<ServiceWorkerRegistration | null> {
  if (!("serviceWorker" in navigator)) return null;
  try {
    return (await navigator.serviceWorker.getRegistration("/")) ?? (await navigator.serviceWorker.register("/sw.js"));
  } catch {
    return null;
  }
}

async function subscribePush(reg: ServiceWorkerRegistration): Promise<void> {
  if (!("PushManager" in window)) return;
  try {
    const { public_key } = await api.pushKey();
    const sub =
      (await reg.pushManager.getSubscription()) ??
      (await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: public_key }));
    const json = sub.toJSON();
    if (json.endpoint && json.keys?.p256dh && json.keys?.auth) {
      await api.pushSubscribe({ endpoint: json.endpoint, keys: { p256dh: json.keys.p256dh, auth: json.keys.auth } });
    }
  } catch {
    // push desteklenmiyor ya da sunucuya ulaşılamadı — sekme içi bildirim yine çalışır
  }
}

export async function enableSystemNotify(): Promise<boolean> {
  if (!systemNotifySupported()) return false;
  const permission =
    Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
  const ok = permission === "granted";
  writeFlag(ok);
  if (ok) {
    const reg = await registration();
    if (reg) await subscribePush(reg);
  }
  return ok;
}

export function disableSystemNotify(): void {
  writeFlag(false);
  void (async () => {
    try {
      const reg = await navigator.serviceWorker?.getRegistration("/");
      const sub = await reg?.pushManager?.getSubscription();
      if (sub) {
        await api.pushUnsubscribe(sub.endpoint);
        await sub.unsubscribe();
      }
    } catch {
      // kayıt yoksa yapılacak bir şey yok
    }
  })();
}

export async function showSystemNotification(title: string, body: string, tag: string): Promise<void> {
  if (!systemNotifyEnabled()) return;
  const options: NotificationOptions = { body, tag, icon: "/icons/eyay-notification-bell.png" };
  const reg = await registration();
  try {
    if (reg) {
      await reg.showNotification(title, options);
    } else {
      new Notification(title, options);
    }
  } catch {
    // bildirim gösterilemedi (izin geri alındı) — sessiz
  }
}
