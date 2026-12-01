// E-yAy bildirim service worker'ı (ui_voice). Yalnız bildirim gösterir ve tıklanınca
// uygulamayı öne getirir; ağ isteklerine (fetch) karışmaz, önbellek tutmaz. Web Push:
// sunucudan gelen şifreli yük (başlık, metin, etiket) sekme kapalıyken de gösterilir.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch {
    data = {};
  }
  event.waitUntil(
    self.registration.showNotification(data.title || "E-yAy", {
      body: data.body || "",
      tag: data.tag || "eyay",
      icon: "/icons/eyay-notification-bell.png",
    }),
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((wins) => {
      for (const win of wins) {
        if ("focus" in win) return win.focus();
      }
      return self.clients.openWindow("/");
    }),
  );
});
