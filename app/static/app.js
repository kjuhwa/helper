const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => {
  const n = Object.assign(document.createElement(tag), props);
  kids.forEach((k) => n.append(k));
  return n;
};

// ---- health ----
fetch("/api/health").then((r) => r.json()).then((h) => {
  const parts = [`로컬 Claude CLI · 모델: ${h.model}`];
  const box = $("health");
  box.textContent = parts.join(" · ");
  if (!h.claude_cli) box.append(el("span", { className: "bad", textContent: " · Claude Code CLI(claude) 없음 — 설치 후 로그인 필요" }));
  if (!h.ffmpeg) box.append(el("span", { className: "bad", textContent: " · ffmpeg 없음" }));
}).catch(() => {});

// ---- url input ----
const urlOk = () => /^https?:\/\/\S+$/i.test($("url").value.trim());
const isMixed = (u) => { try { const q = new URL(u).searchParams; return q.has("v") && q.has("list"); } catch { return false; } };
$("url").addEventListener("input", () => {
  $("go").disabled = !urlOk();
  $("whole-wrap").classList.toggle("hidden", !isMixed($("url").value.trim()));
});
$("url").addEventListener("keydown", (e) => { if (e.key === "Enter" && urlOk()) $("go").click(); });
$("hint").addEventListener("keydown", (e) => { if (e.key === "Enter" && urlOk()) $("go").click(); });

// ---- run ----
$("go").addEventListener("click", async () => {
  if (!urlOk()) return;
  if (!confirmLeave()) return;
  $("go").disabled = true;
  current = null;
  setDirty(false);
  $("result").classList.add("hidden");
  $("batch").classList.add("hidden");
  batchId = null;
  $("progress").classList.remove("hidden");
  $("perr").classList.add("hidden");
  renderSteps({ steps: [], status: "upload", label: "URL 확인 중… (재생목록이면 영상 목록을 읽습니다)" });
  try {
    const r = await fetch("/api/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        url: $("url").value.trim(), hint: $("hint").value, force: $("force").checked,
        whole_playlist: isMixed($("url").value.trim()) && $("whole").checked,
      }),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
    const data = await r.json();
    if (data.kind === "batch") {
      $("progress").classList.add("hidden");
      $("go").disabled = false;
      startBatch(data);
    } else {
      poll(data.id);
    }
  } catch (e) {
    showError(`요청 실패: ${e.message}`);
  }
});

function renderSteps(job) {
  const ol = $("steps");
  ol.replaceChildren();
  if (job.status === "upload") { ol.append(el("li", { className: "active", textContent: job.label })); return; }
  const keys = job.steps.map((s) => s.key);
  const cur = job.status === "done" ? keys.length : keys.indexOf(job.status);
  job.steps.forEach((s, i) => {
    const cls = i < cur || job.status === "done" ? "done" : i === cur ? "active" : "";
    ol.append(el("li", { className: cls, textContent: s.label }));
  });
  if (job.cached) ol.append(el("li", { className: "done", textContent: "보관함에 있던 결과를 불러왔습니다 (새로 분석하려면 '캐시 무시' 체크)" }));
}

function showError(msg) {
  $("perr").textContent = msg;
  $("perr").classList.remove("hidden");
  $("go").disabled = false;
}

async function poll(id) {
  try {
    const job = await (await fetch(`/api/jobs/${id}`)).json();
    renderSteps(job);
    if (job.status === "error") return showError(job.error);
    if (job.status === "done") {
      $("go").disabled = false;
      refreshLibCount();
      return openAnalysis(job.analysis_id, "new");
    }
  } catch (e) { /* 일시적 오류는 재시도 */ }
  setTimeout(() => poll(id), 1200);
}

// ---- result ----
const CONF_LABEL = { high: "높음", medium: "중간", guess: "추정", low: "낮음", none: "실패" };

function renderTitles(titles, selected) {
  const sel = Math.max(0, titles.indexOf(selected));
  $("titles").replaceChildren(...titles.map((t, i) => {
    const radio = el("input", { type: "radio", name: "title-pick", checked: i === sel, title: "이 제목 사용" });
    const input = el("input", { type: "text", value: t, className: "title-input" });
    const count = el("span", { className: "count" });
    const upd = () => (count.textContent = `${input.value.length}/100`);
    input.addEventListener("input", () => { upd(); markDirty(); });
    radio.addEventListener("change", markDirty);
    upd();
    return el("div", { className: "title-row" }, radio, input, count, copyBtn(() => input.value));
  }));
}

// 오디오 인식이 안 됐어도 제목·셋리스트 등 다른 근거로 곡이 확인됐는지
function songConfirmed(m) {
  if (m.song_confidence) return m.song_confidence === "high";
  // 예전 결과: 근거 표에서 곡 제목 항목이 "높음"이면 확인된 것으로 봄
  return (m.evidence || []).some((e) => /title|곡|song/i.test(e.field) && e.confidence === "high");
}
const OLD_NO_AUDIO_WARNING = "오디오로 노래를 특정하지 못했습니다";

function renderBadge(rc, m) {
  const badge = $("recog");
  const songs = rc.songs || [];
  if (rc.match) {
    const extra = songs.length > 1 ? ` · ${songs.length}곡 인식 (메들리?)` : "";
    badge.className = `badge ${rc.confidence || "low"}`;
    badge.textContent = `오디오 인식 ${rc.votes}/${rc.total} 구간 일치${extra}`;
    badge.title = songs.map((x) => `${x.artist} - ${x.title} (${x.votes}구간)`).join("\n");
  } else if (songConfirmed(m)) {
    badge.className = "badge info";
    badge.textContent = "오디오 미인식 · 제목/웹으로 확인됨";
    badge.title = (m.song_basis ? m.song_basis + "\n\n" : "") +
      "라이브·직캠·커버 무대는 원곡 음원과 소리가 달라 Shazam이 못 찾는 경우가 많습니다.";
  } else {
    badge.className = "badge none";
    badge.textContent = "오디오 미인식 · 추정";
    badge.title = "오디오로도, 다른 근거로도 곡을 확실히 확인하지 못했습니다. 곡 정보를 꼭 확인하세요.";
  }
}

function renderResult(res) {
  const m = res.meta;
  $("result").classList.remove("hidden");

  const confirmed = !(res.recognition || {}).match && songConfirmed(m);
  const warnList = (m.warnings || []).filter((w) => !(confirmed && w.startsWith(OLD_NO_AUDIO_WARNING)));
  const warns = warnList.map((w) => el("div", { className: "warn", textContent: "⚠ " + w }));
  if (warns.length > 2) {
    const more = el("details", { className: "warn-more" }, el("summary", { textContent: `경고 ${warns.length - 2}개 더 보기` }), ...warns.slice(2));
    $("warnings").replaceChildren(...warns.slice(0, 2), more);
  } else {
    $("warnings").replaceChildren(...warns);
  }

  renderBadge(res.recognition || {}, m);

  const s = m.song || {};
  const heard = ((res.recognition || {}).songs || []).map((x) => `${x.artist} - ${x.title}`).join(", ");
  const rows = [
    ["곡", [s.title_ko, s.title_en].filter(Boolean).join(" / ")],
    ["아티스트", [s.artist_ko, s.artist_en].filter(Boolean).join(" / ")],
    ["멤버", (s.members || []).join(", ")],
    ["앨범", s.album], ["발매일", s.release_date], ["크레딧", s.credits],
  ];
  if (m.song_basis) rows.push(["곡 확인 근거", m.song_basis]);
  if (heard) rows.push(["오디오로 들린 곡", heard]);
  $("song").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", { textContent: k }), el("dd", { textContent: v || "—" })]));

  renderTitles(m.title_candidates || [], m.selected_title);

  $("desc").value = m.description || "";
  $("tags").value = (m.tags || []).join(", ");
  $("hashtags").value = (m.hashtags || []).join(" ");
  $("category").textContent = m.category || "";
  $("vtype").textContent = m.video_type || "";
  updateCounts();

  const tb = $("evidence").querySelector("tbody");
  tb.replaceChildren(...(m.evidence || []).map((e) => el("tr", {},
    el("td", { textContent: e.field }), el("td", { textContent: e.value }),
    el("td", { className: e.confidence, textContent: CONF_LABEL[e.confidence] || e.confidence }),
    el("td", { textContent: e.basis }))));
  $("sources").replaceChildren(...(res.sources || []).map((s) =>
    el("li", {}, el("a", { href: s.url, target: "_blank", rel: "noopener", textContent: s.title || s.url }))));
  $("vision").textContent = JSON.stringify(res.vision, null, 2);
  $("notes").textContent = res.research_notes || "";
}

function tagsLength(str) {
  const tags = str.split(",").map((t) => t.trim()).filter(Boolean);
  if (!tags.length) return 0;
  return tags.reduce((n, t) => n + t.length + (t.includes(" ") ? 2 : 0), 0) + tags.length - 1;
}
function updateCounts() {
  $("desc-count").textContent = $("desc").value.length;
  const n = tagsLength($("tags").value);
  $("tags-count").textContent = n;
  $("tags-count").style.color = n > 500 ? "var(--err)" : "";
}
$("desc").addEventListener("input", () => { updateCounts(); markDirty(); });
$("tags").addEventListener("input", () => { updateCounts(); markDirty(); });
$("hashtags").addEventListener("input", markDirty);
$("r-memo").addEventListener("input", markDirty);
$("r-status").addEventListener("change", markDirty);

function copyBtn(get) {
  const b = el("button", { className: "copy", textContent: "복사" });
  b.addEventListener("click", () => copy(get(), b));
  return b;
}
async function copy(text, btn) {
  try { await navigator.clipboard.writeText(text); } catch {
    const t = el("textarea", { value: text }); document.body.append(t); t.select();
    document.execCommand("copy"); t.remove();
  }
  btn.classList.add("done"); btn.textContent = "복사됨";
  setTimeout(() => { btn.classList.remove("done"); btn.textContent = "복사"; }, 1500);
}
document.querySelectorAll("button.copy[data-target]").forEach((b) =>
  b.addEventListener("click", () => copy($(b.dataset.target).value, b)));

// ================= 보관함 =================
const STATUS_LABEL = { draft: "초안", uploaded: "업로드 완료", hold: "보류" };
let current = null;   // 지금 화면에 띄운 보관함 항목
let dirty = false;

function fmtDate(sec) {
  const d = new Date(sec * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function showView(view) {
  const fromBatch = view === "detail" && current && current.from === "batch";
  $("tab-new").classList.toggle("active", view === "new" || fromBatch);
  $("tab-lib").classList.toggle("active", view === "lib" || (view === "detail" && !fromBatch));
  $("view-new").classList.toggle("hidden", view !== "new");
  $("view-lib").classList.toggle("hidden", view !== "lib");
  $("result").classList.toggle("hidden", !(view === "detail" || (view === "new" && current && current.from === "new")));
  $("r-back").classList.toggle("hidden", view !== "detail");
  $("r-back").textContent = fromBatch ? "← 재생목록" : "← 보관함";
  if (view === "lib") loadLibrary();
}

function confirmLeave() {
  return !dirty || confirm("저장하지 않은 변경 사항이 있습니다. 버리고 이동할까요?");
}

document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  if (!confirmLeave()) return;
  setDirty(false);
  if (current && current.from !== "new") current = null;
  // 보관함을 보고 있을 때 탭을 다시 누르면 재생목록 목록으로
  if (b.dataset.view === "lib" && !$("view-lib").classList.contains("hidden")) { libFolder = null; libShorts = ""; }
  showView(b.dataset.view);
}));
$("r-back").addEventListener("click", () => {
  if (!confirmLeave()) return;
  const from = current && current.from;
  setDirty(false);
  current = null;
  showView(from === "batch" ? "new" : "lib");
});

async function refreshLibCount() {
  try {
    const items = await (await fetch("/api/analyses")).json();
    $("lib-count").textContent = items.length ? items.length : "";
  } catch { /* ignore */ }
}

let qTimer;
$("lib-q").addEventListener("input", () => { clearTimeout(qTimer); qTimer = setTimeout(loadLibrary, 250); });
$("lib-status").addEventListener("change", loadLibrary);
$("lib-applied").addEventListener("change", loadLibrary);

// 유튜브 반영 여부. 반영 뒤에 또 고쳤다면 유튜브 쪽이 옛날 내용이므로 따로 표시한다.
function applyState(a) {
  if (!a.applied_at) return null;
  const stale = a.updated_at - a.applied_at > 1;
  return stale
    ? { cls: "applied stale", label: "재적용 필요", title: `유튜브 반영 ${fmtDate(a.applied_at)} 이후에 수정했습니다` }
    : { cls: "applied", label: "적용됨", title: `유튜브 반영 ${fmtDate(a.applied_at)}` };
}

// 보관함은 재생목록별 폴더로 묶어 보여 준다. null = 폴더 목록, 문자열 = 그 재생목록 ("" = 개별 영상)
let libFolder = null;
let libShorts = "";      // "public" | "private" = 만든 숏츠를 공개 여부로 나눠 보는 '숏츠' 폴더
let mashupPicked = new Set();
const SINGLES = "개별 영상";
const folderName = (p) => p || SINGLES;

$("lib-up").addEventListener("click", () => { libFolder = null; libShorts = ""; mashupPicked.clear(); loadLibrary(); window.scrollTo(0, 0); });

function libThumb(src) {
  return src ? el("img", { className: "thumb", src, alt: "", loading: "lazy" }) : el("div", { className: "thumb" });
}

function folderSummary(items) {
  const n = (f) => items.filter(f).length;
  const up = n((a) => a.status === "uploaded");
  const applied = n((a) => a.applied_at);
  const stale = n((a) => a.applied_at && a.updated_at - a.applied_at > 1);
  const unknown = n((a) => !a.song);
  const shorts = items.reduce((t, a) => t + (a.shorts || 0), 0);
  return [`${items.length}개`, up && `업로드 완료 ${up}`, applied && `유튜브 적용 ${applied}`,
          stale && `재적용 필요 ${stale}`, shorts && `숏츠 ${shorts}`,
          unknown && `노래 미확인 ${unknown}`].filter(Boolean).join(" · ");
}

function itemCard(a, idx, showPlaylist, pickable = false) {
  let sub = [fmtDate(a.created_at), a.hint && `힌트: ${a.hint}`, a.memo && `메모: ${a.memo}`].filter(Boolean).join(" · ");
  if (showPlaylist && a.playlist) sub = `재생목록: ${a.playlist} · ${sub}`;
  const main = el("div", { className: "lib-main" },
    el("div", { className: "lib-title", textContent: a.title || a.url }),
    el("div", { className: "lib-song", textContent: a.song ? `♪ ${a.song}` : "노래 미확인" }),
    el("div", { className: "muted small", textContent: sub }));
  const ap = applyState(a);
  const badges = el("div", { className: "lib-badges" },
    el("span", { className: `status ${a.status}`, textContent: STATUS_LABEL[a.status] || a.status }));
  if (ap) badges.append(el("span", { className: `status ${ap.cls}`, textContent: ap.label, title: ap.title }));
  if (a.shorts) {
    const left = a.shorts - a.shorts_uploaded;
    badges.append(el("span", { className: `status shorts${left ? " pending" : ""}`,
      textContent: `숏츠 ${a.shorts}`,
      title: `숏츠 ${a.shorts}개 · 유튜브 업로드 ${a.shorts_uploaded}개` + (left ? ` · 업로드 안 됨 ${left}개` : "") }));
  }
  const card = el("div", { className: "card lib-item" });
  if (pickable) {
    const chk = el("input", { type: "checkbox", className: "lib-pick", checked: mashupPicked.has(a.id),
      title: "모음집 숏츠에 넣을 영상 선택 (선택 안 하면 자동으로 고릅니다)" });
    chk.addEventListener("click", (e) => e.stopPropagation());
    chk.addEventListener("change", () => {
      if (chk.checked) mashupPicked.add(a.id); else mashupPicked.delete(a.id);
      updateMashupBtn();
    });
    card.append(chk);
  }
  if (idx) card.append(el("span", { className: "idx", textContent: idx }));
  card.append(libThumb(a.thumbnail), main, badges);
  card.addEventListener("click", () => openAnalysis(a.id, "lib"));
  return card;
}

function folderCard(name, items) {
  const latest = Math.max(...items.map((a) => a.created_at));
  const main = el("div", { className: "lib-main" },
    el("div", { className: "lib-title", textContent: folderName(name) }),
    el("div", { className: "lib-song", textContent: folderSummary(items) }),
    el("div", { className: "muted small", textContent: `최근 분석 ${fmtDate(latest)}` }));
  const card = el("div", { className: "card lib-item lib-folder" },
    libThumb((items.find((a) => a.thumbnail) || {}).thumbnail), main);
  card.addEventListener("click", () => { libFolder = name; mashupPicked.clear(); loadLibrary(); window.scrollTo(0, 0); });
  return card;
}

let libSeq = 0;
async function loadLibrary() {
  if ($("lib-q").value.trim()) libShorts = "";      // 검색은 전체 영상에서
  if (libShorts) return loadShortsFolder();
  $("lib-refresh-status").classList.add("hidden");
  const seq = ++libSeq;
  const q = $("lib-q").value.trim();
  const qs = new URLSearchParams({ q, status: $("lib-status").value, applied: $("lib-applied").value });
  const items = await (await fetch(`/api/analyses?${qs}`)).json();
  if (seq !== libSeq) return;   // 더 최근 요청의 결과를 덮어쓰지 않도록

  const groups = new Map();     // 최근 분석한 재생목록이 위로 (items는 최신순)
  for (const a of items) {
    if (!groups.has(a.playlist)) groups.set(a.playlist, []);
    groups.get(a.playlist).push(a);
  }
  // 고른 재생목록이 필터에 걸려 비었으면 폴더 목록으로
  if (libFolder !== null && !groups.has(libFolder) && !q) libFolder = null;

  const inFolder = libFolder !== null && !q;
  $("lib-crumb").classList.toggle("hidden", !inFolder);
  $("lib-empty").classList.toggle("hidden", items.length > 0);

  if (q) {                      // 검색은 재생목록을 가로질러 바로 영상으로
    $("lib-mashup").classList.add("hidden");
    $("lib-mashup-box").classList.add("hidden");
    $("lib-list").replaceChildren(...items.map((a) => itemCard(a, 0, true)));
  } else if (inFolder) {
    // 재생목록 안에서는 분석한 순서(= 재생목록 순서)대로
    const list = [...groups.get(libFolder)].sort((x, y) => x.created_at - y.created_at);
    $("lib-folder").textContent = folderName(libFolder);
    $("lib-folder-sum").textContent = folderSummary(list);
    $("lib-list").replaceChildren(...list.map((a, i) => itemCard(a, i + 1, false, true)));
    renderApplyAll(list);
    loadMashups(list);
  } else {
    $("lib-mashup").classList.add("hidden");
    $("lib-mashup-box").classList.add("hidden");
    const names = [...groups.keys()].sort((x, y) => (x === "") - (y === ""));   // 개별 영상은 맨 아래
    $("lib-list").replaceChildren(...names.map((n) => folderCard(n, groups.get(n))));
    // 만든 숏츠는 맨 위 '모음집 숏츠' / '숏츠 · 공개됨' / '숏츠 · 비공개' 폴더에 모아 보여 준다
    const clips = await (await fetch("/api/clips")).json();
    if (seq !== libSeq) return;
    const singles = clips.filter((c) => !c.kind);
    const mashups = clips.filter((c) => c.kind === "mashup");
    const styled = clips.filter((c) => STYLE_NAME[c.kind]);
    const folders = [];
    if (styled.length) folders.push(styleFolderCard(styled));
    if (mashups.length) folders.push(mashupFolderCard(mashups));
    if (singles.length) folders.push(shortsFolderCard("public", singles), shortsFolderCard("private", singles));
    if (folders.length) $("lib-list").prepend(...folders);
  }
}

// ---- 보관함 '숏츠' 폴더 ----

// 공개됨 = 유튜브에서 공개 상태이거나, 공개 예약 시각이 지난 것. 나머지(비공개·예약 대기·업로드 안 됨)는 비공개
const isPublicShort = (c) => c.privacy === "public" ||
  (c.privacy !== "missing" && c.publish_at > 0 && c.publish_at * 1000 <= Date.now());
const SHORTS_KIND = { public: "숏츠 · 공개됨", private: "숏츠 · 비공개", mashup: "모음집 숏츠", style: "새 스타일 숏츠" };
// 새 스타일 시험 숏츠 (2026-12-14): kind 별 이름
const STYLE_NAME = { loop: "루프 킬링파트", xedit: "교차편집", fx: "무대 연출 모음" };
let libStyle = "";   // 새 스타일 폴더 안 거르기 ("" = 전체)

function shortsSummary(kind, list) {
  if (kind === "public") return [`${list.length}개`, "유튜브에 공개된 숏츠"].join(" · ");
  const pub = kind === "mashup" || kind === "style" ? list.filter(isPublicShort).length : 0;
  const sched = list.filter((c) => !isPublicShort(c) && c.youtube_id && c.publish_at * 1000 > Date.now()).length;
  const notUp = list.filter((c) => !c.youtube_id).length;
  const priv = list.length - pub - sched - notUp;
  return [`${list.length}개`, pub && `공개됨 ${pub}`, sched && `공개 예약 ${sched}`,
    priv && `비공개 ${priv}`, notUp && `업로드 안 됨 ${notUp}`].filter(Boolean).join(" · ");
}

function shortsFolderCard(kind, clips) {
  const list = clips.filter((c) => (kind === "public") === isPublicShort(c));
  const main = el("div", { className: "lib-main" },
    el("div", { className: "lib-title", textContent: SHORTS_KIND[kind] }),
    el("div", { className: "lib-song", textContent: shortsSummary(kind, list) }),
    el("div", { className: "muted small", textContent: kind === "public" ? "공개된 숏츠를 최근 공개 순으로 봅니다"
      : "아직 공개 전인 숏츠(공개 예약 포함)를 최신순으로 봅니다" }));
  const card = el("div", { className: "card lib-item lib-folder lib-shorts-folder" },
    libThumb((list.find((c) => c.thumbnail) || {}).thumbnail), main);
  card.addEventListener("click", () => { libShorts = kind; loadShortsFolder(); window.scrollTo(0, 0); });
  return card;
}

function styleFolderCard(list) {
  const count = Object.keys(STYLE_NAME).map((k) => `${STYLE_NAME[k]} ${list.filter((c) => c.kind === k).length}`);
  const main = el("div", { className: "lib-main" },
    el("div", { className: "lib-title", textContent: SHORTS_KIND.style }),
    el("div", { className: "lib-song", textContent: shortsSummary("style", list) }),
    el("div", { className: "muted small", textContent: `${count.join(" · ")} — 공개 예약 순으로 봅니다` }));
  const card = el("div", { className: "card lib-item lib-folder lib-style-folder" },
    libThumb(list[0] ? `/api/clips/${list[0].id}/thumb` : ""), main);
  card.addEventListener("click", () => { libShorts = "style"; libStyle = ""; loadShortsFolder(); window.scrollTo(0, 0); });
  return card;
}

function mashupFolderCard(mashups) {
  const latest = mashups[0];
  const main = el("div", { className: "lib-main" },
    el("div", { className: "lib-title", textContent: SHORTS_KIND.mashup }),
    el("div", { className: "lib-song", textContent: shortsSummary("mashup", mashups) }),
    el("div", { className: "muted small", textContent: "여러 영상 하이라이트를 하나로 합친 모음집 숏츠를 최신순으로 봅니다" }));
  const card = el("div", { className: "card lib-item lib-folder lib-mashup-folder" },
    libThumb((latest && latest.thumbnail) || ""), main);
  card.addEventListener("click", () => { libShorts = "mashup"; loadShortsFolder(); window.scrollTo(0, 0); });
  return card;
}

function shortBadge(c) {
  if (!c.youtube_id) return ["업로드 안 됨", " pending"];
  if (c.privacy === "missing") return ["유튜브에 없음", " pending"];
  if (isPublicShort(c)) return ["공개됨", ""];
  if (c.publish_at > 0) return [`공개 예약 ${fmtDate(c.publish_at)}`, " scheduled"];
  return [c.privacy === "unlisted" ? "일부 공개" : "비공개", " private"];
}

function shortCaptionText(c) {
  try {
    const cap = JSON.parse(c.captions || "{}");
    if (c.kind === "mashup" && cap.cuts && cap.cuts.length) {
      return cap.cuts.map((x, i) => `${i + 1}. ${x.song || x.title}`).join(" · ");
    }
    return (cap.comments || []).map((x) => x.text).join(" → ") || cap.comment || "";
  } catch { return ""; }
}

function styleSources(c) {
  try { return JSON.parse(c.sources || "[]"); } catch { return []; }
}

function shortCard(c) {
  const isMashup = c.kind === "mashup";
  const style = STYLE_NAME[c.kind];
  const srcs = style ? styleSources(c) : [];
  const metaLine = style
    ? [`총 ${Math.round(c.length)}초`, c.kind === "fx" ? `${srcs.length}컷` : c.kind === "xedit" ? `무대 ${srcs.length}개` : "",
       `만든 날 ${fmtDate(c.created_at)}`, c.playlist && `재생목록: ${c.playlist}`]
    : isMashup
    ? [`총 ${Math.round(c.length)}초`, fmtDate(c.created_at), c.playlist && `재생목록: ${c.playlist}`]
    : [`${mmss(c.start)}–${mmss(c.start + c.length)}`, fmtDate(c.created_at),
       c.playlist && `재생목록: ${c.playlist}`, `원본: ${c.source_title}`];
  const main = el("div", { className: "lib-main" },
    el("div", { className: "lib-title", textContent: c.title || c.source_title }),
    el("div", { className: "lib-song", textContent: style
      ? [...new Set(srcs.map((x) => x.song || x.title))].map((x) => `♪ ${x}`).join(" · ")
      : shortCaptionText(c) || (c.source_song ? `♪ ${c.source_song}` : "") }),
    el("div", { className: "muted small", textContent: metaLine.filter(Boolean).join(" · ") }));
  const badges = el("div", { className: "lib-badges" },
    el("span", { className: `status shorts${shortBadge(c)[1]}`, textContent: shortBadge(c)[0] }));
  if (isMashup) badges.append(el("span", { className: "status shorts mashup-tag", textContent: "모음집" }));
  if (style) badges.append(el("span", { className: `status shorts style-tag style-${c.kind}`, textContent: style }));
  const links = el("div", { className: "links small" });
  if (c.youtube_id) {
    links.append(el("a", { href: `https://www.youtube.com/shorts/${c.youtube_id}`,
      target: "_blank", rel: "noopener", textContent: "유튜브에서 보기" }));
    if (isMashup || style) {
      links.append(el("a", { href: `https://studio.youtube.com/video/${c.youtube_id}/edit`,
        target: "_blank", rel: "noopener", textContent: style ? "Studio에서 열기" : "Studio에서 공개하기" }));
    }
  } else if (c.path) {
    const up = el("button", { className: "ghost", textContent: c.error ? "다시 업로드" : "업로드" });
    up.addEventListener("click", async (e) => {
      e.stopPropagation();
      if (!ytStatus || !ytStatus.connected) { location.href = "/api/youtube/auth"; return; }
      if (!confirm(`이 숏츠를 ${ytStatus.channel} 채널에 비공개로 올립니다 (할당량 100 사용). 계속할까요?`)) return;
      up.disabled = true; up.textContent = "업로드 중…";
      const r = await fetch(`/api/clips/${c.id}/upload`, { method: "POST" });
      if (!r.ok) alertBox(`숏츠 업로드 실패: ${(await r.json().catch(() => ({}))).detail || r.statusText}`);
      loadShortsFolder();
    });
    links.append(up);
  }
  links.append(el("a", { href: `/api/clips/${c.id}/file`, textContent: "파일 받기" }));
  links.querySelectorAll("a").forEach((x) => x.addEventListener("click", (e) => e.stopPropagation()));
  main.append(links);
  const card = el("div", { className: "card lib-item" });
  card.append(el("img", { className: "thumb short-thumb", src: `/api/clips/${c.id}/thumb`, alt: "", loading: "lazy" }), main, badges);
  card.addEventListener("click", () => {
    if (isMashup && c.playlist !== undefined) {
      libShorts = ""; libFolder = c.playlist; mashupPicked.clear(); loadLibrary(); window.scrollTo(0, 0);
    } else {
      openAnalysis(c.analysis_id, "lib");
    }
  });
  return card;
}

async function loadShortsFolder() {
  const seq = ++libSeq;
  const kind = libShorts;
  const all = await (await fetch("/api/clips")).json();
  if (seq !== libSeq) return;
  let clips;
  if (kind === "mashup") {
    clips = all.filter((c) => c.kind === "mashup");
  } else if (kind === "style") {
    clips = all.filter((c) => STYLE_NAME[c.kind] && (!libStyle || c.kind === libStyle));
    clips.sort((x, y) => (x.publish_at || 9e12) - (y.publish_at || 9e12));
  } else {
    clips = all.filter((c) => !c.kind && (kind === "public") === isPublicShort(c));
    if (kind === "public") clips.sort((x, y) => (y.publish_at || y.uploaded_at) - (x.publish_at || x.uploaded_at));
  }
  $("lib-crumb").classList.remove("hidden");
  $("lib-mashup").classList.add("hidden");
  $("lib-mashup-box").classList.add("hidden");
  $("lib-apply-all").classList.add("hidden");
  $("lib-refresh-status").classList.remove("hidden");
  $("lib-apply-msg").textContent = "";
  $("lib-folder").textContent = SHORTS_KIND[kind];
  $("lib-folder-sum").textContent = shortsSummary(kind, clips);
  $("lib-empty").classList.add("hidden");
  // 한꺼번에 1,000개 넘게 그리면 느려서 100개씩 보여 주고 '더 보기'로 이어 붙인다
  const PAGE = 100;
  let shown = 0;
  const more = el("button", { className: "ghost lib-more" });
  const showMore = () => {
    const next = clips.slice(shown, shown + PAGE).map(shortCard);
    shown += next.length;
    more.before(...next);
    more.textContent = `더 보기 (${shown} / ${clips.length})`;
    more.classList.toggle("hidden", shown >= clips.length);
  };
  more.addEventListener("click", showMore);
  $("lib-list").replaceChildren(more);
  showMore();
  if (kind === "style") $("lib-list").prepend(styleFilterBar(all.filter((c) => STYLE_NAME[c.kind])));
}

function styleFilterBar(all) {
  const bar = el("div", { className: "style-filter" });
  for (const k of ["", ...Object.keys(STYLE_NAME)]) {
    const n = k ? all.filter((c) => c.kind === k).length : all.length;
    const b = el("button", { className: `ghost${libStyle === k ? " on" : ""}`, textContent: `${k ? STYLE_NAME[k] : "전체"} ${n}` });
    b.addEventListener("click", () => { libStyle = k; loadShortsFolder(); });
    bar.append(b);
  }
  return bar;
}

$("lib-refresh-status").addEventListener("click", async () => {
  const btn = $("lib-refresh-status");
  btn.disabled = true;
  $("lib-apply-msg").classList.remove("err");
  $("lib-apply-msg").textContent = "유튜브에서 공개 상태를 읽는 중…";
  try {
    const r = await fetch("/api/clips/refresh-status", { method: "POST" });
    const d = await r.json();
    if (!r.ok) throw new Error(d.detail || r.statusText);
    await loadShortsFolder();
    $("lib-apply-msg").textContent = `숏츠 ${d.checked}개 확인 (할당량 ${d.units})` +
      (d.missing ? ` · 유튜브에 없는 영상 ${d.missing}개` : "");
  } catch (e) {
    $("lib-apply-msg").classList.add("err");
    $("lib-apply-msg").textContent = `새로고침 실패: ${e.message}`;
  } finally { btn.disabled = false; }
});

// ---- 재생목록 전체 적용 ----
// 아직 적용 안 했거나, 적용 뒤에 고친(재적용 필요) 유튜브 영상만 대상
const isYouTubeUrl = (u) => /youtube\.com|youtu\.be/.test(u || "");
const needsApply = (a) => isYouTubeUrl(a.url) && (!a.applied_at || a.updated_at - a.applied_at > 1);
const APPLY_UNITS = 51;          // videos.list 1 + videos.update 50 (하루 기본 할당량 10,000)
let applyAllTargets = [];
let applyingAll = false;

async function renderApplyAll(list) {
  const btn = $("lib-apply-all");
  if (applyingAll) return;       // 진행 중에는 버튼·메시지를 그대로 둔다
  $("lib-apply-msg").textContent = "";
  $("lib-apply-msg").classList.remove("err");
  applyAllTargets = list.filter(needsApply);
  btn.classList.toggle("hidden", !applyAllTargets.length);
  if (!applyAllTargets.length) return;
  btn.textContent = `유튜브에 전체 적용 (${applyAllTargets.length})`;
  btn.disabled = false;
  btn.title = "";
  if (!ytStatus || !ytStatus.configured) {
    btn.disabled = true;
    btn.title = "연결 설정 필요: .env 에 YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET";
    return;
  }
  // 이 재생목록을 아직 분석 중이면 끝난 뒤에 적용하도록
  const folder = libFolder;
  try {
    const running = (await (await fetch("/api/batches")).json())
      .some((b) => !b.finished && b.title === folder);
    if (running && folder === libFolder && !applyingAll) {
      btn.disabled = true;
      btn.title = "이 재생목록을 아직 분석하고 있습니다. 모두 끝난 뒤에 적용하세요.";
      $("lib-apply-msg").textContent = "분석이 끝나면 전체 적용할 수 있습니다.";
    }
  } catch { /* 확인 못 하면 그냥 허용 */ }
}

$("lib-apply-all").addEventListener("click", async () => {
  if (applyingAll || !applyAllTargets.length || !ytStatus || !ytStatus.configured) return;
  if (!ytStatus.connected) { location.href = "/api/youtube/auth"; return; }
  const targets = [...applyAllTargets];
  const stale = targets.filter((a) => a.applied_at).length;
  const units = targets.length * APPLY_UNITS;
  const msg = `유튜브 영상 ${targets.length}개를 실제로 수정합니다.

채널: ${ytStatus.channel}
재생목록: ${folderName(libFolder)}
대상: 미적용 ${targets.length - stale}개` + (stale ? ` · 재적용 필요 ${stale}개` : "") + `

각 영상에 선택된 제목과 설명·태그가 반영됩니다. 되돌리려면 YouTube Studio에서 직접 고쳐야 합니다.
YouTube API 할당량을 약 ${units.toLocaleString()} 사용합니다 (하루 기본 10,000). 계속할까요?`;
  if (!confirm(msg)) return;

  applyingAll = true;
  const btn = $("lib-apply-all");
  const note = $("lib-apply-msg");
  note.classList.remove("err");
  btn.disabled = true;
  let ok = 0;
  const failed = [];
  let stopped = "";
  for (const [i, a] of targets.entries()) {
    btn.textContent = `적용 중… ${i + 1}/${targets.length}`;
    note.textContent = `적용 중: ${a.title || a.url}`;
    try {
      const r = await fetch(`/api/analyses/${a.id}/apply`, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      if (r.ok) { ok++; continue; }
      const detail = body.detail || r.statusText;
      failed.push(`${a.title || a.url}: ${detail}`);
      // 할당량·인증 문제는 나머지도 똑같이 실패하므로 멈춘다
      if (/quota|연결되어 있지|인증이 만료|연결 설정/i.test(detail)) { stopped = detail; break; }
    } catch (e) {
      failed.push(`${a.title || a.url}: ${e.message}`);
    }
  }
  applyingAll = false;
  await loadLibrary();
  const left = targets.length - ok - failed.length;
  note.textContent = [`${ok}개 적용 완료`, failed.length && `${failed.length}개 실패`,
                      left > 0 && `${left}개 남음`].filter(Boolean).join(" · ")
    + (stopped ? ` — 중단: ${stopped.slice(0, 120)}` : "");
  note.classList.toggle("err", failed.length > 0);
  note.title = failed.join("\n");
});

// ---- 모음집 숏츠 (재생목록 여러 영상에서 1구간씩 합치기) ----
let mashupInfo = { cut_seconds: 10, cut_count: 4, upload_units: 100 };
let mashupTimer = null;
let mashupFolderCount = 0;

function updateMashupBtn() {
  const btn = $("lib-mashup");
  if (libFolder === null || libShorts || mashupFolderCount < 2) {
    btn.classList.add("hidden");
    return;
  }
  btn.classList.remove("hidden");
  const busy = mashupInfo.job && !mashupInfo.job.finished;
  if (busy) {
    btn.disabled = true;
    btn.textContent = "모음집 만드는 중…";
    return;
  }
  if (!ytStatus || !ytStatus.configured) {
    btn.disabled = true;
    btn.title = "연결 설정 필요: .env 에 YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET";
    btn.textContent = "모음집 숏츠 만들기";
    return;
  }
  btn.title = "여러 영상에서 하이라이트 1구간씩 뽑아 1편의 모음집 숏츠로 만듭니다";
  if (mashupPicked.size === 1) {
    btn.disabled = true;
    btn.textContent = "모음집 숏츠 (2개 이상 선택)";
  } else if (mashupPicked.size >= 2) {
    btn.disabled = false;
    btn.textContent = `모음집 숏츠 만들기 (${mashupPicked.size}개 선택)`;
  } else {
    btn.disabled = false;
    btn.textContent = "모음집 숏츠 만들기";
  }
}

async function loadMashups(folderItems) {
  clearTimeout(mashupTimer);
  mashupFolderCount = folderItems ? folderItems.length : mashupFolderCount;
  if (libFolder === null || libShorts) {
    $("lib-mashup").classList.add("hidden");
    $("lib-mashup-box").classList.add("hidden");
    return;
  }
  const folder = libFolder;
  try {
    const r = await (await fetch(`/api/mashups?playlist=${encodeURIComponent(folder)}`)).json();
    if (libFolder !== folder || libShorts) return;
    mashupInfo = r;
    renderMashups(r.clips, r.job);
    if (r.job && !r.job.finished) mashupTimer = setTimeout(() => pollMashup(r.job.id, folder), 2000);
  } catch {
    updateMashupBtn();
  }
}

async function pollMashup(jid, folder) {
  if (libFolder !== folder || libShorts) return;
  try {
    const job = await (await fetch(`/api/mashups/jobs/${jid}`)).json();
    if (libFolder !== folder || libShorts) return;
    if (job.finished) { loadMashups(); return; }
    mashupInfo.job = job;
    renderMashups(null, job);
  } catch { /* retry */ }
  mashupTimer = setTimeout(() => pollMashup(jid, folder), 2000);
}

function renderMashups(clips, job) {
  updateMashupBtn();
  const box = $("lib-mashup-box");
  const st = $("lib-mashup-status");
  st.classList.remove("err");
  const busy = job && !job.finished;
  if (busy) {
    box.classList.remove("hidden");
    st.textContent = `${job.status_label}${job.detail ? ` · ${job.detail}` : ""}`;
  } else if (job && job.error) {
    box.classList.remove("hidden");
    st.textContent = job.error;
    st.classList.add("err");
  } else {
    st.textContent = "";
  }
  if (!clips) return;
  if (!clips.length && !busy && !(job && job.error)) {
    box.classList.add("hidden");
    $("lib-mashup-list").replaceChildren();
    return;
  }
  box.classList.remove("hidden");
  $("lib-mashup-list").replaceChildren(...clips.map((c) => {
    const li = el("li");
    if (c.path) li.append(el("video", { src: `/api/clips/${c.id}/file`, controls: true, preload: "metadata" }));
    li.append(el("div", { textContent: `${c.title || "모음집 숏츠"} (${Math.round(c.length)}초)` }));
    let cap = null;
    try { cap = c.captions ? JSON.parse(c.captions) : null; } catch { /* ignore */ }
    if (cap && cap.cuts && cap.cuts.length) {
      li.append(el("div", {
        className: "muted",
        textContent: cap.cuts.map((x, idx) => `${idx + 1}. ${x.song || x.title}`).join(" · "),
        title: cap.cuts.map((x) => `${mmss(x.offset)} ${x.song || x.title}`).join("\n"),
      }));
    }
    const links = el("div", { className: "links" });
    if (c.youtube_id) {
      links.append(
        el("a", { href: `https://www.youtube.com/shorts/${c.youtube_id}`, target: "_blank", rel: "noopener", textContent: "유튜브에서 보기" }),
        el("a", { href: `https://studio.youtube.com/video/${c.youtube_id}/edit`, target: "_blank", rel: "noopener", textContent: "Studio에서 공개하기" }),
      );
    } else if (c.path && !busy) {
      const up = el("button", { className: "ghost", textContent: c.error ? "다시 업로드" : "업로드" });
      up.addEventListener("click", async () => {
        if (!confirm(`이 모음집 숏츠를 ${ytStatus.channel} 채널에 비공개로 올립니다 (할당량 ${(mashupInfo.upload_units || 100).toLocaleString()} 사용). 계속할까요?`)) return;
        up.disabled = true; up.textContent = "업로드 중…";
        const r = await fetch(`/api/clips/${c.id}/upload`, { method: "POST" });
        if (!r.ok) alertBox(`숏츠 업로드 실패: ${(await r.json().catch(() => ({}))).detail || r.statusText}`);
        loadMashups();
      });
      links.append(up);
    }
    if (c.path) links.append(el("a", { href: `/api/clips/${c.id}/file`, textContent: "파일 받기" }));
    li.append(links);
    if (c.error && !c.youtube_id) li.append(el("div", { className: "err", textContent: c.error.slice(0, 200), title: c.error }));
    return li;
  }));
}

$("lib-mashup").addEventListener("click", async () => {
  if (!ytStatus || !ytStatus.configured) return;
  if (!ytStatus.connected) { location.href = "/api/youtube/auth"; return; }
  const picked = [...mashupPicked];
  const count = picked.length >= 2 ? picked.length : Math.min(mashupFolderCount, mashupInfo.cut_count || 4);
  const sec = mashupInfo.cut_seconds || 10;
  const msg = `${folderName(libFolder)}에서 ${picked.length >= 2 ? "선택한 " : "자동 선정 "}${count}개 영상의 하이라이트(${sec}초씩, 총 약 ${Math.round(count * sec)}초)를 합쳐 모음집 숏츠 1편을 만듭니다.\n\n` +
    `채널: ${ytStatus.channel}\n` +
    `만든 뒤 비공개로 업로드합니다 (할당량 약 ${(mashupInfo.upload_units || 100).toLocaleString()}). 계속할까요?`;
  if (!confirm(msg)) return;
  const folder = libFolder;
  const r = await fetch("/api/mashups", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ playlist: folder, analysis_ids: picked.length >= 2 ? picked : null }),
  });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) { alertBox(`모음집 숏츠 실패: ${body.detail || r.statusText}`); return; }
  mashupInfo.job = body;
  renderMashups(null, body);
  mashupTimer = setTimeout(() => pollMashup(body.id, folder), 1500);
});

async function openAnalysis(id, from) {
  const r = await fetch(`/api/analyses/${id}`);
  if (!r.ok) { alertBox("보관함 항목을 불러오지 못했습니다."); return; }
  current = await r.json();
  current.from = from;
  shortsFor = null;            // 숏츠 목록을 새로 불러오도록
  renderResult(current.result);
  renderManage();
  setDirty(false);
  showView(from === "new" ? "new" : "detail");
  if (from !== "new") window.scrollTo(0, 0);
}

function renderManage() {
  const a = current;
  $("r-thumb").classList.toggle("hidden", !a.thumbnail);
  if (a.thumbnail) $("r-thumb").src = a.thumbnail;
  $("r-link").textContent = a.title || a.url;
  $("r-link").href = a.url || "#";
  const edited = a.updated_at - a.created_at > 1 ? ` · 수정 ${fmtDate(a.updated_at)}` : "";
  $("r-date").textContent = `분석 ${fmtDate(a.created_at)}${edited}`;
  $("r-hint").textContent = a.hint ? ` · 힌트: ${a.hint}` : "";
  $("r-status").value = a.status;
  $("r-memo").value = a.memo || "";
  $("r-restore").classList.toggle("hidden", !a.result.original_meta);
  renderApply();
  if (!shortsFor || shortsFor !== a.id) loadShorts();
}

// ================= 숏츠 =================
let shortsFor = null;        // 숏츠 카드가 보여 주는 보관함 항목 id
let shortsInfo = null;       // {seconds, per_video, upload_units}
let uploadBlock = null;      // 업로드 제한으로 쉬는 중이면 {until, reason}
const blockUntil = (b) => new Date(b.until * 1000).toLocaleString("ko-KR",
  { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
let shortsTimer = null;
const mmss = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

async function loadShorts() {
  clearTimeout(shortsTimer);
  if (!current) { $("shorts").classList.add("hidden"); shortsFor = null; return; }
  const aid = current.id;
  shortsFor = aid;
  $("shorts").classList.remove("hidden");
  try {
    const r = await (await fetch(`/api/analyses/${aid}/shorts`)).json();
    if (shortsFor !== aid) return;
    shortsInfo = r;
    uploadBlock = r.upload_block || null;
    renderShorts(r.clips, r.job);
    if (r.job && !r.job.finished) shortsTimer = setTimeout(() => pollShorts(r.job.id, aid), 2000);
  } catch { /* 다음에 다시 */ }
}

async function pollShorts(jid, aid) {
  if (shortsFor !== aid) return;
  try {
    const job = await (await fetch(`/api/shorts/jobs/${jid}`)).json();
    if (shortsFor !== aid) return;
    if (job.finished) { loadShorts(); return; }
    renderShorts(null, job);
  } catch { /* 재시도 */ }
  shortsTimer = setTimeout(() => pollShorts(jid, aid), 2000);
}

function renderShorts(clips, job) {
  const btn = $("s-make");
  const st = $("s-status");
  const busy = job && !job.finished;
  st.classList.remove("err");
  if (busy) {
    btn.disabled = true;
    btn.textContent = "만드는 중…";
    st.textContent = `${job.status_label}${job.detail ? ` · ${job.detail}` : ""}`;
  } else {
    btn.disabled = !ytStatus || !ytStatus.configured;
    btn.textContent = ytStatus && ytStatus.configured && !ytStatus.connected ? "유튜브 연결"
      : clips && clips.length ? "남은 구간으로 더 만들기" : "숏츠 모두 만들기";
    if (clips) {
      const up = clips.filter((c) => c.youtube_id).length;
      const pending = clips.filter((c) => c.path && !c.youtube_id).length;
      if (job && job.error) {
        st.textContent = job.error;
        st.classList.add("err");
      } else if (clips.length) {
        st.textContent = `숏츠 ${clips.length}개 · 유튜브 비공개 업로드 ${up}개` +
          (pending ? ` · 업로드 안 됨 ${pending}개` : "") +
          ". 공개는 YouTube Studio에서 하세요.";
      }
      const blk = uploadBlock;
      $("s-upload-all").classList.toggle("hidden", pending === 0);
      $("s-upload-all").disabled = !!blk;
      $("s-upload-all").textContent = blk ? `업로드 쉬는 중 (${blockUntil(blk)}까지)` : `남은 숏츠 모두 업로드 (${pending})`;
      if (blk && pending) {
        const note = el("div", { className: "err" },
          `${blk.reason}에 걸려 ${blockUntil(blk)}까지 업로드를 쉽니다. 남은 ${pending}개는 그 뒤에 올리세요. `);
        const force = el("button", { className: "ghost", textContent: "그래도 지금 1개 시도" ,
          title: "제한이 벌써 풀렸는지 숏츠 1개만 올려 봅니다. 올라가면 쉬는 상태가 풀립니다." });
        const first = clips.find((c) => c.path && !c.youtube_id);
        force.addEventListener("click", () => uploadClip(first.id, force, true));
        note.append(force);
        st.append(note);
      }
    }
  }
  if (busy) $("s-upload-all").classList.add("hidden");
  if (!clips) return;          // 진행 중 폴링은 목록을 다시 그리지 않는다 (재생 중인 미리보기 유지)
  $("s-list").replaceChildren(...clips.map((c) => {
    const li = el("li");
    if (c.path) li.append(el("video", { src: `/api/clips/${c.id}/file`, controls: true, preload: "metadata" }));
    li.append(el("div", { textContent: `${mmss(c.start)}–${mmss(c.start + c.length)} (${Math.round(c.length)}초)` }));
    let cap = null;
    try { cap = c.captions ? JSON.parse(c.captions) : null; } catch { /* 예전 숏츠 */ }
    const lines = cap && cap.comments && cap.comments.length ? cap.comments
      : cap && cap.comment ? [{ start: 0, text: cap.comment }] : [];
    if (lines.length) {
      li.append(el("div", { className: "muted", textContent: `멘트: ${lines.map((x) => x.text).join(" → ")}`,
                            title: lines.map((x) => `${mmss(x.start)} ${x.text}`).join("\n") }));
    }
    if (cap && cap.speech && cap.speech.length) {
      li.append(el("div", { className: "muted", textContent: `자막 ${cap.speech.length}줄`,
                            title: cap.speech.map((s) => `${mmss(s.start)} ${s.text}`).join("\n") }));
    }
    const links = el("div", { className: "links" });
    if (c.youtube_id) {
      links.append(
        el("a", { href: `https://www.youtube.com/shorts/${c.youtube_id}`, target: "_blank", rel: "noopener", textContent: "유튜브에서 보기" }),
        el("a", { href: `https://studio.youtube.com/video/${c.youtube_id}/edit`, target: "_blank", rel: "noopener", textContent: "Studio에서 공개하기" }));
    } else if (c.path && !busy) {
      const up = el("button", { className: "ghost", textContent: c.error ? "다시 업로드" : "업로드" });
      if (uploadBlock) { up.disabled = true; up.title = `${uploadBlock.reason}: ${blockUntil(uploadBlock)}까지 쉼`; }
      up.addEventListener("click", () => uploadClip(c.id, up));
      links.append(up);
    }
    if (c.path) links.append(el("a", { href: `/api/clips/${c.id}/file`, textContent: "파일 받기" }));
    if (c.old_youtube_id) links.append(el("a", { href: `https://studio.youtube.com/video/${c.old_youtube_id}/edit`,
      target: "_blank", rel: "noopener", textContent: "예전 버전(Studio)",
      title: "새 스타일로 다시 만들기 전에 올린 영상입니다. 필요 없으면 Studio에서 삭제하세요." }));
    li.append(links);
    if (c.error && !c.youtube_id) li.append(el("div", { className: "err", textContent: c.error.slice(0, 200), title: c.error }));
    return li;
  }));
}

async function uploadClip(cid, btn, force = false) {
  if (!confirm(`이 숏츠를 ${ytStatus.channel} 채널에 비공개로 올립니다 (할당량 ${(shortsInfo.upload_units || 100).toLocaleString()} 사용). 계속할까요?`)) return;
  btn.disabled = true;
  btn.textContent = "업로드 중…";
  const r = await fetch(`/api/clips/${cid}/upload${force ? "?force=1" : ""}`, { method: "POST" });
  if (!r.ok) alertBox(`숏츠 업로드 실패: ${(await r.json().catch(() => ({}))).detail || r.statusText}`);
  loadShorts();
}

$("s-upload-all").addEventListener("click", async () => {
  if (!current || !ytStatus || !ytStatus.connected) return;
  const r0 = await (await fetch(`/api/analyses/${current.id}/shorts`)).json();
  const pending = r0.clips.filter((c) => c.path && !c.youtube_id);
  if (!pending.length) return loadShorts();
  if (!confirm(`숏츠 ${pending.length}개를 ${ytStatus.channel} 채널에 비공개로 올립니다 ` +
               `(할당량 약 ${(pending.length * r0.upload_units).toLocaleString()} 사용). 계속할까요?`)) return;
  const btn = $("s-upload-all");
  btn.disabled = true;
  let ok = 0;
  for (const [i, c] of pending.entries()) {
    btn.textContent = `업로드 중… ${i + 1}/${pending.length}`;
    const r = await fetch(`/api/clips/${c.id}/upload`, { method: "POST" });
    if (r.ok) { ok++; continue; }
    const detail = (await r.json().catch(() => ({}))).detail || r.statusText;
    alertBox(`숏츠 업로드 실패 (${ok}개 올림): ${detail}`);
    if (/quota|uploadLimitExceeded|연결되어 있지|인증이 만료/i.test(detail)) break;
  }
  btn.disabled = false;
  loadShorts();
});

$("s-make").addEventListener("click", async () => {
  if (!current || !ytStatus || !ytStatus.configured) return;
  if (!ytStatus.connected) { location.href = "/api/youtube/auth"; return; }
  const info = shortsInfo || { seconds: 45, per_video: 20, upload_units: 100 };
  const made = $("s-list").children.length;
  const msg = `이 영상에서 쓸 만한 하이라이트(${Math.round(info.seconds)}초)를 ${made ? "이미 만든 구간을 빼고 " : ""}모두 골라 세로 숏츠로 만들고,
${ytStatus.channel} 채널에 비공개로 올립니다 (최대 ${info.per_video}개, 보통 5분 영상에서 3~4개).

원본을 1080p로 다시 받아 하나씩 만들기 때문에 개수만큼 몇 분씩 걸립니다.
업로드 1개에 YouTube API 할당량 ${info.upload_units.toLocaleString()}을 씁니다 (하루 기본 10,000). 채널별 하루 업로드 개수 제한은 따로 있습니다.
할당량이 떨어지면 만든 숏츠는 남겨 두고 업로드만 멈춥니다. 계속할까요?`;
  if (!confirm(msg)) return;
  const aid = current.id;
  const r = await fetch(`/api/analyses/${aid}/shorts`, { method: "POST" });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) { alertBox(`숏츠 만들기 실패: ${body.detail || r.statusText}`); return; }
  renderShorts(null, body);
  shortsTimer = setTimeout(() => pollShorts(body.id, aid), 1500);
});

function markDirty() { if (current) setDirty(true); }
function setDirty(v) {
  dirty = v;
  $("r-saved").textContent = v ? "저장하지 않은 변경 사항" : current ? "저장됨" : "";
  $("r-saved").classList.toggle("dirty", v);
}

function collectMeta() {
  const rows = [...document.querySelectorAll("#titles .title-row")];
  const titles = rows.map((row) => row.querySelector(".title-input").value.trim()).filter(Boolean);
  const picked = rows.find((row) => row.querySelector("input[type=radio]").checked);
  return {
    title_candidates: titles,
    selected_title: picked ? picked.querySelector(".title-input").value.trim() : titles[0] || "",
    description: $("desc").value,
    tags: $("tags").value.split(",").map((t) => t.trim()).filter(Boolean),
    hashtags: $("hashtags").value.split(/\s+/).filter(Boolean),
  };
}

let ytStatus = null;   // {configured, connected, channel}

async function loadYtStatus() {
  try { ytStatus = await (await fetch("/api/youtube/status")).json(); }
  catch { ytStatus = { configured: false, connected: false, channel: "" }; }
  renderApply();
  if (shortsFor) loadShorts();   // 숏츠 버튼 상태
  if (libFolder !== null && !$("view-lib").classList.contains("hidden")) loadLibrary();   // 전체 적용 버튼 상태
}

function renderApply() {
  const btn = $("r-apply");
  const note = $("r-applied");
  if (!current) { btn.classList.add("hidden"); note.textContent = ""; return; }
  const isYouTube = /youtube\.com|youtu\.be/.test(current.url || "");
  btn.classList.toggle("hidden", !isYouTube);
  if (!isYouTube) { note.textContent = ""; return; }

  if (!ytStatus || !ytStatus.configured) {
    btn.disabled = true;
    btn.textContent = "유튜브에 적용";
    btn.title = "연결 설정 필요: .env 에 YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET";
  } else if (!ytStatus.connected) {
    btn.disabled = false;
    btn.textContent = "유튜브 연결";
    btn.title = "구글 계정으로 로그인해 내 채널에 연결합니다";
  } else {
    btn.disabled = false;
    btn.textContent = "유튜브에 적용";
    btn.title = `${ytStatus.channel} 채널의 이 영상에 제목·설명·태그를 반영합니다`;
  }
  const ap = applyState(current);
  note.textContent = ap ? `${ap.title}${ap.cls.includes("stale") ? " · 재적용 필요" : ""}` : "";
  note.classList.toggle("stale", !!ap && ap.cls.includes("stale"));
}

$("r-apply").addEventListener("click", async () => {
  if (!current) return;
  if (!ytStatus || !ytStatus.configured) return;
  if (!ytStatus.connected) { location.href = "/api/youtube/auth"; return; }
  if (dirty && !confirm("저장하지 않은 변경 사항은 반영되지 않습니다. 저장된 내용으로 적용할까요?")) return;

  const titles = [...document.querySelectorAll("#titles .title-row")];
  const picked = titles.find((row) => row.querySelector("input[type=radio]").checked);
  const title = picked ? picked.querySelector(".title-input").value.trim() : "";
  const msg = `유튜브 영상을 실제로 수정합니다.

채널: ${ytStatus.channel}
제목: ${title}

`
    + "설명·태그도 함께 바뀝니다. 되돌리려면 YouTube Studio에서 직접 고쳐야 합니다. 계속할까요?";
  if (!confirm(msg)) return;

  const btn = $("r-apply");
  btn.disabled = true;
  btn.textContent = "적용 중...";
  try {
    const r = await fetch(`/api/analyses/${current.id}/apply`, { method: "POST" });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) { alertBox(`유튜브 적용 실패: ${body.detail || r.statusText}`); return; }
    current = { ...body.analysis, from: current.from };
    alertBox(`유튜브에 반영했습니다: ${body.applied.title}`, "ok");
  } catch (e) {
    alertBox(`유튜브 적용 실패: ${e.message}`);
  } finally {
    renderManage();
  }
});

$("r-save").addEventListener("click", async () => {
  if (!current) return;
  const r = await fetch(`/api/analyses/${current.id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ meta: collectMeta(), status: $("r-status").value, memo: $("r-memo").value }),
  });
  if (!r.ok) {
    const detail = (await r.json().catch(() => ({}))).detail || r.statusText;
    alertBox(`저장 실패: ${detail}`);
    return;
  }
  const from = current.from;
  current = await r.json();
  current.from = from;
  renderResult(current.result);   // 제한에 맞게 보정된 값으로 다시 표시
  renderManage();
  setDirty(false);
  refreshLibCount();
});

$("r-restore").addEventListener("click", () => {
  const o = current && current.result.original_meta;
  if (!o) return;
  renderTitles(o.title_candidates || [], (o.title_candidates || [])[0]);
  $("desc").value = o.description || "";
  $("tags").value = (o.tags || []).join(", ");
  $("hashtags").value = (o.hashtags || []).join(" ");
  updateCounts();
  setDirty(true);   // 저장을 눌러야 반영됨
});

$("r-delete").addEventListener("click", async () => {
  if (!current || !confirm(`"${current.title}" 분석 결과를 보관함에서 삭제할까요?`)) return;
  await fetch(`/api/analyses/${current.id}`, { method: "DELETE" });
  current = null;
  setDirty(false);
  refreshLibCount();
  showView("lib");
});

$("r-reanalyze").addEventListener("click", () => {
  if (!current || !confirmLeave()) return;
  if (!confirm("이 영상을 새로 분석해 지금 항목을 덮어씁니다.\n고친 제목·설명·태그는 새 분석 결과로 바뀝니다(상태·메모·유튜브 적용 기록은 유지). 계속할까요?")) return;
  $("url").value = current.url;
  $("hint").value = current.hint || "";
  $("force").checked = true;
  setDirty(false);
  current = null;
  showView("new");
  $("go").disabled = false;
  $("go").click();
});

function alertBox(msg, kind) {
  const ok = kind === "ok";
  $("warnings").prepend(el("div", { className: ok ? "warn ok" : "warn",
                                    textContent: `${ok ? "✓" : "⚠"} ${msg}` }));
}

window.addEventListener("beforeunload", (e) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });
refreshLibCount();
loadYtStatus();

// OAuth 콜백에서 돌아왔을 때 결과 알림 (주소창은 정리)
{
  const yt = new URLSearchParams(location.search).get("youtube");
  if (yt) {
    history.replaceState(null, "", location.pathname);
    if (yt === "ok") alertBox("유튜브 계정을 연결했습니다.", "ok");
    else alertBox("유튜브 연결에 실패했습니다. 서버 로그를 확인하세요.");
  }
}

// ================= 재생목록 일괄 분석 =================
let batchId = null;
let batchTimer = null;
let lastDone = -1;

function startBatch(b) {
  batchId = b.id;
  lastDone = -1;
  renderBatch(b);
  pollBatch();
}

async function pollBatch() {
  clearTimeout(batchTimer);
  if (!batchId) return;
  try {
    const b = await (await fetch(`/api/batches/${batchId}`)).json();
    if (b.id !== batchId) return;
    renderBatch(b);
    if (b.finished) { refreshLibCount(); return; }
  } catch { /* 재시도 */ }
  batchTimer = setTimeout(pollBatch, 2000);
}

const IDLE = ["queued", "done", "error", "canceled"];

function renderBatch(b) {
  $("batch").classList.remove("hidden");
  const more = b.total_in_playlist > b.total ? ` (전체 ${b.total_in_playlist}개 중 앞 ${b.total}개)` : "";
  $("b-title").textContent = `재생목록: ${b.title} · ${b.total}개${more}`;
  const fin = b.done + b.error + b.canceled;
  $("b-bar").style.width = `${Math.round((fin / Math.max(b.total, 1)) * 100)}%`;
  const running = b.items.find((i) => !IDLE.includes(i.status));
  $("b-summary").textContent = [
    `완료 ${b.done}`, b.error && `오류 ${b.error}`, b.canceled && `취소 ${b.canceled}`,
    `남음 ${b.total - fin}`, b.hint && `힌트: ${b.hint}`,
    b.finished ? "모두 끝났습니다" : running ? `진행 중: ${running.title || running.url}` : "",
  ].filter(Boolean).join(" · ");
  $("b-cancel").classList.toggle("hidden", b.finished || !b.items.some((i) => i.status === "queued"));
  const failed = b.items.filter((i) => i.status === "error").length;
  $("b-retry").classList.toggle("hidden", failed === 0);
  $("b-retry").textContent = `실패한 영상 다시 시도 (${failed})`;
  if (b.done !== lastDone) { lastDone = b.done; refreshLibCount(); }
  $("b-items").replaceChildren(...b.items.map((it, n) => {
    const busy = !IDLE.includes(it.status);
    const label = it.status === "done" && it.cached ? "완료 (보관함)" : it.status_label;
    const stText = it.status === "error" ? `오류: ${it.error.slice(0, 40)}` : label;
    const row = el("li", { className: busy ? "active" : it.status, title: it.error || it.url },
      el("span", { className: "idx", textContent: n + 1 }),
      el("span", { className: "t", textContent: it.title || it.url }),
      el("span", { className: "st", textContent: stText }));
    if (it.analysis_id) {
      const open = el("button", { className: "ghost", textContent: "열기" });
      open.addEventListener("click", () => openAnalysis(it.analysis_id, "batch"));
      row.append(open);
    }
    return row;
  }));
}

$("b-retry").addEventListener("click", async () => {
  if (!batchId) return;
  const r = await (await fetch(`/api/batches/${batchId}/retry`, { method: "POST" })).json();
  renderBatch(r.batch);
  pollBatch();
});

$("b-cancel").addEventListener("click", async () => {
  if (!batchId || !confirm("아직 시작하지 않은 영상의 분석을 취소할까요? (진행 중인 영상은 끝까지 진행됩니다)")) return;
  const r = await (await fetch(`/api/batches/${batchId}/cancel`, { method: "POST" })).json();
  renderBatch(r.batch);
});

// 페이지를 새로 열어도 진행 중인 재생목록 작업을 이어서 보여 줌
fetch("/api/batches").then((r) => r.json()).then((list) => {
  const active = list.find((b) => !b.finished);
  if (active && !batchId) startBatch(active);
}).catch(() => {});
