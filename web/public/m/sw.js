/* DBMON phone app service worker.
 *
 * It caches the app shell only. Every /m/api/ request goes straight to the
 * network: alert data is never stored in the cache.
 */

const CACHE = "dbmon-m-shell-v1";
const SHELL = [
  "/m/",
  "/m/manifest.webmanifest",
  "/m/icons/icon-192.png",
  "/m/icons/icon-512.png",
  "/m/icons/apple-touch-icon.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => cache.addAll(SHELL))
      .then(() => self.skipWaiting())
      .catch(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((name) => name !== CACHE).map((name) => caches.delete(name))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/m/api/") || url.pathname.startsWith("/api/")) return;
  if (!url.pathname.startsWith("/m/")) return;

  if (request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put("/m/", copy)).catch(() => {});
          return response;
        })
        .catch(() => caches.match("/m/").then((cached) => cached ?? Response.error())),
    );
    return;
  }

  event.respondWith(
    caches.match(request).then((cached) => {
      if (cached) return cached;
      return fetch(request).then((response) => {
        if (response.ok) {
          const copy = response.clone();
          caches.open(CACHE).then((cache) => cache.put(request, copy)).catch(() => {});
        }
        return response;
      });
    }),
  );
});

self.addEventListener("push", (event) => {
  let payload = { text: "DBMON alert", job: "", kind: "alert", time: "" };
  try {
    if (event.data) payload = { ...payload, ...event.data.json() };
  } catch (error) {
    if (event.data) payload.text = event.data.text();
  }
  const title = payload.kind === "test" ? "DBMON test" : `DBMON: ${payload.kind}`;
  const options = {
    body: payload.text,
    icon: "/m/icons/icon-192.png",
    badge: "/m/icons/icon-192.png",
    tag: `${payload.kind}:${payload.job}:${payload.time}`,
    data: { url: "/m/" },
  };
  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        if (client.url.includes("/m/") && "focus" in client) return client.focus();
      }
      return self.clients.openWindow("/m/");
    }),
  );
});
