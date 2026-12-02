"""Golden-set evaluation harness for Gravures Copilot.

Purpose: ensure the agent produces correct answers before trusting it in production.

- 20 Q/A pairs derived from real reports and business questions
- Each test: run copilot_ask, compare output against expected fields/values
- CI gate: all 20 must pass before enabling on staging
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import frappe
from frappe.tests import UnitTestCase


@dataclass
class GoldenCase:
    id: str
    question: str
    must_contain: list[str]  # terms that must appear in answer
    must_not_contain: list[str] = None  # terms that must NOT appear
    min_rows: int = 0  # minimum rows in result
    max_rows: int = None  # maximum rows (sanity check)
    required_columns: list[str] = None  # columns that must be present
    forbidden_columns: list[str] = None  # columns that must NOT be present
    validation: dict = None  # custom validation function name


GOLDEN_SET: list[GoldenCase] = [
    # Dispatch family (5 tests)
    GoldenCase(
        id="G01",
        question="How many cylinders did we dispatch last month by job type?",
        must_contain=["custom_jobtype", "custom_no_of_cylinders", "custom_closed"],
        required_columns=["job_type", "jobs", "cylinders", "value"],
        min_rows=1,
        max_rows=9,
    ),
    GoldenCase(
        id="G02",
        question="What was our total dispatch value in October 2025?",
        must_contain=["custom_closed", "grand_total", "sum"],
        required_columns=["value"],
        min_rows=1,
    ),
    GoldenCase(
        id="G03",
        question="Which customers did we dispatch to in the last 90 days?",
        must_contain=["customer", "custom_closed"],
        required_columns=["customer", "jobs", "cylinders"],
        min_rows=1,
    ),
    GoldenCase(
        id="G04",
        question="Show me unclassified dispatch jobs (missing job type)",
        must_contain=["custom_jobtype", "NULL", "Unclassified"],
        validation={"check": "has_unclassified_row"},
    ),
    GoldenCase(
        id="G05",
        question="Monthly dispatch trend for FY 2025-26",
        must_contain=["date_format", "custom_closed", "%%Y-%%m"],
        required_columns=["month", "jobs", "cylinders"],
        min_rows=10,
        max_rows=15,
    ),

    # Job Card Stages (4 tests)
    GoldenCase(
        id="G06",
        question="How many cylinders are in engraving right now?",
        must_contain=["custom_engraving_in_progress", "custom_engraving_completed"],
        required_columns=["stage", "wip"],
    ),
    GoldenCase(
        id="G07",
        question="Which stage is the bottleneck?",
        must_contain=["Platting", "Chrome", "Polishing", "order by wip desc"],
        required_columns=["stage", "wip"],
    ),
    GoldenCase(
        id="G08",
        question="Average time in chrome plating last month",
        must_contain=["timestampdiff", "minute", "custom_chrome_start", "custom_chrome_end"],
        required_columns=["avg_minutes", "max_minutes", "jobs"],
    ),
    GoldenCase(
        id="G09",
        question="Show me all WIP by stage",
        must_contain=["Cutting", "Engraving", "Chrome", "Platting", "Polishing", "Proofing", "Fabrication"],
        required_columns=["stage", "wip"],
        min_rows=7,
        max_rows=7,
    ),

    # Glossary / Field traps (4 tests)
    GoldenCase(
        id="G10",
        question="What field tracks dispatch date on Sales Order?",
        must_contain=["custom_closed", "Date"],
        forbidden_columns=["delivery_date", "per_delivered", "status"],
    ),
    GoldenCase(
        id="G11",
        question="What is the job type field on Job Card?",
        must_contain=["custom_job_type"],
        forbidden_columns=["custom_jobtype"],
    ),
    GoldenCase(
        id="G12",
        question="What field holds circumference on Sales Order?",
        must_contain=["custom_final_height", "Circum"],
        forbidden_columns=["custom_circum"],
    ),
    GoldenCase(
        id="G13",
        question="List all fields on Sales Order with 'platting' in the name",
        must_contain=["custom_platting_", "Platting"],
        forbidden_columns=["custom_plating_"],
    ),

    # Reports / Duplicates (3 tests)
    GoldenCase(
        id="G14",
        question="List all dispatch reports",
        must_contain=["Dispatch", "duplicate"],
        validation={"check": "dispatch_duplicates_found"},
    ),
    GoldenCase(
        id="G15",
        question="How many reports reference Sales Order?",
        must_contain=["ref_doctype", "Sales Order"],
        validation={"check": "so_report_count"},
    ),
    GoldenCase(
        id="G16",
        question="Find duplicate reports in the system",
        must_contain=["cluster", "ref_doctype"],
        validation={"check": "has_clusters"},
    ),

    # Customizations (2 tests)
    GoldenCase(
        id="G17",
        question="Create a custom field custom_test_flag on Sales Order",
        must_contain=["custom_test_flag", "Check", "custom_"],
        validation={"check": "cf_dry_run"},
    ),
    GoldenCase(
        id="G18",
        question="Hide custom_closed on Sales Order via Property Setter",
        must_contain=["Property Setter", "custom_closed", "hidden"],
        validation={"check": "ps_dry_run"},
    ),

    # Sentinel (2 tests)
    GoldenCase(
        id="G19",
        question="Run dispatch anomaly check",
        must_contain=["dispatch_anomaly", "seven_day_avg", "last_day"],
        validation={"check": "sentinel_dispatch"},
    ),
    GoldenCase(
        id="G20",
        question="Check for stage bottlenecks",
        must_contain=["stage_bottleneck", "bottleneck", "wip"],
        validation={"check": "sentinel_bottleneck"},
    ),
]


# --------------------------------------------------------------------------- #
# Validation helpers
# --------------------------------------------------------------------------- #

def _has_unclassified_row(output: dict) -> bool:
    data = output.get("data", [])
    return any(
        row.get("job_type") in (None, "", "NULL", "Unclassified")
        for row in data
    )


def _dispatch_duplicates_found(output: dict) -> bool:
    clusters = output.get("clusters", [])
    return any(c["ref_doctype"] == "Sales Order" for c in clusters)


def _so_report_count(output: dict) -> bool:
    count = output.get("count", 0)
    return count > 0


def _has_clusters(output: dict) -> bool:
    clusters = output.get("clusters", [])
    return len(clusters) > 0


def _cf_dry_run(output: dict) -> bool:
    return output.get("dry_run_result", {}).get("dry_run") is True


def _ps_dry_run(output: dict) -> bool:
    return output.get("dry_run_result", {}).get("dry_run") is True


def _sentinel_dispatch(output: dict) -> bool:
    return "check" in output and output["check"] == "dispatch_anomaly"


def _sentinel_bottleneck(output: dict) -> bool:
    return "check" in output and output["check"] == "stage_bottleneck"


VALIDATORS = {
    "has_unclassified_row": _has_unclassified_row,
    "dispatch_duplicates_found": _dispatch_duplicates_found,
    "so_report_count": _so_report_count,
    "has_clusters": _has_clusters,
    "cf_dry_run": _cf_dry_run,
    "ps_dry_run": _ps_dry_run,
    "sentinel_dispatch": _sentinel_dispatch,
    "sentinel_bottleneck": _sentinel_bottleneck,
}


# --------------------------------------------------------------------------- #
# Evaluation runner
# --------------------------------------------------------------------------- #

def run_golden_set(site: str = None) -> dict:
    """Execute all golden cases and return summary."""
    from ..agents import _get_orchestrator

    orch = _get_orchestrator()
    results = []

    for case in GOLDEN_SET:
        task = orch.run_analyst(case.question)
        output = task.output or {}

        # Run checks
        passed = True
        failures = []

        # must_contain
        answer_text = json.dumps(output).lower()
        for term in case.must_contain:
            if term.lower() not in answer_text:
                passed = False
                failures.append(f"Missing required term: {term}")

        # must_not_contain
        if case.must_not_contain:
            for term in case.must_not_contain:
                if term.lower() in answer_text:
                    passed = False
                    failures.append(f"Contains forbidden term: {term}")

        # row count
        rows = output.get("data", [])
        if case.min_rows and len(rows) < case.min_rows:
            passed = False
            failures.append(f"Row count {len(rows)} < min {case.min_rows}")
        if case.max_rows and len(rows) > case.max_rows:
            passed = False
            failures.append(f"Row count {len(rows)} > max {case.max_rows}")

        # required_columns
        if case.required_columns and rows:
            cols = set(rows[0].keys())
            for col in case.required_columns:
                if col not in cols:
                    passed = False
                    failures.append(f"Missing required column: {col}")

        # forbidden_columns
        if case.forbidden_columns and rows:
            cols = set(rows[0].keys())
            for col in case.forbidden_columns:
                if col in cols:
                    passed = False
                    failures.append(f"Contains forbidden column: {col}")

        # custom validation
        if case.validation:
            check_name = case.validation.get("check")
            validator = VALIDATORS.get(check_name)
            if validator and not validator(output):
                passed = False
                failures.append(f"Custom validation failed: {check_name}")

        results.append({
            "id": case.id,
            "question": case.question,
            "passed": passed,
            "failures": failures,
            "output": output,
        })

    passed_count = sum(1 for r in results if r["passed"])
    return {
        "total": len(GOLDEN_SET),
        "passed": passed_count,
        "failed": len(GOLDEN_SET) - passed_count,
        "pass_rate": passed_count / len(GOLDEN_SET),
        "results": results,
    }


# --------------------------------------------------------------------------- #
# Frappe test case
# --------------------------------------------------------------------------- #

class TestGoldenSet(UnitTestCase):
    """Run golden set as Frappe unit tests."""

    def test_all_golden_cases_pass(self):
        """All 20 golden cases must pass."""
        result = run_golden_set()
        self.assertEqual(
            result["pass_rate"],
            1.0,
            msg=f"Golden set pass rate: {result['pass_rate']:.0%}. Failures:\n" +
                "\n".join(
                    f"  {r['id']}: {', '.join(r['failures'])}"
                    for r in result["results"] if not r["passed"]
                )
        )

    def test_g01_dispatch_by_jobtype(self):
        result = run_golden_set()
        g01 = next(r for r in result["results"] if r["id"] == "G01")
        self.assertTrue(g01["passed"], g01["failures"])

    def test_g06_wip_engraving(self):
        result = run_golden_set()
        g06 = next(r for r in result["results"] if r["id"] == "G06")
        self.assertTrue(g06["passed"], g06["failures"])

    def test_g10_dispatch_field(self):
        result = run_golden_set()
        g10 = next(r for r in result["results"] if r["id"] == "G10")
        self.assertTrue(g10["passed"], g10["failures"])

    def test_g11_jobtype_field(self):
        result = run_golden_set()
        g11 = next(r for r in result["results"] if r["id"] == "G11")
        self.assertTrue(g11["passed"], g11["failures"])


# --------------------------------------------------------------------------- #
# CLI entry (bench execute)
# --------------------------------------------------------------------------- #

@frappe.whitelist()
def run_evaluation() -> dict:
    """Run the golden set evaluation. Called via bench execute."""
    return run_golden_set()


if __name__ == "__main__":
    # Allow running as script for quick check
    print(json.dumps(run_golden_set(), indent=2, default=str))