"""Deterministic masking for everything that leaves the cluster (AGENTS.md rule 14, ADR-0005 §5).

One `Redactor` covers one grounding pack (or one PR body, or one export). Within it, the same
original value always gets the same placeholder, numbered by first appearance: `IP_1`, `HOST_2`,
`TOKEN_1`, and `UUID_n`, `EMAIL_n`, `NS_n`, `LABEL_n` when those masks are on. The reverse map
(placeholder to original) lives only in this object: it is never logged, stored or sent, and
`repr()` does not show it. `rehydrate` uses it to put the real values back into a model's patch
before the evidence check.

Masks (`remediation.redaction.mask`, docs/specs/config.md):

- `tokens`: PEM blocks, JWTs, well-known credential prefixes (GitHub, GitLab, Slack, OpenAI-style,
  AWS access keys), `Bearer` and `Basic` credentials (a `Basic` value that is a plain word is
  prose: "basic authentication" stays), `password=`/`token:`-style values (also at the end of a longer
  name: `DB_PASSWORD=`, `access_token=`, camelCase `dbPassword=`), URL user-info, kubeadm
  bootstrap tokens, cloud resource ids (AWS ARNs, GCP project ids, Azure subscription ids) and long
  random strings (32+ hex characters, or 32+ characters mixing letters and digits with high entropy).
- `ips`: IPv4 and IPv6 addresses, CIDRs included (the prefix length stays: `IP_1/24`).
- `hostnames`: the cluster's node names (learned from Node objects), and dotted lower-case names
  whose last label is a common TLD or a private suffix (`.internal`, `.local`, `.svc`, `.corp`).
  Public domains that only name software (`kubernetes.io`, `projectcalico.org`, `docker.io`, ...),
  the API groups of the learned objects and the domains of their label and annotation keys stay
  readable: they are structure, not secrets. `hostnames` also masks e-mail addresses (`EMAIL_n`).
- `uuids`, `emails`: as named.
- `namespaces`: namespace names learned from the objects, except the built-in ones.
- `labels`: label values (under `labels`, `matchLabels`, `nodeSelector` and map selectors).

Dict keys are masked like any text, so an IP or a host name used as a key is covered too; label
keys survive because their domains are learned as structure.
"""

from __future__ import annotations

import ipaddress
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Final

from kubepulse.redaction.structural import scrub_credentials

MASK_KINDS: Final = ("ips", "hostnames", "uuids", "emails", "tokens", "namespaces", "labels")
DEFAULT_MASK: Final = ("ips", "hostnames", "tokens")

_PREFIX: Final = {
    "ip": "IP",
    "host": "HOST",
    "uuid": "UUID",
    "email": "EMAIL",
    "token": "TOKEN",
    "namespace": "NS",
    "label": "LABEL",
}
PLACEHOLDER_RE: Final = re.compile(r"\b(?:IP|HOST|UUID|EMAIL|TOKEN|NS|LABEL)_\d+\b")

# Public domains that name software, registries and projects, never a user's infrastructure. A
# dotted name equal to one of them, or ending in "." plus one of them, is not masked.
PUBLIC_DOMAINS: Final = frozenset(
    {
        "kubernetes.io",
        "k8s.io",
        "x-k8s.io",
        "projectcalico.org",
        "tigera.io",
        "cilium.io",
        "flannel.io",
        "coreos.com",
        "docker.io",
        "docker.com",
        "quay.io",
        "ghcr.io",
        "gcr.io",
        "nvcr.io",
        "mcr.microsoft.com",
        "public.ecr.aws",
        "github.com",
        "githubusercontent.com",
        "gitlab.com",
        "metallb.io",
        "metallb.universe.tf",
        "fluxcd.io",
        "argoproj.io",
        "kyverno.io",
        "gatekeeper.sh",
        "open-policy-agent.org",
        "nvidia.com",
        "cert-manager.io",
        "istio.io",
        "linkerd.io",
        "prometheus.io",
        "opentelemetry.io",
        "helm.sh",
        "cncf.io",
        "longhorn.io",
        "rook.io",
        "knative.dev",
        "keda.sh",
        "csi.aws.com",
        "csi.azure.com",
        "gke.io",
        "kubepulse.example.io",
        "example.com",
        "example.org",
        "example.net",
        "example.io",
    }
)

# Last labels that make a dotted lower-case name a host name. Field paths (`metadata.name`,
# `spec.selector`), file names (`config.yaml`) and versions do not end in one of these.
HOST_SUFFIXES: Final = frozenset(
    {
        # private and special-use
        *("internal", "local", "localdomain", "localhost", "intranet", "private", "corp", "lan"),
        *("home", "svc", "cluster", "example", "test", "invalid", "arpa"),
        # generic
        *("com", "net", "org", "io", "dev", "app", "ai", "cloud", "edu", "gov", "mil", "info"),
        *("biz", "me", "tv", "xyz", "site", "online", "tech", "sh", "tf", "aws"),
        # country codes in common use
        *("co", "us", "uk", "de", "fr", "nl", "eu", "jp", "cn", "in", "au", "ca", "br", "ru"),
        *("ch", "se", "no", "fi", "dk", "es", "it", "pl", "be", "at", "ie", "nz", "sg", "hk"),
        *("kr", "tw", "za", "mx", "ar", "cz", "lk"),
    }
)

# Learned names that are ordinary words: masking them everywhere would mangle prose.
_COMMON_WORDS: Final = frozenset(
    {
        *("master", "worker", "node", "nodes", "control-plane", "controlplane", "default", "linux"),
        *("windows", "amd64", "arm64", "true", "false", "enabled", "disabled", "none", "system"),
        *("app", "web", "api", "db"),
    }
)
BUILTIN_NAMESPACES: Final = frozenset({"default", "kube-system", "kube-public", "kube-node-lease"})
_LABEL_MAP_KEYS: Final = frozenset({"labels", "matchLabels", "nodeSelector"})
_KIND_PRIORITY: Final = ("host", "namespace", "label")

# ---------------------------------------------------------------- patterns

_PEM = re.compile(r"-----BEGIN [A-Z0-9 ]+-----[\s\S]*?-----END [A-Z0-9 ]+-----")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")
_PREFIXED = re.compile(
    r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|glpat-[A-Za-z0-9_-]{20,}"
    r"|xox[abposr]-[A-Za-z0-9-]{10,}|sk-[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[0-9A-Z]{16})\b"
)
# `Authorization` schemes that carry the credential itself: `Bearer <token>` and `Basic <base64>`.
_BEARER = re.compile(r"(?i)\b((?:bearer|basic)[ \t]+)([A-Za-z0-9._~+/-]{8,}=*)")
# The credential word may end a longer name: `DB_PASSWORD=`, `access_token=`, `GITHUB_TOKEN:` and
# camelCase `dbPassword=`. So the word starts after a non-alphanumeric character (`_` included, which
# `\b` would not allow) or at a lower-to-upper camelCase boundary.
_KEY_VALUE = re.compile(
    r"(?i)((?:(?<![A-Za-z0-9])|(?-i:(?<=[a-z0-9])(?=[A-Z])))"
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret)"
    r"[\"']?[ \t]*[:=][ \t]*[\"']?)((?![{\[])[^\s\"',;&<>{}\[\]]{4,})"
)
# The space-separated flag form: `--password hunter2`, `--db-api-key "x"`. Short flags (`-p`) are not
# sensitive by name. The value may not start with "-" (the next flag).
_FLAG_VALUE = re.compile(
    r"(?i)((?<![\w-])--(?:[a-z0-9]+[-_])*"
    r"(?:password|passwd|pwd|pass|secret|token|api[_-]?key|apikey|access[_-]?key|secret[_-]?key|client[_-]?secret)"
    r"(?:[-_][a-z0-9]+)*[ \t]+[\"']?)((?![-{\[])[^\s\"',;&<>{}\[\]]+)"
)
_USERINFO = re.compile(r"(?<=://)([^/\s:@]+:[^/\s@]+)(?=@)")
_BOOTSTRAP = re.compile(r"\b[a-z0-9]{6}\.[a-z0-9]{16}\b")
_ARN = re.compile(r"\barn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:\d{12}:[^\s\"',]+")
_GCP_PROJECT = re.compile(r"(?<=\bprojects/)[a-z][a-z0-9-]{4,28}[a-z0-9](?=/|\b)")
_AZURE_SUB = re.compile(
    r"(?i)(?<=/subscriptions/)[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_UUID = re.compile(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4 = re.compile(rf"(?<![\w.]){_OCTET}(?:\.{_OCTET}){{3}}(?!\w|\.\d)")
_IPV6_CANDIDATE = re.compile(r"(?<![\w:.])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
# A whole name, not part of a longer one (`cp-1` is not matched inside `cp-1a` or `x.cp-1`). Learned
# names and dotted host names both use these bounds; a "/" may border them (URLs, API paths).
_NAME = re.compile(
    r"(?<![A-Za-z0-9_.-])[A-Za-z0-9](?:[A-Za-z0-9_.-]*[A-Za-z0-9])?(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
)
_HEX_RUN = re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{32,}(?![A-Za-z0-9])")
_RANDOM_RUN = re.compile(r"(?<![A-Za-z0-9+/_-])[A-Za-z0-9+/_-]{32,}={0,2}(?![A-Za-z0-9+/_=-])")
_SEPARATORS = re.compile(r"[/+_-]+")


def _entropy(text: str) -> float:
    counts = Counter(text)
    total = len(text)
    return -sum(c / total * math.log2(c / total) for c in counts.values())


def _wordlike(piece: str) -> bool:
    """A path or name piece a person would write: `kubernetes`, `CHANGELOG`, `Pod`, `v1`, `1`."""
    if not piece or piece.isdigit() or len(piece) <= 3:
        return True
    return piece.isalpha() and (piece.islower() or piece.isupper() or piece.istitle())


def _looks_random(run: str) -> bool:
    core = run.rstrip("=")
    # URL paths and long resource names are made of words (`com/kubernetes/blob/master/CHANGELOG-1`).
    if all(_wordlike(piece) for piece in _SEPARATORS.split(core)):
        return False
    has_upper = any(c.isupper() for c in core)
    has_lower = any(c.islower() for c in core)
    has_digit = any(c.isdigit() for c in core)
    if not has_digit or not (has_upper or has_lower):
        return False
    if has_upper and has_lower:
        return _entropy(core) >= 4.0
    # One case plus digits: only an unbroken run (no separators) counts, so long resource names
    # such as kube-prometheus-stack-...-1 stay readable.
    return core.isalnum() and _entropy(core) >= 4.0


def _is_label_map(key: str, child: Any) -> bool:
    if key in _LABEL_MAP_KEYS:
        return isinstance(child, Mapping)
    # A Service-style map selector (`selector: {app: web}`), not a LabelSelector object.
    return (
        key == "selector"
        and isinstance(child, Mapping)
        and bool(child)
        and all(isinstance(v, str) for v in child.values())
    )


class Redactor:
    """Masks text and objects for one pack. Not thread-safe; one per job."""

    def __init__(self, mask: Iterable[str] = DEFAULT_MASK, *, enabled: bool = True) -> None:
        chosen = frozenset(mask)
        unknown = chosen - set(MASK_KINDS)
        if unknown:
            raise ValueError(f"unknown mask kinds {sorted(unknown)}")
        self.enabled = enabled
        self.mask = chosen if enabled else frozenset()
        self._forward: dict[tuple[str, str], str] = {}
        self._reverse: dict[str, str] = {}
        self._counters: Counter[str] = Counter()
        self._learned: dict[str, set[str]] = {kind: set() for kind in _KIND_PRIORITY}
        self._structure_domains: set[str] = set()
        self._names: dict[str, str] | None = None

    def __repr__(self) -> str:
        return f"Redactor(mask={sorted(self.mask)}, placeholders={sum(self._counters.values())})"

    # ------------------------------------------------------------ learning

    def learn(self, objects: Iterable[Any]) -> None:
        """Collect node names, namespaces, label values and structural domains from objects.

        Call it with every object the pack may show (and all Nodes) before masking anything, so
        a node name in F1's evidence gets the same placeholder as in G2.
        """
        for obj in objects:
            if not isinstance(obj, Mapping):
                continue
            api_version = str(obj.get("apiVersion") or "")
            if "/" in api_version:
                self._structure_domains.add(api_version.rpartition("/")[0].lower())
            raw_metadata = obj.get("metadata")
            metadata: Mapping[str, Any] = raw_metadata if isinstance(raw_metadata, Mapping) else {}
            kind = obj.get("kind")
            name = metadata.get("name")
            if kind == "Node" and isinstance(name, str):
                self._learn_name("host", name)
                status = obj.get("status")
                addresses = status.get("addresses") if isinstance(status, Mapping) else None
                for address in addresses if isinstance(addresses, list) else []:
                    if isinstance(address, Mapping) and address.get("type") in (
                        "Hostname",
                        "InternalDNS",
                        "ExternalDNS",
                    ):
                        self._learn_name("host", str(address.get("address") or ""))
            namespace = metadata.get("namespace")
            if isinstance(namespace, str) and namespace not in BUILTIN_NAMESPACES:
                self._learn_name("namespace", namespace)
            if kind == "Namespace" and isinstance(name, str) and name not in BUILTIN_NAMESPACES:
                self._learn_name("namespace", name)
            self._walk_structure(obj)
        self._names = None

    def _learn_name(self, kind: str, name: str) -> None:
        if len(name) >= 3 and name.lower() not in _COMMON_WORDS:
            self._learned[kind].add(name)

    def _learn_domain(self, text: str) -> None:
        if "/" in text:
            prefix = text.split("/", 1)[0]
            if "." in prefix:
                self._structure_domains.add(prefix.lower())

    def _walk_structure(self, value: Any) -> None:
        if isinstance(value, Mapping):
            for key, child in value.items():
                key_text = str(key)
                self._learn_domain(key_text)
                if key_text in ("kubernetes.io/hostname", "nodeName") and isinstance(child, str):
                    self._learn_name("host", child)
                if _is_label_map(key_text, child):
                    for label_value in child.values():
                        if isinstance(label_value, str):
                            self._learn_name("label", label_value)
                if key_text in ("key", "provisioner", "controller") and isinstance(child, str):
                    self._learn_domain(child)
                self._walk_structure(child)
        elif isinstance(value, list):
            for item in value:
                self._walk_structure(item)

    def _name_index(self) -> dict[str, str]:
        if self._names is None:
            enabled = {"host": "hostnames", "namespace": "namespaces", "label": "labels"}
            index: dict[str, str] = {}
            for kind in _KIND_PRIORITY:  # a name learned as a host stays a host
                if enabled[kind] in self.mask:
                    for name in self._learned[kind]:
                        index.setdefault(name, kind)
            self._names = index
        return self._names

    # ------------------------------------------------------------ placeholders

    def _placeholder(self, kind: str, original: str) -> str:
        key = (kind, original)
        existing = self._forward.get(key)
        if existing is not None:
            return existing
        self._counters[kind] += 1
        placeholder = f"{_PREFIX[kind]}_{self._counters[kind]}"
        self._forward[key] = placeholder
        self._reverse[placeholder] = original
        return placeholder

    def placeholder_counts(self) -> dict[str, int]:
        """Placeholders made so far, per prefix (no originals): for the pack metadata."""
        return {_PREFIX[kind]: count for kind, count in sorted(self._counters.items())}

    # ------------------------------------------------------------ text

    def _is_public(self, name: str) -> bool:
        lowered = name.lower().rstrip(".")
        if lowered in self._structure_domains:
            return True
        return any(lowered == d or lowered.endswith("." + d) for d in PUBLIC_DOMAINS)

    def _is_host(self, token: str) -> bool:
        if "." not in token or token != token.lower() or "_" in token:
            return False  # single words, field paths (camelCase), environment variables
        last = token.rsplit(".", 1)[-1]
        if not last.isalpha() or last not in HOST_SUFFIXES:
            return False
        return not self._is_public(token)

    def text(self, value: str) -> str:
        """Mask one string."""
        if not self.mask or not value:
            return value
        out = value
        if "tokens" in self.mask:
            for pattern in (_PEM, _JWT, _PREFIXED):
                out = self._sub(pattern, out, "token")
            out = _BEARER.sub(self._scheme, out)
            out = _KEY_VALUE.sub(self._key_value, out)
            out = _FLAG_VALUE.sub(self._key_value, out)
            for pattern in (_USERINFO, _BOOTSTRAP, _ARN, _GCP_PROJECT, _AZURE_SUB):
                out = self._sub(pattern, out, "token")
        if "emails" in self.mask or "hostnames" in self.mask:
            out = _EMAIL.sub(self._email, out)
        if "uuids" in self.mask:
            out = self._sub(_UUID, out, "uuid")
        if "ips" in self.mask:
            out = self._sub(_IPV4, out, "ip")
            out = _IPV6_CANDIDATE.sub(self._ipv6, out)
        if self.mask & {"hostnames", "namespaces", "labels"}:
            out = _NAME.sub(self._name, out)
        if "tokens" in self.mask:
            out = self._sub(_HEX_RUN, out, "token")
            out = _RANDOM_RUN.sub(self._random, out)
        return out

    def _sub(self, pattern: re.Pattern[str], text: str, kind: str) -> str:
        return pattern.sub(lambda m: self._placeholder(kind, m.group(0)), text)

    def _scheme(self, match: re.Match[str]) -> str:
        """`Bearer x`/`Basic x` with `x` masked. A `Basic` value is base64, never a plain word, so
        prose such as "basic authentication" stays readable; any `Bearer` value is masked."""
        value = match.group(2)
        if PLACEHOLDER_RE.fullmatch(value):
            return match.group(0)
        word = value.isalpha() and (value.islower() or value.isupper() or value.istitle())
        if word and match.group(1).strip().lower() == "basic":
            return match.group(0)
        return match.group(1) + self._placeholder("token", value)

    def _key_value(self, match: re.Match[str]) -> str:
        value = match.group(2)
        if PLACEHOLDER_RE.fullmatch(value) or value.lower() in ("redacted", "null", "none", "true", "false"):
            return match.group(0)
        return match.group(1) + self._placeholder("token", value)

    def _email(self, match: re.Match[str]) -> str:
        text = match.group(0)
        local, _, domain = text.partition("@")
        if PLACEHOLDER_RE.fullmatch(local):  # URL user-info already masked: `TOKEN_1@registry.acme.corp`
            if "hostnames" in self.mask and not self._is_public(domain):
                return f"{local}@{self._placeholder('host', domain)}"
            return text
        return self._placeholder("email", text)

    def _ipv6(self, match: re.Match[str]) -> str:
        text = match.group(0)
        try:
            ipaddress.IPv6Address(text)
        except ValueError:
            return text
        return self._placeholder("ip", text)

    def _name(self, match: re.Match[str]) -> str:
        token = match.group(0)
        if PLACEHOLDER_RE.fullmatch(token):
            return token
        kind = self._name_index().get(token)
        if kind is not None:
            return self._placeholder(kind, token)
        if "hostnames" in self.mask and self._is_host(token):
            return self._placeholder("host", token)
        return token

    def _random(self, match: re.Match[str]) -> str:
        run = match.group(0)
        if PLACEHOLDER_RE.search(run) or not _looks_random(run):
            return run
        return self._placeholder("token", run)

    # ------------------------------------------------------------ objects

    def value(self, value: Any) -> Any:
        """A deep copy of a JSON-like value with every key and string masked.

        Credential-bearing values found by position (`scrub_credentials`: flag values in
        `command`/`args`, credential-named `{name, value}` entries) become "<redacted>" first,
        even when redaction is disabled: they are never restored by `rehydrate`.
        """
        return self._value(scrub_credentials(value), in_label_map=False)

    def _value(self, value: Any, *, in_label_map: bool) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            for key, child in value.items():
                masked_key = self.text(str(key))
                if in_label_map and isinstance(child, str):
                    out[masked_key] = self._label_value(child)
                else:
                    out[masked_key] = self._value(child, in_label_map=_is_label_map(str(key), child))
            return out
        if isinstance(value, list | tuple):
            return [self._value(v, in_label_map=False) for v in value]
        return value

    def _label_value(self, value: str) -> str:
        known = self._name_index().get(value)
        if known is not None:  # a node name in kubernetes.io/hostname stays the same HOST_n
            return self._placeholder(known, value)
        if "labels" in self.mask and value and value.lower() not in ("true", "false"):
            return self._placeholder("label", value)
        return self.text(value)

    # ------------------------------------------------------------ reverse

    def _restore(self, match: re.Match[str]) -> str:
        return self._reverse.get(match.group(0), match.group(0))

    def rehydrate(self, value: Any) -> Any:
        """Replace known placeholders with their originals in a JSON-like value (keys included).

        Unknown placeholders (a model inventing `HOST_99`) stay as they are, so the evidence check
        reports them as ungrounded.
        """
        if isinstance(value, str):
            return PLACEHOLDER_RE.sub(self._restore, value)
        if isinstance(value, Mapping):
            return {PLACEHOLDER_RE.sub(self._restore, str(k)): self.rehydrate(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.rehydrate(v) for v in value]
        return value
