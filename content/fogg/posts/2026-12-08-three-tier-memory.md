---
title: Adding Three-Tier Memory to Fogg
date: 2026-12-08
tag: Feature
version: Memory
summary: Fogg now tracks active working tasks across voice turns, keeps learned preferences bounded, and archives past fixes into a local SQLite FTS5 index you can search by voice or CLI.
---

Until now, Fogg's conversation context was purely short-term: a rolling window of recent turns (`[conversation] memory_s = 180`). That worked for quick follow-ups, but fell apart the moment you stepped away for ten minutes, switched between two tasks, or asked *"what did we change to fix Bluetooth last week?"*

We added a **three-tier local memory system** designed for voice workflows—fast to route, strict about token budgets, and 100% stored on your machine.

## How the Three Tiers Work

| Tier | Backing store | Purpose | Default budget |
| :--- | :--- | :--- | :--- |
| **1. Working tasks** | `~/.local/state/fogg/working_tasks.json` | Active multi-step tasks, touched files, next steps, and Claude `--resume` checkpoints | Up to `3` slots, `45m` idle TTL, clean rollover every `8` turns |
| **2. Learned preferences** | `~/.config/fogg/learned.md` | Permanent behavioral rules you teach Fogg (*"always be concise"*, *"prefer rg over grep"*) | Capped at `25` rules / `2000` chars |
| **3. Cold archive** | `~/.local/state/fogg/memory.db` (SQLite FTS5) | Archived tasks and past fixes, searched on demand rather than stuffed into every prompt | Up to `500` entries, `90` days retention |

### Bounded by default

The biggest trap with agent memory is silent prompt bloat. Fogg avoids it by separating **hot working state** from **cold history**:

- Active slots track structured task state (`status`, touched files, next step) and expire automatically into the cold archive after 45 minutes of idle time.
- Long `--resume` sessions roll over cleanly after `session_max_turns = 8` with a compact checkpoint so latency and context stay crisp.
- Cold history never rides along on every voice command—it is only queried when you (or the agent) explicitly search for a past task.

## Voice & CLI Controls

Ask Fogg naturally while talking:

- *"What were we working on?"* — inspect active working-task slots
- *"Drop the current task"* — close and archive an active slot
- *"What did we fix with Bluetooth?"* — search the local SQLite FTS5 archive

Or inspect and manage memory directly from the terminal:

```bash
fogg memory status                      # active slots, learned rules, archive count
fogg memory search "bluetooth"          # query cold FTS5 archive
fogg memory drop                        # archive the latest active working task
fogg memory clear --working             # clear active slots (--archive / --all)
```

## Configuration

Every limit lives under `[memory]` in `~/.config/fogg/config.toml` and reloads live on the next press:

```toml
[memory]
enabled = true
working_slots = 3           # max concurrent active working-task slots (Tier 1)
working_ttl_s = 2700        # idle expiry before archiving to cold FTS5 (45m)
session_max_turns = 8       # --resume turn cap before clean checkpoint rollover
max_learned_rules = 25      # Tier 2 learned.md entry cap
max_learned_chars = 2000    # Tier 2 learned.md total character cap
archive_max_entries = 500   # Tier 3 SQLite FTS5 archive cap
archive_retention_days = 90 # Tier 3 archive retention window
```

Everything stays local under `~/.config/fogg/` and `~/.local/state/fogg/`—nothing is synced externally, and you can inspect or wipe any tier in one command.
