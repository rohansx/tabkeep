<p align="center">
  <img src="assets/banner.svg" alt="tabkeep" width="820">
</p>

<p align="center">
  <a href="#install"><img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-3776ab?logo=python&logoColor=white"></a>
  <img alt="License" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Linux-informational?logo=linux&logoColor=white">
  <img alt="Terminals" src="https://img.shields.io/badge/terminals-Konsole%20%7C%20Ghostty-7dd3fc">
  <img alt="Tests" src="https://img.shields.io/badge/tests-65%20passing-brightgreen">
</p>

# tabkeep

**Save and restore your terminal tabs across reboots — including the AI-agent session running inside each tab.**

You close your terminal (or reboot) and lose everything: which directories each tab was in, and — the part nothing else restores — the **Claude Code / opencode / pi session** you had going in each one. Bookmarks only reopen a directory. `tabkeep` snapshots the whole layout and brings it back, agent sessions and all.

```console
$ tabkeep save
saved: 3 window(s), 21 tab(s) → ~/.local/state/tabkeep/state.json

# ...reboot...

$ tabkeep restore
restored 21 tab(s) from ~/.local/state/tabkeep/state.json
#  → every tab reopens at its directory, each agent resumes with `claude --resume <id>`
```

Each snapshot records, per tab:

- **working directory**
- **tab title** and profile
- **which resumable tool was running** (`claude`, `opencode`, `pi`) and its **session id**, plus the exact replay command (`claude --resume <id>`, `opencode -s <id>`, `pi --session <id>`)

On restore, each tab reopens `cd`'d to the right place and re-launches its agent **inside the shell** — quit the tool and you drop back to a live shell instead of the tab closing.

---

## Terminal support

| Terminal | Save (enumerate tabs) | Restore | Notes |
|---|:---:|:---:|---|
| **Konsole** (KDE) | ✅ full | ✅ tabs in one window | Uses Konsole's D-Bus — windows, tabs, titles, cwd, profile all recovered exactly. |
| **Ghostty** | ✅ cwd + session | ⚠️ one window per tab | Ghostty has no query IPC, so tabs come from `/proc`: every shell's cwd + agent session is captured, but **no per-window/tab grouping or titles**, and restore opens **windows, not tabs** (Ghostty's IPC can't create tabs). |
| kitty, wezterm, … | ⛔ not yet | — | Have their own IPC (`kitty @ ls`, `wezterm cli`) — proper adapters welcome as PRs. |

> tabkeep is honest about its edges: it does what it can prove works on your terminal, and the table above says exactly how far that goes.

## Install

```bash
uv tool install -e .          # provides `tabkeep` on your PATH
```

**Konsole users** — one-time setting so tabkeep can resume sessions inside tabs:

```bash
kwriteconfig6 --file konsolerc --group KonsoleWindow \
    --key EnableSecuritySensitiveDBusAPI true
```

Without it, Konsole tabs still restore at the right directory — just without agent auto-resume (Konsole denies `runCommand` over D-Bus). ⚠️ This setting lets any program on your session bus type into your Konsole tabs; enable it knowingly.

**Ghostty** needs no setup — restore uses `ghostty +new-window`.

## Usage

```bash
tabkeep save                  # snapshot every terminal window/tab now
tabkeep status                # show what's in the latest snapshot
tabkeep restore               # re-create everything from the snapshot
tabkeep restore --dry-run     # print what would happen, spawn nothing
tabkeep restore --state-file <path>   # restore a specific snapshot
tabkeep list                  # historical snapshots
tabkeep clean --keep 10       # prune history
```

State lives in `~/.local/state/tabkeep/state.json` (atomic writes; timestamped copies in `history/`).

## Surviving reboots

Enable the bundled systemd user timer — it snapshots every 2 minutes, and a guard prevents an empty or post-reboot snapshot from ever clobbering the state you haven't restored yet:

```bash
cp systemd/tabkeep-save.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now tabkeep-save.timer
```

After a reboot, open one terminal and run `tabkeep restore`. (Auto-restore on login is left opt-in so a login never spawns windows you didn't ask for — add a `tabkeep restore` autostart entry if you want it.)

## How it works

```mermaid
flowchart LR
  subgraph save["tabkeep save"]
    K["Konsole D-Bus<br/>windows · tabs · cwd · title"]
    P["/proc scan<br/>ghostty shells · cwd"]
    I["intent detectors<br/>walk process tree →<br/>read agent session store"]
    K --> S
    P --> S
    I --> S
    S["state.json<br/>(cwd + title + session id)"]
  end
  S --> R
  subgraph restore["tabkeep restore"]
    R{per terminal}
    R -->|konsole| KA["newSession + setTitle<br/>+ runCommand (resume)"]
    R -->|ghostty| GA["ghostty +new-window<br/>-e sh -c 'cd … && resume; exec shell'"]
  end
```

- **Snapshot** — Konsole is read through its own D-Bus (`org.kde.konsole-<pid>` → `/Windows/N` → `/Sessions/N`); Ghostty and other proc-parented terminals are found by scanning `/proc` for the terminal's shell children, with each shell's cwd from `/proc/<pid>/cwd`. Agent sessions are detected by walking the process tree under each tab's shell, then reading the tool's own session storage (`~/.claude/projects/…`, opencode's SQLite, `~/.pi/agent/sessions/…`) for the most recent session in that directory.
- **Restore** — dispatched per terminal: Konsole is driven over D-Bus into one window with real tabs; Ghostty is restored via `ghostty +new-window`, one window per surface.

### Known ceilings (deliberate)

- Two tabs running the same tool in the same directory resolve to the same (most recent) session id.
- Window geometry / virtual-desktop placement isn't restored.
- Ghostty: no tab grouping or titles on save; restore opens windows, not tabs.

## Development

```bash
uv run pytest -q      # 65 tests, all external I/O (D-Bus, /proc, detectors) injectable
```

Everything that touches the system is behind a small interface and faked in `tests/conftest.py`, so the suite runs hermetically anywhere.

## License

MIT © rohansx
