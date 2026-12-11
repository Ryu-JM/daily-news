const listEl = document.getElementById("list");
const metaEl = document.getElementById("meta");
const refreshBtn = document.getElementById("refresh");
const tpl = document.getElementById("card-tpl");
const VISITED_KEY = "visited-articles";
const STAR_KEY = "starred-articles";
const starCountEl = document.getElementById("star-count");

let state = { articles: [], category: "all" };
let pollTimer = null;

const visited = new Set(JSON.parse(localStorage.getItem(VISITED_KEY) || "[]"));

// 관심 뉴스: 다음 날 목록에서 사라져도 볼 수 있게 기사 전체를 이 기기에 저장한다 { id: {...article, saved_at} }
let starred = {};
try {
  starred = JSON.parse(localStorage.getItem(STAR_KEY) || "{}");
} catch {
  starred = {};
}

function saveStarred() {
  localStorage.setItem(STAR_KEY, JSON.stringify(starred));
  const n = Object.keys(starred).length;
  starCountEl.textContent = n ? ` ${n}` : "";
}

function toggleStar(article) {
  if (starred[article.id]) delete starred[article.id];
  else starred[article.id] = { ...article, saved_at: new Date().toISOString() };
  saveStarred();
}

function relativeTime(iso) {
  if (!iso) return "";
  const diff = (Date.now() - new Date(iso).getTime()) / 60000;
  if (diff < 1) return "방금 전";
  if (diff < 60) return `${Math.floor(diff)}분 전`;
  if (diff < 60 * 24) return `${Math.floor(diff / 60)}시간 전`;
  return `${Math.floor(diff / 60 / 24)}일 전`;
}

function formatDateTime(iso) {
  if (!iso) return "-";
  return new Date(iso).toLocaleString("ko-KR", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function render() {
  const starTab = state.category === "starred";
  const items = starTab
    ? Object.values(starred).sort((a, b) => (b.saved_at || "").localeCompare(a.saved_at || ""))
    : state.articles
        .filter((a) => state.category === "all" || a.category === state.category)
        .sort((a, b) => b.score - a.score);

  listEl.replaceChildren();
  if (items.length === 0) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = starTab
      ? "카드의 ☆를 누르면 관심 뉴스로 저장돼 여기에 모여요."
      : "표시할 뉴스가 없습니다. 새로고침을 눌러 보세요.";
    listEl.append(empty);
    return;
  }

  for (const a of items) {
    const node = tpl.content.firstElementChild.cloneNode(true);
    node.href = a.url;
    if (visited.has(a.id)) node.classList.add("visited");
    node.addEventListener("click", () => {
      visited.add(a.id);
      localStorage.setItem(VISITED_KEY, JSON.stringify([...visited].slice(-500)));
      node.classList.add("visited");
    });

    const star = node.querySelector(".star");
    const paintStar = () => {
      const on = Boolean(starred[a.id]);
      star.textContent = on ? "★" : "☆";
      star.classList.toggle("on", on);
      star.setAttribute("aria-pressed", String(on));
      star.setAttribute("aria-label", on ? "관심 뉴스에서 빼기" : "관심 뉴스로 저장");
    };
    paintStar();
    star.addEventListener("click", (e) => {
      e.preventDefault(); // 카드 링크로 이동하지 않게
      e.stopPropagation();
      toggleStar(a);
      if (starTab) render();
      else paintStar();
    });

    const badge = node.querySelector(".badge");
    badge.textContent = a.category === "security" ? "보안" : "IT";
    badge.classList.add(a.category);

    const score = node.querySelector(".score");
    score.textContent = `중요도 ${Number(a.score).toFixed(1)}`;
    if (a.score >= 8) score.classList.add("hot");

    // 영문 기사: 번역 제목을 크게, 원문 제목은 작게 표시
    node.querySelector(".card-title").textContent = a.title_ko || a.title;
    if (a.lang === "en") {
      node.querySelector(".lang").hidden = false;
      if (a.title_ko) {
        const orig = node.querySelector(".card-orig");
        orig.textContent = a.title;
        orig.hidden = false;
      }
    }
    node.querySelector(".card-summary").textContent = a.summary || a.snippet || "";

    // 선정 이유: LLM이 평가한 기사만 (키워드 점수 기사는 이유가 의미 없음)
    const llmScored = a.scored_by ? a.scored_by !== "keywords" : !/^(키워드|최신 기사)/.test(a.reason || "");
    if (llmScored && a.reason) {
      const reason = node.querySelector(".card-reason");
      reason.textContent = `💡 ${a.reason}`;
      reason.hidden = false;
    }

    // 같은 사건을 다룬 다른 매체 기사
    if (a.related && a.related.length) {
      const sources = [...new Set(a.related.map((r) => r.source))].join(", ");
      const related = node.querySelector(".card-related");
      related.textContent = `같은 소식 ${a.related.length}건 더 · ${sources}`;
      related.hidden = false;
    }
    const tags = node.querySelector(".tags");
    for (const t of a.tags || []) {
      const s = document.createElement("span");
      s.textContent = `#${t}`;
      tags.append(s);
    }
    node.querySelector(".source").textContent = a.source;
    node.querySelector(".time").textContent = starTab
      ? `저장 ${relativeTime(a.saved_at)}`
      : relativeTime(a.published);
    listEl.append(node);
  }
}

function setRunning(running) {
  refreshBtn.disabled = running;
  refreshBtn.classList.toggle("spinning", running);
  refreshBtn.querySelector("span").textContent = running ? "가져오는 중…" : "새로고침";
}

const CONFIG = window.NEWS_CONFIG || { mode: "server" };
const STATIC = CONFIG.mode === "static";
const TOKEN_KEY = "gh-dispatch-token";
let lastFetchedAt = null;
let staticRefresh = null; // { since, deadline } — GitHub 워크플로 완료 대기 중

async function fetchNews() {
  // static 모드: GitHub Pages CDN 캐시를 피하려고 쿼리를 붙인다
  const url = STATIC ? `news.json?t=${Date.now()}` : "api/news";
  const res = await fetch(url, { cache: "no-store" });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

const LAST_KEY = "last-news"; // 마지막으로 받은 news.json - 앱을 열자마자 보여주고, 연결 실패 시에도 유지
const RETRY_DELAYS = [2000, 5000, 15000, 30000];
let retryCount = 0;
let retryTimer = null;

function showData(data) {
  state.articles = data.articles || [];
  const method = { gemini: "Gemini 선별", claude: "Claude 선별", keywords: "키워드 선별" }[data.method] || "";
  const failed = Object.keys(data.feed_errors || {}).length;
  metaEl.textContent = [
    `업데이트 ${formatDateTime(data.fetched_at)}`,
    method,
    data.next_run ? `다음 자동 수집 ${formatDateTime(data.next_run)}` : "",
    failed ? `피드 ${failed}개 실패` : "",
    data.last_error ? `오류: ${data.last_error}` : "",
  ].filter(Boolean).join(" · ");
  render();
}

function onLoadFailed(error) {
  console.warn("뉴스 불러오기 실패", error);
  if (staticRefresh) return schedulePoll(); // 새로고침 대기 중이면 계속 폴링
  const hasData = state.articles.length > 0;
  const willRetry = retryCount < RETRY_DELAYS.length;
  if (willRetry) retryTimer = setTimeout(load, RETRY_DELAYS[retryCount++]);
  const status = willRetry ? "다시 연결하는 중…" : "인터넷 연결을 확인한 뒤 앱을 다시 열어 주세요";
  metaEl.textContent = hasData ? `연결이 불안정해 저장된 뉴스를 보여주는 중 · ${status}` : `뉴스를 불러오지 못했어요 · ${status}`;
  setRunning(false);
}

async function load() {
  clearTimeout(retryTimer);
  let data;
  try {
    data = await fetchNews();
  } catch (e) {
    return onLoadFailed(e);
  }
  retryCount = 0;
  lastFetchedAt = data.fetched_at;
  if (staticRefresh) {
    if (data.fetched_at !== staticRefresh.since) {
      staticRefresh = null;
    } else if (Date.now() > staticRefresh.deadline) {
      const auto = staticRefresh.auto;
      staticRefresh = null;
      if (!auto) alert("아직 새 결과가 반영되지 않았어요. GitHub Actions 실행 상태를 확인해 주세요.");
    } else {
      data.running = true;
    }
  }
  try {
    localStorage.setItem(LAST_KEY, JSON.stringify(data));
  } catch {
    // 저장 공간이 부족해도 화면 표시는 계속
  }
  setRunning(data.running);
  showData(data);
  if (data.running) schedulePoll();
  else maybeAutoRefresh(data);
}

// GitHub 예약 실행이 빠지거나 늦는 일이 잦다. 오늘 07시 이후 수집이 없으면 앱을 여는 순간
// 폰에 저장된 토큰으로 수집을 대신 요청한다 (토큰이 없으면 아무것도 하지 않음)
const AUTO_KEY = "auto-refresh-at";
const AUTO_HOUR = 7;

function morningMissing(data) {
  if (!data || !data.fetched_at) return false;
  const cutoff = new Date();
  cutoff.setHours(AUTO_HOUR, 0, 0, 0);
  return Date.now() >= cutoff.getTime() && new Date(data.fetched_at) < cutoff;
}

async function maybeAutoRefresh(data) {
  if (!STATIC || staticRefresh || !morningMissing(data)) return;
  if (!localStorage.getItem(TOKEN_KEY)) return;
  const last = Number(localStorage.getItem(AUTO_KEY) || 0);
  if (Date.now() - last < 20 * 60 * 1000) return; // 최근에 이미 요청했으면 중복 요청하지 않음
  localStorage.setItem(AUTO_KEY, String(Date.now()));
  const ok = await dispatchWorkflow({ silent: true }).catch(() => false);
  if (!ok) return;
  staticRefresh = { since: data.fetched_at, deadline: Date.now() + 8 * 60 * 1000, auto: true };
  setRunning(true);
  metaEl.textContent = "오늘 뉴스가 아직 없어 지금 가져오는 중… 2~5분 걸려요";
  schedulePoll();
}

// 앱을 열자마자 마지막으로 받은 뉴스를 먼저 보여준다 (네트워크 응답 전, 오프라인일 때도)
function showCached() {
  try {
    const cached = JSON.parse(localStorage.getItem(LAST_KEY) || "null");
    if (cached) showData(cached);
  } catch {
    localStorage.removeItem(LAST_KEY);
  }
}

function schedulePoll() {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(load, STATIC ? 15000 : 2000);
}

function getToken() {
  let token = localStorage.getItem(TOKEN_KEY);
  if (!token) {
    token = prompt(
      "새로고침은 GitHub에서 수집 작업을 실행합니다.\n" +
        `${CONFIG.repo} 저장소의 Actions 쓰기 권한만 가진 GitHub 토큰을 입력하세요.\n` +
        "(이 기기에만 저장됩니다)"
    );
    if (token) localStorage.setItem(TOKEN_KEY, token.trim());
  }
  return token && token.trim();
}

async function dispatchWorkflow({ silent = false } = {}) {
  const token = silent ? localStorage.getItem(TOKEN_KEY) : getToken();
  if (!token) return false;
  const res = await fetch(
    `https://api.github.com/repos/${CONFIG.repo}/actions/workflows/${CONFIG.workflow}/dispatches`,
    {
      method: "POST",
      headers: {
        Authorization: `Bearer ${token}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
      },
      body: JSON.stringify({ ref: CONFIG.branch }),
    }
  );
  if (res.status === 204) return true;
  if (silent) return false; // 자동 요청 실패는 조용히 넘어간다 (수동 새로고침에서 안내)
  if (res.status === 401 || res.status === 403 || res.status === 404) {
    localStorage.removeItem(TOKEN_KEY);
    alert(`토큰이 유효하지 않거나 권한이 없어요 (HTTP ${res.status}). 다시 눌러 새 토큰을 입력하세요.`);
  } else {
    alert(`수집 요청 실패 (HTTP ${res.status})`);
  }
  return false;
}

refreshBtn.addEventListener("click", async () => {
  setRunning(true);
  if (STATIC) {
    const ok = await dispatchWorkflow().catch(() => false);
    if (!ok) return setRunning(false);
    staticRefresh = { since: lastFetchedAt, deadline: Date.now() + 8 * 60 * 1000 };
    metaEl.textContent = "GitHub에서 수집 중… 보통 2~3분 걸려요";
  } else {
    await fetch("api/refresh", { method: "POST" });
  }
  schedulePoll();
});

// 토큰 재설정: 새로고침 버튼 길게 누르기
let pressTimer = null;
refreshBtn.addEventListener("pointerdown", () => {
  if (!STATIC) return;
  pressTimer = setTimeout(() => {
    if (confirm("저장된 GitHub 토큰을 지울까요?")) localStorage.removeItem(TOKEN_KEY);
  }, 1200);
});
["pointerup", "pointerleave"].forEach((ev) => refreshBtn.addEventListener(ev, () => clearTimeout(pressTimer)));

document.querySelectorAll(".tab").forEach((tab) =>
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    tab.classList.add("active");
    state.category = tab.dataset.cat;
    render();
  })
);

// 앱을 다시 열었을 때(백그라운드 → 포그라운드) 최신 데이터로 갱신
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") saveStarred();
showCached();
load();
});

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("sw.js").catch(() => {});
}

load();
