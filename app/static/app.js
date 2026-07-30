const state = { channels: [], dashboard: null, telegram: null, availableChannels: [], loginRequestInFlight: false, loginVerifyInFlight: false };
const $ = (selector) => document.querySelector(selector);

// API failures are surfaced in the console and in the compact on-screen toast.
function formatBytes(value) {
  if (!value) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const index = Math.min(Math.floor(Math.log(value) / Math.log(1024)), units.length - 1);
  return `${(value / Math.pow(1024, index)).toFixed(index < 2 ? 0 : 1)} ${units[index]}`;
}

function formatTime(value) {
  if (!value) return "尚未同步";
  return new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "short", hour12: false }).format(new Date(value));
}

function statusDot(status) {
  const kind = status === "completed" || status === "idle" ? "green" : status === "failed" || status === "error" ? "red" : ["syncing", "running", "queued", "pausing", "stopping"].includes(status) ? "orange" : "gray";
  const label = { idle: "就绪", queued: "等待开始", syncing: "同步中", pausing: "暂停中", paused: "已暂停", stopping: "停止中", stopped: "已停止", interrupted: "已中断", error: "异常", completed: "完成", failed: "失败", running: "执行中" }[status] || status;
  return `<span class="status"><i class="dot dot-${kind}"></i>${label}</span>`;
}

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { "Content-Type": "application/json", ...(options.headers || {}) }, ...options });
  if (response.status === 204) return null;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    console.error("API request failed", { path, status: response.status, detail: body.detail });
    throw new Error(body.detail || "请求失败，请稍后重试");
  }
  return body;
}

function toast(message, error = false) {
  const element = $("#toast");
  element.textContent = message;
  element.classList.toggle("error", error);
  element.classList.add("show");
  window.clearTimeout(toast.timer);
  toast.timer = window.setTimeout(() => element.classList.remove("show"), 3200);
}

function renderChannels(channels) {
  const tbody = $("#channels-body");
  if (!channels.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty">尚未配置同步频道</td></tr>';
    return;
  }
  tbody.innerHTML = channels.map((channel) => `
    <tr>
      <td><span class="channel-title">${escapeHtml(channel.title)}</span><span class="channel-ref">${escapeHtml(channel.chat_ref)} · ${channel.sync_comments ? "含评论区" : "仅频道"}</span></td>
      <td><span class="channel-ref">${escapeHtml(channel.folder_name)}</span></td>
      <td>${channel.start_mode === "all" ? "全部历史" : channel.start_mode === "now" ? "从现在开始" : `${channel.start_date}之后`}</td>
      <td>${renderProgress(channel.progress, channel)}</td>
      <td title="${escapeHtml(channel.last_error || "")}">${statusDot(channel.status)}</td>
      <td>${formatTime(channel.last_synced_at)}</td>
      <td class="actions-column"><div class="row-actions">
        <button class="row-action" data-action="start" data-id="${channel.id}" type="button">开始</button>
        <button class="row-action" data-action="pause" data-id="${channel.id}" type="button" ${channel.status === "paused" || channel.status === "pausing" ? "disabled" : ""}>暂停</button>
        <button class="row-action danger" data-action="stop" data-id="${channel.id}" type="button" ${channel.status === "stopped" || channel.status === "stopping" ? "disabled" : ""}>停止</button>
        <button class="row-action danger" data-action="delete" data-id="${channel.id}" type="button">删除</button>
      </div></td>
    </tr>`).join("");
}

function renderProgress(progress, channel = null) {
  if (!progress && channel?.status === "queued") return '<span class="channel-ref">已进入队列，等待当前同步任务完成后开始</span>';
  if (!progress) return '<span class="channel-ref">等待任务</span>';
  const percent = Math.max(0, Math.min(100, progress.progress_percent || 0));
  const total = progress.total_count ?? "?";
  const fileTotal = Number(progress.current_file_total_bytes || 0);
  const fileDownloaded = Number(progress.current_file_downloaded_bytes || 0);
  const filePercent = fileTotal ? Math.max(0, Math.min(100, (fileDownloaded / fileTotal) * 100)) : 0;
  const fileProgress = progress.current_file_name
    ? `<span class="progress-file" title="${escapeHtml(progress.current_file_name)}">文件 ${escapeHtml(progress.current_file_name)} · ${formatBytes(fileDownloaded)}/${formatBytes(fileTotal)}${fileTotal ? ` · ${filePercent.toFixed(1)}%` : ""}</span>`
    : '<span class="progress-file">等待下一媒体文件</span>';
  const commentProgress = Number(progress.comment_processed_count || 0)
    ? `<span class="progress-file">评论 ${progress.comment_processed_count} · 下载 ${progress.comment_downloaded_count} · 失败 ${progress.comment_failed_count}</span>`
    : "";
  return `<div class="progress"><div class="progress-track"><div class="progress-value" style="width:${percent}%"></div></div><span class="progress-text">消息 ${progress.processed_count}/${total} · ${percent}%</span>${commentProgress}${fileProgress}</div>`;
}

function renderRuns(runs) {
  const root = $("#runs");
  if (!runs.length) { root.innerHTML = '<p class="empty">尚无同步记录</p>'; return; }
  root.innerHTML = runs.map((run) => `
    <div class="run">
      <div><div class="run-title">${escapeHtml(run.channel_title || "已删除频道")}</div><div class="run-time">${formatTime(run.started_at)} · ${{ manual: "手动", manual_retry: "手动重试", scheduled: "定时" }[run.trigger] || run.trigger}</div></div>
      <div class="run-stats">${run.status === "queued" ? "已进入队列，等待 worker 开始执行" : `主消息 ${run.processed_count}/${run.total_count ?? "?"} · 评论 ${run.comment_processed_count || 0} · 下载 ${run.downloaded_count} · 失败 ${run.failed_count}`}</div>
      <div class="run-status ${run.status}" title="${escapeHtml(run.error || "")}">${statusDot(run.status)}</div>
    </div>`).join("");
}

function renderFailures(failures) {
  const tbody = $("#failures-body");
  if (!failures.length) { tbody.innerHTML = '<tr><td colspan="6" class="empty">没有待处理的失败下载</td></tr>'; return; }
  tbody.innerHTML = failures.map((failure) => `
    <tr>
      <td><span class="channel-title">${escapeHtml(failure.channel_title)}</span><span class="channel-ref">${escapeHtml(failure.relative_path)}</span></td>
      <td><span class="channel-ref">${failure.telegram_message_id} · ${failure.source_type === "comment" ? "评论" : "频道"}</span></td>
      <td>${failure.media_type === "photo" ? "图片" : "视频"}</td>
      <td>${failure.retry_count} 次<span class="channel-ref">${failure.next_retry_at ? `自动：${formatTime(failure.next_retry_at)}` : "等待手动重试"}</span></td>
      <td title="${escapeHtml(failure.error || "")}"><span class="channel-ref">${escapeHtml(failure.error || "未知错误")}</span></td>
      <td class="actions-column"><div class="row-actions"><button class="row-action" data-failure-action="retry" data-id="${failure.id}" type="button">立即重试</button><button class="row-action danger" data-failure-action="cancel" data-id="${failure.id}" type="button">取消</button></div></td>
    </tr>`).join("");
}

function escapeHtml(value) {
  return String(value || "").replace(/[&<>'"]/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[char]);
}

async function refresh() {
  // Refresh all operational data together to keep the dashboard internally consistent.
  try {
    const [dashboard, channels, telegram, failures] = await Promise.all([
      api("/api/dashboard"), api("/api/channels"), api("/api/telegram/status"), api("/api/failures"),
    ]);
    state.dashboard = dashboard; state.channels = channels; state.telegram = telegram;
    $("#metric-channels").textContent = dashboard.metrics.channels;
    $("#metric-enabled").textContent = `${dashboard.metrics.enabled_channels} 个已启用`;
    $("#metric-media").textContent = dashboard.metrics.completed_media.toLocaleString();
    $("#metric-size").textContent = formatBytes(dashboard.metrics.media_bytes);
    $("#metric-status").textContent = "运行正常";
    $("#metric-substatus").textContent = "API与队列已连接";
    const telegramState = $("#telegram-state");
    const proxyLabel = telegram.proxy_enabled ? ` · ${String(telegram.proxy_scheme || "").toUpperCase()}代理已启用` : " · 直连";
    telegramState.textContent = (telegram.connected ? "Telegram账号已连接" : telegram.session_present ? "已检测到Telegram会话" : telegram.configured ? "Telegram API已保存" : "未连接Telegram API") + proxyLabel;
    telegramState.className = `connection-state ${telegram.connected || telegram.session_present ? "connected" : "error"}`;
    applyTelegramLoginAvailability();
    renderChannels(channels); renderRuns(dashboard.runs); renderFailures(failures);
  } catch (error) {
    $("#metric-status").textContent = "连接异常";
    $("#metric-substatus").textContent = error.message;
    toast(error.message, true);
  }
}

$("#open-channel").addEventListener("click", () => { $("#channel-error").textContent = ""; $("#channel-dialog").showModal(); });
function applyTelegramLoginAvailability() {
  $("#send-code").disabled = state.loginRequestInFlight;
  $("#verify-code").disabled = state.loginVerifyInFlight;
}

$("#open-login").addEventListener("click", () => { $("#login-error").textContent = ""; applyTelegramLoginAvailability(); $("#login-dialog").showModal(); });
$("#refresh").addEventListener("click", refresh);
$("#start-mode").addEventListener("change", (event) => $("#start-date-wrap").classList.toggle("is-hidden", event.target.value !== "date"));

$("#load-available-channels").addEventListener("click", async () => {
  const select = $("#available-channels");
  const button = $("#load-available-channels");
  button.disabled = true;
  try {
    const channels = await api("/api/telegram/channels");
    state.availableChannels = channels;
    select.innerHTML = `<option value="">请选择频道（共 ${channels.length} 个）</option>${channels.map((channel, index) => `<option value="${index}">${escapeHtml(channel.title)} · ${escapeHtml(channel.kind)} · ${escapeHtml(channel.chat_ref)}</option>`).join("")}`;
    select.disabled = false;
    if (!channels.length) toast("当前账号没有可读取的频道或超级群");
  } catch (error) {
    $("#channel-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$("#available-channels").addEventListener("change", (event) => {
  if (event.target.value === "") return;
  const index = Number(event.target.value);
  const channel = state.availableChannels[index];
  if (!Number.isInteger(index) || !channel) return;
  const form = $("#channel-form");
  form.elements.chat_ref.value = channel.chat_ref;
  if (!form.elements.title.value) form.elements.title.value = channel.title;
});

$("#save-channel").addEventListener("click", async () => {
  const form = $("#channel-form"); const values = Object.fromEntries(new FormData(form));
  values.enabled = form.elements.enabled.checked;
  values.sync_comments = form.elements.sync_comments.checked;
  if (!values.folder_name) delete values.folder_name;
  if (values.start_mode !== "date") delete values.start_date;
  try { await api("/api/channels", { method: "POST", body: JSON.stringify(values) }); $("#channel-dialog").close(); form.reset(); toast("频道已创建，点击立即同步即可开始归档"); await refresh(); }
  catch (error) { $("#channel-error").textContent = error.message; }
});

$("#send-code").addEventListener("click", async () => {
  if (state.loginRequestInFlight) return;
  const button = $("#send-code");
  const form = $("#login-form");
  const apiId = Number(form.elements.api_id.value.trim());
  const apiHash = form.elements.api_hash.value.trim();
  const phone = form.elements.phone.value.trim();
  if (!Number.isInteger(apiId) || apiId <= 0) { $("#login-error").textContent = "请先填写有效的 App api_id。"; return; }
  if (!apiHash) { $("#login-error").textContent = "请先填写 App api_hash。"; return; }
  if (!phone) { $("#login-error").textContent = "请先填写包含国家区号的手机号。"; return; }
  state.loginRequestInFlight = true; button.textContent = "发送中..."; applyTelegramLoginAvailability();
  try { const result = await api("/api/telegram/request-code", { method: "POST", body: JSON.stringify({ api_id: apiId, api_hash: apiHash, phone }) }); $("#login-error").textContent = result.delivery || "验证码已发送，请填写后确认连接。"; await refresh(); }
  catch (error) { $("#login-error").textContent = error.message; }
  finally { state.loginRequestInFlight = false; button.textContent = "发送验证码"; applyTelegramLoginAvailability(); }
});

$("#verify-code").addEventListener("click", async () => {
  if (state.loginVerifyInFlight) return;
  const button = $("#verify-code");
  const values = Object.fromEntries(new FormData($("#login-form")));
  if (!values.password) delete values.password;
  state.loginVerifyInFlight = true; button.textContent = "连接中..."; applyTelegramLoginAvailability();
  try { const result = await api("/api/telegram/verify-code", { method: "POST", body: JSON.stringify(values) }); if (!result.connected) throw new Error("账号尚未完成连接"); $("#login-dialog").close(); toast("Telegram账号已连接"); await refresh(); }
  catch (error) { $("#login-error").textContent = error.message; }
  finally { state.loginVerifyInFlight = false; button.textContent = "确认连接"; applyTelegramLoginAvailability(); }
});

$("#channels-body").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]"); if (!button) return;
  const channel = state.channels.find((item) => item.id === button.dataset.id); if (!channel) return;
  try {
    if (button.dataset.action === "start") { const result = await api(`/api/channels/${channel.id}/start`, { method: "POST" }); toast(result.already_running ? "频道正在同步" : result.queued ? "同步任务已进入队列" : "已有任务在队列中"); }
    if (button.dataset.action === "pause") { const result = await api(`/api/channels/${channel.id}/pause`, { method: "POST" }); toast(result.active ? "当前下载批次完成后将暂停" : "频道已暂停"); }
    if (button.dataset.action === "stop") { const result = await api(`/api/channels/${channel.id}/stop`, { method: "POST" }); toast(result.active ? "当前下载批次完成后将停止" : "频道已停止"); }
    if (button.dataset.action === "delete") { if (!window.confirm(`删除“${channel.title}”的配置和同步记录？媒体文件不会自动删除。`)) return; await api(`/api/channels/${channel.id}`, { method: "DELETE" }); toast("频道配置已删除"); }
    await refresh();
  } catch (error) { toast(error.message, true); }
});

$("#failures-body").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-failure-action]"); if (!button) return;
  try {
    if (button.dataset.failureAction === "retry") { const result = await api(`/api/media/${button.dataset.id}/retry`, { method: "POST" }); toast(result.queued ? "失败下载已进入重试队列" : "已有同步任务，失败下载会在该任务中处理"); }
    if (button.dataset.failureAction === "cancel") { if (!window.confirm("取消后，该文件不会再自动重试。")) return; await api(`/api/media/${button.dataset.id}/cancel`, { method: "POST" }); toast("自动重试已取消"); }
    await refresh();
  } catch (error) { toast(error.message, true); }
});

refresh();
window.setInterval(refresh, 5000);
