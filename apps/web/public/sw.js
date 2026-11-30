// E-yAy bildirim service worker'ı (ui_voice). Yalnız bildirim gösterir ve tıklanınca
// uygulamayı öne getirir; ağ isteklerine (fetch) karışmaz, önbellek tutmaz.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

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
