const CACHE = "garmin-dashboard-v2.8";

self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (e) => {
  if (
    e.request.method !== "GET" ||
    e.request.url.includes("supabase.co") ||
    e.request.url.includes("generativelanguage.googleapis.com")
  ) {
    return;
  }
  e.respondWith(
    fetch(e.request).catch(async () => {
      const cached = await caches.match(e.request);
      return cached || new Response("Sin conexión", { status: 503, statusText: "Offline" });
    })
  );
});
