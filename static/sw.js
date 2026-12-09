// Lets browsers install Scan Station as an app. It caches nothing: scanning needs the server
// anyway, and a stale copy of the page would only confuse.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (event) => event.respondWith(fetch(event.request)));
