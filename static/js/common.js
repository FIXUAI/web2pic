window.api = {
  async get(path) {
    const r = await fetch(path, { credentials: "same-origin" });
    return parse(r);
  },
  async post(path, body) {
    const r = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: body == null ? "{}" : JSON.stringify(body),
    });
    return parse(r);
  },
  async upload(path, formData) {
    const r = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      body: formData,
    });
    return parse(r);
  },
};

async function parse(r) {
  let data = null;
  try { data = await r.json(); } catch (_) {}
  if (!r.ok) {
    const err = new Error((data && data.error) || `HTTP ${r.status}`);
    err.status = r.status;
    err.data = data;
    throw err;
  }
  return data;
}

window.flash = function (msg, ok) {
  const el = document.getElementById("flash");
  if (!el) return alert(msg);
  el.textContent = msg;
  el.className = "flash" + (ok ? " success" : "");
  el.style.display = "block";
  if (ok) setTimeout(() => { el.style.display = "none"; }, 2200);
};

window.logout = async function () {
  try { await api.post("/api/auth/logout"); } catch (_) {}
  location.href = "/login";
};
