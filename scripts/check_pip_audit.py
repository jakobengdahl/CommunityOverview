#!/usr/bin/env python3
"""Audit backend dependencies with one time-limited advisory exception."""

import argparse
import json
import subprocess
import sys
from datetime import date

# No fixed Pillow release exists; this application does not use ImageMath.
EXCEPTION = {
    "advisory": "GHSA-rr9w-vmjp-9cg9",
    "cve": "CVE-2026-137940",
    "package": "pillow",
    "version": "13.0.0",
    "expires": date(2027, 1, 31),
    "reason": "No fixed release; the application does not use ImageMath.",
}


def check_report(report, today):
    """Return whether the report contains only the unexpired exception."""
    if not isinstance(report, dict) or not isinstance(report.get("dependencies"), list):
        return False
    for dependency in report["dependencies"]:
        if not isinstance(dependency, dict) or not isinstance(
            dependency.get("vulns"), list
        ):
            return False
        for vuln in dependency["vulns"]:
            if not isinstance(vuln, dict) or (
                today > EXCEPTION["expires"]
                or dependency.get("name") != EXCEPTION["package"]
                or dependency.get("version") != EXCEPTION["version"]
                or vuln.get("id") not in (EXCEPTION["advisory"], EXCEPTION["cve"])
            ):
                return False
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "requirements",
        nargs="?",
        default="backend/requirements.txt",
        choices=("backend/requirements.txt", "backend/requirements-dev.txt"),
    )
    args = parser.parse_args()
    result = subprocess.run(
        ["pip-audit", "-r", args.requirements, "-f", "json"],
        capture_output=True,
        text=True,
        check=False,
    )
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    if result.returncode not in (0, 1):
        return result.returncode
    try:
        report = json.loads(result.stdout)
    except ValueError:
        return 1
    if not isinstance(report, dict) or not isinstance(report.get("dependencies"), list):
        return 1
    if result.returncode == 1 and not any(
        dep.get("vulns")
        for dep in report.get("dependencies", [])
        if isinstance(dep, dict)
    ):
        return 1
    return 0 if check_report(report, date.today()) else 1


if __name__ == "__main__":
    sys.exit(main())
