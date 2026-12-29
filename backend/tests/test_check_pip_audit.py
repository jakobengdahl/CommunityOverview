# covers: scripts/check_pip_audit.py
"""Test the narrowly scoped pip-audit exception."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from scripts import check_pip_audit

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
    assert check_report({"dependencies": []}, EXCEPTION["expires"] + timedelta(days=1))
    assert check_report(
        {"dependencies": [dependency | {"vulns": []}]},
        EXCEPTION["expires"] + timedelta(days=1),
    )
    for key, value in (("name", "other"), ("version", "12.0.0")):
        altered = dependency | {key: value}
        assert not check_report({"dependencies": [altered]}, date(2026, 12, 23))
    dependency["vulns"].append({"id": "GHSA-other"})
    assert not check_report(report, date(2026, 12, 23))


@pytest.mark.parametrize(
    "requirements", ["backend/requirements.txt", "backend/requirements-dev.txt"]
)
def test_main_audits_each_requirements_file_with_exception(monkeypatch, requirements):
    monkeypatch.setattr("sys.argv", ["check_pip_audit.py", requirements])

    def run(command, **kwargs):
        assert command == ["pip-audit", "-r", requirements, "-f", "json"]
        return SimpleNamespace(
            returncode=1,
            stdout='{"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": [{"id": "GHSA-rr9w-vmjp-9cg9"}]}]}',
            stderr="",
        )

    monkeypatch.setattr(check_pip_audit.subprocess, "run", run)
    monkeypatch.setattr(
        check_pip_audit, "date", SimpleNamespace(today=lambda: EXCEPTION["expires"])
    )
    assert check_pip_audit.main() == 0
