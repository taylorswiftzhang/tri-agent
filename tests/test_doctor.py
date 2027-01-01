"""Diagnose installation vs. runtime health without using any desktop accounts."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

SRC = Path(__file__).resolve().parents[1] / "plugins/tri-agent/skills/tri-dispatch/scripts"


class Diagnose(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="tri-diagnosis-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home, self.local = self.base / "用户", self.base / "local"
        self.env = dict(
            os.environ,
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            LOCALAPPDATA=str(self.local),
            DSH_HOME=str(self.home / ".dsh"),
        )
        self.hosts = {
            "agy": self.home / ".gemini/config/sidecars/tri-agent-desktop",
        }
        shutil.copytree(SRC / "receivers/antigravity", self.hosts["agy"])
        self.wb = (
            self.local
            / "tri-agent/runtimes/workbuddy-code-2.192.0/node_modules/@tencent-ai/codebuddy-code"
        )
        (self.wb / "bin").mkdir(parents=True)
        (self.wb / "package.json").write_text(
            json.dumps(dict(name="@tencent-ai/codebuddy-code", version="2.192.0"))
        )
        self.version = "3.3.0"
        (self.wb / "bin/codebuddy").write_text(
            """
const readline=require('node:readline');
const model="deepseek-v4.1-flash";
readline.createInterface({input:process.stdin}).on("line",line=>{
 const r=JSON.parse(line);
 if(!["initialize","session/new"].includes(r.method))process.exit(2);
 const result=r.id===1?{protocolVersion:1}:{models:{currentModelId:model,availableModels:[{modelId:model}]},configOptions:[{id:"thought_level",currentValue:"max",options:[{value:"max"}]}]};
 console.log(JSON.stringify({id:r.id,result}));
});
""",
            encoding="utf8",
        )
        self.node = self.base / "node.exe"
        self.node.write_text("not executable")
        self.config = self.hosts["agy"] / "sidecar.json"
        config = json.loads(self.config.read_text("utf-8"))
        config["command"] = str(self.node)
        self.config.write_text(json.dumps(config))
        self.queue = self.local / "tri-agent/v3"
        self.secret = str(uuid.uuid4())

    def run_check(self, *args, success):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", SRC / "doctor.py", *args],
            cwd=self.base,
            env=self.env,
            capture_output=True,
            encoding="utf8",
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr + result.stdout)
        self.assertNotIn(self.secret, result.stdout + result.stderr)
        self.assertNotIn(str(self.base), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def pulse(self, key, version):
        self.queue.mkdir(parents=True, exist_ok=True)
        (self.queue / (key + ".json")).write_text(
            json.dumps(
                {
                    "version": 3,
                    "key": key,
                    "at": time.time_ns() // 1000000,
                    "instance": self.secret,
                    "available": True,
                    "receiverVersion": version,
                }
            )
        )

    def test_missing_heartbeat_differs_from_not_installed(self):
        r = self.run_check(success=False)
        self.assertTrue(r["installed"])
        self.assertFalse(r["ready"])
        self.assertEqual(r["hosts"]["agy"]["runtime"], "missing")
        self.assertIsNone(self.run_check("--offline", success=True)["ready"])
        self.assertFalse(self.queue.exists())

    def test_old_runtime_cannot_claim_the_upgrade(self):
        for key in self.hosts:
            self.pulse(key, self.version)
        self.assertTrue(self.run_check(success=True)["ready"])
        self.pulse("agy", "0.0.1")
        r = self.run_check(success=False)
        self.assertEqual(r["hosts"]["agy"]["runtime"], "version_mismatch")
        self.assertTrue(r["installed"])

    def test_detect_mixed_receivers_even_when_they_announce_ready(self):
        for key in self.hosts:
            self.pulse(key, self.version)
        (self.hosts["agy"] / "receiver.mjs").write_text("// stale copy")
        r = self.run_check(success=False)
        self.assertFalse(r["installed"])
        self.assertIn("receiver.mjs", r["hosts"]["agy"]["mismatched"])

    def test_bad_config_and_absent_registration_are_independent(self):
        self.config.write_text("bad json")
        self.wb.rename(self.base / "moved")
        r = self.run_check("--offline", success=False)
        self.assertIn("sidecar.json", r["hosts"]["agy"]["mismatched"])
        self.assertFalse(r["hosts"]["workbuddy"]["installed"])

    def test_missing_node_and_custom_registration(self):
        self.node.unlink()
        here = self.base / "moved"
        self.hosts["agy"].rename(here)
        result = self.run_check("--offline", "--agy-dir", str(here), success=False)
        self.assertTrue(result["hosts"]["workbuddy"]["installed"])
        self.assertIn("node", result["hosts"]["agy"]["mismatched"])


if __name__ == "__main__":
    unittest.main()
