"""Bulk import and export of customers, folders, sources and rules, and of
notification channels without their URLs or recipients, as one YAML file.
See docs/bulk-import.md for the format.

Import is declarative and idempotent: running the same file twice changes
nothing the second time. Things are matched by name -- a customer by its
name, a folder by its name under the same parent, a source by its name
under the same customer -- and anything in the database that the file
doesn't mention is left alone (nothing is ever deleted by an import).

A source's `rules`, when given, replace its rule list; leave the key out to
keep the rules it has; the same goes for its `redaction_rules` (its own
redaction rules) and `redaction_disable` (the system redaction rules it
turns off, by name). Credentials are never exported. On import a source
gets a credential from the file (inline, or `${env:PERCHTAIL_IMPORT_...}`
read from the server's environment), from the values typed in the import
screen, or keeps the one it already has. A credential given for an
existing source always replaces the saved one: it is never compared with
it, so the plan can't tell whether a credential is the one saved (and the
second run of a file with credentials replaces them again).

The whole file is checked before anything is written, and applying it is
one transaction: either every change lands or none does."""

import os
import re
from dataclasses import dataclass, field
from typing import Any

import yaml
from fastapi import HTTPException
from pydantic import ValidationError
from sqlmodel import Session, select

from app import source_roots
from app.agent_registry import disconnect_after_commit
from app.alerts import forget_source
from app.api.text_fields import has_line_break_or_control
from app.audit import record_audit_event
from app.auth.models import User
from app.collectors import ssh
from app.crypto import encrypt_credential
from app.logging_config import get_logger
from app.models import (
    Customer,
    Folder,
    NotificationChannel,
    PatternKind,
    Protocol,
    RedactionRule,
    Rule,
    RuleType,
    Source,
    SourceRedactionOverride,
)
from app.name_index import drop_source_names, prune_hidden_names
from app.notifications.channels import KINDS as CHANNEL_KINDS
from app.notifications.channels import MAX_NAME_CHARS as MAX_CHANNEL_NAME_CHARS
from app.notifications.channels import (
    has_room_for_another_channel,
    new_channel,
)
from app.redaction_rules import (
    MAX_RULES_PER_SCOPE,
    RedactionRuleInvalid,
    check_custom_rule,
    check_name,
    disabled_rule_ids,
    source_rules,
    system_rules,
)
from app.rules import (
    MAX_PATTERN_CHARS,
    MAX_RULES_PER_SOURCE,
    InvalidPatternError,
    parse_pattern,
)
from app.timeutils import utcnow

logger = get_logger(__name__)

SCHEMA_VERSION = 1
MAX_BYTES = 1_000_000
MAX_SOURCES = 5000
MAX_FOLDERS = 5000
MAX_FOLDER_DEPTH = 32


class _AliasRefused(yaml.MarkedYAMLError):
    pass


class _NoAliasLoader(yaml.SafeLoader):
    """A SafeLoader that refuses every alias, so a small file can't expand into a large one."""

    def compose_node(self, parent, index):  # type: ignore[no-untyped-def]
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise _AliasRefused(problem="alias", problem_mark=event.start_mark)
        return super().compose_node(parent, index)


class _NoAnchorDumper(yaml.SafeDumper):
    """A SafeDumper that never writes anchors or aliases, so an export always imports again."""

    def ignore_aliases(self, data):  # type: ignore[no-untyped-def]
        return True


_ENV_REF = re.compile(r"^\$\{env:(PERCHTAIL_IMPORT_[A-Za-z0-9_]+)\}$")
_CREDENTIAL_PROTOCOLS = (Protocol.ssh, Protocol.smb, Protocol.winrm)
_SOURCE_KEYS = {
    "name",
    "protocol",
    "host",
    "port",
    "base_path",
    "roots",
    "enabled",
    "name_index_enabled",
    "credential",
    "rules",
    "winrm_scheme",
    "tls_ca_pem",
    "smb_require_signing",
    "smb_encrypt",
    "agent_upgrade_policy",
    "redaction_rules",
    "redaction_disable",
}
_REDACTION_RULE_KEYS = {"name", "pattern", "max_length", "secret_group", "enabled", "notes"}
# Push-agent sources only: follow Settings -> Agents, or their own.
_AGENT_UPGRADE_POLICIES = ("inherit", "off", "manual", "automatic")
_CONTAINER_KEYS = {"name", "folders", "sources"}
# Notification channels travel without what makes them send: never a URL or
# a recipient. An imported channel arrives turned off, and its owner gives
# it a URL or recipients before turning it on. Channels the file doesn't
# name, and those already there, are left as they are.
_CHANNEL_KEYS = {"name", "owner", "kind", "include_names", "include_lines"}


@dataclass
class Problem:
    where: str
    message: str


@dataclass
class PlanItem:
    action: str  # create | update | unchanged
    kind: str  # customer | folder | source
    key: str
    changes: list[str] = field(default_factory=list)
    # A source with no credential, in the file or saved: the import page
    # asks for one. True for existing sources too, so a second
    # preview after applying still offers it.
    needs_credential: bool = False
    protocol: str | None = None  # sources only, so the page can offer an SSH key


@dataclass
class _RuleSpec:
    type: RuleType
    pattern: str
    pattern_kind: PatternKind
    notes: str | None


@dataclass
class _RedactionRuleSpec:
    name: str
    pattern: str
    max_length: int
    secret_group: int | None
    enabled: bool
    notes: str | None


@dataclass
class _SourceSpec:
    where: str
    key: str
    customer: str | None
    folders: tuple[str, ...]
    name: str
    protocol: Protocol
    host: str
    port: int | None
    base_path: str
    roots: list[dict] | None
    enabled: bool
    name_index_enabled: bool
    credential: dict | None
    rules: list[_RuleSpec] | None
    winrm_scheme: str | None = None
    tls_ca_pem: str | None = None
    # SMB only. None (key left out) keeps what the source has; a new source
    # then gets signing required and no encryption.
    smb_require_signing: bool | None = None
    smb_encrypt: bool | None = None
    agent_upgrade_policy: str = "inherit"
    # Redaction: the source's own rules, and the names of the system
    # rules it turns off. None (key left out) keeps what the source has.
    redaction_rules: list[_RedactionRuleSpec] | None = None
    redaction_disable: list[str] | None = None


@dataclass
class _ChannelSpec:
    where: str
    name: str
    owner: str
    kind: str
    include_names: bool
    include_lines: bool

    @property
    def key(self) -> str:
        return f"{self.owner} / {self.name}"


@dataclass
class Parsed:
    customers: list[str] = field(default_factory=list)
    folders: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    sources: list[_SourceSpec] = field(default_factory=list)
    channels: list[_ChannelSpec] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)
    # Things the import goes ahead with but the file should change: they
    # don't stop it.
    warnings: list[Problem] = field(default_factory=list)


def source_key(customer: str | None, folders: tuple[str, ...], name: str) -> str:
    return " / ".join([customer or "(no customer)", *folders, name])


# --- parsing ---------------------------------------------------------------


def parse(text: str) -> Parsed:
    parsed = Parsed()
    if len(text.encode("utf-8")) > MAX_BYTES:
        parsed.problems.append(Problem("file", f"The file is larger than {MAX_BYTES} bytes"))
        return parsed
    try:
        # _NoAliasLoader subclasses SafeLoader, so it builds only plain data.
        doc = yaml.load(text, Loader=_NoAliasLoader)  # noqa: S506  # nosec B506
    except _AliasRefused as exc:
        where = f"line {exc.problem_mark.line + 1}"
        parsed.problems.append(Problem(where, "YAML anchors and aliases aren't supported"))
        return parsed
    except RecursionError:
        parsed.problems.append(Problem("file", "The file is nested too deeply"))
        return parsed
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}" if mark is not None else "file"
        parsed.problems.append(Problem(where, f"Not valid YAML: {getattr(exc, 'problem', exc)}"))
        return parsed
    if not isinstance(doc, dict):
        parsed.problems.append(Problem("file", "Expected a mapping with version and customers"))
        return parsed
    unknown = set(doc) - {"version", "customers", "sources", "notification_channels"}
    if unknown:
        parsed.problems.append(
            Problem("file", f"Unknown keys: {', '.join(sorted(map(str, unknown)))}")
        )
    if doc.get("version") != SCHEMA_VERSION:
        parsed.problems.append(Problem("version", f"version must be {SCHEMA_VERSION}"))

    seen_customers: set[str] = set()
    for i, node in enumerate(_list(doc.get("customers"), "customers", parsed)):
        where = f"customers[{i}]"
        name = _container_name(node, where, parsed)
        if name is None:
            continue
        if name in seen_customers:
            parsed.problems.append(Problem(where, f"Customer {name!r} is listed twice"))
            continue
        seen_customers.add(name)
        parsed.customers.append(name)
        _walk(node, name, (), where, parsed)

    for j, node in enumerate(_list(doc.get("sources"), "sources", parsed)):
        _parse_source(node, None, (), f"sources[{j}]", parsed)

    keys: dict[str, str] = {}
    for spec in parsed.sources:
        if spec.key in keys:
            parsed.problems.append(
                Problem(spec.where, f"Same source as {keys[spec.key]} ({spec.key})")
            )
        keys.setdefault(spec.key, spec.where)
    if len(parsed.sources) > MAX_SOURCES:
        parsed.problems.append(Problem("file", f"At most {MAX_SOURCES} sources per import"))
    if len(parsed.folders) > MAX_FOLDERS:
        parsed.problems.append(Problem("file", f"At most {MAX_FOLDERS} folders per import"))

    channel_keys: dict[str, str] = {}
    channel_nodes = _list(doc.get("notification_channels"), "notification_channels", parsed)
    for k, node in enumerate(channel_nodes):
        spec = _parse_channel(node, f"notification_channels[{k}]", parsed)
        if spec is None:
            continue
        if spec.key in channel_keys:
            parsed.problems.append(
                Problem(spec.where, f"Same channel as {channel_keys[spec.key]} ({spec.key})")
            )
            continue
        channel_keys[spec.key] = spec.where
        parsed.channels.append(spec)
    return parsed


def _parse_channel(node: Any, where: str, parsed: Parsed) -> _ChannelSpec | None:
    if not isinstance(node, dict):
        parsed.problems.append(Problem(where, "Expected a mapping"))
        return None
    unknown = set(node) - _CHANNEL_KEYS
    if unknown:
        parsed.problems.append(
            Problem(
                where,
                f"Unknown keys: {', '.join(sorted(map(str, unknown)))} "
                "(a channel's URL and recipients are never in the file)",
            )
        )
        return None
    texts = {}
    for key in ("name", "owner", "kind"):
        value = node.get(key)
        if not isinstance(value, str) or not value.strip():
            parsed.problems.append(Problem(f"{where}.{key}", f"{key} is required"))
            return None
        texts[key] = value.strip()
    if has_line_break_or_control(texts["name"]):
        parsed.problems.append(Problem(f"{where}.name", "name must not contain control characters"))
        return None
    if len(texts["name"]) > MAX_CHANNEL_NAME_CHARS:
        parsed.problems.append(
            Problem(f"{where}.name", f"At most {MAX_CHANNEL_NAME_CHARS} characters")
        )
        return None
    if texts["kind"] not in CHANNEL_KINDS:
        parsed.problems.append(
            Problem(f"{where}.kind", f"kind must be one of {', '.join(CHANNEL_KINDS)}")
        )
        return None
    flags = {}
    for key in ("include_names", "include_lines"):
        value = node.get(key, False)
        if not isinstance(value, bool):
            parsed.problems.append(Problem(f"{where}.{key}", "Expected true or false"))
            return None
        flags[key] = value
    return _ChannelSpec(where=where, **texts, **flags)


def _list(value: Any, where: str, parsed: Parsed) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        parsed.problems.append(Problem(where, "Expected a list"))
        return []
    return value


def _container_name(node: Any, where: str, parsed: Parsed) -> str | None:
    if not isinstance(node, dict):
        parsed.problems.append(Problem(where, "Expected a mapping with a name"))
        return None
    unknown = set(node) - _CONTAINER_KEYS
    if unknown:
        parsed.problems.append(
            Problem(where, f"Unknown keys: {', '.join(sorted(map(str, unknown)))}")
        )
    name = node.get("name")
    if not isinstance(name, str) or not name.strip():
        parsed.problems.append(Problem(where, "name is required"))
        return None
    return name.strip()


def _walk(node: dict, customer: str, path: tuple[str, ...], where: str, parsed: Parsed) -> None:
    if len(path) >= MAX_FOLDER_DEPTH and node.get("folders"):
        parsed.problems.append(
            Problem(where, f"Folders are nested at most {MAX_FOLDER_DEPTH} levels deep")
        )
        return
    if len(parsed.folders) > MAX_FOLDERS:
        return
    for j, source in enumerate(_list(node.get("sources"), f"{where}.sources", parsed)):
        _parse_source(source, customer, path, f"{where}.sources[{j}]", parsed)
    seen: set[str] = set()
    for k, folder in enumerate(_list(node.get("folders"), f"{where}.folders", parsed)):
        folder_where = f"{where}.folders[{k}]"
        name = _container_name(folder, folder_where, parsed)
        if name is None:
            continue
        if name in seen:
            parsed.problems.append(Problem(folder_where, f"Folder {name!r} is listed twice here"))
            continue
        seen.add(name)
        parsed.folders.append((customer, path + (name,)))
        _walk(folder, customer, path + (name,), folder_where, parsed)


def _parse_source(
    node: Any, customer: str | None, folders: tuple[str, ...], where: str, parsed: Parsed
) -> None:
    from app.api.sources import (
        SourceRootModel,
        _validate_base_path,
        _validate_ca_pem,
        _validate_roots,
        _validate_winrm_scheme,
    )

    problems = parsed.problems
    if not isinstance(node, dict):
        problems.append(Problem(where, "Expected a mapping"))
        return
    if "search_indexing_enabled" in node:
        problems.append(
            Problem(
                f"{where}.search_indexing_enabled",
                "search_indexing_enabled no longer exists: the full-text search index was "
                "removed in 0.7. Remove this key.",
            )
        )
    unknown = set(node) - _SOURCE_KEYS - {"search_indexing_enabled"}
    if unknown:
        problems.append(Problem(where, f"Unknown keys: {', '.join(sorted(map(str, unknown)))}"))
    name = node.get("name")
    if not isinstance(name, str) or not name.strip():
        problems.append(Problem(where, "name is required"))
        return
    name = name.strip()
    try:
        protocol = Protocol(node.get("protocol"))
    except ValueError:
        problems.append(
            Problem(
                f"{where}.protocol",
                f"protocol must be one of {', '.join(p.value for p in Protocol)}",
            )
        )
        return
    host = node.get("host")
    if not isinstance(host, str) or not host.strip():
        problems.append(Problem(f"{where}.host", "host is required"))
        return
    port = node.get("port")
    if port is not None and (
        not isinstance(port, int) or isinstance(port, bool) or not 0 < port < 65536
    ):
        problems.append(Problem(f"{where}.port", "port must be a number from 1 to 65535"))
        return
    flags = {}
    for flag, default in (
        ("enabled", True),
        ("name_index_enabled", True),
    ):
        value = node.get(flag, default)
        if not isinstance(value, bool):
            problems.append(Problem(f"{where}.{flag}", f"{flag} must be true or false"))
            return
        flags[flag] = value

    roots = None
    try:
        if node.get("roots") is not None:
            raw_roots = node["roots"]
            if not isinstance(raw_roots, list) or not all(isinstance(r, dict) for r in raw_roots):
                problems.append(Problem(f"{where}.roots", "roots must be a list of label/path"))
                return
            models = []
            for index, r in enumerate(raw_roots):
                try:
                    models.append(
                        SourceRootModel(label=str(r.get("label", "")), path=str(r.get("path", "")))
                    )
                except ValidationError as exc:
                    # A control character in a label or path, say: listed
                    # with the other problems rather than raised.
                    for error in exc.errors():
                        field_name = ".".join(str(part) for part in error["loc"])
                        problems.append(
                            Problem(f"{where}.roots[{index}].{field_name}", error["msg"])
                        )
            if len(models) != len(raw_roots):
                return
            roots = _validate_roots(protocol, models)
            if roots:
                base_path = roots[0]["path"]
            elif models:
                base_path = _validate_base_path(protocol, models[0].path)
            else:
                problems.append(Problem(f"{where}.roots", "roots is empty"))
                return
        else:
            raw_path = node.get("base_path")
            if not isinstance(raw_path, str):
                problems.append(Problem(f"{where}.base_path", "base_path (or roots) is required"))
                return
            base_path = _validate_base_path(protocol, raw_path)
    except HTTPException as exc:
        problems.append(Problem(f"{where}.base_path", str(exc.detail)))
        return

    scheme = node.get("winrm_scheme")
    if scheme is not None and scheme not in ("https", "http"):
        problems.append(Problem(f"{where}.winrm_scheme", "winrm_scheme must be https or http"))
        return
    raw_ca = node.get("tls_ca_pem")
    if raw_ca is not None and not isinstance(raw_ca, str):
        problems.append(Problem(f"{where}.tls_ca_pem", "tls_ca_pem must be PEM text"))
        return
    try:
        scheme = _validate_winrm_scheme(protocol, scheme)
        ca_pem = _validate_ca_pem(protocol, raw_ca)
    except HTTPException as exc:
        problems.append(Problem(f"{where}.winrm_scheme", str(exc.detail)))
        return
    if protocol == Protocol.winrm and scheme is None:
        # As in the editor: a WinRM source always stores its scheme.
        scheme = "https" if not port or port == 5986 else "http"

    smb_options: dict[str, bool] = {}
    for key in ("smb_require_signing", "smb_encrypt"):
        if key not in node:
            continue
        if not isinstance(node[key], bool):
            problems.append(Problem(f"{where}.{key}", f"{key} must be true or false"))
            return
        if protocol != Protocol.smb:
            problems.append(Problem(f"{where}.{key}", f"{key} is for SMB sources only"))
            return
        smb_options[key] = node[key]

    upgrade_policy = node.get("agent_upgrade_policy", "inherit")
    if upgrade_policy is False:
        upgrade_policy = "off"  # YAML reads an unquoted off as false
    if upgrade_policy not in _AGENT_UPGRADE_POLICIES:
        problems.append(
            Problem(
                f"{where}.agent_upgrade_policy",
                f"agent_upgrade_policy must be one of {', '.join(_AGENT_UPGRADE_POLICIES)}",
            )
        )
        return
    if protocol != Protocol.agent and upgrade_policy != "inherit":
        problems.append(
            Problem(
                f"{where}.agent_upgrade_policy",
                "agent_upgrade_policy is for push-agent sources only",
            )
        )
        return

    credential = _parse_credential(
        node.get("credential"), protocol, f"{where}.credential", problems
    )
    rules = _parse_rules(node.get("rules"), f"{where}.rules", problems)
    redaction_rules = _parse_redaction_rules(
        node.get("redaction_rules"), f"{where}.redaction_rules", problems
    )
    redaction_disable = _parse_redaction_disable(
        node.get("redaction_disable"), f"{where}.redaction_disable", problems
    )

    parsed.sources.append(
        _SourceSpec(
            where=where,
            key=source_key(customer, folders, name),
            customer=customer,
            folders=folders,
            name=name,
            protocol=protocol,
            host=host.strip(),
            port=port,
            base_path=base_path,
            roots=roots,
            credential=credential,
            rules=rules,
            winrm_scheme=scheme,
            tls_ca_pem=ca_pem,
            **smb_options,
            agent_upgrade_policy=upgrade_policy,
            redaction_rules=redaction_rules,
            redaction_disable=redaction_disable,
            **flags,
        )
    )


def _parse_credential(
    value: Any, protocol: Protocol, where: str, problems: list[Problem]
) -> dict | None:
    if value is None:
        return None
    if protocol not in _CREDENTIAL_PROTOCOLS:
        problems.append(Problem(where, f"{protocol.value} sources take no credential"))
        return None
    if not isinstance(value, dict) or set(value) - {"username", "password", "private_key"}:
        problems.append(Problem(where, "credential takes username plus password or private_key"))
        return None
    resolved = {}
    for key, raw in value.items():
        if not isinstance(raw, str):
            problems.append(Problem(f"{where}.{key}", "must be a string"))
            return None
        match = _ENV_REF.match(raw.strip())
        if match:
            env_value = os.environ.get(match.group(1))
            if env_value is None:
                problems.append(
                    Problem(f"{where}.{key}", f"{match.group(1)} is not set on the server")
                )
                return None
            raw = env_value
        elif raw.strip().startswith("${"):
            problems.append(
                Problem(
                    f"{where}.{key}",
                    "Only ${env:PERCHTAIL_IMPORT_...} references are read from the environment",
                )
            )
            return None
        resolved[key] = raw
    if not resolved.get("username") or not (
        resolved.get("password") or resolved.get("private_key")
    ):
        problems.append(Problem(where, "credential needs a username and a password or private_key"))
        return None
    if resolved.get("private_key") and ssh.is_encrypted_private_key(resolved["private_key"]):
        problems.append(Problem(f"{where}.private_key", ssh.ENCRYPTED_PRIVATE_KEY_DETAIL))
        return None
    return resolved


def _quoted(raw: str) -> bool:
    return len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'"


def _parse_rules(value: Any, where: str, problems: list[Problem]) -> list[_RuleSpec] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        problems.append(Problem(where, "rules must be a list"))
        return None
    if len(value) > MAX_RULES_PER_SOURCE:
        # The same limits as the rule editor, so an import can't leave a
        # source with rules the editor would refuse.
        problems.append(Problem(where, f"A source can have at most {MAX_RULES_PER_SOURCE} rules"))
        return None
    out = []
    for i, item in enumerate(value):
        rule_where = f"{where}[{i}]"
        notes = None
        if isinstance(item, str):
            type_word, _, raw = item.strip().partition(" ")
        elif isinstance(item, dict) and not set(item) - {"type", "pattern", "notes"}:
            type_word, raw, notes = (
                str(item.get("type", "")),
                str(item.get("pattern", "")),
                item.get("notes"),
            )
            if notes is not None and not isinstance(notes, str):
                problems.append(Problem(rule_where, "notes must be text"))
                continue
        else:
            problems.append(
                Problem(rule_where, 'Expected "include <pattern>" or "exclude <pattern>"')
            )
            continue
        try:
            rule_type = RuleType(type_word)
        except ValueError:
            problems.append(Problem(rule_where, 'A rule starts with "include" or "exclude"'))
            continue
        raw = raw.strip()
        if not raw:
            problems.append(Problem(rule_where, "The rule has no pattern"))
            continue
        if len(raw) > MAX_PATTERN_CHARS:
            problems.append(
                Problem(rule_where, f"The pattern is longer than {MAX_PATTERN_CHARS} characters")
            )
            continue
        if isinstance(item, str) and _quoted(raw):
            # `[include **/*, exclude "*/secret/**"]` is valid YAML, but each
            # item is one plain string, so the quotes would be part of the
            # pattern and the rule would never match.
            problems.append(
                Problem(
                    rule_where,
                    f"The pattern is in quotes, which would become part of it: write "
                    f"{rule_type.value} {raw[1:-1]} without them, or quote the whole rule",
                )
            )
            continue
        try:
            pattern, kind = parse_pattern(raw)
        except InvalidPatternError as exc:
            problems.append(Problem(rule_where, str(exc)))
            continue
        out.append(_RuleSpec(rule_type, pattern, kind, notes))
    return out


def _parse_redaction_rules(
    value: Any, where: str, problems: list[Problem]
) -> list[_RedactionRuleSpec] | None:
    """A source's own redaction rules, checked like the API checks them
    (app.redaction_rules.check_custom_rule)."""
    if value is None:
        return None
    if not isinstance(value, list):
        problems.append(Problem(where, "redaction_rules must be a list"))
        return None
    if len(value) > MAX_RULES_PER_SCOPE:
        problems.append(Problem(where, f"At most {MAX_RULES_PER_SCOPE} redaction rules"))
        return None
    out: list[_RedactionRuleSpec] = []
    names: set[str] = set()
    for i, item in enumerate(value):
        rule_where = f"{where}[{i}]"
        if not isinstance(item, dict):
            problems.append(Problem(rule_where, "Expected name, pattern and max_length"))
            continue
        unknown = set(item) - _REDACTION_RULE_KEYS
        if unknown:
            problems.append(
                Problem(rule_where, f"Unknown keys: {', '.join(sorted(map(str, unknown)))}")
            )
            continue
        name, pattern = item.get("name"), item.get("pattern")
        max_length, group = item.get("max_length"), item.get("secret_group")
        enabled, notes = item.get("enabled", True), item.get("notes")
        if not isinstance(name, str) or not isinstance(pattern, str):
            problems.append(Problem(rule_where, "name and pattern are required text"))
            continue
        if isinstance(max_length, bool) or not isinstance(max_length, int):
            problems.append(Problem(rule_where, "max_length (in bytes) is required"))
            continue
        if group is not None and (isinstance(group, bool) or not isinstance(group, int)):
            problems.append(Problem(rule_where, "secret_group must be a number"))
            continue
        if not isinstance(enabled, bool):
            problems.append(Problem(rule_where, "enabled must be true or false"))
            continue
        if notes is not None and not isinstance(notes, str):
            problems.append(Problem(rule_where, "notes must be text"))
            continue
        try:
            name = check_name(name)
            if group is not None and group < 0:
                raise RedactionRuleInvalid("secret_group can't be negative")
            check_custom_rule(pattern, group, max_length)
        except RedactionRuleInvalid as exc:
            problems.append(Problem(rule_where, str(exc)))
            continue
        if name.casefold() in names:
            problems.append(Problem(rule_where, f"Redaction rule {name!r} is listed twice"))
            continue
        names.add(name.casefold())
        out.append(_RedactionRuleSpec(name, pattern, max_length, group, enabled, notes))
    return out


def _parse_redaction_disable(value: Any, where: str, problems: list[Problem]) -> list[str] | None:
    """Names of the system redaction rules the source turns off; checked
    against the system rules when the file is applied."""
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        problems.append(Problem(where, "redaction_disable must be a list of system rule names"))
        return None
    names: list[str] = []
    for name in value:
        if name.strip().casefold() not in {n.casefold() for n in names}:
            names.append(name.strip())
    return names


# --- planning and applying -------------------------------------------------


def _rules_tuple(rules) -> list[tuple]:
    return [(r.type, r.pattern, r.pattern_kind, r.notes or None) for r in rules]


def run(
    session: Session,
    parsed: Parsed,
    *,
    credentials: dict[str, dict],
    apply: bool,
    user_id: int | None,
) -> tuple[list[PlanItem], list[Problem]]:
    """Works out what the file changes and, with apply=True, makes those
    changes (without committing -- the caller commits or rolls back)."""
    items: list[PlanItem] = []
    problems = list(parsed.problems)
    if problems:
        return items, problems

    roots_limit = source_roots.max_roots(session)
    system_redaction = {rule.name.casefold(): rule for rule in system_rules(session)}
    customer_ids: dict[str, int | None] = {}
    for name in parsed.customers:
        customer = session.exec(select(Customer).where(Customer.name == name)).first()
        if customer is not None:
            customer_ids[name] = customer.id
            items.append(PlanItem("unchanged", "customer", name))
            continue
        items.append(PlanItem("create", "customer", name))
        customer_ids[name] = None
        if apply:
            customer = Customer(name=name)
            session.add(customer)
            session.flush()
            customer_ids[name] = customer.id
            record_audit_event(
                session,
                user_id=user_id,
                action="customer.create",
                target_type="customer",
                target_id=customer.id,
                metadata={"name": name, "via": "import"},
            )

    folder_ids: dict[tuple[str, tuple[str, ...]], int | None] = {}
    for customer, path in parsed.folders:
        parent_id = folder_ids.get((customer, path[:-1])) if len(path) > 1 else None
        customer_id = customer_ids[customer]
        existing = None
        if customer_id is not None and (len(path) == 1 or parent_id is not None):
            existing = session.exec(
                select(Folder).where(
                    Folder.customer_id == customer_id,
                    Folder.parent_folder_id == parent_id,
                    Folder.name == path[-1],
                )
            ).first()
        key = " / ".join((customer, *path))
        if existing is not None:
            folder_ids[(customer, path)] = existing.id
            items.append(PlanItem("unchanged", "folder", key))
            continue
        items.append(PlanItem("create", "folder", key))
        folder_ids[(customer, path)] = None
        if apply:
            folder = Folder(name=path[-1], customer_id=customer_id, parent_folder_id=parent_id)
            session.add(folder)
            session.flush()
            folder_ids[(customer, path)] = folder.id
            record_audit_event(
                session,
                user_id=user_id,
                action="folder.create",
                target_type="folder",
                target_id=folder.id,
                metadata={"name": folder.name, "via": "import"},
            )

    for spec in parsed.sources:
        customer_id = customer_ids.get(spec.customer) if spec.customer else None
        folder_id = folder_ids.get((spec.customer, spec.folders)) if spec.folders else None
        # Sources are matched by name under their customer, wherever they
        # sit in its folders, so moving one between folders is an update.
        new_parent = spec.customer is not None and customer_id is None
        existing: list[Source] = []
        if not new_parent:
            existing = list(
                session.exec(
                    select(Source).where(
                        Source.customer_id == customer_id,
                        Source.name == spec.name,
                        Source.is_system == False,  # noqa: E712 - SQL expression
                    )
                ).all()
            )
        if len(existing) > 1:
            problems.append(
                Problem(spec.where, f"{len(existing)} sources are already named {spec.name!r} here")
            )
            continue
        # Same rule as the editor: the configured limit, or the folders an
        # existing source already has if that is more.
        allowed = max(roots_limit, len(source_roots.roots_of(existing[0])) if existing else 0)
        if spec.roots and len(spec.roots) > allowed:
            problems.append(
                Problem(f"{spec.where}.roots", source_roots.roots_limit_message(allowed))
            )
            continue
        disable_ids = None
        if spec.redaction_disable is not None:
            unknown = [n for n in spec.redaction_disable if n.casefold() not in system_redaction]
            if unknown:
                problems.append(
                    Problem(
                        f"{spec.where}.redaction_disable",
                        f"No system redaction rule named {', '.join(map(repr, unknown))}",
                    )
                )
                continue
            disable_ids = sorted(
                {system_redaction[name.casefold()].id for name in spec.redaction_disable}
            )
        credential = credentials.get(spec.key) or spec.credential
        if existing:
            item = _update_source(
                session, existing[0], spec, folder_id, credential, apply, user_id, disable_ids
            )
        else:
            item = _create_source(
                session, spec, customer_id, folder_id, credential, apply, user_id, disable_ids
            )
        if isinstance(item, Problem):
            problems.append(item)
        else:
            items.append(item)

    for channel_spec in parsed.channels:
        item = _import_channel(session, channel_spec, apply, user_id)
        if isinstance(item, Problem):
            problems.append(item)
        else:
            items.append(item)
    return items, problems


def _import_channel(session: Session, spec: _ChannelSpec, apply: bool, user_id: int | None):
    """A notification channel of the file: matched by its owner's username
    and its name, and left alone when it exists; otherwise created turned
    off, with no URL and no recipient, and never linked to an alert."""
    owner = session.exec(select(User).where(User.username == spec.owner)).first()
    if owner is None:
        return Problem(f"{spec.where}.owner", f"No user named {spec.owner!r}")
    existing = session.exec(
        select(NotificationChannel).where(
            NotificationChannel.user_id == owner.id,
            NotificationChannel.name == spec.name,
            NotificationChannel.system == False,  # noqa: E712 - SQL expression
        )
    ).first()
    if existing is not None:
        return PlanItem("unchanged", "notification_channel", spec.key)
    if not has_room_for_another_channel(session, owner.id):
        return Problem(spec.where, f"{spec.owner} already has the most channels an account can")
    item = PlanItem(
        "create",
        "notification_channel",
        spec.key,
        changes=[f"kind {spec.kind}", "turned off until its owner sets where it sends"],
    )
    if apply:
        channel = new_channel(
            session,
            owner,
            spec.name,
            None,
            kind=spec.kind,
            recipients=[],
            include_names=spec.include_names,
            include_lines=spec.include_lines,
            enabled=False,
            imported_by=user_id,
        )
        turned_on = [
            key
            for key in ("include_names", "include_lines")
            if channel.kind != "webhook" and getattr(spec, key)
        ]
        if turned_on:
            record_audit_event(
                session,
                user_id=user_id,
                action="notification_channel.content_enabled",
                target_type="notification_channel",
                target_id=channel.id,
                metadata={
                    "channel_id": channel.id,
                    "kind": channel.kind,
                    "enabled": turned_on,
                    "via": "import",
                },
            )
    return item


def _create_source(session, spec, customer_id, folder_id, credential, apply, user_id, disable_ids):
    item = PlanItem(
        "create",
        "source",
        spec.key,
        changes=[f"{spec.protocol.value}://{spec.host}{':' + str(spec.port) if spec.port else ''}"]
        + ([f"{len(spec.rules)} rules"] if spec.rules else ["no rules (nothing visible)"]),
        needs_credential=spec.protocol in _CREDENTIAL_PROTOCOLS and credential is None,
        protocol=spec.protocol.value,
    )
    if spec.redaction_rules:
        item.changes.append(f"{len(spec.redaction_rules)} redaction rules")
    if disable_ids:
        item.changes.append(f"turns off redaction rules: {', '.join(spec.redaction_disable)}")
    if spec.protocol == Protocol.agent:
        item.changes.append("generate the agent token in the source's settings afterwards")
    if not apply:
        return item
    source = Source(
        name=spec.name,
        customer_id=customer_id,
        folder_id=folder_id,
        protocol=spec.protocol,
        host=spec.host,
        port=spec.port,
        base_path=spec.base_path,
        roots=spec.roots,
        enabled=spec.enabled,
        name_index_enabled=spec.name_index_enabled,
        credential_ref=encrypt_credential(credential) if credential else None,
        credential_updated_at=utcnow() if credential else None,
        winrm_scheme=spec.winrm_scheme,
        tls_ca_pem=spec.tls_ca_pem,
        smb_require_signing=(
            spec.smb_require_signing if spec.smb_require_signing is not None else True
        ),
        smb_encrypt=spec.smb_encrypt if spec.smb_encrypt is not None else False,
        agent_upgrade_policy=spec.agent_upgrade_policy,
    )
    session.add(source)
    session.flush()
    _replace_rules(session, source, spec.rules or [])
    metadata = {
        "name": source.name,
        "protocol": source.protocol,
        "host": source.host,
        "base_path": source.base_path,
        "via": "import",
    }
    if source.protocol == Protocol.smb:
        metadata["smb_require_signing"] = source.smb_require_signing
        metadata["smb_encrypt"] = source.smb_encrypt
    if spec.redaction_rules:
        _replace_redaction_rules(session, source.id, spec.redaction_rules)
        metadata["redaction_rules"] = [
            _redaction_audit(rule, order) for order, rule in enumerate(spec.redaction_rules)
        ]
    if disable_ids:
        _replace_redaction_overrides(session, source.id, disable_ids)
        metadata["redaction_disable"] = _rule_names(session, disable_ids)
    record_audit_event(
        session,
        user_id=user_id,
        action="source.create",
        target_type="source",
        target_id=source.id,
        metadata=metadata,
    )
    return item


def _update_source(session, source, spec, folder_id, credential, apply, user_id, disable_ids):
    if source.protocol != spec.protocol:
        return Problem(
            spec.where,
            f"{spec.name!r} already exists as a {source.protocol.value} source; "
            "the protocol of a source can't be changed",
        )
    if (
        (spec.host, spec.port) != (source.host, source.port)
        and source.credential_ref is not None
        and credential is None
    ):
        from app.api.sources import CREDENTIAL_REQUIRED_FOR_NEW_HOST

        field = "host" if spec.host != source.host else "port"
        return Problem(f"{spec.where}.{field}", CREDENTIAL_REQUIRED_FOR_NEW_HOST)
    wanted = {
        "folder_id": folder_id,
        "host": spec.host,
        "port": spec.port,
        "base_path": spec.base_path,
        "roots": spec.roots,
        "enabled": spec.enabled,
        "name_index_enabled": spec.name_index_enabled,
        "winrm_scheme": spec.winrm_scheme,
        "tls_ca_pem": spec.tls_ca_pem,
        "agent_upgrade_policy": spec.agent_upgrade_policy,
    }
    for key in ("smb_require_signing", "smb_encrypt"):
        if getattr(spec, key) is not None:
            wanted[key] = getattr(spec, key)
    changes = {
        k: {"from": getattr(source, k), "to": v}
        for k, v in wanted.items()
        if getattr(source, k) != v
    }
    current_rules = sorted(source.rules, key=lambda r: r.order)
    rules_change = spec.rules is not None and _rules_tuple(current_rules) != _rules_tuple(
        spec.rules
    )
    current_redaction = source_rules(session, source.id)
    redaction_change = spec.redaction_rules is not None and _redaction_tuple(
        current_redaction
    ) != _redaction_tuple(spec.redaction_rules)
    current_disabled = sorted(disabled_rule_ids(session, source.id))
    disable_change = disable_ids is not None and current_disabled != disable_ids
    # A credential in the file always replaces the saved one: comparing them
    # would let the plan say whether a guessed credential is the saved one.
    credential_change = credential is not None
    labels = [
        f"{k}: {v['from']!r} → {v['to']!r}"
        for k, v in changes.items()
        if k not in ("folder_id", "tls_ca_pem")
    ]
    if "tls_ca_pem" in changes:
        labels.append("CA certificate " + ("replaced" if spec.tls_ca_pem else "removed"))
    if "folder_id" in changes:
        labels.append("moved to another folder")
    if rules_change:
        labels.append(f"rules replaced ({len(current_rules)} → {len(spec.rules)})")
    if redaction_change:
        labels.append(
            f"redaction rules replaced ({len(current_redaction)} → {len(spec.redaction_rules)})"
        )
    if disable_change:
        labels.append(
            "redaction rules turned off: "
            + (", ".join(_rule_names(session, disable_ids)) or "none")
        )
    if credential_change:
        labels.append("credential replaced" if source.credential_ref else "credential set")
    needs_credential = (
        spec.protocol in _CREDENTIAL_PROTOCOLS
        and source.credential_ref is None
        and credential is None
    )
    if not labels:
        return PlanItem(
            "unchanged",
            "source",
            spec.key,
            needs_credential=needs_credential,
            protocol=spec.protocol.value,
        )
    item = PlanItem(
        "update",
        "source",
        spec.key,
        changes=labels,
        needs_credential=needs_credential,
        protocol=spec.protocol.value,
    )
    if not apply:
        return item

    location_changed = any(k in changes for k in ("host", "port", "base_path", "roots"))
    for key, change in changes.items():
        setattr(source, key, change["to"])
    if credential_change:
        source.credential_ref = encrypt_credential(credential)
        source.credential_updated_at = utcnow()
    if rules_change:
        _replace_rules(session, source, spec.rules)
        prune_hidden_names(session, source)
    if redaction_change:
        _replace_redaction_rules(session, source.id, spec.redaction_rules)
    if disable_change:
        _replace_redaction_overrides(session, source.id, disable_ids)
    if location_changed:
        forget_source(session, source.id)
    if location_changed or not (source.enabled and source.name_index_enabled):
        drop_source_names(session, source.id)
    if source.protocol == Protocol.agent and not source.enabled:
        disconnect_after_commit(session, source.id, "source disabled")
    session.add(source)
    audit_changes = {k: v for k, v in changes.items()}
    if "tls_ca_pem" in audit_changes:
        audit_changes["tls_ca_pem"] = "replaced" if spec.tls_ca_pem else "removed"
    if rules_change:
        audit_changes["rules"] = "replaced"
    if redaction_change:
        audit_changes["redaction_rules"] = _redaction_audit_changes(
            current_redaction, spec.redaction_rules
        )
    if disable_change:
        audit_changes["redaction_disable"] = {
            "from": _rule_names(session, current_disabled),
            "to": _rule_names(session, disable_ids),
        }
    if credential_change:
        audit_changes["credential"] = "replaced"
    record_audit_event(
        session,
        user_id=user_id,
        action="source.update",
        target_type="source",
        target_id=source.id,
        metadata={"changes": audit_changes, "via": "import"},
    )
    return item


def _replace_rules(session: Session, source: Source, rules: list[_RuleSpec]) -> None:
    for rule in session.exec(select(Rule).where(Rule.source_id == source.id)).all():
        session.delete(rule)
    session.flush()
    for order, spec in enumerate(rules):
        session.add(
            Rule(
                source_id=source.id,
                order=order,
                type=spec.type,
                pattern=spec.pattern,
                pattern_kind=spec.pattern_kind,
                notes=spec.notes,
            )
        )
    session.flush()
    session.refresh(source)


def _redaction_tuple(rules) -> list[tuple]:
    return [
        (r.name, r.pattern, r.max_length, r.secret_group or 0, r.enabled, r.notes or None)
        for r in rules
    ]


def _redaction_audit(rule, order: int) -> dict:
    """What the audit log keeps of one redaction rule, with the fields the
    API's redaction_rule.create records, so an import is as traceable."""
    return {
        "name": rule.name,
        "pattern": rule.pattern,
        "secret_group": rule.secret_group or None,
        "max_length": rule.max_length,
        "enabled": rule.enabled,
        "order": order,
        "notes": rule.notes or None,
    }


def _redaction_audit_changes(current, wanted) -> list[dict]:
    """Each redaction rule an import adds, changes or removes, by name, with
    its values before (`from`, null when added) and after (`to`, null when
    removed). Rules that stay the same are left out."""
    before = {r.name.casefold(): _redaction_audit(r, i) for i, r in enumerate(current)}
    after = {r.name.casefold(): _redaction_audit(r, i) for i, r in enumerate(wanted)}
    changes = []
    for key in [*before, *(k for k in after if k not in before)]:
        old, new = before.get(key), after.get(key)
        if old != new:
            changes.append({"name": (new or old)["name"], "from": old, "to": new})
    return changes


def _rule_names(session: Session, rule_ids) -> list[str]:
    names = []
    for rule_id in rule_ids:
        rule = session.get(RedactionRule, rule_id)
        if rule is not None:
            names.append(rule.name)
    return names


def _replace_redaction_rules(
    session: Session, source_id: int, rules: list[_RedactionRuleSpec]
) -> None:
    for rule in source_rules(session, source_id):
        session.delete(rule)
    session.flush()
    for order, spec in enumerate(rules):
        session.add(
            RedactionRule(
                source_id=source_id,
                name=spec.name,
                pattern=spec.pattern,
                secret_group=spec.secret_group,
                max_length=spec.max_length,
                enabled=spec.enabled,
                order=order,
                notes=spec.notes,
            )
        )
    session.flush()


def _replace_redaction_overrides(session: Session, source_id: int, rule_ids: list[int]) -> None:
    for override in session.exec(
        select(SourceRedactionOverride).where(SourceRedactionOverride.source_id == source_id)
    ).all():
        session.delete(override)
    session.flush()
    for rule_id in rule_ids:
        session.add(SourceRedactionOverride(source_id=source_id, rule_id=rule_id, disabled=True))
    session.flush()


# --- export ----------------------------------------------------------------

_EXPORT_HEADER = """\
# PerchTail configuration export (see docs/bulk-import.md).
# Credentials are never exported: re-importing this file keeps the
# credential each existing source already has. For new sources, add a
# credential block or type it in the import screen. Notification
# channels come without their URL or recipients: one imported arrives
# turned off until its owner sets where it sends.
"""


def _rule_out(rule: Rule) -> str | dict:
    pattern = f"re:{rule.pattern}" if rule.pattern_kind == PatternKind.regex else rule.pattern
    if rule.notes:
        return {"type": rule.type.value, "pattern": pattern, "notes": rule.notes}
    return f"{rule.type.value} {pattern}"


def _redaction_rule_out(rule: RedactionRule) -> dict:
    out: dict[str, Any] = {
        "name": rule.name,
        "pattern": rule.pattern,
        "max_length": rule.max_length,
    }
    if rule.secret_group:
        out["secret_group"] = rule.secret_group
    if not rule.enabled:
        out["enabled"] = False
    if rule.notes:
        out["notes"] = rule.notes
    return out


def _source_out(source: Source, session: Session) -> dict:
    out: dict[str, Any] = {
        "name": source.name,
        "protocol": source.protocol.value,
        "host": source.host,
    }
    if source.port:
        out["port"] = source.port
    if source_roots.is_multi_root(source):
        out["roots"] = [{"label": r["label"], "path": r["path"]} for r in source.roots]
    else:
        out["base_path"] = source.base_path
    if source.protocol == Protocol.winrm and source.winrm_scheme:
        out["winrm_scheme"] = source.winrm_scheme
    if source.tls_ca_pem:
        out["tls_ca_pem"] = source.tls_ca_pem
    if source.protocol == Protocol.smb and not source.smb_require_signing:
        out["smb_require_signing"] = False
    if source.protocol == Protocol.smb and source.smb_encrypt:
        out["smb_encrypt"] = True
    if not source.enabled:
        out["enabled"] = False
    if not source.name_index_enabled:
        out["name_index_enabled"] = False
    if source.protocol == Protocol.agent and source.agent_upgrade_policy not in (None, "inherit"):
        out["agent_upgrade_policy"] = source.agent_upgrade_policy
    out["rules"] = [_rule_out(r) for r in sorted(source.rules, key=lambda r: r.order)]
    # Redaction: the source's own rules and the system rules it
    # turns off, by name. The system rules themselves aren't exported.
    own = source_rules(session, source.id)
    if own:
        out["redaction_rules"] = [_redaction_rule_out(r) for r in own]
    disabled = _rule_names(session, sorted(disabled_rule_ids(session, source.id)))
    if disabled:
        out["redaction_disable"] = disabled
    return out


def _channels_out(session: Session) -> list[dict]:
    """Every user's notification channels but the system ones: name, owner,
    kind and what they send besides the count. Never the URL (its path or
    query often carries the receiver's secret) nor the recipients."""
    owners = {u.id: u.username for u in session.exec(select(User)).all()}
    out = []
    for channel in session.exec(
        select(NotificationChannel).where(NotificationChannel.system == False)  # noqa: E712
    ).all():
        node: dict[str, Any] = {
            "name": channel.name,
            "owner": owners.get(channel.user_id, ""),
            "kind": channel.kind,
        }
        if channel.kind != "webhook":
            if channel.include_names:
                node["include_names"] = True
            if channel.include_lines:
                node["include_lines"] = True
        out.append(node)
    return sorted(out, key=lambda c: (c["owner"].lower(), c["name"].lower()))


def export(session: Session) -> str:
    sources = session.exec(select(Source).where(Source.is_system == False)).all()  # noqa: E712
    folders = session.exec(select(Folder)).all()
    by_folder: dict[int | None, list[Source]] = {}
    for source in sources:
        by_folder.setdefault(source.folder_id, []).append(source)
    children: dict[int | None, list[Folder]] = {}
    for folder in folders:
        children.setdefault(folder.parent_folder_id, []).append(folder)

    def folder_out(folder: Folder) -> dict:
        node: dict[str, Any] = {"name": folder.name}
        subfolders = sorted(children.get(folder.id, []), key=lambda f: f.name.lower())
        if subfolders:
            node["folders"] = [folder_out(f) for f in subfolders]
        own = sorted(by_folder.get(folder.id, []), key=lambda s: s.name.lower())
        if own:
            node["sources"] = [_source_out(s, session) for s in own]
        return node

    customers_out = []
    for customer in sorted(session.exec(select(Customer)).all(), key=lambda c: c.name.lower()):
        node: dict[str, Any] = {"name": customer.name}
        top = sorted(
            (f for f in children.get(None, []) if f.customer_id == customer.id),
            key=lambda f: f.name.lower(),
        )
        if top:
            node["folders"] = [folder_out(f) for f in top]
        own = sorted(
            (s for s in by_folder.get(None, []) if s.customer_id == customer.id),
            key=lambda s: s.name.lower(),
        )
        if own:
            node["sources"] = [_source_out(s, session) for s in own]
        customers_out.append(node)

    doc: dict[str, Any] = {"version": SCHEMA_VERSION, "customers": customers_out}
    loose = sorted((s for s in sources if s.customer_id is None), key=lambda s: s.name.lower())
    if loose:
        doc["sources"] = [_source_out(s, session) for s in loose]
    channels = _channels_out(session)
    if channels:
        doc["notification_channels"] = channels
    return _EXPORT_HEADER + yaml.dump(
        doc, Dumper=_NoAnchorDumper, sort_keys=False, allow_unicode=True, width=100
    )
