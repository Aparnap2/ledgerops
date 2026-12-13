"""Alert-rule / dashboard <-> registry consistency (no DB, no network).

Pins the operator-side Prometheus/Grafana artifacts in
``infrastructure/observability/`` to the metric families actually
registered by ``backend/infrastructure/observability.py``: every
alert in ``alerts.yml`` is present by name, and every metric an
alert or dashboard panel references (including under ``absent()``)
resolves against ``REGISTRY.collect()`` sample/family names, with
histogram/counter family suffixes (``_bucket``/``_count``/``_sum``/
``_total``) mapped back to the base metric.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from prometheus_client import REGISTRY

# Side-effect import: registers the ledgerops_* families in REGISTRY.
from backend.infrastructure import observability as _observability  # noqa: F401

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]
_OBSERVABILITY_DIR = _REPO_ROOT / "infrastructure" / "observability"
_ALERTS_PATH = _OBSERVABILITY_DIR / "alerts.yml"
_DASHBOARD_PATH = _OBSERVABILITY_DIR / "grafana-dashboard.json"

_EXPECTED_RULES = frozenset(
    {
        "DLQDepthHigh",
        "DLQDepthCritical",
        "ProcessingBacklog",
        "HighErrorRate",
        "ProviderCostBurn",
        "WorkerDown",
        "ApiDown",
    }
)

# PromQL functions/keywords that are not metric names.
_PROMQL_KEYWORDS = frozenset(
    {
        "absent",
        "rate",
        "histogram_quantile",
        "sum",
        "by",
        "for",
        "if",
        "and",
        "or",
        "not",
        "labels",
        "avg",
        "min",
        "max",
        "count",
        "increase",
        "irate",
        "without",
        "on",
        "ignoring",
        "group_left",
        "group_right",
        "offset",
        "bool",
        "unless",
        "inf",
        "nan",
        "true",
        "false",
    }
)

# Family suffixes stripped to the base metric: histogram samples end
# in _bucket/_count/_sum; counter families are exposed under the
# _total sample name while the family name drops it.
_FAMILY_SUFFIXES = ("_bucket", "_count", "_sum", "_total")

_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9_:])[a-zA-Z_:][a-zA-Z0-9_:]*")
_STRING_RE = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'")
_LABEL_BLOCK_RE = re.compile(r"\{[^}]*\}")
_GROUPING_RE = re.compile(r"\b(?:by|without|on|ignoring)\s*\([^)]*\)")
_RANGE_RE = re.compile(r"\[[^\]]*\]")


def _base_metric(name: str) -> str:
    """Map a sample/family name to its base metric name."""
    for suffix in _FAMILY_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _referenced_base_metrics(expr: str) -> set[str]:
    """Base metric names referenced by a PromQL expression.

    Quoted strings, label selectors (``{...}``), grouping clauses
    (``by(...)``/``without(...)``/``on(...)``/``ignoring(...)``) and
    range brackets (``[5m]``) are removed first so label names,
    durations and literal values never masquerade as metrics; the
    remaining tokens drop PromQL keywords and ``_``-prefixed template
    variables (e.g. Grafana ``$__interval``).
    """
    scrubbed = _STRING_RE.sub('""', expr)
    scrubbed = _LABEL_BLOCK_RE.sub("", scrubbed)
    scrubbed = _GROUPING_RE.sub("", scrubbed)
    scrubbed = _RANGE_RE.sub("[]", scrubbed)
    referenced: set[str] = set()
    for token in _TOKEN_RE.findall(scrubbed):
        if token in _PROMQL_KEYWORDS or token.startswith("_"):
            continue
        referenced.add(_base_metric(token))
    return referenced


def _registry_metric_names() -> set[str]:
    """Registered base names from observability REGISTRY.collect().

    Includes each family's own name and every sample name, plus the
    base name and suffixed variants, so a referenced ``_bucket`` /
    ``_total`` token and the family name resolve to the same entry.
    """
    names: set[str] = set()
    for metric in REGISTRY.collect():
        candidates = {metric.name}
        candidates.update(sample.name for sample in metric.samples)
        for candidate in candidates:
            base = _base_metric(candidate)
            names.update(
                {
                    candidate,
                    base,
                    f"{base}_total",
                    f"{base}_bucket",
                    f"{base}_count",
                    f"{base}_sum",
                }
            )
    return names


def _load_alert_rules() -> list[tuple[str, str]]:
    """(alert name, expr) pairs from alerts.yml, in file order."""
    loaded: Any = yaml.safe_load(_ALERTS_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "alerts.yml must be a mapping"
    groups = loaded.get("groups")
    assert isinstance(groups, list), "alerts.yml must define groups"
    rules: list[tuple[str, str]] = []
    for group in groups:
        assert isinstance(group, dict), "alert group must be a mapping"
        group_rules = group.get("rules")
        assert isinstance(group_rules, list), "alert group must define rules"
        for rule in group_rules:
            assert isinstance(rule, dict), "alert rule must be a mapping"
            name = rule.get("alert")
            expr = rule.get("expr")
            assert isinstance(name, str) and name, "alert rule needs an alert name"
            assert isinstance(expr, str) and expr, f"alert {name} needs an expr"
            rules.append((name, expr))
    return rules


def _load_dashboard() -> dict[str, Any]:
    loaded: Any = json.loads(_DASHBOARD_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "grafana-dashboard.json must be an object"
    return loaded


def _collect_target_exprs(node: object) -> Iterator[str]:
    """Yield every panel target ``expr``, recursing through rows/panels."""
    if isinstance(node, dict):
        targets = node.get("targets")
        if isinstance(targets, list):
            for target in targets:
                if isinstance(target, dict):
                    expr = target.get("expr")
                    if isinstance(expr, str) and expr:
                        yield expr
        for value in node.values():
            yield from _collect_target_exprs(value)
    elif isinstance(node, list):
        for item in node:
            yield from _collect_target_exprs(item)


def test_expected_alert_rules_present() -> None:
    names = {name for name, _expr in _load_alert_rules()}
    missing = _EXPECTED_RULES - names
    assert not missing, f"alerts.yml is missing rules: {sorted(missing)}"


def test_alert_exprs_reference_registered_metrics() -> None:
    rules = _load_alert_rules()
    assert rules, "alerts.yml defines no rules"
    known = _registry_metric_names()
    failures: list[str] = []
    for name, expr in rules:
        unknown = _referenced_base_metrics(expr) - known
        if unknown:
            failures.append(f"{name}: unknown metrics {sorted(unknown)} in expr {expr!r}")
    assert not failures, "alert exprs reference unregistered metrics:\n" + "\n".join(failures)


def test_absent_alert_exprs_reference_registered_metrics() -> None:
    """absent(...) series checks (WorkerDown/ApiDown) must resolve too.

    These fire on *missing* series, so a typo'd metric name would read
    as a permanent outage (or never fire) rather than a lazy empty
    result; pin them explicitly.
    """
    known = _registry_metric_names()
    absent_refs: set[str] = set()
    for _name, expr in _load_alert_rules():
        if "absent(" in expr:
            absent_refs.update(_referenced_base_metrics(expr))
    assert absent_refs, "expected at least one absent(...) alert expr"
    assert absent_refs <= known, f"absent() metrics not registered: {sorted(absent_refs - known)}"


def test_grafana_dashboard_panels_reference_registered_metrics() -> None:
    dashboard = _load_dashboard()
    panels = dashboard.get("panels")
    assert isinstance(panels, list) and panels, "dashboard must define panels"
    exprs = list(_collect_target_exprs(dashboard))
    assert exprs, "dashboard panels define no target exprs"
    known = _registry_metric_names()
    failures: list[str] = []
    for expr in exprs:
        unknown = _referenced_base_metrics(expr) - known
        if unknown:
            failures.append(f"unknown metrics {sorted(unknown)} in expr {expr!r}")
    assert not failures, "dashboard exprs reference unregistered metrics:\n" + "\n".join(failures)
