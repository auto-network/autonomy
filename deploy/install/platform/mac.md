# Platform notes: macOS

**Macs with an Apple processor:** the images are there, nobody has tried it to the
end yet. Tell your user so before you start. Macs with an Intel processor, Colima
and OrbStack haven't been tried either.

- Docker Desktop provides the daemon and `docker compose`. The person opens it
  once and accepts its terms. The memory it takes by itself is enough to start
  (8 GB on a Mac with 24); more helps with several sessions (Settings, Resources).
- About 13 GB of disk after the first start, when the session images are built.
- A Mac with its lid closed sleeps, and the dashboard with it.
- Not on a Mac: dictation, the video tools, the shared browser.
- File-watching and bind mounts are slower than Linux; Autonomy keeps its
  state in a named volume, which is the fast path — don't move the data
  volume to a bind mount for convenience.
- Safari counts as a WebAuthn platform authenticator: the identity step's
  passkey enrolls in iCloud Keychain natively.
