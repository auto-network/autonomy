# Board B: the session-control scenarios per column (G1)

Scenarios S1–S15 of graph://7eb29bc8-31a §4, restated for each column of
milestone 2's parity goal (graph://5fcef92a-617 §7, plan graph://4a7f1a6b-b71
§5 E0 gate G1): a **Home** container, an **SJC-2** container (a fleet
machine's session, launched with `machine`), and a **VM** (a Firecracker
microVM on SJC-3, launched with `backend: microvm`). §4 has no S14; the
numbering below follows it.

Each cell says what that column must do, with the column's own refusal
names, and how it is measured: **A** a Board A row
(`tools/dashboard/tests/test_session_parity.py`), **B** a Board B probe row
(`tools/parity/probe.py`), **T** a named unit test, **L** a live step of the
G1 run (auto-018y1, E0.4). "—" means the scenario does not apply to the
column; its reason is given.

| # | Home container | SJC-2 container | VM (SJC-3) |
|---|---|---|---|
| S1 launch | create → 202 with the tmux name; ACTIVE and listed. **L** (driver step 1) | create with `machine: SJC-2` → 202 with SJC-2's tmux name ≤ 2 s; listed on Home tagged SJC-2 ≤ 60 s. **L** | create with `backend: microvm`, `host`, `size` → 202 with the tmux name; ACTIVE when the guest's harness starts; listed on Home tagged SJC-3. **L**; **T** `test_microvm_launch.py`, `test_microvm_placement.py` |
| S2 live | a transcript entry renders in the viewer. **A** (transcript rows) | renders on Home ≤ 3 s after the JSONL write. **A** | the guest's `transcript.follow` stream renders on Home ≤ 3 s. **A** (microVM column, auto-6r4x0); **T** `test_microvm_transcript.py` |
| S3 history | newest 50 entries, older pages of 200. **A** | the same through the remote tail tier. **A** | the same from Home's copy of the VM's transcript. **A** (auto-6r4x0) |
| S4 send | typed text reaches the session's input. **A** (`input: send`) | ≤ 5 s through the send op; the relay sees ciphertext only. **A** | through the host's send route into the guest (`term.send_text`); refused `guest-unreachable` while the guest misses heartbeats. **A**; **T** `test_runtime_api.py`; SJC-3 check auto-2uxol.7 |
| S5 offline | — (the dashboard itself is the machine) | launch or send with SJC-2 off → `destination-slot-absent` ≤ 10 s, no pending row. **T** `test_session_parity.py`; **L** | launch with the host off → placement refuses `host-unreachable` (each host's refusal on the card); send → the relay's typed refusal. **T** `test_microvm_placement.py`, `test_microvm_relaunch.py` |
| S6 death | — | SJC-2 off mid-session → "SJC-2 unreachable since t", never live, ≤ 60 s. **A** | host's event stream lost → "SJC-3 unreachable since t"; guest silent 15 s → "VM not responding since t"; never live. **T** `test_microvm_lifecycle.py`; SJC-3 check auto-2uxol.7 |
| S7 authz | — (local caller) | a peer outside the roster, a revoked machine, or a delegation without `session:control` → typed refusal, nothing runs. **T** `test_remote_api_authority.py` | every host route checks the grant and its caller (`SessionService.authorize`): another dashboard → 403; a relayed call only from the grant's own host (`relay-wrong-host`, `relay-grant-unknown`, `relay-session-ended`). **T** `test_session_relay.py`, `test_runtime_api.py` |
| S8 work product | commits and `/workspace/output/x` readable through the worktree and output routes. **B** `worktree`, the result file itself (**L**) | the same through SJC-2's own routes ≤ 60 s; outputs ≤ 64 MiB. **B**; **L** | the branch through the host's worktree routes (git.bundle, status, diff), `x` through the host's output route (`files.get`), each ≤ 64 MiB. **B** `worktree` (gap auto-smc8m until E2.3); **T** `test_runtime_api.py`; the result file read back (**L**) |
| S9 awareness | env and primer name machine, home machine and launcher; CrossTalk to a Home session arrives. **B** `primer_facts`, `crosstalk_out`, `crosstalk_in` | the same, naming SJC-2 as its machine and Home as its home. **B** | the same; the machine context is Home's (E1): home machine and launcher as Home's; CrossTalk through the guest's relay with no token. **B** |
| S10 capacity | — | beyond SJC-2's DispatchLimitsV1 → `runner-at-capacity`. **T** | no host with room → `host-at-capacity` (never `runner-at-capacity`); placement tries the next host. **T** `test_microvm_placement.py` |
| S11 own inference (T5) | the member's own credential. **L** | a member's launch on a runner authenticates with the member's credential; the runner's vault releases nothing. **T** `test_org_member_launch.py` | the grant names the member; the sign-ins are opened on the member's dashboard and delivered sealed to the guest; the host's vault releases nothing. **T** `test_microvm_secrets.py`, `test_microvm_launch.py` |
| S12 exposure (T5) | plaintext only in the container's `/run/secrets` ramfs. **L** | carried sealed; plaintext only in that container's ramfs, gone ≤ 10 s after end; logs hold ciphertext. **T** | sealed to the guest's boot key (`guest_pub`); plaintext only in the guest's `/run/secrets` ramfs (`secrets.write`), destroyed with the VM; the host carries ciphertext (`guest-key-changed` reseals once). **T** `test_microvm_secrets.py`, `test_fc_guest_agent.py` |
| S13 control (T5) | — | a co-member sends and tails, stop refused `not-owner`; outside the organization `no-such-session`. **T** | the same rules at the host's routes: send and tail for a member of the organization, kill only by the owner; another organization's caller refused. **T** `test_runtime_api.py`, `test_session_api.py` |
| S15 settings (T5) | the workspace's resolved payload. **B** `primer_facts`; **L** | the member's own workspace payload, not the runner's row of the same name; the primer shows the member's workspace id. **T** | the launch bundle carries the member's resolved workspace (model, harness, primer, commit policy). **T** `test_launch_preparation.py`; `test_commit_policy_vm.py` when auto-5xjcf lands |

Rows marked **L** are measured by the G1 run itself: `board_b.py run` writes
`board-b.md` with the probe rows per column, and the steps it cannot take
(power a machine off, exceed a capacity) are done by hand in that run and
recorded beside it.
