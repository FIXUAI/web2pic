document.getElementById("logoutBtn").addEventListener("click", logout);
document.getElementById("applyFilter").addEventListener("click", loadGenerations);
document.getElementById("resetFilter").addEventListener("click", function() {
  document.getElementById("filterUser").value = "";
  document.getElementById("filterFrom").value = "";
  document.getElementById("filterTo").value = "";
  document.getElementById("filterLimit").value = "200";
  loadGenerations();
});
document.getElementById("uploadUpgradeBtn").addEventListener("click", uploadUpgrade);
bindViewer();
loadAll();

async function loadAll() {
  await loadUsers();
  await Promise.all([loadUpgrades(), loadGenerations()]);
}

async function loadUsers() {
  try {
    var users = (await api.get("/api/admin/users")).users;
    var wrap = document.getElementById("userTableWrap");
    var rows = users.map(function(u) {
      var actions = u.is_admin ? "-" :
        '<button class="btn btn-sm" data-toggle-disable="' + u.id + '">' + (u.disabled ? "启用" : "禁用") + "</button> " +
        '<button class="btn btn-sm" data-reset-pw="' + u.id + '" data-username="' + escapeHtml(u.username) + '">重置密码</button> ' +
        '<button class="btn btn-sm btn-danger" data-delete-user="' + u.id + '" data-username="' + escapeHtml(u.username) + '">删除</button>';
      var statusHtml = u.disabled ? '<span style="color:#ef4444;">已禁用</span>' : '<span style="color:#22c55e;">正常</span>';
      var roleHtml = u.is_admin ? '<span class="badge">管理员</span>' : "普通用户";
      return "<tr><td>" + u.id + "</td><td>" + escapeHtml(u.username) + "</td><td>" + roleHtml +
        "</td><td>" + statusHtml + "</td><td>" + (u.wallet_balance || 0).toFixed(2) +
        "</td><td>" + new Date(u.created_at * 1000).toLocaleString("zh-CN") +
        "</td><td>" + u.generation_count + '</td><td class="action-cell">' + actions + "</td></tr>";
    }).join("");
    wrap.innerHTML = '<div class="table-scroll"><table class="user-table"><thead><tr>' +
      "<th>ID</th><th>用户名</th><th>角色</th><th>状态</th><th>钱包</th><th>注册时间</th><th>生成</th><th>操作</th>" +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>";
    bindUserActions(wrap);
    var sel = document.getElementById("filterUser");
    sel.innerHTML = '<option value="">全部用户</option>' + users.map(function(u) {
      return '<option value="' + u.id + '">' + escapeHtml(u.username) + " (#" + u.id + ")</option>";
    }).join("");
  } catch (err) { handleAdminError(err); }
}

function bindUserActions(wrap) {
  wrap.querySelectorAll("[data-toggle-disable]").forEach(function(btn) {
    btn.addEventListener("click", async function() {
      try {
        var res = await api.post("/api/admin/users/" + btn.dataset.toggleDisable + "/toggle-disable", {});
        flash(res.disabled ? "用户已禁用" : "用户已启用", true);
        await loadUsers();
      } catch (err) { handleAdminError(err); }
    });
  });
  wrap.querySelectorAll("[data-reset-pw]").forEach(function(btn) {
    btn.addEventListener("click", async function() {
      var pw = prompt("为用户 " + btn.dataset.username + " 设置新密码（至少6位）：");
      if (!pw) return;
      if (pw.length < 6) { flash("密码至少 6 位"); return; }
      try {
        var res = await api.post("/api/admin/users/" + btn.dataset.resetPw + "/reset-password", { new_password: pw });
        flash(res.message || "密码已重置", true);
      } catch (err) { handleAdminError(err); }
    });
  });
  wrap.querySelectorAll("[data-delete-user]").forEach(function(btn) {
    btn.addEventListener("click", async function() {
      if (!confirm("确定删除用户 " + btn.dataset.username + "？不可恢复。")) return;
      try {
        var res = await api.post("/api/admin/users/" + btn.dataset.deleteUser + "/delete", {});
        flash(res.message || "已删除", true);
        await loadUsers();
      } catch (err) { handleAdminError(err); }
    });
  });
}

async function loadUpgrades() {
  try {
    var items = (await api.get("/api/admin/upgrades")).items;
    var wrap = document.getElementById("upgradeList");
    if (!items.length) { wrap.innerHTML = '<div class="placeholder-pane">暂无升级包记录</div>'; return; }
    var rows = items.map(function(it) {
      var applyBtn = it.status !== "applied"
        ? '<button class="btn btn-sm btn-primary" data-apply-upgrade="' + it.id + '">应用升级</button>'
        : '<span style="color:#22c55e;">已应用</span>';
      return "<tr><td>" + it.id + "</td><td>" + escapeHtml(it.version || "-") +
        '</td><td title="' + escapeHtml(it.stored_name) + '">' + escapeHtml(it.original_name) +
        "</td><td>" + formatSize(it.file_size) + "</td><td>" + escapeHtml(it.uploaded_by || "-") +
        "</td><td>" + new Date(it.created_at * 1000).toLocaleString("zh-CN") +
        "</td><td>" + escapeHtml(it.status) + '</td><td class="action-cell">' +
        '<a class="btn btn-sm" href="/api/admin/upgrades/download/' + encodeURIComponent(it.stored_name) + '">下载</a> ' +
        applyBtn + "</td></tr>";
    }).join("");
    wrap.innerHTML = '<div class="table-scroll"><table class="user-table"><thead><tr>' +
      "<th>ID</th><th>版本</th><th>原文件名</th><th>大小</th><th>上传者</th><th>上传时间</th><th>状态</th><th>操作</th>" +
      "</tr></thead><tbody>" + rows + "</tbody></table></div>";
    wrap.querySelectorAll("[data-apply-upgrade]").forEach(function(btn) {
      btn.addEventListener("click", async function() {
        if (!confirm("确定要应用此升级包？将备份当前代码并覆盖更新。")) return;
        btn.disabled = true; btn.textContent = "升级中...";
        try {
          var res = await api.post("/api/admin/upgrades/" + btn.dataset.applyUpgrade + "/apply", {});
          flash((res.message || "升级完成") + (res.restart ? " (" + res.restart + ")" : ""), true);
          await loadUpgrades();
        } catch (err) { handleAdminError(err); }
        finally { btn.disabled = false; btn.textContent = "应用升级"; }
      });
    });
  } catch (err) { handleAdminError(err); }
}

async function uploadUpgrade() {
  var fileInput = document.getElementById("upgradeFile");
  var version = document.getElementById("upgradeVersion").value.trim();
  var note = document.getElementById("upgradeNote").value.trim();
  var file = fileInput.files && fileInput.files[0];
  if (!file) { flash("请选择升级包文件"); return; }
  var fd = new FormData();
  fd.append("file", file);
  fd.append("version", version);
  fd.append("note", note);
  var btn = document.getElementById("uploadUpgradeBtn");
  btn.disabled = true; btn.textContent = "上传中...";
  try {
    var resp = await api.upload("/api/admin/upgrades/upload", fd);
    flash(resp.message || "升级包上传成功", true);
    fileInput.value = "";
    document.getElementById("upgradeVersion").value = "";
    document.getElementById("upgradeNote").value = "";
    await loadUpgrades();
  } catch (err) { handleAdminError(err); }
  finally { btn.disabled = false; btn.textContent = "上传升级包"; }
}

async function loadGenerations() {
  var params = new URLSearchParams();
  var u = document.getElementById("filterUser").value;
  var f = document.getElementById("filterFrom").value;
  var t = document.getElementById("filterTo").value;
  var lim = document.getElementById("filterLimit").value || "200";
  if (u) params.set("user_id", u);
  if (f) params.set("from", Math.floor(new Date(f + "T00:00:00").getTime() / 1000));
  if (t) params.set("to", Math.floor(new Date(t + "T23:59:59").getTime() / 1000));
  if (lim) params.set("limit", lim);
  try {
    var items = (await api.get("/api/admin/generations?" + params.toString())).items;
    var list = document.getElementById("genList");
    if (!items.length) { list.innerHTML = '<div class="placeholder-pane">无符合条件的记录</div>'; return; }
    list.innerHTML = items.map(genCard).join("");
    list.querySelectorAll("[data-thumb]").forEach(function(el) {
      el.addEventListener("click", function() { openViewer(el.dataset.thumb, el.dataset.name); });
    });
  } catch (err) { handleAdminError(err); }
}

function genCard(it) {
  var ts = new Date((it.completed_at || it.created_at) * 1000).toLocaleString("zh-CN");
  var status = it.status === "ok" ? "成功"
    : it.status === "error" ? ("失败: " + escapeHtml(it.error || ""))
    : escapeHtml(it.status);
  var files = it.files || (it.image_url ? [{ path: "", url: it.image_url }] : []);
  var thumbs = files.map(function(f) {
    return '<div class="thumb" data-thumb="' + escapeHtml(f.url) + '" data-name="' + escapeHtml(f.path) + '"><img src="' + escapeHtml(f.url) + '" alt="img" /></div>';
  }).join("");
  return '<div class="model-card"><div class="head"><div>' +
    '<div class="name">' + escapeHtml(it.username || ("user#" + it.user_id)) + " &middot; " + escapeHtml(it.model) + "</div>" +
    '<div class="meta">' + ts + " &middot; " + escapeHtml(it.size || "auto") + " &middot; " + escapeHtml(it.quality || "auto") + " &middot; " + status + "</div>" +
    "</div></div>" +
    '<div style="font-size:13px;color:#374151;margin-bottom:10px;">' + escapeHtml(it.prompt) + "</div>" +
    '<div class="thumb-row">' + thumbs + "</div></div>";
}

function bindViewer() {
  var mask = document.getElementById("viewerModal");
  document.getElementById("viewerClose").addEventListener("click", function() { mask.style.display = "none"; });
  mask.addEventListener("click", function(e) { if (e.target === mask) mask.style.display = "none"; });
  document.addEventListener("keydown", function(e) { if (e.key === "Escape") mask.style.display = "none"; });
}

function openViewer(url, filename) {
  document.getElementById("viewerImg").src = url;
  document.getElementById("viewerName").textContent = filename || "";
  var dl = document.getElementById("viewerDownload");
  dl.href = url;
  if (filename) dl.setAttribute("download", filename); else dl.removeAttribute("download");
  document.getElementById("viewerModal").style.display = "grid";
}

function handleAdminError(err) {
  if (err.status === 401) { location.href = "/login"; return; }
  if (err.status === 403) { location.href = "/"; return; }
  flash(err.message || "请求失败");
}

function formatSize(n) {
  if (n == null || isNaN(n)) return "-";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
  return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
}

function escapeHtml(s) {
  if (!s) return "";
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}