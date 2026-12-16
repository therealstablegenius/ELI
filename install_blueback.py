"""Optional private checkout into an ignored sibling. Does not run downloaded code."""

from pathlib import Path
import subprocess

revision = "7462667dd66fa2e0f79565f14ca6602510eb0847"
dest = Path(__file__).resolve().parent.parent / "Blueback"
if dest.exists():
    raise SystemExit("Blueback already exists. Keep the existing working tree.")
subprocess.run(
    [
        "git",
        "clone",
        "--no-checkout",
        "https://github.com/therealstablegenius/blueback-broadcast.git",
        str(dest),
    ],
    check=True,
)
subprocess.run(["git", "-C", str(dest), "checkout", "--detach", revision], check=True)
