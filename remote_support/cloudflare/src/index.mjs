const PAIR_TTL_MS = 5 * 60 * 1000;
const SESSION_TTL_MS = 60 * 60 * 1000;
const REPORT_TTL_MS = 10 * 60 * 1000;
const MAX_REPORT_BYTES = 512 * 1024;
const MAX_HTTP_BODY_BYTES = MAX_REPORT_BYTES + 16 * 1024;
const MAX_ASSISTANCE_RESULT_BYTES = 420 * 1024;
const ASSISTANCE_TTL_MS = 60 * 1000;
const MCP_VERSION = "2025-06-18";

const TOOLS = [
  { name: "pair_device", description: "Claim a device's one-time code. The device owner confirms the session once; access is then active until paused or disconnected.", inputSchema: { type: "object", properties: { pairing_code: { type: "string" } }, required: ["pairing_code"] } },
  { name: "list_join_requests", description: "List unexpired Windows or Mac assistance requests waiting for this authenticated supporter. Updated clients grant access at session start; older clients may prompt when pairing.", inputSchema: { type: "object", properties: {} } },
  { name: "clear_expired_join_requests", description: "Remove expired assistance join requests and their revoked device records from this supporter's waiting room.", inputSchema: { type: "object", properties: {} } },
  { name: "accept_join_request", description: "Claim one waiting assistance request. Updated clients pair automatically using access granted at session start; older clients may prompt.", inputSchema: { type: "object", properties: { device_id: { type: "string", minLength: 1, maxLength: 64 }, requested_capabilities: { type: "object", properties: { screen: { type: "boolean" }, commands: { type: "boolean" }, repair: { type: "boolean" }, control: { type: "boolean" } } } }, required: ["device_id"] } },
  { name: "accept_join_requests", description: "Claim a selected batch of up to ten waiting requests. Updated clients pair automatically after the owner starts assistance; older clients may prompt. Results are per device.", inputSchema: { type: "object", properties: { requests: { type: "array", minItems: 1, maxItems: 10, items: { type: "object", properties: { device_id: { type: "string", minLength: 1, maxLength: 64 }, requested_capabilities: { type: "object", properties: { screen: { type: "boolean" }, commands: { type: "boolean" }, repair: { type: "boolean" }, control: { type: "boolean" } } } }, required: ["device_id"] } } }, required: ["requests"] } },
  { name: "deny_join_request", description: "Decline one waiting assistance request and revoke its queue credential.", inputSchema: { type: "object", properties: { device_id: { type: "string", minLength: 1, maxLength: 64 } }, required: ["device_id"] } },
  { name: "deny_join_requests", description: "Decline a selected batch of up to ten waiting assistance requests; each is revoked independently.", inputSchema: { type: "object", properties: { device_ids: { type: "array", minItems: 1, maxItems: 10, items: { type: "string", minLength: 1, maxLength: 64 } } }, required: ["device_ids"] } },
  { name: "list_devices", description: "List this supporter's active, consented diagnostic and assistance sessions.", inputSchema: { type: "object", properties: {} } },
    { name: "run_remote_assistance_batch", description: "Send the same explicit assistance action independently to up to ten selected active devices. Each device has its own grants, pause state, request ID, and result. Runs serially by default; parallel mode is only for independent actions. The bounded game task operates only through the Windows Game Installer catalog and requires the owner's repair-command grant.", inputSchema: { type: "object", properties: { device_ids: { type: "array", minItems: 1, maxItems: 10, items: { type: "string", minLength: 1, maxLength: 64 } }, task: { type: "object", properties: { type: { type: "string", enum: ["windows", "screenshot", "diagnostic", "command", "input", "accessibility", "game"] }, window_id: { type: "string", maxLength: 20 }, operation: { type: "string", enum: ["system_summary", "visible_windows", "running_processes", "search", "availability", "install", "update", "launch", "status"] }, game_id: { type: "string", maxLength: 128 }, query: { type: "string", maxLength: 120 }, command: { type: "string", minLength: 1, maxLength: 4000 }, action: { type: "string", enum: ["click", "move", "scroll", "key", "text", "list_apps", "observe", "press", "set_value"] }, bundle_id: { type: "string", maxLength: 255 }, process_id: { type: "integer", minimum: 1 }, snapshot_id: { type: "string", maxLength: 64 }, element_id: { type: "string", maxLength: 64 }, value: { type: "string", maxLength: 1000 }, x: { type: "integer", minimum: 0, maximum: 10000 }, y: { type: "integer", minimum: 0, maximum: 10000 }, delta: { type: "integer", minimum: -1200, maximum: 1200 }, key: { type: "string", maxLength: 30 }, text: { type: "string", maxLength: 200 } }, required: ["type"] }, parallel: { type: "boolean", default: false } }, required: ["device_ids", "task"] } },
  { name: "request_diagnostics", description: "Ask the device owner to approve a report for the locally selected game.", inputSchema: { type: "object", properties: { device_id: { type: "string" } }, required: ["device_id"] } },
  { name: "get_diagnostics", description: "Check a request or retrieve its one-time report after local approval.", inputSchema: { type: "object", properties: { request_id: { type: "string" } }, required: ["request_id"] } },
  { name: "end_diagnostics_session", description: "End one of this supporter's active diagnostic sessions.", inputSchema: { type: "object", properties: { device_id: { type: "string" } }, required: ["device_id"] } },
  { name: "list_remote_windows", description: "List visible top-level windows while the owner's remote-assistance session is active and not paused.", inputSchema: { type: "object", properties: { device_id: { type: "string" } }, required: ["device_id"] } },
  { name: "capture_remote_screen", description: "Capture one screenshot while the owner's remote-assistance session is active and not paused. Supply a visible window id from list_remote_windows, or omit for the primary display.", inputSchema: { type: "object", properties: { device_id: { type: "string" }, window_id: { type: "string", pattern: "^[0-9]{1,20}$" } }, required: ["device_id"] } },
  { name: "run_remote_diagnostic", description: "Run one fixed, read-only host diagnostic operation while the owner's remote-assistance session is active and not paused.", inputSchema: { type: "object", properties: { device_id: { type: "string" }, operation: { type: "string", enum: ["system_summary", "visible_windows", "running_processes"] } }, required: ["device_id", "operation"] } },
  { name: "run_remote_command", description: "Run one owner-authorized shell command while the owner's remote-assistance session is active and not paused. It runs as Game Installer's current user (PowerShell on Windows or zsh on macOS), with that account's file access. It does not bypass UAC, administrator approval, macOS permissions, or secure prompts.", inputSchema: { type: "object", properties: { device_id: { type: "string" }, command: { type: "string", minLength: 1, maxLength: 4000 } }, required: ["device_id", "command"] } },
  { name: "send_remote_input", description: "Send one bounded mouse or keyboard action while the owner's remote-assistance session is active and not paused. Actions stop immediately when the owner pauses or disconnects and require the host's native Accessibility permission where applicable.", inputSchema: { type: "object", properties: { device_id: { type: "string" }, action: { type: "string", enum: ["click", "move", "scroll", "key", "text"] }, x: { type: "integer", minimum: 0, maximum: 10000 }, y: { type: "integer", minimum: 0, maximum: 10000 }, delta: { type: "integer", minimum: -1200, maximum: 1200 }, key: { type: "string", enum: ["ENTER", "ESC", "TAB", "SPACE", "BACKSPACE", "DELETE", "UP", "DOWN", "LEFT", "RIGHT", "HOME", "END", "CTRL+L", "CTRL+C", "CTRL+V"] }, text: { type: "string", maxLength: 200 } }, required: ["device_id", "action"] } },
  { name: "remote_accessibility", description: "Inspect an app's native Accessibility controls and press or set a non-secure control without moving the pointer. Some target apps may bring themselves forward. Requires the owner's interactive-control grant and macOS Accessibility permission; the owner can pause or disconnect at any time.", inputSchema: { type: "object", properties: { device_id: { type: "string" }, action: { type: "string", enum: ["list_apps", "observe", "press", "set_value"] }, bundle_id: { type: "string", maxLength: 255 }, process_id: { type: "integer", minimum: 1 }, snapshot_id: { type: "string", maxLength: 64 }, element_id: { type: "string", maxLength: 64 }, value: { type: "string", maxLength: 1000 } }, required: ["device_id", "action"] } },
  { name: "get_remote_assistance_result", description: "Check or retrieve a one-time assistance action result; results expire after one minute.", inputSchema: { type: "object", properties: { request_id: { type: "string" } }, required: ["request_id"] } },
  { name: "pause_remote_control", description: "Pause all remote actions on an active assistance session. The device owner can also pause locally at any time.", inputSchema: { type: "object", properties: { device_id: { type: "string" } }, required: ["device_id"] } },
  { name: "end_remote_assistance", description: "End this supporter's remote-assistance session and revoke its device credential.", inputSchema: { type: "object", properties: { device_id: { type: "string" } }, required: ["device_id"] } },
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
  // Auth0/OpenCode may normalize a URL resource identifier by adding a trailing
  // slash. Treat only that URL-equivalent form as the configured audience.
  const normalizeAudience = (value) => typeof value === "string" ? value.replace(/\/$/, "") : value;
  const scopes = typeof claims.scope === "string" ? claims.scope.split(/\s+/) : [];
  const now = Math.floor(nowMs(env) / 1000);
  if (!valid || claims.iss !== env.OAUTH_ISSUER || !audience.some((value) => normalizeAudience(value) === normalizeAudience(env.OAUTH_AUDIENCE)) ||
      !claims.sub || !Number.isFinite(claims.exp) || claims.exp <= now || (claims.nbf && claims.nbf > now) ||
      !scopes.some((scope) => ["game-support:diagnostics", "game-support:remote-assist"].includes(scope)) ||
      (env.OAUTH_ALLOWED_SUB && claims.sub !== env.OAUTH_ALLOWED_SUB)) {
    throw new HttpError(401, "Access token is invalid for this support service");
  }
  const displayName = typeof claims.email === "string" && claims.email_verified === true
    ? claims.email.slice(0, 120)
    : (typeof claims.preferred_username === "string" ? claims.preferred_username.slice(0, 120) : `Supporter (${claims.sub.slice(0, 100)})`);
  return { sub: claims.sub, displayName, scopes };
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
        case "/v1/device/assistance-decision": return json(await this.assistanceDecision(body));
        case "/v1/device/assistance-result": return json(await this.publishAssistanceResult(body));
        case "/v1/device/assistance-pause": return json(await this.pauseAssistanceDevice(body));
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
      // OpenCode's OAuth client only requests scopes advertised here, so both
      // must be advertised for it to obtain remote assist. Actual remote control
      // still requires a session started on the device and its capability grants.
      scopes_supported: ["game-support:diagnostics", "game-support:remote-assist"],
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
      return json({ jsonrpc: "2.0", id, result: { protocolVersion: MCP_VERSION, capabilities: { tools: { listChanged: false } }, serverInfo: { name: "game-installer-support", version: "1.1.0" } } });
    }
    if (message.method === "tools/list") {
      const assistanceTools = new Set(["list_join_requests", "clear_expired_join_requests", "accept_join_request", "accept_join_requests", "deny_join_request", "deny_join_requests", "run_remote_assistance_batch", "list_remote_windows", "capture_remote_screen", "run_remote_diagnostic", "run_remote_command", "send_remote_input", "remote_accessibility", "get_remote_assistance_result", "pause_remote_control", "end_remote_assistance"]);
      const hasDiagnostics = supporter.scopes.includes("game-support:diagnostics");
      const hasAssistance = supporter.scopes.includes("game-support:remote-assist");
      const tools = TOOLS.filter((tool) => (tool.name === "pair_device" || tool.name === "list_devices") ||
        (assistanceTools.has(tool.name) ? hasAssistance : hasDiagnostics));
      return json({ jsonrpc: "2.0", id, result: { tools } });
    }
    if (message.method !== "tools/call") return json({ jsonrpc: "2.0", id, error: { code: -32601, message: "Method not found" } });
    try {
      const params = message.params || {};
      const result = await this.callTool(supporter, params.name, params.arguments || {});
      const content = result?.__mcp_content || [{ type: "text", text: JSON.stringify(result) }];
      const structuredContent = result?.__mcp_content ? result.structuredContent : result;
      return json({ jsonrpc: "2.0", id, result: { content, structuredContent } });
    } catch (error) {
      if (error instanceof HttpError) return json({ jsonrpc: "2.0", id, error: { code: error.status === 429 ? -32029 : -32000, message: error.message } });
      return json({ jsonrpc: "2.0", id, error: { code: -32603, message: "Support tool failed" } });
    }
  }

  async callTool(supporter, name, args) {
    const assistanceTools = new Set(["list_join_requests", "clear_expired_join_requests", "accept_join_request", "accept_join_requests", "deny_join_request", "deny_join_requests", "run_remote_assistance_batch", "list_remote_windows", "capture_remote_screen", "run_remote_diagnostic", "run_remote_command", "send_remote_input", "remote_accessibility", "get_remote_assistance_result", "pause_remote_control", "end_remote_assistance"]);
    const requiredScope = assistanceTools.has(name) ? "game-support:remote-assist" : "game-support:diagnostics";
    const pairingOrListing = name === "pair_device" || name === "list_devices";
    if (pairingOrListing ? !supporter.scopes.some((scope) => ["game-support:diagnostics", "game-support:remote-assist"].includes(scope)) : !supporter.scopes.includes(requiredScope)) throw new HttpError(403, `The ${requiredScope} permission is required`);
    switch (name) {
      case "pair_device": return this.claimPairing(supporter, args.pairing_code);
      case "list_join_requests": return { requests: await this.listJoinRequests(supporter) };
      case "clear_expired_join_requests": return this.clearExpiredJoinRequests(supporter);
      case "accept_join_request": return this.acceptJoinRequest(supporter, args.device_id, args.requested_capabilities);
      case "accept_join_requests": return this.acceptJoinRequests(supporter, args.requests);
      case "deny_join_request": return this.denyJoinRequest(supporter, args.device_id);
      case "deny_join_requests": return this.denyJoinRequests(supporter, args.device_ids);
      case "list_devices": return { devices: await this.listDevices(supporter) };
      case "run_remote_assistance_batch": return this.createAssistanceBatch(supporter, args.device_ids, args.task, args.parallel === true);
      case "request_diagnostics": return this.requestDiagnostics(supporter, args.device_id);
      case "get_diagnostics": return this.getDiagnostics(supporter, args.request_id);
      case "end_diagnostics_session": return this.endSupporterSession(supporter, args.device_id, "diagnostics");
      case "list_remote_windows": return this.createAssistanceTask(supporter, args.device_id, { type: "windows" });
      case "capture_remote_screen": return this.createAssistanceTask(supporter, args.device_id, { type: "screenshot", window_id: args.window_id || "" });
      case "run_remote_diagnostic": return this.createAssistanceTask(supporter, args.device_id, { type: "diagnostic", operation: args.operation });
      case "run_remote_command": return this.createAssistanceTask(supporter, args.device_id, { type: "command", command: args.command });
      case "send_remote_input": return this.createAssistanceTask(supporter, args.device_id, { type: "input", action: args.action, x: args.x, y: args.y, delta: args.delta, key: args.key, text: args.text });
      case "remote_accessibility": return this.createAssistanceTask(supporter, args.device_id, { type: "accessibility", action: args.action, bundle_id: args.bundle_id, process_id: args.process_id, snapshot_id: args.snapshot_id, element_id: args.element_id, value: args.value });
      case "get_remote_assistance_result": return this.getAssistanceResult(supporter, args.request_id);
      case "pause_remote_control": return this.pauseRemoteControl(supporter, args.device_id);
      case "end_remote_assistance": return this.endSupporterSession(supporter, args.device_id, "assistance");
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
    const deviceLabel = String(body.device_label || "").trim().slice(0, 120) || "Windows PC";
    const personName = String(body.person_name || "").trim().slice(0, 120);
    const initialRequested = body.requested_capabilities && typeof body.requested_capabilities === "object" && !Array.isArray(body.requested_capabilities) ? body.requested_capabilities : {};
    const sessionMode = body.session_mode === "assistance" ? "assistance" : "diagnostics";
    const platform = ["macOS", "Windows"].includes(body.platform) ? body.platform : "unknown";
    if (!gameId || !gameName) throw new HttpError(400, "Select a game before starting support");
    const waitingRoom = sessionMode === "assistance" && body.waiting_room === true;
    const deviceId = crypto.randomUUID();
    const code = waitingRoom ? null : randomToken(12);
    const deviceToken = waitingRoom ? randomToken(32) : null;
    const codeHash = code ? await sha256(code) : null;
    const now = this.now();
    await this.storage.put(`device:${deviceId}`, {
      device_id: deviceId, game_id: gameId, game_name: gameName, device_label: deviceLabel, person_name: personName, session_mode: sessionMode, platform, grants: { screen: false, commands: false, repair: false, control: false }, control_paused: true, status: waitingRoom ? "waiting" : "pairing",
      pair_hash: codeHash, pair_expires_at: now + PAIR_TTL_MS, pairing_request_id: null,
      token_hash: deviceToken ? await sha256(deviceToken) : null, owner_sub: null, owner_name: null, requested_capabilities: { screen: initialRequested.screen === true, commands: initialRequested.commands === true, repair: initialRequested.repair === true, control: initialRequested.control === true }, created_at: now,
      last_seen: now, session_expires_at: null, pending_request: null,
    });
    if (codeHash) await this.storage.put(`pair:${codeHash}`, { device_id: deviceId, expires_at: now + PAIR_TTL_MS });
    if (deviceToken) await this.storage.put(`credential:${await sha256(deviceToken)}`, deviceId);
    await this.scheduleAlarm(now + PAIR_TTL_MS);
    return waitingRoom
      ? { device_id: deviceId, device_token: deviceToken, status: "waiting", expires_in_seconds: PAIR_TTL_MS / 1000 }
      : { device_id: deviceId, pairing_code: code, expires_in_seconds: PAIR_TTL_MS / 1000 };
  }

  async listJoinRequests(supporter) {
    const rows = await this.storage.list({ prefix: "device:" });
    const now = this.now();
    return [...rows.values()].filter((d) => d.session_mode === "assistance" && d.pair_expires_at > now &&
      (d.status === "waiting" || (d.status === "consent_pending" && d.owner_sub === supporter.sub)))
      .map((d) => ({ device_id: d.device_id, status: d.status === "waiting" ? "waiting" : "awaiting_device_approval", person_name: d.person_name || "", game_id: d.game_id, game_name: d.game_name, device_label: d.device_label || "Windows PC", platform: d.platform || "unknown", session_mode: d.session_mode, requested_capabilities: d.requested_capabilities || {}, created_at: d.created_at, expires_at: d.pair_expires_at }));
  }

  async clearExpiredJoinRequests(supporter) {
    const now = this.now();
    const rows = await this.storage.list({ prefix: "device:" });
    let cleared = 0;
    for (const [key, device] of rows) {
      const expiredRequest = device.session_mode === "assistance" && device.pair_expires_at != null && device.pair_expires_at <= now &&
        ((device.status === "waiting") || (device.status === "consent_pending" && device.owner_sub === supporter.sub) ||
         (device.status === "expired" && (!device.owner_sub || device.owner_sub === supporter.sub)));
      if (!expiredRequest) continue;
      if (device.status !== "expired") await this.finishDevice(device, "expired");
      await this.storage.delete(key);
      cleared += 1;
    }
    return { cleared };
  }

  async acceptJoinRequest(supporter, deviceId, requestedCapabilities) {
    if (typeof deviceId !== "string" || deviceId.length > 64) throw new HttpError(400, "Device ID is invalid");
    const device = await this.storage.get(`device:${deviceId}`);
    if (!device || device.session_mode !== "assistance" || device.pair_expires_at <= this.now()) throw new HttpError(404, "Waiting request was not found or has expired");
    if (device.status === "consent_pending" && device.owner_sub === supporter.sub) return { request_id: device.pairing_request_id, device_id: device.device_id, status: "awaiting_device_approval" };
    if (device.status !== "waiting") throw new HttpError(404, "Waiting request was not found or has expired");
    device.status = "consent_pending";
    device.owner_sub = supporter.sub;
    device.owner_name = supporter.displayName;
    if (requestedCapabilities && typeof requestedCapabilities === "object" && !Array.isArray(requestedCapabilities)) {
      device.requested_capabilities = { screen: requestedCapabilities.screen === true, commands: requestedCapabilities.commands === true, repair: requestedCapabilities.repair === true, control: requestedCapabilities.control === true };
    }
    device.pairing_request_id = crypto.randomUUID();
    await this.storage.put(`device:${device.device_id}`, device);
    await this.scheduleAlarm(device.pair_expires_at);
    return { request_id: device.pairing_request_id, device_id: device.device_id, status: "awaiting_device_approval" };
  }

  async acceptJoinRequests(supporter, requests) {
    if (!Array.isArray(requests) || requests.length < 1 || requests.length > 10 || requests.some((entry) => !entry || typeof entry.device_id !== "string") || new Set(requests.map((entry) => entry.device_id)).size !== requests.length) throw new HttpError(400, "Select one to ten distinct waiting requests");
    const results = [];
    for (const entry of requests) {
      try { results.push(await this.acceptJoinRequest(supporter, entry.device_id, entry.requested_capabilities)); }
      catch (error) { results.push({ device_id: entry.device_id, status: "skipped", reason: error instanceof HttpError ? error.message : "Request could not be accepted" }); }
    }
    return { mode: "serial", results };
  }

  async denyJoinRequest(supporter, deviceId) {
    if (typeof deviceId !== "string" || deviceId.length > 64) throw new HttpError(400, "Device ID is invalid");
    const device = await this.storage.get(`device:${deviceId}`);
    if (!device || device.session_mode !== "assistance" || !["waiting", "consent_pending"].includes(device.status) || (device.status === "consent_pending" && device.owner_sub !== supporter.sub) || device.pair_expires_at <= this.now()) throw new HttpError(404, "Waiting request was not found or has expired");
    await this.finishDevice(device, "declined");
    return { status: "declined", device_id: deviceId };
  }

  async denyJoinRequests(supporter, deviceIds) {
    if (!Array.isArray(deviceIds) || deviceIds.length < 1 || deviceIds.length > 10 || deviceIds.some((id) => typeof id !== "string") || new Set(deviceIds).size !== deviceIds.length) throw new HttpError(400, "Select one to ten distinct waiting requests");
    const results = [];
    for (const id of deviceIds) {
      try { results.push(await this.denyJoinRequest(supporter, id)); }
      catch (error) { results.push({ device_id: id, status: "skipped", reason: error instanceof HttpError ? error.message : "Request could not be denied" }); }
    }
    return { mode: "serial", results };
  }

  async claimPairing(supporter, code) {
    if (typeof code !== "string" || code.length < 12 || code.length > 80) throw new HttpError(400, "Pairing code is invalid or expired");
    const codeHash = await sha256(code);
    const claimKey = `claim:${codeHash}`;
    const priorClaim = await this.storage.get(claimKey);
    if (priorClaim) {
      if (priorClaim.owner_sub !== supporter.sub) throw new HttpError(403, "This code is claimed by another supporter");
      const existing = await this.storage.get(`device:${priorClaim.device_id}`);
      if (existing?.status === "consent_pending") {
        return { request_id: existing.pairing_request_id, device_id: existing.device_id, status: "awaiting_device_approval" };
      }
      if (existing?.status === "active") throw new HttpError(409, "This pairing code has already been used");
      throw new HttpError(409, "The device owner declined or ended pairing");
    }
    await this.takeRate(`pair-claim:${await sha256(supporter.sub)}`, 20, 10 * 60_000);
    await this.takeRate(`pair-code:${codeHash}`, 5, PAIR_TTL_MS);
    const index = await this.storage.get(`pair:${codeHash}`);
    if (!index || index.expires_at <= this.now()) throw new HttpError(400, "Pairing code is invalid or expired");
    const key = `device:${index.device_id}`;
    const device = await this.storage.get(key);
    if (!device || device.status !== "pairing" || device.pair_hash !== codeHash) throw new HttpError(409, "Pairing code has already been used");
    const pairingScope = device.session_mode === "assistance" ? "game-support:remote-assist" : "game-support:diagnostics";
    if (!supporter.scopes.includes(pairingScope)) throw new HttpError(403, `The ${pairingScope} permission is required to pair this session`);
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
    if ((device.status === "waiting" || device.status === "pairing" || device.status === "consent_pending") && device.pair_expires_at <= now) {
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
      return { event: { type: "pairing_request", request_id: device.pairing_request_id, supporter_name: device.owner_name, person_name: device.person_name || "", device_label: device.device_label || "Windows PC", requested_capabilities: device.requested_capabilities || {}, game_name: device.game_name, session_mode: device.session_mode } };
    }
    if (device.status === "active" && device.pending_request) {
      const task = await this.storage.get(`assistance:${device.pending_request}`);
      if (task && device.control_paused && task.status === "pending") {
        task.status = "rejected"; device.pending_request = null;
        await this.storage.put(`assistance:${task.request_id}`, task);
        await this.storage.put(`device:${device.device_id}`, device);
      }
      if (task && task.status === "pending") {
        await this.scheduleAlarm(task.expires_at);
        return { event: { type: "assistance_request", request_id: task.request_id, task: task.task, expires_at: task.expires_at }, control_paused: device.control_paused };
      }
      const request = await this.storage.get(`request:${device.pending_request}`);
      if (request?.status === "pending") {
        await this.scheduleAlarm(request.expires_at);
        return { event: { type: "diagnostics_request", request_id: request.request_id, game_name: device.game_name } };
      }
    }
    await this.scheduleAlarm(device.session_expires_at || device.pair_expires_at);
    return { event: null, status: device.status, control_paused: device.control_paused };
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
    const priorCodeHash = device.pair_hash;
    device.status = "active";
    const isAssistance = device.session_mode === "assistance";
    // Capabilities are explicitly selected by the device owner at pairing.
    // Diagnostics-only sessions never inherit assistance permissions.
    const requested = body.grants && typeof body.grants === "object" ? body.grants : {};
    device.grants = isAssistance
      ? { screen: requested.screen === true, commands: requested.commands === true, repair: requested.repair === true, control: requested.control === true }
      : { screen: false, commands: false, repair: false, control: false };
    device.control_paused = !isAssistance;
    device.pair_hash = null;
    device.pair_expires_at = null;
    device.token_hash = tokenHash;
    device.last_seen = this.now();
    device.session_expires_at = this.now() + SESSION_TTL_MS;
    await this.storage.put(`device:${device.device_id}`, device);
    await this.storage.put(`credential:${tokenHash}`, device.device_id);
    if (priorCodeHash) {
      await this.storage.delete(`pair:${priorCodeHash}`);
      await this.storage.delete(`claim:${priorCodeHash}`);
    }
    await this.scheduleAlarm(device.session_expires_at);
    return { status: "active" };
  }

  async cancelPairing(body) {
    const device = await this.deviceFromCredential(body);
    if (!["waiting", "pairing", "consent_pending"].includes(device.status)) throw new HttpError(409, "Pairing is no longer pending");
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
    if (device.session_mode === "assistance") throw new HttpError(403, "Diagnostics reports require a diagnostics-only session");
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

  async endSupporterSession(supporter, deviceId, expectedMode = "diagnostics") {
    const device = await this.ownedActiveDevice(supporter, deviceId);
    if ((device.session_mode || "diagnostics") !== expectedMode) throw new HttpError(403, `This is not a ${expectedMode}-only session`);
    await this.finishDevice(device, "ended");
    return { status: "ended", device_id: device.device_id };
  }

  async listDevices(supporter) {
    const rows = await this.storage.list({ prefix: "device:" });
    const now = this.now();
    const devices = [];
    for (const d of rows.values()) {
      if (d.status !== "active" || d.owner_sub !== supporter.sub || d.session_expires_at <= now ||
          !((d.session_mode === "assistance" && supporter.scopes.includes("game-support:remote-assist")) ||
            ((d.session_mode || "diagnostics") === "diagnostics" && supporter.scopes.includes("game-support:diagnostics")))) continue;
      const pending = d.pending_request ? await this.storage.get(`assistance:${d.pending_request}`) : null;
      devices.push({ device_id: d.device_id, person_name: d.person_name || "", device_label: d.device_label || "Windows PC", game_id: d.game_id, game_name: d.game_name, status: d.status, session_mode: d.session_mode, platform: d.platform || "unknown", grants: d.grants, control_paused: d.control_paused, current_action: pending?.status === "pending" || pending?.status === "approved" ? pending.task?.type || "action" : null });
    }
    return devices;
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

  async createAssistanceTask(supporter, deviceId, task) {
    const device = await this.ownedActiveDevice(supporter, deviceId);
    if (device.session_mode !== "assistance") throw new HttpError(403, "This is a diagnostics-only session");
    if (device.control_paused) throw new HttpError(403, "Remote access is paused on the device");
    if (task.type === "windows" && !device.grants.screen) throw new HttpError(403, "The device owner has not enabled window sharing");
    if (task.type === "screenshot" && !device.grants.screen) throw new HttpError(403, "The device owner has not enabled screen sharing");
    if (task.type === "diagnostic" && (!device.grants.commands || !["system_summary", "visible_windows", "running_processes"].includes(task.operation))) throw new HttpError(403, "This diagnostic operation is not enabled for the session");
    if (task.type === "command" && (!device.grants.repair || typeof task.command !== "string" || !task.command.trim() || task.command.length > 4000 || task.command.includes("\0"))) throw new HttpError(403, "Remote commands are not enabled or the command is invalid");
    if (task.type === "game") {
      if (device.platform !== "Windows") throw new HttpError(403, "Game Installer actions are available only on Windows");
      if (!device.grants.repair) throw new HttpError(403, "Game Installer actions require the owner's repair-command grant");
      if (!["search", "availability", "install", "update", "launch", "status"].includes(task.operation)) throw new HttpError(400, "Game Installer operation is not supported");
      if (task.game_id !== undefined && (typeof task.game_id !== "string" || task.game_id.length > 128 || task.game_id.includes("\0"))) throw new HttpError(400, "Game ID is invalid");
      if (task.query !== undefined && (typeof task.query !== "string" || task.query.length > 120 || task.query.includes("\0"))) throw new HttpError(400, "Game search query is invalid");
      if (!["search", "status"].includes(task.operation) && (!task.game_id || !task.game_id.trim())) throw new HttpError(400, "This Game Installer operation requires a game ID");
    }
    if (!["windows", "screenshot", "diagnostic", "command", "input", "accessibility", "game"].includes(task.type)) throw new HttpError(400, "Assistance action is not supported");
    if (task.type === "input" && !device.grants.control) throw new HttpError(403, "The device owner has not enabled interactive control");
    if (task.type === "accessibility" && !device.grants.control) throw new HttpError(403, "The device owner has not enabled interactive control");
    if (task.type === "accessibility" && device.platform !== "macOS") throw new HttpError(403, "App-scoped Accessibility control is available only for macOS sessions");
    if (task.type === "screenshot" && task.window_id && !/^\d{1,20}$/.test(task.window_id)) throw new HttpError(400, "Window id is invalid");
    if (task.type === "input" && !["click", "move", "scroll", "key", "text"].includes(task.action)) throw new HttpError(400, "Input action is not supported");
    if (task.type === "input" && task.action === "text" && (typeof task.text !== "string" || !task.text.length || task.text.length > 200)) throw new HttpError(400, "Text input must be 1 to 200 characters");
    if (task.type === "input" && task.action === "key" && !["ENTER", "ESC", "TAB", "SPACE", "BACKSPACE", "DELETE", "UP", "DOWN", "LEFT", "RIGHT", "HOME", "END", "CTRL+L", "CTRL+C", "CTRL+V"].includes(task.key)) throw new HttpError(400, "Keyboard key is not in the supported list");
    if (task.type === "input" && ["click", "move"].includes(task.action) && (!Number.isInteger(task.x) || !Number.isInteger(task.y) || task.x < 0 || task.y < 0 || task.x > 10000 || task.y > 10000)) throw new HttpError(400, "Mouse coordinates are invalid");
    if (task.type === "input" && task.action === "scroll" && (!Number.isInteger(task.delta) || task.delta < -1200 || task.delta > 1200)) throw new HttpError(400, "Scroll amount is invalid");
    if (task.type === "accessibility") {
      if (!["list_apps", "observe", "press", "set_value"].includes(task.action)) throw new HttpError(400, "Accessibility action is not supported");
      if (task.action !== "list_apps" && (typeof task.bundle_id !== "string" || !/^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)+$/.test(task.bundle_id) || task.bundle_id.length > 255)) throw new HttpError(400, "App bundle ID is invalid");
      if (task.process_id !== undefined && (!Number.isInteger(task.process_id) || task.process_id < 1 || task.process_id > 2147483647)) throw new HttpError(400, "App process ID is invalid");
      if (["press", "set_value"].includes(task.action) && (typeof task.snapshot_id !== "string" || task.snapshot_id.length > 64 || typeof task.element_id !== "string" || !/^w\d+(?:\.\d+)*$/.test(task.element_id))) throw new HttpError(400, "Accessibility element reference is invalid");
      if (task.action === "set_value" && (typeof task.value !== "string" || task.value.length > 1000 || task.value.includes("\0"))) throw new HttpError(400, "Accessibility value is invalid");
    }
    if (device.pending_request) {
      const previous = await this.storage.get(`assistance:${device.pending_request}`);
      if (!previous || previous.expires_at <= this.now() || ["read", "rejected", "expired"].includes(previous.status)) {
        if (previous?.status === "pending") {
          previous.status = "expired";
          previous.result = null;
          await this.storage.put(`assistance:${previous.request_id}`, previous);
        }
        device.pending_request = null;
        await this.storage.put(`device:${device.device_id}`, device);
      } else {
        throw new HttpError(409, "Another assistance action is still pending");
      }
    }
    await this.takeRate(`assist:${device.device_id}`, task.type === "input" ? 90 : 20, 60_000);
    const now = this.now();
    const request = { request_id: crypto.randomUUID(), device_id: device.device_id, owner_sub: supporter.sub, task, status: "pending", created_at: now, expires_at: now + ASSISTANCE_TTL_MS, result: null };
    device.pending_request = request.request_id;
    await this.storage.put(`device:${device.device_id}`, device);
    await this.storage.put(`assistance:${request.request_id}`, request);
    await this.scheduleAlarm(request.expires_at);
    return { request_id: request.request_id, status: "awaiting_device_approval", task, expires_in_seconds: ASSISTANCE_TTL_MS / 1000 };
  }

  async createAssistanceBatch(supporter, deviceIds, task, parallel = false) {
    if (!Array.isArray(deviceIds) || deviceIds.length < 1 || deviceIds.length > 10 || new Set(deviceIds).size !== deviceIds.length || deviceIds.some((id) => typeof id !== "string" || id.length > 64)) throw new HttpError(400, "Select between one and ten distinct devices");
    if (!task || typeof task !== "object" || Array.isArray(task) || typeof task.type !== "string") throw new HttpError(400, "Batch task is invalid");
    const run = async (deviceId) => {
      let identity = { device_id: deviceId };
      try {
        const device = await this.ownedActiveDevice(supporter, deviceId);
        identity = { device_id: deviceId, person_name: device.person_name || "", device_label: device.device_label || "Windows PC", game_name: device.game_name };
        return { ...identity, ...(await this.createAssistanceTask(supporter, deviceId, { ...task })) };
      } catch (error) { return { ...identity, status: "skipped", reason: error instanceof HttpError ? error.message : "Action could not be queued" }; }
    };
    const results = [];
    if (parallel) results.push(...await Promise.all(deviceIds.map(run)));
    else for (const id of deviceIds) results.push(await run(id));
    return { mode: parallel ? "parallel" : "serial", results };
  }

  async assistanceDecision(body) {
    const device = await this.deviceFromCredential(body);
    if (device.status !== "active" || device.pending_request !== body.request_id) throw new HttpError(409, "Assistance action is no longer active");
    const request = await this.storage.get(`assistance:${body.request_id}`);
    if (!request || request.device_id !== device.device_id || request.expires_at <= this.now()) throw new HttpError(409, "Assistance action expired");
    if (request.status === "approved" && body.allow) return { status: "approved", task: request.task };
    if (request.status === "rejected" && !body.allow) return { status: "rejected" };
    if (request.status !== "pending") throw new HttpError(409, "Assistance action expired");
    if (!body.allow) {
      request.status = "rejected"; device.pending_request = null;
      await this.storage.put(`assistance:${request.request_id}`, request); await this.storage.put(`device:${device.device_id}`, device);
      return { status: "rejected" };
    }
    if (device.control_paused) throw new HttpError(403, "Remote access is paused on the device");
    if (["input", "accessibility"].includes(request.task.type) && !device.grants.control) throw new HttpError(403, "Interactive control is not active");
    if (["windows", "screenshot"].includes(request.task.type) && !device.grants.screen) throw new HttpError(403, "Screen sharing is not enabled");
    if (request.task.type === "diagnostic" && !device.grants.commands) throw new HttpError(403, "Diagnostic operations are not enabled");
    if (request.task.type === "command" && !device.grants.repair) throw new HttpError(403, "Remote commands are not enabled");
    if (request.task.type === "game" && (device.platform !== "Windows" || !device.grants.repair)) throw new HttpError(403, "Game Installer actions are not enabled for this device");
    request.status = "approved";
    await this.storage.put(`assistance:${request.request_id}`, request);
    return { status: "approved", task: request.task };
  }

  async publishAssistanceResult(body) {
    const serialized = JSON.stringify(body.result);
    if (encoder.encode(serialized).byteLength > MAX_ASSISTANCE_RESULT_BYTES) throw new HttpError(413, "Assistance result exceeds the size limit");
    const device = await this.deviceFromCredential(body);
    const request = await this.storage.get(`assistance:${body.request_id}`);
    if (!request || request.device_id !== device.device_id || device.status !== "active" || request.expires_at <= this.now()) throw new HttpError(403, "The device owner has not approved this assistance action");
    const resultHash = await sha256(serialized);
    if (request.status === "ready" && request.result_hash === resultHash) return { status: "ready" };
    if (request.status !== "approved") throw new HttpError(403, "The device owner has not approved this assistance action");
    request.result = body.result;
    request.result_hash = resultHash;
    request.status = "ready";
    request.expires_at = this.now() + ASSISTANCE_TTL_MS;
    if (device.pending_request === request.request_id) device.pending_request = null;
    await this.storage.put(`assistance:${request.request_id}`, request);
    await this.storage.put(`device:${device.device_id}`, device);
    await this.scheduleAlarm(request.expires_at);
    return { status: "ready" };
  }

  async getAssistanceResult(supporter, requestId) {
    const request = await this.storage.get(`assistance:${requestId}`);
    if (!request || request.owner_sub !== supporter.sub || request.expires_at <= this.now()) throw new HttpError(404, "Assistance result was not found or has expired");
    if (request.status !== "ready") return { status: request.status, result: null };
    const result = request.result;
    request.result = null; request.status = "read";
    await this.storage.put(`assistance:${requestId}`, request);
    if (result && ["image/png", "image/jpeg"].includes(result.mime_type) && typeof result.data_base64 === "string") {
      return { __mcp_content: [{ type: "image", mimeType: result.mime_type, data: result.data_base64 }], structuredContent: { status: "ready", description: result.description || "Remote screenshot" } };
    }
    return { status: "ready", result };
  }

  async pauseAssistanceDevice(body) {
    const device = await this.deviceFromCredential(body);
    if (device.status !== "active") throw new HttpError(409, "Assistance session is not active");
    device.control_paused = body.paused !== false;
    await this.storage.put(`device:${device.device_id}`, device);
    if (device.pending_request) {
      const request = await this.storage.get(`assistance:${device.pending_request}`);
      if (request && ["pending", "approved"].includes(request.status)) {
        request.status = "rejected";
        request.result = null;
        await this.storage.put(`assistance:${request.request_id}`, request);
      }
      device.pending_request = null;
      await this.storage.put(`device:${device.device_id}`, device);
    }
    return { status: device.control_paused ? "paused" : "active" };
  }

  async pauseRemoteControl(supporter, deviceId) {
    const device = await this.ownedActiveDevice(supporter, deviceId);
    if (device.session_mode !== "assistance") throw new HttpError(403, "This is a diagnostics-only session");
    device.control_paused = true;
    if (device.pending_request) {
      const request = await this.storage.get(`assistance:${device.pending_request}`);
      if (request?.status === "pending") { request.status = "rejected"; device.pending_request = null; await this.storage.put(`assistance:${request.request_id}`, request); }
    }
    await this.storage.put(`device:${device.device_id}`, device);
    return { status: "paused" };
  }

  async finishDevice(device, status) {
    const priorCode = device.pair_hash;
    const priorToken = device.token_hash;
    device.status = status;
    device.pair_hash = null;
    device.token_hash = null;
    device.pending_request = null;
    device.session_expires_at = this.now() + REPORT_TTL_MS;
    device.control_paused = true;
    await this.storage.put(`device:${device.device_id}`, device);
    if (priorCode) {
      await this.storage.delete(`pair:${priorCode}`);
      await this.storage.delete(`claim:${priorCode}`);
    }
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
    const assistance = await this.storage.list({ prefix: "assistance:" });
    for (const [key, request] of assistance) {
      if (request.device_id === device.device_id) {
        request.status = status === "declined" ? "rejected" : "expired";
        request.result = null;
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
    if ((["waiting", "pairing", "consent_pending"].includes(device.status) && device.pair_expires_at <= now) ||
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
    for (const [key, request] of await this.storage.list({ prefix: "assistance:" })) {
      if (request.expires_at <= now || ["read", "rejected", "expired"].includes(request.status)) {
        const device = await this.storage.get(`device:${request.device_id}`);
        if (device?.pending_request === request.request_id) {
          device.pending_request = null;
          await this.storage.put(`device:${device.device_id}`, device);
        }
        request.result = null;
        await this.storage.delete(key);
      }
    }
    for (const [key, rate] of await this.storage.list({ prefix: "rate:" })) if (rate.expires_at <= now) await this.storage.delete(key);
    const candidates = [];
    for (const [, device] of await this.storage.list({ prefix: "device:" })) {
      if (["waiting", "pairing", "consent_pending"].includes(device.status)) candidates.push(device.pair_expires_at);
      if (device.status === "active") candidates.push(device.session_expires_at);
      if (["ended", "expired", "declined"].includes(device.status)) candidates.push(device.session_expires_at);
    }
    for (const [, request] of await this.storage.list({ prefix: "request:" })) candidates.push(request.report_expires_at || request.expires_at);
    for (const [, request] of await this.storage.list({ prefix: "assistance:" })) candidates.push(request.expires_at);
    for (const [, rate] of await this.storage.list({ prefix: "rate:" })) candidates.push(rate.expires_at);
    if (candidates.length) await this.state.storage.setAlarm(Math.min(...candidates));
    else await this.state.storage.deleteAlarm?.();
  }
}
