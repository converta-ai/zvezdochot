# Agent egress guard (nftables)

Containers on an `internal: true` Docker network cannot reach anything but their peers.
Some agents, though, need the host network (a web panel, a CLI that expects `localhost`).
For those, `agent-egress-guard.nft` closes loopback and private ranges **per uid** at the
kernel level, so a prompt-injected agent cannot pivot to your browser IDE, the Docker
socket proxy, Postgres or the cloud metadata endpoint.

```bash
sudo install -m 644 deploy/firewall/agent-egress-guard.nft /etc/nftables.d/
sudo cp deploy/firewall/agent-egress-guard.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now agent-egress-guard
sudo nft list table inet agent_guard          # counters of refused connections
sudo journalctl -k | grep agent-guard         # what the agent tried to reach
```

Rollback: `sudo systemctl disable --now agent-egress-guard` (ExecStop drops the table).

Test it from the agent uid before trusting it: every local port except the allowed
ones must answer with a connection reset, LiteLLM must still answer.
