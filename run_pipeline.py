"""Top-level pipeline entrypoint delegating to triage.cli."""

from triage.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
