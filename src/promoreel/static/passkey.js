// Passkey ceremonies for form[data-passkey="login"] and form[data-passkey="register:<purpose>"].
// ponytail: the browser's own JSON helpers (Safari 18.4+, Chrome 129+, Firefox 119+); older browsers would need koi-market's base64 code.
const script = document.currentScript;

async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || script.dataset.failed);
  return data;
}

async function register(purpose, fields) {
  const { token, options } = await post("/passkey/register/begin", { purpose, ...fields });
  const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(options);
  const credential = await navigator.credentials.create({ publicKey });
  return post("/passkey/register/finish", { token, credential: credential.toJSON() });
}

async function signIn(next) {
  const { token, options } = await post("/passkey/login/begin", {});
  const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(options);
  const credential = await navigator.credentials.get({ publicKey });
  return post("/passkey/login/finish", { token, credential: credential.toJSON(), next });
}

document.querySelectorAll("form[data-passkey]").forEach((form) => {
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = form.querySelector(".error");
    out.textContent = "";
    if (!window.PublicKeyCredential?.parseRequestOptionsFromJSON) { out.textContent = script.dataset.fallback; return; }
    try {
      const [kind, purpose] = form.dataset.passkey.split(":");
      const result = kind === "register" ? await register(purpose, Object.fromEntries(new FormData(form))) : await signIn(form.dataset.next);
      location.href = result.redirect;
    } catch (err) {
      out.textContent = err.name === "NotAllowedError" ? "" : err.message;  // NotAllowedError: the user cancelled
    }
  });
});
