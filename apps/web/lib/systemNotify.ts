// Ses ve mobil (ui_voice): kritik/yüksek bildirimleri ve pozisyon açılış/kapanışını
// işletim sisteminin bildirimine düşürür (telefonda ngrok üzerinden açık sekme dahil).
// Owner açar; izin tarayıcıdan istenir. Android Chrome `new Notification` kabul etmez,
// bu yüzden bildirim varsa service worker kaydı üzerinden gösterilir (public/sw.js).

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

export async function enableSystemNotify(): Promise<boolean> {
  if (!systemNotifySupported()) return false;
  const permission =
    Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
  const ok = permission === "granted";
  writeFlag(ok);
  if (ok) await registration();
  return ok;
}

export function disableSystemNotify(): void {
  writeFlag(false);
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
