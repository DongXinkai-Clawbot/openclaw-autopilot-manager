# openclaw-autopilot-manager (ocam)

A tiny macOS-only CLI to quickly **check** and **manage** OpenClaw’s common autopilot-related `launchd` LaunchAgents.

It’s meant for the “is the bot alive?” moment:
- Are the LaunchAgents loaded / running?
- What do their stdout/stderr logs look like?
- What’s the OpenClaw gateway/dashboard URL?

> This tool is intentionally conservative: it only manages a small, explicit list of labels.

## Managed services (default)

- `ai.openclaw.autopilot`
- `ai.openclaw.telegram-dispatcher`
- `ai.openclaw.cron-selfheal`

It expects their plists at:

- `~/Library/LaunchAgents/ai.openclaw.autopilot.plist`
- `~/Library/LaunchAgents/ai.openclaw.telegram-dispatcher.plist`
- `~/Library/LaunchAgents/ai.openclaw.cron-selfheal.plist`

And tails logs based on the `StandardOutPath`/`StandardErrorPath` used by those plists.

## Install

Because many macOS Python installs are **externally managed** (PEP 668), installing into the system site-packages may fail. Use one of the options below.

### Option A: pipx (recommended, if you have it)

```bash
pipx install .
```

### Option B: venv (works everywhere)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .

# run
ocam status --gateway
```

After install, you get either command:

- `ocam`
- `openclaw-autopilot-manager`

## Usage

### Status

```bash
ocam status
ocam status --gateway
ocam status autopilot telegram-dispatcher
```

### Start/stop/reload (LaunchAgents)

```bash
ocam start
ocam stop telegram-dispatcher
ocam reload autopilot
```

### Logs

```bash
ocam logs
ocam logs autopilot -n 200
ocam logs gateway -n 200
```

### Dashboard URL

```bash
ocam dashboard
```

### Queue stats (best-effort)

```bash
ocam queues
```

This scans `~/.openclaw` for files that look like `outbox` / `sent` / `queue`. Because OpenClaw plugins can vary, it may show “no obvious queue files found” on some setups.

## Notes

- macOS-only (uses `launchctl` in the user `gui/$UID` domain).
- Safe shelling: only uses `launchctl`, `openclaw gateway status`, and `tail`.

## License

MIT
