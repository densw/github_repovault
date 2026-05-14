const toast = document.querySelector("#toast");

function showToast(message) {
  if (!toast) return;
  toast.textContent = message;
  toast.hidden = false;
  window.setTimeout(() => {
    toast.hidden = true;
  }, 3500);
}

function setBusy(control, busyText = "处理中...") {
  if (!control) return () => {};
  const originalText = control.textContent;
  control.disabled = true;
  control.textContent = busyText;
  return () => {
    control.disabled = false;
    control.textContent = originalText;
  };
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(body.detail || `请求失败：${response.status}`);
  }
  return body;
}

function splitLinks(value) {
  return value
    .replaceAll(",", "\n")
    .split(/\s+/)
    .map((item) => item.trim())
    .filter((item) => /^https?:\/\//i.test(item));
}

function updateLinkMeter() {
  const textarea = document.querySelector("#urls");
  const meter = document.querySelector("#link-meter");
  if (!textarea || !meter) return;
  const count = new Set(splitLinks(textarea.value)).size;
  meter.textContent = `检测到 ${count} 个链接`;
}

function autosizeTextarea(textarea) {
  textarea.style.height = "auto";
  textarea.style.height = `${Math.min(Math.max(textarea.scrollHeight, 168), 420)}px`;
}

const urlsInput = document.querySelector("#urls");
urlsInput?.addEventListener("input", () => {
  autosizeTextarea(urlsInput);
  updateLinkMeter();
});
if (urlsInput) {
  autosizeTextarea(urlsInput);
  updateLinkMeter();
}

document.querySelector("#paste-links")?.addEventListener("click", async () => {
  try {
    const text = await navigator.clipboard.readText();
    if (!urlsInput) return;
    urlsInput.value = [urlsInput.value.trim(), text.trim()].filter(Boolean).join("\n");
    autosizeTextarea(urlsInput);
    updateLinkMeter();
    showToast("已粘贴剪贴板内容");
  } catch (error) {
    showToast("浏览器没有开放剪贴板读取权限");
  }
});

document.querySelector("#clear-links")?.addEventListener("click", () => {
  if (!urlsInput) return;
  urlsInput.value = "";
  autosizeTextarea(urlsInput);
  updateLinkMeter();
});

document.querySelector("#filter-form")?.addEventListener("input", (event) => {
  if (event.target.tagName !== "INPUT") return;
  window.clearTimeout(event.currentTarget.dataset.timer);
  event.currentTarget.dataset.timer = window.setTimeout(() => {
    event.currentTarget.requestSubmit();
  }, 450);
});

document.querySelector("#filter-form")?.addEventListener("change", (event) => {
  if (event.target.tagName === "SELECT") {
    event.currentTarget.requestSubmit();
  }
});

document.querySelector("#link-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submitButton = event.currentTarget.querySelector("button[type='submit']");
  const release = setBusy(submitButton, "正在分类...");
  const urls = new FormData(event.currentTarget).get("urls");
  try {
    const payload = await requestJson("/api/links", {
      method: "POST",
      body: JSON.stringify({ urls }),
    });
    const added = payload.added_count ?? payload.items.length;
    const skipped = payload.skipped_count ?? 0;
    showToast(`已新增 ${added} 条，跳过重复 ${skipped} 条`);
    window.location.reload();
  } catch (error) {
    release();
    showToast(error.message);
  }
});

function importLimit() {
  const input = document.querySelector("#import-limit");
  const value = Number(input?.value || 100);
  return Math.max(1, Math.min(value || 100, 500));
}

function importSummary(payload) {
  const discovered = payload.discovered_count ?? 0;
  const added = payload.added_count ?? 0;
  const skipped = payload.skipped_count ?? 0;
  const failed = payload.failed_count ?? 0;
  const errors = (payload.errors?.length || failed) ? `，失败 ${Math.max(payload.errors?.length || 0, failed)} 个` : "";
  return `发现 ${discovered} 个仓库，新增 ${added} 条，跳过 ${skipped} 条${errors}`;
}

function showImportProgress(job) {
  const progress = document.querySelector("#import-progress");
  const fill = document.querySelector("#import-progress-fill");
  const text = document.querySelector("#import-progress-text");
  if (!progress || !fill || !text) return;
  const total = job.total || job.discovered_count || 0;
  const completed = job.completed || 0;
  const percent = total ? Math.min(100, Math.round((completed / total) * 100)) : job.status === "completed" ? 100 : 8;
  const current = job.current_title || job.current_url || "";
  progress.hidden = false;
  fill.style.width = `${percent}%`;
  if (job.status === "running") {
    text.textContent = total
      ? `导入中 ${completed}/${total}${current ? `：${current}` : ""}`
      : "正在扫描可导入仓库";
    return;
  }
  text.textContent = importSummary(job);
}

async function pollImportJob(jobId, release) {
  try {
    const job = await requestJson(`/api/import/jobs/${jobId}`);
    showImportProgress(job);
    if (job.status === "running") {
      window.setTimeout(() => pollImportJob(jobId, release), 1200);
      return;
    }
    showToast(importSummary(job));
    release();
    window.setTimeout(() => window.location.reload(), 900);
  } catch (error) {
    showToast(error.message);
    release();
  }
}

function handleImportResponse(payload, release) {
  if (payload.job_id) {
    showImportProgress(payload);
    pollImportJob(payload.job_id, release);
    return;
  }
  showToast(importSummary(payload));
  release();
  window.setTimeout(() => window.location.reload(), 900);
}

document.querySelector("#import-browser-history")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "扫描中...");
  try {
    const payload = await requestJson("/api/import/browser-history", {
      method: "POST",
      body: JSON.stringify({ limit: importLimit() }),
    });
    handleImportResponse(payload, release);
  } catch (error) {
    showToast(error.message);
    release();
  }
});

document.querySelector("#import-github-account")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "读取中...");
  try {
    const payload = await requestJson("/api/import/github", {
      method: "POST",
      body: JSON.stringify({
        limit: importLimit(),
        starred: document.querySelector("#import-starred")?.checked ?? true,
        forks: document.querySelector("#import-forks")?.checked ?? true,
        watching: document.querySelector("#import-watching")?.checked ?? true,
      }),
    });
    handleImportResponse(payload, release);
  } catch (error) {
    showToast(error.message);
    release();
  }
});

document.querySelector("#item-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const release = setBusy(form.querySelector("button[type='submit']"), "正在保存...");
  const data = Object.fromEntries(new FormData(form).entries());
  try {
    await requestJson(`/api/items/${form.dataset.itemId}`, {
      method: "PATCH",
      body: JSON.stringify(data),
    });
    showToast("已保存");
    window.location.reload();
  } catch (error) {
    release();
    showToast(error.message);
  }
});

document.querySelectorAll("[data-trash-item]").forEach((control) => {
  control.addEventListener("click", async (event) => {
    if (!window.confirm("移入垃圾桶？主列表会隐藏它，之后可以在垃圾桶恢复。")) return;
    const release = setBusy(event.currentTarget, "正在删除...");
    try {
      await requestJson(`/api/items/${event.currentTarget.dataset.trashItem}`, { method: "DELETE" });
      showToast("已移入垃圾桶");
      window.location.href = "/";
    } catch (error) {
      release();
      showToast(error.message);
    }
  });
});

document.querySelectorAll("[data-restore-item]").forEach((control) => {
  control.addEventListener("click", async (event) => {
    const release = setBusy(event.currentTarget, "正在恢复...");
    try {
      await requestJson(`/api/items/${event.currentTarget.dataset.restoreItem}/restore`, { method: "POST" });
      showToast("已恢复");
      window.location.href = "/";
    } catch (error) {
      release();
      showToast(error.message);
    }
  });
});

document.querySelectorAll("[data-delete-forever]").forEach((control) => {
  control.addEventListener("click", async (event) => {
    if (!window.confirm("永久删除这条记录？这个操作不会删除 vault 或 repos 里的本地文件。")) return;
    const release = setBusy(event.currentTarget, "正在删除...");
    try {
      await requestJson(`/api/items/${event.currentTarget.dataset.deleteForever}/permanent`, { method: "DELETE" });
      showToast("记录已永久删除");
      window.location.href = "/trash";
    } catch (error) {
      release();
      showToast(error.message);
    }
  });
});

document.querySelector("[data-reclassify]")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "正在分类...");
  try {
    await requestJson(`/api/items/${event.currentTarget.dataset.reclassify}/reclassify`, { method: "POST" });
    showToast("已重新分类");
    window.location.reload();
  } catch (error) {
    release();
    showToast(error.message);
  }
});

document.querySelector("[data-git-update]")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "正在更新...");
  try {
    const payload = await requestJson(`/api/git/update/${event.currentTarget.dataset.gitUpdate}`, { method: "POST" });
    showToast(payload.result.status);
    window.location.reload();
  } catch (error) {
    release();
    showToast(error.message);
  }
});

document.querySelector("#update-all")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "更新中...");
  try {
    const payload = await requestJson("/api/git/update-all", { method: "POST" });
    showToast(`Git 更新完成：${payload.total} 个项目`);
  } catch (error) {
    showToast(error.message);
  } finally {
    release();
  }
});

document.querySelector("#sync-readmes")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "同步中...");
  try {
    const payload = await requestJson("/api/readme/backfill", { method: "POST" });
    if (payload.job_id) {
      showReadmeJobProgress(payload);
      pollReadmeBackfillJob(payload.job_id, release);
      return;
    }
    showToast(`README 同步完成：${payload.updated}/${payload.total}`);
    window.location.reload();
  } catch (error) {
    showToast(error.message);
    release();
  }
});

function showReadmeJobProgress(job) {
  const total = job.total || 0;
  const done = job.completed || 0;
  const chunk =
    job.current_chunk && job.total_chunks
      ? `，翻译块 ${job.current_chunk}/${job.total_chunks}`
      : "";
  const current = job.current_title ? `，正在处理：${job.current_title}${chunk}` : "";
  if (job.status === "completed") {
    showToast(`README 同步完成：${job.updated}/${total}，失败 ${job.failed}`);
    return;
  }
  if (job.status === "failed") {
    showToast(`README 同步中断：${job.error || "未知错误"}`);
    return;
  }
  showToast(`README 同步中：${done}/${total}${current}`);
}

async function pollReadmeBackfillJob(jobId, release) {
  try {
    const job = await requestJson(`/api/readme/jobs/${jobId}`);
    showReadmeJobProgress(job);
    if (job.status === "running") {
      window.setTimeout(() => pollReadmeBackfillJob(jobId, release), 1500);
      return;
    }
    release();
    window.setTimeout(() => window.location.reload(), 800);
  } catch (error) {
    release();
    showToast(error.message);
  }
}

function renderGitHubStatus(payload) {
  const panel = document.querySelector("#github-status");
  if (!panel) return;
  const status = payload.status || {};
  const github = payload.github || {};
  const rate = status.rate || {};
  const rateText = rate.remaining && rate.limit ? `${rate.remaining}/${rate.limit}` : "未知";
  const userText = status.user ? `@${status.user}` : github.token === "configured" ? "已配置" : "未登录";
  const tokenText = github.token === "configured" ? "已保存（明文隐藏）" : "未保存";
  const oauthText = github.oauth_client === "configured" ? "已配置" : "未配置";
  panel.innerHTML = `
    <span>Token: ${tokenText}</span>
    <span>OAuth App: ${oauthText}</span>
    <span>GitHub: ${userText}</span>
    <span>Rate: ${rateText}</span>
  `;
}

async function refreshGitHubStatus() {
  if (!document.querySelector("#github-status")) return;
  try {
    renderGitHubStatus(await requestJson("/api/github/status"));
  } catch (error) {
    const panel = document.querySelector("#github-status");
    if (panel) {
      panel.innerHTML = `<span>GitHub: 检测失败</span><span>${error.message}</span>`;
    }
  }
}

refreshGitHubStatus();

document.querySelector("#github-token-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const release = setBusy(form.querySelector("button[type='submit']"), "正在保存...");
  const token = new FormData(form).get("token");
  try {
    await requestJson("/api/github/token", {
      method: "POST",
      body: JSON.stringify({ token }),
    });
    form.reset();
    showToast("GitHub Token 已保存");
    await refreshGitHubStatus();
  } catch (error) {
    showToast(error.message);
  } finally {
    release();
  }
});

document.querySelector("#github-logout")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "正在退出...");
  try {
    await requestJson("/api/github/token", { method: "DELETE" });
    showToast("GitHub Token 已清除");
    await refreshGitHubStatus();
  } catch (error) {
    showToast(error.message);
  } finally {
    release();
  }
});

let githubDeviceTimer = null;

function scheduleGitHubDevicePoll(deviceCode, intervalSeconds) {
  window.clearTimeout(githubDeviceTimer);
  githubDeviceTimer = window.setTimeout(async () => {
    const hint = document.querySelector("#github-device-hint");
    try {
      const payload = await requestJson("/api/github/device/poll", {
        method: "POST",
        body: JSON.stringify({ device_code: deviceCode }),
      });
      if (payload.authenticated) {
        if (hint) hint.textContent = "授权完成，Token 已保存到 .env，明文不会展示";
        showToast("GitHub 登录成功，Token 已保存");
        await refreshGitHubStatus();
        return;
      }
      if (payload.error === "authorization_pending") {
        if (hint) hint.textContent = "等待授权";
        scheduleGitHubDevicePoll(deviceCode, payload.interval || intervalSeconds);
        return;
      }
      if (payload.error === "slow_down") {
        const nextInterval = payload.interval || intervalSeconds + 5;
        if (hint) hint.textContent = `轮询放慢到 ${nextInterval}s`;
        scheduleGitHubDevicePoll(deviceCode, nextInterval);
        return;
      }
      throw new Error(payload.error_description || payload.error || "GitHub 授权失败");
    } catch (error) {
      if (hint) hint.textContent = error.message;
      showToast(error.message);
    }
  }, Math.max(intervalSeconds || 5, 1) * 1000);
}

document.querySelector("#github-device-start")?.addEventListener("click", async (event) => {
  const release = setBusy(event.currentTarget, "正在请求...");
  const panel = document.querySelector("#github-device-panel");
  const code = document.querySelector("#github-device-code");
  const link = document.querySelector("#github-device-link");
  const hint = document.querySelector("#github-device-hint");
  const copy = document.querySelector("#github-device-copy");
  try {
    const payload = await requestJson("/api/github/device/start", { method: "POST" });
    if (!payload.user_code || !payload.device_code || !(payload.verification_uri || payload.verification_uri_complete)) {
      throw new Error("GitHub 没有返回授权码，请检查 OAuth Client ID 和 Device Flow 设置");
    }
    const authUrl = payload.verification_uri_complete || payload.verification_uri;
    if (panel) panel.hidden = false;
    if (code) code.textContent = payload.user_code;
    if (copy) {
      copy.dataset.code = payload.user_code;
      copy.hidden = false;
    }
    if (hint) hint.textContent = "请在 GitHub Device Activation 页面输入上面的授权码";
    if (link) {
      link.href = authUrl;
      link.hidden = false;
    }
    window.open(authUrl, "_blank", "noreferrer");
    scheduleGitHubDevicePoll(payload.device_code, payload.interval || 5);
  } catch (error) {
    showToast(error.message);
  } finally {
    release();
  }
});

document.querySelector("#github-device-copy")?.addEventListener("click", async (event) => {
  const code = event.currentTarget.dataset.code || document.querySelector("#github-device-code")?.textContent || "";
  if (!code) {
    showToast("还没有生成授权码");
    return;
  }
  try {
    await navigator.clipboard.writeText(code);
    showToast("授权码已复制");
  } catch (error) {
    showToast(`授权码：${code}`);
  }
});

document.querySelector("#settings-form")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const release = setBusy(event.currentTarget.querySelector("button[type='submit']"), "正在保存...");
  const data = Object.fromEntries(new FormData(event.currentTarget).entries());
  data.request_timeout_seconds = Number(data.request_timeout_seconds || 25);
  data.classification_max_attempts = Number(data.classification_max_attempts || 3);
  data.classification_min_confidence = Number(data.classification_min_confidence || 0.55);
  data.local_translation_n_ctx = Number(data.local_translation_n_ctx || 8192);
  data.local_translation_n_threads = Number(data.local_translation_n_threads || 0);
  data.local_translation_max_tokens = Number(data.local_translation_max_tokens || 4096);
  try {
    await requestJson("/api/settings", {
      method: "PUT",
      body: JSON.stringify(data),
    });
    showToast("设置已保存");
    window.location.reload();
  } catch (error) {
    release();
    showToast(error.message);
  }
});
