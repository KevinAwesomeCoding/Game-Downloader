# Personal Remote Support Console

The Settings page now has **Open Remote Support Console**. It is a supporter-side
control room for the existing Game Installer waiting room and multi-device MCP.

## Current workflow

1. The supporter opens the console and connects to OpenCode. The console starts
   `opencode acp` as a private child process and exchanges JSON-RPC over stdin
   and stdout. It creates an app-owned project config in the Game Installer
   support workspace; it does not change the user's global OpenCode config or
   read/copy OAuth files.
2. ACP loads the support MCP connection from the user's OpenCode configuration.
   The console selects the verified loopback model
   `qwen-local/qwen3-coder-30b-heretic-q4`. It fails closed if that model is
   unavailable rather than sending remote computer data to a hosted fallback.
   The app's private workspace keeps the user's global OpenCode settings and
   OAuth data intact.
3. OpenCode has three console-only modes: inventory can call only
   `list_join_requests` and `list_devices`; planning has no tools; execution
   denies local tools and asks before each support MCP call. **Refresh queue and
   sessions** uses inventory mode. Requests and active devices are shown
   separately. The owner still starts assistance on the device and controls its
   grants; queue acceptance cannot grant additional device permissions. For
   OpenCode MCP Code Mode, inventory permits the `execute` wrapper while its
   nested MCP rules allow only those two read-only tools. Execution asks for
   both the wrapper and the matching named MCP tools.
4. The supporter can accept or deny checked requests, pause checked active
   sessions, or confirm and disconnect checked sessions. Batches are limited to
   ten. Each request is scoped to the exact selected device IDs.
5. A task must have one to ten explicitly checked active targets. OpenCode first
   receives the selected IDs, displayed grants, pause state, and request in
   tool-free planning mode. The console shows the proposed plan and waits for
   the supporter to choose **Run this plan**. During execution, each support MCP
   call displays its title and exact arguments for a one-time allow or reject.
   ACP tool updates feed separate per-computer activity lanes; returned per-device
   result rows are shown as they arrive. A second OpenCode ACP process carries
   pause/disconnect actions so they do not wait behind the main task prompt.
6. For Game Installer work, OpenCode can use the structured `game` task through
   `run_remote_assistance_batch`: catalog search, availability, install, update,
   launch, and status. Install/update actions enter the normal local download
   queue; status reports queue state and bounded progress/error summaries. Each
   device is handled independently, so a batch can show different results for
   each computer.

## Limits in this implementation

- The console uses OpenCode prompt orchestration, not a direct MCP client.
  Actions still depend on the selected OpenCode model making the requested tool
  call. The app-owned ACP policy denies local tools during planning and requires
  a one-time supporter decision for support MCP calls. The remote relay and
  device grants remain the final authority; a supporter allow does not expand
  what the device owner granted.
- Game Installer actions are limited to games in the running app's loaded
  catalog. They do not accept arbitrary paths or shell text. Search is capped
  to 20 results; install and update use the app's normal download queue; update
  currently queues the normal catalog install flow, which can download the base
  archive again before applying the update. Launch follows the app's existing
  launch path, which may still show its normal local dialogs. The task is
  available only to Windows assistance sessions whose owner granted
  **PowerShell commands and Game Installer actions**. That pairing grant also
  enables the existing command capability; it is not a separate narrow game
  grant. The Worker and local relay enforce the Windows platform and repair
  grant before creating or delivering a game task.
- Queue/session inventory still uses Refresh; there is no hosted push stream.
  Tool calls and returned MCP results stream into the task lanes, but long-running
  download progress updates appear only when OpenCode requests `status` again.
  A result is not proven until it is visible here and the remote device activity
  confirms it.
- Freepi's DeepSeek model is not enabled in the support console. A temporary
  OpenCode project using the already-saved `freepi-official` credential called
  a disposable local MCP tool and returned its fixed synthetic result. No
  device data was involved. Freepi's [terms](https://freepi.ai/terms) say not
  to use the service for personal data; free-tier sessions may be retained,
  trained on, licensed, or sold, and requests may be routed to third parties.
  The API key is for personal use, and putting it behind an app used by others
  requires a separate written agreement. Real remote-support results can
  contain personal information, so this console does not send them to Freepi.
- The Worker source is deployed as `de740f17-76c8-4ccc-97bf-e0d27a03e54f`.
  The existing OAuth scopes and Cloudflare settings were not changed. An
  authenticated MCP probe sent a `game/search` task to an intentionally invalid
  device ID and got the expected inactive-device skip; that proves the deployed
  Worker accepted the new task type without creating a device action. It does
  not prove an active Game Installer host executed it.

## Owner controls and scope

Each device owner must start assistance on their own computer and choose the
capabilities shown there. The console lists those grants and avoids selecting
paused devices for a new task. Device-side Pause and Disconnect remain the
authoritative block on remote actions. OpenCode runs on the supporter computer;
the remote host receives only actions admitted by the support MCP and the
existing device grants.

The OpenCode ACP child processes are closed when the console closes. No bearer
token or OAuth refresh token is copied into Game Installer. Support MCP permission
requests are answered only with an advertised one-time allow/reject option;
“allow always” is not offered. OpenCode may retain the console session transcript
under its normal local session history, including the supporter task text and
returned MCP summaries.

## Verification status

The console prompt validation, ACP policy, permission response, and lane tests are in
`tests/test_remote_support_console.py`; the structured Game Installer API tests
are in `tests/test_game_installer_assistant_api.py`. Tests cover the nested ACP
permission response, tool-free plan prompt, isolated policy config, per-device
MCP result parsing, bounded ACP response timeout, and Windows Game Installer
action dispatch. All 181 Python tests and 28 Worker tests passed. Wrangler's
dry run passed and the Worker is deployed. OpenCode 1.19.6 initialized the
app-owned workspace, exposed the inventory/planning/execution mode choices, and
successfully switched through them locally. The installed OpenCode 1.19.6
resolved the corrected hyphenated server permission names and `execute` rules.
With the app-owned workspace's prior OpenCode free DeepSeek model, both a
plain prompt and an inventory prompt timed out with no ACP events. Selecting
the already-installed local Qwen 30B model in that same ACP bridge
did emit tool-call updates and completed the authenticated hosted
`list_devices` request while the inventory was empty. The bridge now selects
that local model by default, fails closed without it, and the updated default
completed the hosted inventory call as well. The local server used about 10 GB
of memory. A separate temporary workspace configured for Freepi
DeepSeek also called a synthetic local MCP tool and received its fixed result;
no device data was involved. Freepi is not enabled for live support because its
terms say not to send personal data. The hosted inventory path is verified only
for an empty list; the actual one-time permission dialog, actions against an
active device, and multi-computer behavior remain unverified. The Windows app
has not been repackaged.
