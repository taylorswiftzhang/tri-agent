"""Local registrations for independent WorkBuddy Code CLI sessions. No model calls."""
import ctypes
import datetime as dt
from pathlib import Path
import re
import sys
import uuid

import tri_sessions as sessions

SESSIONS = sessions.STATE.parent / "workbuddy" / "sessions"


def _path(uid):
    if not sessions.valid_id("workbuddy", uid):
        raise ValueError("请提供完整 WorkBuddy Code 会话 ID（wb-UUID）")
    return SESSIONS / (uid + ".json")


def _check_job(job):
    if not isinstance(job, str) or not re.fullmatch("[0-9a-f]{10}", job):
        raise ValueError("请提供原始的十位任务号")


def _check_title(title):
    if not isinstance(title, str) or not title or title != title.strip() or not title.isprintable():
        raise ValueError("请提供明确的会话名，不含控制字符或首尾空白")


def check_workspace(cwd):
    if not sessions.local_workspace(cwd):
        raise ValueError("WorkBuddy Code 需要本机工作目录的绝对路径")
    root = Path(cwd)
    # A mapped network drive also has a drive letter. Check before probing files.
    if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) not in (2, 3, 6):
        raise ValueError("WorkBuddy Code 工作目录必须位于本机磁盘")
    if not root.is_dir() or root.resolve(strict=True) != root:
        raise ValueError("WorkBuddy Code 工作目录不可用，请指定实际目录")
    return str(root)


def _save(row):
    row["updated"] = dt.datetime.now().astimezone().isoformat()
    sessions.write(_path(row["session"]), row)


def _load(uid):
    path = _path(uid)
    if path.is_symlink() or not path.is_file():
        raise ValueError("缺少有效的 WorkBuddy Code 会话登记文件")
    return sessions.read_unique(path)


def _validate(uid, row):
    title = row.get("title") if isinstance(row, dict) else None
    _check_title(title)
    if (
        set(row) != {"session", "title", "cwd", "state", "job", "mode", "updated"}
        or row["session"] != uid
        or not sessions.local_workspace(row["cwd"])
        or row["mode"] not in ("new", "resume")
        or row["state"] not in ("ready", "running", "uncertain")
        or not isinstance(row["updated"], str)
        or dt.datetime.fromisoformat(row["updated"]).tzinfo is None
    ):
        raise ValueError("WorkBuddy Code 会话登记无效")
    if row["state"] != "ready":
        _check_job(row["job"])
    elif row["job"] is not None:
        raise ValueError("WorkBuddy Code 会话任务号与状态不符")
    return row


def _blocked(row):
    if row["state"] == "running":
        return f"WorkBuddy Code 会话已由任务 {row['job']} 占用"
    if row["state"] == "uncertain":
        return f"任务 {row['job']} 结果不确定，请核实任务已结束后显式恢复会话"
    return ""


def index(*, on_invalid=None):
    for path in SESSIONS.glob("wb-*.json"):
        uid = path.stem
        if not sessions.valid_id("workbuddy", uid):
            continue
        row = None
        try:
            row = _load(uid)
            _validate(uid, row)
        except (ValueError, OSError):
            if on_invalid:
                on_invalid(uid, row.get("title") if isinstance(row, dict) else None)
            print(f"登记不完整，跳过 {uid}", file=sys.stderr)
            continue
        yield dict(row, source="workbuddy", blocked=_blocked(row))


def create(title, cwd):
    """Register only. The first successful CLI run establishes the remote context."""
    _check_title(title)
    cwd = check_workspace(str(cwd))
    uid = "wb-" + str(uuid.uuid4())

    def check_duplicate(other_id, other_title):
        if isinstance(other_title, str) and other_title.strip().casefold() == title.casefold():
            raise ValueError("同名会话登记损坏，请先核实原记录")

    with sessions.hold("workbuddy-create"):
        if _path(uid).exists() or _path(uid).is_symlink():
            raise ValueError("会话 ID 已存在")
        for existing in index(on_invalid=check_duplicate):
            if existing["title"].casefold() == title.casefold() and Path(existing["cwd"]) == Path(cwd):
                raise ValueError("此目录已登记同名 WorkBuddy Code 会话，请核对历史或使用新名称")
        ref = dict(session=uid, title=title, cwd=cwd)
        _save(dict(ref, state="ready", job=None, mode="new"))
        return ref


def reserve(uid, job_id):
    """Persist the reservation before invoking the CLI. Never expire or retry it."""
    _check_job(job_id)
    _path(uid)
    with sessions.hold("workbuddy-state/" + uid):
        row = _validate(uid, _load(uid))
        if row["state"] != "ready":
            raise ValueError(_blocked(row))
        check_workspace(row["cwd"])
        row.update(state="running", job=job_id)
        _save(row)
        return {key: row[key] for key in ("session", "mode", "cwd", "title")}


def finish(uid, job_id, success):
    _check_job(job_id)
    _path(uid)
    if type(success) is not bool:
        raise ValueError("须明确指定任务是否成功")
    with sessions.hold("workbuddy-state/" + uid):
        row = _validate(uid, _load(uid))
        if row["state"] != "running" or row["job"] != job_id:
            raise ValueError("会话与运行中的任务号不符")
        if success:
            row.update(state="ready", mode="resume", job=None)
        else:
            row.update(state="uncertain")
        _save(row)


def release_unsent(uid, job_id):
    """A local precondition failed before the CLI was invoked. Preserve mode."""
    _check_job(job_id)
    with sessions.hold("workbuddy-state/" + uid):
        row = _validate(uid, _load(uid))
        if row["state"] != "running" or row["job"] != job_id:
            raise ValueError("WorkBuddy reservation does not match")
        row.update(state="ready", job=None)
        _save(row)


def recover(proof):
    """Require explicit confirmation of CLI exit and of whether the UUID exists."""
    if (
        not isinstance(proof, dict)
        or set(proof) != {"session", "job", "verified_idle", "evidence", "next_mode"}
        or proof["verified_idle"] is not True
        or not isinstance(proof["evidence"], str)
        or not proof["evidence"].strip()
        or proof["next_mode"] not in ("new", "resume")
    ):
        raise ValueError("恢复需指定 session、job、verified_idle=true、核实依据 evidence 和 next_mode")
    uid, job = proof["session"], proof["job"]
    _path(uid)
    _check_job(job)
    with sessions.hold("desktop-queue"), sessions.hold("dsh/" + uid), sessions.hold(
        "status/" + job
    ), sessions.hold("workbuddy-run/" + uid), sessions.hold("workbuddy-state/" + uid):
        row = _validate(uid, _load(uid))
        if row["state"] not in ("running", "uncertain") or row["job"] != job:
            raise ValueError("会话与待核实任务号不符")
        if row["mode"] == "resume" and proof["next_mode"] != "resume":
            raise ValueError("已有会话不能改成首次启动")
        row.update(state="ready", job=None, mode=proof["next_mode"])
        _save(row)
    return dict(session=uid, job=job, mode=row["mode"], published=False)
