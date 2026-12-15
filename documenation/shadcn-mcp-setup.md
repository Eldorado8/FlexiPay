# shadcn MCP setup

The shadcn MCP server is configured for this workspace in `.vscode/mcp.json`:

```json
{
  "servers": {
    "shadcn": {
      "command": "npx",
      "args": ["shadcn@latest", "mcp"]
    }
  }
}
```

This lets VS Code with GitHub Copilot use the shadcn registry tools to browse,
search, and add components. Node.js/npm must be installed so `npx` is available.

## Start and verify

1. Open `.vscode/mcp.json` in VS Code.
2. Select **Start** next to the `shadcn` server.
3. Confirm the server reports as running, then try asking Copilot to find or add
   a shadcn component.

The server is configured at the workspace level; it must be started in VS Code
before it is available to Copilot. No custom registry is configured, so the
shadcn default registry is used.

Setup reference: <https://ui.shadcn.com/docs/mcp#vs-code>
