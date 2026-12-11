---
name: syncing-skills-across-tools
description: Preview and synchronize a Skill to existing peer AI-tool skills directories when cross-tool mirroring is requested or required.
---

# Syncing Skills Across Tools

## Core rule

Treat the edited Skill as the only source of truth. Never write to a target before the user has seen and explicitly approved the normalized target paths, deletion summary, source Skill size, and estimated target size changes in the current conversation. Sizes are logical file sizes reported in KB, where 1 KB is 1024 bytes.

## Default discovery

When the user does not provide a specific skills directory, resolve the current
user home first and scan it for existing peer `skills` directories. On Windows,
use `%USERPROFILE%` as the primary answer, then `%HOMEDRIVE%%HOMEPATH%`, and
finally the runtime home fallback. On POSIX, use `$HOME` and then the runtime
home fallback. Scan only the home itself and its direct child tool directories;
never recurse through projects, caches, plugins, or dependencies. Also check these two locations relative to the current user home, and include each only if it already exists:

- Antigravity (agy): `~/.gemini/config/skills`
- MiniMax Code (mcode): `~/.minimax/agents/mavis/skills`

Only ask the user for a path after this automatic home discovery completes and
finds no existing peer directory. A supplied `--user-home`/tool root overrides
the detected home, but does not authorize creating a missing `skills` root.

## Required workflow

1. Finish and validate the source Skill.
2. Run the bundled script without `--apply` and request JSON output.
3. Present the source, its size in KB, every target absolute path, each create/replace/delete count, each target's estimated net size change in KB, and the total estimated net size change.
4. Ask whether to synchronize to exactly those targets. Stop and wait.
5. After explicit approval, run with the returned plan fingerprint and only the approved paths.
6. If the plan changed, return to step 2 and ask again.
7. Report every success, skip, and failure.

## Approval gate

- Treat the user's initial request to create and sync as intent, not final approval.
- Ask for approval only after showing the source size and per-target and total estimated net size changes in KB.
- Accept approval only after showing the final normalized paths and deletion counts in the current conversation.
- Treat vague replies, silence, and approval from an earlier conversation as no approval.
- Apply only to paths explicitly approved in the latest reply.
- If the fingerprint changes, preview again and ask again.
- If no peer directory is found, ask for an existing tool root or `skills` directory.
- If the user declines or does not reply, stop without target changes.

Never guess a tool-specific directory, create a tool root, manually copy around
the script, or reuse stale approval. Deterministic OS user-home discovery is
allowed and should run before asking the user for a path.

## Quick reference

| Situation | Required action |
|---|---|
| Preview found peers | Show exact paths, deletion counts, source size, and estimated net size changes in KB, then wait |
| No peer found after automatic home scan | Ask for an existing tool root or `skills` path |
| User approved a subset | Pass only that subset as `--approved-target` |
| Fingerprint changed | Preview again and request new approval |

## Common mistakes

- Calling each product an Agent instead of an AI coding tool or Skill host.
- Adding tool-specific metadata such as `agents/openai.yaml`.
- Recursively scanning caches, plugins, dependencies, or projects.
- Treating the initial request as approval or hiding deletion counts.
- Copying manually instead of using the preview and fingerprint workflow.

## Running the script

```bash
python -B scripts/sync_skills.py --source <skill-dir> --dry-run --json
python -B scripts/sync_skills.py --source <skill-dir> --apply \
  --plan-fingerprint <fingerprint> --approved-target <path> [--approved-target <path> ...]
```

Exit codes: 0 success, 1 partial failure, 2 invalid input or changed plan, 3 user input required.
