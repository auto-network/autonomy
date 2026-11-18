---
name: workspace-setup
description: Find why an organization's workspaces will not launch on this machine and walk the operator through fixing each item, using one command (graph workspace doctor). Use when a workspace fails to start, when a machine joins an organization, or when asked what a workspace still needs.
---

# Workspace setup

One command reports everything a workspace still needs. Read its report and act
on it with the commands below. Do not investigate and do not read platform
source: the report already says what each item is, where it comes from and how
to get it.

## 1. Run the doctor

```bash
graph workspace doctor                      # every workspace of this session's org
graph workspace doctor --workspace ID       # one workspace
graph workspace doctor --org SLUG           # another org (required outside a session)
```

Exit 0 means every workspace launches; 1 means at least one does not. The report
has up to three sections: **Blocks launch**, **Not answered** and **Advisory**.
Each item prints *What it is*, *Why*, *Needed by*, *Comes from* and *How to get*.
Tell the operator every item, in every section, in those words, then fix it as below.

## 2. What each finding means and what to do

### Not in the vault (`missing_vault_credential`)

A workspace links an audited vault entry that is not sealed. The item's subject
is the entry key: `<org>:<name>` for an organization workspace, a bare `<name>`
for the operator's own. Raise a vault request at the audited tier; the operator
pastes the value into the Central prompt and it never passes through you:

```bash
graph set read autonomy.vault.definition <name>   # does the name have a registry definition?
graph vault request <name> --org --tier audited                  # defined: its description is shown
graph vault request <name> --org --tier audited -m "<What it is>" # not defined: quote the finding
```

Use `--personal` (the default) instead of `--org` for a bare key. Pass `--org SLUG`
when the workspace belongs to an organization other than this session's.

The definition (`graph set read autonomy.vault.definition <name>`) also says
whose secret it is and when it expires: `scope: member` is each member's own and
goes in their personal store (`--personal`), `scope: organization` is one value
for the organization (`--org`). For a member-scope definition, `onboard: true`
means member onboarding already asks every member for it; an organization-scope
value is one organization deposit and onboarding never asks for it. `expiry` says when the issued credential runs out; a
replacement for an expired one is requested with `--replace`.

Workspaces are provisioned only from audited secrets. A secured-tier secret is
never wired into a workspace: when a task needs one, you request it and the
operator approves and releases it.

### Vault could not be read (`unreadable_vault`)

The vault store could not be read, so the entry may already be sealed. Tell the
operator the store is unreadable, quoting *Why*.

### No credential to fetch it (`missing_repository_credential`)

A workspace declares a GitHub repository the launch has no token for, so the
clone fails. *What it is* names the repository; *Why* says which link is
missing. The token is chosen per repository owner: the organization's
`autonomy.github.credential` row keyed by the owner names an audited vault
entry `<org>:<entry>`, and that entry holds the token.

- **No row for the owner** (the subject is the owner): add the mapping, then
  seal the entry if it is not sealed yet (see *Not in the vault* above and
  section 4 for the token's creation link):

  ```bash
  graph set members autonomy.github.credential --org <org>   # what other owners map to
  graph set add autonomy.github.credential#1 --key <owner> --org <org> \
    --inline '{"credential": "<org>:<entry>"}'
  graph vault request <entry> --org <org> --tier audited
  ```

  Reuse an entry another owner already maps to when the same token covers this
  owner's repositories.
- **Row present, entry not sealed** (the subject is `<org>:<entry>`): raise the
  vault request at the audited tier, `graph vault request <entry> --org <org> --tier audited`.

A public repository also reports this; mapping a token for its owner clears it.

### Fetched with this machine's SSH setup (`machine_repository_credential`)

Advisory. A workspace declares a repository on a host other than GitHub. It
clones with this machine's own SSH configuration and keys, which the doctor does
not check, so it fetches only on machines where that setup exists. Tell the
operator the host and repository; if the workspace must launch on machines
without that setup, move the repository to GitHub. No other action.

### Lives on another machine (`machine_mount_elsewhere`)

Advisory. A machine-local mount is pinned to another fleet machine; this machine
launches the workspace without it. No action.

### Capability chain (`missing_capability_install`, `*_contract_version*`, `*_implementation*`, `*_mismatch`, `invalid_capability_implementation_pin`)

A workspace enables a capability whose organization installation is missing or
pins a contract or implementation version that does not resolve or does not
match. *Comes from* names the row. Look up the versions that exist, fix the row
with `graph set`, and recheck:

```bash
graph set members autonomy.capability.contract              # contracts and versions
graph set members autonomy.capability.impl                  # implementations and versions
graph set read autonomy.org.capability.install <contract>   # what the install pins now

# install row exists: change the pins (and "implementation" if it names the wrong one)
graph set override autonomy.org.capability.install <contract> \
  --inline '{"contract_version": N, "implementation": "<impl>", "implementation_version": M}'
# no install row: write it whole
graph set add autonomy.org.capability.install#1 --key <contract> \
  --inline '{"contract": "<contract>", "contract_version": N, "implementation": "<impl>", "implementation_version": M}'

graph workspace doctor
```

A workspace may also pin `contract_version` on its own enable row; fix that with
`graph set override autonomy.workspace.capability.enable <workspace>:<contract> --inline '{"contract_version": N}'`
(check the row's key with `graph set members autonomy.workspace.capability.enable`).
Implementation pins live only on the organization install. Three kinds are not
version pins:

- `capability_contract_key_mismatch`: the enable row's `contract` differs from its key; override `contract` to match the key.
- `capability_install_contract_mismatch`: the install row's `contract` differs from its key; override `contract` to match the key.
- `capability_implementation_contract_mismatch`: the pinned implementation version does not implement the contract version; pin an implementation version that does (`graph set members autonomy.capability.impl`).

### Everything else

- `missing_reference` (Never provisioned here): no Settings row under the named key. Get a stub with `graph set example <set_id>`, fill it, and write it with `graph set add <set_id>#<rev> --key <key> --from payload.json`.
- `unreadable_reference`: a row exists in another org but is not readable here; do what its *Why* line says.
- `unreadable`: the Settings store could not be read. Tell the operator, quoting *Why*; that is the whole action, and the workspace stays not ready.
- `unknown_target`: no schema is registered for the named set. Tell the operator, quoting *Why*; that is the whole action, and the workspace stays not ready.
- `missing_env` (Not set): the named variable is not available to the launcher. Ask the operator to make that exact variable available to the launcher's environment on this machine.
- `missing_path` / `unpopulated_path`: a declared path is absent, or present but empty, on this machine. The path is quoted in *Why*; tell the operator that exact path and the *How to get* line.
- `invalid_mount`: the mount declaration itself is unusable. Tell the operator, quoting *Why*.
- `unanswerable_here`: this process cannot see the host filesystem; run the doctor on the platform host.

## 3. Collecting a value yourself

If you can detect and find a missing value yourself, collect it.

## 4. GitHub tokens

Before requesting a GitHub fine-grained token, read the creation-link method:

```bash
graph read 9451355b-790
```

Put the pre-filled creation link in the request text, so the operator clicks it
and generates exactly the token needed. The link belongs in the secret's registry
definition (`autonomy.vault.definition`, field `description`), which the request
shows when you omit `-m`.

## 5. Confirm recovery

```bash
graph workspace doctor                          # must exit 0, workspace ready
graph session create --project <workspace-id>   # then launch it
```

The workspace is recovered when the doctor reports it ready and the launched
session starts.
