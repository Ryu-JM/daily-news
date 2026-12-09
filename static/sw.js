// 앱 껍데기(HTML/CSS/JS)는 캐시, 데이터는 네트워크 우선 + 오프라인 시 마지막 응답 사용.
// 경로는 모두 상대 경로: 로컬 서버(/)와 GitHub Pages(/<repo>/) 양쪽에서 동작해야 한다.
const CACHE = "news-v2";
const SHELL = ["./", "static/style.css", "static/app.js", "static/icon.svg", "manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)));
  self.skipWaiting();
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  );
  self.clients.claim();
});

self.addEventListener("fetch", (e) => {
  const { request } = e;
  if (request.method !== "GET" || new URL(request.url).origin !== location.origin) return;

  e.respondWith(
    fetch(request)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(request, copy));
        }
        return res;
      })
      .catch(() => caches.match(request, { ignoreSearch: true }))
  );
});
