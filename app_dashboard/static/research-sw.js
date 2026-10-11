/* Static shell only. Never intercept or persist API, quotes, reports or balances. */
'use strict';
const CACHE = 'scanner-research-shell-v31';
const SHELL = ['/research', '/assets/research.css', '/assets/research.js', '/assets/research-icon.svg'];
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll(SHELL)));
});
self.addEventListener('activate', event => {
  event.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(key =>
    key.startsWith('scanner-research-shell-') && key !== CACHE).map(key => caches.delete(key)))));
});
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return;
  const navigation = event.request.mode === 'navigate' && ['/research', '/research/'].includes(url.pathname);
  if (!navigation && !SHELL.slice(1).includes(url.pathname)) return;
  // No skipWaiting/claim: an existing document keeps its matching asset version.
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    if (!navigation) {
      const saved = await cache.match(url.pathname);
      return saved || fetch(event.request);
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 3000);
    try {
      const response = await fetch(event.request, {signal: controller.signal, cache: 'no-store'});
      if (!response.ok) throw new Error('shell unavailable');
      return response;
    } catch (_) {
      const saved = await cache.match('/research');
      return saved || Response.error();
    } finally { clearTimeout(timeout); }
  })());
});
