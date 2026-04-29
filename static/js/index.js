let state = {
  size: "auto",
  quality: "auto",
  model: "gpt-image-2",
  models: [],
  generating: false,
  isAdmin: false,
  progressTimer: null,
  progressStart: 0,
};

const PROGRESS_EST_SECONDS = 50;

init();

async function init() {
  bindNav();
  bindSize();
  bindQuality();
  bindCustomSize();
  bindButtons();
  bindViewer();
  await Promise.all([loadMe(), loadModels(), loadWallet()]);
}

function bindNav() {
  document.querySelectorAll("#tabNav a").forEach((a) => {
    a.addEventListener("click", (e) => {
      e.preventDefault();
      const tab = a.dataset.tab;
      document.querySelectorAll("#tabNav a").forEach((x) => x.classList.remove("active"));
      a.classList.add("active");
      document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
      document.getElementById("tab-" + tab).classList.add("active");
      if (tab === "images") loadHistory();
    });
  });
}

function bindSize() {
  document.querySelectorAll("#sizeGrid .size-card").forEach((card) => {
    card.addEventListener("click", () => {
      document.querySelectorAll("#sizeGrid .size-card").forEach((x) => x.classList.remove("active"));
      card.classList.add("active");
      state.size = card.dataset.size;
      document.getElementById("customW").value = "";
      document.getElementById("customH").value = "";
      document.getElementById("sizeCurrentLabel").textContent =
        state.size === "auto" ? "自动" : state.size;
    });
  });
}

function bindCustomSize() {
  const w = document.getElementById("customW");
  const h = document.getElementById("customH");
  const onChange = () => {
    if (w.value && h.value) {
      state.size = `${w.value}x${h.value}`;
      document.querySelectorAll("#sizeGrid .size-card").forEach((x) => x.classList.remove("active"));
      document.getElementById("sizeCurrentLabel").textContent = state.size;
    }
  };
  w.addEventListener("change", onChange);
  h.addEventListener("change", onChange);
}

function bindQuality() {
  document.querySelectorAll("#qualityRow .seg").forEach((seg) => {
    seg.addEventListener("click", () => {
      document.querySelectorAll("#qualityRow .seg").forEach((x) => x.classList.remove("active"));
      seg.classList.add("active");
      state.quality = seg.dataset.quality;
    });
  });
}

function bindButtons() {
  document.getElementById("logoutBtn").addEventListener("click", logout);
  document.getElementById("generateBtn").addEventListener("click", doGenerate);
  document.getElementById("clearResultBtn").addEventListener("click", () => {
    document.getElementById("resultArea").innerHTML =
      '<div class="result-empty">已清空</div>';
  });
  document.getElementById("inspirationBtn").addEventListener("click", () => {
    const samples = [
      "一只穿着宇航服的橘猫，漂浮在月球表面，背景是地球与星河",
      "蒸汽朋克风格的中国茶馆，黄昏时分，木窗里透出橘色灯光",
      "赛博朋克少女，霓虹反射在湿漉漉的街道上，雨夜",
      "一杯撒了金箔的抹茶冰激凌，特写，4k 商业摄影",
    ];
    document.getElementById("promptInput").value =
      samples[Math.floor(Math.random() * samples.length)];
  });
  document.getElementById("modelSelect").addEventListener("change", (e) => {
    state.model = e.target.value;
  });

  const modal = document.getElementById("topupModal");
  document.getElementById("topupBtn").addEventListener("click", () => {
    modal.style.display = "grid";
  });
  document.getElementById("topupCancel").addEventListener("click", () => {
    modal.style.display = "none";
  });
  document.getElementById("topupConfirm").addEventListener("click", async () => {
    const amount = parseFloat(document.getElementById("topupAmount").value || "0");
    try {
      await api.post("/api/wallet/topup", { amount });
      modal.style.display = "none";
      await loadWallet();
    } catch (err) {
      alert(err.message);
    }
  });
}

function bindViewer() {
  const mask = document.getElementById("viewerModal");
  document.getElementById("viewerClose").addEventListener("click", () => {
    mask.style.display = "none";
  });
  mask.addEventListener("click", (e) => {
    if (e.target === mask) mask.style.display = "none";
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") mask.style.display = "none";
  });
}

function openViewer(url, filename) {
  document.getElementById("viewerImg").src = url;
  document.getElementById("viewerName").textContent = filename || "";
  const dl = document.getElementById("viewerDownload");
  dl.href = url;
  if (filename) dl.setAttribute("download", filename); else dl.removeAttribute("download");
  document.getElementById("viewerModal").style.display = "grid";
}

async function loadMe() {
  try {
    const { user } = await api.get("/api/auth/me");
    if (!user) { location.href = "/login"; return; }
    state.isAdmin = !!user.is_admin;
    document.getElementById("userIdLabel").textContent = "user@" + user.username +
      (user.is_admin ? " · 管理员" : "");
    if (user.is_admin) {
      document.getElementById("adminLink").style.display = "";
    }
  } catch (_) {
    location.href = "/login";
  }
}

async function loadModels() {
  try {
    const data = await api.get("/api/settings/models");
    state.models = data.models;
    const sel = document.getElementById("modelSelect");
    sel.innerHTML = "";
    data.models.forEach((m) => {
      const opt = document.createElement("option");
      opt.value = m.model_name;
      const tag = m.has_api_key ? "" : " (未配置)";
      opt.textContent = m.model_name + tag;
      sel.appendChild(opt);
    });
    state.model = data.models[0] ? data.models[0].model_name : "";
  } catch (err) {
    if (err.status === 401) location.href = "/login";
  }
}

async function loadWallet() {
  try {
    const { balance } = await api.get("/api/wallet");
    document.getElementById("walletBalance").textContent = (balance || 0).toFixed(2);
  } catch (_) {}
}

function startProgress() {
  const wrap = document.getElementById("progressWrap");
  const fill = document.getElementById("progressFill");
  const text = document.getElementById("progressText");
  wrap.style.display = "block";
  fill.style.width = "0%";
  text.textContent = "已加入队列，正在排队…";
  state.progressStart = performance.now();
  if (state.progressTimer) clearInterval(state.progressTimer);
  state.progressTimer = setInterval(() => {
    const elapsed = (performance.now() - state.progressStart) / 1000;
    const ratio = Math.min(1, elapsed / PROGRESS_EST_SECONDS);
    const pct = Math.min(95, ratio * 95);
    fill.style.width = pct.toFixed(1) + "%";
    if (elapsed < 2) {
      text.textContent = "已加入队列，正在排队…";
    } else if (elapsed < PROGRESS_EST_SECONDS) {
      text.textContent = `生成中，预计 ${Math.max(0, Math.ceil(PROGRESS_EST_SECONDS - elapsed))}s 内完成…`;
    } else {
      text.textContent = "模型仍在处理，请耐心等待…";
    }
  }, 200);
}

function endProgress(success) {
  if (state.progressTimer) {
    clearInterval(state.progressTimer);
    state.progressTimer = null;
  }
  const wrap = document.getElementById("progressWrap");
  const fill = document.getElementById("progressFill");
  const text = document.getElementById("progressText");
  if (success) {
    fill.style.width = "100%";
    text.textContent = "生成成功";
    setTimeout(() => { wrap.style.display = "none"; }, 600);
  } else {
    fill.style.width = "0%";
    text.textContent = "已停止";
    setTimeout(() => { wrap.style.display = "none"; }, 800);
  }
}

async function doGenerate() {
  if (state.generating) return;
  const prompt = document.getElementById("promptInput").value.trim();
  if (!prompt) { alert("请输入创意描述"); return; }
  if (!state.model) { alert("请先在设置页配置模型"); return; }
  const n = Math.max(1, Math.min(4, parseInt(document.getElementById("nInput").value || "1", 10)));

  state.generating = true;
  const btn = document.getElementById("generateBtn");
  btn.disabled = true;
  btn.textContent = "生成中...";
  startProgress();

  try {
    const resp = await api.post("/api/generate", {
      model: state.model,
      prompt,
      size: state.size,
      quality: state.quality,
      n,
    });
    endProgress(true);
    renderResult(resp);
  } catch (err) {
    endProgress(false);
    document.getElementById("resultArea").innerHTML =
      `<div class="result-empty" style="color:#dc2626;">生成失败：${escapeHtml(err.message)}</div>`;
  } finally {
    state.generating = false;
    btn.disabled = false;
    btn.textContent = "开始生成";
  }
}

function renderResult(resp) {
  const area = document.getElementById("resultArea");
  const ts = resp.completed_at
    ? new Date(resp.completed_at * 1000).toLocaleString("zh-CN")
    : new Date().toLocaleString("zh-CN");
  const waited = (resp.wait_seconds && resp.wait_seconds > 0.5)
    ? ` · 排队 ${resp.wait_seconds.toFixed(1)}s` : "";
  let html = `
    <div class="result-meta">
      <span>基础生图</span>
      <span class="model">${escapeHtml(resp.model)}</span>
      <span>${ts}${waited}</span>
      <span>${resp.images.length} 张</span>
    </div>`;
  resp.images.forEach((img, i) => {
    html += `<div class="result-image" data-url="${img.url}" data-name="${escapeHtml(img.path)}"><img src="${img.url}" alt="image ${i + 1}" /></div>`;
    html += `<div class="result-actions"><a class="btn btn-block" href="${img.url}" download="${escapeHtml(img.path)}">下载第 ${i + 1} 张</a></div>`;
  });
  area.innerHTML = html;
  area.querySelectorAll(".result-image").forEach((el) => {
    el.addEventListener("click", () => openViewer(el.dataset.url, el.dataset.name));
  });
}

async function loadHistory() {
  try {
    const { items } = await api.get("/api/history");
    const list = document.getElementById("historyList");
    if (!items.length) {
      list.innerHTML = '<div class="placeholder-pane">暂无记录</div>';
      return;
    }
    list.innerHTML = items.map((it) => historyCard(it)).join("");
    list.querySelectorAll("[data-thumb]").forEach((el) => {
      el.addEventListener("click", () => openViewer(el.dataset.thumb, el.dataset.name));
    });
  } catch (err) {
    if (err.status === 401) location.href = "/login";
  }
}

function historyCard(it) {
  const ts = new Date((it.completed_at || it.created_at) * 1000).toLocaleString("zh-CN");
  const status = it.status === "ok" ? "✅ 成功" : "⚠️ " + (it.error || it.status);
  const files = it.files || (it.image_url ? [{ path: "", url: it.image_url }] : []);
  const thumbs = files.map((f) => `
    <div class="thumb" data-thumb="${f.url}" data-name="${escapeHtml(f.path)}">
      <img src="${f.url}" alt="img" />
    </div>
  `).join("");
  return `
    <div class="model-card">
      <div class="head">
        <div>
          <div class="name">${escapeHtml(it.model)}</div>
          <div class="meta">${ts} · ${escapeHtml(it.size || "auto")} · ${escapeHtml(it.quality || "auto")} · ${status}</div>
        </div>
      </div>
      <div style="font-size:13px; color:#374151; margin-bottom:10px;">${escapeHtml(it.prompt)}</div>
      <div class="thumb-row">${thumbs}</div>
    </div>
  `;
}

function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
  }[c]));
}
