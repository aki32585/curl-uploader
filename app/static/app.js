"use strict";

const byId = (id) => document.getElementById(id);
const dateFormat = new Intl.DateTimeFormat("ja-JP", { dateStyle: "short", timeStyle: "short" });
const numberFormat = new Intl.NumberFormat("ja-JP", { maximumFractionDigits: 1 });
const pageSize = 25;
const state = { token: "", query: "", offset: 0, files: [], requestNumber: 0 };
const settingsKeys = [
  "retention_hours", "cleanup_interval_minutes", "max_file_size_mb", "max_storage_gb",
];

function bytes(value) {
  if (value < 1024) return `${value} B`;
  const units = ["KiB", "MiB", "GiB", "TiB"];
  let unit = -1;
  do {
    value /= 1024;
    unit += 1;
  } while (value >= 1024 && unit < units.length - 1);
  return `${numberFormat.format(value)} ${units[unit]}`;
}

function remaining(value) {
  const minutes = Math.ceil((new Date(value) - Date.now()) / 60000);
  if (minutes <= 0) return "期限切れ";
  if (minutes < 60) return `${minutes}分`;
  const hours = Math.floor(minutes / 60);
  return `${hours}時間${minutes % 60}分`;
}

function notice(id, message, error = false) {
  const node = byId(id);
  node.classList.toggle("error", error);
  if (node.textContent !== message) node.textContent = message;
}

async function api(path, { method = "GET", payload, token } = {}) {
  const headers = { Accept: "application/json" };
  if (payload !== undefined) headers["Content-Type"] = "application/json";
  if (token) headers.Authorization = `Bearer ${token}`;
  let response;
  try {
    response = await fetch(path, {
      method, headers, body: JSON.stringify(payload), signal: AbortSignal.timeout(15000),
    });
  } catch {
    throw new Error("サーバーとの通信に失敗しました。接続を確認してください。");
  }
  if (response.status === 204) return null;
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(body?.detail ?? `サーバーがエラーを返しました。HTTP ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return body;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function detail(label, value) {
  const block = element("dl");
  const text = element("dd", value);
  block.append(element("dt", label), text);
  return block;
}

function renderFiles() {
  const rows = document.createDocumentFragment();
  for (const file of state.files) {
    const row = element("li", undefined, "file-grid file-row");
    row.append(
      element("span", file.filename, "file-name"),
      detail("サイズ", bytes(file.size)),
      detail("アップロード日時", dateFormat.format(new Date(file.uploaded_at))),
    );
    const expiry = detail("残り保存時間", remaining(file.expires_at));
    expiry.lastChild.dataset.expires = file.expires_at;
    row.append(expiry);
    const actions = element("div", undefined, "row-actions");
    const download = element("a", "ダウンロード", "button");
    download.href = `/api/files/${encodeURIComponent(file.id)}`;
    download.setAttribute("aria-label", `${file.filename}をダウンロード`);
    actions.append(download);
    if (state.token) {
      const remove = element("button", "削除", "danger");
      remove.type = "button";
      remove.setAttribute("aria-label", `${file.filename}を削除`);
      remove.addEventListener("click", () => deleteFile(file, remove));
      actions.append(remove);
    }
    row.append(actions);
    rows.append(row);
  }
  byId("file-items").replaceChildren(rows);
  byId("file-headings").hidden = state.files.length === 0;
}

async function loadFiles() {
  const requestNumber = ++state.requestNumber;
  const [sort, order] = byId("file-sort").value.split(":");
  const params = new URLSearchParams({
    q: state.query, sort, order, offset: state.offset, limit: pageSize,
  });
  notice("file-status", "ファイル一覧を読み込み中…");
  byId("previous").disabled = true;
  byId("next").disabled = true;
  try {
    const result = await api(`/api/files?${params}`);
    if (requestNumber !== state.requestNumber) return;
    if (state.offset > 0 && state.offset >= result.total) {
      state.offset = Math.max(0, Math.floor((result.total - 1) / pageSize) * pageSize);
      return loadFiles();
    }
    state.files = result.items;
    renderFiles();
    const { items, total } = result;
    const empty = state.query ? "検索条件に一致するファイルはありません。" : "共有ファイルはまだありません。";
    notice("file-status", total ? `${total}件中 ${state.offset + 1}〜${state.offset + items.length}件` : empty);
    byId("pages").hidden = total <= pageSize;
    byId("previous").disabled = state.offset === 0;
    byId("next").disabled = state.offset + items.length >= total;
  } catch (error) {
    if (requestNumber !== state.requestNumber) return;
    state.files = [];
    renderFiles();
    byId("pages").hidden = true;
    notice("file-status", `${error.message}「一覧を更新」で再試行できます。`, true);
  }
}

async function loadStatus() {
  try {
    const result = await api("/api/status");
    const usage = `${bytes(result.stored_bytes)} / ${bytes(result.max_storage_bytes)}`;
    notice("storage-usage", usage);
    const meter = byId("storage-meter");
    meter.max = result.max_storage_bytes;
    meter.value = result.stored_bytes;
    meter.hidden = false;
    byId("retention").textContent = `${result.retention_hours}時間`;
    byId("file-limit").textContent = bytes(result.max_file_size_bytes);
  } catch (error) {
    notice("storage-usage", error.message, true);
    byId("storage-meter").hidden = true;
    byId("retention").textContent = "—";
    byId("file-limit").textContent = "—";
  }
}

async function deleteFile(file, button) {
  if (!window.confirm(`「${file.filename}」を削除します。この操作は取り消せません。`)) return;
  button.disabled = true;
  try {
    await api(`/api/files/${encodeURIComponent(file.id)}`, { method: "DELETE", token: state.token });
    await loadFiles();
    if (document.activeElement === document.body) byId("files-heading").focus();
    notice("file-status", `「${file.filename}」を削除しました。${byId("file-status").textContent}`);
    void loadStatus();
  } catch (error) {
    if (error.status === 401) setToken("");
    if (error.status === 404) await loadFiles();
    if (!button.isConnected && document.activeElement === document.body) byId("files-heading").focus();
    notice("file-status", error.message, true);
  } finally {
    button.disabled = false;
  }
}

byId("file-search").addEventListener("submit", (event) => {
  event.preventDefault();
  state.query = byId("file-query").value.trim();
  state.offset = 0;
  void loadFiles();
});
byId("file-sort").addEventListener("change", () => {
  state.offset = 0;
  void loadFiles();
});
byId("refresh").addEventListener("click", () => {
  void loadFiles();
  void loadStatus();
});
async function changePage(delta) {
  state.offset += delta * pageSize;
  await loadFiles();
  if (document.activeElement === document.body || byId("pages").contains(document.activeElement)) {
    byId("files-heading").focus();
  }
}
byId("previous").addEventListener("click", () => void changePage(-1));
byId("next").addEventListener("click", () => void changePage(1));

function sendUpload(file, progress, status) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open("POST", "/api/upload");
    request.setRequestHeader("Accept", "application/json");
    request.responseType = "json";
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) {
        progress.value = Math.round(event.loaded / event.total * 100);
        status.textContent = `転送中：${progress.value}%`;
      }
    };
    request.upload.onload = () => { status.textContent = "サーバーで保存中…"; };
    request.onload = () => {
      if (request.status === 201) resolve();
      else reject(new Error(request.response?.detail ?? `アップロードに失敗しました。HTTP ${request.status}`));
    };
    request.onerror = () => reject(new Error("通信が中断されました。接続を確認してから再試行してください。"));
    const data = new FormData();
    data.append("file", file);
    request.send(data);
  });
}

let uploading = false;
async function uploadFiles(files) {
  if (files.length === 0) return;
  if (uploading) {
    notice("upload-summary", "別のファイルを転送中です。完了後に追加してください。", true);
    return;
  }
  uploading = true;
  byId("upload-results").hidden = false;
  const choose = byId("choose-files");
  choose.disabled = true;
  const transfers = byId("transfer-items");
  transfers.replaceChildren();
  let succeeded = 0;
  try {
    for (const [index, file] of Array.from(files).entries()) {
      notice("upload-summary", `${files.length}件中 ${index + 1}件目をアップロードしています。`);
      const item = element("li");
      const progress = element("progress");
      progress.max = 100;
      progress.setAttribute("aria-label", `${file.name}のアップロード進捗`);
      const status = element("p", "転送中…");
      item.append(element("strong", file.name), progress, status);
      transfers.append(item);
      try {
        await sendUpload(file, progress, status);
        status.textContent = "アップロード完了";
        succeeded += 1;
      } catch (error) {
        status.className = "error";
        status.textContent = error.message;
      } finally {
        progress.remove();
      }
    }
    const failed = files.length - succeeded;
    notice("upload-summary", `${succeeded}件をアップロードしました。${failed ? ` ${failed}件は失敗しました。` : ""}`, failed > 0);
    void loadStatus();
    if (succeeded) {
      state.offset = 0;
      void loadFiles();
    }
  } finally {
    uploading = false;
    choose.disabled = false;
  }
}

const picker = byId("file-picker");
byId("choose-files").addEventListener("click", () => picker.click());
picker.addEventListener("change", () => {
  void uploadFiles(Array.from(picker.files));
  picker.value = "";
});

const drop = byId("drop-zone");
window.addEventListener("dragover", (event) => {
  if (event.dataTransfer.types.includes("Files")) event.preventDefault();
});
window.addEventListener("drop", (event) => {
  if (event.dataTransfer.types.includes("Files")) event.preventDefault();
});
drop.addEventListener("dragover", (event) => {
  if (event.dataTransfer.types.includes("Files")) {
    drop.classList.add("dragging");
    event.dataTransfer.dropEffect = "copy";
  }
});
drop.addEventListener("dragleave", (event) => {
  if (!drop.contains(event.relatedTarget)) drop.classList.remove("dragging");
});
drop.addEventListener("drop", (event) => {
  drop.classList.remove("dragging");
  void uploadFiles(Array.from(event.dataTransfer.files));
});

const admin = byId("admin-dialog");
const tokenInput = byId("admin-token");
let busy = false;
let currentSettings;

function setBusy(value) {
  busy = value;
  admin.querySelectorAll("button").forEach((button) => { button.disabled = value; });
}

function setToken(token) {
  const changed = state.token !== token;
  state.token = token;
  byId("admin-login").hidden = Boolean(token);
  byId("settings").hidden = !token;
  if (changed) renderFiles();
}

function fillSettings(data) {
  currentSettings = data;
  for (const key of settingsKeys) byId(key).value = data[key];
}

byId("admin-open").addEventListener("click", async () => {
  notice("admin-status", "");
  admin.showModal();
  if (!state.token) {
    tokenInput.focus();
    return;
  }
  setBusy(true);
  try {
    fillSettings(await api("/api/settings", { token: state.token }));
  } catch (error) {
    if (error.status === 401) setToken("");
    notice("admin-status", error.message, true);
  } finally {
    setBusy(false);
    byId(state.token ? "retention_hours" : "admin-token").focus();
  }
});
admin.addEventListener("cancel", (event) => {
  if (busy) event.preventDefault();
});
admin.addEventListener("close", () => {
  tokenInput.value = "";
  byId("admin-open").focus();
});
byId("admin-login").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy) return;
  const token = tokenInput.value.trim();
  setBusy(true);
  notice("admin-status", "認証しています…");
  try {
    const data = await api("/api/settings", { token });
    tokenInput.value = "";
    setToken(token);
    fillSettings(data);
    notice("admin-status", "管理者として認証しました。ファイル一覧から削除できます。");
    byId("retention_hours").focus();
  } catch (error) {
    notice("admin-status", error.message, true);
    tokenInput.focus();
  } finally {
    setBusy(false);
  }
});
byId("admin-logout").addEventListener("click", () => {
  setToken("");
  notice("admin-status", "管理者認証を解除しました。");
  tokenInput.focus();
});
byId("settings").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy) return;
  const values = Object.fromEntries(settingsKeys.map((key) => [key, byId(key).valueAsNumber]));
  if (values.retention_hours < currentSettings.retention_hours &&
      !window.confirm("保存期間を短くすると、既存ファイルも新しい期限に従って削除されます。変更を保存しますか？")) return;
  setBusy(true);
  notice("admin-status", "設定を保存しています…");
  try {
    fillSettings(await api("/api/settings", { method: "PUT", token: state.token, payload: values }));
    notice("admin-status", "設定を保存しました。");
    await Promise.all([loadFiles(), loadStatus()]);
  } catch (error) {
    if (error.status === 401) {
      setToken("");
      tokenInput.focus();
    }
    notice("admin-status", error.message, true);
  } finally {
    setBusy(false);
  }
});

byId("curl-example").textContent = `curl -T file.bin '${location.origin}'`;
void loadFiles();
void loadStatus();
setInterval(() => {
  let expired = false;
  for (const cell of document.querySelectorAll("[data-expires]")) {
    cell.textContent = remaining(cell.dataset.expires);
    expired ||= cell.textContent === "期限切れ";
  }
  if (expired) void loadFiles();
  void loadStatus();
}, 30000);
