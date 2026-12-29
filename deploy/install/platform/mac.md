# Platform notes: macOS

**Macs with an Apple processor:** installing a release there has not been tried
yet. Tell your user so before you start. Macs with an Intel processor, Colima
and OrbStack haven't been tried either.

- Docker Desktop provides the daemon and `docker compose`. The person opens it
  once and accepts its terms.
- Memory: on a Mac with 24 GB, Docker Desktop allowed itself 8 GB. It keeps what it
  has taken while Autonomy runs. Autonomy itself runs with 4 GB; sessions at work
  need more. The limit is changed under Settings, Resources.
- About 13 GB of disk after the first start, when the session images are built.
- A Mac with its lid closed sleeps, and the dashboard with it.
- Not on a Mac: dictation, the video tools, the shared browser.
- File-watching and bind mounts are slower than Linux; Autonomy keeps its
  state in a named volume, which is the fast path — don't move the data
  volume to a bind mount for convenience.
- In Safari the passkey of the set-up goes into iCloud Keychain.
