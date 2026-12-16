"""Launch local ELI and an explicit, loopback-only Blueback demo console."""

import sys

from core.startup import run

if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:], default_mode="studio"))
