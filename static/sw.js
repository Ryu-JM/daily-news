// 앱 껍데기(HTML/CSS/JS)는 캐시, 데이터는 네트워크 우선 + 오프라인 시 마지막 응답 사용.
// 경로는 모두 상대 경로: 로컬 서버(/)와 GitHub Pages(/<repo>/) 양쪽에서 동작해야 한다.
const CACHE = "news-v7";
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

  // 캐시 키는 쿼리(?t=...)를 뺀 주소로: 폴링할 때마다 캐시 항목이 쌓이지 않게
  const url = new URL(request.url);
  url.search = "";
  const key = url.toString();

  e.respondWith(
    fetch(request)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(key, copy));
          return res;
        }
        // 배포 중 잠깐 404가 나는 경우 등: 캐시가 있으면 그것을, 없으면 원래 응답을
        return caches.match(key).then((cached) => cached || res);
      })
      .catch(() => caches.match(key).then((cached) => cached || Response.error()))
  );
});
