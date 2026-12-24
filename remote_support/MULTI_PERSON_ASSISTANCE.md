# Multi-person remote assistance

## Current flow

Windows and macOS assistance source paths now enter a five-minute waiting room. Game Installer does not display a pairing code for assistance. Each request contains a device label, optional name entered by the Windows owner, game/general-assistance label, platform, expiry, and requested capabilities. The waiting-room credential stays on that device and is never returned by MCP. Diagnostics-only pairing keeps its existing one-time-code flow.

Starting remote assistance grants screen sharing, diagnostics, shell commands, and input for that session, as disclosed on the start screen. The authenticated supporter uses `list_join_requests`, then `accept_join_request` or `accept_join_requests`. The device completes pairing automatically without another approval dialog. Requests expire after five minutes; disconnect and expiry revoke the device credential.

Remote actions and commands run without per-action approval while the session is active. The activity feed records actions. Pause and Disconnect remain per device; operating system permissions and the app user's privileges still apply.

## MCP workflow

1. Call `list_join_requests`; review the person, computer, game, platform, access, and expiry.
2. Call `clear_expired_join_requests` to remove expired assistance entries and revoked credentials from the queue.
3. Call `accept_join_request` or pass selected entries to `accept_join_requests`. Pairing completes automatically on devices running the updated client.
4. Call `list_devices` to see active computers, per-device grants, pause state, and the current action type.
5. Use an existing single-device assistance tool, or `run_remote_assistance_batch` with an explicit task and `device_ids`. Batch tasks are serial by default; `parallel: true` is available for independent tasks only. Each device receives a separate request ID and result. Devices that are paused, disconnected, lack a grant, or cannot queue the action are returned as `skipped` with a reason.
6. Poll each returned request with `get_remote_assistance_result`. Results are one-time and short-lived. Each device can be paused or disconnected independently.

For batch command tasks, each device runs its command independently and records it in the local activity feed.

## Authorization and limits

The hosted MCP queue and assistance tools require `game-support:remote-assist`. Starting assistance grants the session access; no further device prompts are required. Diagnostics-only mode retains its separate report approval flow. The current Worker still uses one configured `OAUTH_ALLOWED_SUB`, so this supports one authenticated supporter identity managing multiple remote people/devices.

The waiting room and batch size are capped at ten selected requests/devices per batch; the session join window is five minutes. Existing Worker and device polling/action rate limits still apply. The supporter must inspect each result.

## Verification status

Local tests exercise waiting-room discovery, automatic pairing and command execution, per-device batch handling, pause, and expiry. These checks do not prove the hosted Worker or updated clients are deployed, or that a real multi-computer session works.
