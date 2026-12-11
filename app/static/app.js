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
  mcuSelection: null,
  pendingEdaRegen: false,
};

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

function renderNotices() {
  const stack = $("#noticeStack");
  const list = $("#noticeList");
  if (!stack || !list) return;
  if (!state.notices.length) {
    stack.hidden = true;
    list.innerHTML = "";
    return;
  }
  stack.hidden = false;
  $("#noticeCount").textContent = String(state.notices.length);
  list.innerHTML = state.notices.map((notice) => {
    const level = notice.level || "info";
    const action = notice.action && typeof notice.action.run === "function"
      ? `<div class="notice-actions"><button class="notice-action" type="button" data-notice-action="${esc(notice.id)}">${esc(notice.action.label || "处理")}</button></div>`
      : "";
    return `
      <article class="notice-card" data-level="${esc(level)}" data-id="${esc(notice.id)}"
        title="${esc([notice.title, notice.text].filter(Boolean).join("\n"))}">
        <div class="notice-top">
          <span class="notice-tag">${esc(notice.tag || LEVEL_LABEL[level] || "通知")}</span>
          <span class="notice-time">${esc(notice.time || clockLabel(notice.at))}</span>
        </div>
        <button class="notice-close" type="button" data-notice-close="${esc(notice.id)}" aria-label="关闭通知">×</button>
        <p class="notice-text">${esc(notice.text || "")}</p>
        ${action}
      </article>`;
  }).join("");
  $$("[data-notice-close]").forEach((el) => {
    el.addEventListener("click", () => dismissNoticeById(el.dataset.noticeClose));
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
}

function dismissNoticeById(id) {
  const notice = state.notices.find((item) => item.id === id);
  if (!notice) return;
  if (notice.source === "gate") state.gateNotice = null;
  if (notice.key && (notice.source === "eda" || notice.source === "mcu")) {
    state.dismissed.add(notice.key);
    persistDismissed();
  }
  removeNotice(id);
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
  return {
    kind: "eda",
    key: `eda:${mode}`,
    tag: mode === "offline" ? "EDA 全离线" : "EDA 半离线",
    level: info.level,
    text: `当前嘉立创 EDA 为${info.label}模式：${info.detail}`,
    title: status?.checked_at ? `实时检测于 ${status.checked_at} · 点击右侧 × 关闭本次提示` : "",
  };
}

function gateNotice(gate, options = {}) {
  if (!gate || gate.ok || !(gate.missing || []).length) return null;
  const names = gate.missing.map((item) => item.label || item.id).join("、");
  const ids = gate.missing.map((item) => item.id).sort().join(",");
  const stageTitle = gate.stage_title || gate.stage || "";
  const blockingTitle = options.blockingTitle || "";
  const text = blockingTitle
    ? `无法进入「${blockingTitle}」：上一阶段「${stageTitle}」缺少 ${names}，已阻止继续。`
    : `「${stageTitle}」缺少必需产物：${names}，已阻止继续。`;
  return {
    kind: "gate",
    key: `gate:${state.project?.id || ""}:${gate.stage}:${ids}`,
    tag: "阶段门",
    level: "danger",
    text,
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
  return {
    kind: "mcu",
    key,
    tag: "主控待确认",
    level: "warning",
    text: [
      `主控 ${requested.mpn || "未命名"}${requested.lcsc ? ` / ${requested.lcsc}` : ""} 未精确命中，需要你确认。`,
      candidates.length
        ? `候选：${candidates.map((c) => `${c.mpn || "?"}${c.lcsc ? ` / ${c.lcsc}` : ""}`).join("；")}`
        : "后端未给出候选，请上传符号或直接换主控。",
      "主控不会自动替换。",
    ].join(" "),
    action: {
      label: "确认主控",
      run: () => openMcuModal(candidates[0] || null, { mode: candidates.length ? "select" : "upload" }),
    },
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
  toast(err?.message || "操作失败", "danger");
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

function subagentRows() {
  const project = state.project;
  if (!project) return [];
  if (Array.isArray(project.subagents)) return project.subagents;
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
    group.current = " ".join(String(message.content || "").split());
  });
  return [...groups.values()];
}

function agentStatusLabel(status) {
  return { running: "RUNNING", done: "DONE", error: "ERROR" }[status] || String(status || "").toUpperCase();
}

/* --- MCU confirmation ------------------------------------------------------ */

function pendingMcu() {
  const project = state.project;
  if (!project) return null;
  if (project.pending_mcu && typeof project.pending_mcu === "object") return project.pending_mcu;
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
    return;
  }
  const requested = pending.requested || {};
  const candidates = Array.isArray(pending.candidates) ? pending.candidates : [];
  const rows = candidates.map((candidate, index) => `
    <div class="mcu-candidate">
      <div>
        <strong>${esc(candidate.mpn || "未命名 MPN")}${candidate.lcsc ? ` / ${esc(candidate.lcsc)}` : ""}</strong>
        <small>${esc([candidate.package, candidate.manufacturer, candidate.description].filter(Boolean).join(" · ") || "无更多信息")}</small>
      </div>
      <button class="mcu-use" type="button" data-mcu-candidate="${index}">使用此候选</button>
    </div>`).join("");
  card.innerHTML = `
    <div class="mcu-head">
      <strong>主控待确认</strong>
      <span class="mcu-pill">PENDING</span>
      <span class="mcu-requested">请求：${esc(requested.mpn || "未命名")}${requested.lcsc ? ` / ${esc(requested.lcsc)}` : ""}${requested.package ? ` · ${esc(requested.package)}` : ""}</span>
    </div>
    <p class="mcu-reason">${esc(pending.reason || "精确 MPN 未在嘉立创 EDA 系统库中命中；主控不会自动替换。")}</p>
    ${rows || `<p class="mcu-reason">后端没有给出候选型号。请上传符号后填写精确 MPN/LCSC，或直接换主控。</p>`}
    <div class="mcu-actions">
      <button class="btn ghost" type="button" id="mcuUploadBtn">上传符号</button>
      <button class="btn ghost" type="button" id="mcuChangeBtn">换主控</button>
      ${candidates.length ? `<button class="btn ghost" type="button" id="mcuDetailBtn">查看候选</button>` : ""}
    </div>`;
  card.hidden = false;
  $$("[data-mcu-candidate]").forEach((el) => {
    el.addEventListener("click", () => openMcuModal(candidates[Number(el.dataset.mcuCandidate)] || null, { mode: "select" }));
  });
  $("#mcuUploadBtn")?.addEventListener("click", () => openMcuModal(null, { mode: "upload" }));
  $("#mcuDetailBtn")?.addEventListener("click", () => openMcuModal(candidates[0] || null, { mode: "select" }));
  $("#mcuChangeBtn")?.addEventListener("click", () => {
    const current = requested.mpn || "当前主控";
    $("#messageInput").value = `换个主控：${current} 不合适，改为 `;
    $("#messageInput").focus();
  });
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
      renderMcuModal();
    });
  });
  ["mcuMpn", "mcuLcsc", "mcuPackage", "mcuPins"].forEach((id) => {
    $("#" + id)?.addEventListener("input", () => {
      const map = { mcuMpn: "mpn", mcuLcsc: "lcsc", mcuPackage: "package", mcuPins: "pins" };
      selection.choice[map[id]] = $("#" + id).value;
      selection.choice.source = selection.mode === "upload" ? "user_upload" : "user_selection";
    });
  });
  $("#mcuConfirmBtn").onclick = confirmMcuSelection;
}

async function confirmMcuSelection() {
  if (!state.project || !state.mcuSelection) return;
  const choice = { ...state.mcuSelection.choice };
  choice.mpn = String(choice.mpn || "").trim();
  choice.lcsc = String(choice.lcsc || "").trim();
  choice.package = String(choice.package || "").trim();
  if (!choice.mpn && !choice.lcsc) {
    toast("至少填写 MPN 或 LCSC；主控不能只靠封装确认。", "warning");
    return;
  }
  const button = $("#mcuConfirmBtn");
  if (button) {
    button.disabled = true;
    button.textContent = "正在提交…";
  }
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/eda/select-mcu`, {
      method: "POST",
      body: JSON.stringify({
        mpn: choice.mpn,
        lcsc: choice.lcsc,
        package: choice.package,
        pins: choice.pins === "" || choice.pins == null ? null : Number(choice.pins),
        source: state.mcuSelection.mode === "upload" ? "user_upload" : "user_selection",
        regenerate: true,
      }),
    });
    state.project = res.project || state.project;
    state.mcuSelection = null;
    $("#mcuModal").hidden = true;
    state.pendingEdaRegen = !!res.started;
    renderAll();
    if (res.started) {
      startPolling();
      toast(`已确认主控 ${choice.mpn || choice.lcsc}，正在重新生成 EDA`, "ok");
    } else {
      toast("主控选择已保存；后端没有启动重新生成。", "warning");
    }
  } catch (err) {
    toast(`主控确认失败：${err.message}`, "danger");
  } finally {
    if (button) {
      button.disabled = false;
      button.textContent = "确认并重新生成 EDA";
    }
  }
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
  modelChip.className = hasKey && provider !== "demo" ? "chip ok" : "chip";
  modelChip.innerHTML = `<i class="dot"></i> ${hasKey && provider !== "demo" ? esc(provider.toUpperCase()) : "DEMO"}`;
  modelChip.title = s.model ? `${s.model}${hasKey ? "" : "（未配置 Key）"}` : "";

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
  if (!r) {
    $("#runtimeModel").textContent = "Demo Agent";
    $("#runtimeTarget").textContent = "TARGET DeepSeek-V4.1-Flash";
    $("#runtimeEffort").textContent = "MAX";
    $("#runtimeMode").textContent = "DEMO";
    $("#runtimeMode").className = "runtime-mode";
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
  $("#runtimeModel").textContent = model.display || "Demo Agent";
  $("#runtimeTarget").textContent = `TARGET ${model.target || "DeepSeek-V4.1-Flash"}`;
  $("#runtimeEffort").textContent = String(model.effort || "Max").toUpperCase();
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

function renderAgentStrip() {
  const strip = $("#agentStrip");
  const rowsEl = $("#agentRows");
  const rows = subagentRows();
  if (!rows.length) {
    strip.hidden = true;
    rowsEl.innerHTML = "";
    if (state.agentView) state.agentView = null;
    return;
  }
  if (state.agentView && !rows.some((row) => row.id === state.agentView)) state.agentView = null;
  strip.hidden = false;
  const running = rows.filter((row) => row.status === "running").length;
  $("#agentStripMeta").textContent = `${rows.length} agents${running ? ` · ${running} running` : ""} · 点击单独查看`;
  rowsEl.innerHTML = rows.map((row) => `
    <button class="agent-row${state.agentView === row.id ? " active" : ""}" type="button"
      data-agent-id="${esc(row.id)}" data-status="${esc(row.status || "done")}"
      title="${esc(row.current || row.name || row.id)}">
      <span class="agent-dot"></span>
      <span class="agent-line">
        <span class="agent-name">${esc(row.name || row.id)}</span>
        <span class="agent-preview">${esc(row.current || "暂无输出")}</span>
        <span class="agent-count">${Number(row.message_count || 0)}</span>
      </span>
      <span class="agent-status">${esc(agentStatusLabel(row.status))}</span>
      <span class="agent-caret">›</span>
    </button>`).join("");
  $$("[data-agent-id]").forEach((el) => {
    el.addEventListener("click", () => {
      state.agentView = el.dataset.agentId;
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
  $("#agentViewName").textContent = agent.name || agent.id;
  $("#agentViewStatus").textContent = [
    agentStatusLabel(agent.status),
    `${Number(agent.message_count || 0)} msgs`,
    `${Number(agent.run_count || 0)} runs`,
  ].join(" · ");
  const runIndexes = Array.isArray(agent.run_indexes) ? agent.run_indexes : [];
  const messageIndexes = Array.isArray(agent.message_indexes) ? agent.message_indexes : [];
  const runs = runIndexes.map((index) => (state.project?.agent_runs || [])[index]).filter(Boolean);
  const messages = messageIndexes.map((index) => (state.project?.messages || [])[index]).filter(Boolean);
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
  const messagesHtml = messages.map((message) => `
    <div class="agent-msg">
      <div class="who">${esc(agent.name || agent.id)}${message.provider ? ` · ${esc(message.provider)}` : ""}</div>
      <div class="bubble">${inlineMarkdown(esc(message.content))}</div>
      <div class="meta">${esc(message.at || "")}${message.provider ? ` · ${esc(message.provider)}` : ""}</div>
    </div>`).join("");
  const log = $("#agentViewLog");
  log.innerHTML = runsHtml + messagesHtml || `<div class="agent-empty">该子代理还没有消息。</div>`;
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
    log.innerHTML = `<div class="empty"><div class="empty-mark">＋</div><p>主对话还没有消息</p><small>子代理输出在下方折叠；点击可单独查看</small></div>`;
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
    // A real project switch (or re-detect) re-arms dismissed notices; a plain
    // page reload keeps the "closed for this session" decision.
    if (clearNotices) clearDismissals(["gate:", "eda:", "mcu:"]);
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
          toast(state.pendingEdaRegen ? "主控确认后的 EDA 重建完成" : "方案生成完成", "ok");
          state.pendingEdaRegen = false;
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

function openSettings() {
  const s = state.settings || {};
  $("#providerSelect").value = s.provider || "demo";
  $("#baseUrl").value = s.base_url || "https://api.deepseek.com";
  $("#modelName").value = s.model || "deepseek-chat";
  $("#apiKey").value = "";
  $("#apiKey").placeholder = s.has_key ? "已配置；留空表示不修改" : "输入你的模型 API Key";
  const persistence = s.persisted ? "已持久化，重启/升级不清除" : "尚未持久化";
  const error = s.credential_error ? `；解密失败：${s.credential_error}` : "";
  $("#storageHint").textContent = `Key 存储：${storageLabel(s)}；${persistence}${error}。不写入项目或 Git。`;
  $("#settingsModal").hidden = false;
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
  try {
    state.settings = await api("/api/settings", { method: "POST", body: JSON.stringify(body) });
    state.health = await api("/api/health");
    if (state.project) {
      state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}`);
    }
    $("#settingsModal").hidden = true;
    renderAll();
    toast(clear ? "Key 已清空" : "模型设置已加密保存", "ok");
  } catch (err) {
    toast(`保存失败：${err.message}`, "danger");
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
  $("#agentBack").addEventListener("click", () => {
    state.agentView = null;
    renderChat();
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
  $$("[data-close]").forEach((el) => el.addEventListener("click", () => { $(`#${el.dataset.close}`).hidden = true; }));
  $$(".modal-backdrop").forEach((el) => el.addEventListener("click", (e) => { if (e.target === el) el.hidden = true; }));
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
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") $$(".modal-backdrop").forEach((el) => { el.hidden = true; });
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
