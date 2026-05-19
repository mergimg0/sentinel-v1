# Sentinel v1

Sentinel is a local-first, model-agnostic cognitive augmentation daemon for
coding-agent sessions. It watches harness events, routes them into
mode-specific queues, and lets supporting modes such as `orange_team`,
`arch_sentinel`, `prompt_forge`, and `loop_worker` inspect or react to the
active session.

This public repository is a cleaned v1 export. Runtime state, local agent
caches, daemon tokens, hook settings, logs, and machine-specific files are not
part of the repository.

## Current Layout

- `daemon.py`, `daemon_*_api.py`, `state.py`, `config.py`: daemon and API
  surface.
- `lib/`: shell helpers for environment, daemon lifecycle, watch setup, and
  harness launchers.
- `modes/`: per-mode prompts, docs, and mode-specific assets.
- `docs/install/AGENT_INSTALL.md`: granular model-agnostic install protocol.
- `docs/plans/`: project plans and roadmap notes.
- `docs/postmortems/`: retained postmortems and operational notes.
- `tests/`: unit and integration tests.

The Python code is intentionally still a flat module layout in this v1 export.
Moving it into a package should be a separate migration because many modules
and tests import each other by root-relative module name.

## Install

For a new machine, start with:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

Then follow `docs/install/AGENT_INSTALL.md`. The install protocol requires an
explicit harness selection and keeps Sentinel state under a home-directory
state root instead of inside the repository.

## Security Posture

- The daemon is intended to bind to `127.0.0.1`.
- Bearer tokens are generated at runtime and written under the configured state
  directory, not committed.
- Harness hook settings are machine-local runtime files.
- Public issues should not include daemon tokens, hook configs, private
  transcripts, local state directories, or agent cache output.

See `SECURITY.md` for reporting and public-repo hygiene notes.
