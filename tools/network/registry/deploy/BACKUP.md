# Registry state backup boundary

Copying the live `registry.db` is not a backup: production's 4 KiB main file
contained zero tables while its WAL held all organizations and links. The
snapshot tool instead uses SQLite's online backup API and verifies the one
standalone result before restic sees it.

The timer runs hourly on the registry host (auto-clune.6). A restore into a
clean container was proven on 2026-08-13: digest and row counts matched, and a
registry started on the copy served real links. The backup holds the registry
database only: no log, no key and no certificate. Blocks (`admin block`) are
rows of that database, so a restore keeps them, back to the hour of the
snapshot: compare `admin block log` with your own record after one.

It consumes four root-owned files in
`/etc/autonomy-registry-backup/`:

- `repository`: the dedicated restic S3 repository URL
- `restic-password`: an independent random repository password
- `access-key-id`: a standard B2 application key id
- `secret-access-key`: that key's secret

The B2 bucket and key require explicit approval after the pre-check records the
exact ownership boundary, endpoint, capabilities, and cost. The serving host
runs no `forget` or `prune`; retention is off-host. No witness key or other
service secret belongs in this backup.
