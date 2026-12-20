"""Configuration validation command.

Usage:  python -m app.config.validate ../config/demo.yaml
Exit code 0 = valid, 1 = invalid.
"""

from __future__ import annotations

import sys
from pathlib import Path

from app.config.loader import validate_text


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python -m app.config.validate <config.yaml>")
        return 2
    path = Path(argv[1])
    report = validate_text(path.read_text(encoding="utf-8"))
    print(f"Configuration: {path}")
    if not report.valid:
        print("INVALID")
        for err in report.errors:
            print(f"  error   {err['loc']}: {err['msg']}")
        return 1
    print(f"VALID  (hash {report.config_hash[:12]})")
    for w in report.warnings:
        print(f"  warning {w}")
    if report.live_control_blockers:
        print("Automatic control of physical actuators is BLOCKED because:")
        for b in report.live_control_blockers:
            print(f"  - {b}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
