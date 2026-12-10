#!/usr/bin/env python3
"""Standalone Windows/Linux entry point for `ovpn diagnose patt`."""
from patt_diagnose import main, stop_all, DiagnosticError
import sys

if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        if args[:3] == ["diagnose", "patt", "ab"] or args[:2] == ["patt", "ab"]:
            from patt_ab import main as ab_main
            raise SystemExit(ab_main(args[3:] if args[0] == "diagnose" else args[2:]))
        raise SystemExit(main())
    except KeyboardInterrupt:
        stop_all()
        print("Interrupted; diagnostic Xray subprocesses stopped.", file=sys.stderr)
        raise SystemExit(130)
    except (DiagnosticError, OSError, ValueError) as exc:
        stop_all()
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)
