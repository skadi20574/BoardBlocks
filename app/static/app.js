const state = {
  health: null,
  settings: null,
  projects: [],
  project: null,
  stageId: null,
  artifactId: null,
  pollTimer: null,
  busy: false,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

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
    throw new Error(data.detail || data.message || `HTTP ${res.status}`);
  }
  return data;
}

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => { el.hidden = true; }, 3800);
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
  const modeBanner = $("#edaModeBanner");
  if (modeBanner) {
    const offline = p?.eda_mode === "offline";
    modeBanner.classList.toggle("hidden", !offline);
  }
  const eda = state.health?.eda;
  const edaChip = $("#edaChip");
  if (eda?.found) {
    const shortVersion = String(eda.version || "").split(".e")[0];
    edaChip.className = "chip ok";
    edaChip.innerHTML = `<i class="dot"></i> EDA ${esc(shortVersion)}`;
    edaChip.title = (eda.path || "") + (eda.probe ? ` · ${eda.probe} · connected=${eda.connected}` : " · 点击检查");
  } else {
    edaChip.className = "chip warn";
    edaChip.innerHTML = `<i class="dot"></i> EDA 未安装`;
  }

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
      <button class="${cls}" data-stage="${esc(stage.id)}">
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
  if (!p || !stage) {
    $("#stageKicker").textContent = "STAGE 01 / 08";
    $("#stageTitle").textContent = "需求";
    $("#stageDesc").textContent = "把一句需求变成可执行的需求与板框规格。";
    $("#stageActions").innerHTML = "";
    return;
  }
  const idx = stageIndex(stage.id);
  $("#stageKicker").textContent = `STAGE ${String(idx + 1).padStart(2, "0")} / ${String(p.stages.length).padStart(2, "0")} · ${stage.status.toUpperCase()}`;
  $("#stageTitle").textContent = stage.title;
  $("#stageDesc").textContent = stage.description || "";

  const actions = [];
  if (p.running) {
    actions.push(`<button class="btn" disabled>生成中…</button>`);
  } else if (p.status === "draft" || p.status === "failed") {
    actions.push(`<button class="btn primary" id="runBtn">生成到原理图</button>`);
  } else if (p.status === "done") {
    actions.push(`<button class="btn primary" id="rerunBtn">重新生成到原理图</button>`);
  }
  if (stage.status === "done") {
    actions.push(`<button class="btn ghost" id="approveBtn">通过本阶段</button>`);
  } else if (stage.status === "approved") {
    actions.push(`<button class="btn ghost" disabled>已通过</button>`);
  }
  actions.push(`<button class="btn ghost" id="resetBtn">重置</button>`);
  $("#stageActions").innerHTML = actions.join("");

  const runBtn = $("#runBtn") || $("#rerunBtn");
  if (runBtn) runBtn.addEventListener("click", runProject);
  const approveBtn = $("#approveBtn");
  if (approveBtn) approveBtn.addEventListener("click", approveStage);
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

function renderChat() {
  const log = $("#chatLog");
  const p = state.project;
  if (!p) {
    log.innerHTML = `<div class="empty"><div class="empty-mark">＋</div><p>还没有项目</p><small>新建一个开发板，或打开示例</small></div>`;
    return;
  }
  log.innerHTML = (p.messages || []).map((m) => {
    const role = m.role === "user" ? "user" : "assistant";
    const who = role === "user" ? "YOU" : "BOARDBLOCKS";
    const localControl = m.provider === "demo" && /^开始生成/.test(m.content || "");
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
  tabs.innerHTML = artifacts.map((a) => `
    <button class="artifact-tab ${a.id === state.artifactId ? "active" : ""}" data-artifact="${esc(a.id)}">
      ${esc(a.name)}
    </button>`).join("");
  $$(".artifact-tab").forEach((el) => {
    el.addEventListener("click", () => {
      state.artifactId = el.dataset.artifact;
      renderArtifacts();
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
  renderChat();
  renderArtifacts();
  renderRuntime();
}

async function selectProject(id) {
  if (!id) return;
  try {
    const project = await api(`/api/projects/${encodeURIComponent(id)}`);
    state.project = project;
    state.stageId = project.current_stage || project.stages?.[0]?.id || "intake";
    state.artifactId = null;
    renderAll();
    if (project.running) startPolling();
    else stopPolling();
  } catch (err) {
    toast(`打开项目失败：${err.message}`);
  }
}

async function refreshProjects() {
  state.projects = await api("/api/projects");
}

async function createProject() {
  const name = $("#newName").value.trim() || "未命名开发板";
  const mode = $("#newMode").value;
  const description = $("#newDescription").value.trim();
  if (!description) { toast("先写一句需求，或点一个示例"); return; }
  try {
    const project = await api("/api/projects", { method: "POST", body: JSON.stringify({ name, mode, description }) });
    $("#projectModal").hidden = true;
    await refreshProjects();
    state.projects.unshift({ id: project.id, name: project.name, mode: project.mode, status: project.status, current_stage: project.current_stage });
    await selectProject(project.id);
    toast("项目已创建，开始生成到原理图");
    await runProject();
  } catch (err) {
    toast(`创建失败：${err.message}`);
  }
}

async function runProject() {
  if (!state.project) return;
  try {
    const res = await api(`/api/projects/${encodeURIComponent(state.project.id)}/run`, {
      method: "POST",
      body: JSON.stringify({ rerun: true, until: "schematic" }),
    });
    state.project = res.project || state.project;
    renderAll();
    startPolling();
    toast("开始生成，阶段会依次点亮");
  } catch (err) {
    toast(`启动失败：${err.message}`);
  }
}

async function resetProject() {
  if (!state.project) return;
  try {
    state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}/reset`, { method: "POST" });
    state.stageId = "intake";
    state.artifactId = null;
    stopPolling();
    renderAll();
    toast("已重置到需求阶段");
  } catch (err) {
    toast(`重置失败：${err.message}`);
  }
}

async function approveStage() {
  const stage = currentStage();
  if (!stage) return;
  try {
    state.project = await api(`/api/projects/${encodeURIComponent(state.project.id)}/approve`, {
      method: "POST",
      body: JSON.stringify({ stage: stage.id }),
    });
    renderAll();
    toast(`${stage.title}已通过`);
  } catch (err) {
    toast(`通过失败：${err.message}`);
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
        renderTop();
        if (wasRunning) toast("方案生成完成");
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
    toast(`发送失败：${err.message}`);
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
  toast("正在检查嘉立创 EDA…");
  try {
    const eda = await api("/api/eda/probe");
    state.health = { ...(state.health || {}), eda };
    renderTop();
    const stateText = eda.connected ? "bridge 在线" : "已安装，bridge 未启动";
    toast(`EDA ${String(eda.version || "").split(".e")[0]} · ${stateText}`);
  } catch (err) {
    toast(`EDA 检查失败：${err.message}`);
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
    toast(clear ? "Key 已清空" : "模型设置已加密保存");
  } catch (err) {
    toast(`保存失败：${err.message}`);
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
  bind();
  try {
    const [health, settings, projects] = await Promise.all([
      api("/api/health"),
      api("/api/settings"),
      api("/api/projects"),
    ]);
    state.health = health;
    state.settings = settings;
    state.projects = projects;
    renderTop();
    if (projects.length) {
      await selectProject(projects[0].id);
    } else {
      $("#projectModal").hidden = false;
    }
  } catch (err) {
    toast(`启动失败：${err.message}`);
  }
}

init();
