"""Exercise standalone desktop receivers in an isolated profile using fake hosts."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

TESTS = Path(__file__).resolve().parent
RECEIVERS = TESTS.parent / "plugins/tri-agent/skills/tri-dispatch/scripts/receivers"


def main():
    node = shutil.which("node")
    if not node:
        raise SystemExit("Node.js 22+ required")
    with tempfile.TemporaryDirectory(prefix="tri-delivery-") as folder:
        work = Path(folder).resolve()
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        env.update(
            USERPROFILE=str(work),
            HOME=str(work),
            DSH_HOME=str(work / ".dsh"),
            LOCALAPPDATA=str(work / "local"),
            APPDATA=str(work / "roaming"),
            CODEX_HOME=str(work / "codex"),
            TEMP=str(work),
            TMP=str(work),
            ANTIGRAVITY_EXECUTABLE_DATA_DIR=str(work / "fake-app"),
            NODE_OPTIONS="",
            NODE_PATH="",
        )
        for host in ("antigravity", "deepseek"):
            shutil.copytree(
                TESTS / "legacy-dsh" if host == "deepseek" else RECEIVERS / host, work / host
            )
        if (work / "antigravity/receiver.mjs").read_bytes() != (
            work / "deepseek/receiver.mjs"
        ).read_bytes():
            raise RuntimeError("Receiver copies differ")
        shutil.copyfile(TESTS / "delivery.mjs", work / "delivery.mjs")
        result = subprocess.run(
            [node, "delivery.mjs"],
            cwd=work,
            env=env,
            timeout=60,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        print(result.stdout.decode("utf8", "replace"))
        if result.returncode:
            raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
