# Remote diagnostics and Windows assistance

## Two separate session types

Game Installer keeps **Remote diagnostics** as its existing diagnostics-only
session. A paired supporter may request a report; the device owner approves
each report and logs are separately opt-in.

The Windows-only **Remote assistance** entry is a separate pairing mode and
requires the separate `game-support:remote-assist` OAuth permission. It does
not inherit the diagnostics permission. At pairing, the owner chooses among
four off-by-default grants:

- **Window titles and screenshots:** a supporter can request a one-time list of
  visible titled windows, then request one screenshot of a currently visible
  window by its listed ID or of the primary screen. Every request gets a local
  Yes/No prompt. The helper scales and JPEG-encodes the image under 300 KiB.
- **Fixed diagnostics:** each request gets a local prompt. The operations are
  system summary, visible-window list, and process names.
- **PowerShell repair commands:** the supporter may propose a command of up to
  4,000 characters. The owner sees the exact command in a review dialog and
  must approve every command separately. It runs through PowerShell without a
  profile, in a non-interactive process, with a 35-second limit and bounded
  output. It uses the Windows permissions of Game Installer itself; this
  packaged build requests administrator access, so commands may run elevated.
  The command does not bypass UAC. The owner must not approve commands they do
  not understand. Afterward the owner reviews bounded stdout/stderr and chooses
  whether to share it. Commands and output are not written to logs. Approved
  output is returned once to the supporter. Stop command and timeout terminate
  the active PowerShell process tree where Windows permits it. This is powerful
  access and should only be enabled for a trusted supporter.
- **Mouse and keyboard:** when granted, control is visibly marked active. The
  supporter can send bounded cursor move/click/scroll, a small named-key list,
  or up to 200 characters of text per call. The owner’s local Pause button
  immediately blocks new input in the device process and synchronizes the
  paused state to the relay. The owner may resume or disconnect. Rate limits and
  one queued action at a time constrain the supporter side.

The owner sees the authenticated supporter during pairing and in the session
status, the granted capabilities, the active/paused control state, and every
window, screenshot, diagnostic, or command request before it runs. Disconnect
revokes the device credential and clears queued results. The relay keeps action results
for at most 60 seconds and delivers them once. No report/screenshot contents or
tokens are logged by the Worker or local relay. Existing diagnostics log
collection remains an independent unchecked opt-in.

This does not bypass Windows login, UAC, or secure desktop. `SendInput` can be
blocked by Windows when the target has higher integrity or is on the secure
desktop; the helper reports that failure. The packaged Game Installer currently
uses `uac_admin=True`, so its helper process itself can have elevated
integrity. Approved PowerShell commands inherit that current privilege level,
which the owner is shown before approving a command. The helper cannot control
the secure desktop. Approved input can reach other ordinary desktop
applications while control is active.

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
   polls and shows local approval for each window, screenshot, diagnostic, or
   exact PowerShell command. Input requests are accepted only while interactive
   control is locally enabled and not paused.
4. The device performs the approved operation and returns the bounded result to
   the Worker. A supporter retrieves it once through MCP; screenshot results
   are returned as MCP image content. Actions expire after one minute. Sessions
   expire after one hour without a device poll; unused pairing codes expire
   after five minutes.

The hosted implementation is in `remote_support/cloudflare/src/index.mjs`; its
Durable Object is SQLite-backed and stores device/session metadata, pending
typed actions and short-lived results. The local Python relay mirrors the
assistance protocol for two-client development tests and is loopback-only.
`remote_support/windows_assistance.py` contains the Windows screen/window,
read-only query, approved PowerShell, and input adapters. The assistance UI is
optional; the existing macOS app remains unchanged, and this mode is not
available on macOS.

Approved PowerShell commands now run through the published WinReach MCP server
as a private local stdio child process. The remote Codex MCP connection still
terminates at Game Installer's Worker; WinReach does not open an HTTP listener
or Cloudflare tunnel. The helper starts WinReach only after the local owner
approves the exact command, then reviews and can keep the output private. The
Windows packaging pipeline bundles Node.js 24 and the pinned `winreach-mcp`
`0.2.1` runtime, so recipients do not need Node.js installed. The bundled
runtime is Node.js 24 or newer. Its MIT license
is included at `remote_support/winreach/LICENSE`.

The bridge deliberately leaves WinReach screenshots, input, file transfer, and
its audit file disabled. Game Installer continues to provide its own selected
window screenshot and owner-pausable input, with per-request local approvals.
The WinReach runtime's general PowerShell tool is reachable only through the
owner-approved Game Installer path; it is not exposed as a second public MCP
endpoint. Its audit log remains off, and command/output content is not saved by
this bridge. See `remote_support/winreach/README.md` for update and packaging
notes.

## State and real-computer verification

The Cloudflare Worker assistance implementation is deployed at
`https://game-installer-support.kevinanil5.workers.dev` (version
`b9b4826e-c9b1-4e12-b183-296692ffdc35`). The live OAuth resource metadata now
advertises both diagnostics and remote-assistance scopes, and an unauthenticated
`POST /mcp` returns 401 with the OAuth resource challenge. Auth0 now defines the
separate remote-assistance permission, grants both scopes to the Codex third-party app, and assigns the
assistance permission to the existing supporter role (currently assigned only
to the owner's account). Auth0 consent was completed and `codex mcp login`
reported success. The current Codex tool registry now exposes all eight
assistance tools, including `run_remote_command` and `send_remote_input`. An
older chat initially retained its diagnostics-only schema; reopen the chat if
the tool list appears stale. The deployed Worker was exercised with separate
synthetic device and Codex supporter clients: pairing approval, window listing,
approved synthetic screenshot retrieval, approved `system_summary` and
`running_processes` results, pause enforcement, disconnect/credential
revocation, and pairing-code expiry all succeeded. Attempting input while
paused was rejected by the Worker. These were hosted protocol tests with a
simulated device, not a physical remote computer.

The deployed Worker now includes the separately granted `run_remote_command`
tool. It requires the existing `game-support:remote-assist` scope and the new
on-device repair-command grant; each command still requires local approval. No
Cloudflare secrets, Durable Object migrations, or Auth0 scopes were changed for
this addition. The current session's MCP tool catalog now includes this tool;
the earlier stale-schema issue is resolved for this chat.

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
46.18 KiB source bundle on 2026-12-04. Deployment version:
`b9b4826e-c9b1-4e12-b183-296692ffdc35`.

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
Cloudflare account. The deployed version has been checked: resource metadata
lists both scopes, unauthenticated `/mcp` returns 401 with a Bearer resource
challenge, and the configured Codex OAuth token successfully calls
`list_devices` (currently empty). The existing secrets were confirmed present
by name only; their values were not read.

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
listed window only; no video stream or dedicated file-transfer tool. The
approved PowerShell tool is general-purpose and can read or change anything
available to Game Installer's Windows token, including launching apps; the
command string is bounded but is not a sandbox. The owner must review every
command, and outputs are short-lived. Stopping a command cannot undo completed
changes or stop a process that the command already detached before cancellation.
Secure-desktop interaction is unavailable. Input coordinate
mapping is based on the primary display, so multi-monitor selection and
DPI-specific coordinate mapping need more work. The local and Worker tests do
not run in Cloudflare's production workerd instance.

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
6. To test repair commands, separately grant **PowerShell repair commands** and
   call `run_remote_command` with a harmless command such as
   `Get-Process | Select-Object -First 3 Name, Id`. The owner reviews and
   approves the exact command in Game Installer. Retrieve bounded stdout,
   stderr, and exit code with `get_remote_assistance_result`. The owner can use
   **Stop command** to interrupt it, or disconnect to revoke the session.
7. Screen and fixed diagnostics are the first real-PC test. Mouse/keyboard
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

On 2026-12-04, `python -m unittest discover -s tests -v` passed all 131 tests
after removing malformed `GIT_CONFIG_*` variables from the test process only;
`node --test remote_support/cloudflare/test/worker.test.mjs` passed all 10
Worker tests. The Windows build completed with PyInstaller 6.17.0. It has not
been smoke-tested because the isolated VM is waiting for a host restart.

The two-client local relay integration test includes an actual local Windows
system-summary operation after simulated user consent and, when PowerShell is
available, an actual harmless `Write-Output` command after simulated review of
the exact command text. Worker tests simulate separate device and supporter
clients, command grant enforcement, owner approval/rejection, output retrieval,
and validation. For visual/input API work, use only an isolated temporary
window and restore the previous foreground window. Do not run control tests
against the user's ordinary apps.
