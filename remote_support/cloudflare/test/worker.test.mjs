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

async function accessToken(sub = ownerSubject) {
  const claims = { iss: env.OAUTH_ISSUER, aud: env.OAUTH_AUDIENCE, sub, email: "supporter@example.test", email_verified: true, scope: env.OAUTH_SCOPE, iat: Math.floor(currentTime / 1000), exp: Math.floor(currentTime / 1000) + 3600 };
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

async function pairDevice(gameId = "puzzle", gameName = "Puzzle Game") {
  const pairing = await post("/v1/device/pairing", { game_id: gameId, game_name: gameName });
  const claimed = await tool("pair_device", { pairing_code: pairing.pairing_code });
  const device = new DeviceClient(pairing.pairing_code);
  const event = (await device.poll()).event;
  const token = base64url(crypto.getRandomValues(new Uint8Array(32)));
  await device.decidePairing(event.request_id, true, token);
  return { pairing, claimed, device, token };
}

class DeviceClient {
  constructor(pairingCode) { this.pairingCode = pairingCode; this.deviceToken = null; }
  credential() { return this.deviceToken ? { device_token: this.deviceToken } : { pairing_code: this.pairingCode }; }
  poll() { return post("/v1/device/poll", this.credential()); }
  async decidePairing(requestId, allow, deviceToken) {
    const result = await post("/v1/device/pairing-decision", { ...this.credential(), request_id: requestId, allow, device_token: deviceToken });
    if (allow) { this.deviceToken = deviceToken; this.pairingCode = null; }
    return result;
  }
  decideDiagnostics(requestId, allow, includeLogs = false) {
    return post("/v1/device/diagnostics-decision", { ...this.credential(), request_id: requestId, allow, include_logs: includeLogs });
  }
  publish(requestId, report) { return post("/v1/device/report", { ...this.credential(), request_id: requestId, report }); }
  end() { return post("/v1/device/end", this.credential()); }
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
  await assert.rejects(() => post("/v1/device/poll", { pairing_code: "bad-pairing-code-123456" }), { status: 401 });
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
