# Remote diagnostics and Windows assistance

## Current implementation status (2026-12-05)

Windows remote assistance and the Cloudflare relay are deployed from an earlier
release. The macOS device workflow is local source in this branch. The current
Swift source builds and its 13 package tests pass on this Mac; the latest
Accessibility path has not been exercised against a running app or through two
computers. Its new MCP tool is not in the hosted Worker until separately
reviewed and deployed. No services were deployed during this work.

- Pairing uses a cryptographically random one-time code. Codes are short-lived
  (five minutes), single-use, and rate-limited by the hosted Worker. The code is
  invalidated when pairing ends.
- The owner starts the session and chooses requested capabilities while
  confirming the authenticated supporter. Windows asks for local approval for
  each queued action. On macOS, requests within capabilities explicitly granted
  at pairing run without further prompts until the owner pauses or disconnects.
  In both clients, requests outside granted capabilities are rejected.
- The session window stays visible with the supporter identity, enabled
  capabilities, live status, and immediate **Pause access** / **Disconnect**
  controls. Pause blocks every remote action locally and synchronizes the
  paused state to the relay. Disconnect ends the session and revokes the device
  credential.
- Commands run only inside the authenticated, owner-started session with Game
  Installer's current Windows token. There is no unauthenticated shell, and no
  bypass of Windows sign-in, UAC, or the secure desktop.
- The diagnostics-only flow is unchanged: each diagnostics report still needs
  local approval and logs remain a separate opt-in. The macOS app has been
  built and locally tested, but has not been verified through the hosted relay
  between two computers.

## Two separate session types

Game Installer keeps **Remote diagnostics** as its existing diagnostics-only
session. A paired supporter may request a report; the device owner approves
each report and logs are separately opt-in.

Windows has a general-purpose **Start Windows Remote Assistance** button in
Settings, so the owner can start PC troubleshooting without selecting a game.
Installed-game context menus also retain a game-specific entry. Both use the
separate assistance pairing mode and require the separate
`game-support:remote-assist` OAuth permission; they do not inherit the
diagnostics permission. General sessions appear to the supporter as “Windows
PC (general assistance)”. The owner grants capabilities at pairing and approves
each requested action on the device before it runs:

- **Window titles and screenshots:** the supporter can list visible titled
  windows and capture one screenshot of a currently visible window by its
  listed ID or of the primary screen. The helper scales and JPEG-encodes the
  image under 300 KiB.
- **Fixed diagnostics:** system summary, visible-window list, and process names.
- **PowerShell commands:** the supporter may run a command of up to 4,000
  characters. It runs through PowerShell without a profile, in a
  non-interactive process, with a 35-second limit and bounded output. It uses
  the Windows permissions of Game Installer itself; this packaged build
  requests administrator access, so commands may run elevated. The command does
  not bypass UAC. Commands and output are not written to logs. Output is
  returned once to the supporter. Stop command and timeout terminate the active
  PowerShell process tree where Windows permits it. This is powerful access and
  should only be used with a trusted supporter.
- **Mouse and keyboard:** control is visibly marked active. The supporter can
  send bounded cursor move/click/scroll, a small named-key list, or up to 200
  characters of text per call. The owner’s **Pause access** button immediately
  blocks new actions in the device process and synchronizes the paused state to
  the relay. The owner may resume or disconnect. Rate limits and one queued
  action at a time constrain the supporter side.

The owner sees the authenticated supporter during pairing and in the session
status, the enabled capabilities, and the active/paused state. Disconnect
revokes the device credential and clears queued results. The relay keeps action
results for at most 60 seconds and delivers them once. No report, screenshot,
or command contents and no tokens are logged by the Worker or local relay.
Existing diagnostics log collection remains an independent unchecked opt-in.

This does not bypass Windows login, UAC, or secure desktop. `SendInput` can be
blocked by Windows when the target has higher integrity or is on the secure
desktop; the helper reports that failure. The packaged Game Installer currently
uses `uac_admin=True`, so its helper process itself can have elevated
integrity. Commands inherit that current privilege level. The helper cannot
control the secure desktop. Input can reach other ordinary desktop
applications while the session is active.

## Architecture and connection flow

1. The Windows app pairs through outbound HTTPS polling to the Cloudflare
   Worker. It opens no inbound port and needs no router change. It displays a
   random one-time code generated with a cryptographically secure random
   source. The Worker stores only the code hash, plus the Auth0 supporter
   identity and device token hash.
2. A supporter calls `pair_device` in an authenticated Codex MCP connection.
   The device owner reviews the supporter and selectively grants capabilities.
   Assistance remains separate from diagnostics-only pairing and requires the
   separate OAuth scope.
3. The Codex MCP tools queue a typed request in the Durable Object. The device
   polls and shows the requested operation; the owner approves or rejects that
   action locally. Only then does it run and return a bounded result. Pause and
   disconnect revoke queued or in-flight results.
4. A supporter retrieves the result once through MCP; screenshot results are
   returned as MCP image content. Actions expire after one minute. Sessions
   expire after one hour without a device poll; unused pairing codes expire
   after five minutes. Disconnect revokes the device credential immediately.

The hosted implementation is in `remote_support/cloudflare/src/index.mjs`; its
Durable Object is SQLite-backed and stores device/session metadata, pending
typed actions, short-lived results, and failed-pairing rate counters. The local
Python relay mirrors the assistance protocol for two-client development tests
and is loopback-only. `remote_support/windows_assistance.py` contains the
Windows screen/window, read-only query, PowerShell, and input adapters. The
Windows assistance UI is integrated. The native macOS app supports pairing-time
capability grants and automatic action execution within those grants. Diagnostics
reports still use per-report approval. The hosted macOS path still needs a real
two-computer test.

PowerShell commands run through the published WinReach MCP server as a private
local stdio child process. The remote Codex MCP connection still terminates at
Game Installer's Worker; WinReach does not open an HTTP listener or Cloudflare
tunnel. The helper starts WinReach only after the owner has started and
confirmed the assistance session, and output is returned only after the device
owner approves the individual command request. The Windows packaging pipeline bundles Node.js 24 and the
pinned `winreach-mcp` `0.2.1` runtime, so recipients do not need Node.js
installed. The bundled runtime is Node.js 24 or newer. Its MIT license is
included at `remote_support/winreach/LICENSE`.

The bridge deliberately leaves WinReach screenshots, input, file transfer, and
its audit file disabled. Game Installer continues to provide its own selected
window screenshot and owner-pausable input. WinReach is not exposed as a second
public MCP endpoint.
The WinReach runtime's general PowerShell tool is reachable only through the
owner-approved Game Installer path; it is not exposed as a second public MCP
endpoint. Its audit log remains off, and command/output content is not saved by
this bridge. See `remote_support/winreach/README.md` for update and packaging
notes.

## State and verification

### Live hosted deployment (checked 2026-12-05)

The Worker at `https://game-installer-support.kevinanil5.workers.dev` is on
version `bbf22930-bdb6-40d0-83b1-96bef62813c2`. A read-only check confirmed its
protected-resource metadata identifies the existing Auth0 issuer and advertises
`game-support:diagnostics`; an unauthenticated `POST /mcp` receives HTTP 401.
The connected Codex MCP tool catalog currently exposes the remote-assistance
tools, which indicates this Codex connection has the separate remote-assist
authorization. Its live `list_devices` call currently returns no active device.
OpenCode's separate OAuth grant is diagnostics-only; it needs its own
`game-support:remote-assist` authorization and re-login to use assistance.

No Mac client code is deployed. No Cloudflare or Auth0 settings were changed as
part of this Mac implementation. Do not interpret local simulator tests as a
hosted two-computer test.

### New source tests (local, not hosted)

The local Python relay and the Worker test harness now verify:

- longer one-time code format and cryptographic generation path;
- wrong, expired, and already-used pairing claims;
- the hosted Worker's existing pairing/poll rate limits;
- single-use pairing and concurrent independent sessions;
- explicit pairing grants (Windows also asks for each queued action; macOS runs
  actions covered by the pairing grant without a second prompt);
- window listing, screenshot, fixed diagnostics, command, input, and the new
  macOS-only Accessibility task path;
- Pause blocking every capability, not only input;
- disconnect and credential revocation;
- preserved diagnostics-only approval flow and OAuth scope separation;
- one-time result retrieval, action expiry, owner rejection, and polling.

The real local Windows adapter check used the current Windows machine, not a
second computer. It verified actual system summary, process enumeration, visible
window enumeration, a real primary-screen JPEG capture, mouse click plus text
and key delivery into an isolated temporary window, and local Pause blocking.
It did not verify delivery across two physical computers, another Windows
version, a non-admin recipient, multi-monitor coordinate mapping, or behavior
against UAC/secure-desktop prompts (which must never be automated). Historical
diagnostics-only two-computer testing does not verify the assistance flow.

## Cloudflare and Auth0 setup

The Worker remains on the existing Cloudflare account, `workers.dev` hostname,
Durable Object binding, and secrets; the currently observed deployed version is
`bbf22930-bdb6-40d0-83b1-96bef62813c2`. This turn did not deploy anything.
The new Mac client is local source. Check the live `wrangler deployments list`
again before any future publish rather than assuming the deployed version has
changed with this working tree.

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
Cloudflare account. Resource metadata currently advertises the diagnostics
scope, unauthenticated `/mcp` returns 401, the connected Codex MCP catalog
contains the assistance tools, and `list_devices` returns an empty list. No
secret values were read.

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
and the Auth0 consent page. Opening a fresh chat refreshed the tool catalog;
this chat now exposes screen, fixed diagnostics, command, input, pause, result,
and disconnect tools. `list_devices` currently returns an empty list, so the
deployment still has no active real device session. No Auth0 changes or new
consent are expected because command and input use the existing remote-assist
scope. The Worker/MCP auth path is verified, but this deployment has not yet
been paired with a real remote device.

A current Windows test executable has been built locally at
`D:\GI-RemoteSupport-VM\Artifacts\remote-assistance-build-20261204\dist\GameInstaller-windows-x64-current.exe`
(253,582,878 bytes; SHA-256
`8bd2cf943b542414f18082692e60a45654a68f4c283a5ae54490f5a72e5a7ca7`). Its
build/work files are also on D:. It has not yet been launched in the isolated
VM or copied to another computer. Do not treat Worker simulator results as
remote connectivity.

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
listed window only; no video stream or dedicated file-transfer tool. Pairing
codes are random, valid for five minutes, single-use, and rate-limited by the
hosted Worker (pair starts per IP, claims per supporter, and attempts per code).
The PowerShell tool is general-purpose and can read or change anything available to
Game Installer's Windows token, including launching apps; the command string is
bounded but is not a sandbox. The owner confirms the full session once, so they
should only do that for a supporter they trust; Pause and Disconnect remain the
immediate stop controls. Stopping a command cannot undo completed changes or
stop a process that the command already detached before cancellation.
Secure-desktop interaction is unavailable. Input coordinate mapping is based on
the primary display, so multi-monitor selection and DPI-specific coordinate
mapping need more work. The local and Worker tests do not run in Cloudflare's
production workerd instance.

## Real two-computer test steps (not yet performed for this source)

1. Build a Windows test executable from this branch. The previously noted
   `GameInstaller-RemoteAssist-Test.exe` predates the automatic-access change,
   so do not use it to verify this behavior.
2. The live Worker is deployed, but this local Mac client is not. Do not use the
   existing Windows installer to test the new Mac UI.
3. On the other Windows computer, right-click an installed game and choose
   **Start Windows remote assistance…**. Start a session and share the
   five-minute one-time code with the supporter.
4. In the authenticated Codex chat, call `pair_device` with the code and have the
   device owner confirm the supporter once.
5. For each window list, screenshot, diagnostic, or command request, approve or
   reject it locally before the helper performs it. Retrieve each result with
   `get_remote_assistance_result`.
6. Run a harmless command such as
   `Get-Process | Select-Object -First 3 Name, Id` and retrieve bounded stdout,
   stderr, and exit code only after approving the displayed command on-device.
7. Test one harmless mouse/keyboard action in a disposable app, verify the
   visible session status, click **Pause access** and confirm every capability is
   blocked, resume, then **Disconnect** and confirm the credential is revoked.
   Never approve UAC or Windows login prompts.

Capture the tool result and device UI/status separately. The current source
tests are local and synthetic; do not claim real two-computer remote assistance
until this succeeds.

## Development tests

```powershell
node --test remote_support/cloudflare/test/worker.test.mjs
python -m unittest tests.test_remote_support_relay
python -m unittest tests.test_owned_games_ui
```

On 2026-12-04 an earlier source update passed 136 Python tests and 15 Worker
tests. In the current work, the focused Python relay suite passes 15 tests and
`node --test remote_support/cloudflare/test/worker.test.mjs` passes 18 Worker tests. A
real local Windows adapter check also exercised system summary, processes,
visible windows, a primary-screen JPEG, mouse/text/key delivery into an isolated
temporary window, and Pause blocking. No two-computer test has been performed.

The two-client local relay integration test includes an actual local Windows
system-summary operation and, when PowerShell is available, an actual harmless
`Write-Output` command after device consent. Worker tests simulate separate
device and supporter clients, capability selection, per-action owner approval
in the relay flow, pause blocking, disconnect/revocation, diagnostics-only
per-report approval, rate limiting, and validation. For visual/input API work, use only an
isolated temporary window and restore the previous foreground window. Do not
run control tests against the user's ordinary apps.
