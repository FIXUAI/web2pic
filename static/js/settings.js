document.getElementById("logoutBtn").addEventListener("click", logout);

let currentModels = [];

async function load() {
  try {
    const data = await api.get("/api/settings/models");
    currentModels = data.models;
    render();
  } catch (err) {
    if (err.status === 401) { location.href = "/login"; return; }
    flash(err.message);
  }
}

function render() {
  const list = document.getElementById("modelList");
  list.innerHTML = "";
  currentModels.forEach((m, idx) => {
    const card = document.createElement("div");
    card.className = "model-card";
    const typeLabel = m.endpoint_type === "image-generation" ? "图像生成端点" : "Chat 协议";
    const placeholder = m.has_api_key ? `保留原 Key（${m.api_key_masked}）` : "请输入 API Key";
    card.innerHTML = `
      <div class="head">
        <div>
          <div class="name">${m.model_name}</div>
          <div class="meta">${m.has_api_key ? "已配置 · " + m.api_key_masked : "未配置"}</div>
        </div>
        <span class="badge">${typeLabel}</span>
      </div>
      <div class="row">
        <div class="field">
          <label>Base URL</label>
          <input type="text" data-idx="${idx}" data-field="base_url" value="${escapeHtml(m.base_url)}" placeholder="https://example.com" />
        </div>
        <div class="field">
          <label>API Key</label>
          <input type="password" data-idx="${idx}" data-field="api_key" placeholder="${escapeHtml(placeholder)}" />
        </div>
        <button class="btn btn-primary" data-save="${idx}">保存</button>
      </div>
    `;
    list.appendChild(card);
  });
  list.querySelectorAll("button[data-save]").forEach((btn) => {
    btn.addEventListener("click", () => save(parseInt(btn.dataset.save, 10)));
  });
}

async function save(idx) {
  const m = currentModels[idx];
  const card = document.querySelectorAll(".model-card")[idx];
  const baseUrl = card.querySelector('input[data-field="base_url"]').value.trim();
  const apiKey = card.querySelector('input[data-field="api_key"]').value;
  if (!baseUrl) { flash("Base URL 不能为空"); return; }
  try {
    await api.post("/api/settings/models", {
      model_name: m.model_name,
      base_url: baseUrl,
      api_key: apiKey,
      keep_api_key: !apiKey && m.has_api_key,
    });
    flash(`${m.model_name} 已保存`, true);
    await load();
  } catch (err) {
    flash(err.message);
  }
}

function escapeHtml(s) {
  return String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;",
  }[c]));
}

// 修改密码
const changePwBtn = document.getElementById("changePwBtn");
if (changePwBtn) {
  changePwBtn.addEventListener("click", async () => {
    const oldPw = document.getElementById("oldPassword").value;
    const newPw = document.getElementById("newPassword").value;
    const confirmPw = document.getElementById("confirmPassword").value;
    if (!oldPw) { flash("请输入原密码"); return; }
    if (newPw.length < 6) { flash("新密码至少 6 位"); return; }
    if (newPw !== confirmPw) { flash("两次输入的新密码不一致"); return; }
    try {
      const res = await api.post("/api/auth/change-password", {
        old_password: oldPw,
        new_password: newPw,
      });
      flash(res.message || "密码已修改", true);
      document.getElementById("oldPassword").value = "";
      document.getElementById("newPassword").value = "";
      document.getElementById("confirmPassword").value = "";
    } catch (err) {
      flash(err.message);
    }
  });
}

load();
