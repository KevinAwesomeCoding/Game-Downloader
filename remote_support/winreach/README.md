# WinReach MCP runtime in Game Installer

Game Installer includes the published `winreach-mcp` npm package at exactly
version `0.2.1` and its MIT license. The Windows build also bundles a Node.js
24-or-newer runtime. This avoids requiring another computer to install Node.js.
The lockfile overrides WinReach's upstream Zod `4.3.6` with patched `4.6.6`;
the local MCP integration test passes with this compatible override and the
production dependency audit reports no known vulnerabilities.

Game Installer starts WinReach as a **local MCP stdio child process** only when
an owner-approved PowerShell command is run. Codex does not connect directly to
the WinReach server. Remote requests still go through the authenticated Game
Installer Worker and Durable Object. The existing on-device prompt displays the
exact command before execution, and the owner reviews output before sharing it.
The child is closed when the assistance session ends; cancelling a command
terminates the WinReach process tree.

WinReach's screenshot, desktop input, file transfer, HTTP, tunnel, and audit
features are not enabled through this bridge. Game Installer retains its own
selected-window screenshot, local pause, bounded input, pairing, per-action
approval, expiry, and disconnect behavior. WinReach is started with audit
logging disabled; no command text or output is persisted by this integration.

To refresh the vendored runtime, review a specific upstream release and update
`package.json` and `package-lock.json` together. Recheck the upstream license,
tool defaults, and security documentation, then run Game Installer's Windows
relay/UI integration tests. Do not enable WinReach's public HTTP or tunnel mode
inside the app.

Upstream project: <https://github.com/GhouI/winreach-mcp>
