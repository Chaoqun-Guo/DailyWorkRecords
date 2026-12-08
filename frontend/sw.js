const CACHE_NAME = "worklog-shell-v3";
const SHELL_ASSETS = [
  "/",
  "/manifest.json",
  "/icon.svg",
  "/css/variables.css",
  "/css/reset.css",
  "/css/layout.css",
  "/css/components.css",
  "/css/markdown.css",
  "/css/toast.css",
  "/css/responsive.css",
  "/vendor/markdown-it.min.js",
  "/vendor/dompurify.min.js",
  "/vendor/highlight.min.js",
  "/vendor/highlight.min.css",
  "/js/app.js",
];

self.addEventListener("install", (event) => {
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS).catch(() => {}))
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Strictly never cache API endpoints, plugin backends, or attachments
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/plugins/")) {
    return;
  }

  event.respondWith(
    fetch(req)
      .then((resp) => {
        if (resp && resp.status === 200) {
          const clone = resp.clone();
          caches.open(CACHE_NAME).then((c) => c.put(req, clone)).catch(() => {});
        }
        return resp;
      })
      .catch(() => caches.match(req))
  );
});
