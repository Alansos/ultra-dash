// Tsukiyo service worker: installability plus an offline landing
// page. It only ever caches public files: the manifest, the icons,
// and the public landing page. Authenticated pages and API responses
// are never cached - another user's data in a shared cache would be
// wrong. The server marks the landing page with the
// X-Tsukiyo-Page: landing header; only a response carrying that
// header is cached, so a logged-in dashboard can never land in the
// cache. When offline, navigation to "/" serves the cached landing
// page when there is one, and every other failed navigation gets a
// plain offline page.

var CACHE_NAME = "tsukiyo-pwa-v2";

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
    "<title>Tsukiyo - you are offline</title>" +
    "<style>body{background:#0B0E12;color:#E8EDF5;" +
    "font-family:system-ui,sans-serif;max-width:560px;" +
    "margin:4rem auto;padding:0 1rem;line-height:1.55}" +
    "h1{font-size:1.25rem}a{color:#A8C7FA}</style></head>" +
    "<body><h1>You are offline</h1>" +
    "<p>Tsukiyo needs a connection to show your training. " +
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
        if (res.headers.get("X-Tsukiyo-Page") === "landing") {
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

// Push notifications (VAPID): the server sends a JSON payload with
// title, body and url. The notification opens the app at that URL
// when tapped - or focuses the tab if it is already open there.
self.addEventListener("push", function (event) {
  var data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (err) {
    data = {};
  }
  var title = data.title || "Tsukiyo";
  var body = data.body || "";
  var url = data.url || "/";
  event.waitUntil(
    self.registration.showNotification(title, {
      body: body,
      icon: "/static/icons/icon-192.png",
      badge: "/static/favicon.png",
      data: { url: url }
    })
  );
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  var url = (event.notification.data && event.notification.data.url) || "/";
  event.waitUntil(
    clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (list) {
      var target = new URL(url, self.location.origin).href;
      for (var i = 0; i < list.length; i++) {
        if (list[i].url === target) {
          return list[i].focus();
        }
      }
      return clients.openWindow(url);
    })
  );
});