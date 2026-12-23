"""The NodeReport history behind the NodeReport fallback (`service/probereports.py`; data-formats §5
"NodeReport fallback"; crds.md "Change plus max age").

- a report's ratio holds from its `reportedAt` until the next report, and at most
  `reportSeconds + 2 x heartbeatSeconds` after it (80 s at the defaults);
- the window's value is the time-weighted mean over the covered part of the window, and only when at
  least half of it is covered: one report of a single failed round does not read as a window of 0;
- stale reports, absent ratios, malformed reports and other resources fill nothing;
- relists and re-reads of one write count once; deletion forgets the node; the history is bounded.
"""

from __future__ import annotations

import pytest

from kubepulse.service.cache import CacheEvent
from kubepulse.service.probereports import (
    FEATURES,
    MAX_PER_NODE,
    RETENTION_SECONDS,
    ProbeReports,
    max_age_seconds,
    parse_report,
)
from probefallback import WINDOW, at, report_event, report_object

END = at(10)
MAX_AGE = max_age_seconds(60, 10)


def reports(*events: CacheEvent) -> ProbeReports:
    history = ProbeReports(max_age_seconds=MAX_AGE)
    for event in events:
        history.on_cache_event(event)
    return history


def dns(history: ProbeReports, end: float = END) -> dict[str, float]:
    return history.window_values(end, WINDOW)["probe_dns_success"]


def test_the_max_age_follows_the_agents_write_rule() -> None:
    # crds.md: a quiet report is rewritten every reportSeconds, checked every heartbeatSeconds.
    assert max_age_seconds(60, 10) == 80.0
    assert max_age_seconds(120, 30) == 180.0
    with pytest.raises(ValueError, match="above 0"):
        ProbeReports(max_age_seconds=0)


def test_a_failing_probe_reported_every_minute_fills_the_whole_window_with_0() -> None:
    # S5: dnsSuccess 0 from the first failed round on, rewritten every reportSeconds.
    history = reports(*(report_event(report_object("worker-1", END - s, dns=0.0)) for s in (125, 65, 5)))
    assert dns(history) == {"worker-1": 0.0}


def test_one_failed_round_among_good_ones_is_not_a_window_of_0() -> None:
    """The 2026-12-19 lesson (data-formats §5 `probe_*_success`): a single timed-out lookup is
    written at once (a move over 0.2) and the next good round is written a heartbeat later."""
    history = reports(
        report_event(report_object("worker-1", END - 100, dns=1.0)),
        report_event(report_object("worker-1", END - 30, dns=0.0)),
        report_event(report_object("worker-1", END - 20, dns=1.0)),
    )
    # 30 s at 1, 10 s at 0, 20 s at 1 over the 60 s window.
    assert dns(history) == {"worker-1": pytest.approx(50 / 60, abs=1e-6)}
    assert dns(history)["worker-1"] >= 0.5  # the rule `probe_* < 0.5` stays quiet


def test_a_stale_report_fills_nothing() -> None:
    # Written 150 s before the window's end: it stands for 80 s, until 70 s before the end.
    assert dns(reports(report_event(report_object("worker-1", END - 150, dns=0.0)))) == {}
    # It reaches 10 s into the window: less than half of it.
    assert dns(reports(report_event(report_object("worker-1", END - 130, dns=0.0)))) == {}
    # It reaches 40 s into the window: more than half, so its value stands for the covered part.
    assert dns(reports(report_event(report_object("worker-1", END - 100, dns=0.0)))) == {"worker-1": 0.0}


def test_a_report_written_after_the_window_does_not_reach_back_into_it() -> None:
    history = reports(
        report_event(report_object("worker-1", END - 70, dns=1.0)),
        report_event(report_object("worker-1", END + 3, dns=0.0)),  # the window is scored at END + 5
    )
    assert dns(history) == {"worker-1": 1.0}
    # The next window: 3 s still at 1, then 57 s at 0.
    assert dns(history, END + WINDOW) == {"worker-1": pytest.approx(3 / 60, abs=1e-6)}


def test_an_absent_or_malformed_ratio_covers_nothing() -> None:
    history = reports(
        report_event(report_object("worker-1", END - 50, dns=0.0)),  # no large-payload ratio (no peers)
        report_event(report_object("worker-2", END - 50, dns=True, large=1.5, cross=0.25)),  # type: ignore[arg-type]
    )
    values = history.window_values(END, WINDOW)
    assert set(values) == set(FEATURES)
    assert values["probe_dns_success"] == {"worker-1": 0.0}
    assert values["probe_large_payload_success"] == {}
    assert values["probe_cross_node_success"] == {"worker-2": 0.25}


def test_a_ratio_that_disappears_ends_the_previous_value() -> None:
    # The local canary could not be scraped: the agent omits the ratio (crds.md "Missing sections").
    history = reports(
        report_event(report_object("worker-1", END - 70, dns=0.0)),
        report_event(report_object("worker-1", END - 40, cross=1.0)),
    )
    assert dns(history) == {}  # 20 s of the window covered


def test_a_report_without_a_usable_reported_at_is_ignored_and_counted() -> None:
    history = reports(
        report_event(report_object("worker-1", 0, dns=0.0, raw_reported_at="yesterday")),
        report_event(report_object("worker-2", 0, dns=0.0, raw_reported_at="2026-12-16T10:09:00")),  # no zone
        report_event({"metadata": {"name": "worker-3"}}),  # no status yet
    )
    assert history.malformed == 3
    assert history.nodes() == []
    assert parse_report({"metadata": {"name": "x"}, "status": "bogus"}) is None


def test_relists_count_once_and_a_later_read_of_one_write_replaces_it() -> None:
    first = report_object("worker-1", END - 50, dns=1.0)
    history = reports(report_event(first, initial=True), report_event(first, initial=True))
    assert dns(history) == {"worker-1": 1.0}
    history.on_cache_event(report_event(report_object("worker-1", END - 50, dns=0.0)))
    assert dns(history) == {"worker-1": 0.0}


def test_reports_seen_out_of_order_are_kept_in_time_order() -> None:
    history = reports(
        report_event(report_object("worker-1", END - 20, dns=1.0)),
        report_event(report_object("worker-1", END - 70, dns=0.0)),
    )
    assert dns(history) == {"worker-1": pytest.approx(20 / 60, abs=1e-6)}


def test_a_deleted_report_forgets_its_node_and_other_resources_are_ignored() -> None:
    obj = report_object("worker-1", END - 10, dns=0.0)
    history = reports(report_event(obj), report_event(report_object("worker-2", END - 10, dns=0.0)))
    history.on_cache_event(report_event(obj, type="DELETED"))
    assert history.nodes() == ["worker-2"]
    history.on_cache_event(
        CacheEvent("ADDED", "nodes", "/Node//worker-3", {"metadata": {"name": "worker-3"}})
    )
    history.on_cache_event(
        CacheEvent(
            "ADDED", "nodefacts", "x", {**report_object("worker-4", END, dns=0.0), "kind": "NodeFacts"}
        )
    )
    assert history.nodes() == ["worker-2"]


def test_the_history_is_bounded_per_node() -> None:
    history = ProbeReports(max_age_seconds=MAX_AGE)
    for i in range(MAX_PER_NODE + 40):  # one every second: the count bound applies first
        history.on_cache_event(report_event(report_object("worker-1", END - 200 + i, dns=1.0)))
    assert len(history._reports["worker-1"][0]) == MAX_PER_NODE
    for i in range(5):  # one every 10 minutes: the age bound applies
        history.on_cache_event(report_event(report_object("worker-2", END + i * 600, dns=1.0)))
    times = history._reports["worker-2"][0]
    assert times[-1] - times[0] <= RETENTION_SECONDS
    assert len(times) == 2
