const PAIR_TTL_MS = 5 * 60 * 1000;
const SESSION_TTL_MS = 60 * 60 * 1000;
const REPORT_TTL_MS = 10 * 60 * 1000;
const MAX_REPORT_BYTES = 512 * 1024;
const MAX_HTTP_BODY_BYTES = MAX_REPORT_BYTES + 16 * 1024;
const MCP_VERSION = "2025-06-18";

const TOOLS = [
  { name: "pair_device", description: "Claim a device's one-time code. The device owner must approve locally.", inputSchema: { type: "object", properties: { pairing_code: { type: "string" } }, required: ["pairing_code"] } },
  { name: "list_devices", description: "List this supporter's active, consented diagnostic sessions.", inputSchema: { type: "object", properties: {} } },
  { name: "request_diagnostics", description: "Ask the device owner to approve a report for the locally selected game.", inputSchema: { type: "object", properties: { device_id: { type: "string" } }, required: ["device_id"] } },
  { name: "get_diagnostics", description: "Check a request or retrieve its one-time report after local approval.", inputSchema: { type: "object", properties: { request_id: { type: "string" } }, required: ["request_id"] } },
  { name: "end_diagnostics_session", description: "End one of this supporter's active diagnostic sessions.", inputSchema: { type: "object", properties: { device_id: { type: "string" } }, required: ["device_id"] } },
];

class HttpError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

const encoder = new TextEncoder();
const decoder = new TextDecoder();
const b64url = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
const fromB64url = (value) => Uint8Array.from(atob(value.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((value.length + 3) % 4)), (char) => char.charCodeAt(0));
const sha256 = async (value) => b64url(await crypto.subtle.digest("SHA-256", encoder.encode(value)));
const randomToken = (bytes = 32) => {
  const value = new Uint8Array(bytes);
  crypto.getRandomValues(value);
  return b64url(value);
};
let jwksCache = null;
const json = (data, status = 200, extraHeaders = {}) => new Response(JSON.stringify(data), {
  status,
  headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", ...extraHeaders },
});
const nowMs = (env) => typeof env.__TEST_CLOCK === "function" ? env.__TEST_CLOCK() : Date.now();

async function readJson(request, limit = MAX_HTTP_BODY_BYTES) {
  const declared = Number(request.headers.get("content-length") || 0);
  if (declared > limit) throw new HttpError(413, "Request exceeds the size limit");
  const text = await request.text();
  if (encoder.encode(text).byteLength > limit) throw new HttpError(413, "Request exceeds the size limit");
  try { return text ? JSON.parse(text) : {}; }
  catch { throw new HttpError(400, "Invalid JSON"); }
}

function validateReport(report, includeLogs) {
  const object = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
  const onlyKeys = (value, allowed) => Object.keys(value).every((key) => allowed.includes(key));
  if (!object(report) || report.schema_version !== 1 ||
      !onlyKeys(report, ["schema_version", "collected_at_utc", "game", "system", "crash_dumps", "app_logs"])) return false;
  if (!object(report.game) || !onlyKeys(report.game, ["id", "name", "install_folder_name", "executable_name", "install_folder_found"]) ||
      typeof report.game.id !== "string" || typeof report.game.name !== "string") return false;
  if (!object(report.system) || !onlyKeys(report.system, ["os", "architecture", "python", "processor", "memory_gb"])) return false;
  if (!Array.isArray(report.crash_dumps) || report.crash_dumps.length > 5 ||
      report.crash_dumps.some((dump) => !object(dump) || dump.contents_included !== false ||
        !onlyKeys(dump, ["file", "size_mb", "modified_utc", "contents_included"]))) return false;
  if (report.app_logs !== undefined) {
    if (!includeLogs || !object(report.app_logs) || !onlyKeys(report.app_logs, ["installer", "updater"]) ||
        Object.values(report.app_logs).some((text) => typeof text !== "string" || encoder.encode(text).byteLength > 256 * 1024)) return false;
  }
  return true;
}

async function verifySupporter(request, env) {
  if (!env.OAUTH_ISSUER || !env.OAUTH_AUDIENCE || !env.OAUTH_ALLOWED_SUB) throw new HttpError(503, "Supporter OAuth is not configured");
  const authorization = request.headers.get("authorization") || "";
  const match = /^Bearer ([A-Za-z0-9._~-]+)$/.exec(authorization);
  if (!match) throw new HttpError(401, "Authentication required");
  const parts = match[1].split(".");
  if (parts.length !== 3) throw new HttpError(401, "Invalid access token");
  let header, claims;
  try {
    header = JSON.parse(decoder.decode(fromB64url(parts[0])));
    claims = JSON.parse(decoder.decode(fromB64url(parts[1])));
  } catch { throw new HttpError(401, "Invalid access token"); }
  if (header.alg !== "RS256" || !header.kid) throw new HttpError(401, "Unsupported access token");

  let jwks;
  try {
    if (env.OAUTH_JWKS) jwks = JSON.parse(env.OAUTH_JWKS);
    else if (jwksCache && jwksCache.url === env.OAUTH_JWKS_URL && jwksCache.expires > Date.now()) jwks = jwksCache.value;
    else {
      const response = await fetch(env.OAUTH_JWKS_URL, { headers: { Accept: "application/json" }, signal: AbortSignal.timeout(5000) });
      if (!response.ok) throw new Error("JWKS endpoint unavailable");
      jwks = await response.json();
      jwksCache = { url: env.OAUTH_JWKS_URL, value: jwks, expires: Date.now() + 5 * 60 * 1000 };
    }
  } catch { throw new HttpError(503, "Identity provider keys are temporarily unavailable"); }
  const jwk = jwks.keys?.find((key) => key.kid === header.kid && key.kty === "RSA" && (!key.use || key.use === "sig"));
  if (!jwk) throw new HttpError(401, "Unrecognized signing key");
  let valid = false;
  try {
    const key = await crypto.subtle.importKey("jwk", jwk, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["verify"]);
    valid = await crypto.subtle.verify({ name: "RSASSA-PKCS1-v1_5" }, key, fromB64url(parts[2]), encoder.encode(`${parts[0]}.${parts[1]}`));
  } catch { valid = false; }
  const audience = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
  const requiredScope = env.OAUTH_SCOPE || "game-support:diagnostics";
  const scopes = typeof claims.scope === "string" ? claims.scope.split(/\s+/) : [];
  const now = Math.floor(nowMs(env) / 1000);
  if (!valid || claims.iss !== env.OAUTH_ISSUER || !audience.includes(env.OAUTH_AUDIENCE) ||
      !claims.sub || !Number.isFinite(claims.exp) || claims.exp <= now || (claims.nbf && claims.nbf > now) ||
      !scopes.includes(requiredScope) ||
      (env.OAUTH_ALLOWED_SUB && claims.sub !== env.OAUTH_ALLOWED_SUB)) {
    throw new HttpError(401, "Access token is invalid for this support service");
  }
  const displayName = typeof claims.email === "string" && claims.email_verified === true
    ? claims.email.slice(0, 120)
    : (typeof claims.preferred_username === "string" ? claims.preferred_username.slice(0, 120) : `Supporter (${claims.sub.slice(0, 100)})`);
  return { sub: claims.sub, displayName };
}

export default {
  async fetch(request, env) {
    const id = env.BROKER.idFromName("game-installer-support");
    return env.BROKER.get(id).fetch(request);
  },
};

export class SupportBroker {
  constructor(state, env) {
    this.state = state;
    this.storage = state.storage;
    this.env = env;
    this._keys = null;
  }

  now() { return nowMs(this.env); }

  async fetch(request) {
    try {
      const url = new URL(request.url);
      if (url.pathname === "/.well-known/oauth-protected-resource" && request.method === "GET") return this.resourceMetadata(url);
      if (url.pathname === "/mcp" && request.method === "POST") return await this.mcp(request, url);
      if (request.method !== "POST") throw new HttpError(405, "POST required");
      const body = await readJson(request);
      switch (url.pathname) {
        case "/v1/device/pairing": return json(await this.startPairing(request, body));
        case "/v1/device/poll": return json(await this.pollDevice(body));
        case "/v1/device/pairing-decision": return json(await this.pairingDecision(body));
        case "/v1/device/cancel": return json(await this.cancelPairing(body));
        case "/v1/device/diagnostics-decision": return json(await this.diagnosticsDecision(body));
        case "/v1/device/report": return json(await this.publishReport(body));
        case "/v1/device/end": return json(await this.endDeviceSession(body));
        default: throw new HttpError(404, "Route not found");
      }
    } catch (error) {
      if (error instanceof HttpError) return json({ error: error.message }, error.status, error.status === 401 ? this.authChallenge(request) : {});
      return json({ error: "Internal support service error" }, 500);
    }
  }

  resourceMetadata(url) {
    const resource = this.env.MCP_RESOURCE_URL || url.origin;
    return json({
      resource,
      authorization_servers: [this.env.OAUTH_ISSUER],
      scopes_supported: [this.env.OAUTH_SCOPE || "openid profile email game-support:diagnostics"],
      resource_documentation: this.env.MCP_RESOURCE_DOCUMENTATION || resource,
    });
  }

  authChallenge(request) {
    const url = new URL(request.url);
    const resource = this.env.MCP_RESOURCE_URL || url.origin;
    return { "WWW-Authenticate": `Bearer resource_metadata="${resource}/.well-known/oauth-protected-resource"` };
  }

  async mcp(request, url) {
    let supporter;
    try { supporter = await verifySupporter(request, this.env); }
    catch (error) {
      if (error instanceof HttpError) throw error;
      throw new HttpError(401, "Authentication required");
    }
    await this.takeRate(`mcp:${await sha256(supporter.sub)}`, 60, 60_000);
    const message = await readJson(request, 64 * 1024);
    const id = message.id ?? null;
    if (message.method === "notifications/initialized") return new Response(null, { status: 202, headers: { "Cache-Control": "no-store" } });
    if (message.method === "initialize") {
      return json({ jsonrpc: "2.0", id, result: { protocolVersion: MCP_VERSION, capabilities: { tools: { listChanged: false } }, serverInfo: { name: "game-installer-remote-diagnostics", version: "1.0.0" } } });
    }
    if (message.method === "tools/list") return json({ jsonrpc: "2.0", id, result: { tools: TOOLS } });
    if (message.method !== "tools/call") return json({ jsonrpc: "2.0", id, error: { code: -32601, message: "Method not found" } });
    try {
      const params = message.params || {};
      const result = await this.callTool(supporter, params.name, params.arguments || {});
      return json({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text: JSON.stringify(result) }], structuredContent: result } });
    } catch (error) {
      if (error instanceof HttpError) return json({ jsonrpc: "2.0", id, error: { code: error.status === 429 ? -32029 : -32000, message: error.message } });
      return json({ jsonrpc: "2.0", id, error: { code: -32603, message: "Support tool failed" } });
    }
  }

  async callTool(supporter, name, args) {
    switch (name) {
      case "pair_device": return this.claimPairing(supporter, args.pairing_code);
      case "list_devices": return { devices: await this.listDevices(supporter) };
      case "request_diagnostics": return this.requestDiagnostics(supporter, args.device_id);
      case "get_diagnostics": return this.getDiagnostics(supporter, args.request_id);
      case "end_diagnostics_session": return this.endSupporterSession(supporter, args.device_id);
      default: throw new HttpError(400, "Unknown support tool");
    }
  }

  async takeRate(subject, limit, windowMs) {
    const bucket = Math.floor(this.now() / windowMs);
    const key = `rate:${subject}:${bucket}`;
    let count = 0;
    await this.storage.transaction(async (txn) => {
      const record = await txn.get(key) || { count: 0, expires_at: (bucket + 2) * windowMs };
      record.count += 1;
      count = record.count;
      await txn.put(key, record);
    });
    await this.scheduleAlarm((bucket + 2) * windowMs);
    if (count > limit) throw new HttpError(429, "Rate limit exceeded; try again later");
  }

  async startPairing(request, body) {
    const ip = request.headers.get("CF-Connecting-IP") || "local-test";
    const ipKey = await sha256(ip);
    await this.takeRate(`pair-start:${ipKey}`, 5, 10 * 60_000);
    const gameId = String(body.game_id || "").trim().slice(0, 120);
    const gameName = String(body.game_name || "").trim().slice(0, 160);
    if (!gameId || !gameName) throw new HttpError(400, "Select a game before starting support");
    const deviceId = crypto.randomUUID();
    const code = randomToken(12);
    const codeHash = await sha256(code);
    const now = this.now();
    await this.storage.put(`device:${deviceId}`, {
      device_id: deviceId, game_id: gameId, game_name: gameName, status: "pairing",
      pair_hash: codeHash, pair_expires_at: now + PAIR_TTL_MS, pairing_request_id: null,
      token_hash: null, owner_sub: null, owner_name: null, created_at: now,
      last_seen: now, session_expires_at: null, pending_request: null,
    });
    await this.storage.put(`pair:${codeHash}`, { device_id: deviceId, expires_at: now + PAIR_TTL_MS });
    await this.scheduleAlarm(now + PAIR_TTL_MS);
    return { device_id: deviceId, pairing_code: code, expires_in_seconds: PAIR_TTL_MS / 1000 };
  }

  async claimPairing(supporter, code) {
    if (typeof code !== "string" || code.length < 12 || code.length > 80) throw new HttpError(400, "Pairing code is invalid or expired");
    const codeHash = await sha256(code);
    const claimKey = `claim:${codeHash}`;
    const priorClaim = await this.storage.get(claimKey);
    if (priorClaim) {
      if (priorClaim.owner_sub !== supporter.sub) throw new HttpError(403, "This code is claimed by another supporter");
      const existing = await this.storage.get(`device:${priorClaim.device_id}`);
      if (existing?.status === "consent_pending" || existing?.status === "active") {
        return { request_id: existing.pairing_request_id, device_id: existing.device_id, status: "awaiting_device_approval" };
      }
      throw new HttpError(409, "The device owner declined or ended pairing");
    }
    await this.takeRate(`pair-claim:${await sha256(supporter.sub)}`, 20, 10 * 60_000);
    await this.takeRate(`pair-code:${codeHash}`, 5, PAIR_TTL_MS);
    const index = await this.storage.get(`pair:${codeHash}`);
    if (!index || index.expires_at <= this.now()) throw new HttpError(400, "Pairing code is invalid or expired");
    const key = `device:${index.device_id}`;
    const device = await this.storage.get(key);
    if (!device || device.status !== "pairing" || device.pair_hash !== codeHash) throw new HttpError(409, "Pairing code has already been used");
    device.status = "consent_pending";
    device.owner_sub = supporter.sub;
    device.owner_name = supporter.displayName;
    device.pairing_request_id = crypto.randomUUID();
    await this.storage.put(key, device);
    await this.storage.put(claimKey, { owner_sub: supporter.sub, device_id: device.device_id, expires_at: device.pair_expires_at });
    return { request_id: device.pairing_request_id, device_id: device.device_id, status: "awaiting_device_approval" };
  }

  async deviceFromCredential(body) {
    const code = body.pairing_code;
    if (typeof code === "string") {
      const codeHash = await sha256(code);
      const index = await this.storage.get(`pair:${codeHash}`);
      if (index && index.expires_at > this.now()) {
        const record = await this.storage.get(`device:${index.device_id}`);
        if (record && record.pair_hash === codeHash) return record;
      }
    }
    const token = body.device_token;
    if (typeof token === "string" && token.length >= 40) {
      const tokenHash = await sha256(token);
      const deviceId = await this.storage.get(`credential:${tokenHash}`);
      if (deviceId) {
        const record = await this.storage.get(`device:${deviceId}`);
        if (record?.token_hash === tokenHash) return record;
      }
    }
    throw new HttpError(401, "Device session is invalid or expired");
  }

  async pollDevice(body) {
    const device = await this.deviceFromCredential(body);
    await this.takeRate(`device-poll:${device.device_id}`, 40, 60_000);
    const now = this.now();
    if ((device.status === "pairing" || device.status === "consent_pending") && device.pair_expires_at <= now) {
      await this.finishDevice(device, "expired");
      return { event: null, status: "expired" };
    }
    if (device.status === "active" && device.session_expires_at <= now) {
      await this.finishDevice(device, "expired");
      return { event: null, status: "expired" };
    }
    device.last_seen = now;
    if (device.status === "active") device.session_expires_at = now + SESSION_TTL_MS;
    await this.storage.put(`device:${device.device_id}`, device);
    if (device.status === "consent_pending") {
      await this.scheduleAlarm(device.pair_expires_at);
      return { event: { type: "pairing_request", request_id: device.pairing_request_id, supporter_name: device.owner_name, game_name: device.game_name } };
    }
    if (device.status === "active" && device.pending_request) {
      const request = await this.storage.get(`request:${device.pending_request}`);
      if (request?.status === "pending") {
        await this.scheduleAlarm(request.expires_at);
        return { event: { type: "diagnostics_request", request_id: request.request_id, game_name: device.game_name } };
      }
    }
    await this.scheduleAlarm(device.session_expires_at || device.pair_expires_at);
    return { event: null, status: device.status };
  }

  async pairingDecision(body) {
    const device = await this.deviceFromCredential(body);
    if (body.request_id !== device.pairing_request_id) throw new HttpError(409, "Pairing request is no longer active");
    if (!body.allow) {
      if (device.status === "ended" || device.status === "declined") return { status: "declined" };
      if (device.status !== "consent_pending") throw new HttpError(409, "Pairing request is no longer active");
      await this.finishDevice(device, "declined");
      return { status: "declined" };
    }
    const token = body.device_token;
    if (typeof token !== "string" || token.length < 40) throw new HttpError(400, "Device credential is too short");
    const tokenHash = await sha256(token);
    if (device.status === "active" && device.token_hash === tokenHash) return { status: "active" };
    if (device.status !== "consent_pending") throw new HttpError(409, "Pairing request is no longer active");
    device.status = "active";
    device.pair_hash = null;
    device.pair_expires_at = null;
    device.token_hash = tokenHash;
    device.last_seen = this.now();
    device.session_expires_at = this.now() + SESSION_TTL_MS;
    await this.storage.put(`device:${device.device_id}`, device);
    await this.storage.put(`credential:${tokenHash}`, device.device_id);
    if (device.pair_hash) await this.storage.delete(`pair:${device.pair_hash}`);
    await this.storage.delete(`pair:${await sha256(body.pairing_code || "")}`);
    await this.scheduleAlarm(device.session_expires_at);
    return { status: "active" };
  }

  async cancelPairing(body) {
    const device = await this.deviceFromCredential(body);
    if (device.status !== "pairing" && device.status !== "consent_pending") throw new HttpError(409, "Pairing is no longer pending");
    await this.finishDevice(device, "ended");
    return { status: "ended" };
  }

  async diagnosticsDecision(body) {
    const device = await this.deviceFromCredential(body);
    if (device.status !== "active" || !device.pending_request) throw new HttpError(409, "Diagnostics request is no longer active");
    const key = `request:${device.pending_request}`;
    const request = await this.storage.get(key);
    if (!request || request.request_id !== body.request_id || request.device_id !== device.device_id) throw new HttpError(409, "Diagnostics request is no longer active");
    if (request.status === "approved" && body.allow && request.include_logs === Boolean(body.include_logs)) return { status: "approved", include_logs: request.include_logs };
    if (request.status !== "pending") throw new HttpError(409, "Diagnostics request is no longer active");
    if (!body.allow) {
      request.status = "rejected";
      device.pending_request = null;
      await this.storage.put(key, request);
      await this.storage.put(`device:${device.device_id}`, device);
      return { status: "rejected" };
    }
    request.status = "approved";
    request.include_logs = Boolean(body.include_logs);
    await this.storage.put(key, request);
    return { status: "approved", include_logs: request.include_logs };
  }

  async publishReport(body) {
    const serialized = JSON.stringify(body.report);
    if (!body.report || typeof body.report !== "object" || encoder.encode(serialized).byteLength > MAX_REPORT_BYTES) throw new HttpError(413, "Report is missing or exceeds the size limit");
    const device = await this.deviceFromCredential(body);
    const key = `request:${body.request_id}`;
    const request = await this.storage.get(key);
    if (!request || request.device_id !== device.device_id || device.status !== "active") throw new HttpError(409, "The device owner has not approved this report");
    const reportHash = await sha256(serialized);
    if (request.status === "ready" && request.report_hash === reportHash) return { status: "ready" };
    if (request.status !== "approved") throw new HttpError(409, "The device owner has not approved this report");
    if (!validateReport(body.report, request.include_logs)) throw new HttpError(400, "Report fields do not match the approved diagnostics schema");
    request.status = "ready";
    request.report = body.report;
    request.report_hash = reportHash;
    request.report_expires_at = this.now() + REPORT_TTL_MS;
    request.expires_at = request.report_expires_at;
    await this.storage.put(key, request);
    device.pending_request = null;
    await this.storage.put(`device:${device.device_id}`, device);
    await this.scheduleAlarm(request.report_expires_at);
    return { status: "ready" };
  }

  async startRateForDevice(device) { await this.takeRate(`report:${device.device_id}`, 5, 10 * 60_000); }

  async requestDiagnostics(supporter, deviceId) {
    const device = await this.ownedActiveDevice(supporter, deviceId);
    await this.startRateForDevice(device);
    if (device.pending_request) {
      const previous = await this.storage.get(`request:${device.pending_request}`);
      if (previous && ["pending", "approved", "ready"].includes(previous.status)) throw new HttpError(409, "A diagnostics request is already active for this device");
    }
    const now = this.now();
    const request = { request_id: crypto.randomUUID(), device_id: device.device_id, owner_sub: supporter.sub, status: "pending", created_at: now, expires_at: now + REPORT_TTL_MS, include_logs: false, report: null };
    device.pending_request = request.request_id;
    await this.storage.put(`device:${device.device_id}`, device);
    await this.storage.put(`request:${request.request_id}`, request);
    await this.scheduleAlarm(request.expires_at);
    return { request_id: request.request_id, status: "awaiting_device_approval", game_name: device.game_name };
  }

  async getDiagnostics(supporter, requestId) {
    const request = await this.storage.get(`request:${requestId}`);
    if (!request || request.owner_sub !== supporter.sub) throw new HttpError(404, "Diagnostics request was not found or has expired");
    if (request.status === "ready" && request.report_expires_at > this.now()) {
      const report = request.report;
      request.status = "read";
      request.report = null;
      request.report_hash = null;
      request.read_at = this.now();
      request.expires_at = this.now() + REPORT_TTL_MS;
      await this.storage.put(`request:${requestId}`, request);
      return { status: "ready", report };
    }
    return { status: request.status, report: null };
  }

  async endSupporterSession(supporter, deviceId) {
    const device = await this.ownedActiveDevice(supporter, deviceId);
    await this.finishDevice(device, "ended");
    return { status: "ended", device_id: device.device_id };
  }

  async listDevices(supporter) {
    const rows = await this.storage.list({ prefix: "device:" });
    const now = this.now();
    return [...rows.values()].filter((d) => d.status === "active" && d.owner_sub === supporter.sub && d.session_expires_at > now)
      .map((d) => ({ device_id: d.device_id, game_id: d.game_id, game_name: d.game_name, status: d.status }));
  }

  async ownedActiveDevice(supporter, id) {
    const device = await this.storage.get(`device:${id}`);
    if (!device || device.status !== "active" || device.owner_sub !== supporter.sub || device.session_expires_at <= this.now()) throw new HttpError(404, "Device is not an active session for this supporter");
    return device;
  }

  async endDeviceSession(body) {
    const device = await this.deviceFromCredential(body);
    await this.finishDevice(device, "ended");
    return { status: "ended", device_id: device.device_id };
  }

  async finishDevice(device, status) {
    const priorCode = device.pair_hash;
    const priorToken = device.token_hash;
    device.status = status;
    device.pair_hash = null;
    device.token_hash = null;
    device.pending_request = null;
    device.session_expires_at = this.now() + REPORT_TTL_MS;
    await this.storage.put(`device:${device.device_id}`, device);
    if (priorCode) await this.storage.delete(`pair:${priorCode}`);
    if (priorToken) await this.storage.delete(`credential:${priorToken}`);
    const records = await this.storage.list({ prefix: "request:" });
    for (const [key, request] of records) {
      if (request.device_id === device.device_id && !["read", "rejected"].includes(request.status)) {
        request.status = status === "declined" ? "rejected" : "expired";
        request.report = null;
        request.report_hash = null;
        request.expires_at = this.now() + REPORT_TTL_MS;
        await this.storage.put(key, request);
      }
    }
    await this.scheduleAlarm(device.session_expires_at);
  }

  async scheduleAlarm(candidate) {
    if (!this.state.storage.setAlarm) return;
    const current = await this.state.storage.getAlarm?.();
    if (!current || candidate < current) await this.state.storage.setAlarm(candidate);
  }

  async alarm() {
    const now = this.now();
    for (const [key, device] of await this.storage.list({ prefix: "device:" })) {
      if ((["pairing", "consent_pending"].includes(device.status) && device.pair_expires_at <= now) ||
          (device.status === "active" && device.session_expires_at <= now) ||
          (["ended", "expired", "declined"].includes(device.status) && device.session_expires_at <= now)) {
        await this.finishDevice(device, "expired");
        await this.storage.delete(key);
      }
    }
    for (const [key, request] of await this.storage.list({ prefix: "request:" })) {
      if ((request.status === "ready" && request.report_expires_at <= now) || request.expires_at <= now) {
        request.report = null;
        request.report_hash = null;
        await this.storage.delete(key);
      }
    }
    for (const [key, rate] of await this.storage.list({ prefix: "rate:" })) if (rate.expires_at <= now) await this.storage.delete(key);
    const candidates = [];
    for (const [, device] of await this.storage.list({ prefix: "device:" })) {
      if (["pairing", "consent_pending"].includes(device.status)) candidates.push(device.pair_expires_at);
      if (device.status === "active") candidates.push(device.session_expires_at);
      if (["ended", "expired", "declined"].includes(device.status)) candidates.push(device.session_expires_at);
    }
    for (const [, request] of await this.storage.list({ prefix: "request:" })) candidates.push(request.report_expires_at || request.expires_at);
    for (const [, rate] of await this.storage.list({ prefix: "rate:" })) candidates.push(rate.expires_at);
    if (candidates.length) await this.state.storage.setAlarm(Math.min(...candidates));
    else await this.state.storage.deleteAlarm?.();
  }
}
