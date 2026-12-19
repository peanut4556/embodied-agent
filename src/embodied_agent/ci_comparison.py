"""Compare validated core test reports; timing changes are advisory observations."""

import argparse
import hashlib
import html
import json
import math
from collections import Counter
from decimal import Decimal
from itertools import chain, pairwise
from pathlib import Path
from statistics import median

from embodied_agent.ci_artifact_io import read_artifact
from embodied_agent.ci_report_validation import validate_report
from embodied_agent.recovery_json import parse_recovery_json


def load_report(path):
    raw = read_artifact(path)
    report = parse_recovery_json(raw.decode("utf-8"))
    if not isinstance(report, dict):
        raise TypeError("test report object required")
    validate_report(report)
    return report, hashlib.sha256(raw).hexdigest()


def outcomes(report):
    result = {row["test"]: "passed" for row in report["test_timings"]}
    # Priority is explicit; it is not a chronological reconstruction.
    for field, state in (
        ("expected_failures", "expected_failure"),
        ("skipped", "skipped"),
        ("unexpected_successes", "unexpected_success"),
        ("failures", "failure"),
        ("errors", "error"),
    ):
        for row in report[field]:
            identity = row.get("parent_test", row["test"]) if isinstance(row, dict) else row
            if not isinstance(identity, str) or not identity:
                raise ValueError("invalid parent test identity")
            result[identity] = state
    return result


def validate_thresholds(min_increase_s, min_ratio):
    for value in (min_increase_s, min_ratio):
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("comparison thresholds must be finite positive numbers")
    if min_ratio <= 1:
        raise ValueError("min_ratio must exceed one")


def timing_eligibility(histories, current, timing_maps, current_times):
    identities = set(current).union(*(set(row) for row in histories))
    eligible, excluded = [], []
    for identity in sorted(identities):
        states = [row.get(identity) for row in histories]
        latest = current.get(identity)
        reason = None
        if latest is None or any(state is None for state in states):
            reason = "not_present_in_all_runs"
        elif len(set(states)) != 1:
            reason = "unstable_baseline_outcomes"
        elif latest != "passed" or states[0] != "passed":
            reason = "nonpassing_outcome"
        elif identity not in current_times or any(identity not in row for row in timing_maps):
            reason = "missing_top_level_timing"
        if reason:
            excluded.append(
                {
                    "test": identity,
                    "reason": reason,
                    "baseline_outcomes": states,
                    "current_outcome": latest,
                }
            )
        else:
            eligible.append(identity)
    return eligible, excluded


def membership_transitions(runs):
    transitions = []
    for index, (previous, following) in enumerate(pairwise(runs), 1):
        added = sorted(following.keys() - previous.keys())
        removed = sorted(previous.keys() - following.keys())
        changes = [
            {"test": identity, "before": previous[identity], "after": following[identity]}
            for identity in sorted(previous.keys() & following.keys())
            if previous[identity] != following[identity]
        ]
        transitions.append(
            {
                "from_run": f"B{index}",
                "to_run": "current" if index == len(runs) - 1 else f"B{index + 1}",
                "outcome_changes": changes,
                "appeared": added,
                "disappeared": removed,
            }
        )
    return transitions


def failure_events(report):
    events = {}
    for category in ("failures", "errors"):
        for event in report[category]:
            identity = event.get("parent_test", event["test"])
            events.setdefault(identity, []).append((category, event["test"], event["traceback"]))
    return events


def traceback_counts(events):
    return Counter((parent, *event) for parent, rows in events.items() for event in rows)


def traceback_event_balance(previous, current, seen):
    arrivals = current.keys() - previous.keys()
    increases = decreases = 0
    for key in previous.keys() & current.keys():
        delta = current[key] - previous[key]
        increases += max(delta, 0)
        decreases += max(-delta, 0)
    return {
        "previous_events": previous.total(),
        "current_events": current.total(),
        "first_seen_events": sum(current[key] for key in arrivals if key not in seen),
        "returning_events": sum(current[key] for key in arrivals if key in seen),
        "departed_events": sum(previous[key] for key in previous.keys() - current.keys()),
        "continuing_increase": increases,
        "continuing_decrease": decreases,
        "net_change": current.total() - previous.total(),
    }


def traceback_counts_by_parent(counts):
    grouped = {}
    for key, count in counts.items():
        parent = key[0]
        grouped.setdefault(parent, Counter())[key] = count
    return grouped


def module_traceback_balances(previous, current, seen):
    totals = {}
    parents = {}
    for parent in sorted(previous.keys() | current.keys()):
        balance = traceback_event_balance(
            previous.get(parent, Counter()), current.get(parent, Counter()), seen
        )
        balance["added_events"] = (
            balance["first_seen_events"]
            + balance["returning_events"]
            + balance["continuing_increase"]
        )
        balance["removed_events"] = balance["departed_events"] + balance["continuing_decrease"]
        module = module_name(parent)
        totals.setdefault(module, Counter()).update(balance)
        parents.setdefault(module, []).append({"parent_test": parent, **balance})
    rows = []
    for module, total in totals.items():
        contributors = sorted(
            parents[module], key=lambda row: -(row["added_events"] + row["removed_events"])
        )
        rows.append({"module": module, **total, "parent_balances": contributors})
    return sorted(
        rows, key=lambda row: (-(row["added_events"] + row["removed_events"]), row["module"])
    )


def continuing_traceback_changes(previous, current):
    changes = []
    for key in previous.keys() & current.keys():
        delta = current[key] - previous[key]
        if delta:
            parent, category, test, trace = key
            changes.append(
                {
                    "parent_test": parent,
                    "test": test,
                    "category": category,
                    "traceback_sha256": traceback_digest(trace),
                    "previous_count": previous[key],
                    "current_count": current[key],
                    "delta": delta,
                }
            )
    return sorted(
        changes,
        key=lambda row: (
            row["delta"] < 0,
            -abs(row["delta"]),
            row["parent_test"],
            row["test"],
            row["category"],
            row["traceback_sha256"],
        ),
    )


def current_traceback_arrivals(events, previous, current):
    counts = {key: current[key] for key in current.keys() - previous.keys()}
    last_seen = {}
    for index, baseline in enumerate(events[:-2], start=1):
        for parent, rows in baseline.items():
            for event in rows:
                key = (parent, *event)
                if key in counts:
                    last_seen[key] = f"B{index}"
    arrivals = []
    for key, count in counts.items():
        parent, category, test, trace = key
        arrivals.append(
            {
                "parent_test": parent,
                "test": test,
                "category": category,
                "traceback_sha256": traceback_digest(trace),
                "current_count": count,
                "last_baseline_run": last_seen.get(key),
            }
        )
    return sorted(
        arrivals,
        key=lambda row: (
            row["last_baseline_run"] is not None,
            -row["current_count"],
            row["parent_test"],
            row["test"],
            row["category"],
            row["traceback_sha256"],
        ),
    )


def traceback_departures(previous, current, report, states, skips, successes, negatives):
    timed = {row["test"] for row in report["test_timings"]}
    departed = []
    for event in previous.keys() - current.keys():
        parent, category, test, trace = event
        count = previous[event]
        key = (parent, test)
        departed.append(
            {
                "parent_test": parent,
                "test": test,
                "category": category,
                "traceback_sha256": traceback_digest(trace),
                "previous_count": count,
                "current_parent_outcome": states.get(parent),
                "parent_timed": parent in timed,
                "current_subtest_success_count": None
                if successes is None
                else successes.get(key, 0),
                "current_skip_count": sum(skips.get(key, {}).values()),
                "current_failure_count": negatives[parent, test, "failures"],
                "current_error_count": negatives[parent, test, "errors"],
            }
        )
    return sorted(
        departed,
        key=lambda row: (
            -row["previous_count"],
            row["parent_test"],
            row["test"],
            row["category"],
            row["traceback_sha256"],
        ),
    )


def traceback_digest(trace):
    return hashlib.sha256(trace.encode("utf-8", errors="surrogatepass")).hexdigest()


def summarize_failure_events(events):
    return {
        identity: {
            "count": len(rows),
            "sha256": hashlib.sha256(
                json.dumps(sorted(rows), separators=(",", ":")).encode()
            ).hexdigest(),
        }
        for identity, rows in events.items()
    }


def failure_evidence(report):
    return summarize_failure_events(failure_events(report))


def event_delta(counts):
    return [
        {
            "category": category,
            "test": test,
            "traceback_sha256": traceback_digest(trace),
            "count": count,
        }
        for (category, test, trace), count in sorted(counts.items())
    ]


def changed_events(previous, current):
    old, new = Counter(previous), Counter(current)
    return {"added_events": event_delta(new - old), "removed_events": event_delta(old - new)}


def skip_records(report):
    return Counter(
        (row.get("parent_test", row["test"]), row["test"], row["reason"])
        for row in report["skipped"]
    )


def skip_delta(counts):
    return [
        {"parent_test": parent, "test": test, "reason": reason, "count": count}
        for (parent, test, reason), count in sorted(counts.items())
    ]


def skip_histories(skips):
    histories = []
    for records in skips:
        grouped = {}
        for (parent, test, reason), count in records.items():
            grouped.setdefault((parent, test), {})[reason] = count
        histories.append(grouped)

    return histories


def skip_spans(histories, current):
    streaks = []
    for identity, reasons in histories[current].items():
        start = current
        reason_changes = 0
        while start > 0 and identity in histories[start - 1]:
            reason_changes += (
                histories[start - 1][identity].keys() != histories[start][identity].keys()
            )
            start -= 1
        streaks.append(
            {
                "parent_test": identity[0],
                "test": identity[1],
                "observed_runs": current - start + 1,
                "first_run": "current" if start == len(histories) - 1 else f"B{start + 1}",
                "reason_changes": reason_changes,
                "current_reasons": dict(sorted(reasons.items())),
            }
        )
    return sorted(streaks, key=lambda row: (-row["observed_runs"], row["parent_test"], row["test"]))


def current_skip_streaks(skips):
    return skip_spans(skip_histories(skips), len(skips) - 1)


def skip_evidence(skips, successes, failures, errors, timed_parent, whole_case):
    if skips or successes or failures or errors:
        observed = [
            label
            for count, label in (
                (skips, "skip"),
                (successes, "success"),
                (failures, "failure"),
                (errors, "error"),
            )
            if count
        ]
        return "+".join(observed)
    if not timed_parent:
        return "parent_not_timed"
    if whole_case:
        return "see_parent_outcome"
    return "success_data_unavailable" if successes is None else "no_matching_event"


def negative_event_counts(events_by_parent):
    return Counter(
        (parent, test, category)
        for parent, events in events_by_parent.items()
        for category, test, _ in events
    )


def success_event_counts(report):
    if "successful_subtests" not in report:
        return None
    return {
        (row["parent_test"], row["test"]): row["count"] for row in report["successful_subtests"]
    }


def skip_streak_results(histories, current_states, current_report, negatives, successes):
    previous = len(histories) - 2
    timed = {row["test"] for row in current_report["test_timings"]}
    active = skip_spans(histories, previous + 1)
    ended = []
    for span in skip_spans(histories, previous):
        if (span["parent_test"], span["test"]) not in histories[-1]:
            span["last_reasons"] = span.pop("current_reasons")
            span["last_skip_run"] = f"B{previous + 1}"
            ended.append(span)

    for span in chain(active, ended):
        parent, test = span["parent_test"], span["test"]
        skips = sum(span.get("current_reasons", {}).values())
        passed = None if successes is None else successes.get((parent, test), 0)
        failures = negatives[parent, test, "failures"]
        errors = negatives[parent, test, "errors"]
        span.update(
            current_skip_count=skips,
            parent_timing_recorded=parent in timed,
            current_parent_outcome=current_states.get(parent),
            current_subtest_success_count=passed,
            current_failure_count=failures,
            current_error_count=errors,
            current_evidence=skip_evidence(
                skips, passed, failures, errors, parent in timed, parent == test
            ),
        )
    return active, ended


def subtest_window_evidence(rows):
    return {
        "first_run": rows[0]["run"],
        "last_run": rows[-1]["run"],
        "runs": len(rows),
        "observed_successes": sum(item["successes"] or 0 for item in rows),
        "unknown_success_runs": sum(item["successes"] is None for item in rows),
        "skips": sum(item["skips"] for item in rows),
        "failures": sum(item["failures"] for item in rows),
        "errors": sum(item["errors"] for item in rows),
        "untimed_parent_runs": sum(not item["parent_timed"] for item in rows),
    }


def traceback_histories(rows):
    summaries = {}
    last_seen = {}
    for index, row in enumerate(rows):
        for event in row["failure_events"]:
            key = (event["category"], event["traceback_sha256"])
            if key not in summaries:
                earlier = rows[:index]
                preceding = subtest_window_evidence(earlier) if earlier else None
                if preceding:
                    preceding["last_observed_success_run"] = next(
                        (item["run"] for item in reversed(earlier) if item["successes"]), None
                    )
                summaries[key] = {
                    "first_observed_run": row["run"],
                    "preceding_evidence": preceding,
                    "category": key[0],
                    "traceback_sha256": key[1],
                    "total_events": 0,
                    "observed_runs": 0,
                    "spans": [],
                    "gaps": [],
                }
            summary = summaries[key]
            prior = last_seen.get(key)
            if prior is not None and prior + 1 < index:
                gap = rows[prior + 1 : index]
                summary["gaps"].append(
                    {
                        "previous_observation": rows[prior]["run"],
                        "next_observation": row["run"],
                        **subtest_window_evidence(gap),
                    }
                )
            if prior is None or prior + 1 < index:
                summary["spans"].append(
                    {"first_run": row["run"], "last_run": row["run"], "runs": 0}
                )
            span = summary["spans"][-1]
            span["last_run"] = row["run"]
            span["runs"] += 1
            summary["observed_runs"] += 1
            summary["total_events"] += event["count"]
            last_seen[key] = index
    for key, summary in summaries.items():
        last = last_seen[key]
        following = rows[last + 1 :]
        summary["last_observed_run"] = rows[last]["run"]
        summary["observed_in_current"] = not following
        summary["following_evidence"] = subtest_window_evidence(following) if following else None
    return sorted(
        summaries.values(),
        key=lambda item: (
            -len(item["spans"]),
            -item["observed_runs"],
            item["category"],
            item["traceback_sha256"],
        ),
    )


def subtest_recurrences(events, successes, skips):
    """Find successive failed runs separated by at least one run without a matching failure."""
    last_failure = {}
    episodes = []
    for index, parents in enumerate(events):
        failed = {}
        for parent, records in parents.items():
            for category, test, trace in records:
                if test != parent:
                    failed.setdefault((parent, test), set()).add((category, trace))
        for key, traces in failed.items():
            previous = last_failure.get(key)
            last_failure[key] = (index, traces)
            if previous is None or previous[0] == index - 1:
                continue
            start, prior_traces = previous
            passing, skipped, unknown, missing = [], [], [], []
            for position in range(start + 1, index):
                label = f"B{position + 1}"
                counts = successes[position]
                if key in skips[position]:
                    skipped.append(label)
                elif counts is None:
                    unknown.append(label)
                elif key in counts:
                    passing.append(label)
                else:
                    missing.append(label)
            episodes.append(
                {
                    "parent_test": key[0],
                    "test": key[1],
                    "previous_failure_run": f"B{start + 1}",
                    "failure_run": "current" if index == len(events) - 1 else f"B{index + 1}",
                    "passing_runs": passing,
                    "skipped_runs": skipped,
                    "unknown_success_runs": unknown,
                    "no_matching_event_runs": missing,
                    "shared_tracebacks": len(prior_traces & traces),
                    "all_intervening_runs_passed": len(passing) == index - start - 1,
                }
            )
    return sorted(
        episodes,
        key=lambda item: (
            not item["all_intervening_runs_passed"],
            item["failure_run"] != "current",
            -len(item["passing_runs"]),
            item["parent_test"],
            item["test"],
        ),
    )


def run_history(reports, states, trace_subtest=None):
    transitions = membership_transitions(states)
    skips = [skip_records(report) for report in reports]
    histories = skip_histories(skips)
    for interval, (previous, following) in zip(transitions, pairwise(skips), strict=True):
        interval["skip_changes"] = {
            "added": skip_delta(following - previous),
            "removed": skip_delta(previous - following),
        }
    events = [failure_events(report) for report in reports]
    negative_counts = [negative_event_counts(rows) for rows in events]
    success_counts = [success_event_counts(report) for report in reports]
    for interval, (old_skips, new_skips), (old, new), (old_pass, new_pass) in zip(
        transitions,
        pairwise(histories),
        pairwise(negative_counts),
        pairwise(success_counts),
        strict=True,
    ):
        changes = []
        success_changes = []
        continuing = sorted(old_skips.keys() & new_skips.keys())
        comparable = old_pass is not None and new_pass is not None
        for parent, test in continuing:
            if comparable:
                prior = old_pass.get((parent, test), 0)
                latest = new_pass.get((parent, test), 0)
                if prior != latest:
                    success_changes.append(
                        {
                            "parent_test": parent,
                            "test": test,
                            "previous_successes": prior,
                            "current_successes": latest,
                        }
                    )
            before = [old[parent, test, category] for category in ("failures", "errors")]
            after = [new[parent, test, category] for category in ("failures", "errors")]
            if before != after:
                changes.append(
                    {
                        "parent_test": parent,
                        "test": test,
                        "previous_failures": before[0],
                        "current_failures": after[0],
                        "previous_errors": before[1],
                        "current_errors": after[1],
                    }
                )
        interval["continuing_skip_failure_changes"] = changes
        interval["continuing_skip_success_changes"] = success_changes
        interval["continuing_skip_success_uncompared"] = 0 if comparable else len(continuing)
    evidence = [summarize_failure_events(rows) for rows in events]
    for interval, (before, after), (old_rows, new_rows) in zip(
        transitions, pairwise(evidence), pairwise(events), strict=True
    ):
        recurring = before.keys() & after.keys()
        interval["recurring_failure_count"] = len(recurring)
        changes = []
        for identity in sorted(recurring):
            if before[identity] == after[identity]:
                continue
            changes.append(
                {
                    "test": identity,
                    "before": before[identity],
                    "after": after[identity],
                    **changed_events(old_rows[identity], new_rows[identity]),
                }
            )
        interval["failure_evidence_changes"] = changes
    current = len(states) - 1
    active = []
    relapses = []
    recovered = []
    for identity in evidence[current]:
        row = observed_failure_span(identity, current, evidence, states)
        row.update(
            current_outcome=states[current][identity], current_evidence=evidence[current][identity]
        )
        active.append(row)
        previous = current - 1
        while previous >= 0 and states[previous].get(identity) == "passed":
            previous -= 1
        passed_runs = current - previous - 1
        if passed_runs and previous >= 0 and identity in evidence[previous]:
            prior = evidence[previous][identity]
            latest = evidence[current][identity]
            relapses.append(
                {
                    "test": identity,
                    "previous_failure_run": f"B{previous + 1}",
                    "passing_runs": passed_runs,
                    "previous_outcome": states[previous][identity],
                    "current_outcome": states[current][identity],
                    "previous_evidence": prior,
                    "current_evidence": latest,
                    "same_evidence": prior == latest,
                    **changed_events(events[previous][identity], events[current][identity]),
                }
            )

    for identity, last_evidence in evidence[current - 1].items():
        if states[current].get(identity) == "passed":
            row = observed_failure_span(identity, current - 1, evidence, states)
            row.update(
                last_failed_run=f"B{current}",
                last_failed_outcome=states[current - 1][identity],
                last_evidence=last_evidence,
            )
            recovered.append(row)
    for rows in (active, recovered):
        rows.sort(key=lambda row: (-row["observed_runs"], row["test"]))
    active_skips, ended_skips = skip_streak_results(
        histories, states[-1], reports[-1], negative_counts[-1], success_counts[-1]
    )
    counts_by_run = [traceback_counts(rows) for rows in events]
    previous_parents = traceback_counts_by_parent(counts_by_run[0])
    seen = set(counts_by_run[0])
    for interval, (previous, latest) in zip(transitions, pairwise(counts_by_run), strict=True):
        interval["traceback_event_balance"] = traceback_event_balance(previous, latest, seen)
        current_parents = traceback_counts_by_parent(latest)
        interval["module_traceback_balances"] = module_traceback_balances(
            previous_parents, current_parents, seen
        )
        previous_parents = current_parents
        seen.update(latest)
    prior_counts, latest_counts = counts_by_run[-2:]
    result = {
        "membership_transitions": transitions,
        "subtest_recurrences": subtest_recurrences(events, success_counts, histories),
        "current_traceback_arrivals": current_traceback_arrivals(
            events, prior_counts, latest_counts
        ),
        "continuing_traceback_count_changes": continuing_traceback_changes(
            prior_counts, latest_counts
        ),
        "current_traceback_departures": traceback_departures(
            prior_counts,
            latest_counts,
            reports[-1],
            states[-1],
            histories[-1],
            success_counts[-1],
            negative_counts[-1],
        ),
        "current_failure_streaks": active,
        "current_recoveries": recovered,
        "current_skip_streaks": active_skips,
        "ended_skip_streaks": ended_skips,
        "current_relapses": sorted(relapses, key=lambda row: row["test"]),
    }
    if trace_subtest is not None:
        parent, test = trace_subtest
        rows = []
        changes = []
        previous_events = Counter()
        for index, report in enumerate(reports):
            reasons = histories[index].get((parent, test), {})
            passed = success_counts[index]
            run = "current" if index == current else f"B{index + 1}"
            matching = Counter(event for event in events[index].get(parent, ()) if event[1] == test)
            if index and previous_events != matching:
                changes.append(
                    {
                        "from_run": rows[-1]["run"],
                        "to_run": run,
                        "added_events": event_delta(matching - previous_events),
                        "removed_events": event_delta(previous_events - matching),
                    }
                )
            previous_events = matching
            rows.append(
                {
                    "run": run,
                    "failure_events": event_delta(matching),
                    "parent_timed": any(row["test"] == parent for row in report["test_timings"]),
                    "parent_outcome": states[index].get(parent),
                    "skip_reasons": reasons,
                    "skips": sum(reasons.values()),
                    "successes": None if passed is None else passed.get((parent, test), 0),
                    "failures": negative_counts[index][parent, test, "failures"],
                    "errors": negative_counts[index][parent, test, "errors"],
                }
            )
        result["subtest_history"] = {
            "parent_test": parent,
            "test": test,
            "runs": rows,
            "failure_event_changes": changes,
            "traceback_histories": traceback_histories(rows),
        }
    return result


def observed_failure_span(identity, end, evidence, states):
    start = end
    changes = 0
    while start > 0 and identity in evidence[start - 1]:
        changes += evidence[start - 1][identity] != evidence[start][identity]
        start -= 1
    return {
        "test": identity,
        "observed_runs": end - start + 1,
        "first_run": "current" if start == len(states) - 1 else f"B{start + 1}",
        "preceding_outcome": states[start - 1].get(identity, "absent") if start else None,
        "evidence_changes": changes,
    }


def module_name(identity):
    parts = identity.rsplit(".", 2)
    return parts[0] if len(parts) == 3 else "(unclassified)"


def module_coverage(eligible, excluded):
    groups = {}

    def group(identity):
        name = module_name(identity)
        return groups.setdefault(
            name, {"module": name, "eligible": 0, "excluded": 0, "reasons": {}}
        )

    for identity in eligible:
        group(identity)["eligible"] += 1
    for entry in excluded:
        row = group(entry["test"])
        row["excluded"] += 1
        reason = entry["reason"]
        row["reasons"][reason] = row["reasons"].get(reason, 0) + 1
    return sorted(groups.values(), key=lambda row: (-row["excluded"], row["module"]))


def module_timings(eligible, baselines, current, min_increase_s, min_ratio):
    groups = {}
    for identity in eligible:
        groups.setdefault(module_name(identity), []).append(identity)
    rows = []
    for module, ids in groups.items():
        totals = [sum(Decimal(str(times[i])) for i in ids) for times in baselines]
        baseline = median(totals)
        latest = sum(Decimal(str(current[i])) for i in ids)
        delta = latest - baseline
        row = {
            "module": module,
            "eligible_tests": len(ids),
            "baseline_median_s": float(baseline),
            "baseline_min_s": float(min(totals)),
            "baseline_max_s": float(max(totals)),
            "at_least_as_slow_baselines": [
                i for i, total in enumerate(totals, 1) if total >= latest
            ],
            "current_s": float(latest),
            "change_s": float(delta),
            "flagged": delta >= Decimal(str(min_increase_s))
            and latest >= baseline * Decimal(str(min_ratio)),
        }
        if not all(
            math.isfinite(row[field])
            for field in ("baseline_max_s", "baseline_median_s", "current_s", "change_s")
        ):
            raise ValueError("module timing total exceeds supported range")
        if row["flagged"]:
            # Use the same middle run(s) that yielded the module median.
            order = sorted(range(len(totals)), key=totals.__getitem__)
            middle = order[(len(order) - 1) // 2 : len(order) // 2 + 1]
            row["reference_baselines"] = [index + 1 for index in middle]
            contributors = []
            for identity in ids:
                reference = sum(Decimal(str(baselines[index][identity])) for index in middle) / len(
                    middle
                )
                observed = Decimal(str(current[identity]))
                contributors.append(
                    {
                        "test": identity,
                        "reference_s": float(reference),
                        "current_s": float(observed),
                        "change_s": float(observed - reference),
                    }
                )
            row["contributors"] = sorted(
                contributors, key=lambda item: (-item["change_s"], item["test"])
            )
        rows.append(row)
    return sorted(rows, key=lambda row: (-row["change_s"], row["module"]))


def compare(baseline, current, *, min_increase_s=0.05, min_ratio=2.0, trace_subtest=None):
    validate_thresholds(min_increase_s, min_ratio)
    old, old_hash = load_report(baseline)
    new, new_hash = load_report(current)
    before, after = outcomes(old), outcomes(new)
    common = sorted(before.keys() & after.keys())
    old_times = {row["test"]: row["duration_s"] for row in old["test_timings"]}
    new_times = {row["test"]: row["duration_s"] for row in new["test_timings"]}
    slower = []
    eligible, excluded = timing_eligibility([before], after, [old_times], new_times)
    for identity in eligible:
        previous, latest = old_times[identity], new_times[identity]
        increase = latest - previous
        if increase >= min_increase_s and latest >= previous * min_ratio:
            ratio = latest / previous if previous else None
            if ratio is not None and not math.isfinite(ratio):
                ratio = None
            slower.append(
                {
                    "test": identity,
                    "baseline_s": previous,
                    "current_s": latest,
                    "increase_s": increase,
                    "ratio": ratio,
                }
            )
    slower.sort(key=lambda row: (-row["increase_s"], row["test"]))
    return {
        "schema": 1,
        "comparison_complete": True,
        "baseline_sha256": old_hash,
        "current_sha256": new_hash,
        "baseline_successful": old["successful"],
        "current_successful": new["successful"],
        "added": sorted(after.keys() - before.keys()),
        "removed": sorted(before.keys() - after.keys()),
        "outcome_changes": [
            {"test": identity, "before": before[identity], "after": after[identity]}
            for identity in common
            if before[identity] != after[identity]
        ],
        "policy_before": old["policy"]["issues"],
        "policy_after": new["policy"]["issues"],
        "slower_tests": slower,
        "module_timings": module_timings(
            eligible, [old_times], new_times, min_increase_s, min_ratio
        ),
        "timing_eligible_count": len(eligible),
        "timing_exclusions": excluded,
        "module_coverage": module_coverage(eligible, excluded),
        **run_history([old, new], [before, after], trace_subtest),
        "thresholds": {"min_increase_s": min_increase_s, "min_ratio": min_ratio},
        "timing_scope": "Single-run observations; not a statistical performance regression verdict.",
    }


def compare_many(baselines, current, *, min_increase_s=0.05, min_ratio=2.0, trace_subtest=None):
    validate_thresholds(min_increase_s, min_ratio)
    if not 3 <= len(baselines) <= 20:
        raise ValueError("multi-run comparison requires 3 to 20 baselines")
    loaded = [load_report(path) for path in baselines]
    hashes = [sha for _, sha in loaded]
    if len(set(hashes)) != len(hashes):
        raise ValueError("duplicate baseline contents do not provide additional observations")
    new, current_hash = load_report(current)
    if current_hash in hashes:
        raise ValueError("current report must not also be a baseline")
    histories = [outcomes(report) for report, _ in loaded]
    after = outcomes(new)
    union = set().union(*(set(row) for row in histories))
    common = set.intersection(*(set(row) for row in histories))
    unstable = []
    changes = []
    for identity in sorted(common):
        states = sorted({row[identity] for row in histories})
        if len(states) != 1:
            unstable.append({"test": identity, "baseline_outcomes": states})
        else:
            if identity in after and after[identity] != states[0]:
                changes.append({"test": identity, "before": states[0], "after": after[identity]})
    timing_maps = [
        {row["test"]: row["duration_s"] for row in report["test_timings"]} for report, _ in loaded
    ]
    latest_times = {row["test"]: row["duration_s"] for row in new["test_timings"]}
    slower = []
    eligible, excluded = timing_eligibility(histories, after, timing_maps, latest_times)
    for identity in eligible:
        values = [row[identity] for row in timing_maps]
        center, latest = (
            float(median([Decimal(str(value)) for value in values])),
            latest_times[identity],
        )
        if latest - center >= min_increase_s and latest >= center * min_ratio:
            slower.append(
                {
                    "test": identity,
                    "baseline_median_s": center,
                    "baseline_min_s": min(values),
                    "baseline_max_s": max(values),
                    "current_s": latest,
                    "increase_s": latest - center,
                }
            )
    slower.sort(key=lambda row: (-row["increase_s"], row["test"]))
    return {
        "schema": 1,
        "comparison_complete": True,
        "mode": "multiple_baselines",
        "baseline_count": len(loaded),
        "baseline_sha256": hashes,
        "current_sha256": current_hash,
        "current_successful": new["successful"],
        "baseline_successful": [report["successful"] for report, _ in loaded],
        "added": sorted(set(after) - union),
        "removed": sorted(common - set(after)),
        "baseline_membership_changes": sorted(union - common),
        "unstable_baseline_outcomes": unstable,
        "outcome_changes": changes,
        "slower_tests": slower,
        "module_timings": module_timings(
            eligible, timing_maps, latest_times, min_increase_s, min_ratio
        ),
        "timing_eligible_count": len(eligible),
        "timing_exclusions": excluded,
        **run_history([*(report for report, _ in loaded), new], [*histories, after], trace_subtest),
        "module_coverage": module_coverage(eligible, excluded),
        "thresholds": {"min_increase_s": min_increase_s, "min_ratio": min_ratio},
        "timing_scope": "Median of supplied runs; no environment equivalence or statistical regression claim.",
    }


def render_comparison(report):
    """Readable bounded excerpts; the JSON artifact retains the complete lists."""

    def safe(value):
        text = " ".join(str(value).split())
        if len(text) > 300:
            text = text[:300] + "…"
        return html.escape(text).replace("|", "&#124;")

    def event_excerpt(change):
        excerpt = []
        for field, label in (("added_events", "Added"), ("removed_events", "Removed")):
            for event in change.get(field, [])[:3]:
                excerpt.append(
                    f"  - {label} ×{event['count']} {event['category']} <code>{safe(event['test'])}</code> · <code>{event['traceback_sha256'][:12]}</code>"
                )
        return excerpt

    lines = [
        "# Core test comparison",
        "",
        "Current test result: **" + ("PASS" if report["current_successful"] else "FAIL") + "**",
        "",
        "Comparison completion does not mean the current tests passed.",
        "",
        "Timing observations are advisory; baseline environments may differ.",
        "",
        "## Change counts",
        "",
        "| Category | Count |",
        "| --- | ---: |",
    ]
    sections = (
        ("Outcome changes", "outcome_changes"),
        ("Added identities", "added"),
        ("Removed identities", "removed"),
        ("Variable baseline membership", "baseline_membership_changes"),
        ("Unstable baseline outcomes", "unstable_baseline_outcomes"),
        ("Slower tests", "slower_tests"),
        ("Excluded from timing comparison", "timing_exclusions"),
    )
    for label, key in sections:
        lines.append(f"| {label} | {len(report.get(key, []))} |")
    for label, key in sections:
        entries = report.get(key, [])
        if not entries:
            continue
        lines.extend(["", "## " + label, ""])
        for entry in entries[:20]:
            if isinstance(entry, str):
                detail = entry
            elif key == "outcome_changes":
                detail = f"{entry['test']}: {entry['before']} → {entry['after']}"
            elif key == "timing_exclusions":
                detail = entry["test"] + ": " + entry["reason"]
            elif key == "unstable_baseline_outcomes":
                detail = entry["test"] + ": " + ", ".join(entry["baseline_outcomes"])
            else:
                baseline = entry.get("baseline_median_s", entry.get("baseline_s"))
                detail = f"{entry['test']}: {baseline:.6f} s → {entry['current_s']:.6f} s (+{entry['increase_s']:.6f} s)"
            lines.append("- <code>" + safe(detail) + "</code>")
        if len(entries) > 20:
            lines.append(
                f"Only the first 20 of {len(entries)} entries are shown; see comparison.json."
            )
    transitions = report.get("membership_transitions", [])
    if transitions:
        lines.extend(
            [
                "",
                "## Test membership by run",
                "",
                "Baseline numbers follow input order.",
                "",
                "| From | To | Appeared | Disappeared |",
                "| --- | --- | ---: | ---: |",
            ]
        )
        for pair in transitions:
            lines.append(
                f"| {pair['from_run']} | {pair['to_run']} | {len(pair['appeared'])} | {len(pair['disappeared'])} |"
            )
        if all("outcome_changes" in pair for pair in transitions):
            lines.extend(
                [
                    "",
                    "## Outcome changes by run",
                    "",
                    "| From | To | Changed outcomes |",
                    "| --- | --- | ---: |",
                ]
            )
            examples = []
            total = 0
            for pair in transitions:
                changes = pair["outcome_changes"]
                total += len(changes)
                lines.append(f"| {pair['from_run']} | {pair['to_run']} | {len(changes)} |")
                for change in changes[: 20 - len(examples)]:
                    examples.append(
                        f"- {pair['from_run']} → {pair['to_run']} · <code>{safe(change['test'])}</code> · {change['before']} → {change['after']}"
                    )
            if examples:
                lines.extend(
                    [
                        "",
                        f"Showing {len(examples)} of {total} changes in input order.",
                        "",
                        *examples,
                    ]
                )
        varying = [
            row for row in report["timing_exclusions"] if row["reason"] == "not_present_in_all_runs"
        ]
        if varying:
            lines.extend(
                [
                    "",
                    f"Showing {min(len(varying), 20)} of {len(varying)} identities with membership changes.",
                    "",
                    "| Identity | Present in baselines | Current |",
                    "| --- | --- | --- |",
                ]
            )
            for item in varying[:20]:
                present = [
                    f"B{i}"
                    for i, state in enumerate(item["baseline_outcomes"], 1)
                    if state is not None
                ]
                current_state = item["current_outcome"] or "absent"
                lines.append(
                    f"| <code>{safe(item['test'])}</code> | {', '.join(present) or 'none'} | {safe(current_state)} |"
                )
    streaks = report.get("current_failure_streaks", [])
    if streaks:
        lines.extend(
            [
                "",
                "## Current consecutive failures",
                "",
                f"Showing {min(20, len(streaks))} of {len(streaks)} current failure/error identities, longest observed streak first.",
                "",
                "| Test | First observed | Runs | Previous outcome | Current | Evidence changes |",
                "| --- | --- | ---: | --- | --- | ---: |",
            ]
        )
        for row in streaks[:20]:
            previous = row["preceding_outcome"] or "before input window"
            lines.append(
                f"| <code>{safe(row['test'])}</code> | {row['first_run']} | {row['observed_runs']} | {previous} | {row['current_outcome']} | {row['evidence_changes']} |"
            )
    recovered = report.get("current_recoveries", [])
    if recovered:
        lines.extend(
            [
                "",
                "## Recovered in current run",
                "",
                f"Showing {min(20, len(recovered))} of {len(recovered)} recovered identities.",
                "",
                "| Test | First failure | Last failure | Failed runs | Last outcome | Evidence changes |",
                "| --- | --- | --- | ---: | --- | ---: |",
            ]
        )
        for row in recovered[:20]:
            lines.append(
                f"| <code>{safe(row['test'])}</code> | {row['first_run']} | {row['last_failed_run']} | {row['observed_runs']} | {row['last_failed_outcome']} | {row['evidence_changes']} |"
            )
    episodes = report.get("subtest_recurrences", [])
    if episodes:
        confirmed = sum(item["all_intervening_runs_passed"] for item in episodes)
        lines.extend(
            [
                "",
                "## Subtest failures after a gap",
                "",
                f"{confirmed} of {len(episodes)} intervals have success callbacks and no skips in every intervening run. Showing {min(20, len(episodes))} intervals.",
                "",
                "| Parent | Test | Failure runs | Success only | Skipped or mixed | Success data unavailable | No matching event | Shared tracebacks |",
                "| --- | --- | --- | --- | --- | --- | --- | ---: |",
            ]
        )
        for item in episodes[:20]:
            evidence = " | ".join(
                ", ".join(item[field]) or "—"
                for field in (
                    "passing_runs",
                    "skipped_runs",
                    "unknown_success_runs",
                    "no_matching_event_runs",
                )
            )
            lines.append(
                f"| <code>{safe(item['parent_test'])}</code> | <code>{safe(item['test'])}</code> | {item['previous_failure_run']} → {item['failure_run']} | {evidence} | {item['shared_tracebacks']} |"
            )
    relapses = report.get("current_relapses", [])
    if relapses:
        lines.extend(
            [
                "",
                "## Failed again after passing",
                "",
                f"Showing {min(20, len(relapses))} of {len(relapses)} newly recurring failures.",
                "",
                "| Test | Previous failure | Passing runs | Current outcome | Error records |",
                "| --- | --- | ---: | --- | --- |",
            ]
        )
        for row in relapses[:20]:
            match = "identical" if row["same_evidence"] else "changed"
            lines.append(
                f"| <code>{safe(row['test'])}</code> | {row['previous_failure_run']} | {row['passing_runs']} | {row['current_outcome']} | {match} |"
            )
        for row in relapses[:20]:
            excerpt = event_excerpt(row)
            if excerpt:
                lines.extend(
                    [
                        "",
                        f"- {row['previous_failure_run']} → current · <code>{safe(row['test'])}</code>",
                        *excerpt,
                    ]
                )
    skipped = report.get("current_skip_streaks", [])
    if skipped:
        lines.extend(
            [
                "",
                "## Currently skipped tests",
                "",
                f"Showing {min(20, len(skipped))} of {len(skipped)} identities, longest observed streak first.",
                "",
                "| Parent | Test | First observed | Runs | Reason changes | Current reasons (count) | Skip / success / failure / error events | Parent outcome |",
                "| --- | --- | --- | ---: | ---: | --- | --- | --- |",
            ]
        )
        for row in skipped[:20]:
            reasons = ", ".join(
                f"{reason} ({count})" for reason, count in row["current_reasons"].items()
            )
            counts = [
                sum(row["current_reasons"].values()),
                row.get("current_subtest_success_count"),
                row.get("current_failure_count"),
                row.get("current_error_count"),
            ]
            observed = " / ".join("?" if count is None else str(count) for count in counts)
            lines.append(
                f"| <code>{safe(row['parent_test'])}</code> | <code>{safe(row['test'])}</code> | {row['first_run']} | {row['observed_runs']} | {row['reason_changes']} | <code>{safe(reasons)}</code> | {observed} | {row.get('current_parent_outcome') or 'unknown'} |"
            )
        totals = Counter(row.get("current_evidence", "unknown") for row in skipped)
        summary = ", ".join(f"{label} ({count})" for label, count in sorted(totals.items()))
        lines.extend(
            [
                "",
                f"Observed events across all {len(skipped)} currently skipped identities: {summary}.",
            ]
        )
    changed_count = sum(
        len(pair.get("continuing_skip_failure_changes", [])) for pair in transitions
    )
    if changed_count:
        lines.extend(
            [
                "",
                "## Failure changes in continuously skipped tests",
                "",
                f"Showing {min(20, changed_count)} of {changed_count} changes, latest interval first.",
                "",
                "| Interval | Parent | Test | Failures | Errors |",
                "| --- | --- | --- | --- | --- |",
            ]
        )
        shown = 0
        for pair in reversed(transitions):
            for row in pair.get("continuing_skip_failure_changes", [])[: 20 - shown]:
                lines.append(
                    f"| {pair['from_run']} → {pair['to_run']} | <code>{safe(row['parent_test'])}</code> | <code>{safe(row['test'])}</code> | {row['previous_failures']} → {row['current_failures']} | {row['previous_errors']} → {row['current_errors']} |"
                )
                shown += 1
            if shown == 20:
                break
    success_changes = [
        (interval, row)
        for interval in reversed(transitions)
        for row in interval.get("continuing_skip_success_changes", [])
    ]
    uncompared = sum(pair.get("continuing_skip_success_uncompared", 0) for pair in transitions)
    if success_changes or uncompared:
        lines.extend(
            [
                "",
                "## Success changes in continuously skipped tests",
                "",
                f"Showing {min(20, len(success_changes))} of {len(success_changes)} count changes, latest interval first.",
            ]
        )
        if uncompared:
            lines.append(
                f"Missing success data prevented {uncompared} identity-interval comparisons."
            )
        if success_changes:
            lines.extend(
                [
                    "",
                    "| Interval | Parent | Test | Success callbacks |",
                    "| --- | --- | --- | --- |",
                ]
            )
            for interval, row in success_changes[:20]:
                lines.append(
                    f"| {interval['from_run']} → {interval['to_run']} | <code>{safe(row['parent_test'])}</code> | <code>{safe(row['test'])}</code> | {row['previous_successes']} → {row['current_successes']} |"
                )
    ended = report.get("ended_skip_streaks", [])
    if ended:
        lines.extend(
            [
                "",
                "## Previously skipped records absent in current run",
                "",
                f"Showing {min(20, len(ended))} of {len(ended)} ended streaks.",
                "",
                "| Parent | Test | First skip | Last skip | Runs | Last reasons (count) | Parent timed | Current parent outcome | Success / failure / error events | Current evidence |",
                "| --- | --- | --- | --- | ---: | --- | --- | --- | ---: | --- |",
            ]
        )
        evidence_counts = Counter(row.get("current_evidence", "unknown") for row in ended)
        for row in ended[:20]:
            reasons = ", ".join(
                f"{reason} ({count})" for reason, count in row["last_reasons"].items()
            )
            successes = row.get("current_subtest_success_count")
            counts = " / ".join(
                str(number) if number is not None else "?"
                for number in (
                    successes,
                    row.get("current_failure_count"),
                    row.get("current_error_count"),
                )
            )
            timed = "yes" if row["parent_timing_recorded"] else "no"
            lines.append(
                f"| <code>{safe(row['parent_test'])}</code> | <code>{safe(row['test'])}</code> | {row['first_run']} | {row['last_skip_run']} | {row['observed_runs']} | <code>{safe(reasons)}</code> | {timed} | {row['current_parent_outcome'] or 'absent'} | {counts} | {row.get('current_evidence', 'unknown')} |"
            )
        totals = ", ".join(f"{label} ({count})" for label, count in sorted(evidence_counts.items()))
        lines.extend(["", f"Evidence across all {len(ended)} ended streaks: {totals}."])
    skip_examples = []
    skip_counts = []
    for pair in transitions:
        changes = pair.get("skip_changes", {})
        counts = {
            key: sum(item["count"] for item in changes.get(key, [])) for key in ("added", "removed")
        }
        if not any(counts.values()):
            continue
        skip_counts.append(
            f"| {pair['from_run']} | {pair['to_run']} | {counts['added']} | {counts['removed']} |"
        )
        for key in counts:
            for item in changes[key][: 20 - len(skip_examples)]:
                skip_examples.append(
                    f"- {pair['from_run']} → {pair['to_run']} · {key} ×{item['count']} · <code>{safe(item['test'])}</code> · <code>{safe(item['reason'])}</code>"
                )
    if skip_counts:
        lines.extend(
            [
                "",
                "## Skip record changes",
                "",
                "| From | To | Added events | Removed events |",
                "| --- | --- | ---: | ---: |",
                *skip_counts,
                "",
                "Up to 20 changed records in input order.",
                "",
                *skip_examples,
            ]
        )
    recurring = [pair for pair in transitions if pair.get("recurring_failure_count")]
    if recurring:
        lines.extend(
            [
                "",
                "## Repeated failures",
                "",
                "| From | To | Failed in both | Changed evidence |",
                "| --- | --- | ---: | ---: |",
            ]
        )
        examples = []
        for pair in recurring:
            changes = pair["failure_evidence_changes"]
            lines.append(
                f"| {pair['from_run']} | {pair['to_run']} | {pair['recurring_failure_count']} | {len(changes)} |"
            )
            for change in changes[: 20 - len(examples)]:
                entry = [
                    f"- {pair['from_run']} → {pair['to_run']} · <code>{safe(change['test'])}</code> · events {change['before']['count']} → {change['after']['count']}"
                ]
                entry.extend(event_excerpt(change))
                examples.append("\n".join(entry))
        if examples:
            lines.extend(
                [
                    "",
                    "First 20 changed entries at most. Full fingerprints are in comparison.json.",
                    "",
                    *examples,
                ]
            )
    coverage = report.get("module_coverage", [])
    if coverage:
        eligible_count = sum(row["eligible"] for row in coverage)
        excluded_count = sum(row["excluded"] for row in coverage)
        lines.extend(
            [
                "",
                "## Timing comparison coverage",
                "",
                f"{eligible_count} of {eligible_count + excluded_count} observed identities eligible across {len(coverage)} modules.",
            ]
        )
        partial = [row for row in coverage if row["excluded"]]
        if partial:
            lines.extend(
                [
                    "",
                    f"Showing {min(20, len(partial))} of {len(partial)} modules with exclusions.",
                    "",
                    "| Module | Eligible | Excluded | Reasons |",
                    "| --- | ---: | ---: | --- |",
                ]
            )
            for row in partial[:20]:
                reasons = ", ".join(
                    f"{key} ({value})" for key, value in sorted(row["reasons"].items())
                )
                lines.append(
                    f"| <code>{safe(row['module'])}</code> | {row['eligible']} | {row['excluded']} | {safe(reasons)} |"
                )
    flagged = [row for row in report.get("module_timings", []) if row["flagged"]]
    if flagged:
        lines.extend(
            [
                "",
                "## Slower modules",
                "",
                f"Showing {min(20, len(flagged))} of {len(flagged)} flagged modules.",
                "",
            ]
        )
        for row in flagged[:20]:
            lines.append(
                f"- <code>{safe(row['module'])}</code> ({row['eligible_tests']} cases), "
                f"{row['baseline_median_s']:.6f} s → {row['current_s']:.6f} s"
            )
            if "at_least_as_slow_baselines" in row:
                matches = row["at_least_as_slow_baselines"]
                runs = ", ".join(str(index) for index in matches) or "none"
                lines.append(
                    f"  - Observed baseline range {row['baseline_min_s']:.6f}–{row['baseline_max_s']:.6f} s. "
                    f"Baseline runs as slow or slower ({len(matches)}): {runs}."
                )
            for item in row.get("contributors", [])[:3]:
                if item["change_s"] > 0:
                    lines.append(
                        f"  - <code>{safe(item['test'])}</code> (+{item['change_s']:.6f} s)"
                    )
    if "policy_before" in report:
        lines.extend(
            [
                "",
                "## Policy issues",
                "",
                "Before: <code>" + safe(report["policy_before"]) + "</code>",
                "After: <code>" + safe(report["policy_after"]) + "</code>",
            ]
        )
    hashes = report["baseline_sha256"]
    hashes = hashes if isinstance(hashes, list) else [hashes]
    lines.extend(
        [
            "",
            "## Inputs and thresholds",
            "",
            "Baseline observations: " + str(len(hashes)),
            "Current SHA-256: <code>" + safe(report["current_sha256"]) + "</code>",
        ]
    )
    for value in hashes:
        lines.append("- Baseline SHA-256: <code>" + safe(value) + "</code>")
    lines.extend(
        [
            "",
            "Thresholds: <code>" + safe(report["thresholds"]) + "</code>",
            "",
            "Identifiers and descriptions are excerpted to 300 characters; complete values remain in JSON.",
            "",
        ]
    )
    balances = [
        (pair, pair["traceback_event_balance"])
        for pair in transitions
        if "traceback_event_balance" in pair
    ]
    if any(row["previous_events"] or row["current_events"] for _, row in balances):
        lines.extend(
            [
                "",
                "## Traceback event totals by run interval",
                "",
                "| Interval | Previous | First in window (+) | Returning (+) | Continuing increase (+) | Departed (−) | Continuing decrease (−) | Current | Net |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for pair, row in balances:
            lines.append(
                f"| {pair['from_run']} → {pair['to_run']} | {row['previous_events']} | {row['first_seen_events']} | {row['returning_events']} | {row['continuing_increase']} | {row['departed_events']} | {row['continuing_decrease']} | {row['current_events']} | {row['net_change']:+d} |"
            )
    module_changes = [
        (pair, row)
        for pair in reversed(transitions)
        for row in pair.get("module_traceback_balances", [])
        if row["added_events"] or row["removed_events"]
    ]
    if module_changes:
        lines.extend(
            [
                "",
                "## Traceback event changes by test module",
                "",
                f"Showing {min(20, len(module_changes))} of {len(module_changes)} changed module intervals, latest interval first.",
                "",
                "| Interval | Module | Previous | Added | Removed | Current | Net |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for pair, row in module_changes[:20]:
            lines.append(
                f"| {pair['from_run']} → {pair['to_run']} | <code>{safe(row['module'])}</code> | {row['previous_events']} | {row['added_events']} | {row['removed_events']} | {row['current_events']} | {row['net_change']:+d} |"
            )
        contributors = [
            (pair, module, parent)
            for pair, module in module_changes
            for parent in module.get("parent_balances", [])
            if parent["added_events"] or parent["removed_events"]
        ]
        if contributors:
            lines.extend(
                [
                    "",
                    "### Parent tests contributing to module changes",
                    "",
                    f"Showing {min(20, len(contributors))} of {len(contributors)} changed parent-test intervals in module order.",
                    "",
                    "| Interval | Module | Parent test | Previous | Added | Removed | Current | Net |",
                    "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for pair, module, parent in contributors[:20]:
                lines.append(
                    f"| {pair['from_run']} → {pair['to_run']} | <code>{safe(module['module'])}</code> | <code>{safe(parent['parent_test'])}</code> | {parent['previous_events']} | {parent['added_events']} | {parent['removed_events']} | {parent['current_events']} | {parent['net_change']:+d} |"
                )
    arrivals = report.get("current_traceback_arrivals", [])
    if arrivals:
        lines.extend(
            [
                "",
                "## Current tracebacks absent in the previous run",
                "",
                f"Showing {min(20, len(arrivals))} of {len(arrivals)} tracebacks. Use the parent and test IDs with <code>--trace-subtest</code>.",
                "",
                "| Parent | Test | Category | SHA-256 prefix | Current events | Last baseline observation |",
                "| --- | --- | --- | --- | ---: | --- |",
            ]
        )
        for row in arrivals[:20]:
            lines.append(
                f"| <code>{safe(row['parent_test'])}</code> | <code>{safe(row['test'])}</code> | {row['category']} | <code>{row['traceback_sha256'][:12]}</code> | {row['current_count']} | {row['last_baseline_run'] or 'first in window'} |"
            )
    changes = report.get("continuing_traceback_count_changes", [])
    if changes:
        added = sum(max(0, row["delta"]) for row in changes)
        removed = sum(max(0, -row["delta"]) for row in changes)
        lines.extend(
            [
                "",
                "## Count changes for continuing tracebacks",
                "",
                f"Across {len(changes)} changed tracebacks: {added} additional and {removed} fewer events. Showing {min(20, len(changes))} rows.",
                "",
                "| Parent | Test | Category / SHA-256 prefix | Previous | Current | Change |",
                "| --- | --- | --- | ---: | ---: | ---: |",
            ]
        )
        for row in changes[:20]:
            lines.append(
                f"| <code>{safe(row['parent_test'])}</code> | <code>{safe(row['test'])}</code> | {row['category']} <code>{row['traceback_sha256'][:12]}</code> | {row['previous_count']} | {row['current_count']} | {row['delta']:+d} |"
            )
    departures = report.get("current_traceback_departures", [])
    if departures:
        lines.extend(
            [
                "",
                "## Previous tracebacks absent in the current run",
                "",
                f"Showing {min(20, len(departures))} of {len(departures)} tracebacks, highest previous count first.",
                "",
                "| Parent | Test | Category / SHA-256 prefix | Previous events | Current parent outcome | Parent timed | Subtest successes | Skips | Failures | Errors |",
                "| --- | --- | --- | ---: | --- | --- | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in departures[:20]:
            successes = row["current_subtest_success_count"]
            lines.append(
                f"| <code>{safe(row['parent_test'])}</code> | <code>{safe(row['test'])}</code> | {row['category']} <code>{row['traceback_sha256'][:12]}</code> | {row['previous_count']} | {row['current_parent_outcome'] or 'absent'} | {'yes' if row['parent_timed'] else 'no'} | {successes if successes is not None else '?'} | {row['current_skip_count']} | {row['current_failure_count']} | {row['current_error_count']} |"
            )
    if history := report.get("subtest_history"):
        lines.extend(
            [
                "",
                "## Selected subtest history",
                "",
                f"Parent <code>{safe(history['parent_test'])}</code> · Test <code>{safe(history['test'])}</code>",
                "",
                "| Run | Parent timed | Parent outcome | Skips | Successes | Failures | Errors | Skip reasons (count) |",
                "| --- | --- | --- | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for row in history["runs"]:
            reasons = ", ".join(
                f"{reason} ({count})" for reason, count in sorted(row["skip_reasons"].items())
            )
            passed = row["successes"] if row["successes"] is not None else "?"
            lines.append(
                f"| {row['run']} | {'yes' if row['parent_timed'] else 'no'} | {row['parent_outcome'] or 'absent'} | {row['skips']} | {passed} | {row['failures']} | {row['errors']} | <code>{safe(reasons)}</code> |"
            )
        traces = history.get("traceback_histories", [])
        if traces:
            lines.extend(
                [
                    "",
                    "### Traceback observation periods",
                    "",
                    f"Showing {min(20, len(traces))} of {len(traces)} tracebacks, most separate periods first.",
                    "",
                    "| Category | SHA-256 prefix | Events | Observed runs | Consecutive periods (runs) |",
                    "| --- | --- | ---: | ---: | --- |",
                ]
            )
            for trace in traces[:20]:
                periods = ", ".join(
                    f"{span['first_run']}–{span['last_run']} ({span['runs']})"
                    for span in trace["spans"]
                )
                lines.append(
                    f"| {trace['category']} | <code>{trace['traceback_sha256'][:12]}</code> | {trace['total_events']} | {trace['observed_runs']} | {periods} |"
                )
        introduced = [trace for trace in traces if trace.get("preceding_evidence")]
        if introduced:
            lines.extend(
                [
                    "",
                    "### Evidence before the first traceback observation",
                    "",
                    f"Showing {min(20, len(introduced))} of {len(introduced)} tracebacks with earlier runs in the window.",
                    "",
                    "| Category / SHA-256 prefix | First observed | Prior runs | Last observed success | Observed successes | Runs missing success data | Skips | Failures | Errors | Runs without parent timing |",
                    "| --- | --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for trace in introduced[:20]:
                before = trace["preceding_evidence"]
                lines.append(
                    f"| {trace['category']} <code>{trace['traceback_sha256'][:12]}</code> | {trace['first_observed_run']} | {before['runs']} | {before['last_observed_success_run'] or 'none observed'} | {before['observed_successes']} | {before['unknown_success_runs']} | {before['skips']} | {before['failures']} | {before['errors']} | {before['untimed_parent_runs']} |"
                )
        ended = [trace for trace in traces if trace.get("following_evidence")]
        if ended:
            lines.extend(
                [
                    "",
                    "### Evidence after the last traceback observation",
                    "",
                    f"Showing {min(20, len(ended))} of {len(ended)} tracebacks absent in the current run.",
                    "",
                    "| Category / SHA-256 prefix | Last observed | Following runs | Observed successes | Runs missing success data | Skips | Failures | Errors | Runs without parent timing |",
                    "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for trace in ended[:20]:
                after = trace["following_evidence"]
                lines.append(
                    f"| {trace['category']} <code>{trace['traceback_sha256'][:12]}</code> | {trace['last_observed_run']} | {after['runs']} | {after['observed_successes']} | {after['unknown_success_runs']} | {after['skips']} | {after['failures']} | {after['errors']} | {after['untimed_parent_runs']} |"
                )
        gaps = [(trace, gap) for trace in traces for gap in trace.get("gaps", [])]
        if gaps:
            lines.extend(
                [
                    "",
                    "### Evidence between traceback observations",
                    "",
                    f"Showing {min(20, len(gaps))} of {len(gaps)} gaps.",
                    "",
                    "| Category / SHA-256 prefix | Last seen → seen again | Intervening runs | Observed successes | Runs missing success data | Skips | Failures | Errors | Runs without parent timing |",
                    "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for trace, gap in gaps[:20]:
                lines.append(
                    f"| {trace['category']} <code>{trace['traceback_sha256'][:12]}</code> | {gap['previous_observation']} → {gap['next_observation']} | {gap['runs']} | {gap['observed_successes']} | {gap['unknown_success_runs']} | {gap['skips']} | {gap['failures']} | {gap['errors']} | {gap['untimed_parent_runs']} |"
                )
        changes = history.get("failure_event_changes", [])
        if changes:
            lines.extend(["", "### Selected subtest traceback changes", ""])
            for change in changes:
                lines.extend(
                    [f"- {change['from_run']} → {change['to_run']}", *event_excerpt(change)]
                )
    return "\n".join(lines)


def save_comparison(directory, report):
    payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
    markdown = render_comparison(report)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "comparison.json").write_text(payload, encoding="utf-8")
    (directory / "comparison.md").write_text(markdown, encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path, action="append")
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--output", type=Path, help="new directory for JSON and Markdown reports")
    parser.add_argument("--min-increase-s", type=float, default=0.05)
    parser.add_argument("--min-ratio", type=float, default=2.0)
    parser.add_argument(
        "--trace-subtest",
        nargs=2,
        metavar=("PARENT_ID", "TEST_ID"),
        help="show exact subtest evidence in every selected run",
    )
    args = parser.parse_args(argv)
    try:
        comparator = compare if len(args.baseline) == 1 else compare_many
        report = comparator(
            args.baseline[0] if len(args.baseline) == 1 else args.baseline,
            args.current,
            min_increase_s=args.min_increase_s,
            min_ratio=args.min_ratio,
            trace_subtest=args.trace_subtest,
        )
        if args.output is not None:
            save_comparison(args.output, report)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({"schema": 1, "comparison_complete": False, "error": str(exc)}))
        return 3
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
