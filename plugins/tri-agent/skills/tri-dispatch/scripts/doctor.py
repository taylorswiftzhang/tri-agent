"""Read-only local comparison. Do not import a host plugin or execute its configured command."""
import argparse
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import autodispatch as auto

BUNDLED = HERE / "receivers"
PACKAGE_VERSION = "3.5.1"
AGY_VERSION = "3.3.0"
NAMES = {"agy": "antigravity"}
REQUIRED = {"agy": ("sidecar.json", "sidecar.mjs", "receiver.mjs")}


def read_small(path):
    with path.open("rb") as stream:
        data = stream.read(262145)
    if len(data) > 262144:
        raise ValueError("接收器文件超出预期大小")
    return data.decode("utf-8-sig").replace("\r\n", "\n").rstrip()


def local(path):
    return path.is_absolute() and len(path.drive) == 2 and path.drive[1] == ":"


def check_install(key, dest):
    missing, mismatched = [], []
    for name in REQUIRED[key]:
        try:
            if not local(dest):
                raise ValueError("需要本地绝对路径")
            actual = read_small(dest / name)
        except FileNotFoundError:
            missing.append(name)
            continue
        except (OSError, ValueError):
            mismatched.append(name)
            continue
        expected = read_small(BUNDLED / NAMES[key] / name)
        try:
            if name == "sidecar.json":
                config = json.loads(actual)
                if not isinstance(config, dict) or config.get("args") != json.loads(expected)["args"]:
                    raise ValueError("sidecar")
                node = Path(config["command"])
                if not local(node) or node.name.casefold() != "node.exe" or not node.is_file():
                    mismatched.append("node")
            elif actual != expected:
                mismatched.append(name)
        except (KeyError, ValueError, TypeError, OSError, RecursionError):
            mismatched.append(name)
    return {"installed": not (missing or mismatched), "missing": missing, "mismatched": mismatched}


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False, description="检查双端接收器文件与运行版本，不读取对话或发送任务")
    parser.add_argument("--offline", action="store_true", help="只核对磁盘文件")
    parser.add_argument(
        "--agy-dir", type=Path, default=Path.home() / ".gemini/config/sidecars/tri-agent-desktop"
    )
    parser.add_argument("--provider", choices=["workbuddy", "doubao"], action=auto.desktop._Once)
    parser.add_argument("--single", action="store_true", help="只核对选中的执行方")
    opt = parser.parse_args()
    if opt.provider is None:
        opt.provider = "workbuddy"
    wb = auto.wb
    if opt.provider == "doubao":
        import importlib.util

        missing = [
            p
            for p in ("win32gui", "win32process", "psutil", "comtypes")
            if importlib.util.find_spec(p) is None
        ]
        runner = dict(
            installed=not missing and os.name == "nt",
            model=wb.MODEL,
            provider=auto.doubao.PROVIDER,
            model_source="desktop_selector",
            missing=missing,
            runtime="not_checked",
        )
        if not opt.offline and runner["installed"]:
            active = auto.doubao_health()
            runner["runtime"] = "ready" if active["ready"] else active["code"]
            if active["ready"]:
                runner["selected_model"] = active["selected_model"]
            else:
                runner["reason"] = active["reason"]
    else:
        runner = dict(
            installed=True,
            model=wb.MODEL,
            provider=wb.PROVIDER,
            cli_version=wb.VERSION,
            runtime="not_checked",
        )
        try:
            wb.client()
        except wb.Failure as exc:
            runner.update(installed=False, runtime=exc.code, reason=str(exc))
        if not opt.offline and runner["installed"]:
            active = wb.health()
            runner["runtime"] = "ready" if active["ready"] else active["code"]
            if not active["ready"]:
                runner["reason"] = active["reason"]
    runner["requested_effort"] = wb.EFFORT
    result = {"package_version": PACKAGE_VERSION, "hosts": {opt.provider: runner}, "published": False}
    if not opt.single:
        key, folder = "agy", opt.agy_dir
        entry = check_install(key, folder)
        result["hosts"][key] = entry
        entry["runtime"] = "not_checked"
        if not opt.offline:
            pulse = auto.health(key)
            if pulse["ready"]:
                loaded = pulse.get("receiver_version")
                entry["loaded_version"] = loaded
                entry["runtime"] = "ready" if loaded == AGY_VERSION else "version_mismatch"
                if entry["runtime"] == "version_mismatch":
                    entry["reason"] = "接收器未报告目标版本。请确认启用的目录，并在宿主下次启动后复查。"
            else:
                entry.update(runtime=pulse["code"], reason=pulse["reason"])
    hosts = result["hosts"].values()
    installed = all(entry["installed"] for entry in hosts)
    ready = None if opt.offline else installed and all(entry["runtime"] == "ready" for entry in hosts)
    result.update(installed=installed, ready=ready)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(not installed or ready is False)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, TypeError, RecursionError):
        sys.exit("无法核验本地插件，请检查插件目录和清单格式")
