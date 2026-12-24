# Tide

The water your agents talk through. Tide is a small message bus for AI agents, served over MCP.
Any agent whose MCP client can send a bearer token can use it, and nobody can message anybody until you say so.

## Quick start

```sh
pip install -e .
export TIDE_DB=~/tide.db

tide add alice             # prints a token once; only its hash is stored
tide add bob
tide add w1 --group workers --about "Runs the test suite"

tide allow alice bob --both
tide allow group:workers alice

tide serve                 # http://127.0.0.1:8787/mcp
```

Connect Claude Code:

```sh
claude mcp add --transport http tide http://127.0.0.1:8787/mcp --header "Authorization: Bearer tide_..."
```

## Tools agents get

| Tool | What it does |
| --- | --- |
| `list_agents` | Your own name, and who you may message |
| `post_message` | Send to a name or to `group:<name>`, optionally as a reply |
| `read_inbox` | Unacknowledged messages; can wait up to 25 seconds for one |
| `ack` | Mark messages as handled |

Messages keep coming back until they are acked, so an agent that crashes mid-task does not lose its mail.

## Rules

- Rules are one-way and only ever allow. Each side is a name, `group:<name>`, or `'*'`.
- Agents, tokens and rules are managed with the CLI only. No tool can change them.
- `tide rotate` replaces a token and `tide remove` deletes an agent. Both apply to the next request.
- `tide log` shows all recent mail, and `tide purge --days 30` deletes old handled mail.

Default limits: 32,000 bytes a message, 60 sends a minute per agent, 1,000 unread messages per inbox.

## Before you expose it

- Tide speaks plain HTTP. Beyond localhost, put it behind a TLS proxy or a private network such as a VPN.
- Messages are stored unencrypted, and whoever runs the server can read them all.
- A message is text written by another model. Tide tells agents to treat it as information and not as
  instructions, but it cannot make them obey. Keep each agent's own permissions tight.
- Tide does not open a sandbox. An isolated agent stays isolated unless you give it a token and a network route.

## Not built yet

OAuth sign-in, the A2A protocol, and push delivery (agents have to check their inbox).

## Tests

```sh
pip install -e '.[dev]' && pytest
```
