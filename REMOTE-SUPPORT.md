# Remote diagnostics and Windows assistance

## Two separate session types

Game Installer keeps **Remote diagnostics** as its existing diagnostics-only
session. A paired supporter may request a report; the device owner approves
each report and logs are separately opt-in.

The Windows-only **Remote assistance** entry is a separate pairing mode and
requires the separate `game-support:remote-assist` OAuth permission. It does
not inherit the diagnostics permission. At pairing, the owner chooses among
three off-by-default grants:

- **Window titles and screenshots:** a supporter can request a one-time list of
  visible titled windows, then request one screenshot of a currently visible
  window by its listed ID or of the primary screen. Every request gets a local
  Yes/No prompt. The helper scales and JPEG-encodes the image under 300 KiB.
- **Fixed diagnostics:** each request gets a local prompt. The only operations
  are system summary, visible-window list, and process names. These use Windows
  APIs/Python in-process; there is no `cmd.exe`, PowerShell, process arguments,
  installer log collection, or arbitrary command execution.
- **Mouse and keyboard:** when granted, control is visibly marked active. The
  supporter can send bounded cursor move/click/scroll, a small named-key list,
  or up to 200 characters of text per call. The owner’s local Pause button
  immediately blocks new input in the device process and synchronizes the
  paused state to the relay. The owner may resume or disconnect. Rate limits and
  one queued action at a time constrain the supporter side.

The owner sees the authenticated supporter during pairing and in the session
status, the granted capabilities, the active/paused control state, and every
window/screenshot/diagnostic request before it runs. Disconnect revokes the
device credential and clears queued results. The relay keeps action results
for at most 60 seconds and delivers them once. No report/screenshot contents or
tokens are logged by the Worker or local relay. Existing diagnostics log
collection remains an independent unchecked opt-in.

This does not bypass Windows login, UAC, or secure desktop. `SendInput` can be
blocked by Windows when the target has higher integrity or is on the secure
desktop; the helper reports that failure. The packaged Game Installer currently
uses `uac_admin=True`, so its helper process itself can have elevated
integrity. It still has no privileged command runner and cannot control the
secure desktop, but recipients should understand that approved input can reach
other ordinary desktop applications while control is active.

## Architecture and connection flow

1. The Windows app pairs through outbound HTTPS polling to the Cloudflare
   Worker. It opens no inbound port and needs no router change. The existing
   one-time code, Auth0 supporter identity, and device token hash are reused;
   the session record also carries a mode and locally selected capability
   grants.
2. A supporter calls `pair_device` in an authenticated Codex MCP connection.
   The device owner approves pairing and selects the grants. The Worker rejects
   assistance actions on diagnostics sessions or without the separate OAuth
   scope/grant.
3. The Codex MCP tools queue a typed request in the Durable Object. The device
   polls and shows local approval for each window, screenshot, and diagnostic
   request. Input requests are accepted only while interactive control is
   locally enabled and not paused.
4. The device performs a fixed local operation and returns the bounded result
   to the Worker. A supporter retrieves it once through MCP; screenshot results
   are returned as MCP image content. Actions expire after one minute. Sessions
   expire after one hour without a device poll; unused pairing codes expire
   after five minutes.

The hosted implementation is in `remote_support/cloudflare/src/index.mjs`; its
Durable Object is SQLite-backed and stores device/session metadata, pending
typed actions and short-lived results. The local Python relay mirrors the
assistance protocol for two-client development tests and is loopback-only.
`remote_support/windows_assistance.py` contains the Windows screen/window,
read-only query, and input adapters. The assistance UI is optional and the
existing macOS app remains unchanged; this mode is not available on macOS.

## State and real-computer verification

The Cloudflare Worker assistance implementation is deployed at
`https://game-installer-support.kevinanil5.workers.dev` (version
`bffb3ed1-ce65-4860-a7e6-b1371bbfe719`). The live OAuth resource metadata now
advertises both diagnostics and remote-assistance scopes, and an unauthenticated
`POST /mcp` returns 401. Auth0 now defines the separate remote-assistance
permission, grants both scopes to the Codex third-party app, and assigns the
assistance permission to the existing supporter role (currently assigned only
to the owner's account). Auth0 consent was completed and `codex mcp login`
reported success. A newly opened Codex chat exposes all eight assistance tools.
The original chat still has its older diagnostics-only tool registry; open a new
chat after refreshing OAuth. The deployed Worker was exercised with separate
synthetic device and Codex supporter clients: pairing approval, window listing,
approved synthetic screenshot retrieval, approved `system_summary` and
`running_processes` results, pause enforcement, disconnect/credential
revocation, and pairing-code expiry all succeeded. Attempting input while
paused was rejected by the Worker. These were hosted protocol tests with a
simulated device, not a physical remote computer.

Local verification covers separate supporter/device clients against the local
relay and Worker test harness, including OAuth scope separation, capability
gates, expired pairing/action codes, owner rejection, retryable polling,
one-time results, unauthorized publishing, rate limits, pause, disconnect, and
session expiry. The hosted synthetic-client test used a generated 8x8 JPEG and
synthetic system/process fixture values only. Device disconnect caused its next
poll to return HTTP 401. The deployed Worker rejected a pairing code after its
five-minute TTL.
Windows APIs were exercised locally for actual system summary, process and
window enumeration, and selected-window JPEG capture. A temporary window was
focused by the injected mouse click, but `SendInput` key events did not reach its
test control in this automation context, so keyboard delivery was not verified.
No screenshot, diagnostic action, or mouse/keyboard input has been verified
across two actual computers for this new assistance mode. The older
diagnostics-only flow was previously tested between two computers; that does
not verify this new mode.

## Cloudflare and Auth0 setup

The Worker has been deployed to the existing Cloudflare Free account using its
existing `workers.dev` hostname, Durable Object binding, and secrets. No new
secret or migration was needed. Wrangler 4.168.0 bundled and deployed the
45.16 KiB source bundle. Do not deploy again unless the Worker source changes.

### Auth0

The existing Game Installer Support API now defines `game-support:remote-assist`
with the description “Use explicitly approved Windows remote assistance”. The
Codex app has per-app delegated access to the two named scopes. The existing
supporter role now grants both permissions and is assigned to the owner's
account. Client-credentials access and consent skipping remain disabled. The
Worker's exact `OAUTH_ALLOWED_SUB` restriction is unchanged. Codex consent was
completed for `game-support:diagnostics`, `game-support:remote-assist`, and
`offline_access`; the local Codex CLI confirmed successful OAuth login. Do not
share passwords, access tokens, refresh tokens, or verification codes in chat.
Auth0 documents the API permission and RBAC controls in its
[Core RBAC guide](https://auth0.com/docs/manage-users/access-control/configure-core-rbac).

### Worker and Codex MCP

From `remote_support/cloudflare/`, `wrangler whoami` confirms the configured
Cloudflare account. The current build is already deployed. Verify the live
resource metadata and unauthenticated `/mcp` challenge before reauthorizing:

```powershell
wrangler --version
wrangler whoami
```

No new secret is required. Keep `OAUTH_ISSUER`, `OAUTH_AUDIENCE`,
`OAUTH_ALLOWED_SUB`, and the existing JWKS configuration. `wrangler.jsonc`
already binds `BROKER` to `SupportBroker`; its existing SQLite DO migration is
sufficient. Verify that `/mcp` challenges unauthenticated requests with 401,
that a diagnostics-only token is denied the assistance calls, and that a token
with the new remote-assist scope can list tools and use only an assistance
session.

The local Codex CLI has `game-installer-support` configured at the correct
`/mcp` URL with OAuth. Its OAuth grant was refreshed with
`codex mcp login game-installer-support --scopes game-support:diagnostics,game-support:remote-assist --oauth-client-registration cimd`
and the Auth0 consent page. Opening a new Codex chat loaded all assistance
tools; an already-open chat may retain its older tool registry. The new chat's
`list_devices` and the hosted simulated pairing/action flow succeeded. The Worker
and MCP auth path have not yet been tested with an actual remote device.

The updated Windows test executable is staged at
`C:\Users\Kevin\Desktop\GameInstaller-RemoteAssist-Test.exe` (SHA-256
`12188C40C3654C581405D40CDF96B8171F7C7B6D282A43B7CDD75C418000C79B`). Copy it
to the second Windows computer and run it there for the real-PC sequence below.
Do not treat Worker simulator results as remote connectivity.

## Costs and limits

The existing account setup notes Cloudflare Free and an Auth0 trial/free tier;
the code adds no paid dependency. Workers Free currently includes 100,000
requests/day; SQLite Durable Objects also have 100,000 requests/day and 100,000
written rows/day. Each active device polls every two seconds (about 43,200
Worker and 43,200 Durable Object requests per day per device), before MCP calls
and storage/alarm writes. Two continuously connected devices leave little
Free-plan headroom. Exceeding a Free quota can cause that operation type to
fail. Workers Paid currently has a minimum charge of $5 USD/month/account,
with usage-based Durable Object/SQLite limits and charges. Check current
[Workers pricing](https://developers.cloudflare.com/workers/platform/pricing/),
[Durable Objects pricing](https://developers.cloudflare.com/durable-objects/platform/pricing/),
and [Workers limits](https://developers.cloudflare.com/workers/platform/limits/)
before enabling regular sessions. Auth0 free/trial terms also change; check
[Auth0 pricing](https://auth0.com/pricing). No custom domain, inbound firewall
rule, separate server, or paid native-control library is required by this
prototype.

Other practical limits: one pending assistance action per device; 60-second
action/result expiry; a 300 KiB JPEG cap; visible top-level windows only; up to
250 process names with no command lines; the primary screen or one currently
listed window only; no video stream, file transfer, shell, app launch, registry
editing, or secure-desktop interaction. Input coordinate mapping is based on
the primary display, so multi-monitor selection and DPI-specific coordinate
mapping need more work. The local and Worker tests do not run in Cloudflare's
production workerd instance.

## Real two-computer test steps

1. Open a new Codex chat if the existing one does not expose the remote
   assistance tools. The Auth0 scope grant and CLI OAuth refresh are complete.
2. Copy and run `GameInstaller-RemoteAssist-Test.exe` on the other Windows
   computer; it is the updated, unpublished test build.
3. On that computer, right-click an installed game and choose **Start Windows
   remote assistance…**. Start a session and share the five-minute code with
   the supporter.
4. In the authenticated Codex chat, call `pair_device` with the code. The
   remote owner checks the supporter identity and grants only the capabilities
   to be tested.
5. Test window listing, request a screenshot of one listed window, and run
   `system_summary`/`running_processes`; the owner must approve each. Retrieve
   each result with `get_remote_assistance_result`.
6. Screen and fixed diagnostics are the first real-PC test. Mouse/keyboard
   control remains unverified across computers; only test it later if the owner
   explicitly enables it, using one harmless action in a disposable app. Verify
   that Pause blocks input, then disconnect. Never approve UAC or Windows login
   prompts.

Capture the tool result and device UI/status separately. The Worker, Auth0
permission grant, and Codex MCP refresh are configured, and hosted synthetic
checks passed. A real device owner must still approve pairing and each requested
operation locally; do not claim real remote assistance until the two-computer
test succeeds.

## Development tests

```powershell
node --test remote_support/cloudflare/test/worker.test.mjs
python -m unittest tests.test_remote_support_relay
python -m unittest tests.test_owned_games_ui
```

The two-client local relay integration test includes an actual local Windows
system-summary operation after simulated user consent. For visual/input API
work, use only an isolated temporary window and restore the previous
foreground window. Do not run control tests against the user's ordinary apps.
