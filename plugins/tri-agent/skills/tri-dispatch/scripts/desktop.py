"""Manage target metadata. Doubao registration reads the current Work session."""
from contextlib import ExitStack
from pathlib import Path
import argparse
import json
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tri_sessions as sessions
from tri_sessions import read_unique as _read_binding, write
import wb_sessions

HOME = sessions.STATE.parent / "desktop"
# Retain the original project slot for WorkBuddy and read-only legacy records.
_SLOTS = {"workbuddy": "dsh", "doubao": "doubao"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _registry(provider):
    if provider == "workbuddy":
        return wb_sessions
    if provider == "doubao":
        import doubao_sessions

        return doubao_sessions
    raise ValueError("请选择 workbuddy 或 doubao")


def _session_provider(uid):
    for name in _SLOTS:
        if sessions.valid_id(name, uid):
            return name
    if sessions.legacy_id(uid):
        raise ValueError("旧 DeepSeek 会话仅供查阅，请显式解绑后选择 WorkBuddy 或豆包")
    raise ValueError("执行方需要完整会话 ID（wb-UUID 或 db-UUID）")


def provider_for(spec, provider=None):
    """Validate a single dispatch before collapsing its external provider key."""
    if provider not in (None, "agy", *_SLOTS):
        raise ValueError("请选择 workbuddy 或 doubao")
    if not isinstance(spec, dict):
        return provider
    keys = [k for k in spec if k in _SLOTS or k == "dsh"]
    if len(keys) > 1:
        raise ValueError("一次计划只能指定一个执行方，不能混用 workbuddy、doubao 或 dsh")
    if not keys:
        return "agy" if "agy" in spec else provider
    key = keys[0]
    if provider == "agy" or (key != "dsh" and provider not in (None, key)):
        raise ValueError("执行方与计划指定的入口不一致")
    chosen = key if key != "dsh" else provider
    item = spec[key]
    if isinstance(item, dict) and "session" in item:
        actual = _session_provider(item["session"])
        if chosen is not None and actual != chosen:
            raise ValueError(f"{chosen} 与会话 ID 对应的入口不一致")
        return actual
    return chosen


def logical_keys(spec, provider=None):
    # Goals and receipts keep one implementation role, independent of transport.
    provider_for(spec, provider)
    if isinstance(spec, dict):
        return {("dsh" if k in _SLOTS else k): v for k, v in spec.items()}
    return spec


def resolve(key, spec, collecting=False):
    if not isinstance(spec, dict):
        raise ValueError("会话格式不正确")
    uid = spec.get("session")
    title = spec.get("title")
    if key != "agy":
        provider = _session_provider(uid)
        if key not in ("dsh", provider):
            raise ValueError("执行方与会话 ID 对应的入口不一致")
        key = "dsh"
        registry = _registry(provider)
    if not sessions.valid_id(key, uid) or not isinstance(title, str) or not title.strip():
        raise ValueError(f"{key} 必须指定完整会话 ID 与准确标题")
    normalized = title.strip().casefold()

    def reject_conflict(other_id, other_title):
        # Dropping an unreadable row from history cannot prove a target is unique.
        if other_id == uid or (
            isinstance(other_title, str) and other_title.strip().casefold() == normalized
        ):
            raise ValueError(f"{key} 索引不完整，无法确认标题或 ID 唯一")

    index = sessions.agy_index if key == "agy" else registry.index
    rows = index(on_invalid=reject_conflict)
    matches = []
    id_count = 0
    for candidate in rows:
        if candidate["session"] == uid:
            id_count += 1
        if candidate["title"].strip().casefold() == normalized:
            matches.append(candidate)
    cwd = spec.get("cwd")
    if (
        len(matches) > 1
        and isinstance(cwd, str)
        and Path(cwd).is_absolute()
        and all(Path(r["cwd"]).is_absolute() for r in matches)
    ):
        matches = [r for r in matches if Path(r["cwd"]) == Path(cwd)]
    if (
        id_count != 1
        or len(matches) != 1
        or matches[0]["session"] != uid
        or matches[0]["title"] != title
    ):
        if key == "dsh":
            raise ValueError(f"{provider} 会话名或 ID 不唯一或已变化，请核对本机登记")
        raise ValueError(f"{key} 桌面标题、ID 不唯一或已变化，请重新匹配截图")
    row = matches[0]
    root = Path(row["cwd"])
    if key == "dsh":
        if row["blocked"]:
            raise ValueError(row["blocked"])
        registry.check_workspace(row["cwd"])
    else:
        if row["blocked"] and row["blocked"] != "会话尚未空闲":
            raise ValueError(row["blocked"])
        if row.get("desktop_busy") and not collecting:
            raise ValueError("Antigravity 会话忙碌")
        if not sessions.local_workspace(row["cwd"]) or not root.is_dir():
            raise ValueError(f"{key} 工作目录不可用")
    if "cwd" in spec and (not isinstance(spec["cwd"], str) or Path(spec["cwd"]) != root):
        raise ValueError(f"{key} 工作目录不匹配")
    return dict(key=key, session=uid, title=title, cwd=str(root))


def _binding_workers(value, project):
    if not isinstance(value, dict) or value.get("project") != project:
        raise ValueError("桌面绑定名称不匹配")
    workers = value.get("workers")
    if not isinstance(workers, dict) or not workers or not set(workers) <= {"agy", *_SLOTS.values()}:
        raise ValueError("桌面绑定缺少有效会话")
    for key, ref in workers.items():
        if (
            not isinstance(ref, dict)
            or set(ref) != {"session", "title", "cwd"}
            or not sessions.record_id(key, ref["session"])
            or (key == "dsh" and sessions.valid_id("doubao", ref["session"]))
            or not isinstance(ref["title"], str)
            or not ref["title"].strip()
            or not sessions.local_workspace(ref["cwd"])
        ):
            raise ValueError(f"{key} 桌面绑定须且仅可包含有效的会话 ID、标题与绝对目录")
        ref["title"].encode("utf-8")
    return workers


def _saved_bindings(project):
    path = HOME / "projects" / sessions.project_file(project).name
    return _binding_workers(_read_binding(path), project)


def _queue_targets(workers, provider):
    result = {"agy": workers["agy"]} if "agy" in workers else {}
    if provider == "agy":
        return result
    if provider not in (None, *_SLOTS):
        raise ValueError("请选择 workbuddy 或 doubao")
    for name, key in _SLOTS.items():
        if provider not in (None, name) or key not in workers:
            continue
        if sessions.valid_id(name, workers[key]["session"]):
            if "dsh" in result:
                raise ValueError("项目已绑定两个执行方，请明确选择 workbuddy 或 doubao")
            result["dsh"] = workers[key]
    return result


def bindings_for_queue(project, provider=None):
    return _queue_targets(_saved_bindings(project), provider)


def unbind(project, key, uid):
    if not sessions.record_id(key, uid):
        raise ValueError("解绑需指定应用与原完整会话 ID")
    if key == "dsh" and sessions.valid_id("doubao", uid):
        key = "doubao"
    key = _SLOTS.get(key, key)
    role = "agy" if key == "agy" else "dsh"
    path = HOME / "projects" / sessions.project_file(project).name
    with ExitStack() as stack:
        for tag in ("desktop-queue", "desktop-project/" + project, role + "/" + uid):
            stack.enter_context(sessions.hold(tag))
        if not path.is_file() or path.is_symlink():
            raise ValueError("缺少有效的项目绑定文件")
        value = _read_binding(path)
        saved = _binding_workers(value, project)
        if set(value) != {"project", "workers"}:
            raise ValueError("项目绑定含未知字段，不能安全解绑")
        if key not in saved or saved[key]["session"] != uid:
            raise ValueError("项目绑定不存在或会话 ID 已变化")
        del saved[key]
        if saved:
            write(path, value)
        else:
            path.unlink()
    return {"project": project, "unbound": key, "remaining": sorted(saved), "published": False}


class _Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error(f"不能重复指定 {option_string}")
        setattr(namespace, self.dest, values)


def check_project(project):
    """Validate one snapshot of the saved targets without queue or receiver access."""
    try:
        saved = _saved_bindings(project)
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("项目绑定不存在或损坏") from exc
    workers = {}
    for key, ref in saved.items():
        try:
            resolve(key, ref)
        except ValueError as exc:
            workers[key] = {"ok": False, "error": str(exc)}
        except (OSError, RuntimeError):
            workers[key] = {"ok": False, "error": "无法访问本地索引或工作目录"}
        else:
            workers[key] = {"ok": True}
    return {
        "mode": "metadata_only",
        "published": False,
        "project": project,
        "ok": all(w["ok"] for w in workers.values()),
        "workers": workers,
    }


def _selection(plan, saved):
    """A binding file can choose both providers, unlike a dispatch plan."""
    result = {}
    for key, spec in plan.items():
        provider = provider_for({key: spec})
        if provider is None:
            current = _queue_targets(saved, None).get("dsh")
            if current is None:
                raise ValueError("请指定执行方及完整的会话 ID 与准确标题")
            provider = _session_provider(current["session"])
        slot = _SLOTS.get(provider, provider)
        if slot in result:
            raise ValueError(f"同一项目不能重复指定 {provider} 绑定")
        result[slot] = spec
    return result


def main(stack):
    ap = argparse.ArgumentParser(allow_abbrev=False, description="管理桌面会话元数据与项目绑定，不投递消息")
    modes = ap.add_mutually_exclusive_group(required=True)
    modes.add_argument(
        "--history",
        choices=["agy", "workbuddy", "doubao", "dsh", "legacy-dsh"],
        help="dsh 指 WorkBuddy Code。legacy-dsh 仅查旧记录",
    )
    modes.add_argument("--new-workbuddy", action="store_true", help="仅登记 WorkBuddy Code 独立会话，不调用模型")
    modes.add_argument("--bind-doubao", action="store_true", help="登记豆包电脑版当前「工作」会话，不发送消息")
    modes.add_argument("--recover-doubao", type=Path, metavar="PROOF", help="凭核实文件解除豆包会话锁，不重发")
    modes.add_argument(
        "--recover-workbuddy", type=Path, metavar="PROOF", help="已核实原任务结束后凭 JSON 解除会话锁，不重发"
    )
    modes.add_argument("--select", type=Path, help="只保存绑定，不投递消息")
    modes.add_argument("--projects", action="store_true", help="列举绑定，加 --check --project 名称 核验已存目标")
    modes.add_argument(
        "--unbind",
        choices=["agy", "dsh", "workbuddy", "doubao"],
        action=_Once,
        help="需 --project 名称 和 --id 原完整会话ID，仅移除指定绑定，不删除会话",
    )
    modes.add_argument("--plan", type=Path, help="仅支持与 --check 一起进行元数据预检")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--project", action=_Once)
    ap.add_argument("--title", action=_Once)
    ap.add_argument("--cwd", type=Path, action=_Once)
    ap.add_argument("--id", action=_Once)
    ap.add_argument("--limit", type=int, help="最多显示的历史会话数，默认 12")
    args = ap.parse_args()
    if args.new_workbuddy or args.recover_workbuddy or args.bind_doubao or args.recover_doubao:
        if args.check or any(v is not None for v in (args.project, args.id, args.limit)):
            ap.error("会话登记或恢复不能与 --project、--id、--limit 或 --check 一起使用")
        provider = "doubao" if args.bind_doubao or args.recover_doubao else "workbuddy"
        if args.new_workbuddy or args.bind_doubao:
            if not args.title or args.cwd is None:
                ap.error("登记会话需要 --title 明确会话名 和 --cwd 本机绝对目录")
            ref = _registry(provider).create(args.title, args.cwd)
            result = dict(
                ref, source=provider, mode="resume" if args.bind_doubao else "new", published=False
            )
        else:
            if args.title is not None or args.cwd is not None:
                ap.error("恢复会话仅接受核实文件")
            proof = sessions.read_unique(args.recover_doubao or args.recover_workbuddy)
            if not isinstance(proof, dict) or not sessions.valid_id(provider, proof.get("session")):
                raise ValueError("核实文件中的会话 ID 与所选入口不一致")
            result = _registry(provider).recover(proof)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.unbind:
        if (
            not args.project
            or not sessions.record_id(args.unbind, args.id)
            or args.check
            or any(v is not None for v in (args.title, args.cwd, args.limit))
        ):
            ap.error("--unbind 仅配合 --project 与 --id 原完整会话 ID 使用")
        print(json.dumps(unbind(args.project, args.unbind, args.id), ensure_ascii=False, indent=2))
        return
    if args.projects and args.check:
        if not args.project:
            ap.error("核验绑定需要 --project 指定一个项目")
    elif bool(args.plan) != args.check or (args.select and not args.project):
        ap.error("此命令不发送消息；--plan 只允许配合 --check，--select 需要 --project")
    if args.history:
        if args.limit is None:
            args.limit = 12
        if args.limit < 1 or args.project is not None:
            ap.error("--history 需要正数 --limit 且不能指定 --project")
        if args.cwd is not None and not sessions.local_workspace(str(args.cwd)):
            ap.error("--cwd 需要本地工作目录的绝对路径")
        if any(v is not None and not v.strip() for v in (args.title, args.id)):
            ap.error("--title 和 --id 不能留空")
        print(json.dumps(sessions.history(args), ensure_ascii=False, indent=2))
        return
    if any(v is not None for v in (args.title, args.cwd, args.id, args.limit)):
        ap.error("过滤条件需与 --history 同用")
    catalog = HOME / "projects"
    binding = catalog / sessions.project_file(args.project).name if args.project is not None else None
    if args.projects and args.check:
        print(json.dumps(check_project(args.project), ensure_ascii=False, indent=2))
        return
    if args.projects:
        projects = []
        paths = sorted(catalog.glob("*.json")) if binding is None else [binding]
        for path in paths:
            if not path.exists():
                continue
            try:
                value = _read_binding(path)
                project = value.get("project") if isinstance(value, dict) else None
                if path.name != sessions.project_file(project).name:
                    raise ValueError("文件名与项目名不符")
                workers = _binding_workers(value, project)
                projects.append({"project": project, "workers": workers})
            except (OSError, ValueError, RecursionError) as exc:
                if binding is not None:
                    raise ValueError(f"无法读取项目绑定 {path.name}") from exc
                print(f"已跳过无效的项目绑定 {path.name}", file=sys.stderr)
        print(json.dumps(projects, ensure_ascii=False, indent=2))
        return
    if args.select:
        stack.enter_context(sessions.hold("desktop-queue"))
    if binding:
        stack.enter_context(sessions.hold("desktop-project/" + args.project))
    saved = _saved_bindings(args.project) if binding and binding.exists() else {}
    plan = sessions.read_unique(args.select or args.plan)
    if not isinstance(plan, dict) or not plan or not set(plan) <= {"agy", "dsh", *_SLOTS}:
        raise ValueError("请选择 agy、workbuddy 或 doubao")
    if args.select:
        plan = _selection(plan, saved)
        if "dsh" in plan and sessions.legacy_id(saved.get("dsh", {}).get("session")):
            raise ValueError("旧 DeepSeek 绑定已停用，请用 --unbind dsh 显式解绑后再选择 WorkBuddy Code")
    else:
        saved = _queue_targets(saved, provider_for(plan))
        plan = logical_keys(plan)
    selected = {}
    for key, spec in plan.items():
        allowed = {"session", "title", "cwd"}
        if args.check:
            allowed.update(("task", "inputs", "outputs"))
        if not isinstance(spec, dict) or set(spec) - allowed:
            raise ValueError("计划包含无效字段")
        if args.check and binding:
            if key not in saved:
                raise ValueError(f"{key} 缺少有效的项目绑定")
            ref = saved[key]
            if any(k in spec and spec[k] != ref[k] for k in ("session", "title")):
                raise ValueError(f"{key} 目标与项目绑定不一致")
        else:
            ref = spec if ("session" in spec or "title" in spec) else saved.get(key, {})
        if "cwd" in spec and (
            not isinstance(spec["cwd"], str)
            or not isinstance(ref.get("cwd"), str)
            or Path(ref["cwd"]) != Path(spec["cwd"])
        ):
            raise ValueError("与绑定目录不符")
        row = resolve(key, ref)
        stack.enter_context(sessions.hold(row["key"] + "/" + row["session"]))
        selected[key] = {a: row[a] for a in ("title", "session", "cwd")}
    if args.select:
        output = {"project": args.project, "workers": {**saved, **selected}}
        write(binding, output)
    else:
        output = {"mode": "metadata_only", "published": False, "targets": selected}
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        with ExitStack() as leases:
            main(leases)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(str(exc))
