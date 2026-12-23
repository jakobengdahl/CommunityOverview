# covers: scripts/check_pip_audit.py
"""Test the narrowly scoped pip-audit exception."""

from datetime import date, timedelta

from scripts.check_pip_audit import EXCEPTION, check_report


def test_exception_matches_only_the_advisory_package_and_version_until_expiry():
    dependency = {
        "name": EXCEPTION["package"],
        "version": EXCEPTION["version"],
        "vulns": [{"id": EXCEPTION["advisory"]}],
    }
    report = {"dependencies": [dependency]}
    assert check_report(report, EXCEPTION["expires"])
    dependency["vulns"][0]["id"] = EXCEPTION["cve"]
    assert check_report(report, EXCEPTION["expires"])
    assert not check_report(report, EXCEPTION["expires"] + timedelta(days=1))
    for key, value in (("name", "other"), ("version", "12.0.0")):
        altered = dependency | {key: value}
        assert not check_report({"dependencies": [altered]}, date(2026, 12, 23))
    dependency["vulns"].append({"id": "GHSA-other"})
    assert not check_report(report, date(2026, 12, 23))
