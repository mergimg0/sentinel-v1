# Security

Sentinel is designed as a local daemon for a developer workstation. Do not
expose the daemon port to a network interface or commit runtime state.

## Public Repo Hygiene

Do not commit:

- `.claude/` or `.codex/` runtime directories
- daemon tokens
- hook configuration containing local tokens
- transcript caches
- local state directories
- logs, SQLite databases, or generated research output
- private project paths or machine-specific credentials

## Reporting

If you find a real secret, credential, or remote-exploitable vulnerability in
this public repository, report it privately to the maintainer before opening a
public issue.

## Known Audit Notes

This v1 export is local-first software, not a hardened remote service. Treat
warnings around dynamic URL fetching, subprocess orchestration, and local-file
state as areas to audit before adapting Sentinel to any networked deployment.
