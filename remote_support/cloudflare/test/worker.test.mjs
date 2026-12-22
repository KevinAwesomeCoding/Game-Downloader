import assert from "node:assert/strict";
import { createServer } from "node:http";
import { once } from "node:events";
import { test, before, beforeEach, after } from "node:test";
import worker, { SupportBroker } from "../src/index.mjs";

class MemoryStorage {
  constructor() { this.values = new Map(); this.alarmAt = null; }
  async get(key) { return this.values.get(key); }
  async put(key, value) { this.values.set(key, structuredClone(value)); }
  async delete(key) { return this.values.delete(key); }
  async list({ prefix = "" } = {}) {
    return new Map([...this.values.entries()].filter(([key]) => key.startsWith(prefix)).map(([key, value]) => [key, structuredClone(value)]));
  }
  async transaction(callback) { return callback(this); }
  async getAlarm() { return this.alarmAt; }
  async setAlarm(timestamp) { this.alarmAt = timestamp; }
  async deleteAlarm() { this.alarmAt = null; }
}

const base64url = (bytes) => Buffer.from(bytes).toString("base64url");
const keyPair = await crypto.subtle.generateKey(
  { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
  true, ["sign", "verify"],
);
const publicJwk = { ...(await crypto.subtle.exportKey("jwk", keyPair.publicKey)), kid: "test-key", use: "sig", alg: "RS256" };
let currentTime = Date.now();
const ownerSubject = "auth0|support-owner";
const env = {
  OAUTH_ISSUER: "https://login.example.test/",
  OAUTH_AUDIENCE: "game-installer-support",
  OAUTH_ALLOWED_SUB: ownerSubject,
  OAUTH_SCOPE: "game-support:diagnostics",
  OAUTH_JWKS: JSON.stringify({ keys: [publicJwk] }),
  OAUTH_SCOPE: "game-support:diagnostics",
  MCP_RESOURCE_URL: "https://support.example.test",
  __TEST_CLOCK: () => currentTime,
};
let broker;
let origin;
let server;
let testClientIp = "127.0.0.1";
let testIpCounter = 1;

async function accessToken(sub = ownerSubject, scope = env.OAUTH_SCOPE, audience = env.OAUTH_AUDIENCE) {
  const claims = { iss: env.OAUTH_ISSUER, aud: audience, sub, email: "supporter@example.test", email_verified: true, scope, iat: Math.floor(currentTime / 1000), exp: Math.floor(currentTime / 1000) + 3600 };
  const head = base64url(Buffer.from(JSON.stringify({ alg: "RS256", typ: "JWT", kid: "test-key" })));
  const body = base64url(Buffer.from(JSON.stringify(claims)));
  const signed = `${head}.${body}`;
  const signature = await crypto.subtle.sign({ name: "RSASSA-PKCS1-v1_5" }, keyPair.privateKey, new TextEncoder().encode(signed));
  return `${signed}.${base64url(signature)}`;
}

async function post(path, payload, token) {
  const response = await fetch(`${origin}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Test-Client-IP": testClientIp, ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify(payload),
  });
  const data = response.status === 202 ? null : await response.json();
  if (!response.ok) {
    const error = new Error(data?.error || data?.message || `HTTP ${response.status}`);
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return data;
}

async function tool(name, args = {}, tokenPromise = accessToken()) {
  const token = await tokenPromise;
  const response = await post("/mcp", { jsonrpc: "2.0", id: crypto.randomUUID(), method: "tools/call", params: { name, arguments: args } }, token);
  if (response.error) {
    const error = new Error(response.error.message);
    error.status = 400;
    throw error;
  }
  return response.result.structuredContent;
}

async function pairDevice(gameId = "puzzle", gameName = "Puzzle Game", platform = "Windows") {
  const pairing = await post("/v1/device/pairing", { game_id: gameId, game_name: gameName, platform });
  const claimed = await tool("pair_device", { pairing_code: pairing.pairing_code });
  const device = new DeviceClient(pairing.pairing_code);
  const event = (await device.poll()).event;
  const token = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await device.decidePairing(event.request_id, true, token);
  return { pairing, claimed, device, token };
}

async function pairAssistance(gameId = "auto", gameName = "Auto Game", grants = { screen: true, commands: true, repair: true, control: true }, platform = "Windows") {
  const pairing = await post("/v1/device/pairing", { game_id: gameId, game_name: gameName, session_mode: "assistance", platform });
  const pending = new DeviceClient(pairing.pairing_code);
  await tool("pair_device", { pairing_code: pairing.pairing_code }, accessToken(ownerSubject, "game-support:remote-assist"));
  const event = (await pending.poll()).event;
  const token = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await pending.decidePairing(event.request_id, true, token, grants);
  const device = new DeviceClient(); device.deviceToken = token;
  return { pairing, device, token };
}

class DeviceClient {
  constructor(pairingCode) { this.pairingCode = pairingCode; this.deviceToken = null; }
  credential() { return this.deviceToken ? { device_token: this.deviceToken } : { pairing_code: this.pairingCode }; }
  poll() { return post("/v1/device/poll", this.credential()); }
  async decidePairing(requestId, allow, deviceToken, grants) {
    const result = await post("/v1/device/pairing-decision", { ...this.credential(), request_id: requestId, allow, device_token: deviceToken, grants });
    if (allow) { this.deviceToken = deviceToken; this.pairingCode = null; }
    return result;
  }
  decideDiagnostics(requestId, allow, includeLogs = false) {
    return post("/v1/device/diagnostics-decision", { ...this.credential(), request_id: requestId, allow, include_logs: includeLogs });
  }
  publish(requestId, report) { return post("/v1/device/report", { ...this.credential(), request_id: requestId, report }); }
  end() { return post("/v1/device/end", this.credential()); }
  assistanceDecision(requestId, allow) { return post("/v1/device/assistance-decision", { ...this.credential(), request_id: requestId, allow }); }
  assistanceResult(requestId, result) { return post("/v1/device/assistance-result", { ...this.credential(), request_id: requestId, result }); }
  pause(paused = true) { return post("/v1/device/assistance-pause", { ...this.credential(), paused }); }
}

const reportFixture = (gameId = "puzzle", withLogs = false) => ({
  schema_version: 1,
  collected_at_utc: new Date(currentTime).toISOString(),
  game: { id: gameId, name: "Puzzle Game", install_folder_name: "Puzzle Game", executable_name: "Puzzle.exe", install_folder_found: true },
  system: { os: "Windows 11", architecture: "AMD64", python: "3.11", processor: "Test CPU", memory_gb: 16 },
  crash_dumps: [],
  ...(withLogs ? { app_logs: { installer: "sanitized test log" } } : {}),
});

before(async () => {
  const storage = new MemoryStorage();
  broker = new SupportBroker({ storage }, env);
  env.BROKER = {
    idFromName: (name) => name,
    get: () => ({ fetch: (request) => broker.fetch(request) }),
  };
  server = createServer(async (incoming, outgoing) => {
    const chunks = [];
    for await (const chunk of incoming) chunks.push(chunk);
    const headers = new Headers();
    for (const [key, value] of Object.entries(incoming.headers)) if (typeof value === "string") headers.set(key, value);
    headers.set("CF-Connecting-IP", headers.get("X-Test-Client-IP") || incoming.socket.remoteAddress || "127.0.0.1");
    try {
      const body = chunks.length ? Buffer.concat(chunks) : undefined;
      const request = new Request(`http://${incoming.headers.host}${incoming.url}`, { method: incoming.method, headers, ...(body ? { body } : {}) });
      const response = await worker.fetch(request, env);
      outgoing.writeHead(response.status, Object.fromEntries(response.headers.entries()));
      outgoing.end(await response.text());
    } catch {
      outgoing.writeHead(500);
      outgoing.end("{}");
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  origin = `http://127.0.0.1:${server.address().port}`;
});

beforeEach(() => { testClientIp = `192.0.2.${testIpCounter++}`; });

after(async () => {
  server.close();
  await once(server, "close");
});

test("two separate clients pair, approve a report, retrieve it once, then disconnect", async () => {
  const { pairing, claimed, device, token } = await pairDevice();
  assert.equal(claimed.status, "awaiting_device_approval");
  assert.equal((await tool("list_devices")).devices.length, 1);

  const request = await tool("request_diagnostics", { device_id: pairing.device_id });
  const eventA = (await device.poll()).event;
  const eventB = (await device.poll()).event;
  assert.equal(eventA.request_id, eventB.request_id, "reconnect/poll repeats the unacknowledged prompt");
  await device.decideDiagnostics(request.request_id, true, false);
  await device.decideDiagnostics(request.request_id, true, false);
  const report = reportFixture();
  await device.publish(request.request_id, report);
  await device.publish(request.request_id, report);

  assert.deepEqual(await tool("get_diagnostics", { request_id: request.request_id }), { status: "ready", report });
  assert.equal((await tool("get_diagnostics", { request_id: request.request_id })).status, "read");
  assert.equal((await device.end()).status, "ended");
  assert.equal((await tool("list_devices")).devices.length, 0);
  await assert.rejects(() => post("/v1/device/poll", { device_token: token }), { status: 401 });
});

test("expired pairing code cannot be claimed", async () => {
  const pairing = await post("/v1/device/pairing", { game_id: "expire", game_name: "Expire Game" });
  currentTime += 5 * 60 * 1000 + 1;
  await assert.rejects(() => tool("pair_device", { pairing_code: pairing.pairing_code }), { status: 400 });
});

test("device can reject pairing and every report independently", async () => {
  const pairing = await post("/v1/device/pairing", { game_id: "decline", game_name: "Decline Game" });
  await tool("pair_device", { pairing_code: pairing.pairing_code });
  const pending = new DeviceClient(pairing.pairing_code);
  const pairEvent = (await pending.poll()).event;
  await pending.decidePairing(pairEvent.request_id, false);
  assert.equal((await tool("list_devices")).devices.length, 0);

  const { pairing: activePair, device } = await pairDevice("approved", "Approved Game");
  const request = await tool("request_diagnostics", { device_id: activePair.device_id });
  const event = (await device.poll()).event;
  await device.decideDiagnostics(event.request_id, false);
  await assert.rejects(() => device.publish(request.request_id, reportFixture("approved")), { status: 409 });
  assert.equal((await tool("get_diagnostics", { request_id: request.request_id })).status, "rejected");
});

test("OAuth auth, resource challenge, and owner isolation reject unauthorized supporters", async () => {
  const response = await fetch(`${origin}/mcp`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list" }) });
  assert.equal(response.status, 401);
  assert.match(response.headers.get("www-authenticate"), /oauth-protected-resource/);
  const otherToken = await accessToken("auth0|other-user");
  const wrongOwner = await fetch(`${origin}/mcp`, { method: "POST", headers: { Authorization: `Bearer ${otherToken}`, "Content-Type": "application/json" }, body: JSON.stringify({ jsonrpc: "2.0", id: 2, method: "tools/list" }) });
  assert.equal(wrongOwner.status, 401);
  const diagnosticTools = await post("/mcp", { jsonrpc: "2.0", id: 3, method: "tools/list" }, await accessToken());
  assert.equal(diagnosticTools.result.tools.some((item) => item.name === "send_remote_input"), false);
  assert.equal(diagnosticTools.result.tools.some((item) => item.name === "remote_accessibility"), false);
  assert.equal(diagnosticTools.result.tools.some((item) => item.name === "run_remote_command"), false);
  await assert.rejects(() => post("/v1/device/poll", { pairing_code: "bad-pairing-code-123456" }), { status: 401 });
});

test("OAuth accepts URL audience with a trailing slash and advertises supported scopes", async () => {
  const slashAudienceToken = await accessToken(ownerSubject, "game-support:diagnostics", `${env.OAUTH_AUDIENCE}/`);
  const response = await post("/mcp", { jsonrpc: "2.0", id: 5, method: "tools/list" }, slashAudienceToken);
  assert.equal(response.result.tools.some((item) => item.name === "request_diagnostics"), true);
  assert.equal(response.result.tools.some((item) => item.name === "run_remote_command"), false);
  assert.equal(response.result.tools.some((item) => item.name === "remote_accessibility"), false);

  const metadata = await fetch(`${origin}/.well-known/oauth-protected-resource`);
  assert.equal(metadata.status, 200);
  const data = await metadata.json();
  assert.deepEqual(data.scopes_supported, ["game-support:diagnostics", "game-support:remote-assist"]);
});

test("pairing and diagnostics request rate limits return 429", async () => {
  for (let i = 0; i < 5; i++) await post("/v1/device/pairing", { game_id: `rate-${i}`, game_name: `Rate ${i}` });
  await assert.rejects(() => post("/v1/device/pairing", { game_id: "rate-over", game_name: "Rate Over" }), { status: 429 });
});

test("device polling is rate limited and stays reconnectable below the limit", async () => {
  const { pairing, device } = await pairDevice("poll-rate", "Poll Rate Game");
  // Pairing itself uses one poll; consume the remaining allowance here.
  for (let i = 0; i < 39; i++) await device.poll();
  await assert.rejects(() => device.poll(), { status: 429 });
  currentTime += 60_001;
  assert.equal((await device.poll()).status, "active");
  assert.equal((await tool("list_devices")).devices.some((item) => item.device_id === pairing.device_id), true);
});

test("session expires after inactivity and alarm deletes expired reports", async () => {
  const { pairing, device } = await pairDevice("expiry", "Expiry Game");
  const request = await tool("request_diagnostics", { device_id: pairing.device_id });
  const event = (await device.poll()).event;
  await device.decideDiagnostics(event.request_id, true, false);
  await device.publish(request.request_id, reportFixture("expiry"));
  currentTime += 10 * 60 * 1000 + 1;
  await broker.alarm();
  await assert.rejects(() => tool("get_diagnostics", { request_id: request.request_id }), /not found or has expired/);

  const { token } = await pairDevice("session-expiry", "Session Expiry Game");
  currentTime += 60 * 60 * 1000 + 1;
  assert.equal((await post("/v1/device/poll", { device_token: token })).status, "expired");
});

test("remote assistance requires its own OAuth scope, an assistance pairing, and local capability grants", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const diagnosticsOnlyToken = accessToken(ownerSubject, "game-support:diagnostics");
  const pairing = await post("/v1/device/pairing", { game_id: "assist", game_name: "Assist Game", session_mode: "assistance", platform: "macOS" });
  const pending = new DeviceClient(pairing.pairing_code);
  await assert.rejects(() => tool("pair_device", { pairing_code: pairing.pairing_code }, accessToken(ownerSubject, "game-support:diagnostics")), /remote-assist permission is required to pair/);
  await tool("pair_device", { pairing_code: pairing.pairing_code }, assistanceToken);
  const pairEvent = (await pending.poll()).event;
  assert.equal(pairEvent.session_mode, "assistance");
  const deviceToken = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await pending.decidePairing(pairEvent.request_id, true, deviceToken, { screen: true, commands: true, repair: true, control: true });
  const device = new DeviceClient(); device.deviceToken = deviceToken;
  const bothScopes = accessToken(ownerSubject, "game-support:diagnostics game-support:remote-assist");
  await assert.rejects(() => tool("request_diagnostics", { device_id: pairing.device_id }, bothScopes), /diagnostics-only session/);
  await assert.rejects(() => tool("end_diagnostics_session", { device_id: pairing.device_id }, bothScopes), /not a diagnostics-only session/);
  assert.equal((await tool("list_devices", {}, diagnosticsOnlyToken)).devices.length, 0);
  const listed = (await tool("list_devices", {}, assistanceToken)).devices;
  assert.equal(listed.length, 1);
  assert.deepEqual(listed[0].grants, { screen: true, commands: true, repair: true, control: true });
  assert.equal(listed[0].control_paused, false);
  await assert.rejects(() => tool("list_remote_windows", { device_id: pairing.device_id }, diagnosticsOnlyToken), /remote-assist permission is required/);

  const appList = await tool("remote_accessibility", { device_id: pairing.device_id, action: "list_apps" }, assistanceToken);
  const appListEvent = (await device.poll()).event;
  assert.deepEqual(appListEvent.task, { type: "accessibility", action: "list_apps" });
  await device.assistanceDecision(appList.request_id, true);
  const appListResult = { apps: [{ bundle_id: "com.apple.TextEdit", process_id: 123, name: "TextEdit", frontmost: false }] };
  await device.assistanceResult(appList.request_id, appListResult);
  assert.deepEqual(await tool("get_remote_assistance_result", { request_id: appList.request_id }, assistanceToken), { status: "ready", result: appListResult });

  const observe = await tool("remote_accessibility", { device_id: pairing.device_id, action: "observe", bundle_id: "com.apple.TextEdit", process_id: 123 }, assistanceToken);
  assert.deepEqual((await device.poll()).event.task, { type: "accessibility", action: "observe", bundle_id: "com.apple.TextEdit", process_id: 123 });
  await device.assistanceDecision(observe.request_id, false);
  assert.equal((await tool("get_remote_assistance_result", { request_id: observe.request_id }, assistanceToken)).status, "rejected");
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "set_value", bundle_id: "com.apple.TextEdit", snapshot_id: "snapshot", element_id: "w0.1", value: "x".repeat(1001) }, assistanceToken), /invalid/);

  const task = await tool("run_remote_diagnostic", { device_id: pairing.device_id, operation: "system_summary" }, assistanceToken);
  const event = (await device.poll()).event;
  assert.equal(event.type, "assistance_request");
  assert.deepEqual(event.task, { type: "diagnostic", operation: "system_summary" });
  await assert.rejects(() => device.assistanceResult(task.request_id, { os: "Windows" }), /has not approved/);
  await device.assistanceDecision(task.request_id, true);
  await device.assistanceDecision(task.request_id, true);
  await device.assistanceResult(task.request_id, { os: "Windows test" });
  await device.assistanceResult(task.request_id, { os: "Windows test" });
  assert.deepEqual(await tool("get_remote_assistance_result", { request_id: task.request_id }, assistanceToken), { status: "ready", result: { os: "Windows test" } });
  assert.equal((await tool("get_remote_assistance_result", { request_id: task.request_id }, assistanceToken)).status, "read");
  await assert.rejects(() => tool("run_remote_diagnostic", { device_id: pairing.device_id, operation: "powershell" }, assistanceToken), /not enabled/);
  await assert.rejects(() => tool("run_remote_command", { device_id: pairing.device_id, command: "Write-Output blocked" }, diagnosticsOnlyToken), /remote-assist permission is required/);

  const commandText = "Get-Process | Select-Object -First 3 Name, Id";
  const command = await tool("run_remote_command", { device_id: pairing.device_id, command: commandText }, assistanceToken);
  const commandEvent = (await device.poll()).event;
  assert.equal(commandEvent.task.type, "command");
  assert.equal(commandEvent.task.command, commandText);
  await assert.rejects(() => device.assistanceResult(command.request_id, { stdout: "unauthorized" }), /has not approved/);
  await device.assistanceDecision(command.request_id, true);
  const commandResult = { exit_code: 0, stdout: "powershell test output", stderr: "", truncated: false, timed_out: false, elevated: false };
  await device.assistanceResult(command.request_id, commandResult);
  assert.deepEqual(await tool("get_remote_assistance_result", { request_id: command.request_id }, assistanceToken), { status: "ready", result: commandResult });
  await assert.rejects(() => tool("run_remote_command", { device_id: pairing.device_id, command: "  " }, assistanceToken), /invalid/);
  await assert.rejects(() => tool("run_remote_command", { device_id: pairing.device_id, command: "x".repeat(4001) }, assistanceToken), /invalid/);
});

test("remote assistance owner rejection, pause, disconnect, and expiry revoke actions and results", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const pairing = await post("/v1/device/pairing", { game_id: "assist2", game_name: "Assist Game 2", session_mode: "assistance" });
  const pending = new DeviceClient(pairing.pairing_code);
  await tool("pair_device", { pairing_code: pairing.pairing_code }, assistanceToken);
  const event = (await pending.poll()).event;
  const deviceToken = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await pending.decidePairing(event.request_id, true, deviceToken, { screen: true, commands: true, repair: true, control: true });
  const device = new DeviceClient(); device.deviceToken = deviceToken;
  const task = await tool("list_remote_windows", { device_id: pairing.device_id }, assistanceToken);
  const approval = (await device.poll()).event;
  await device.assistanceDecision(approval.request_id, false);
  assert.equal((await tool("get_remote_assistance_result", { request_id: task.request_id }, assistanceToken)).status, "rejected");

  const rejectedCommand = await tool("run_remote_command", { device_id: pairing.device_id, command: "Remove-Item test.txt" }, assistanceToken);
  const rejectedEvent = (await device.poll()).event;
  assert.equal(rejectedEvent.task.command, "Remove-Item test.txt");
  await device.assistanceDecision(rejectedCommand.request_id, false);
  assert.equal((await tool("get_remote_assistance_result", { request_id: rejectedCommand.request_id }, assistanceToken)).status, "rejected");

  await tool("pause_remote_control", { device_id: pairing.device_id }, assistanceToken);
  await assert.rejects(() => tool("send_remote_input", { device_id: pairing.device_id, action: "key", key: "ENTER" }, assistanceToken), /paused/);
  await assert.rejects(() => tool("list_remote_windows", { device_id: pairing.device_id }, assistanceToken), /paused/);
  await assert.rejects(() => tool("run_remote_command", { device_id: pairing.device_id, command: "Write-Output blocked" }, assistanceToken), /paused/);
  await device.pause(false);
  const task2 = await tool("list_remote_windows", { device_id: pairing.device_id }, assistanceToken);
  await device.pause();
  await device.end();
  assert.equal((await tool("get_remote_assistance_result", { request_id: task2.request_id }, assistanceToken)).status, "expired");
  await assert.rejects(() => post("/v1/device/poll", { device_token: deviceToken }), { status: 401 });

  const pairing3 = await post("/v1/device/pairing", { game_id: "assist3", game_name: "Assist Game 3", session_mode: "assistance" });
  const pending3 = new DeviceClient(pairing3.pairing_code);
  await tool("pair_device", { pairing_code: pairing3.pairing_code }, assistanceToken);
  const event3 = (await pending3.poll()).event;
  const token3 = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await pending3.decidePairing(event3.request_id, true, token3, { screen: true, commands: true, repair: true, control: true });
  const task3 = await tool("list_remote_windows", { device_id: pairing3.device_id }, assistanceToken);
  currentTime += 60_001;
  await broker.alarm();
  await assert.rejects(() => tool("get_remote_assistance_result", { request_id: task3.request_id }, assistanceToken), /not found or has expired/);
  const afterExpiryTask = await tool("list_remote_windows", { device_id: pairing3.device_id }, assistanceToken);
  assert.equal(afterExpiryTask.status, "awaiting_device_approval");
  const afterExpiryEvent = (await pending3.poll()).event;
  assert.equal(afterExpiryEvent.type, "assistance_request");
  await pending3.assistanceDecision(afterExpiryEvent.request_id, false);
  assert.equal((await tool("get_remote_assistance_result", { request_id: afterExpiryTask.request_id }, assistanceToken)).status, "rejected");

  // A new request must also clear an expired pending action if the alarm has
  // not run yet, while still rejecting concurrent unexpired actions.
  const pendingTask = await tool("list_remote_windows", { device_id: pairing3.device_id }, assistanceToken);
  await assert.rejects(() => tool("list_remote_windows", { device_id: pairing3.device_id }, assistanceToken), /still pending/);
  currentTime += 60_001;
  const replacement = await tool("list_remote_windows", { device_id: pairing3.device_id }, assistanceToken);
  assert.equal(replacement.status, "awaiting_device_approval");
  await assert.rejects(() => tool("get_remote_assistance_result", { request_id: pendingTask.request_id }, assistanceToken), /not found or has expired/);
});

test("screen sharing is automatically enabled and MCP returns image content once", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const pairing = await post("/v1/device/pairing", { game_id: "screen", game_name: "Screen Game", session_mode: "assistance" });
  const device = new DeviceClient(pairing.pairing_code);
  await tool("pair_device", { pairing_code: pairing.pairing_code }, assistanceToken);
  const pairEvent = (await device.poll()).event;
  const deviceToken = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await device.decidePairing(pairEvent.request_id, true, deviceToken, { screen: true, commands: false, control: false });
  device.deviceToken = deviceToken;

  const windowsRequest = await tool("list_remote_windows", { device_id: pairing.device_id }, assistanceToken);
  const windowsEvent = (await device.poll()).event;
  assert.equal(windowsEvent.type, "assistance_request");
  await device.assistanceDecision(windowsEvent.request_id, true);
  const windowsResult = { windows: [{ window_id: "12345", title: "Test window" }] };
  await device.assistanceResult(windowsRequest.request_id, windowsResult);
  assert.deepEqual(await tool("get_remote_assistance_result", { request_id: windowsRequest.request_id }, assistanceToken), { status: "ready", result: windowsResult });

  const screenshot = await tool("capture_remote_screen", { device_id: pairing.device_id, window_id: "12345" }, assistanceToken);
  const screenshotEvent = (await device.poll()).event;
  assert.equal(screenshotEvent.task.type, "screenshot");
  await device.assistanceDecision(screenshotEvent.request_id, true);
  await device.assistanceResult(screenshot.request_id, { mime_type: "image/jpeg", data_base64: Buffer.from("jpeg-test").toString("base64"), description: "test screenshot" });
  const token = await assistanceToken;
  const imageResponse = await post("/mcp", { jsonrpc: "2.0", id: 9, method: "tools/call", params: { name: "get_remote_assistance_result", arguments: { request_id: screenshot.request_id } } }, token);
  assert.equal(imageResponse.result.content[0].type, "image");
  assert.equal(imageResponse.result.content[0].mimeType, "image/jpeg");
  assert.equal(imageResponse.result.content[0].data, Buffer.from("jpeg-test").toString("base64"));
});

test("pairing codes are long and single use", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const pairing = await post("/v1/device/pairing", { game_id: "long", game_name: "Long Code Game", session_mode: "assistance" });
  assert.equal(typeof pairing.pairing_code, "string");
  assert.ok(pairing.pairing_code.length >= 12);
  const pending = new DeviceClient(pairing.pairing_code);
  await tool("pair_device", { pairing_code: pairing.pairing_code }, assistanceToken);
  const event = (await pending.poll()).event;
  const token = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await pending.decidePairing(event.request_id, true, token, {});
  await assert.rejects(() => tool("pair_device", { pairing_code: pairing.pairing_code }, assistanceToken), /already been used|invalid or expired/);
  await post("/v1/device/end", { device_token: token });
});

test("a wrong pairing code is rejected without consuming the valid code", async () => {
  const pairing = await post("/v1/device/pairing", { game_id: "wrong", game_name: "Wrong Game" });
  const wrong = "not-a-real-pairing-code-000000";
  await assert.rejects(() => tool("pair_device", { pairing_code: wrong }), /invalid or expired/);
  const claimed = await tool("pair_device", { pairing_code: pairing.pairing_code });
  assert.equal(claimed.status, "awaiting_device_approval");
  const pending = new DeviceClient(pairing.pairing_code);
  const event = (await pending.poll()).event;
  await pending.decidePairing(event.request_id, false);
});

test("an active assistance session applies the capabilities explicitly approved by its owner", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const { pairing, device } = await pairAssistance("all", "All Capabilities", { screen: true, commands: true, repair: true, control: true });
  const listed = (await tool("list_devices", {}, assistanceToken)).devices;
  assert.deepEqual(listed[0].grants, { screen: true, commands: true, repair: true, control: true });
  assert.equal(listed[0].control_paused, false);
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "list_apps" }, assistanceToken), /only for macOS sessions/);

  const tasks = [
    [() => tool("list_remote_windows", { device_id: pairing.device_id }, assistanceToken), { windows: [] }, true],
    [() => tool("capture_remote_screen", { device_id: pairing.device_id, window_id: "12345" }, assistanceToken), { mime_type: "image/jpeg", data_base64: "dGVzdA==" }, false],
    [() => tool("run_remote_diagnostic", { device_id: pairing.device_id, operation: "system_summary" }, assistanceToken), { os: "Windows" }, true],
    [() => tool("run_remote_command", { device_id: pairing.device_id, command: "Write-Output ok" }, assistanceToken), { exit_code: 0, stdout: "ok" }, true],
    [() => tool("send_remote_input", { device_id: pairing.device_id, action: "key", key: "ENTER" }, assistanceToken), { status: "sent" }, true],
  ];
  for (const [start, result, expectResult] of tasks) {
    const request = await start();
    const event = (await device.poll()).event;
    assert.equal(event.request_id, request.request_id);
    await device.assistanceDecision(event.request_id, true);
    await device.assistanceResult(request.request_id, result);
    const got = await tool("get_remote_assistance_result", { request_id: request.request_id }, assistanceToken);
    assert.equal(got.status, "ready");
    if (expectResult) assert.deepEqual(got, { status: "ready", result });
  }
  await post("/v1/device/end", { device_token: device.deviceToken });
});

test("unapproved assistance capabilities remain unavailable", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const { pairing, device } = await pairAssistance("selected", "Selected Capabilities", { screen: true, commands: false, repair: false, control: false });
  const session = (await tool("list_devices", {}, assistanceToken)).devices.find((item) => item.device_id === pairing.device_id);
  assert.deepEqual(session.grants, { screen: true, commands: false, repair: false, control: false });
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "list_apps" }, assistanceToken), /not enabled/);
  await assert.rejects(() => tool("run_remote_diagnostic", { device_id: pairing.device_id, operation: "system_summary" }, assistanceToken), /not enabled/);
  await assert.rejects(() => tool("run_remote_command", { device_id: pairing.device_id, command: "echo blocked" }, assistanceToken), /not enabled/);
  await assert.rejects(() => tool("send_remote_input", { device_id: pairing.device_id, action: "key", key: "ENTER" }, assistanceToken), /not enabled/);
  await tool("pause_remote_control", { device_id: pairing.device_id }, assistanceToken);
  assert.equal((await device.pause(false)).status, "active", "owner can resume a session even without input-control permission");
  await post("/v1/device/end", { device_token: device.deviceToken });
});

test("macOS Accessibility validates identity and short-lived element references against the client schema", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const { pairing, device } = await pairAssistance("ax-validation", "AX Validation", { control: true }, "macOS");
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "other" }, assistanceToken), /action is not supported/);
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "observe", bundle_id: "com..bad", process_id: 5 }, assistanceToken), /bundle ID is invalid/);
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "observe", bundle_id: "com.example.app", process_id: 0 }, assistanceToken), /process ID is invalid/);
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "press", bundle_id: "com.example.app", process_id: 5, snapshot_id: "x".repeat(65), element_id: "w0.1" }, assistanceToken), /element reference is invalid/);
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "press", bundle_id: "com.example.app", process_id: 5, snapshot_id: "snapshot", element_id: "w0.bad" }, assistanceToken), /element reference is invalid/);
  await assert.rejects(() => tool("remote_accessibility", { device_id: pairing.device_id, action: "set_value", bundle_id: "com.example.app", process_id: 5, snapshot_id: "snapshot", element_id: "w0.1", value: "x".repeat(1001) }, assistanceToken), /value is invalid/);
  await device.end();

  const { pairing: unknownPlatform, device: unknownDevice } = await pairAssistance("ax-unknown", "AX Unknown", { control: true }, "unknown");
  await assert.rejects(() => tool("remote_accessibility", { device_id: unknownPlatform.device_id, action: "list_apps" }, assistanceToken), /only for macOS sessions/);
  await unknownDevice.end();
});

test("device pause revokes an already-approved action before it can publish output", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const { pairing, device } = await pairAssistance("pause-flight", "Pause In Flight");
  const request = await tool("run_remote_command", { device_id: pairing.device_id, command: "echo should not publish" }, assistanceToken);
  const event = (await device.poll()).event;
  await device.assistanceDecision(event.request_id, true);
  await device.pause(true);
  assert.equal((await tool("get_remote_assistance_result", { request_id: request.request_id }, assistanceToken)).status, "rejected");
  await assert.rejects(() => device.assistanceResult(request.request_id, { stdout: "blocked" }), /has not approved/);
  await post("/v1/device/end", { device_token: device.deviceToken });
});

test("concurrent assistance sessions stay independent", async () => {
  const assistanceToken = accessToken(ownerSubject, "game-support:remote-assist");
  const first = await pairAssistance("concurrent-a", "Concurrent A");
  const second = await pairAssistance("concurrent-b", "Concurrent B");
  const ids = async () => new Set((await tool("list_devices", {}, assistanceToken)).devices.map((item) => item.device_id));
  assert.equal((await ids()).has(first.pairing.device_id), true);
  assert.equal((await ids()).has(second.pairing.device_id), true);

  const request = await tool("list_remote_windows", { device_id: first.pairing.device_id }, assistanceToken);
  assert.equal(await second.device.poll().then((result) => result.event), null);
  const event = (await first.device.poll()).event;
  assert.equal(event.request_id, request.request_id);
  await first.device.assistanceDecision(event.request_id, true);
  await first.device.assistanceResult(request.request_id, { windows: [] });
  assert.equal((await tool("get_remote_assistance_result", { request_id: request.request_id }, assistanceToken)).status, "ready");

  await tool("end_remote_assistance", { device_id: first.pairing.device_id }, assistanceToken);
  assert.equal((await ids()).has(first.pairing.device_id), false);
  assert.equal((await ids()).has(second.pairing.device_id), true);
  const secondRequest = await tool("list_remote_windows", { device_id: second.pairing.device_id }, assistanceToken);
  assert.equal(secondRequest.status, "awaiting_device_approval");
  const secondEvent = (await second.device.poll()).event;
  await second.device.assistanceDecision(secondEvent.request_id, false);
  await post("/v1/device/end", { device_token: second.device.deviceToken });
});

test("MCP exposes the longer one-time pairing code format", async () => {
  const response = await post("/mcp", { jsonrpc: "2.0", id: 99, method: "tools/list" }, await accessToken());
  const pairTool = response.result.tools.find((item) => item.name === "pair_device");
  assert.deepEqual(pairTool.inputSchema.properties.pairing_code, { type: "string" });
  assert.doesNotMatch(pairTool.description, /six/i);
});
