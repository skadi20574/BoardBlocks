const DISMISS_KEY = "boardblocks.notice.dismissed";
const RAIL_KEY = "boardblocks.rail.collapsed";
const NOTICE_LIMIT = 8;

const state = {
  health: null,
  settings: null,
  projects: [],
  project: null,
  stageId: null,
  artifactId: null,
  pollTimer: null,
  busy: false,
  edaStatus: null,
  gateNotice: null,
  notices: [],
  noticeSeq: 0,
  dismissed: new Set(loadDismissed()),
  agentView: null,
  agentGroupOpen: false,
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

function upsertNotice(notice) {
  const key = notice.key || `notice:${++state.noticeSeq}`;
  const existing = state.notices.find((item) => item.key === key);
  if (existing) {
    Object.assign(existing, { ...notice, key });
    return existing;
  }
  const item = {
    id: notice.id || `notice:${++state.noticeSeq}`,
    at: notice.at || Date.now(),
    time: notice.time || clockLabel(),
    ...notice,
    key,
  };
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
  return String(notice.detail || notice.text || "").trim();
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
        <span class="notice-tag">${esc(notice.tag || LEVEL_LABEL[level] || "通知")}</span>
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
    key: options.key || `toast:${++state.noticeSeq}`,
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

async function submitMcuChoice(choice, { label = "" } = {}) {
  if (!state.project || state.mcuBusy) return;
  const payload = {
    mpn: String(choice.mpn || "").trim(),
    lcsc: String(choice.lcsc || "").trim(),
    package: String(choice.package || "").trim(),
    pins: choice.pins === "" || choice.pins == null ? null : Number(choice.pins),
    source: String(choice.source || "user_selection"),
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
    `思考深度：${effort}`,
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

  const select = $("#projectSelect");
  const options = state.projects.map((item) => `<option value="${esc(item.id)}">${esc(item.name)}</option>`).join("");
  select.innerHTML = options || `<option value="">尚无项目</option>`;
  if (p) select.value = p.id;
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
        <span class="stage-state"></span>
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

function renderRuntime() {
  const r = state.project?.runtime;
  const settings = state.settings || {};
  if (!r) {
    const live = !!settings.has_key && (settings.provider || "demo") !== "demo";
    const effort = effortLabel(settings.reasoning_effort);
    $("#runtimeModel").textContent = live ? (settings.model || "Model") : "Demo Agent";
    $("#runtimeTarget").textContent = `TARGET ${settings.model || "demo"}`;
    $("#runtimeEffort").textContent = effort;
    $("#runtimeEffort").title = `思考深度：${effort}（请求按 provider 适配）`;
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
  const effort = model.effort || effortLabel(model.reasoning_effort || settings.reasoning_effort);
  const modelName = model.model || settings.model || model.display || "Demo Agent";
  $("#runtimeModel").textContent = model.demo ? "Demo Agent" : modelName;
  $("#runtimeModel").title = model.demo ? "Demo 模式，无模型调用" : `当前模型：${modelName}`;
  $("#runtimeTarget").textContent = `TARGET ${model.demo ? (model.target || "demo") : modelName}`;
  $("#runtimeEffort").textContent = String(effort || "Max");
  $("#runtimeEffort").title = `思考深度：${effort || "Max"}（请求按 provider 适配；不支持时自动降级）`;
  $("#runtimeEffort").dataset.effort = String(model.reasoning_effort || settings.reasoning_effort || "max");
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
      <div class="text">${inlineMarkdown(esc(entry.text))}</div>
      <div class="meta">${esc(message.at || "")}${message.provider ? ` · ${esc(message.provider)}` : ""}</div>
    </div>`;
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
  $("#agentGroupLatest").textContent = `${active.name || active.id} · ${latest}`;
  $("#agentGroupMeta").textContent = `${rows.length} agents · ${statusText} · ${open ? "点击收起" : "点击展开全部文本"}`;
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
          <span class="agent-item-status">${esc(agentStatusLabel(row.status))}</span>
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
      <div class="bubble">${inlineMarkdown(esc(entry.text))}</div>
      <div class="meta">${esc(entry.message.at || "")}${entry.message.provider ? ` · ${esc(entry.message.provider)}` : ""}</div>
    </div>`).join("");
  const log = $("#agentViewLog");
  log.innerHTML = runsHtml + messagesHtml
    || `<div class="agent-empty">${agent.status === "running" ? "正在运行，暂无文本输出…" : "该子代理还没有文本输出。"}</div>`;
  log.scrollTop = log.scrollHeight;
}

function renderChat() {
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
  if (!mainMessages.length) {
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
    return `<div class="msg ${role}"><div class="who">${who}</div><div class="bubble">${inlineMarkdown(esc(m.content))}</div>${meta}</div>`;
  }).join("");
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
  if (kind === "svg") {
    const wide = artifact.id === "schematic_svg" || artifact.id === "board_svg";
    view.innerHTML = `<div class="svg-scroll ${wide ? "wide" : ""}">${content || ""}</div>`;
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
  return text
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

function markdown(text) {
  const lines = String(text || "").split(/\r?\n/);
  const out = [];
  let list = false;
  let table = null;
  const closeList = () => { if (list) { out.push("</ul>"); list = false; } };
  const closeTable = () => {
    if (table) {
      out.push(`<table><thead><tr>${table.header.map((c) => `<th>${inlineMarkdown(esc(c))}</th>`).join("")}</tr></thead><tbody>${table.rows.map((r) => `<tr>${r.map((c) => `<td>${inlineMarkdown(esc(c))}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
      table = null;
    }
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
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
  try {
    const project = await api(`/api/projects/${encodeURIComponent(id)}`);
    state.project = project;
    state.stageId = project.current_stage || project.stages?.[0]?.id || "intake";
    state.artifactId = null;
    state.gateNotice = null;
    state.agentView = null;
    state.agentGroupOpen = false;
    state.mcuBusy = false;
    state.mcuError = "";
    state.mcuSelection = null;
    state.pendingEdaRegen = false;
    $("#mcuModal").hidden = true;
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
  state.projects = await api("/api/projects");
}

async function createProject() {
  const name = $("#newName").value.trim() || "未命名开发板";
  const mode = $("#newMode").value;
  const description = $("#newDescription").value.trim();
  if (!description) { toast("先写一句需求，或点一个示例", "warning"); return; }
  try {
    const project = await api("/api/projects", { method: "POST", body: JSON.stringify({ name, mode, description }) });
    $("#projectModal").hidden = true;
    await refreshProjects();
    state.projects.unshift({ id: project.id, name: project.name, mode: project.mode, status: project.status, current_stage: project.current_stage });
    await selectProject(project.id);
    toast("项目已创建，开始生成到原理图", "ok");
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

async function sendMessage(text) {
  if (!state.project || state.busy) return;
  const content = String(text || "").trim();
  if (!content) return;
  state.busy = true;
  $("#messageInput").value = "";
  try {
    state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}/message`, {
      method: "POST",
      body: JSON.stringify({ text: content }),
    });
    renderAll();
    if (state.project.running) startPolling();
  } catch (err) {
    toast(`发送失败：${err.message}`, "danger");
  } finally {
    state.busy = false;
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
  const effort = effortLabel($("#reasoningSelect").value);
  const hasKey = !!state.settings?.has_key || !!$("#apiKey").value.trim();
  $("#settingsCurrent").innerHTML = `当前草稿：<b>${esc(provider)}</b> / <b>${esc(model)}</b> · 思考深度 <b>${esc(effort)}</b>${hasKey ? "" : " · 未配置 Key"}`;
}

function openSettings() {
  const s = state.settings || {};
  $("#providerSelect").value = s.provider || "demo";
  $("#baseUrl").value = s.base_url || "https://api.deepseek.com";
  $("#modelName").value = s.model || "deepseek-chat";
  $("#reasoningSelect").value = String(s.reasoning_effort || "max").toLowerCase();
  $("#apiKey").value = "";
  $("#apiKey").placeholder = s.has_key ? "已配置；留空表示不修改" : "输入你的模型 API Key";
  $("#modelOptions").innerHTML = "";
  $("#modelListStatus").className = "hint model-list-status";
  $("#modelListStatus").textContent = "可手填 Model；点“读取模型列表”尝试从 provider 的 /models 读取。";
  updateSettingsCurrent();
  const persistence = s.persisted ? "已持久化，重启/升级不清除" : "尚未持久化";
  const error = s.credential_error ? `；解密失败：${s.credential_error}` : "";
  $("#storageHint").textContent = `Key 存储：${storageLabel(s)}；${persistence}${error}。不写入项目或 Git，也不写入日志。`;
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
    reasoning_effort: $("#reasoningSelect").value,
    api_key: $("#apiKey").value.trim(),
    clear_key: clear,
  };
  try {
    state.settings = await api("/api/settings", { method: "POST", body: JSON.stringify(body) });
    state.health = await api("/api/health");
    if (state.project) {
      state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}`);
    }
    $("#settingsModal").hidden = true;
    renderAll();
    const effort = effortLabel(state.settings?.reasoning_effort);
    toast(clear ? "Key 已清空" : "模型设置已加密保存", "ok", {
      summary: clear ? "Key 已清空" : `模型设置已保存：${state.settings?.model || "—"} · 思考 ${effort}`,
      detail: [
        `Provider：${state.settings?.provider || "—"}`,
        `Model：${state.settings?.model || "—"}`,
        `思考深度：${effort}`,
        clear ? "API Key 已清空。" : "API Key 未写入项目或日志。",
      ].join("\n"),
    });
  } catch (err) {
    const detail = err.data && typeof err.data === "object"
      ? JSON.stringify(err.data, null, 2)
      : String(err.message || err);
    toast(`保存失败：${err.message}`, "danger", { summary: `模型设置保存失败：${err.message}`, detail });
  }
}

function bind() {
  $("#newProjectBtn").addEventListener("click", () => {
    $("#newName").value = "";
    $("#newDescription").value = "";
    $("#newMode").value = "beginner";
    $("#projectModal").hidden = false;
  });
  $("#settingsBtn").addEventListener("click", openSettings);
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
  $("#reasoningSelect").addEventListener("change", updateSettingsCurrent);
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
  });
  $("#createProjectBtn").addEventListener("click", createProject);
  $("#saveSettingsBtn").addEventListener("click", () => saveSettings(false));
  $("#clearKeyBtn").addEventListener("click", () => saveSettings(true));
  $("#projectSelect").addEventListener("change", (e) => selectProject(e.target.value));
  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage($("#messageInput").value);
  });
  $$("#quickChips button").forEach((el) => el.addEventListener("click", () => sendMessage(el.dataset.say)));
  $$("[data-close]").forEach((el) => el.addEventListener("click", () => {
    $(`#${el.dataset.close}`).hidden = true;
    renderMcuActions();
  }));
  $$(".modal-backdrop").forEach((el) => el.addEventListener("click", (e) => {
    if (e.target === el) {
      el.hidden = true;
      renderMcuActions();
    }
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
      $$(".modal-backdrop").forEach((el) => { el.hidden = true; });
      state.noticeDetailKey = null;
      renderNoticeDetail();
      renderMcuActions();
    }
  });
}

async function init() {
  applyRailCollapsed(railCollapsed(), { persist: false });
  bind();
  try {
    const [health, settings, projects, edaStatus] = await Promise.all([
      api("/api/health"),
      api("/api/settings"),
      api("/api/projects"),
      api("/api/eda/status").catch(() => null),
    ]);
    state.health = health;
    state.settings = settings;
    state.projects = projects;
    if (edaStatus) state.edaStatus = edaStatus;
    renderTop();
    renderNotice();
    if (projects.length) {
      await selectProject(projects[0].id, { clearNotices: false });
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
}

init();
