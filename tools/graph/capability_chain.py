"""One capability-chain validation primitive for readiness and launch.

An enabled workspace capability is a four-row chain::

    workspace enable -> capability contract -> org install -> implementation

Two of those edges carry versions in adjacent fields and one (enable ->
install) is expressed by the shared contract key.  A plain ``references=``
walk cannot validate either shape.  This module keeps the cross-row rules
pure so the Settings readiness walker and workspace launcher consume the
same facts: readiness reports the broken chain, while launch omits only that
capability and proceeds.
"""

from __future__ import annotations

import json
import logging
import shlex
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger(__name__)

#: The checked-in capability packages. A missing contract or implementation
#: row is almost always a package whose declaration was never written to
#: Settings; the package file IS that row's payload, so the repair is one
#: command naming it -- and a reader handed the command has nothing left to
#: work out.
_REPO = Path(__file__).resolve().parents[2]
_PACKAGES = _REPO / "agents" / "capabilities"


@dataclass(frozen=True)
class CapabilityChainIssue:
    """A broken edge in an enabled workspace capability chain."""

    kind: str
    detail: str
    field: str
    subject: str
    looked_in: str
    set_id: str = ""
    key: str = ""
    remediation_id: str = "capability.install-chain.v1"
    remediation_params: dict[str, Any] = field(default_factory=dict)
    #: Every issue of one chain is one thing to repair -- the capability --
    #: however many edges are broken and whatever versioned subject each
    #: names. Readiness groups on this; ``subject`` stays exact.
    thing: str = ""
    #: What the capability is, from its contract row when one resolves.
    name: str = ""
    description: str = ""
    help: str = ""
    #: Exact commands that repair the whole chain, when the missing rows can
    #: be written from checked-in package files. Every issue of one chain
    #: carries the same list: they are one thing to fix. Empty means no
    #: package declares what is missing, and the reader has to choose.
    fix: tuple[str, ...] = ()


def _describe(
    issues: list[CapabilityChainIssue],
    contract_key: str,
    contract: Mapping[str, Any] | None,
    fix: tuple[str, ...] = (),
) -> tuple[CapabilityChainIssue, ...]:
    """Stamp each issue with the capability it belongs to and what it is."""
    summary = (contract or {}).get("summary")
    return tuple(
        replace(
            issue,
            thing=f"capability:{contract_key}",
            name=issue.name or contract_key,
            description=issue.description or (
                summary if isinstance(summary, str) else ""
            ),
            fix=fix,
        )
        for issue in issues
    )


def _package_files(filename: str) -> list[tuple[str, dict]]:
    """Every checked-in ``<package>/<filename>``, repo-relative, parsed."""
    out: list[tuple[str, dict]] = []
    for path in sorted(_PACKAGES.glob(f"*/{filename}")):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out.append((str(path.relative_to(_REPO)), data))
    return out


def _shipped(filename: str, set_id: str) -> dict[str, dict]:
    """What the packages of this checkout declare in *filename*, by name, as
    rows of *set_id* would. Only what lies here counts, never a path or name
    out of a row."""
    from tools.graph.schemas import get_schema, validate_payload

    revision = _latest_revision(set_id)
    schema = get_schema(set_id, revision)
    out: dict[str, dict] = {}
    for path, declared in _package_files(filename):
        payload = {k: v for k, v in declared.items() if k in schema._field_metadata}
        try:
            validate_payload(set_id, revision, payload)
        except ValueError as exc:
            logger.warning("capability package %s is left out: %s", path, exc)
            continue
        out[payload["name"]] = payload
    return out


def shipped_contracts() -> dict[str, dict]:
    """The contracts that come with this software. They count where an
    organization has no row of its own, and before a row that another one
    published: nobody else says what one of our names means. They turn nothing
    on; that takes the installation and the workspace's grant."""
    return _shipped("contract.json", "autonomy.capability.contract")


def shipped_implementations() -> dict[str, dict]:
    """The implementations that come with this software, as
    :func:`shipped_contracts`."""
    return _shipped("manifest.json", "autonomy.capability.impl")


def ships(set_id: str, key: str) -> bool:
    """Whether *key* of *set_id* comes with this software and needs no row."""
    shipped = {"autonomy.capability.contract": shipped_contracts,
               "autonomy.capability.impl": shipped_implementations}.get(set_id)
    return shipped is not None and key in shipped()


def _package_file(filename: str, name: Any, version: Any) -> str | None:
    for path, data in _package_files(filename):
        if (data.get("name"), data.get("version")) == (name, version):
            return path
    return None


def _latest_revision(set_id: str) -> int:
    try:
        from tools.graph.schemas import get_schema
    except Exception:
        return 1
    found = [r for r in range(1, 12) if get_schema(set_id, r) is not None]
    return max(found) if found else 1


def _set_add(set_id: str, key: str, source: str) -> str:
    return f"graph set add {set_id}#{_latest_revision(set_id)} --key {key} {source}"


def _repair_commands(
    contract_key: str,
    resolved_version: Any,
    contract: Mapping[str, Any] | None,
    install: Mapping[str, Any] | None,
    implementation: Mapping[str, Any] | None,
) -> tuple[str, ...]:
    """The ``graph set add`` commands that write every missing row.

    Only rows that are absent are repaired here: a row that exists but
    disagrees is a choice between two declarations, not a missing one. All
    or nothing -- half a repair printed as if it were the repair sends the
    reader back to investigate after running it.
    """
    commands: list[str] = []
    impl_name = install.get("implementation") if install else None
    impl_version = install.get("implementation_version") if install else None
    version = resolved_version if isinstance(resolved_version, int) else None

    if install is None:
        offers = [
            (data, ref)
            for _path, data in _package_files("manifest.json")
            for ref in data.get("implements") or ()
            if isinstance(ref, Mapping)
            and ref.get("contract") == contract_key
            and (version is None or ref.get("version") == version)
        ]
        if len(offers) != 1:
            return ()
        data, ref = offers[0]
        impl_name, impl_version = data.get("name"), data.get("version")
        version = ref.get("version")
        payload = {
            "contract": contract_key, "contract_version": version,
            "implementation": impl_name, "implementation_version": impl_version,
        }
        commands.append(_set_add(
            "autonomy.org.capability.install", contract_key,
            f"--inline {shlex.quote(json.dumps(payload))}",
        ))

    if contract is None:
        path = _package_file("contract.json", contract_key, version)
        if path is None:
            return ()
        commands.append(_set_add(
            "autonomy.capability.contract", contract_key, f"--from {path}"))

    # A missing installation names a package of ours: that needs no row.
    if implementation is None and install is not None:
        path = _package_file("manifest.json", impl_name, impl_version)
        if path is None:
            return ()
        commands.append(_set_add(
            "autonomy.capability.impl", str(impl_name), f"--from {path}"))

    return tuple(commands)


@dataclass(frozen=True)
class CapabilityChain:
    """The validated rows and resolved versions needed by materialization."""

    contract: str
    contract_version: int
    install: Mapping[str, Any]
    implementation: Mapping[str, Any]


def validate_capability_chain(
    *,
    contract_key: str,
    enable: Mapping[str, Any],
    contract: Mapping[str, Any] | None,
    install: Mapping[str, Any] | None,
    implementation: Mapping[str, Any] | None,
) -> tuple[CapabilityChain | None, tuple[CapabilityChainIssue, ...]]:
    """Validate one enabled chain without reading Settings.

    Callers provide the rows they resolved under their own visibility rules.
    Disabled enable rows deliberately have neither a chain nor findings.
    """
    if enable.get("enabled", True) is False:
        return None, ()

    issues: list[CapabilityChainIssue] = []
    declared_contract = enable.get("contract")
    if declared_contract != contract_key:
        issues.append(CapabilityChainIssue(
            "capability_contract_key_mismatch",
            f"enable key names contract {contract_key!r}, but its payload names "
            f"{declared_contract!r}",
            "contract",
            str(declared_contract or contract_key),
            "the workspace capability enable row",
            set_id="autonomy.workspace.capability.enable",
        ))

    if install is None:
        issues.append(CapabilityChainIssue(
            "missing_capability_install",
            f"enabled contract {contract_key!r} has no organization installation",
            "contract",
            contract_key,
            "the workspace organization's capability installations",
            set_id="autonomy.org.capability.install",
            key=contract_key,
        ))

    install_version = install.get("contract_version") if install else None
    enable_version = enable.get("contract_version")
    resolved_version = enable_version if enable_version is not None else install_version
    if not isinstance(resolved_version, int) or isinstance(resolved_version, bool):
        issues.append(CapabilityChainIssue(
            "missing_capability_contract_version",
            f"enabled contract {contract_key!r} resolves no integer contract version",
            "contract_version",
            f"{contract_key}@?",
            "the enable row and organization installation",
            set_id="autonomy.org.capability.install",
            key=contract_key,
        ))
    else:
        subject = f"{contract_key}@{resolved_version}"
        if contract is None:
            issues.append(CapabilityChainIssue(
                "missing_capability_contract",
                f"no {subject} row in autonomy.capability.contract",
                "version",
                subject,
                "the organization's visible capability contracts",
                set_id="autonomy.capability.contract",
                key=contract_key,
            ))
        elif (contract.get("name"), contract.get("version")) != (
            contract_key, resolved_version
        ):
            issues.append(CapabilityChainIssue(
                "capability_contract_version_mismatch",
                f"enabled contract requires {subject}, but the resolved contract row "
                f"declares {contract.get('name')!r}@{contract.get('version')!r}",
                "contract_version",
                subject,
                "the resolved capability contract row",
                set_id="autonomy.capability.contract",
                key=contract_key,
            ))
        if install is not None and install_version != resolved_version:
            issues.append(CapabilityChainIssue(
                "capability_install_contract_version_mismatch",
                f"workspace resolves {subject}, but the organization installation "
                f"pins {contract_key}@{install_version!r}",
                "contract_version",
                subject,
                "the workspace enable and organization installation rows",
                set_id="autonomy.org.capability.install",
                key=contract_key,
            ))

    if install is not None and install.get("contract") != contract_key:
        issues.append(CapabilityChainIssue(
            "capability_install_contract_mismatch",
            f"installation key names {contract_key!r}, but its payload names "
            f"{install.get('contract')!r}",
            "contract",
            contract_key,
            "the organization capability installation row",
            set_id="autonomy.org.capability.install",
            key=contract_key,
        ))

    impl_name = install.get("implementation") if install else None
    impl_version = install.get("implementation_version") if install else None
    impl_subject = f"{impl_name}@{impl_version}" if impl_name else "implementation@?"
    if install is not None and (
        not isinstance(impl_name, str)
        or not isinstance(impl_version, int)
        or isinstance(impl_version, bool)
    ):
        issues.append(CapabilityChainIssue(
            "invalid_capability_implementation_pin",
            "organization installation does not name an implementation and integer version",
            "implementation_version",
            impl_subject,
            "the organization capability installation row",
            set_id="autonomy.org.capability.install",
            key=contract_key,
        ))
    elif install is not None:
        if implementation is None:
            issues.append(CapabilityChainIssue(
                "missing_capability_implementation",
                f"no {impl_subject} row in autonomy.capability.impl",
                "version",
                impl_subject,
                "the organization's visible capability implementations",
                set_id="autonomy.capability.impl",
                key=impl_name,
            ))
        elif (implementation.get("name"), implementation.get("version")) != (
            impl_name, impl_version
        ):
            issues.append(CapabilityChainIssue(
                "missing_capability_implementation_version",
                f"organization installation pins {impl_subject}, but the resolved "
                f"implementation row declares {implementation.get('name')!r}@"
                f"{implementation.get('version')!r}",
                "implementation_version",
                impl_subject,
                "the resolved capability implementation row",
                set_id="autonomy.org.capability.install",
                key=contract_key,
            ))

    if (
        implementation is not None
        and isinstance(resolved_version, int)
        and not isinstance(resolved_version, bool)
    ):
        declared = {
            (ref.get("contract"), ref.get("version"))
            for ref in implementation.get("implements", ())
            if isinstance(ref, Mapping)
        }
        if (contract_key, resolved_version) not in declared:
            issues.append(CapabilityChainIssue(
                "capability_implementation_contract_mismatch",
                f"implementation {impl_subject} does not declare that it implements "
                f"{contract_key}@{resolved_version}",
                "implements",
                f"{contract_key}@{resolved_version}",
                "the resolved capability implementation row",
                set_id="autonomy.capability.impl",
                key=str(impl_name or ""),
            ))

    if issues or install is None or implementation is None or not isinstance(
        resolved_version, int
    ):
        fix = _repair_commands(
            contract_key, resolved_version, contract, install, implementation,
        ) if issues else ()
        return None, _describe(issues, contract_key, contract, fix)
    return CapabilityChain(
        contract=contract_key,
        contract_version=resolved_version,
        install=install,
        implementation=implementation,
    ), ()
