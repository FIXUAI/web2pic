document.getElementById("submitBtn").addEventListener("click", submit);
document.getElementById("password").addEventListener("keydown", (e) => {
  if (e.key === "Enter") submit();
});

async function submit() {
  const username = document.getElementById("username").value.trim();
  const password = document.getElementById("password").value;
  if (!username || !password) {
    flash("请输入用户名和密码");
    return;
  }
  try {
    await api.post("/api/auth/login", { username, password });
    location.href = "/";
  } catch (err) {
    flash(err.message);
  }
}
