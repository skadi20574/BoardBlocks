const DISMISS_KEY = "boardblocks.notice.dismissed";
const RAIL_KEY = "boardblocks.rail.collapsed";
const THEME_KEY = "boardblocks.theme";
const FOLDER_OPEN_KEY = "boardblocks.folders.closed";
const NOTICE_LIMIT = 5;

const state = {
  health: null,
  settings: null,
  projects: [],
  folders: [],
  foldersLoaded: false,
  foldersError: "",
  folderClosed: loadFolderClosed(),
  projectBoardOpen: false,
  contextProjectId: null,
  prompt: null,
  confirm: null,
  moveProjectId: null,
  dragProjectId: null,
  project: null,
  stageId: null,
  artifactId: null,
  pollTimer: null,
  busy: false,
  stream: null,
  edaStatus: null,
  gateNotice: null,
  notices: [],
  noticeSeq: 0,
  effortSaving: false,
  dismissed: new Set(loadDismissed()),
  agentView: null,
  agentGroupOpen: false,
  toolTrace: [],
  toolTraceOpen: false,
  outlineTool: "line",
  outlinePoints: [],
  outlinePending: [],
  mcuSelection: null,
  mcuBusy: false,
  mcuError: "",
  pendingEdaRegen: false,
  noticeDetailKey: null,
};

const REASONING_LABELS = { max: "Max", high: "High", low: "Low", off: "Off" };

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function loadDismissed() {
  try {
    const raw = JSON.parse(sessionStorage.getItem(DISMISS_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((item) => typeof item === "string") : [];
  } catch {
    return [];
  }
}

function loadFolderClosed() {
  try {
    const raw = JSON.parse(localStorage.getItem(FOLDER_OPEN_KEY) || "[]");
    return new Set(Array.isArray(raw) ? raw.filter((item) => typeof item === "string") : []);
  } catch {
    return new Set();
  }
}

function persistFolderClosed() {
  try {
    localStorage.setItem(FOLDER_OPEN_KEY, JSON.stringify([...state.folderClosed]));
  } catch {
    /* localStorage unavailable: collapse state lasts for this page. */
  }
}

function persistDismissed() {
  try {
    sessionStorage.setItem(DISMISS_KEY, JSON.stringify([...state.dismissed]));
  } catch {
    /* sessionStorage may be unavailable; dismissal then lasts for this page only. */
  }
}

function clearDismissals(prefixes) {
  let changed = false;
  for (const key of [...state.dismissed]) {
    if (prefixes.some((prefix) => key.startsWith(prefix))) {
      state.dismissed.delete(key);
      changed = true;
    }
  }
  if (changed) persistDismissed();
}

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function effortLabel(value) {
  const key = String(value || "max").toLowerCase();
  return REASONING_LABELS[key] || "Max";
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = data.detail;
    const message =
      (typeof detail === "string" ? detail : detail?.message) ||
      data.message ||
      `HTTP ${res.status}`;
    const error = new Error(message);
    error.status = res.status;
    error.data = data;
    throw error;
  }
  return data;
}

/* --- notification window ----------------------------------------------------
   One floating overlay stack for errors, warnings, success and EDA state. It is
   positioned fixed and is a sibling of .app, so showing/hiding it never changes
   the topbar y or the page grid. */

const LEVEL_LABEL = { danger: "错误", warning: "警告", info: "提示", ok: "完成", muted: "状态" };

function clockLabel(value = new Date()) {
  try {
    return new Date(value).toLocaleTimeString("zh-CN", { hour12: false });
  } catch {
    return "";
  }
}

function removeNotice(id) {
  const index = state.notices.findIndex((item) => item.id === id);
  if (index < 0) return;
  if (state.notices[index].timer) clearTimeout(state.notices[index].timer);
  state.notices.splice(index, 1);
}

function removeNoticesBySource(source) {
  for (const item of [...state.notices]) {
    if (item.source === source) removeNotice(item.id);
  }
}

function normalizedNoticeKey(notice) {
  const raw = String(notice.summary || notice.text || "").replace(/\s+/g, " ").trim();
  return `auto:${notice.source || "toast"}:${notice.level || "info"}:${raw}`;
}

function noticeHistory(item) {
  return Array.isArray(item.items) ? item.items : [];
}

function mergeNoticeInto(existing, notice) {
  const prevCount = Number(existing.count) || 1;
  const summary = String(notice.summary || notice.text || "").replace(/\s+/g, " ").trim();
  const detail = String(notice.detail || notice.text || "").trim();
  const history = noticeHistory(existing).slice(-4);
  if (summary || detail) {
    history.push({ summary: summary || existing.summary || "", detail, time: notice.time || clockLabel() });
  }
  Object.assign(existing, { ...notice, key: existing.key });
  existing.count = prevCount + 1;
  existing.items = history;
  existing.at = Date.now();
  existing.time = notice.time || clockLabel();
  if (existing.timer) clearTimeout(existing.timer);
  if (existing.ttl) {
    existing.timer = setTimeout(() => {
      removeNotice(existing.id);
      renderNotices();
    }, existing.ttl);
  }
  return existing;
}

function upsertNotice(notice) {
  const key = notice.key || normalizedNoticeKey(notice);
  const existing = state.notices.find((item) => item.key === key);
  if (existing) {
    // Same stable key (gate/EDA/MCU/reasoning) only refreshes the content; an
    // auto-keyed identical toast accumulates a counter instead of stacking.
    if (notice.key) {
      Object.assign(existing, { ...notice, key });
      return existing;
    }
    return mergeNoticeInto(existing, notice);
  }
  const item = {
    id: notice.id || `notice:${++state.noticeSeq}`,
    at: notice.at || Date.now(),
    time: notice.time || clockLabel(),
    count: 1,
    items: [],
    ...notice,
    key,
  };
  // Merge same-type informational notices (e.g. repeated stream/artifact
  // updates) into the newest matching card so the stack never piles up.
  if (!notice.key && !notice.sticky && notice.level !== "danger") {
    const sibling = state.notices.find(
      (row) => !row.sticky
        && row.source === (notice.source || "toast")
        && row.level === (notice.level || "info")
        && row.count,
    );
    if (sibling) return mergeNoticeInto(sibling, notice);
  }
  state.notices.unshift(item);
  while (state.notices.length > NOTICE_LIMIT) {
    const index = state.notices.map((entry, i) => ({ entry, i })).reverse().find((row) => !row.entry.sticky)?.i;
    if (index === undefined) break;
    const [removed] = state.notices.splice(index, 1);
    if (removed?.timer) clearTimeout(removed.timer);
  }
  if (item.ttl) {
    item.timer = setTimeout(() => {
      removeNotice(item.id);
      renderNotices();
    }, item.ttl);
  }
  return item;
}

function noticeSummary(notice) {
  const raw = String(notice.summary || notice.text || "").replace(/\s+/g, " ").trim();
  if (raw.length > 190) return `${raw.slice(0, 189)}…`;
  return raw || "（无摘要）";
}

function noticeDetailText(notice) {
  const main = String(notice.detail || notice.text || "").trim();
  const history = noticeHistory(notice);
  if (!history.length) return main;
  const merged = history
    .slice(0, -1)
    .map((row, index) => `${index + 1}. ${row.summary || row.detail || ""}`)
    .filter((line) => line.trim().length > 2);
  const latest = history[history.length - 1] || {};
  return [
    main || latest.detail || "",
    merged.length ? "合并的同类通知：" : "",
    ...merged,
  ].filter(Boolean).join("\n");
}

function renderNotices() {
  const stack = $("#noticeStack");
  const list = $("#noticeList");
  if (!stack || !list) return;
  if (!state.notices.length) {
    stack.hidden = true;
    list.innerHTML = "";
    state.noticeDetailKey = null;
    const panel = $("#noticeDetail");
    if (panel) panel.hidden = true;
    return;
  }
  stack.hidden = false;
  list.innerHTML = state.notices.map((notice) => {
    const level = notice.level || "info";
    const showDetail = !!noticeDetailText(notice);
    const action = notice.action && typeof notice.action.run === "function"
      ? `<button class="notice-action" type="button" data-notice-action="${esc(notice.id)}">${esc(notice.action.label || "处理")}</button>`
      : "";
    return `
      <article class="notice-card" data-level="${esc(level)}" data-id="${esc(notice.id)}"
        title="${esc([notice.title, noticeDetailText(notice)].filter(Boolean).join("\n"))}">
        <span class="notice-tag tag tag-${esc(level)}">${esc(notice.tag || LEVEL_LABEL[level] || "通知")}</span>
        ${Number(notice.count) > 1 ? `<span class="notice-count" title="已合并 ${notice.count} 条同类通知">×${notice.count}</span>` : ""}
        <span class="notice-summary">${esc(noticeSummary(notice))}</span>
        <span class="notice-time">${esc(notice.time || clockLabel(notice.at))}</span>
        ${action}
        ${showDetail ? `<button class="notice-detail-btn" type="button" data-notice-detail="${esc(notice.id)}">详情</button>` : ""}
        <button class="notice-close" type="button" data-notice-close="${esc(notice.id)}" aria-label="关闭通知">×</button>
      </article>`;
  }).join("");
  $$("[data-notice-close]").forEach((el) => {
    el.addEventListener("click", () => dismissNoticeById(el.dataset.noticeClose));
  });
  $$("[data-notice-detail]").forEach((el) => {
    el.addEventListener("click", () => openNoticeDetail(el.dataset.noticeDetail));
  });
  $$("[data-notice-action]").forEach((el) => {
    el.addEventListener("click", () => {
      const notice = state.notices.find((item) => item.id === el.dataset.noticeAction);
      if (!notice?.action || typeof notice.action.run !== "function") return;
      const run = notice.action.run;
      removeNotice(notice.id);
      renderNotices();
      run();
    });
  });
  renderNoticeDetail();
}

function renderNoticeDetail() {
  const panel = $("#noticeDetail");
  if (!panel) return;
  const notice = state.notices.find((item) => item.id === state.noticeDetailKey);
  if (!notice) {
    state.noticeDetailKey = null;
    panel.hidden = true;
    return;
  }
  const level = notice.level || "info";
  panel.dataset.level = level;
  panel.hidden = false;
  $("#noticeDetailTag").textContent = notice.tag || LEVEL_LABEL[level] || "通知";
  $("#noticeDetailTitle").textContent = notice.title || "通知详情";
  $("#noticeDetailTime").textContent = notice.time || clockLabel(notice.at);
  $("#noticeDetailBody").textContent = noticeDetailText(notice) || noticeSummary(notice);
}

function openNoticeDetail(id) {
  state.noticeDetailKey = id;
  renderNoticeDetail();
}

function dismissNoticeById(id) {
  const notice = state.notices.find((item) => item.id === id);
  if (!notice) return;
  if (notice.source === "gate") state.gateNotice = null;
  if (notice.key) {
    // Remember closures for this browser session by stable message/notice key,
    // so a polling render cannot resurrect a notice the user already closed.
    state.dismissed.add(notice.key);
    persistDismissed();
  }
  removeNotice(id);
  if (state.noticeDetailKey === id) state.noticeDetailKey = null;
  renderNotices();
}

function dismissAllNotices() {
  for (const notice of [...state.notices]) dismissNoticeById(notice.id);
}

function toast(message, level = "info", options = {}) {
  upsertNotice({
    key: options.key || "",
    source: options.source || "toast",
    tag: options.tag || LEVEL_LABEL[level] || "通知",
    level,
    text: message,
    summary: options.summary || message,
    detail: options.detail || "",
    title: options.title || "",
    action: options.action || null,
    ttl: options.ttl ?? (level === "danger" ? 0 : 5200),
    sticky: level === "danger",
  });
  renderNotices();
}

const EDA_MODES = {
  offline: {
    short: "全离线",
    label: "全离线",
    detail: "在线器件库不可用，AT89C51RC-24PU / C613530 等在线器件搜不到。请切换到半离线/在线模式。",
    level: "warning",
  },
  "half-offline": {
    short: "半离线",
    label: "半离线（在线库可用）",
    detail: "在线器件库可用，离线工程与本地库照常使用。",
    level: "info",
  },
  online: {
    short: "在线",
    label: "在线",
    detail: "在线模式，云端器件库可用。",
    level: "ok",
  },
  unknown: {
    short: "状态未知",
    label: "状态未知",
    detail: "无法读取嘉立创 EDA 当前模式（未安装或 CLI 不可用）。",
    level: "muted",
  },
};

/* The EDA mode always comes from GET /api/eda/status (live `lceda-pro mode
   query`), never from project.eda_mode or old chat messages: those are frozen
   snapshots and previously caused a stale "全离线" banner. */
function edaModeView() {
  const status = state.edaStatus || state.health?.eda_status || null;
  const mode = String(status?.mode || "unknown").toLowerCase();
  const info = EDA_MODES[mode] || EDA_MODES.unknown;
  return { status, mode, info };
}

function renderEdaChip() {
  const chip = $("#edaChip");
  if (!chip) return;
  const eda = state.health?.eda;
  const view = edaModeView();
  if (!eda?.found) {
    chip.className = "chip warn";
    chip.innerHTML = `<i class="dot"></i> EDA 未安装`;
    chip.title = view.info.detail;
    return;
  }
  const shortVersion = String(eda.version || "").split(".e")[0];
  chip.className = view.mode === "offline" ? "chip warn" : "chip ok";
  chip.innerHTML = `<i class="dot"></i> EDA ${esc(shortVersion)} · ${esc(view.info.short)}`;
  chip.title = [eda.path, view.info.detail, "点击重新检测"].filter(Boolean).join(" · ");
}

async function refreshEdaStatus(force = false) {
  try {
    state.edaStatus = await api(`/api/eda/status${force ? "?refresh=1" : ""}`);
  } catch (err) {
    state.edaStatus = {
      ok: false,
      mode: "unknown",
      label: "未知",
      level: "muted",
      detail: `状态读取失败：${err.message}`,
      offline: false,
      half_offline: false,
      online: false,
    };
  }
  renderEdaChip();
  renderNotice();
  return state.edaStatus;
}

function modeNotice() {
  const { mode, info, status } = edaModeView();
  if (mode !== "offline" && mode !== "half-offline") return null;
  const summary = mode === "offline"
    ? "嘉立创 EDA 全离线：在线器件库不可用，请切换半离线/在线"
    : "嘉立创 EDA 半离线：在线器件库可用，离线工程照常";
  return {
    kind: "eda",
    key: `eda:${mode}`,
    tag: mode === "offline" ? "EDA 全离线" : "EDA 半离线",
    level: info.level,
    summary,
    detail: [
      `当前模式：${info.label}`,
      info.detail,
      status?.checked_at ? `实时检测：${status.checked_at}` : "",
      status?.source ? `来源：${status.source}` : "",
    ].filter(Boolean).join("\n"),
    title: "嘉立创 EDA 运行模式",
  };
}

function gateNotice(gate, options = {}) {
  if (!gate || gate.ok || !(gate.missing || []).length) return null;
  const names = gate.missing.map((item) => item.label || item.id).join("、");
  const ids = gate.missing.map((item) => item.id).sort().join(",");
  const stageTitle = gate.stage_title || gate.stage || "";
  const blockingTitle = options.blockingTitle || "";
  const summary = blockingTitle
    ? `阶段门：无法进入「${blockingTitle}」，上一阶段「${stageTitle}」缺少 ${gate.missing.length} 项必需产物`
    : `阶段门：「${stageTitle}」缺少 ${gate.missing.length} 项必需产物，已阻止继续`;
  const detail = [
    blockingTitle ? `目标阶段：${blockingTitle}` : "",
    `当前阶段：${stageTitle}`,
    `缺少必需产物（${gate.missing.length}）：`,
    ...gate.missing.map((item, index) => `  ${index + 1}. ${item.label || item.id}（${item.id || ""}）`),
    "补齐前不能通过本阶段，也不能进入下一步。",
  ].filter(Boolean).join("\n");
  return {
    kind: "gate",
    key: `gate:${state.project?.id || ""}:${gate.stage}:${ids}`,
    tag: "阶段门",
    level: "danger",
    summary,
    detail,
    text: detail,
    title: "阶段门禁阻止继续",
    action: options.action || null,
  };
}

function setGateNotice(gate, options = {}) {
  const notice = gateNotice(gate, options);
  state.gateNotice = notice;
  if (notice) {
    // A fresh 409 is a new event: re-show it even if the user closed the same
    // gate notice earlier. Closing the card still clears the current one.
    state.dismissed.delete(notice.key);
    persistDismissed();
  }
  renderNotice();
}

function mcuNotice() {
  const pending = pendingMcu();
  if (!pending) return null;
  const requested = pending.requested || {};
  const candidates = Array.isArray(pending.candidates) ? pending.candidates : [];
  const key = `mcu:${state.project?.id || ""}:${requested.mpn || ""}:${candidates.map((c) => c.mpn || c.lcsc).join(",")}`;
  const label = `${requested.mpn || "未命名"}${requested.lcsc ? ` / ${requested.lcsc}` : ""}`;
  return {
    kind: "mcu",
    key,
    tag: "主控待确认",
    level: "warning",
    summary: `主控 ${label} 未精确命中，需要确认${candidates.length ? `（${candidates.length} 个候选）` : "（无候选）"}`,
    detail: [
      `请求主控：${label}${requested.package ? ` · ${requested.package}` : ""}`,
      pending.reason || "精确 MPN 未在嘉立创 EDA 系统库中命中；主控不会自动替换。",
      candidates.length
        ? `候选（${candidates.length}）：\n${candidates.map((c, i) => `  ${i + 1}. ${c.mpn || "?"}${c.lcsc ? ` / ${c.lcsc}` : ""}${c.package ? ` · ${c.package}` : ""}`).join("\n")}`
        : "后端未给出候选，请上传符号或直接换主控。",
      "点击卡片中的候选会直接提交确认并重新生成 EDA；点“查看候选”可先看详情。",
    ].join("\n"),
    title: "主控待确认",
    action: {
      label: "查看候选",
      run: () => openMcuModal(candidates[0] || null, { mode: candidates.length ? "select" : "upload" }),
    },
  };
}

function mcuResultNotice() {
  const project = state.project;
  const result = project?.mcu_choice_result;
  if (!project || !result || result.ok !== false) return null;
  const choice = result.choice || {};
  const label = `${choice.mpn || choice.lcsc || "主控"}`;
  const key = `mcu-result:${project.id}:${result.at || result.error || "error"}`;
  return {
    kind: "mcu-result",
    key,
    tag: "主控重建失败",
    level: "danger",
    summary: `主控确认失败：${String(result.error || "EDA 重建未成功").slice(0, 120)}`,
    detail: [
      `主控：${label}${choice.package ? ` · ${choice.package}` : ""}`,
      `source：${choice.source || "user_selection"}`,
      `错误：${result.error || "未知错误"}`,
      result.pending_mcu ? "pending 仍然保留，可以换一个候选或上传符号后重试。" : "",
    ].filter(Boolean).join("\n"),
    title: "主控确认后的 EDA 重建失败",
  };
}

function syncPersistentNotices() {
  const gate = state.gateNotice;
  if (gate && !state.dismissed.has(gate.key)) {
    upsertNotice({ ...gate, source: "gate", sticky: true, ttl: 0 });
  } else if (!gate || state.dismissed.has(gate.key)) {
    removeNoticesBySource("gate");
  }

  const eda = modeNotice();
  for (const item of [...state.notices]) {
    if (item.source === "eda" && item.key !== eda?.key) removeNotice(item.id);
  }
  if (eda && !state.dismissed.has(eda.key)) {
    upsertNotice({ ...eda, source: "eda", sticky: true, ttl: 0 });
  }

  const mcu = mcuNotice();
  for (const item of [...state.notices]) {
    if (item.source === "mcu" && item.key !== mcu?.key) removeNotice(item.id);
  }
  if (mcu && !state.dismissed.has(mcu.key)) {
    upsertNotice({ ...mcu, source: "mcu", sticky: true, ttl: 0 });
  }

  const mcuResult = mcuResultNotice();
  for (const item of [...state.notices]) {
    if (item.source === "mcu-result" && item.key !== mcuResult?.key) removeNotice(item.id);
  }
  if (mcuResult && !state.dismissed.has(mcuResult.key)) {
    upsertNotice({ ...mcuResult, source: "mcu-result", sticky: true, ttl: 0 });
  }
}

function renderNotice() {
  syncPersistentNotices();
  renderNotices();
}

function handleBlocked(err, retry = null) {
  const data = err?.data || {};
  const missing = Array.isArray(data.missing_artifacts) ? data.missing_artifacts : [];
  if (!missing.length) return false;
  const gate = { stage: data.stage, stage_title: data.stage_title, missing, ok: false };
  const action = retry
    ? { label: "补齐重新生成", run: () => runProject({ until: retry.until, force: true }) }
    : null;
  setGateNotice(gate, { blockingTitle: data.blocking_stage_title || "", action });
  return true;
}

function handleApiError(err) {
  if (err?.status === 409 && handleBlocked(err)) return;
  const detail = err?.data && typeof err.data === "object"
    ? JSON.stringify(err.data, null, 2)
    : String(err?.message || err || "");
  toast(err?.message || "操作失败", "danger", {
    summary: `操作失败：${err?.message || "未知错误"}`,
    detail,
  });
}

/* --- collapsible workflow rail --------------------------------------------- */

function railCollapsed() {
  return document.documentElement.dataset.railCollapsed === "1";
}

function applyRailCollapsed(collapsed, { persist = true } = {}) {
  document.documentElement.dataset.railCollapsed = collapsed ? "1" : "0";
  const button = $("#railToggle");
  if (button) {
    button.setAttribute("aria-expanded", String(!collapsed));
    button.title = collapsed ? "展开流程侧栏（本地记住）" : "折叠流程侧栏（本地记住）";
    const label = button.querySelector(".rail-toggle-label");
    if (label) label.textContent = collapsed ? "展开" : "收起";
  }
  if (persist) {
    try {
      localStorage.setItem(RAIL_KEY, collapsed ? "1" : "0");
    } catch {
      /* localStorage unavailable: collapse still works for this page. */
    }
  }
}

function toggleRail() {
  applyRailCollapsed(!railCollapsed());
}

/* --- dark / light theme ----------------------------------------------------
   The whole workbench palette is CSS variables. Only the html[data-theme]
   attribute changes here; a stored choice is applied by the inline <head>
   script before first paint so there is no dark flash on reload. */

function themeName() {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

function applyTheme(theme, { persist = true } = {}) {
  const name = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = name;
  const button = $("#themeToggle");
  if (button) {
    const light = name === "light";
    button.setAttribute("aria-pressed", String(light));
    button.title = light ? "当前浅色主题；点击切换到深色工作台（本地记住）" : "当前深色工作台；点击切换到浅色主题（本地记住）";
    const label = $("#themeToggleLabel");
    if (label) label.textContent = light ? "深色" : "浅色";
    const icon = $("#themeToggleIcon");
    if (icon) icon.textContent = light ? "☾" : "☀";
  }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", name === "light" ? "#eef3f1" : "#050708");
  if (persist) {
    try {
      localStorage.setItem(THEME_KEY, name);
    } catch {
      /* localStorage unavailable: theme still applies for this page. */
    }
  }
}

function toggleTheme() {
  applyTheme(themeName() === "light" ? "dark" : "light");
}

/* --- agent grouping (messages[].agent from the backend) -------------------- */

const TOOL_AGENT_FALLBACK = {
  "lceda-pro": { id: "eda", name: "嘉立创 EDA", role: "tool", provider: "lceda-pro" },
  "eda-library": { id: "eda-library", name: "嘉立创库核对", role: "tool", provider: "eda-library" },
  "eda-mode": { id: "eda-mode", name: "EDA 环境快照", role: "tool", provider: "eda-mode" },
  "mcu-confirm": { id: "mcu", name: "主控确认", role: "tool", provider: "mcu-confirm" },
};

function agentOf(message) {
  if (message?.agent?.id) return message.agent;
  if (message?.role === "user") return { id: "user", name: "你", role: "user" };
  if (TOOL_AGENT_FALLBACK[message?.provider]) return TOOL_AGENT_FALLBACK[message.provider];
  const content = String(message?.content || "");
  if (content.startsWith("规划 Agent") || content.startsWith("规划模型")) {
    return { id: "plan", name: "规划 Agent", role: "subagent" };
  }
  if (content.slice(0, 160).includes("审查 Agent")) return { id: "review", name: "审查 Agent", role: "subagent" };
  return { id: "main", name: "BoardBlocks", role: "main" };
}

function isMainConversation(message) {
  if (message?.role === "user") return true;
  return agentOf(message).role === "main";
}

/* Tool/script text is deliberately not conversation. Fenced code blocks and
   explicit tool/code message kinds are removed before rendering, while every
   actual text/log summary is kept in full. */
function textOutput(content) {
  const raw = String(content ?? "");
  if (!raw.trim()) return "";
  return raw
    .replace(/```[\s\S]*?```/g, "")
    .replace(/<\/?(?:script|style)\b[^>]*>[\s\S]*?<\/?(?:script|style)>/gi, "")
    .trim();
}

function isTextMessage(message) {
  if (!message || typeof message !== "object") return false;
  const kind = String(message.kind || message.type || "").toLowerCase();
  if (["tool_call", "tool_result", "tool-result", "code", "script", "command", "json"].includes(kind)) return false;
  return !!textOutput(message.content);
}

function agentMessages(row) {
  const messages = state.project?.messages || [];
  return (row.message_indexes || [])
    .map((index) => messages[index])
    .filter(isTextMessage)
    .map((message) => ({ message, text: textOutput(message.content) }));
}

function subagentRows() {
  const project = state.project;
  if (!project) return [];
  let rows;
  if (Array.isArray(project.subagents) && project.subagents.length) {
    rows = project.subagents.map((row) => ({
      ...row,
      message_indexes: Array.isArray(row.message_indexes) ? row.message_indexes : [],
      run_indexes: Array.isArray(row.run_indexes) ? row.run_indexes : [],
    }));
  } else {
    const groups = new Map();
    (project.messages || []).forEach((message, index) => {
      const agent = agentOf(message);
      if (agent.role !== "tool" && agent.role !== "subagent") return;
      if (!groups.has(agent.id)) {
        groups.set(agent.id, {
          id: agent.id, name: agent.name, role: agent.role, provider: agent.provider || "",
          message_indexes: [], run_indexes: [], status: "done", current: "",
          message_count: 0, run_count: 0,
        });
      }
      const group = groups.get(agent.id);
      group.message_indexes.push(index);
      group.message_count += 1;
      group.current = " ".join(textOutput(message.content).split());
    });
    rows = [...groups.values()];
  }
  for (const row of rows) {
    const msgs = agentMessages(row);
    row.text_count = msgs.length;
    if (!row.current && msgs.length) {
      row.current = " ".join(msgs[msgs.length - 1].text.split());
    }
    if (!row.current) row.current = row.status === "running" ? "正在运行" : "暂无输出";
  }
  const order = { running: 0, error: 1, done: 2 };
  rows.sort((a, b) => (order[a.status] ?? 3) - (order[b.status] ?? 3));
  return rows;
}

function agentStatusLabel(status) {
  return { running: "RUNNING", done: "DONE", error: "ERROR" }[status] || String(status || "").toUpperCase();
}

/* --- MCU confirmation ------------------------------------------------------ */

function pendingMcu() {
  const project = state.project;
  if (!project) return null;
  // Every API project view includes pending_mcu explicitly (object or null),
  // so an explicit null is authoritative. Only legacy payloads without the key
  // fall back to scanning artifact contents.
  if (Object.prototype.hasOwnProperty.call(project, "pending_mcu")) {
    return project.pending_mcu && typeof project.pending_mcu === "object" ? project.pending_mcu : null;
  }
  for (const artifacts of Object.values(project.artifacts || {})) {
    for (const artifact of artifacts || []) {
      const content = artifact?.content;
      if (!content || typeof content !== "object") continue;
      if (content.pending_mcu && typeof content.pending_mcu === "object") return content.pending_mcu;
      if (content.schema === "boardblocks/eda-pending-mcu/v1") return content;
    }
  }
  return null;
}

function renderMcuCard() {
  const card = $("#mcuCard");
  if (!card) return;
  const pending = pendingMcu();
  if (!pending) {
    card.hidden = true;
    card.innerHTML = "";
    renderMcuActions();
    return;
  }
  const requested = pending.requested || {};
  const candidates = Array.isArray(pending.candidates) ? pending.candidates : [];
  const rows = candidates.map((candidate, index) => `
    <button class="mcu-candidate" type="button" data-mcu-candidate="${index}"
      title="直接提交 ${esc(candidate.mpn || candidate.lcsc || "该候选")} 并重新生成 EDA">
      <span>
        <strong>${esc(candidate.mpn || "未命名 MPN")}${candidate.lcsc ? ` / ${esc(candidate.lcsc)}` : ""}</strong>
        <small>${esc([candidate.package, candidate.manufacturer, candidate.description].filter(Boolean).join(" · ") || "无更多信息")}</small>
      </span>
      <span class="mcu-use">点击确认</span>
    </button>`).join("");
  const statusClass = state.mcuBusy ? " busy" : state.mcuError ? " error" : "";
  card.innerHTML = `
    <div class="mcu-head">
      <strong>主控待确认</strong>
      <span class="mcu-pill">PENDING</span>
      <span class="mcu-requested">请求：${esc(requested.mpn || "未命名")}${requested.lcsc ? ` / ${esc(requested.lcsc)}` : ""}${requested.package ? ` · ${esc(requested.package)}` : ""}</span>
    </div>
    <p class="mcu-reason">${esc(pending.reason || "精确 MPN 未在嘉立创 EDA 系统库中命中；主控不会自动替换。")}</p>
    ${rows || `<p class="mcu-reason">后端没有给出候选型号。请上传符号后填写精确 MPN/LCSC，或直接换主控。</p>`}
    <div class="mcu-actions">
      ${candidates.length ? `<button class="btn primary" type="button" id="mcuDetailBtn">查看候选</button>` : ""}
    </div>
    <p class="mcu-card-status${statusClass}" id="mcuCardStatus">${state.mcuBusy
      ? "正在提交确认，等待后端启动 EDA 重建…"
      : state.mcuError
        ? `提交失败：${esc(state.mcuError.split("\n")[0])}`
        : "点击候选可直接确认并重新生成；底部三个操作按钮固定可用。"}</p>`;
  card.hidden = false;
  $$("[data-mcu-candidate]").forEach((el) => {
    el.disabled = state.mcuBusy;
    el.addEventListener("click", () => submitMcuCandidate(Number(el.dataset.mcuCandidate)));
  });
  $("#mcuDetailBtn")?.addEventListener("click", () => openMcuModal(candidates[0] || null, { mode: "select" }));
  renderMcuActions();
}

function mcuChoiceFromCandidate(candidate) {
  return {
    mpn: String(candidate?.mpn || "").trim(),
    lcsc: String(candidate?.lcsc || "").trim(),
    package: String(candidate?.package || "").trim(),
    pins: candidate?.pin_count ?? candidate?.pins ?? "",
    source: "user_selection",
  };
}

function renderMcuActions() {
  const bar = $("#mcuFixedActions");
  if (!bar) return;
  const pending = pendingMcu();
  const modalOpen = !$("#mcuModal").hidden;
  const candidates = Array.isArray(pending?.candidates) ? pending.candidates : [];
  bar.hidden = !(pending || modalOpen);
  if (bar.hidden) return;
  const selection = state.mcuSelection;
  const label = pending?.requested?.mpn || pending?.requested?.lcsc
    || selection?.choice?.mpn || selection?.choice?.lcsc || "手动主控";
  $("#mcuFixedNote").textContent = state.mcuBusy
    ? `正在提交 ${label}，等待后端返回…`
    : `${pending ? "主控待确认" : "手动确认"}：${label}${candidates.length ? ` · ${candidates.length} 个候选` : " · 无候选"} · 按钮固定在视口底部`;
  const use = $("#mcuFixedUse");
  use.disabled = state.mcuBusy || (!candidates.length && !modalOpen);
  use.textContent = state.mcuBusy ? "提交中…" : "使用此候选";
  use.title = "提交所选候选并重新生成嘉立创 EDA";
}

function openMcuModal(candidate = null, { mode = "select" } = {}) {
  const pending = pendingMcu() || {};
  const candidates = Array.isArray(pending.candidates) ? pending.candidates : [];
  const requested = pending.requested || {};
  const chosen = candidate || (mode === "select" ? candidates[0] : null) || {
    mpn: requested.mpn || "",
    lcsc: "",
    package: requested.package || "",
    pins: requested.pin_count || "",
  };
  state.mcuError = "";
  state.mcuSelection = {
    mode,
    choice: {
      mpn: chosen.mpn || "",
      lcsc: chosen.lcsc || "",
      package: chosen.package || "",
      pins: chosen.pin_count ?? chosen.pins ?? "",
      source: mode === "upload" ? "user_upload" : "user_selection",
    },
  };
  renderMcuModal();
  $("#mcuModal").hidden = false;
  renderMcuActions();
}

function renderMcuModal() {
  const selection = state.mcuSelection;
  if (!selection) return;
  const pending = pendingMcu() || {};
  const candidates = Array.isArray(pending.candidates) ? pending.candidates : [];
  const requested = pending.requested || {};
  const isUpload = selection.mode === "upload";
  $("#mcuModalTitle").textContent = isUpload ? "上传符号 / 手动确认" : "使用候选主控";
  const choices = candidates.map((candidate, index) => {
    const selected = (selection.choice.mpn && candidate.mpn === selection.choice.mpn)
      || (!selection.choice.mpn && candidate.lcsc && candidate.lcsc === selection.choice.lcsc);
    return `
      <button class="mcu-modal-choice${selected ? " selected" : ""}" type="button" data-mcu-pick="${index}">
        <span><strong>${esc(candidate.mpn || "未命名")}${candidate.lcsc ? ` / ${esc(candidate.lcsc)}` : ""}</strong>
        <small>${esc([candidate.package, candidate.manufacturer, candidate.match].filter(Boolean).join(" · ") || "候选")}</small></span>
        <span class="mcu-pill">${selected ? "SELECTED" : "SELECT"}</span>
      </button>`;
  }).join("");
  $("#mcuModalBody").innerHTML = `
    ${isUpload
      ? `<p class="mcu-modal-note">这里不会自动上传文件。请先在嘉立创 EDA 中把符号加入用户库，然后填写精确 MPN/LCSC；生成器只会按你填写的型号尝试放置。</p>`
      : `<p class="mcu-modal-note">请求型号：<b>${esc(requested.mpn || "未命名")}</b>${requested.package ? ` · ${esc(requested.package)}` : ""}。只有精确命中系统库才会落位，否则 pending 会保留。</p>
         <div class="mcu-modal-candidates">${choices || `<p class="mcu-modal-note">后端未提供候选，请直接填写 MPN/LCSC。</p>`}</div>`}
    ${isUpload ? `<div class="mcu-upload-row">
      <label class="mcu-upload-label">官方 datasheet PDF
        <input type="file" id="mcuPdf" accept="application/pdf,.pdf">
      </label>
      <button class="btn ghost" id="mcuUploadBtn" type="button">解析并创建 EDA 器件</button>
      <p class="mcu-upload-status" id="mcuUploadStatus">上传后解析封装/引脚，并在嘉立创 EDA 个人库创建 symbol + footprint + device。</p>
    </div>` : ""}
    <div class="mcu-form">
      <label>MPN<input id="mcuMpn" autocomplete="off" maxlength="120" value="${esc(selection.choice.mpn)}"></label>
      <label>LCSC<input id="mcuLcsc" autocomplete="off" maxlength="40" value="${esc(selection.choice.lcsc)}"></label>
      <label>封装<input id="mcuPackage" autocomplete="off" maxlength="80" value="${esc(selection.choice.package)}"></label>
      <label>引脚数<input id="mcuPins" type="number" min="0" max="2000" value="${esc(selection.choice.pins)}"></label>
    </div>
    <p class="mcu-source">source: ${esc(selection.choice.source)} · 提交后会调用 POST /api/projects/{id}/eda/select-mcu 并重新生成 EDA。</p>`;
  $$("[data-mcu-pick]").forEach((el) => {
    el.addEventListener("click", () => {
      const candidate = candidates[Number(el.dataset.mcuPick)];
      if (!candidate) return;
      selection.mode = "select";
      selection.choice = {
        mpn: candidate.mpn || "",
        lcsc: candidate.lcsc || "",
        package: candidate.package || "",
        pins: candidate.pin_count ?? "",
        source: "user_selection",
      };
      state.mcuError = "";
      renderMcuModal();
    });
  });
  $("#mcuUploadBtn")?.addEventListener("click", uploadDatasheet);
  $("#outlineParseBtn")?.addEventListener("click", parseOutline);
  $("#outlineUploadBtn")?.addEventListener("click", uploadOutline);
  $("#outlineConfirmBtn")?.addEventListener("click", confirmOutline);
  $("#outlineCanvas")?.addEventListener("click", onOutlineCanvasClick);
  $$("[data-outline-tool]").forEach((el) => el.addEventListener("click", () => chooseOutlineTool(el.dataset.outlineTool)));
  $("#outlineUndo")?.addEventListener("click", () => { state.outlinePoints.pop(); renderOutlineDraft(); });
  $("#outlineApply")?.addEventListener("click", applyOutlineCanvas);
  ["mcuMpn", "mcuLcsc", "mcuPackage", "mcuPins"].forEach((id) => {
    $("#" + id)?.addEventListener("input", () => {
      const map = { mcuMpn: "mpn", mcuLcsc: "lcsc", mcuPackage: "package", mcuPins: "pins" };
      selection.choice[map[id]] = $("#" + id).value;
      selection.choice.source = selection.mode === "upload" ? "user_upload" : "user_selection";
      renderMcuActions();
    });
  });
  const error = $("#mcuModalError");
  if (error) {
    error.hidden = !state.mcuError;
    error.textContent = state.mcuError || "";
  }
  renderMcuActions();
}

async function uploadDatasheet() {
  const input = $("#mcuPdf");
  const status = $("#mcuUploadStatus");
  const file = input?.files?.[0];
  if (!file) {
    if (status) status.textContent = "请选择一个官方 datasheet PDF。";
    return;
  }
  if (!state.project || state.mcuBusy) return;
  state.mcuBusy = true;
  state.mcuError = "";
  if (status) status.textContent = "正在上传、解析封装/引脚，并尝试在 EDA 创建 symbol + footprint…";
  renderMcuCard();
  renderMcuActions();
  try {
    const form = new FormData();
    form.append("file", file);
    form.append("mpn", String(state.mcuSelection?.choice?.mpn || ""));
    const res = await fetch(`/api/projects/${encodeURIComponent(state.project.id)}/eda/upload-datasheet`, {
      method: "POST",
      body: form,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || data.message || `HTTP ${res.status}`);
    const parsed = data.parsed || {};
    const created = data.created || {};
    const pins = parsed.pins || [];
    const pinMap = parsed.pin_map || {};
    if (status) {
      status.textContent = created.ok
        ? `已创建 EDA 器件：${created.device_name || parsed.mpn || "自定义器件"}；${pins.length} 个引脚，正在继续生成。`
        : `datasheet 已解析（${pins.length} 引脚，置信度 ${parsed.confidence || "?"}），但 EDA 器件未创建：${created.error || "unknown"}。没有伪造可用器件。`;
    }
    if (created.ok) {
      const packageName = (parsed.package && parsed.package.name) || "";
      state.mcuSelection = {
        mode: "upload",
        choice: {
          mpn: parsed.mpn || state.mcuSelection?.choice?.mpn || "",
          lcsc: created.device_uuid || "",
          package: packageName,
          pins: pins.length || "",
          source: "user_upload",
          pin_map: pinMap,
          custom_part: created,
        },
      };
      state.project = data.project || state.project;
      await submitMcuChoice(state.mcuSelection.choice, { label: parsed.mpn || "自定义器件" });
    } else {
      state.project = data.project || state.project;
      state.mcuError = `${created.error || "CUSTOM_PART_FAILED"}\n${(created.detail || "")}\n${(created.warnings || []).join("\n")}`;
      renderAll();
      renderMcuModal();
    }
  } catch (err) {
    state.mcuError = err.message || String(err);
    if (status) status.textContent = `上传失败：${state.mcuError}`;
    renderMcuCard();
    renderMcuActions();
  } finally {
    state.mcuBusy = false;
    renderMcuCard();
    renderMcuActions();
  }
}

async function submitMcuChoice(choice, { label = "" } = {}) {
  if (!state.project || state.mcuBusy) return;
  const payload = {
    mpn: String(choice.mpn || "").trim(),
    lcsc: String(choice.lcsc || "").trim(),
    package: String(choice.package || "").trim(),
    pins: choice.pins === "" || choice.pins == null ? null : Number(choice.pins),
    source: String(choice.source || "user_selection"),
    pin_map: choice.pin_map || undefined,
    custom_part: choice.custom_part || undefined,
    regenerate: true,
  };
  if (!payload.mpn && !payload.lcsc) {
    toast("至少填写 MPN 或 LCSC；主控不能只靠封装确认。", "warning");
    return;
  }
  state.mcuBusy = true;
  state.mcuError = "";
  renderMcuCard();
  renderMcuActions();
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/eda/select-mcu`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    state.project = res.project || state.project;
    state.mcuSelection = null;
    $("#mcuModal").hidden = true;
    state.pendingEdaRegen = !!res.started;
    renderAll();
    if (res.started) {
      startPolling();
      toast(`已确认主控 ${label || payload.mpn || payload.lcsc}，正在重新生成 EDA`, "info", {
        summary: `主控已确认：${label || payload.mpn || payload.lcsc} · 正在重新生成 EDA`,
        detail: [
          `MPN：${payload.mpn || "—"}`,
          `LCSC：${payload.lcsc || "—"}`,
          `封装：${payload.package || "—"}`,
          `source：${payload.source}`,
          "pending 已提交；后台正在重建嘉立创 EDA 原理图，完成或失败会继续反馈。",
        ].join("\n"),
      });
    } else if (res.pending_mcu || pendingMcu()) {
      toast("主控已保存，但 EDA 仍未精确命中；pending 保留", "warning", {
        summary: `主控已保存但未落位：${label || payload.mpn || payload.lcsc}，pending 保留`,
        detail: JSON.stringify(res.pending_mcu || pendingMcu(), null, 2),
      });
    } else {
      toast("主控选择已保存；后端没有启动重新生成。", "warning");
    }
  } catch (err) {
    state.mcuError = `${err.message}${err.data ? `\n${JSON.stringify(err.data, null, 2)}` : ""}`;
    const detail = err.data && typeof err.data === "object"
      ? JSON.stringify(err.data, null, 2)
      : String(err.message || err);
    toast(`主控确认失败：${err.message}`, "danger", {
      summary: `主控确认失败：${err.message}`,
      detail,
    });
  } finally {
    state.mcuBusy = false;
    renderMcuCard();
    renderMcuActions();
    if (!$("#mcuModal").hidden) renderMcuModal();
  }
}

function submitMcuCandidate(index) {
  const pending = pendingMcu();
  const candidates = Array.isArray(pending?.candidates) ? pending.candidates : [];
  const candidate = candidates[index];
  if (!candidate) {
    openMcuModal(null, { mode: "upload" });
    return;
  }
  submitMcuChoice(mcuChoiceFromCandidate(candidate), { label: candidate.mpn || candidate.lcsc || "" });
}

function confirmMcuSelection() {
  if (!state.mcuSelection) return;
  submitMcuChoice(
    { ...state.mcuSelection.choice },
    { label: state.mcuSelection.choice.mpn || state.mcuSelection.choice.lcsc },
  );
}

function stageOf(id) {
  return (state.project?.stages || []).find((s) => s.id === id) || null;
}

function stageIndex(id) {
  return (state.project?.stages || []).findIndex((s) => s.id === id);
}

function currentStage() {
  const p = state.project;
  if (!p) return null;
  return stageOf(state.stageId) || stageOf(p.current_stage) || p.stages?.[0] || null;
}

function currentArtifacts() {
  const stage = currentStage();
  if (!stage || !state.project) return [];
  return state.project.artifacts?.[stage.id] || [];
}

function currentArtifact() {
  const list = currentArtifacts();
  return list.find((a) => a.id === state.artifactId) || list[0] || null;
}

function renderTop() {
  const p = state.project;
  renderEdaChip();

  const s = state.settings || {};
  const modelChip = $("#modelChip");
  const hasKey = !!s.has_key;
  const provider = s.provider || "demo";
  const effort = effortLabel(s.reasoning_effort);
  const live = hasKey && provider !== "demo";
  modelChip.className = live ? "chip ok" : "chip";
  modelChip.innerHTML = `<i class="dot"></i> ${live ? `${esc(provider.toUpperCase())} · ${esc(effort)}` : "DEMO"}`;
  modelChip.title = [
    `模型：${s.model || "demo"}`,
    `思考深度：${effort}（在对话框状态栏切换）`,
    hasKey ? "" : "未配置 Key",
  ].filter(Boolean).join(" · ");

  const runChip = $("#runChip");
  if (!p) {
    runChip.className = "chip";
    runChip.innerHTML = `<i class="dot"></i> 就绪`;
  } else if (p.running) {
    runChip.className = "chip live";
    runChip.innerHTML = `<i class="dot"></i> 生成中`;
  } else if (p.status === "done") {
    runChip.className = "chip ok";
    runChip.innerHTML = `<i class="dot"></i> 已完成`;
  } else {
    runChip.className = "chip";
    runChip.innerHTML = `<i class="dot"></i> 草稿`;
  }

  $("#modeBadge").textContent = p?.mode === "pro" ? "PRO MODE" : "GUIDED MODE";
  $("#railCount").textContent = `${String(p?.stages?.length || 8).padStart(2, "0")} NODES`;

  const button = $("#projectSelect");
  const nameEl = $("#projectCurrentName");
  const metaEl = $("#projectCurrentMeta");
  if (nameEl) nameEl.textContent = p?.name || (state.projects.length ? "选择项目" : "尚无项目");
  if (metaEl) {
    const stage = p ? currentStage() : null;
    metaEl.textContent = p
      ? `${stage?.title || p.current_stage || "项目"} · ${p.running ? "生成中" : p.status === "done" ? "完成" : p.status || "草稿"}`
      : `${state.projects.length} 个项目`;
  }
  if (button) button.title = p ? `项目：${p.name} · 点击打开项目库` : "打开项目库";
  const settingsBtn = $("#projectSettingsBtn");
  if (settingsBtn) {
    settingsBtn.disabled = !p;
    settingsBtn.title = p
      ? `项目设置：存储目录 / 设计规则${p.running ? "（生成中不可修改）" : ""}`
      : "打开项目后可修改存储目录与设计规则";
  }
}

function renderStages() {
  const list = $("#stageList");
  const p = state.project;
  if (!p) {
    list.innerHTML = "";
    return;
  }
  list.innerHTML = p.stages.map((stage, i) => {
    const active = stage.id === state.stageId;
    const cls = ["stage-item", active ? "active" : "", stage.status].filter(Boolean).join(" ");
    return `
      <button class="${cls}" data-stage="${esc(stage.id)}" title="${esc(`${stage.title} / ${stage.en} · ${stage.status}`)}">
        <span class="stage-num">${String(i + 1).padStart(2, "0")}</span>
        <span class="stage-label">
          <strong>${esc(stage.title)}</strong>
          <small>${esc(stage.en)}</small>
        </span>
        <span class="stage-tag tag tag-${esc(stage.status || "pending")}">${esc(STAGE_STATE_LABELS[stage.status] || stage.status || "待办")}</span>
      </button>`;
  }).join("");
  $$(".stage-item").forEach((el) => {
    el.addEventListener("click", () => {
      state.stageId = el.dataset.stage;
      state.artifactId = null;
      renderStages();
      renderStage();
      renderArtifacts();
    });
  });
}

function renderStage() {
  const p = state.project;
  const stage = currentStage();
  const gateNote = $("#gateNote");
  if (!p || !stage) {
    $("#stageKicker").textContent = "STAGE 01 / 08";
    $("#stageTitle").textContent = "需求";
    $("#stageDesc").textContent = "把一句需求变成可执行的需求与板框规格。";
    $("#stageActions").innerHTML = "";
    gateNote.hidden = true;
    gateNote.innerHTML = "";
    return;
  }
  const idx = stageIndex(stage.id);
  $("#stageKicker").textContent = `STAGE ${String(idx + 1).padStart(2, "0")} / ${String(p.stages.length).padStart(2, "0")} · ${stage.status.toUpperCase()}`;
  $("#stageTitle").textContent = stage.title;
  $("#stageDesc").textContent = stage.description || "";

  const gate = p.gates?.[stage.id];
  const produced = stage.status === "done" || stage.status === "approved";
  const gateBlocked = !!gate && !gate.ok && produced && (gate.missing || []).length > 0;
  if (gateBlocked) {
    const names = gate.missing.map((item) => `<b>${esc(item.label || item.id)}</b>`).join("、");
    gateNote.innerHTML = `<span class="gate-tag">门禁</span><span>缺少必需产物：${names}。补齐前不能通过本阶段，也不能进入下一步。</span>`;
    gateNote.hidden = false;
  } else {
    gateNote.hidden = true;
    gateNote.innerHTML = "";
  }

  const nextStage = p.stages[idx + 1] || null;
  const actions = [];
  if (p.running) {
    actions.push(`<button class="btn" disabled>生成中…</button>`);
  } else if (p.status === "draft" || p.status === "failed") {
    actions.push(`<button class="btn primary" id="runBtn">生成到原理图</button>`);
  } else if (p.status === "done") {
    actions.push(`<button class="btn primary" id="rerunBtn">重新生成到原理图</button>`);
  }
  if (stage.status === "done") {
    actions.push(`<button class="btn ghost${gateBlocked ? " gate-blocked" : ""}" id="approveBtn" title="${gateBlocked ? "缺少必需产物，无法通过" : "标记本阶段为已通过"}">通过本阶段</button>`);
  } else if (stage.status === "approved") {
    actions.push(`<button class="btn ghost" disabled>已通过</button>`);
  }
  if (stage.id === "schematic" && produced && currentArtifacts().some((a) => a.id === "eda_manifest")) {
    actions.push(`<button class="btn primary" id="buildPcbBtn">生成 PCB</button>`);
  }
  if (stage.id === "pcb") {
    actions.push(`<button class="btn ghost" id="feasibilityBtn">规划建议</button>`);
    actions.push(`<button class="btn ghost" id="outlineBtn">设计板框</button>`);
  }
  if (produced) {
    const label = nextStage ? "进入下一步" : "最后一步";
    const title = !nextStage
      ? "已是最后一步"
      : gateBlocked
        ? `缺少必需产物：${gate.missing.map((item) => item.label || item.id).join("、")}`
        : `通过「${stage.title}」并进入「${nextStage.title}」`;
    actions.push(`<button class="btn ghost${gateBlocked ? " gate-blocked" : ""}" id="advanceBtn"${nextStage ? "" : " disabled"} title="${esc(title)}">${label}</button>`);
  }
  actions.push(`<button class="btn ghost" id="resetBtn">重置</button>`);
  $("#stageActions").innerHTML = actions.join("");

  const runBtn = $("#runBtn") || $("#rerunBtn");
  if (runBtn) runBtn.addEventListener("click", () => runProject());
  $("#buildPcbBtn")?.addEventListener("click", buildPcb);
  $("#outlineBtn")?.addEventListener("click", openOutlineModal);
  $("#feasibilityBtn")?.addEventListener("click", openFeasibilityModal);
  $("#feasibilityApply")?.addEventListener("click", applyFeasibility);
  $("#feasibilityKeep")?.addEventListener("click", () => { $("#feasibilityModal").hidden = true; });
  const approveBtn = $("#approveBtn");
  if (approveBtn) approveBtn.addEventListener("click", approveStage);
  const advanceBtn = $("#advanceBtn");
  if (advanceBtn) advanceBtn.addEventListener("click", advanceStage);
  $("#resetBtn")?.addEventListener("click", resetProject);
}

function formatCount(value) {
  if (value === null || value === undefined) return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  if (n >= 1_000_000_000) return `${(n / 1_000_000_000).toFixed(1)}B`;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

function reasoningEffort() {
  return String(state.settings?.reasoning_effort || "max").toLowerCase();
}

function renderReasoningSwitch(effort = reasoningEffort()) {
  const value = REASONING_LABELS[effort] ? effort : "max";
  $$("#reasoningSwitch button").forEach((button) => {
    const active = button.dataset.effort === value;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", String(active));
    button.disabled = state.effortSaving;
  });
  const switchEl = $("#reasoningSwitch");
  if (switchEl) switchEl.dataset.effort = value;
}

async function setReasoningEffort(effort) {
  const next = REASONING_LABELS[effort] ? effort : "max";
  if (state.effortSaving) return;
  if (next === reasoningEffort()) return;
  const previous = reasoningEffort();
  state.effortSaving = true;
  state.settings = { ...(state.settings || {}), reasoning_effort: next };
  renderReasoningSwitch(next);
  try {
    const res = await api("/api/settings/reasoning", {
      method: "POST",
      body: JSON.stringify({ reasoning_effort: next }),
    });
    state.settings = { ...(state.settings || {}), ...res, reasoning_effort: res.reasoning_effort || next };
    if (state.health) state.health.provider = { ...(state.health.provider || {}), ...(state.settings || {}) };
    renderTop();
    renderRuntime();
    toast(`思考深度 ${effortLabel(next)}`, "info", {
      source: "reasoning",
      tag: "思考深度",
      ttl: 2600,
      summary: `思考深度已切换为 ${effortLabel(next)}`,
      detail: [
        `当前：${effortLabel(next)}`,
        "切换只影响之后发给模型的请求；不修改模型、Base URL 或 Key。",
        next === "off" ? "Off：不发送思考参数。" : "",
      ].filter(Boolean).join("\n"),
    });
  } catch (err) {
    state.settings = { ...(state.settings || {}), reasoning_effort: previous };
    renderReasoningSwitch(previous);
    renderTop();
    toast(`思考深度切换失败：${err.message}`, "danger", { summary: `思考深度切换失败：${err.message}` });
  } finally {
    state.effortSaving = false;
    renderReasoningSwitch(reasoningEffort());
  }
}

function renderRuntime() {
  const r = state.project?.runtime;
  const settings = state.settings || {};
  if (!r) {
    const live = !!settings.has_key && (settings.provider || "demo") !== "demo";
    $("#runtimeModel").textContent = live ? (settings.model || "Model") : "Demo Agent";
    $("#runtimeTarget").textContent = `TARGET ${settings.model || "demo"}`;
    renderReasoningSwitch(reasoningEffort());
    $("#runtimeMode").textContent = live ? "LIVE" : "DEMO";
    $("#runtimeMode").className = `runtime-mode${live ? " live" : ""}`;
    $("#runtimeRounds").textContent = "0";
    $("#runtimeSteps").textContent = "0";
    $("#runtimeTps").textContent = "—";
    $("#runtimeTokens").textContent = "—";
    $("#runtimeCache").textContent = "—";
    $("#runtimeCtx").textContent = "0%";
    $("#permissionList").innerHTML = "";
    return;
  }
  const model = r.model || {};
  const session = r.session || {};
  const modelName = model.model || settings.model || model.display || "Demo Agent";
  $("#runtimeModel").textContent = model.demo ? "Demo Agent" : modelName;
  $("#runtimeModel").title = model.demo ? "Demo 模式，无模型调用" : `当前模型：${modelName}`;
  $("#runtimeTarget").textContent = `TARGET ${model.demo ? (model.target || "demo") : modelName}`;
  renderReasoningSwitch(reasoningEffort());
  $("#runtimeMode").textContent = model.demo ? "DEMO" : "LIVE";
  $("#runtimeMode").className = `runtime-mode${model.demo ? "" : " live"}`;
  $("#runtimeRounds").textContent = formatCount(session.rounds);
  $("#runtimeSteps").textContent = formatCount(session.steps);
  $("#runtimeTps").textContent = session.tok_per_s == null ? "—" : Number(session.tok_per_s).toFixed(1);
  $("#runtimeTokens").textContent = formatCount(session.tokens);
  $("#runtimeCache").textContent = session.cache_hit == null ? "—" : `${Number(session.cache_hit).toFixed(1)}%`;
  $("#runtimeCtx").textContent = `${session.context_percent ?? 0}%`;
  $("#runtimeCtx").title = `上下文估算：${formatCount(session.context_tokens)} / 128k tok`;

  const statusText = { granted: "ALLOW", limited: "LIMITED", denied: "DENY", planned: "P1" };
  $("#permissionList").innerHTML = (r.permissions || []).map((p) => `
    <div class="permission-item">
      <span class="permission-dot ${esc(p.status)}"></span>
      <div>
        <div class="permission-label">${esc(p.label)}</div>
        <div class="permission-detail">${esc(p.detail || "")}</div>
      </div>
      <span class="permission-status ${esc(p.status)}">${esc(statusText[p.status] || p.status)}</span>
    </div>`).join("");
}

function agentMessageHtml(agent, entry) {
  const message = entry.message;
  return `
    <div class="agent-group-msg">
      <div class="who">${esc(agent.name || agent.id)}${message.provider ? ` · ${esc(message.provider)}` : ""}</div>
      <div class="text md">${markdown(entry.text)}</div>
      <div class="meta">${esc(message.at || "")}${message.provider ? ` · ${esc(message.provider)}` : ""}</div>
    </div>`;
}

function recordToolTrace(data, view) {
  if (!state.project || !data || typeof data !== "object") return;
  const detail = String(data.detail || view?.detail || view?.text || "").trim();
  if (!detail) return;
  const agent = data.agent || {};
  const row = {
    agent: String(agent.name || agent.id || data.agent_id || "main"),
    stage: String(data.stage_title || data.stage || data.phase || ""),
    detail,
    at: String(data.at || ""),
  };
  const last = state.toolTrace[state.toolTrace.length - 1];
  if (last && last.agent === row.agent && last.detail === row.detail) return;
  state.toolTrace.push(row);
  if (state.toolTrace.length > 40) state.toolTrace.shift();
  renderToolTrace();
}

function renderToolTrace() {
  const el = $("#toolTrace");
  if (!el) return;
  const rows = state.toolTrace || [];
  if (!rows.length) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  el.classList.toggle("open", state.toolTraceOpen);
  const latest = rows[rows.length - 1];
  $("#toolTraceCaret").textContent = state.toolTraceOpen ? "▾" : "▸";
  $("#toolTraceLatest").textContent = latest.detail;
  $("#toolTraceLatest").title = `${latest.agent} · ${latest.detail}`;
  $("#toolTraceMeta").textContent = `×${rows.length}`;
  $("#toolTraceToggle").title = `${latest.agent} · ${latest.detail}\n最近一次工具调用；点击${state.toolTraceOpen ? "收起" : "查看"}全部`;
  const body = $("#toolTraceRows");
  body.hidden = !state.toolTraceOpen;
  if (!state.toolTraceOpen) {
    body.innerHTML = "";
    return;
  }
  body.innerHTML = rows.map((row) => `
    <div class="tool-trace-row">
      <span class="tag tag-tool">${esc(row.agent)}</span>
      <span class="tt-stage">${esc(row.stage || "—")}</span>
      <span class="tt-detail">${esc(row.detail)}</span>
    </div>`).join("");
}

function renderAgentStrip() {
  const strip = $("#agentStrip");
  const rowsEl = $("#agentRows");
  const rows = subagentRows();
  if (!rows.length) {
    strip.hidden = true;
    rowsEl.hidden = true;
    rowsEl.innerHTML = "";
    if (state.agentView) state.agentView = null;
    return;
  }
  if (state.agentView && !rows.some((row) => row.id === state.agentView)) state.agentView = null;
  strip.hidden = false;
  const open = !!state.agentGroupOpen;
  strip.classList.toggle("open", open);
  strip.classList.toggle("collapsed", !open);
  $("#agentGroupToggle").setAttribute("aria-expanded", String(open));
  $("#agentGroupCaret").textContent = open ? "▾" : "▸";
  const running = rows.filter((row) => row.status === "running").length;
  const errors = rows.filter((row) => row.status === "error").length;
  const statusText = running ? `${running} running` : errors ? `${errors} error` : "all done";
  const active = rows.find((row) => row.status === "running") || rows[0];
  const latest = String(active.current || "暂无输出").replace(/\s+/g, " ");
  $("#agentGroupLatest").textContent = latest;
  $("#agentGroupMeta").textContent = `×${rows.length}`;
  $("#agentGroupToggle").title = `${active.name || active.id} · ${latest}\n${statusText}；点击${open ? "收起" : "展开全部文本"}`;
  $("#agentGroupLatest").title = latest;
  rowsEl.hidden = !open;
  if (!open) {
    rowsEl.innerHTML = "";
    return;
  }
  rowsEl.innerHTML = rows.map((row) => {
    const msgs = agentMessages(row);
    const body = msgs.length
      ? msgs.map((entry) => agentMessageHtml(row, entry)).join("")
      : `<div class="agent-empty">${row.status === "running" ? "正在运行，暂无文本输出…" : "暂无文本输出。"}</div>`;
    return `
      <article class="agent-group-item" data-status="${esc(row.status || "done")}" data-agent-id="${esc(row.id)}">
        <div class="agent-item-head">
          <span class="agent-item-name">${esc(row.name || row.id)}</span>
          <span class="tag tag-${esc(row.status || "done")} agent-item-status">${esc(agentStatusLabel(row.status))}</span>
          <span class="agent-item-count">${msgs.length} 条文本${row.run_count ? ` · ${row.run_count} runs` : ""}</span>
          <button class="agent-item-open" type="button" data-agent-open="${esc(row.id)}">单独查看</button>
        </div>
        <div class="agent-group-msgs">${body}</div>
      </article>`;
  }).join("");
  $$("[data-agent-open]").forEach((el) => {
    el.addEventListener("click", () => {
      state.agentGroupOpen = false;
      state.agentView = el.dataset.agentOpen;
      renderChat();
    });
  });
}

function renderAgentView() {
  const panel = $(".chat-panel");
  const view = $("#agentView");
  const agent = subagentRows().find((row) => row.id === state.agentView);
  if (!agent) {
    state.agentView = null;
    view.hidden = true;
    panel.classList.remove("viewing-agent");
    return;
  }
  panel.classList.add("viewing-agent");
  view.hidden = false;
  const msgs = agentMessages(agent);
  const runIndexes = Array.isArray(agent.run_indexes) ? agent.run_indexes : [];
  const runs = runIndexes.map((index) => (state.project?.agent_runs || [])[index]).filter(Boolean);
  $("#agentViewName").textContent = agent.name || agent.id;
  $("#agentViewStatus").textContent = [
    agentStatusLabel(agent.status),
    `${msgs.length} 条文本`,
    `${runs.length} runs`,
  ].join(" · ");
  const runsHtml = runs.map((run) => `
    <div class="agent-run" data-status="${esc(run.status || "ok")}">
      <div class="agent-run-top">
        <b>${esc(run.stage || "run")}</b>
        <span>${esc(run.status || "ok")}</span>
        ${run.provider ? `<span>${esc(run.provider)}</span>` : ""}
        ${run.model ? `<span>${esc(run.model)}</span>` : ""}
        ${run.tokens ? `<span>${formatCount(run.tokens)} tok</span>` : ""}
      </div>
      ${run.error ? `<p class="agent-run-error">${esc(run.error)}</p>` : ""}
    </div>`).join("");
  const messagesHtml = msgs.map((entry) => `
    <div class="agent-msg">
      <div class="who">${esc(agent.name || agent.id)}${entry.message.provider ? ` · ${esc(entry.message.provider)}` : ""}</div>
      <div class="bubble md">${markdown(entry.text)}</div>
      <div class="meta">${esc(entry.message.at || "")}${entry.message.provider ? ` · ${esc(entry.message.provider)}` : ""}</div>
    </div>`).join("");
  const log = $("#agentViewLog");
  log.innerHTML = runsHtml + messagesHtml
    || `<div class="agent-empty">${agent.status === "running" ? "正在运行，暂无文本输出…" : "该子代理还没有文本输出。"}</div>`;
  log.scrollTop = log.scrollHeight;
}

function activeStream(project = state.project) {
  if (!state.stream || !project) return null;
  return String(state.stream.projectId) === String(project.id) ? state.stream : null;
}

function streamMessageHtml(stream) {
  return `
    <div class="msg user stream-msg" data-stream-role="user">
      <div class="who">YOU <span class="stream-live">LIVE</span></div>
      <div class="bubble">${esc(stream.userText)}</div>
    </div>
    <div class="msg assistant stream-msg" data-stream-role="assistant">
      <div class="who">BOARDBLOCKS${stream.active ? ' <span class="stream-live">STREAMING</span>' : ""}</div>
      <div class="bubble streaming${stream.error ? " stream-error" : ""}" id="streamAssistantBubble">
        <div class="stream-status" id="streamStatus" title="${esc(stream.statusDetail || "")}">
          <i></i>
          <span id="streamStatusText">${esc(stream.statusText || "规划中…")}</span>
          ${stream.statusPhase ? `<span class="stream-phase" id="streamStatusPhase">${esc(stream.statusPhase)}</span>` : ""}
        </div>
        <div class="stream-text md" id="streamAssistantText">${markdown(stream.assistantText || "")}</div>
        <div class="stream-error-text" id="streamErrorText"${stream.error ? "" : " hidden"}>${esc(stream.error || "")}</div>
      </div>
    </div>`;
}

function updateStreamDom({ scroll = true } = {}) {
  const stream = state.stream;
  if (!stream) return;
  const log = $("#chatLog");
  const stick = log ? log.scrollHeight - log.scrollTop - log.clientHeight < 160 : false;
  const text = $("#streamAssistantText");
  if (text) {
    if (text.dataset.raw !== stream.assistantText) {
      text.dataset.raw = stream.assistantText || "";
      text.innerHTML = markdown(stream.assistantText || "");
    }
  }
  const statusText = $("#streamStatusText");
  if (statusText) statusText.textContent = stream.statusText || (stream.active ? "规划中…" : "已停止");
  const status = $("#streamStatus");
  if (status) {
    status.title = stream.statusDetail || "";
    let phase = $("#streamStatusPhase");
    if (stream.statusPhase) {
      if (!phase) {
        phase = document.createElement("span");
        phase.className = "stream-phase";
        phase.id = "streamStatusPhase";
        status.appendChild(phase);
      }
      phase.textContent = stream.statusPhase;
    } else if (phase) {
      phase.remove();
    }
  }
  const bubble = $("#streamAssistantBubble");
  if (bubble) {
    bubble.classList.toggle("streaming", !!stream.active && !stream.error);
    bubble.classList.toggle("stream-error", !!stream.error);
  }
  const errorText = $("#streamErrorText");
  if (errorText) {
    errorText.hidden = !stream.error;
    errorText.textContent = stream.error || "";
  }
  if (scroll && stick && log) log.scrollTop = log.scrollHeight;
}

function renderChat() {
  renderToolTrace();
  renderAgentStrip();
  const log = $("#chatLog");
  const p = state.project;
  if (!p) {
    $("#agentView").hidden = true;
    $(".chat-panel").classList.remove("viewing-agent");
    log.innerHTML = `<div class="empty"><div class="empty-mark">＋</div><p>还没有项目</p><small>新建一个开发板，或打开示例</small></div>`;
    return;
  }
  if (state.agentView) {
    renderAgentView();
    return;
  }
  $(".chat-panel").classList.remove("viewing-agent");
  $("#agentView").hidden = true;
  const mainMessages = (p.messages || []).filter(isMainConversation);
  const stream = activeStream(p);
  if (!mainMessages.length && !stream) {
    log.innerHTML = `<div class="empty"><div class="empty-mark">＋</div><p>主对话还没有消息</p><small>子代理默认折叠在上方一条；展开可看全部文本</small></div>`;
    return;
  }
  log.innerHTML = mainMessages.map((m) => {
    const role = m.role === "user" ? "user" : "assistant";
    const who = role === "user" ? "YOU" : "BOARDBLOCKS";
    const localControl = m.provider === "local" && /^开始生成/.test(m.content || "");
    const meta = localControl
      ? `<div class="meta">local control · no model call</div>`
      : (m.provider ? `<div class="meta">${esc(m.provider)}</div>` : "");
    const body = role === "assistant" ? markdown(m.content) : esc(m.content);
    return `<div class="msg ${role}"><div class="who">${who}</div><div class="bubble${role === "assistant" ? " md" : ""}">${body}</div>${meta}</div>`;
  }).join("") + (stream ? streamMessageHtml(stream) : "");
  log.scrollTop = log.scrollHeight;
}

function renderArtifacts() {
  const tabs = $("#artifactTabs");
  const view = $("#artifactView");
  const note = $("#artifactNote");
  const artifacts = currentArtifacts();
  $("#artifactCount").textContent = `${artifacts.length} file${artifacts.length === 1 ? "" : "s"}`;
  if (!artifacts.length) {
    tabs.innerHTML = "";
    view.innerHTML = `<div class="empty"><div class="empty-mark">＋</div><p>本阶段还没有产物</p><small>点击“生成到原理图”或等待阶段完成</small></div>`;
    note.textContent = "";
    return;
  }
  if (!artifacts.some((a) => a.id === state.artifactId)) {
    state.artifactId = artifacts[0].id;
  }
  const stage = currentStage();
  const required = new Set((stage && state.project?.gates?.[stage.id]?.required) || []);
  tabs.innerHTML = artifacts.map((a) => `
    <span class="artifact-tab-wrap">
      <button class="artifact-tab ${a.id === state.artifactId ? "active" : ""}" data-artifact="${esc(a.id)}">
        ${esc(a.name)}
      </button>
      <button class="artifact-tab-del" data-del-artifact="${esc(a.id)}" type="button"
        title="${required.has(a.id) ? "必需产物；删除后阶段门禁会阻止继续" : "删除该产物"}：${esc(a.name)}"
        aria-label="删除 ${esc(a.name)}">×</button>
    </span>`).join("");
  $$(".artifact-tab").forEach((el) => {
    el.addEventListener("click", () => {
      state.artifactId = el.dataset.artifact;
      renderArtifacts();
    });
  });
  $$(".artifact-tab-del").forEach((el) => {
    let timer = null;
    el.addEventListener("click", (event) => {
      event.stopPropagation();
      if (el.dataset.armed === "1") {
        clearTimeout(timer);
        deleteArtifact(el.dataset.delArtifact);
        return;
      }
      el.dataset.armed = "1";
      el.classList.add("armed");
      el.textContent = "✓";
      el.title = "再点一次确认删除（3 秒内）";
      timer = setTimeout(() => {
        el.dataset.armed = "";
        el.classList.remove("armed");
        el.textContent = "×";
      }, 3000);
    });
  });
  renderArtifact(artifacts.find((a) => a.id === state.artifactId) || artifacts[0], view, note);
}

function renderArtifact(artifact, view, note) {
  if (!artifact) return;
  const content = artifact.content;
  const kind = artifact.kind;
  if (kind === "image") {
    const src = artifact.id === "pcb_preview"
      ? `/api/projects/${encodeURIComponent(state.project.id)}/pcb/png?t=${Date.now()}`
      : `/api/projects/${encodeURIComponent(state.project.id)}/artifacts/${encodeURIComponent(artifact.id)}/raw`;
    view.innerHTML = `<div class="artifact-image"><img src="${src}" alt="${esc(artifact.name || "PCB preview")}"></div>`;
    note.textContent = "真实嘉立创 EDA 渲染；点击下载 PDF / Gerber 查看完整版图。";
  } else if (kind === "svg") {
    const wide = artifact.id === "schematic_svg" || artifact.id === "board_svg";
    // Locally rendered vector artifacts bake the dark palette into the SVG;
    // light mode inverts them. EDA-exported SVGs use a white canvas and are
    // left untouched.
    const autoInvert = artifact.id === "schematic_svg"
      || artifact.id === "board_svg"
      || String(content || "").includes('fill="#060a0c"');
    view.innerHTML = `<div class="svg-scroll ${wide ? "wide " : ""}${autoInvert ? "svg-auto-invert" : ""}">${content || ""}</div>`;
    const svg = view.querySelector("svg");
    if (svg) {
      svg.style.cursor = "zoom-in";
      svg.title = "点击打开原图";
      svg.addEventListener("click", () => {
        const raw = `/api/projects/${encodeURIComponent(state.project.id)}/artifacts/${encodeURIComponent(artifact.id)}/raw`;
        window.open(raw, "_blank", "noopener");
      });
    }
  } else if (kind === "json") {
    view.innerHTML = `<pre>${esc(JSON.stringify(content, null, 2))}</pre>`;
  } else if (kind === "csv") {
    view.innerHTML = csvTable(content);
  } else if (kind === "markdown") {
    view.innerHTML = `<div class="md">${markdown(content)}</div>`;
  } else {
    view.innerHTML = `<pre>${esc(content)}</pre>`;
  }
  note.innerHTML = `
    <span>${esc(artifact.note || "")}</span>
    <a href="/api/projects/${encodeURIComponent(state.project.id)}/artifacts/${encodeURIComponent(artifact.id)}/raw"
       target="_blank" rel="noopener" style="float:right;margin-left:12px">打开原图</a>
    <a href="/api/projects/${encodeURIComponent(state.project.id)}/artifacts/${encodeURIComponent(artifact.id)}/download"
       target="_blank" rel="noopener" style="float:right">下载 ${esc(artifact.name)}</a>`;
}

function inlineMarkdown(text) {
  return String(text || "")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
}

function markdown(text) {
  const lines = String(text || "").split(/\r?\n/);
  const out = [];
  let list = false;
  let table = null;
  let code = null;
  const closeCode = () => {
    if (code) { out.push(`<pre class="md-code"><code>${esc(code.lines.join("\n"))}</code></pre>`); code = null; }
  };
  const closeList = () => { if (list) { out.push("</ul>"); list = false; } };
  const closeTable = () => {
    if (table) {
      out.push(`<table><thead><tr>${table.header.map((c) => `<th>${inlineMarkdown(esc(c))}</th>`).join("")}</tr></thead><tbody>${table.rows.map((r) => `<tr>${r.map((c) => `<td>${inlineMarkdown(esc(c))}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
      table = null;
    }
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
    const fence = line.match(/^\s*```(.*)$/);
    if (fence) {
      if (code) closeCode();
      else { closeList(); closeTable(); code = { lang: fence[1].trim(), lines: [] }; }
      continue;
    }
    if (code) { code.lines.push(raw); continue; }
    if (/^\|/.test(line)) {
      closeList();
      const cells = line.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      if (!table) {
        table = { header: cells, rows: [] };
      } else if (!cells.every((c) => /^:?-{2,}:?$/.test(c))) {
        table.rows.push(cells);
      }
      continue;
    }
    closeTable();
    if (!line.trim()) { closeList(); continue; }
    if (/^(-{3,}|\*{3,})$/.test(line.trim())) { closeList(); out.push(`<hr>`); continue; }
    const h = line.match(/^(#{1,4})\s+(.*)$/);
    if (h) { closeList(); out.push(`<h${Math.min(4, h[1].length + 1)}>${inlineMarkdown(esc(h[2]))}</h${Math.min(4, h[1].length + 1)}>`); continue; }
    if (/^[-*]\s+/.test(line)) {
      if (!list) { out.push("<ul>"); list = true; }
      out.push(`<li>${inlineMarkdown(esc(line.replace(/^[-*]\s+/, "")))}</li>`);
      continue;
    }
    if (/^>\s?/.test(line)) { closeList(); out.push(`<blockquote>${inlineMarkdown(esc(line.replace(/^>\s?/, "")))}</blockquote>`); continue; }
    closeList();
    out.push(`<p>${inlineMarkdown(esc(line))}</p>`);
  }
  closeList();
  closeTable();
  closeCode();
  return out.join("");
}

function csvTable(text) {
  const rows = [];
  let row = [];
  let cur = "";
  let quote = false;
  const src = String(text || "");
  for (let i = 0; i < src.length; i++) {
    const ch = src[i];
    if (ch === '"') {
      if (quote && src[i + 1] === '"') { cur += '"'; i++; } else { quote = !quote; }
    } else if (ch === "," && !quote) {
      row.push(cur); cur = "";
    } else if ((ch === "\n" || ch === "\r") && !quote) {
      if (ch === "\r" && src[i + 1] === "\n") i++;
      row.push(cur); cur = "";
      if (row.some((c) => c !== "")) rows.push(row);
      row = [];
    } else {
      cur += ch;
    }
  }
  row.push(cur);
  if (row.some((c) => c !== "")) rows.push(row);
  if (!rows.length) return "<pre></pre>";
  const head = rows[0];
  const body = rows.slice(1);
  return `<table><thead><tr>${head.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${body.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}

function renderAll() {
  renderTop();
  renderStages();
  renderStage();
  renderMcuCard();
  renderChat();
  renderArtifacts();
  renderRuntime();
  renderNotice();
  renderMcuActions();
}

async function selectProject(id, { clearNotices = true } = {}) {
  if (!id) return;
  if (state.stream && state.stream.projectId !== String(id)) cancelStream("已切换项目");
  closeBlockingPanels();
  try {
    const project = await api(`/api/projects/${encodeURIComponent(id)}`);
    state.project = project;
    state.stageId = project.current_stage || project.stages?.[0]?.id || "intake";
    state.artifactId = null;
    state.gateNotice = null;
    state.agentView = null;
    state.agentGroupOpen = false;
    state.toolTrace = [];
    state.toolTraceOpen = false;
    state.mcuBusy = false;
    state.mcuError = "";
    state.mcuSelection = null;
    state.pendingEdaRegen = false;
    $("#mcuModal").hidden = true;
    $("#projectSettingsModal").hidden = true;
    // A real project switch (or re-detect) re-arms dismissed notices; a plain
    // page reload keeps the "closed for this session" decision.
    if (clearNotices) clearDismissals(["gate:", "eda:", "mcu:", "mcu-result:"]);
    renderAll();
    if (project.running) startPolling();
    else stopPolling();
    await refreshEdaStatus(true);
  } catch (err) {
    toast(`打开项目失败：${err.message}`, "danger");
  }
}

async function refreshProjects() {
  const data = await api("/api/projects");
  const normalized = normalizeProjectList(data);
  state.projects = normalized.projects;
  if (normalized.folders) {
    state.folders = normalizeFolders(normalized.folders);
    state.foldersLoaded = true;
    state.foldersError = "";
  }
}

/* --- project library: folders, rename, move, delete ------------------------
   New backend contract (being implemented in parallel):
     POST   /api/folders                      {name}
     GET    /api/folders
     POST   /api/projects/{id}/rename         {name}
     POST   /api/projects/{id}/move           {folder_id | null}
     DELETE /api/projects/{id}
   Until an endpoint answers 2xx nothing is written to local state: missing
   folders are surfaced as an explicit "接口未就绪" banner instead of a fake
   local folder. */

const STAGE_LABELS = {
  intake: "需求", mcu: "主控", io: "IO 规划", power: "电源", sourcing: "选型",
  schematic: "原理图", pcb: "PCB", fab: "制造包", bringup: "上电测试",
};
const PROJECT_STATUS_LABELS = { draft: "草稿", running: "生成中", done: "完成", failed: "失败" };
const STAGE_STATE_LABELS = {
  pending: "待办", running: "进行中", done: "已完成", approved: "已通过", failed: "失败",
};

function normalizeProjectList(data) {
  if (Array.isArray(data)) return { projects: data.filter((item) => item && item.id), folders: null };
  const list = Array.isArray(data?.projects) ? data.projects : Array.isArray(data?.items) ? data.items : null;
  if (list) {
    return {
      projects: list.filter((item) => item && item.id),
      folders: Array.isArray(data.folders) ? data.folders : Array.isArray(data.items_folders) ? data.items_folders : null,
    };
  }
  return { projects: [], folders: null };
}

function normalizeFolders(data) {
  const raw = Array.isArray(data) ? data
    : Array.isArray(data?.folders) ? data.folders
      : Array.isArray(data?.items) ? data.items : [];
  return raw
    .filter((item) => item && (item.id || item.name))
    .map((item) => ({
      id: String(item.id || item.folder_id || item.name),
      name: String(item.name || item.title || item.id || "未命名文件夹"),
      parent_id: item.parent_id || null,
    }));
}

function folderIdOf(project) {
  if (!project) return "";
  if (project.folder_id) return String(project.folder_id);
  if (project.folderId) return String(project.folderId);
  if (project.folder?.id) return String(project.folder.id);
  if (project.folder?.folder_id) return String(project.folder.folder_id);
  return "";
}

function projectById(id) {
  return state.projects.find((item) => String(item.id) === String(id)) || null;
}

function folderLabel(folderId) {
  if (!folderId) return "未分组";
  return state.folders.find((folder) => String(folder.id) === String(folderId))?.name || "未分组";
}

function projectGroups() {
  const known = new Set(state.folders.map((folder) => String(folder.id)));
  const groups = state.folders.map((folder) => ({
    id: String(folder.id),
    key: `folder:${folder.id}`,
    name: folder.name,
    folder: true,
    projects: [],
  }));
  const map = new Map(groups.map((group) => [group.id, group]));
  const ungrouped = { id: "", key: "folder:__unfiled__", name: "未分组", folder: false, projects: [] };
  for (const project of state.projects) {
    const fid = folderIdOf(project);
    const group = (fid && known.has(fid) ? map.get(fid) : null) || ungrouped;
    group.projects.push(project);
  }
  groups.push(ungrouped);
  return groups;
}

function projectMeta(project) {
  const bits = [STAGE_LABELS[project.current_stage] || project.current_stage || "需求"];
  if (project.running) bits.push("生成中");
  else if (project.status) bits.push(PROJECT_STATUS_LABELS[project.status] || project.status);
  if (Number.isFinite(Number(project.artifact_count))) bits.push(`${Number(project.artifact_count)} 产物`);
  if (project.storage_custom) bits.push("自定义目录");
  if (project.updated_at) {
    try {
      bits.push(new Date(project.updated_at).toLocaleString("zh-CN", {
        month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
      }));
    } catch { /* keep the other bits */ }
  }
  return bits.join(" · ");
}

function renderProjectBoard() {
  const board = $("#projectBoard");
  const body = $("#projectBoardBody");
  if (!board || !body) return;
  if (!state.projectBoardOpen) {
    board.hidden = true;
    return;
  }
  board.hidden = false;
  $("#projectSelect").setAttribute("aria-expanded", "true");
  $("#projectBoardTitle").textContent = `${state.projects.length} 个项目 · ${state.folders.length} 个文件夹`;
  const note = $("#projectBoardNote");
  if (state.foldersError) {
    note.hidden = false;
    note.textContent = `${state.foldersError}。文件夹分组和拖拽仍按占位显示；创建/移动失败会明确报错，不会在本地伪造成功。`;
  } else {
    note.hidden = true;
    note.textContent = "";
  }
  const groups = projectGroups();
  body.innerHTML = groups.map((group) => {
    const closed = state.folderClosed.has(group.key);
    const rows = group.projects.map((project) => {
      const current = String(state.project?.id) === String(project.id);
      return `
        <div class="project-row${current ? " current" : ""}" data-project-row="${esc(project.id)}"
          data-project-id="${esc(project.id)}" data-status="${esc(project.status || "draft")}"
          draggable="true" role="button" tabindex="0" title="${esc(`${project.name}\n${projectMeta(project)}\n拖动到文件夹可移动`)}">
          <span class="project-row-dot"></span>
          <span class="project-row-main">
            <strong>${esc(project.name)}</strong>
            <small>${esc(projectMeta(project))}</small>
          </span>
          <span class="project-row-badge">${project.demo ? "DEMO" : esc((project.mode || "GUIDED").toUpperCase())}</span>
          <button class="project-row-more" type="button" data-project-menu="${esc(project.id)}"
            aria-label="${esc(project.name)} 的项目菜单" title="重命名 / 移动 / 删除">⋯</button>
        </div>`;
    }).join("");
    const emptyText = group.folder && state.foldersError
      ? "文件夹接口未就绪"
      : "拖项目到这里";
    return `
      <section class="pfolder${closed ? " closed" : " open"}" data-folder-group="${esc(group.key)}">
        <button class="pfolder-head" type="button" data-folder-toggle="${esc(group.key)}"
          data-folder-drop="${esc(group.id || "__unfiled__")}" title="${esc(group.folder ? `文件夹：${group.name}` : "未分组项目；拖到这里可移出文件夹")}">
          <span class="pfolder-caret">▸</span>
          <span class="pfolder-icon">${group.folder ? "▤" : "◇"}</span>
          <span class="pfolder-name">${esc(group.name)}</span>
          <span class="pfolder-count">${group.projects.length}</span>
          <span class="pfolder-drop-hint">松开移动到此处</span>
        </button>
        <div class="pfolder-items">
          ${rows || `<div class="pfolder-empty">${esc(emptyText)}</div>`}
        </div>
      </section>`;
  }).join("");
}

function openProjectBoard() {
  state.projectBoardOpen = true;
  renderProjectBoard();
  if (!state.foldersLoaded || state.foldersError) loadFolders({ quiet: true });
  setTimeout(() => $("#projectBoardClose")?.focus(), 0);
}

function toggleFolder(key) {
  if (state.folderClosed.has(key)) state.folderClosed.delete(key);
  else state.folderClosed.add(key);
  persistFolderClosed();
  renderProjectBoard();
}

function closeProjectBoard() {
  state.projectBoardOpen = false;
  const board = $("#projectBoard");
  if (board) board.hidden = true;
  $("#projectSelect")?.setAttribute("aria-expanded", "false");
  closeProjectContextMenu();
}

function toggleProjectBoard() {
  if (state.projectBoardOpen) closeProjectBoard();
  else openProjectBoard();
}

async function loadFolders({ quiet = false } = {}) {
  try {
    const data = await api("/api/folders");
    state.folders = normalizeFolders(data);
    state.foldersLoaded = true;
    state.foldersError = "";
  } catch (err) {
    state.foldersLoaded = true;
    state.foldersError = err.status === 404
      ? "文件夹接口尚未就绪（GET /api/folders 返回 404）"
      : `文件夹列表读取失败：${err.message}`;
    if (!quiet) toast(state.foldersError, "warning", { summary: state.foldersError });
  }
  if (state.projectBoardOpen) renderProjectBoard();
  return state.folders;
}

function openProjectContextMenu(id, event) {
  const project = projectById(id);
  if (!project) return;
  state.contextProjectId = id;
  const menu = $("#projectContextMenu");
  if (!menu) return;
  $("#projectContextTitle").textContent = project.name;
  menu.hidden = false;
  const point = event || {};
  const rect = event?.currentTarget?.getBoundingClientRect?.();
  let x = Number.isFinite(point.clientX) && point.clientX > 0 ? point.clientX : (rect?.left || 12);
  let y = Number.isFinite(point.clientY) && point.clientY > 0 ? point.clientY : (rect?.bottom || 100);
  menu.style.left = `${x}px`;
  menu.style.top = `${y}px`;
  requestAnimationFrame(() => {
    const box = menu.getBoundingClientRect();
    const maxX = window.innerWidth - box.width - 8;
    const maxY = window.innerHeight - box.height - 8;
    if (box.right > window.innerWidth - 8) menu.style.left = `${Math.max(8, maxX)}px`;
    if (box.bottom > window.innerHeight - 8) menu.style.top = `${Math.max(8, maxY)}px`;
  });
}

function closeProjectContextMenu() {
  const menu = $("#projectContextMenu");
  if (menu) menu.hidden = true;
  state.contextProjectId = null;
}

function closeBlockingPanels() {
  closeProjectContextMenu();
  closeProjectBoard();
}

/* --- project settings: physical storage + design rules ---------------------- */

function storagePathRows(storage) {
  if (!storage) return "";
  const rows = [
    ["项目 JSON", storage.project_file],
    ["上传文件", storage.uploads_dir],
    ["EDA 工程", storage.eda_dir],
    ["导出 / Gerber", storage.exports_dir],
  ].filter(([, value]) => value);
  const link = storage.eda_link || {};
  const linkNote = storage.custom
    ? (link.ok ? `EDA 目录已链接到自定义目录` : `EDA 链接不可用：${link.error || "unknown"}（EDA 文件仍在默认目录）`)
    : "使用默认数据目录（现有项目兼容）";
  return `<div class="storage-row-note">${esc(linkNote)}</div>` + rows.map(([label, value]) => `
    <div class="storage-row"><span>${esc(label)}</span><code title="${esc(value)}">${esc(value)}</code></div>`).join("");
}

function openProjectSettings(projectId = null) {
  const project = projectId ? projectById(projectId) || state.project : state.project;
  if (!project) return;
  if (String(state.project?.id) !== String(project.id)) {
    selectProject(project.id).then(() => openProjectSettings(null)).catch(() => {});
    return;
  }
  const storage = project.project_storage || {};
  $("#projectStoragePath").value = storage.custom ? storage.dir || "" : "";
  $("#projectStoragePath").placeholder = storage.default_dir || "留空 = 默认数据目录";
  $("#projectStorageMigrate").checked = true;
  $("#projectStoragePaths").innerHTML = storagePathRows(storage);
  $("#projectStorageError").hidden = true;
  $("#projectStorageError").textContent = "";
  const options = project.pcb_options || {};
  $("#projectAllowSixLayers").checked = !!options.allow_six_layers;
  $("#projectAllowBlindVias").checked = !!options.allow_blind_buried_vias;
  $("#projectAllowStampHoles").checked = !!options.allow_stamp_holes_panelization;
  $("#projectAllowTestPoints").checked = options.allow_test_points !== false;
  $("#projectSettingsError").hidden = true;
  $("#projectSettingsError").textContent = "";
  const save = $("#saveProjectSettingsBtn");
  if (save) {
    save.disabled = !!project.running;
    save.title = project.running ? "项目生成中，结束后才能修改存储目录与设计规则" : "保存存储目录与设计规则";
  }
  $("#projectSettingsModal").hidden = false;
}

function showProjectSettingsError(message) {
  const error = $("#projectStorageError") || $("#projectSettingsError");
  if (!error) return;
  error.hidden = false;
  error.textContent = message;
}

async function saveProjectSettings() {
  if (!state.project) return;
  const projectId = String(state.project.id);
  const button = $("#saveProjectSettingsBtn");
  button.disabled = true;
  const current = state.project.project_storage || {};
  const nextDir = $("#projectStoragePath").value.trim();
  const currentDir = current.custom ? String(current.dir || "") : "";
  const migrate = $("#projectStorageMigrate").checked;
  try {
    if (nextDir !== currentDir) {
      try {
        const res = await api(`/api/projects/${encodeURIComponent(projectId)}/storage`, {
          method: "POST",
          body: JSON.stringify({ dir: nextDir || null, migrate }),
        });
        state.project = res.project || state.project;
        if ((res.warnings || []).length) {
          toast("存储目录已更新", "warning", {
            source: "storage",
            summary: `存储目录已更新：${res.new_dir || nextDir || "默认目录"}`,
            detail: res.warnings.join("\n"),
            ttl: 6000,
          });
        }
      } catch (err) {
        const code = err.data?.code ? `[${err.data.code}] ` : "";
        showProjectSettingsError(`${code}${err.message}`);
        return;
      }
    }
    const options = {
      allow_six_layers: $("#projectAllowSixLayers").checked,
      allow_blind_buried_vias: $("#projectAllowBlindVias").checked,
      allow_stamp_holes_panelization: $("#projectAllowStampHoles").checked,
      allow_test_points: $("#projectAllowTestPoints").checked,
    };
    const res = await api(`/api/projects/${encodeURIComponent(projectId)}/pcb-options`, {
      method: "POST",
      body: JSON.stringify(options),
    });
    state.project = res.project || state.project;
    await refreshProjects();
    renderAll();
    $("#projectSettingsModal").hidden = true;
    toast("项目设置已保存", "ok", {
      source: "project-settings",
      ttl: 3200,
      summary: "项目设置已保存",
      detail: [
        `存储目录：${state.project?.project_storage?.dir || current.dir || "默认"}`,
        `6 层：${options.allow_six_layers ? "允许" : "不允许"} · 盲埋孔：${options.allow_blind_buried_vias ? "允许" : "不允许"} · 测试点：${options.allow_test_points ? "绘制" : "不绘制"}`,
      ].join("\n"),
    });
  } catch (err) {
    showProjectSettingsError(err.message || "保存失败");
    toast(`项目设置保存失败：${err.message}`, "danger", { summary: `项目设置保存失败：${err.message}` });
  } finally {
    button.disabled = false;
    button.title = "保存存储目录与设计规则";
  }
}

/* --- small modal helpers --------------------------------------------------- */

function openPrompt({ title, eyebrow = "PROJECT", label = "名称", value = "", placeholder = "", hint = "", confirmLabel = "确定", onConfirm }) {
  state.prompt = { onConfirm };
  $("#promptEyebrow").textContent = eyebrow;
  $("#promptTitle").textContent = title;
  $("#promptLabel").firstChild.textContent = label;
  const input = $("#promptInput");
  input.value = value;
  input.placeholder = placeholder;
  $("#promptHint").textContent = hint;
  $("#promptHint").hidden = !hint;
  $("#promptError").hidden = true;
  $("#promptError").textContent = "";
  $("#promptConfirm").textContent = confirmLabel;
  $("#promptConfirm").disabled = false;
  $("#promptModal").hidden = false;
  setTimeout(() => { input.focus(); input.select(); }, 0);
}

function closePrompt() {
  state.prompt = null;
  const modal = $("#promptModal");
  if (modal) modal.hidden = true;
}

async function submitPrompt() {
  if (!state.prompt) return;
  const value = $("#promptInput").value.trim();
  const error = $("#promptError");
  if (!value) {
    error.hidden = false;
    error.textContent = "名称不能为空。";
    return;
  }
  const button = $("#promptConfirm");
  button.disabled = true;
  error.hidden = true;
  try {
    const ok = await state.prompt.onConfirm(value);
    if (ok !== false) closePrompt();
  } catch (err) {
    error.hidden = false;
    error.textContent = err?.message || "操作失败";
  } finally {
    button.disabled = false;
  }
}

function openConfirm({ title, eyebrow = "CONFIRM", messageHtml = "", confirmLabel = "确认", onConfirm }) {
  state.confirm = { onConfirm };
  $("#confirmEyebrow").textContent = eyebrow;
  $("#confirmTitle").textContent = title;
  $("#confirmMessage").innerHTML = messageHtml;
  $("#confirmError").hidden = true;
  $("#confirmError").textContent = "";
  $("#confirmOk").textContent = confirmLabel;
  $("#confirmOk").disabled = false;
  $("#confirmModal").hidden = false;
  setTimeout(() => $("#confirmOk")?.focus(), 0);
}

function closeConfirm() {
  state.confirm = null;
  const modal = $("#confirmModal");
  if (modal) modal.hidden = true;
}

async function submitConfirm() {
  if (!state.confirm) return;
  const button = $("#confirmOk");
  const error = $("#confirmError");
  button.disabled = true;
  error.hidden = true;
  try {
    const ok = await state.confirm.onConfirm();
    if (ok !== false) closeConfirm();
  } catch (err) {
    error.hidden = false;
    error.textContent = err?.message || "操作失败";
  } finally {
    button.disabled = false;
  }
}

/* --- project mutations ----------------------------------------------------- */

async function renameProject(id, name) {
  if (!name) throw new Error("名称不能为空。");
  let res;
  try {
    res = await api(`/api/projects/${encodeURIComponent(id)}/rename`, {
      method: "POST",
      body: JSON.stringify({ name }),
    });
  } catch (err) {
    if (err.status === 422) {
      // Some backends use new_name; retry once so the UI contract is forgiving.
      res = await api(`/api/projects/${encodeURIComponent(id)}/rename`, {
        method: "POST",
        body: JSON.stringify({ new_name: name }),
      });
    } else {
      toast(`重命名失败：${err.message}`, "danger", {
        summary: `重命名失败：${err.message}`,
        detail: err.data ? JSON.stringify(err.data, null, 2) : "",
      });
      throw err;
    }
  }
  const updated = res.project || res;
  const finalName = String(updated.name || name);
  const project = projectById(id);
  if (project) project.name = finalName;
  if (String(state.project?.id) === String(id)) state.project.name = finalName;
  renderTop();
  renderProjectBoard();
  toast(`项目已重命名为「${finalName}」`, "ok");
  return true;
}

function promptRenameProject(id) {
  const project = projectById(id);
  if (!project) return;
  closeProjectContextMenu();
  openPrompt({
    title: "重命名项目",
    eyebrow: "RENAME PROJECT / 重命名",
    label: "新的项目名",
    value: project.name,
    placeholder: "例如：桌面环境监测板",
    hint: "调用 POST /api/projects/{id}/rename；失败会保留原名。",
    confirmLabel: "保存名称",
    onConfirm: (name) => renameProject(id, name),
  });
}

async function createFolder(name) {
  if (!name) throw new Error("文件夹名不能为空。");
  let res;
  try {
    res = await api("/api/folders", { method: "POST", body: JSON.stringify({ name }) });
  } catch (err) {
    const message = err.status === 404
      ? "新建文件夹接口尚未就绪（POST /api/folders 返回 404）"
      : `新建文件夹失败：${err.message}`;
    toast(message, "danger", {
      summary: message,
      detail: err.data ? JSON.stringify(err.data, null, 2) : "",
    });
    throw new Error(message);
  }
  const folder = res.folder || res;
  const created = res.created !== false;
  state.foldersLoaded = true;
  state.foldersError = "";
  if (Array.isArray(res.folders)) {
    state.folders = normalizeFolders(res.folders);
  } else if (folder && folder.id && !state.folders.some((item) => String(item.id) === String(folder.id))) {
    state.folders.push({ id: String(folder.id), name: String(folder.name || name), parent_id: folder.parent_id || null });
  } else {
    await loadFolders({ quiet: true });
  }
  renderProjectBoard();
  toast(created ? `文件夹「${folder?.name || name}」已创建` : `文件夹「${folder?.name || name}」已存在`, created ? "ok" : "info");
  return true;
}

function promptCreateFolder() {
  closeProjectContextMenu();
  openPrompt({
    title: "新建文件夹",
    eyebrow: "NEW FOLDER / 新建文件夹",
    label: "文件夹名",
    value: "",
    placeholder: "例如：比赛项目 / 归档",
    hint: "调用 POST /api/folders。文件夹接口未就绪时会明确报错，不会只在本地假装创建。",
    confirmLabel: "创建文件夹",
    onConfirm: (name) => createFolder(name),
  });
}

function renderMoveList() {
  const list = $("#moveList");
  if (!list) return;
  const project = projectById(state.moveProjectId);
  if (!project) {
    list.innerHTML = `<div class="move-empty">项目不存在或已被删除。</div>`;
    return;
  }
  const current = folderIdOf(project);
  const options = [
    { id: "", name: "未分组", icon: "◇", count: state.projects.filter((item) => !folderIdOf(item)).length },
    ...state.folders.map((folder) => ({
      id: String(folder.id),
      name: folder.name,
      icon: "▤",
      count: state.projects.filter((item) => folderIdOf(item) === String(folder.id)).length,
    })),
  ];
  list.innerHTML = options.map((option) => {
    const active = String(current) === String(option.id);
    return `
      <button class="move-option${active ? " current" : ""}" type="button"
        data-move-to="${esc(option.id)}"${active ? " disabled" : ""}>
        <span class="move-icon">${option.icon}</span>
        <span class="move-name">${esc(option.name)}</span>
        <span class="move-count">${active ? "当前位置" : `${option.count} 个项目`}</span>
      </button>`;
  }).join("");
  const error = $("#moveError");
  if (state.foldersError) {
    error.hidden = false;
    error.textContent = state.foldersError;
  } else {
    error.hidden = true;
    error.textContent = "";
  }
}

function openMoveModal(id) {
  const project = projectById(id);
  if (!project) return;
  closeProjectContextMenu();
  state.moveProjectId = id;
  $("#moveTitle").textContent = `移动「${project.name}」`;
  renderMoveList();
  $("#moveModal").hidden = false;
}

function closeMoveModal() {
  state.moveProjectId = null;
  const modal = $("#moveModal");
  if (modal) modal.hidden = true;
}

function closeModal(id) {
  const modal = id ? $(`#${id}`) : null;
  if (modal) modal.hidden = true;
  if (id === "promptModal") state.prompt = null;
  if (id === "confirmModal") state.confirm = null;
  if (id === "moveModal") state.moveProjectId = null;
  if (id === "projectSettingsModal") $("#projectSettingsError").hidden = true;
  renderMcuActions();
}

async function moveProject(id, folderId) {
  const project = projectById(id);
  if (!project) throw new Error("项目不存在。");
  const previous = folderIdOf(project);
  const next = folderId ? String(folderId) : "";
  if (previous === next) {
    closeMoveModal();
    return true;
  }
  project.folder_id = next || null;
  renderProjectBoard();
  try {
    const res = await api(`/api/projects/${encodeURIComponent(id)}/move`, {
      method: "POST",
      body: JSON.stringify({ folder_id: next || null }),
    });
    const updated = res.project || res;
    if (updated && Object.prototype.hasOwnProperty.call(updated, "folder_id")) {
      project.folder_id = updated.folder_id || null;
    } else {
      project.folder_id = next || null;
    }
    renderProjectBoard();
    toast(`已移动「${project.name}」到${folderLabel(next)}`, "ok");
    closeMoveModal();
    return true;
  } catch (err) {
    // Roll back the optimistic row move; nothing is faked on failure.
    project.folder_id = previous || null;
    renderProjectBoard();
    toast(`移动失败：${err.message}`, "danger", {
      summary: `移动「${project.name}」失败：${err.message}`,
      detail: [
        `目标：${folderLabel(next)}`,
        `POST /api/projects/{id}/move`,
        err.data ? JSON.stringify(err.data, null, 2) : "",
      ].filter(Boolean).join("\n"),
    });
    throw err;
  }
}

async function deleteProject(id) {
  const project = projectById(id);
  if (!project) throw new Error("项目不存在。");
  try {
    await api(`/api/projects/${encodeURIComponent(id)}`, { method: "DELETE" });
  } catch (err) {
    toast(`删除失败：${err.message}`, "danger", {
      summary: `删除「${project.name}」失败：${err.message}`,
      detail: err.data ? JSON.stringify(err.data, null, 2) : "",
    });
    throw err;
  }
  const wasCurrent = String(state.project?.id) === String(id);
  state.projects = state.projects.filter((item) => String(item.id) !== String(id));
  if (wasCurrent) {
    cancelStream("项目已删除");
    stopPolling();
    state.project = null;
    state.stageId = null;
    state.artifactId = null;
    state.gateNotice = null;
    state.agentView = null;
    state.mcuSelection = null;
    $("#mcuModal").hidden = true;
    renderAll();
    const next = state.projects.find((item) => item.id) || null;
    if (next) await selectProject(next.id, { clearNotices: true });
    else toast("项目已删除；当前没有项目了", "info");
  } else {
    renderProjectBoard();
  }
  refreshProjects().then(() => renderProjectBoard()).catch(() => {});
  toast(`已删除项目「${project.name}」`, "ok");
  return true;
}

function promptDeleteProject(id) {
  const project = projectById(id);
  if (!project) return;
  closeProjectContextMenu();
  openConfirm({
    title: "删除项目",
    eyebrow: "DELETE PROJECT / 删除项目",
    messageHtml: `确定删除项目 <b>${esc(project.name)}</b> 吗？<br><span class="danger">项目会从列表和存储中移除，此操作不可撤销。</span>`,
    confirmLabel: "确认删除",
    onConfirm: () => deleteProject(id),
  });
}

function handleProjectMenuAction(action) {
  const id = state.contextProjectId;
  if (!id) return;
  if (action === "settings") {
    closeProjectContextMenu();
    openProjectSettings(id);
    return;
  }
  if (action === "rename") promptRenameProject(id);
  else if (action === "move") openMoveModal(id);
  else if (action === "delete") promptDeleteProject(id);
}

async function createProject() {
  const name = $("#newName").value.trim() || "未命名开发板";
  const mode = $("#newMode").value;
  const description = $("#newDescription").value.trim();
  const storageDir = $("#newStorageDir").value.trim();
  if (!description) { toast("先写一句需求，或点一个示例", "warning"); return; }
  try {
    const project = await api("/api/projects", {
      method: "POST",
      body: JSON.stringify({ name, mode, description, storage_dir: storageDir || null }),
    });
    $("#projectModal").hidden = true;
    await refreshProjects();
    if (!projectById(project.id)) {
      state.projects.unshift({ id: project.id, name: project.name, mode: project.mode, status: project.status, current_stage: project.current_stage });
    }
    closeBlockingPanels();
    await selectProject(project.id);
    const link = project.storage_link || {};
    if (project.storage_eda_error || (link && link.ok === false)) {
      toast("项目已创建，但 EDA 目录链接失败", "warning", {
        summary: "项目已创建，但 EDA 工作区链接失败",
        detail: [
          `项目存储目录：${project.project_storage?.dir || "—"}`,
          `EDA 链接错误：${project.storage_eda_error || link.error || "unknown"}`,
          "EDA 工程文件会继续写在默认目录；可在项目设置中查看实际路径。",
        ].join("\n"),
        ttl: 8000,
      });
    } else {
      toast("项目已创建，开始生成到原理图", "ok");
    }
    await runProject();
  } catch (err) {
    toast(`创建失败：${err.message}`, "danger");
  }
}

async function runProject({ until = "schematic", force = false } = {}) {
  if (!state.project) return;
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/run`, {
      method: "POST",
      body: JSON.stringify({ rerun: true, until, force }),
    });
    state.project = res.project || state.project;
    state.gateNotice = null;
    renderAll();
    startPolling();
    toast(force ? "已强制重新生成，缺失产物会在本轮补齐" : "开始生成，阶段会依次点亮", "info");
  } catch (err) {
    if (err.status === 409 && handleBlocked(err, { until })) return;
    toast(`启动失败：${err.message}`, "danger");
  }
}

function outlineSvgPoint(event) {
  const svg = $("#outlineCanvas");
  if (!svg) return null;
  const r = svg.getBoundingClientRect();
  return {
    x: ((event.clientX - r.left) / r.width) * 600,
    y: ((event.clientY - r.top) / r.height) * 600,
  };
}

function outlineArcPoints(a, b, c) {
  // Three-point circular arc, sampled as a polyline for the board outline.
  const ax = a.x, ay = a.y, bx = b.x, by = b.y, cx = c.x, cy = c.y;
  const d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by));
  if (Math.abs(d) < 1e-6) return [a, c];
  const ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d;
  const uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d;
  const r = Math.hypot(ax - ux, ay - uy);
  let a0 = Math.atan2(ay - uy, ax - ux);
  let a1 = Math.atan2(cy - uy, cx - ux);
  let am = Math.atan2(by - uy, bx - ux);
  while (a1 <= a0) a1 += Math.PI * 2;
  if (am < a0 || am > a1) { a0 = a1; a1 = Math.atan2(ay - uy, ax - ux); while (a1 <= a0) a1 += Math.PI * 2; }
  const out = [];
  for (let i = 0; i <= 18; i++) {
    const t = a0 + (a1 - a0) * i / 18;
    out.push({ x: ux + r * Math.cos(t), y: uy + r * Math.sin(t) });
  }
  return out;
}

function renderOutlineDraft() {
  const el = $("#outlineDraft");
  if (!el) return;
  el.setAttribute("points", state.outlinePoints.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" "));
}

function onOutlineCanvasClick(event) {
  const p = outlineSvgPoint(event);
  if (!p) return;
  if (state.outlineTool === "arc") {
    state.outlinePending.push(p);
    if (state.outlinePending.length === 3) {
      const [a, b, c] = state.outlinePending;
      state.outlinePoints.push(...outlineArcPoints(a, b, c));
      state.outlinePending = [];
    }
  } else {
    state.outlinePoints.push(p);
  }
  renderOutlineDraft();
}

async function applyOutlineCanvas() {
  if (state.outlinePoints.length < 3) {
    $("#outlineError").hidden = false;
    $("#outlineError").textContent = "至少点击 3 个点，形成闭合板框。";
    return;
  }
  const pts = state.outlinePoints.map((p) => [p.x / 6, (600 - p.y) / 6]); // 600px = 100mm
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/board-outline/custom`, {
      method: "POST",
      body: JSON.stringify({ geometry: { points: pts } }),
    });
    state.project = res.project || state.project;
    renderOutlinePreview(res.board_outline || {});
    $("#outlineError").hidden = true;
    renderAll();
  } catch (err) {
    $("#outlineError").hidden = false;
    $("#outlineError").textContent = err.message;
  }
}

function chooseOutlineTool(tool) {
  state.outlineTool = tool;
  state.outlinePending = [];
  $$("[data-outline-tool]").forEach((el) => el.classList.toggle("active", el.dataset.outlineTool === tool));
}

async function openFeasibilityModal() {
  if (!state.project) return;
  $("#feasibilityModal").hidden = false;
  $("#feasibilityError").hidden = true;
  $("#feasibilityBody").innerHTML = `<div class="empty"><p>正在按器件密度/封装 pitch/网络计算…</p></div>`;
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/pcb/feasibility`);
    state.project = res.project || state.project;
    renderFeasibility(res.feasibility || {});
    renderAll();
  } catch (err) {
    $("#feasibilityError").hidden = false;
    $("#feasibilityError").textContent = err.message;
  }
}

function renderFeasibility(report) {
  const r = report.recommended || {};
  const reasons = (report.reasons || []).map((x) => `<li>${esc(x)}</li>`).join("");
  const warnings = (report.warnings || []).map((x) => `<li>${esc(x)}</li>`).join("");
  $("#feasibilityBody").innerHTML = `
    <div class="feasibility-grid">
      <div class="feasibility-cell"><b>${r.width || "—"} × ${r.height || "—"} mm</b><span>建议板框</span></div>
      <div class="feasibility-cell"><b>${r.layers || 2} 层</b><span>建议层数 · 密度 ${report.density_per_cm2 ?? "—"}/cm²</span></div>
      <div class="feasibility-cell"><b>${report.component_count ?? "—"}</b><span>器件 / ${report.net_count ?? "—"} 网络</span></div>
      <div class="feasibility-cell"><b>${report.min_pitch_mm != null ? report.min_pitch_mm + " mm" : "—"}</b><span>最细 pitch</span></div>
    </div>
    <div class="mcu-modal-note">${esc(report.cost_note || "")}</div>
    <ul class="feasibility-list">${reasons || "<li>按当前密度优先 2 层。</li>"}${warnings}</ul>
    <div class="mcu-modal-note">叠层：${(r.stackup || []).map(esc).join(" / ")}</div>`;
  $("#feasibilityApply").dataset.width = r.width || "";
  $("#feasibilityApply").dataset.height = r.height || "";
  $("#feasibilityApply").dataset.layers = r.layers || 2;
}

async function applyFeasibility() {
  if (!state.project) return;
  const btn = $("#feasibilityApply");
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/pcb/feasibility/apply`, {
      method: "POST",
      body: JSON.stringify({ width: Number(btn.dataset.width), height: Number(btn.dataset.height), layers: Number(btn.dataset.layers) }),
    });
    state.project = res.project || state.project;
    state.artifactId = "board_outline_preview";
    $("#feasibilityModal").hidden = true;
    renderAll();
    toast("已采用规划建议；请先在设计板框中确认，再生成 PCB", "ok");
  } catch (err) {
    $("#feasibilityError").hidden = false;
    $("#feasibilityError").textContent = err.message;
  }
}

function openOutlineModal() {
  const outline = state.project?.board_outline || {};
  const text = outline.text || "正方形 50×50mm，圆角半径 5mm；距边角 5mm 打 4 个 M3 金属化螺丝孔；USB-C 在右边，泵和传感器接口在下边。";
  $("#outlineText").value = text;
  state.outlinePoints = [];
  state.outlinePending = [];
  chooseOutlineTool("line");
  renderOutlineDraft();
  $("#outlineError").hidden = true;
  $("#outlineError").textContent = "";
  renderOutlinePreview(outline);
  $("#outlineModal").hidden = false;
}

function renderOutlinePreview(outline) {
  const el = $("#outlinePreview");
  if (!el) return;
  if (outline?.preview_svg) {
    el.innerHTML = outline.preview_svg;
  } else {
    el.innerHTML = `<div class="empty"><p>解析后在这里预览板框</p></div>`;
  }
  const confirmed = !!outline?.confirmed;
  $("#outlineConfirmBtn").disabled = !outline?.ok || confirmed;
  $("#outlineConfirmBtn").textContent = confirmed ? "板框已确认" : "确认板框";
}

async function uploadOutline() {
  const file = $("#outlineFile")?.files?.[0];
  if (!file || !state.project) {
    $("#outlineError").hidden = false;
    $("#outlineError").textContent = "请选择 DXF 或板框 JSON 文件。";
    return;
  }
  $("#outlineUploadBtn").disabled = true;
  try {
    const form = new FormData();
    form.append("file", file);
    const res = await fetch(`/api/projects/${encodeURIComponent(state.project.id)}/board-outline/upload`, { method: "POST", body: form });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.detail || data.message || `HTTP ${res.status}`);
    state.project = data.project || state.project;
    renderOutlinePreview(data.board_outline || {});
    $("#outlineError").hidden = true;
    renderAll();
  } catch (err) {
    $("#outlineError").hidden = false;
    $("#outlineError").textContent = err.message || String(err);
  } finally {
    $("#outlineUploadBtn").disabled = false;
  }
}

async function parseOutline() {
  if (!state.project) return;
  const text = $("#outlineText").value.trim();
  if (!text) {
    $("#outlineError").hidden = false;
    $("#outlineError").textContent = "请先描述板框。";
    return;
  }
  $("#outlineParseBtn").disabled = true;
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/board-outline/parse`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    state.project = res.project || state.project;
    const outline = res.board_outline || {};
    renderOutlinePreview(outline);
    if (!outline.ok) {
      $("#outlineError").hidden = false;
      $("#outlineError").textContent = `解析不完整：${(outline.warnings || []).join("、") || "请补充尺寸"}`;
    } else {
      $("#outlineError").hidden = true;
      $("#outlineError").textContent = "";
    }
    renderAll();
  } catch (err) {
    $("#outlineError").hidden = false;
    $("#outlineError").textContent = err.message;
  } finally {
    $("#outlineParseBtn").disabled = false;
  }
}

async function confirmOutline() {
  if (!state.project) return;
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/board-outline/confirm`, {
      method: "POST",
      body: JSON.stringify({ board_outline: state.project.board_outline }),
    });
    state.project = res.project || state.project;
    $("#outlineModal").hidden = true;
    renderAll();
    toast("板框已确认；现在可以生成 PCB", "ok");
  } catch (err) {
    $("#outlineError").hidden = false;
    $("#outlineError").textContent = err.message;
  }
}

async function buildPcb() {
  if (!state.project || state.project.running) return;
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/pcb/build`, { method: "POST" });
    if (res.started) {
      state.stageId = "pcb";
      state.artifactId = null;
      startPolling();
      toast("已开始生成 PCB：布局 → 布线 → 铺铜/过孔 → DRC → 导出", "info");
      renderAll();
    }
  } catch (err) {
    toast(`PCB 生成失败：${err.message}`, "danger", { detail: err.data ? JSON.stringify(err.data, null, 2) : "" });
  }
}

async function resetProject() {
  if (!state.project) return;
  try {
    state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}/reset`, { method: "POST" });
    state.stageId = "intake";
    state.artifactId = null;
    state.gateNotice = null;
    state.agentView = null;
    stopPolling();
    renderAll();
    toast("已重置到需求阶段", "ok");
  } catch (err) {
    toast(`重置失败：${err.message}`, "danger");
  }
}

async function approveStage() {
  const stage = currentStage();
  if (!stage || !state.project) return;
  const gate = state.project.gates?.[stage.id];
  if (gate && !gate.ok && (gate.missing || []).length) {
    setGateNotice(gate, { action: { label: "补齐重新生成", run: () => runProject({ until: stage.id, force: true }) } });
    return;
  }
  try {
    state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}/approve`, {
      method: "POST",
      body: JSON.stringify({ stage: stage.id }),
    });
    state.gateNotice = null;
    renderAll();
    toast(`${stage.title}已通过`, "ok");
  } catch (err) {
    if (err.status === 409 && handleBlocked(err, { until: stage.id })) return;
    toast(`通过失败：${err.message}`, "danger");
  }
}

async function advanceStage() {
  const stage = currentStage();
  if (!stage || !state.project) return;
  const next = state.project.stages[stageIndex(stage.id) + 1] || null;
  const gate = state.project.gates?.[stage.id];
  if (gate && !gate.ok && (gate.missing || []).length) {
    setGateNotice(gate, {
      blockingTitle: next?.title || "",
      action: { label: "补齐重新生成", run: () => runProject({ until: stage.id, force: true }) },
    });
    return;
  }
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/advance`, {
      method: "POST",
      body: JSON.stringify({ stage: stage.id }),
    });
    state.project = res.project || state.project;
    if (res.advanced_to) state.stageId = res.advanced_to;
    state.artifactId = null;
    state.gateNotice = null;
    renderAll();
    toast(res.advanced_to ? `已通过「${stage.title}」，进入「${res.advanced_to_title || res.advanced_to}」` : `「${stage.title}」已通过`, "ok");
  } catch (err) {
    if (err.status === 409 && handleBlocked(err, { until: stage.id })) return;
    toast(`进入下一步失败：${err.message}`, "danger");
  }
}

async function deleteArtifact(artifactId) {
  const stage = currentStage();
  if (!stage || !state.project) return;
  const artifact = currentArtifacts().find((item) => item.id === artifactId);
  if (!artifact) return;
  try {
    const res = await api(
      `/api/projects/${encodeURIComponent(state.project.id)}/artifacts/${encodeURIComponent(stage.id)}/${encodeURIComponent(artifactId)}`,
      { method: "DELETE" },
    );
    state.project = res.project || state.project;
    if (state.artifactId === artifactId) state.artifactId = null;
    renderAll();
    const gate = res.gate || state.project.gates?.[stage.id];
    if (gate && !gate.ok && (gate.missing || []).length) {
      setGateNotice(gate, { action: { label: "补齐重新生成", run: () => runProject({ until: stage.id, force: true }) } });
      toast(`已删除 ${artifact.name}；本阶段缺少必需产物，下一步已被阻止`, "danger");
    } else {
      const files = (res.files_removed || []).length;
      toast(`已删除 ${artifact.name}${files ? `（同时删除 ${files} 个落盘文件）` : ""}`, "ok");
    }
  } catch (err) {
    handleApiError(err);
  }
}

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(async () => {
    if (!state.project) return;
    try {
      const p = await api(`/api/projects/${encodeURIComponent(state.project.id)}`);
      const wasRunning = state.project.running;
      state.project = p;
      if (p.running && p.current_stage && p.current_stage !== state.stageId) {
        state.stageId = p.current_stage;
        state.artifactId = null;
      }
      if (!p.running && wasRunning && p.current_stage) {
        state.stageId = p.current_stage;
        state.artifactId = null;
      }
      renderAll();
      if (!p.running) {
        stopPolling();
        await refreshProjects();
        await refreshEdaStatus(true);
        renderTop();
        if (wasRunning) {
          const mcuResult = p.mcu_choice_result;
          if (state.pendingEdaRegen) {
            if (mcuResult && mcuResult.ok === false) {
              toast("主控确认后 EDA 重建失败", "danger", {
                summary: `主控确认后 EDA 重建失败：${String(mcuResult.error || "未知错误").slice(0, 110)}`,
                detail: [
                  `主控：${mcuResult.choice?.mpn || mcuResult.choice?.lcsc || "—"}`,
                  `错误：${mcuResult.error || "未知错误"}`,
                  "可以查看 eda_error.json，或换一个候选/上传符号后重试。",
                ].join("\n"),
              });
            } else if (p.pending_mcu) {
              toast("主控已提交，但 EDA 仍未精确命中；pending 保留", "warning", {
                summary: `主控已提交但未落位：${p.pending_mcu.requested?.mpn || "pending 保留"}`,
                detail: JSON.stringify(p.pending_mcu, null, 2),
              });
            } else {
              toast("主控确认后的 EDA 重建完成", "ok", {
                summary: "主控确认后的 EDA 重建完成",
                detail: mcuResult?.choice
                  ? `主控：${mcuResult.choice.mpn || mcuResult.choice.lcsc} · 已重新生成 EDA 原理图。`
                  : "已重新生成 EDA 原理图。",
              });
            }
            state.pendingEdaRegen = false;
          } else {
            toast("方案生成完成", "ok");
          }
        }
      }
    } catch {
      stopPolling();
    }
  }, 750);
}

function stopPolling() {
  if (state.pollTimer) clearInterval(state.pollTimer);
  state.pollTimer = null;
}

/* --- streaming chat (POST /api/projects/{id}/message/stream, SSE) ----------
   The optimistic user bubble and an empty assistant bubble are inserted before
   the request resolves. Tokens are appended as events arrive. If the endpoint
   is missing or answers with something that is not SSE, the placeholders are
   removed and an explicit error is shown: no fake one-shot "stream" is ever
   rendered. */

const STREAM_PHASES = {
  planning: "规划中…",
  plan: "规划中…",
  reason: "思考中…",
  reasoning: "思考中…",
  thinking: "思考中…",
  library: "查库中…",
  lookup: "查库中…",
  search: "查库中…",
  sourcing: "查库中…",
  drawing: "画图中…",
  draw: "画图中…",
  schematic: "画图中…",
  erc: "ERC 检查中…",
  drc: "DRC 检查中…",
  pcb: "PCB 布局中…",
  layout: "PCB 布局中…",
  routing: "布线中…",
  fab: "制造包生成中…",
  done: "完成",
  error: "出错",
};

/* Backend status events carry a stage id (intake/mcu/io/power/sourcing/
   schematic/pcb/fab/bringup, plus plan/erc during agent work). Show the
   human phase, not the raw "running" status string. */
const STREAM_STAGE_TEXT = {
  intake: "需求",
  mcu: "主控",
  io: "IO 规划",
  power: "电源",
  sourcing: "查库",
  schematic: "画图",
  pcb: "PCB 布局",
  fab: "制造包",
  bringup: "上电测试",
  plan: "规划",
  planning: "规划",
  erc: "ERC 检查",
  drc: "DRC 检查",
  library: "查库",
};

function streamStatusLabel(data) {
  if (typeof data === "string") {
    const raw = data.trim();
    const key = raw.toLowerCase();
    return {
      text: STREAM_PHASES[key] || STREAM_STAGE_TEXT[key] || (raw ? `${raw}${/[。…]$/.test(raw) ? "" : "…"}` : "处理中…"),
      phase: key ? key.toUpperCase() : "",
      detail: "",
    };
  }
  if (!data || typeof data !== "object") return { text: "处理中…", phase: "", detail: "" };
  const stageKey = String(data.stage || data.phase || "").toLowerCase();
  const statusKey = String(data.status || "").toLowerCase();
  const stageText = STREAM_STAGE_TEXT[stageKey];
  const detail = String(data.detail || data.message || "");
  let raw = "";
  if (statusKey === "error") raw = "出错";
  else raw = String(data.label || "").trim()
    || stageText
    || String(data.stage_title || "").trim()
    || detail
    || String(data.status || "").trim();
  const key = raw.toLowerCase();
  let text = STREAM_PHASES[key] || STREAM_STAGE_TEXT[key];
  if (!text && raw) text = `${raw}${/[。…]$/.test(raw) ? "" : "…"}`;
  if (!text) text = "处理中…";
  const phase = String(data.phase || data.stage || data.code || "").toUpperCase();
  return { text, phase, detail };
}

function streamPayloadText(data) {
  if (typeof data === "string") return data;
  if (!data || typeof data !== "object") return "";
  const value = data.text ?? data.delta ?? data.token ?? data.content ?? data.chunk ?? "";
  return value == null ? "" : String(value);
}

/* Main-conversation streaming only. Subagent/tool messages stay in the
   collapsible subagent strip, exactly like the post-run project view; their
   work is represented live by the status phase instead of being mixed into the
   main assistant bubble. */
function streamAgentIsMain(agent) {
  if (!agent || typeof agent !== "object") return true;
  const role = String(agent.role || "").toLowerCase();
  const id = String(agent.id || "").toLowerCase();
  if (role) return role === "main";
  return !id || id === "main";
}

function streamErrorMessage(data) {
  if (typeof data === "string") return data;
  if (!data || typeof data !== "object") return "流式回复失败";
  return String(data.message || data.error || data.detail || data.text || JSON.stringify(data));
}

function parseSseData(raw) {
  const text = String(raw ?? "").trim();
  if (!text) return "";
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

async function readSse(response, onEvent) {
  if (!response.body) throw new Error("流式响应没有可读 body");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  const dispatch = (block) => {
    let event = "message";
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (!line || line.startsWith(":")) continue;
      if (line.startsWith("event:")) event = line.slice(6).trim() || "message";
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
    }
    if (!dataLines.length) return;
    onEvent(event, parseSseData(dataLines.join("\n")));
  };
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let match = buffer.match(/\r?\n\r?\n/);
    while (match) {
      dispatch(buffer.slice(0, match.index));
      buffer = buffer.slice(match.index + match[0].length);
      match = buffer.match(/\r?\n\r?\n/);
    }
  }
  buffer += decoder.decode();
  if (buffer.trim()) dispatch(buffer);
}

function setComposerBusy(busy, label = "发送") {
  state.busy = busy;
  const composer = $("#composer");
  if (composer) composer.classList.toggle("busy", busy);
  const button = $("#sendBtn");
  if (button) {
    button.disabled = busy;
    button.textContent = busy ? label : "发送";
  }
  const input = $("#messageInput");
  if (input) input.disabled = busy;
}

function cancelStream(reason = "", { silent = false } = {}) {
  const stream = state.stream;
  if (!stream) return;
  stream.aborted = true;
  try {
    stream.controller?.abort();
  } catch {
    /* already aborted */
  }
  state.stream = null;
  setComposerBusy(false);
  if (reason && !silent && state.project) toast(reason, "info", { ttl: 2200 });
}

function handleStreamEvent(event, data) {
  const stream = state.stream;
  if (!stream) return;
  stream.received += 1;
  const name = String(event || "message").toLowerCase();

  if (name === "status" || name === "phase" || name === "progress" || name === "stage") {
    const view = streamStatusLabel(data);
    stream.statusText = view.text;
    stream.statusPhase = view.phase;
    stream.statusDetail = view.detail || "";
    recordToolTrace(data, view);
    updateStreamDom();
    return;
  }
  if (name === "token" || name === "delta" || name === "chunk") {
    if (data && typeof data === "object" && data.agent && !streamAgentIsMain(data.agent)) {
      // Keep subagent tokens out of the main conversation; the status line
      // already reports the stage, and the full text arrives in the collapsed
      // subagent strip after the run refreshes the project.
      return;
    }
    const delta = streamPayloadText(data);
    if (delta) {
      stream.assistantText += delta;
      updateStreamDom();
    }
    return;
  }
  if (name === "message") {
    // Backend contract: data = {type, message:{role, content, provider, ...}, stage}.
    const message = data && typeof data === "object" && data.message && typeof data.message === "object"
      ? data.message
      : (data && typeof data === "object" ? data : { content: streamPayloadText(data) });
    const role = String(message.role || message.agent?.role || "assistant").toLowerCase();
    if (role === "user") return;
    if (message.agent && !streamAgentIsMain(message.agent)) return;
    const full = message.content ?? message.text ?? message.reply ?? "";
    if (full != null && String(full) !== "") {
      // A message event is an authoritative snapshot, so a final full message
      // replaces the token-built text instead of duplicating it.
      stream.assistantText = String(full);
      updateStreamDom();
    }
    if (message.error) {
      stream.error = `模型返回错误：${message.error}`;
      stream.active = false;
      updateStreamDom();
    }
    if (data && typeof data === "object" && data.stage) {
      const view = streamStatusLabel({ stage: data.stage, status: "running" });
      stream.statusText = view.text;
      stream.statusPhase = view.phase;
      stream.statusDetail = view.detail || "";
      updateStreamDom();
    }
    return;
  }
  if (name === "artifact") {
    const label = data?.artifact?.name || data?.name || data?.title || data?.artifact_id || "新产物";
    stream.statusText = "产物已更新…";
    stream.statusPhase = "ARTIFACT";
    updateStreamDom();
    toast(`流式产物：${label}`, "info", {
      key: `stream-artifact:${stream.projectId}`,
      summary: `收到新产物：${label}`,
      ttl: 3200,
    });
    return;
  }
  if (name === "done") {
    stream.done = true;
    stream.active = false;
    stream.statusText = "完成";
    stream.statusPhase = "DONE";
    // done.project is only a summary in the real backend; finishStream always
    // re-fetches the full project before rendering.
    if (data && typeof data === "object" && data.project) stream.finalSummary = data.project;
    updateStreamDom();
    return;
  }
  if (name === "error") {
    const message = streamErrorMessage(data);
    stream.error = `流式回复失败：${message}`;
    stream.active = false;
    updateStreamDom();
    toast(stream.error, "danger", {
      summary: stream.error,
      detail: [
        "SSE event: error",
        typeof data === "object" ? JSON.stringify(data, null, 2) : String(data || ""),
      ].join("\n"),
    });
    return;
  }
  // Unknown event names with a text payload are ignored on purpose: silently
  // appending arbitrary data would fake stream semantics the backend did not
  // declare.
}

async function finishStream() {
  const stream = state.stream;
  if (!stream) return;
  const projectId = stream.projectId;
  // The real backend's done event carries only a summary, so always re-read the
  // full project (messages, stages, artifacts, gates) before rendering.
  let project = null;
  try {
    project = await api(`/api/projects/${encodeURIComponent(projectId)}`);
  } catch (err) {
    stream.active = false;
    stream.error = `回复已完成，但刷新项目失败：${err.message}`;
    updateStreamDom();
    toast(stream.error, "danger", {
      summary: stream.error,
      detail: "done 事件已收到，但 GET /api/projects/{id} 失败；不会用 done 的摘要覆盖完整项目。",
    });
    setComposerBusy(false);
    return;
  }
  state.stream = null;
  setComposerBusy(false);
  if (state.project && String(state.project.id) === String(projectId)) {
    state.project = project;
    renderAll();
    if (project.running) startPolling();
    else stopPolling();
  }
  refreshProjects().then(() => renderProjectBoard()).catch(() => {});
  toast("流式回复完成，项目已刷新", "ok", { ttl: 2600 });
}

function showStreamUnavailable(err, content, { partial = false } = {}) {
  const endpoint = state.project
    ? `/api/projects/${encodeURIComponent(state.project.id)}/message/stream`
    : "/api/projects/{id}/message/stream";
  const detail = [
    `接口：POST ${endpoint}`,
    err.status ? `HTTP 状态：${err.status}` : "",
    err.body ? `响应片段：${String(err.body).slice(0, 500)}` : "",
    partial ? "已保留收到的不完整内容。" : "已移除空的用户/助手气泡，输入内容已放回输入框。",
    "不会一次性 dump 假流式输出；可改用普通 POST /message 接口重试。",
  ].filter(Boolean).join("\n");
  toast(`流式接口不可用：${err.message}`, "danger", {
    summary: `流式接口不可用：${err.message}`,
    detail,
    action: partial ? null : {
      label: "改用普通发送",
      run: () => sendMessageNonStream(content),
    },
  });
}

async function sendMessageNonStream(content) {
  if (!state.project) return;
  if (state.busy) { toast("正在发送，请稍候", "warning"); return; }
  const projectId = state.project.id;
  setComposerBusy(true, "发送中…");
  $("#messageInput").value = "";
  try {
    const project = await api(`/api/projects/${encodeURIComponent(projectId)}/message`, {
      method: "POST",
      body: JSON.stringify({ text: content }),
    });
    if (String(state.project?.id) !== String(projectId)) return;
    state.stream = null;
    state.project = project;
    renderAll();
    if (project.running) startPolling();
    toast("已通过普通接口发送（非流式）", "info", { ttl: 2600 });
  } catch (err) {
    $("#messageInput").value = content;
    toast(`发送失败：${err.message}`, "danger", {
      summary: `发送失败：${err.message}`,
      detail: err.data ? JSON.stringify(err.data, null, 2) : "",
    });
  } finally {
    setComposerBusy(false);
  }
}

async function sendMessage(text) {
  if (!state.project) return;
  const content = String(text || "").trim();
  if (!content) return;
  if (state.busy || state.stream?.active) {
    toast("上一条回复还在流式输出中，请稍候", "warning");
    return;
  }
  const projectId = String(state.project.id);
  // A running project's poll loop would re-render the chat log and fight the
  // token appends; stop it while this stream owns the bubble.
  stopPolling();
  const controller = new AbortController();
  state.stream = {
    projectId,
    userText: content,
    assistantText: "",
    statusText: "规划中…",
    statusPhase: "PLAN",
    active: true,
    error: "",
    received: 0,
    done: false,
    aborted: false,
    controller,
  };
  $("#messageInput").value = "";
  setComposerBusy(true, "发送中…");
  renderChat();
  try {
    const response = await fetch(`/api/projects/${encodeURIComponent(projectId)}/message/stream`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
      },
      body: JSON.stringify({ text: content }),
      signal: controller.signal,
    });
    if (!response.ok) {
      const body = await response.text().catch(() => "");
      const error = new Error(`HTTP ${response.status}${body ? ` · ${body.replace(/\s+/g, " ").slice(0, 160)}` : ""}`);
      error.status = response.status;
      error.body = body;
      throw error;
    }
    const contentType = String(response.headers.get("content-type") || "").toLowerCase();
    if (!contentType.includes("text/event-stream")) {
      const body = await response.text().catch(() => "");
      const error = new Error(`流式接口返回非 SSE（Content-Type: ${contentType || "缺失"}）`);
      error.body = body;
      throw error;
    }
    await readSse(response, handleStreamEvent);
    if (!state.stream || state.stream.aborted) return;
    if (state.stream.error) {
      // error event already rendered red; keep the partial bubble.
      setComposerBusy(false);
      return;
    }
    if (!state.stream.done) {
      const stream = state.stream;
      stream.active = false;
      stream.error = "流式连接在收到 done 事件前结束；这可能是后端中断，已保留已收到的内容。";
      updateStreamDom();
      toast("流式回复中断：未收到 done 事件", "danger", {
        summary: "流式回复中断：未收到 done 事件",
        detail: [
          `接口：POST /api/projects/${encodeURIComponent(projectId)}/message/stream`,
          `已收到 ${stream.received} 个 SSE 事件`,
          `已收到 ${stream.assistantText.length} 个字符`,
          "不会把不完整内容伪装成完整回复；项目未刷新。",
        ].join("\n"),
      });
      setComposerBusy(false);
      return;
    }
    await finishStream();
  } catch (err) {
    if (state.stream?.aborted || err?.name === "AbortError") return;
    const stream = state.stream;
    if (!stream) return;
    const partial = !!stream.assistantText || stream.received > 0;
    if (!partial) {
      state.stream = null;
      $("#messageInput").value = content;
      renderChat();
      setComposerBusy(false);
      showStreamUnavailable(err, content, { partial: false });
    } else {
      stream.active = false;
      stream.error = `流式回复中断：${err.message}`;
      updateStreamDom();
      setComposerBusy(false);
      showStreamUnavailable(err, content, { partial: true });
    }
  } finally {
    if (!state.stream || !state.stream.active) setComposerBusy(false);
  }
}

function storageLabel(settings) {
  if (settings.storage === "windows-dpapi") return "Windows DPAPI（绑定当前 Windows 用户）";
  if (settings.storage === "file-0600") return "本地文件 0600（非 Windows 开发回退）";
  return settings.storage || "本地";
}

function updateSettingsCurrent() {
  const provider = $("#providerSelect").value || "demo";
  const model = $("#modelName").value.trim() || "（未填写）";
  const hasKey = !!state.settings?.has_key || !!$("#apiKey").value.trim();
  $("#settingsCurrent").innerHTML = `<b>${esc(provider)}</b> / <b>${esc(model)}</b>${hasKey ? "" : " · 未配置 Key"}`;
}

function fillDesignSwitches(design = {}) {
  const values = {
    designSixLayers: !!design.allow_six_layers,
    designBlindVias: !!design.allow_blind_buried_vias,
    designStampHoles: !!design.allow_stamp_holes_panelization,
    designTestPoints: design.allow_test_points !== false,
  };
  Object.entries(values).forEach(([id, value]) => {
    const input = $("#" + id);
    if (input) input.checked = value;
  });
}

function openSettings() {
  const s = state.settings || {};
  $("#providerSelect").value = s.provider || "demo";
  $("#baseUrl").value = s.base_url || "https://api.deepseek.com";
  $("#modelName").value = s.model || "deepseek-chat";
  $("#apiKey").value = "";
  $("#apiKey").placeholder = s.has_key ? "已配置；留空表示不修改" : "输入你的模型 API Key";
  $("#modelOptions").innerHTML = "";
  $("#modelListStatus").className = "hint model-list-status";
  $("#modelListStatus").textContent = "可手填 Model，或点“读取列表”。";
  fillDesignSwitches(s.design || {});
  updateSettingsCurrent();
  const persistence = s.persisted ? "已持久化" : "尚未持久化";
  const error = s.credential_error ? `；解密失败：${s.credential_error}` : "";
  $("#storageHint").textContent = `Key：${storageLabel(s)} · ${persistence}${error}。不写入项目或日志。`;
  $("#settingsModal").hidden = false;
}

async function loadModels() {
  const button = $("#loadModelsBtn");
  const status = $("#modelListStatus");
  const provider = $("#providerSelect").value || "demo";
  const baseUrl = $("#baseUrl").value.trim();
  button.disabled = true;
  button.textContent = "读取中…";
  status.className = "hint model-list-status";
  status.textContent = "正在读取 provider 模型列表…";
  try {
    const query = new URLSearchParams({ refresh: "1", provider, base_url: baseUrl });
    const res = await api(`/api/models?${query.toString()}`);
    const models = Array.isArray(res.models) ? res.models : [];
    $("#modelOptions").innerHTML = models.map((item) => `<option value="${esc(item.id)}">${esc(item.label || item.id)}</option>`).join("");
    if (models.length && res.ok) {
      status.className = "hint model-list-status ok";
      status.textContent = `已读取 ${models.length} 个模型（${res.source || "provider"}）。可选择，也可继续手填。`;
    } else if (models.length) {
      status.className = "hint model-list-status error";
      status.textContent = `/models 读取失败（${res.error || "unknown"}）；已显示内置候选，仍可手填 Model。`;
    } else {
      status.className = "hint model-list-status error";
      status.textContent = `未读取到模型列表（${res.error || "unknown"}）；仍可手填 Model。`;
    }
  } catch (err) {
    status.className = "hint model-list-status error";
    status.textContent = `模型列表读取失败：${err.message}；仍可手填 Model。`;
  } finally {
    button.disabled = false;
    button.textContent = "读取模型列表";
  }
}

async function probeEda() {
  toast("正在检查嘉立创 EDA…", "info");
  try {
    const eda = await api("/api/eda/probe");
    state.health = { ...(state.health || {}), eda };
    clearDismissals(["eda:"]);
    await refreshEdaStatus(true);
    const status = state.edaStatus || {};
    const stateText = eda.connected ? "bridge 在线" : "已安装，bridge 未启动";
    toast(`EDA ${String(eda.version || "").split(".e")[0]} · ${stateText} · ${status.label || "模式未知"}`, "ok");
  } catch (err) {
    toast(`EDA 检查失败：${err.message}`, "danger");
  }
}

async function saveSettings(clear = false) {
  const body = {
    provider: $("#providerSelect").value,
    base_url: $("#baseUrl").value.trim(),
    model: $("#modelName").value.trim(),
    api_key: $("#apiKey").value.trim(),
    clear_key: clear,
  };
  const design = {
    allow_six_layers: $("#designSixLayers").checked,
    allow_blind_buried_vias: $("#designBlindVias").checked,
    allow_stamp_holes_panelization: $("#designStampHoles").checked,
    allow_test_points: $("#designTestPoints").checked,
  };
  try {
    const providerView = await api("/api/settings", { method: "POST", body: JSON.stringify(body) });
    const designView = await api("/api/settings/design", { method: "POST", body: JSON.stringify(design) });
    state.settings = designView || providerView;
    state.health = await api("/api/health");
    if (state.project) {
      state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}`);
    }
    $("#settingsModal").hidden = true;
    renderAll();
    toast(clear ? "Key 已清空" : "设置已保存", "ok", {
      source: "settings",
      ttl: 3200,
      summary: clear ? "Key 已清空" : `设置已保存：${state.settings?.model || "—"}`,
      detail: [
        `Provider：${state.settings?.provider || "—"}`,
        `Model：${state.settings?.model || "—"}`,
        `6 层及以上：${design.allow_six_layers ? "允许" : "不允许"} · 盲埋孔：${design.allow_blind_buried_vias ? "允许" : "不允许"} · 邮票孔/拼板：${design.allow_stamp_holes_panelization ? "允许" : "不允许"} · 测试点：${design.allow_test_points ? "绘制" : "不绘制"}`,
        clear ? "API Key 已清空。" : "API Key 未写入项目或日志。",
      ].join("\n"),
    });
  } catch (err) {
    const detail = err.data && typeof err.data === "object"
      ? JSON.stringify(err.data, null, 2)
      : String(err.message || err);
    toast(`保存失败：${err.message}`, "danger", { summary: `设置保存失败：${err.message}`, detail });
  }
}

function clearDragStyles() {
  document.body.classList.remove("dragging-project");
  $$(".pfolder-head.drop-active").forEach((el) => el.classList.remove("drop-active"));
  $$(".project-row.dragging").forEach((el) => el.classList.remove("dragging"));
  state.dragProjectId = null;
}

function bindProjectBoardDnD() {
  const body = $("#projectBoardBody");
  if (!body || body.dataset.bound === "1") return;
  body.dataset.bound = "1";

  body.addEventListener("click", (e) => {
    const more = e.target.closest("[data-project-menu]");
    if (more) {
      e.stopPropagation();
      const rect = more.getBoundingClientRect();
      openProjectContextMenu(more.dataset.projectMenu, { clientX: rect.left, clientY: rect.bottom + 3 });
      return;
    }
    const folder = e.target.closest("[data-folder-toggle]");
    if (folder) {
      toggleFolder(folder.dataset.folderToggle);
      return;
    }
    const row = e.target.closest("[data-project-row]");
    if (row) selectProject(row.dataset.projectRow);
  });

  body.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const row = e.target.closest("[data-project-row]");
    if (!row) return;
    e.preventDefault();
    selectProject(row.dataset.projectRow);
  });

  body.addEventListener("contextmenu", (e) => {
    const row = e.target.closest("[data-project-row]");
    if (!row) return;
    e.preventDefault();
    openProjectContextMenu(row.dataset.projectId, e);
  });

  body.addEventListener("dragstart", (e) => {
    const row = e.target.closest("[data-project-row]");
    if (!row) return;
    state.dragProjectId = row.dataset.projectId;
    row.classList.add("dragging");
    document.body.classList.add("dragging-project");
    try {
      e.dataTransfer.effectAllowed = "move";
      e.dataTransfer.setData("text/plain", row.dataset.projectId);
    } catch { /* dataTransfer may be unavailable in synthetic drags */ }
  });

  body.addEventListener("dragend", clearDragStyles);

  body.addEventListener("dragover", (e) => {
    const head = e.target.closest("[data-folder-drop]");
    if (!head) return;
    e.preventDefault();
    try { e.dataTransfer.dropEffect = "move"; } catch { /* noop */ }
    if (state.dragProjectId) head.classList.add("drop-active");
  });

  body.addEventListener("dragleave", (e) => {
    const head = e.target.closest("[data-folder-drop]");
    if (!head) return;
    if (!e.relatedTarget || !head.contains(e.relatedTarget)) head.classList.remove("drop-active");
  });

  body.addEventListener("drop", (e) => {
    const head = e.target.closest("[data-folder-drop]");
    if (!head) return;
    e.preventDefault();
    let id = state.dragProjectId;
    try { id = e.dataTransfer.getData("text/plain") || id; } catch { /* noop */ }
    const value = head.dataset.folderDrop;
    const folderId = value === "__unfiled__" ? "" : value;
    clearDragStyles();
    if (id) moveProject(id, folderId).catch(() => {});
  });
}

function bind() {
  const openNewProject = () => {
    $("#newName").value = "";
    $("#newDescription").value = "";
    $("#newMode").value = "beginner";
    $("#newStorageDir").value = "";
    $("#projectModal").hidden = false;
  };
  $("#newProjectBtn").addEventListener("click", openNewProject);
  $("#settingsBtn").addEventListener("click", openSettings);
  $("#projectSettingsBtn").addEventListener("click", () => openProjectSettings(null));
  $("#saveProjectSettingsBtn").addEventListener("click", saveProjectSettings);
  $("#edaChip").addEventListener("click", probeEda);
  $("#railToggle").addEventListener("click", toggleRail);
  $("#noticeClear").addEventListener("click", dismissAllNotices);
  $("#noticeDetailClose").addEventListener("click", () => {
    state.noticeDetailKey = null;
    renderNoticeDetail();
  });
  $("#agentGroupToggle").addEventListener("click", () => {
    state.agentGroupOpen = !state.agentGroupOpen;
    renderAgentStrip();
  });
  $("#toolTraceToggle").addEventListener("click", () => {
    state.toolTraceOpen = !state.toolTraceOpen;
    renderToolTrace();
  });
  $("#agentBack").addEventListener("click", () => {
    state.agentView = null;
    renderChat();
  });
  $("#mcuFixedUse").addEventListener("click", () => {
    if (!$("#mcuModal").hidden) {
      confirmMcuSelection();
      return;
    }
    const candidates = pendingMcu()?.candidates || [];
    if (candidates.length) submitMcuCandidate(0);
    else openMcuModal(null, { mode: "upload" });
  });
  $("#mcuFixedUpload").addEventListener("click", () => openMcuModal(null, { mode: "upload" }));
  $("#mcuFixedChange").addEventListener("click", () => {
    $("#mcuModal").hidden = true;
    const current = pendingMcu()?.requested?.mpn || state.mcuSelection?.choice?.mpn || "当前主控";
    $("#messageInput").value = `换个主控：${current} 不合适，改为 `;
    $("#messageInput").focus();
    renderMcuActions();
  });
  $("#loadModelsBtn").addEventListener("click", loadModels);
  $$("#reasoningSwitch button").forEach((el) => {
    el.addEventListener("click", () => setReasoningEffort(el.dataset.effort));
  });
  $("#permissionBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    const pop = $("#permissionPopover");
    pop.hidden = !pop.hidden;
  });
  $("#permissionClose").addEventListener("click", () => { $("#permissionPopover").hidden = true; });
  document.addEventListener("click", (e) => {
    const pop = $("#permissionPopover");
    if (pop && !pop.hidden && !e.target.closest("#permissionPopover") && !e.target.closest("#permissionBtn")) {
      pop.hidden = true;
    }
    if (state.projectBoardOpen && !e.target.closest(".project-switcher")
      && !e.target.closest(".modal-backdrop") && !e.target.closest("#projectContextMenu")) {
      closeProjectBoard();
    }
    if (!$("#projectContextMenu").hidden && !e.target.closest("#projectContextMenu") && !e.target.closest("[data-project-menu]")) {
      closeProjectContextMenu();
    }
  });
  $("#createProjectBtn").addEventListener("click", createProject);
  $("#saveSettingsBtn").addEventListener("click", () => saveSettings(false));
  $("#clearKeyBtn").addEventListener("click", () => saveSettings(true));
  $("#themeToggle").addEventListener("click", toggleTheme);
  $("#projectSelect").addEventListener("click", (e) => {
    e.stopPropagation();
    toggleProjectBoard();
  });
  $("#projectBoardClose").addEventListener("click", closeProjectBoard);
  $("#newFolderBtn").addEventListener("click", promptCreateFolder);
  $("#projectBoardNewBtn").addEventListener("click", () => {
    closeProjectBoard();
    $("#newName").value = "";
    $("#newDescription").value = "";
    $("#newMode").value = "beginner";
    $("#newStorageDir").value = "";
    $("#projectModal").hidden = false;
  });
  $("#projectBoardRefresh").addEventListener("click", async () => {
    try {
      await refreshProjects();
      await loadFolders({ quiet: true });
      renderProjectBoard();
      toast("项目库已刷新", "ok", { ttl: 2200 });
    } catch (err) {
      toast(`刷新项目库失败：${err.message}`, "danger");
    }
  });
  $("#promptConfirm").addEventListener("click", submitPrompt);
  $("#promptInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitPrompt();
    }
  });
  $("#confirmOk").addEventListener("click", submitConfirm);
  $$("[data-project-action]").forEach((el) => el.addEventListener("click", () => {
    handleProjectMenuAction(el.dataset.projectAction);
  }));
  $("#moveList").addEventListener("click", (e) => {
    const option = e.target.closest("[data-move-to]");
    if (!option || option.disabled) return;
    const id = state.moveProjectId;
    const to = option.dataset.moveTo;
    if (!id) return;
    moveProject(id, to).catch(() => {});
  });
  bindProjectBoardDnD();
  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage($("#messageInput").value);
  });
  $$("#quickChips button").forEach((el) => el.addEventListener("click", () => sendMessage(el.dataset.say)));
  $$("[data-close]").forEach((el) => el.addEventListener("click", () => {
    closeModal(el.dataset.close);
  }));
  $$(".modal-backdrop").forEach((el) => el.addEventListener("click", (e) => {
    if (e.target === el) closeModal(el.id);
  }));
  $$(".sample").forEach((el) => el.addEventListener("click", () => {
    if (el.dataset.sample === "stm32") {
      $("#newName").value = "STM32 最小系统板";
      $("#newDescription").value = "做一块 STM32F103C8T6 最小系统板：USB-C 5V 供电，3.3V LDO，SWD 下载，两个 LED，两个按键，所有 GPIO 引出，50×50mm，2 层，4 个 M3 孔。";
    } else {
      $("#newName").value = "ESP32-S3 环境监测板";
      $("#newDescription").value = "做一块 ESP32-S3 桌面环境监测板：USB-C 供电，I2C OLED 显示温湿度，蜂鸣器报警，两个按键，LED 指示。板子 50×50mm，2 层，4 个 M3 孔，一个 20×5mm 开槽。";
    }
  }));
  $("#providerSelect").addEventListener("change", (e) => {
    if (e.target.value === "deepseek") {
      $("#baseUrl").value = "https://api.deepseek.com";
      $("#modelName").value = "deepseek-chat";
    } else if (e.target.value === "openai-compatible") {
      $("#baseUrl").value = "https://api.openai.com/v1";
      $("#modelName").value = "gpt-4o-mini";
    }
    $("#modelOptions").innerHTML = "";
    $("#modelListStatus").className = "hint model-list-status";
    $("#modelListStatus").textContent = "可手填 Model；点“读取模型列表”尝试从 provider 的 /models 读取。";
    updateSettingsCurrent();
  });
  ["modelName", "baseUrl", "apiKey"].forEach((id) => {
    $("#" + id).addEventListener("input", updateSettingsCurrent);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      $$(".modal-backdrop").forEach((el) => { if (!el.hidden) closeModal(el.id); });
      closeProjectContextMenu();
      if (state.projectBoardOpen) closeProjectBoard();
      state.noticeDetailKey = null;
      renderNoticeDetail();
      renderMcuActions();
    }
  });
}

async function init() {
  applyTheme(themeName(), { persist: false });
  applyRailCollapsed(railCollapsed(), { persist: false });
  bind();
  try {
    const [health, settings, projectsData, edaStatus] = await Promise.all([
      api("/api/health"),
      api("/api/settings"),
      api("/api/projects"),
      api("/api/eda/status").catch(() => null),
    ]);
    state.health = health;
    state.settings = settings;
    if (!state.settings?.design) {
      try {
        state.settings = await api("/api/settings");
      } catch { /* design defaults are rendered as off */ }
    }
    const normalized = normalizeProjectList(projectsData);
    state.projects = normalized.projects;
    if (normalized.folders) {
      state.folders = normalizeFolders(normalized.folders);
      state.foldersLoaded = true;
      state.foldersError = "";
    }
    if (edaStatus) state.edaStatus = edaStatus;
    renderTop();
    renderRuntime();
    renderNotice();
    await loadFolders({ quiet: true });
    renderProjectBoard();
    if (state.projects.length) {
      await selectProject(state.projects[0].id, { clearNotices: false });
    } else {
      $("#projectModal").hidden = false;
    }
  } catch (err) {
    toast(`启动失败：${err.message}`, "danger");
  }
  // Re-read the live EDA mode periodically and when the tab regains focus so a
  // mode switch in JLCEDA is reflected without reloading the project.
  setInterval(() => {
    if (!document.hidden) refreshEdaStatus(false);
  }, 12000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refreshEdaStatus(false);
  });
  window.addEventListener("focus", () => refreshEdaStatus(false));
  window.addEventListener("beforeunload", () => {
    try { state.stream?.controller?.abort(); } catch { /* noop */ }
  });
  // Stable readiness marker for browser tests / scripts: set only after the
  // initial health/settings/project load and auto-selection have finished.
  document.documentElement.dataset.appReady = "1";
}

init();
