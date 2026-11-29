// UltraDash service worker: installability plus an offline landing
// page. It only ever caches public files: the manifest, the icons,
// and the public landing page. Authenticated pages and API responses
// are never cached - another user's data in a shared cache would be
// wrong. The server marks the landing page with the
// X-UltraDash-Page: landing header; only a response carrying that
// header is cached, so a logged-in dashboard can never land in the
// cache. When offline, navigation to "/" serves the cached landing
// page when there is one, and every other failed navigation gets a
// plain offline page.

var CACHE_NAME = "ultradash-pwa-v1";

var PRECACHE = [
  "/manifest.json",
  "/static/icons/icon-192.png",
  "/static/icons/icon-512.png",
  "/static/icons/icon-180.png"
];

self.addEventListener("install", function (event) {
  event.waitUntil(
    caches.open(CACHE_NAME).then(function (cache) {
      return cache.addAll(PRECACHE);
    })
  );
});

self.addEventListener("activate", function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (key) {
        return key !== CACHE_NAME;
      }).map(function (key) {
        return caches.delete(key);
      }));
    })
  );
});

function offlinePage() {
  return new Response(
    "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">" +
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">" +
    "<title>UltraDash - you are offline</title>" +
    "<style>body{background:#0E0E0E;color:#F2F2F2;" +
    "font-family:system-ui,sans-serif;max-width:560px;" +
    "margin:4rem auto;padding:0 1rem;line-height:1.55}" +
    "h1{font-size:1.25rem}a{color:#BEF264}</style></head>" +
    "<body><h1>You are offline</h1>" +
    "<p>UltraDash needs a connection to show your training. " +
    "Your runs are safe on the server - reconnect and reload.</p>" +
    "<p><a href=\"/\">Try again</a></p></body></html>",
    { headers: { "Content-Type": "text/html" } }
  );
}

self.addEventListener("fetch", function (event) {
  if (event.request.method !== "GET") return;
  var url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;
  // Public precached files (manifest, icons) come from the cache
  // first - they are the same for every user.
  if (PRECACHE.indexOf(url.pathname) !== -1) {
    event.respondWith(
      caches.match(event.request).then(function (cached) {
        return cached || fetch(event.request);
      })
    );
    return;
  }
  if (event.request.mode !== "navigate") return;
  if (url.pathname === "/") {
    event.respondWith(
      fetch(event.request).then(function (res) {
        if (res.headers.get("X-UltraDash-Page") === "landing") {
          var copy = res.clone();
          caches.open(CACHE_NAME).then(function (cache) {
            cache.put(event.request, copy);
          });
        }
        return res;
      }).catch(function () {
        return caches.match(event.request).then(function (cached) {
          return cached || offlinePage();
        });
      })
    );
    return;
  }
  event.respondWith(
    fetch(event.request).catch(function () {
      return offlinePage();
    })
  );
});