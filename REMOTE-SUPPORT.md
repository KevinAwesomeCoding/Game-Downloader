# Remote game diagnostics

## Current local implementation

Installed Windows games now have a **Start remote diagnostics session…** item
in the right-click menu. The device owner enters a relay URL, starts a session,
and shares a one-time code with the supporter. Pairing displays the authenticated
supporter name for local approval. A paired supporter can request a report, but
the device owner approves or declines every request. Logs are a separate,
unchecked opt-in. The session window shows status and a Disconnect button;
disconnect revokes the device token and ends the pairing.

The Python reference relay is deliberately loopback-only. The hosted Worker
implementation is in `remote_support/cloudflare/`. The existing local report
export remains available. Reports include the selected catalog game, coarse
OS/hardware details, and matching crash dump metadata (never dump contents).
Installer logs are optional, tail-limited, and scrubbed before preview. The
remote flow runs the same collector only after device-owner approval.

## Hosted architecture implemented locally

**Host: Cloudflare Workers + a SQLite-backed Durable Object.** The Worker
routes HTTPS requests to one named Durable Object, which stores device sessions
in SQLite-backed storage. This single-object design keeps the prototype simple
and centralizes code-claim limits; it can be sharded by device later if usage
grows. The Windows app uses outbound HTTPS requests and two-second polling. It
does not open an inbound port, rely on WebSockets, or need router changes.
It sends a descriptive application `User-Agent` because Cloudflare's Browser
Integrity Check blocks urllib's default identity on `workers.dev`. Polling
repeats unacknowledged prompts, and approval/report operations can be retried
after a connection interruption.

The hosted implementation provides:

- A Streamable HTTP MCP endpoint at `/mcp` with only five fixed tools:
  `pair_device`, `list_devices`, `request_diagnostics`, `get_diagnostics`, and
  `end_diagnostics_session`.
- OAuth access-token verification (RS256/JWKS, exact issuer, audience, expiry,
  scope, and one allowed supporter subject). The Worker is a resource server;
  it does not issue OAuth tokens. An OAuth provider must be configured first.
- A 96-bit random five-minute pairing code, stored only as a hash. The
  authenticated supporter who claims it is shown by name on the device, and
  the device owner must approve pairing. The random device credential is held
  in device memory and stored only as a hash by the service.
- Fresh on-device review and approval for every report. Logs remain a separate
  opt-in. Reports are limited to a fixed schema and 512 KiB, are retrievable
  once, and unread reports expire after ten minutes.
- One-hour inactivity expiry, explicit disconnect from either side, retryable
  device polling, payload limits, per-IP/per-supporter/per-device rate limits,
  and Durable Object alarm cleanup. Limits are 5 pairing starts per IP/10 min,
  20 code claims per supporter/10 min, 5 attempts per code, 60 MCP calls per
  supporter/min, 40 device polls/min, and 5 report requests per device/10 min.
  Report contents are not written to logs.

The supporter account is bound to its OAuth `sub`; another account cannot claim
the session or retrieve its report. The customer does not need a Codex or
ChatGPT account. The relay can read report contents while holding them, so it
remains inside the trust boundary. Logs are collected only when the device
owner checks the opt-in box and reviews the preview.

### How pairing will work from Codex

1. The other person opens the installed game's **Start remote diagnostics
   session…** control and starts a session. The hosted Worker URL is prefilled;
   `GAME_INSTALLER_SUPPORT_URL` can override it for a private deployment or
   localhost testing. Game Installer displays a five-minute code and waits
   visibly for a supporter.
2. In a Codex chat where the remote MCP server is installed and authenticated,
   Kevin calls `pair_device` with the code. The device shows the selected game
   and authenticated supporter identity; its owner accepts or declines.
3. Kevin calls `request_diagnostics`. Game Installer presents the report
   preview and optional, unchecked logs checkbox. Approval sends the report.
   Kevin polls `get_diagnostics` until ready; the report can be read once.
4. Either person can end the session. A disconnected device is removed after
   one hour of inactivity; unused pairing codes expire after five minutes.

The custom MCP server must first be configured in Codex as a personal plugin or
MCP connection. This chat cannot register a new remote server dynamically.
[`mcp.json.example`](remote_support/cloudflare/mcp.json.example) shows the
remote Streamable HTTP URL and OAuth/CIMD settings. Public plugin listing is
not required for personal use.

## Hosting availability and costs checked on 27 November 2026

- Node.js LTS and Wrangler are installed locally. The Worker is deployed at
  `https://game-installer-support.kevinanil5.workers.dev`; its MCP endpoint is
  `/mcp`. The `workers.dev` hostname avoids buying a domain for the prototype.
- A `workers.dev` hostname avoids buying a domain for the first prototype.
  Workers Free currently includes 100,000 Worker requests/day. SQLite Durable
  Objects are available on Free with separate daily compute/request and SQLite
  quotas. Workers Paid starts at **$5 USD/month/account**; Durable Object and
  SQLite overages may apply. Two-second device polling uses about 43,200
  Worker/DO requests per connected PC per day, before MCP calls. One or two
  test PCs should fit the daily request allowance, but Free limits can reject
  requests when exceeded. Monitor quotas and storage. See [Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/)
  and [Durable Objects pricing](https://developers.cloudflare.com/durable-objects/platform/pricing/).
- Auth0 is configured as the OAuth issuer. Its free tier and trial limits may
  change; paid features or usage beyond the free tier can cost extra. Dynamic
  CIMD remains off. Auth0 is currently showing a trial banner.
  See [Auth0 MCP authorization](https://auth0.com/blog/registering-mcp-clients-with-cimd-in-auth0/)
  and [Auth0 pricing](https://auth0.com/pricing).
- Codex supports remote Streamable HTTP MCP plus OAuth/CIMD; use depends on the
  supporter's account and available connection settings. See the [OpenAI plugin
  guide](https://developers.openai.com/plugins/build/plugins) and [OAuth
  requirements](https://developers.openai.com/plugins/build/auth).

## Account setup state checked on 3 December 2026

- Cloudflare Free is active, Wrangler 4.168.0 is installed, and CLI OAuth
  authentication succeeds. The Worker was deployed to the account's
  `workers.dev` subdomain; the SQLite Durable Object binding is active.
- The Auth0 API `Game Installer Support` uses the Worker origin as its
  audience, RS256, RBAC, the `game-support:diagnostics` permission, and
  per-app user authorization. Consent skipping is off; client-credentials
  access is denied.
- Auth0's `resource` compatibility and issuer-in-authorization-response
  settings are enabled. CIMD is enabled for manual registration; Dynamic CIMD
  and DCR are off. The OpenAI Codex stable CIMD client is registered and has
  only the diagnostics user-delegated API permission.
- The Username-Password-Authentication connection is promoted to the tenant
  domain level, as approved. This makes it available to every third-party app
  in the Auth0 tenant; the Codex connection itself uses the domain connection.
- The Auth0 end-user account now exists. Allow Offline Access is enabled for
  this API, and the user approved Codex's offline-access consent so OAuth can
  issue refresh tokens. User consent is still required; consent skipping is
  disabled.
- The Worker `OAUTH_ALLOWED_SUB` secret is bound to the authenticated Auth0
  subject. Its value is not recorded in this document. Wrangler confirms the
  secret name is present.
- The local Codex MCP entry is enabled and authenticated. On 3 December 2026,
  the active Codex chat successfully called `list_devices` through the deployed
  Worker and received `{"devices":[]}`. This verifies OAuth authentication,
  Worker token validation, MCP routing, and the read-only listing path; no
  device has paired yet, so diagnostics retrieval is not end-to-end verified.

## Remaining two-computer test steps

1. On the other Windows PC, use a Game Installer build containing this helper.
   Open an installed game's context menu and choose **Start remote diagnostics
   session…**. Enter `https://game-installer-support.kevinanil5.workers.dev`
   as the relay URL if it is not prefilled, then start the session.
2. The device owner reviews the displayed session details and shares the
   five-minute pairing code with Kevin. Kevin calls `pair_device` in this
   authenticated Codex chat; the device owner must approve the supporter on
   that computer.
3. Kevin calls `request_diagnostics` for the paired device. The device owner
   reviews and approves that individual report locally. Kevin then retrieves
   the one-time report with `get_diagnostics`, and either side can disconnect.
   The session expires after inactivity as described above.

Until those steps are completed on two real computers, remote diagnostics is
not verified end to end. The active Codex chat has no paired device at present.

## Local testing

Run the Python relay only on the local computer, with a throwaway test token:

```powershell
$env:GAME_INSTALLER_SUPPORTER_TOKEN = "replace-with-a-random-local-test-token"
python -m remote_support.relay --host 127.0.0.1 --port 8765 --supporter-name "Kevin (local test)"
```

The Python test suite starts that protocol in-process and uses two separate
`RelayClient` instances as supporter and device. It covers authenticated
pairing, accepted/declined consent, report approval and retrieval, one-time
delivery, token revocation, and HTTPS enforcement.

The Worker tests use Node's standard HTTP server plus separate simulated
supporter/device clients and an in-memory Durable Object storage adapter. Run:

```powershell
node --test remote_support/cloudflare/test/worker.test.mjs
```

They cover OAuth signature/owner checks, pairing and report consent, expired
codes, reconnect idempotency, request and poll rate limits, disconnect, session
expiry, and report cleanup. These tests exercise Worker handlers and Durable
Object logic, but not Cloudflare's actual workerd runtime. Live smoke checks
confirmed the deployed Worker metadata matches Auth0 and unauthenticated MCP
requests return 401 with an OAuth challenge. Neither suite nor that smoke test
is an authenticated or physical two-computer end-to-end test.

## Still needed before remote access works

- Verify an authenticated MCP tool call succeeds. The OAuth login callback
  succeeded and the Worker subject allowlist is set, but the separate Codex
  CLI probe still fails during MCP authentication.
- Build/sign and distribute the Windows app containing these changes. This is
  not a standalone signed helper. Test sleep, proxy, certificate, crash, and
  process-exit behavior.
- Run a true two-computer test with a consenting user. The local simulator
  does not establish remote connectivity, so remote access is not yet working.

The native macOS app remains separate and unchanged. The report collector is
portable Python, but macOS has no pairing UI/helper integration or crash-source
review yet; it is not supported by this remote flow.
