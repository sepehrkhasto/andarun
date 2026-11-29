"""Installable app support: the manifest and the service worker.

The service worker only keeps copies of the site's own static files (script,
style, font, icons) so the app opens quickly from the home screen. It never
touches pages or the API, so no message, name or page of the room is ever
stored by it.
"""
import json

from django.conf import settings
from django.http import HttpResponse
from django.templatetags.static import static
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET

SW_VERSION = "1"


@require_GET
@cache_control(public=True, max_age=3600)
def manifest(request):
    data = {
        "name": "اندرون",
        "short_name": "اندرون",
        "description": "چت‌روم خصوصی",
        "lang": "fa",
        "dir": "rtl",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#E9EDF0",
        "theme_color": "#E9EDF0",
        "icons": [
            {"src": static("icons/icon-192.png"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": static("icons/icon-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": static("icons/icon-maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return HttpResponse(json.dumps(data, ensure_ascii=False), content_type="application/manifest+json")


SERVICE_WORKER = """\
// andarun service worker v%(version)s
// Keeps copies of static files only. Pages and the API always go to the network.
const CACHE = "andarun-static-v%(version)s";
const STATIC = "%(static_url)s";

self.addEventListener("install", (event) => { self.skipWaiting(); });

self.addEventListener("activate", (event) => {
    event.waitUntil((async () => {
        for (const name of await caches.keys()) if (name !== CACHE) await caches.delete(name);
        await self.clients.claim();
    })());
});

// A tap on a notification brings the app forward.
self.addEventListener("notificationclick", (event) => {
    event.notification.close();
    event.waitUntil((async () => {
        const all = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
        for (const client of all) {
            if ("focus" in client) return client.focus();
        }
        return self.clients.openWindow("/");
    })());
});

self.addEventListener("fetch", (event) => {
    const request = event.request;
    if (request.method !== "GET") return;
    const url = new URL(request.url);
    if (url.origin !== self.location.origin || !url.pathname.startsWith(STATIC)) return;
    event.respondWith((async () => {
        const cache = await caches.open(CACHE);
        const hit = await cache.match(request);
        if (hit) return hit;
        const response = await fetch(request);
        if (response.ok) cache.put(request, response.clone());
        return response;
    })());
});
"""


@require_GET
def service_worker(request):
    body = SERVICE_WORKER % {"version": SW_VERSION, "static_url": "/" + settings.STATIC_URL.strip("/") + "/"}
    response = HttpResponse(body, content_type="text/javascript; charset=utf-8")
    response["Cache-Control"] = "no-cache"
    response["Service-Worker-Allowed"] = "/"
    return response
