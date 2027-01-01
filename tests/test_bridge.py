"""Exercise the standalone Windows receivers in a private local queue."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

TESTS = Path(__file__).resolve().parent
SCRIPTS = TESTS.parent / "plugins/tri-agent/skills/tri-dispatch/scripts"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scripts", type=Path, nargs="?", default=SCRIPTS)
    src = parser.parse_args().scripts.resolve() / "receivers"
    node = shutil.which("node")
    if not node:
        parser.error("Node.js 22+ is required")
    with tempfile.TemporaryDirectory(prefix="tri-bridge-") as tmp:
        work = Path(tmp).resolve()
        env = dict(
            os.environ,
            HOME=str(work),
            USERPROFILE=str(work),
            LOCALAPPDATA=str(work / "local"),
            APPDATA=str(work / "roaming"),
            DSH_HOME=str(work / ".dsh"),
            ANTIGRAVITY_EXECUTABLE_DATA_DIR="",
            NODE_OPTIONS="",
            NODE_PATH="",
        )
        for host in ("antigravity", "deepseek"):
            shutil.copytree(TESTS / "legacy-dsh" if host == "deepseek" else src / host, work / host)
        if (work / "antigravity/receiver.mjs").read_bytes() != (
            work / "deepseek/receiver.mjs"
        ).read_bytes():
            raise RuntimeError("Standalone receiver copies differ")
        subprocess.run(
            [node, "--test", str(TESTS / "bridge.mjs")],
            env=env,
            cwd=work,
            check=True,
            timeout=60,
        )


if __name__ == "__main__":
    main()
