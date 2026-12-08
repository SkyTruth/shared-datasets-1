from __future__ import annotations

import copy
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree

from scripts.check_geospatial_test_results import REQUIRED_TESTS, check_results



REPO_ROOT = Path(__file__).resolve().parents[1]
RESULT_CHECKER = REPO_ROOT / "scripts/check_geospatial_test_results.py"
TEST_WORK_ROOT = Path(
    os.environ.get("SHARED_DATASETS_WORKDIR", Path(tempfile.gettempdir()) / "shared-datasets-1")
) / "_scratch/native-ci-contract-tests"


class GeospatialResultTests(unittest.TestCase):
    def setUp(self):
        TEST_WORK_ROOT.mkdir(parents=True, exist_ok=True)
        directory = tempfile.TemporaryDirectory(dir=TEST_WORK_ROOT)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.report = self.work / "results.xml"

    def passing_report(self):
        root = ElementTree.Element("testsuites")
        suite = ElementTree.SubElement(root, "testsuite")
        for classname, name in REQUIRED_TESTS:
            ElementTree.SubElement(suite, "testcase", classname=classname, name=name)
        return root, suite

    def write_report(self, root):
        ElementTree.ElementTree(root).write(self.report, encoding="utf-8")

    def run_checker(self):
        return subprocess.run(
            [sys.executable, str(RESULT_CHECKER), str(self.report)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_all_required_tests_pass_with_additional_unrelated_results(self):
        root, suite = self.passing_report()
        ElementTree.SubElement(suite, "testcase", classname="other", name="test_other")
        self.write_report(root)
        check_results(self.report)
        result = self.run_checker()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"All {len(REQUIRED_TESTS)} required native geospatial tests passed", result.stdout)

    def test_each_required_test_must_be_present_once_and_pass(self):
        for index, (classname, name) in enumerate(REQUIRED_TESTS):
            for defect in ("missing", "renamed", "duplicate", "skipped", "failure", "error"):
                with self.subTest(name=name, defect=defect):
                    root, suite = self.passing_report()
                    case = suite[index]
                    if defect == "missing":
                        suite.remove(case)
                    elif defect == "renamed":
                        case.set("name", "test_other")
                    elif defect == "duplicate":
                        suite.append(copy.deepcopy(case))
                    else:
                        ElementTree.SubElement(case, defect)
                    self.write_report(root)
                    with self.assertRaisesRegex(ValueError, re.escape(f"{classname}.{name}")):
                        check_results(self.report)

    def test_wrong_classname_cannot_satisfy_required_identity(self):
        root, suite = self.passing_report()
        suite[0].set("classname", "test_raster_standards.RasterCogIntegrationTests")
        self.write_report(root)
        with self.assertRaisesRegex(ValueError, "expected exactly one result, found 0"):
            check_results(self.report)

    def test_claimed_summary_totals_do_not_replace_test_results(self):
        self.report.write_text('<testsuite tests="94" failures="0" skipped="0"/>')
        result = self.run_checker()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.count("expected exactly one result, found 0"), len(REQUIRED_TESTS))


if __name__ == "__main__":
    unittest.main()
