# MCP integrations

Optional host-side MCP servers give the agent tools beyond those installed in
its container or VM. Install and start only the integrations you need.

| Integration | Purpose | Runtime variants |
|-------------|---------|------------------|
| [Godot](godot/README.md) | Launch the editor, run projects, and inspect scene/debug information | Docker and Firecracker |

Runtime images and launchers live separately in
[`v1-docker/`](../v1-docker/README.md) and [`v2-vmm/`](../v2-vmm/README.md).
The integrations currently register servers with Copilot; they do not yet
provide configuration adapters for other agent harnesses.
