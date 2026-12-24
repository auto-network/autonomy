# Platform notes: Windows (WSL2)

Autonomy runs in Linux, and Windows can run Linux inside itself: that is WSL2.
**Seen working** on Windows Server 2025 with Ubuntu 26.04, with Edge. **Not yet
tried on Windows 10 or 11.** Tell your user so before you start.

## Step by step

Windows asks for two things in between that nobody expects; they are named here.

1. **Turn Linux on.** Right-click Start, open Terminal or PowerShell as
   administrator, and type `wsl --install`. When it says that changes need a
   restart, restart Windows.
2. **Get Ubuntu.** After the restart a window may open by itself and go on. If
   nothing opens, open Terminal (a normal one) and type `wsl --install` again.
3. **Close "Welcome to WSL"** if it opens: it can cover the window that is
   waiting for you.
4. **Choose a name and a password for Ubuntu.** Nothing appears while you type
   the password; that is normal. The installer asks for it later.
5. **Ubuntu may ask to collect data.** That question is Ubuntu's, not Autonomy's,
   and "yes" is filled in. Answer as you like.
6. **Go to your own folder:** type `cd` and press Enter. Without it the next step
   can end in `curl: (23) client returned ERROR on write`.
7. **Install Autonomy** with the lines in the README, "Install", and add
   `--install-docker` at the end of the second one. It asks before it installs
   Docker, asks for the Ubuntu password, and goes on by itself.
8. **Say yes to the start-up entry** if Autonomy should keep running. Windows
   stops Ubuntu, and Autonomy with it, soon after its last window is closed. The
   entry, named Autonomy, keeps it running without a window, also after a
   restart; then it takes about a minute after you sign in. You can switch it off
   in Windows Settings, Apps, Startup.
9. **Open the address it prints** (`http://localhost`) in your Windows browser.
10. **Passkey:** it uses Windows Hello. If Windows asks for a USB security key
    instead, Hello isn't set up: press Cancel, then "Skip the passkey".

## Good to know

- Use Docker inside Ubuntu, as above, or Docker Desktop, not both. Only Docker
  inside Ubuntu has been tried.
- Only this computer reaches Autonomy at first. `--open-to-network` doesn't change
  that on Windows. For your phone, choose a way in the set-up.
- Restarting Windows ends running sessions.
- Windows gives Linux half of the computer's memory.
- Keep files on the Linux side (`/home/...`), not under `/mnt/c`: it is slow there
  and file permissions misbehave. That holds for `--data-root` too.
- Your assistant's sign-in on Windows isn't found from Ubuntu. Sign in again in
  the set-up.
- Removing Autonomy: README, "Removing it". It takes the start-up entry with it.
