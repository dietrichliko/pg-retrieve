// The /ui/me page (docs/spec.md 1.7, 1.12): OIDC sign-in with PKCE as a public client,
// or a pasted pg-retrieve token; then /me and the caller's tokens.
// The bearer lives in sessionStorage only. Text is set with textContent, never as HTML.

const STORE = "pgr.ui";
const FLOW = "pgr.ui.flow";
const api = (path) => new URL(`../${path}`, location.href).toString();
const $ = (id) => document.getElementById(id);

// helpers ------------------------------------------------------------------------------

export function base64url(bytes) {
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function randomString(n = 32) {
  return base64url(crypto.getRandomValues(new Uint8Array(n)));
}

export async function challenge(verifier) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64url(new Uint8Array(digest));
}

export function jwtPayload(token) {
  const part = token.split(".")[1] || "";
  const json = atob(part.replace(/-/g, "+").replace(/_/g, "/"));
  return JSON.parse(json);
}

function redirectUri() {
  return location.origin + location.pathname;
}

function show(id, visible) {
  $(id).hidden = !visible;
}

function message(text) {
  $("message").textContent = text || "";
  show("message", Boolean(text));
}

function saved() {
  try {
    return JSON.parse(sessionStorage.getItem(STORE) || "null");
  } catch {
    return null;
  }
}

function save(session) {
  if (session) sessionStorage.setItem(STORE, JSON.stringify(session));
  else sessionStorage.removeItem(STORE);
}

async function call(path, options = {}) {
  const session = saved();
  const headers = { ...(options.headers || {}) };
  if (session) headers.Authorization = `Bearer ${session.token}`;
  if (options.body) headers["Content-Type"] = "application/json";
  const r = await fetch(api(path), { ...options, headers });
  if (r.status === 401) {
    save(null);
    throw new Error("Not signed in, or the sign-in has expired.");
  }
  if (!r.ok) {
    let text = `${r.status}`;
    try {
      text = (await r.json()).message || text;
    } catch {}
    throw new Error(text);
  }
  return r.status === 204 ? null : r.json();
}

// sign-in ------------------------------------------------------------------------------

async function startSignIn(issuer) {
  const verifier = randomString(48);
  const flow = { issuer: issuer.name, verifier, state: randomString(), nonce: randomString() };
  sessionStorage.setItem(FLOW, JSON.stringify(flow));
  const url = new URL(issuer.authorization_endpoint);
  url.search = new URLSearchParams({
    response_type: "code",
    client_id: issuer.client_id,
    redirect_uri: redirectUri(),
    scope: issuer.scopes,
    state: flow.state,
    nonce: flow.nonce,
    code_challenge: await challenge(verifier),
    code_challenge_method: "S256",
  }).toString();
  location.assign(url.toString());
}

async function finishSignIn(config, params) {
  const flow = JSON.parse(sessionStorage.getItem(FLOW) || "null");
  sessionStorage.removeItem(FLOW);
  history.replaceState(null, "", redirectUri());
  if (params.get("error")) throw new Error(`Sign-in failed: ${params.get("error")}`);
  if (!flow || flow.state !== params.get("state")) throw new Error("Sign-in failed: state mismatch.");
  const issuer = config.issuers.find((i) => i.name === flow.issuer);
  if (!issuer) throw new Error("Sign-in failed: unknown issuer.");
  const r = await fetch(issuer.token_endpoint, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code",
      code: params.get("code"),
      redirect_uri: redirectUri(),
      client_id: issuer.client_id,
      code_verifier: flow.verifier,
    }),
  });
  if (!r.ok) throw new Error(`Sign-in failed: the token request returned ${r.status}.`);
  const tokens = await r.json();
  if (tokens.id_token && jwtPayload(tokens.id_token).nonce !== flow.nonce) {
    throw new Error("Sign-in failed: nonce mismatch.");
  }
  if (!tokens.access_token) throw new Error("Sign-in failed: no access token.");
  save({ token: tokens.access_token, issuer: issuer.name, id_token: tokens.id_token || null });
}

function signOut(config) {
  const session = saved();
  save(null);
  const issuer = session && config.issuers.find((i) => i.name === session.issuer);
  if (issuer && issuer.end_session_endpoint) {
    const url = new URL(issuer.end_session_endpoint);
    const params = { client_id: issuer.client_id, post_logout_redirect_uri: redirectUri() };
    if (session.id_token) params.id_token_hint = session.id_token;
    url.search = new URLSearchParams(params).toString();
    location.assign(url.toString());
  } else {
    render(config);
  }
}

// rendering ----------------------------------------------------------------------------

function cell(row, text) {
  const td = document.createElement("td");
  td.textContent = text ?? "";
  row.appendChild(td);
  return td;
}

function date(value) {
  return value ? new Date(value).toLocaleString() : "";
}

function renderSignIn(config) {
  const box = $("issuers");
  box.replaceChildren();
  for (const issuer of config.issuers) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = `Sign in with ${issuer.name}`;
    b.addEventListener("click", () => startSignIn(issuer).catch((e) => message(e.message)));
    box.appendChild(b);
  }
  show("sign-in", true);
  show("account", false);
  show("sign-out", false);
}

async function renderTokens() {
  const body = $("tokens");
  body.replaceChildren();
  const { tokens } = await call("me/tokens");
  for (const t of tokens.filter((t) => !t.revoked_at)) {
    const row = document.createElement("tr");
    cell(row, t.label);
    cell(row, date(t.created_at));
    cell(row, date(t.expires_at));
    cell(row, date(t.last_used_at));
    cell(row, [t.role_ceiling, t.collection_pattern].filter(Boolean).join(", ") || "none");
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = "Revoke";
    b.addEventListener("click", async () => {
      try {
        await call(`me/tokens/${t.id}`, { method: "DELETE" });
        await renderTokens();
      } catch (e) {
        message(e.message);
      }
    });
    cell(row, "").appendChild(b);
    body.appendChild(row);
  }
}

async function renderAccount() {
  const me = await call("me");
  $("subject").textContent = me.subject;
  $("name").textContent = me.display_name || "";
  $("email").textContent = me.email || "";
  $("via").textContent = me.token.label;
  $("admin").textContent = me.service_admin ? "yes" : "no";
  const groups = $("groups");
  groups.replaceChildren();
  for (const g of me.groups) {
    const row = document.createElement("tr");
    cell(row, g.name);
    cell(row, g.source);
    cell(row, date(g.confirmed_at));
    groups.appendChild(row);
  }
  const collections = $("collections");
  collections.replaceChildren();
  for (const c of me.collections) {
    const row = document.createElement("tr");
    cell(row, c.name);
    cell(row, c.role);
    collections.appendChild(row);
  }
  // only an unrestricted token may manage tokens (spec 1.7)
  const unrestricted = !me.token.role_ceiling && !me.token.collection_pattern;
  show("token-admin", unrestricted);
  if (unrestricted) await renderTokens();
  show("sign-in", false);
  show("account", true);
  show("sign-out", true);
}

async function render(config) {
  if (!saved()) {
    renderSignIn(config);
    return;
  }
  try {
    await renderAccount();
  } catch (e) {
    message(e.message);
    if (!saved()) renderSignIn(config);
  }
}

// wiring -------------------------------------------------------------------------------

async function main() {
  const config = await (await fetch(api("ui/config"))).json();
  $("sign-out").addEventListener("click", () => signOut(config));
  $("paste").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    save({ token: $("pasted").value.trim(), issuer: null });
    $("pasted").value = "";
    message("");
    await render(config);
  });
  $("new-token").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const body = { label: $("label").value.trim() };
    if ($("days").value) body.expires_in_days = Number($("days").value);
    if ($("ceiling").value) body.role_ceiling = $("ceiling").value;
    if ($("pattern").value.trim()) body.collection_pattern = $("pattern").value.trim();
    try {
      const created = await call("me/tokens", { method: "POST", body: JSON.stringify(body) });
      $("secret-value").value = created.token;
      show("secret", true);
      ev.target.reset();
      await renderTokens();
    } catch (e) {
      message(e.message);
    }
  });
  $("copy").addEventListener("click", () => navigator.clipboard.writeText($("secret-value").value));

  const params = new URLSearchParams(location.search);
  if (params.has("code") || params.has("error")) {
    try {
      await finishSignIn(config, params);
    } catch (e) {
      message(e.message);
    }
  }
  await render(config);
}

if (typeof document !== "undefined") {
  main().catch((e) => message(e.message));
}
