"""Frappe unit tests for the golden set evaluation."""

import frappe
from frappe.tests import UnitTestCase

from ..eval.golden_set import GOLDEN_SET, run_golden_set, VALIDATORS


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

    def test_validators_exist(self):
        """Every validation check in GOLDEN_SET has a corresponding validator."""
        for case in GOLDEN_SET:
            if case.validation:
                check_name = case.validation.get("check")
                self.assertIn(check_name, VALIDATORS,
                    f"Missing validator for {check_name} in case {case.id}")