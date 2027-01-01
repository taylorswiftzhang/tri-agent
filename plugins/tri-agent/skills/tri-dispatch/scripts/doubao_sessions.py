"""Local bindings to existing Doubao desktop conversations. Never store chat contents."""
from collections import Counter
import ctypes
import datetime as dt
from pathlib import Path
import re
import sys
import uuid

import tri_sessions as sessions

SESSIONS = sessions.STATE.parent / "doubao" / "sessions"


def _path(uid):
    if not sessions.valid_id("doubao", uid):
        raise ValueError("请提供完整豆包会话 ID（db-UUID）")
    return SESSIONS / (uid + ".json")


def _check_job(job):
    if not isinstance(job, str) or not re.fullmatch("[0-9a-f]{10}", job):
        raise ValueError("请提供原始的十位任务号")


def _check_title(title):
    if not isinstance(title, str) or not title or title != title.strip() or not title.isprintable():
        raise ValueError("请提供明确的豆包会话昵称，不含控制字符或首尾空白")


def _check_digest(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("无法确认豆包对话标识，请打开已有对话")


def check_workspace(cwd):
    if not sessions.local_workspace(cwd):
        raise ValueError("豆包需要本机工作目录的绝对路径")
    root = Path(cwd)
    if ctypes.windll.kernel32.GetDriveTypeW(root.anchor) not in (2, 3, 6):
        raise ValueError("豆包工作目录必须位于本机磁盘")
    if not root.is_dir() or root.resolve(strict=True) != root:
        raise ValueError("豆包工作目录不可用，请指定实际目录")
    return str(root)


def _save(row):
    row["updated"] = dt.datetime.now().astimezone().isoformat()
    sessions.write(_path(row["session"]), row)


def _read(uid):
    path = _path(uid)
    if path.is_symlink() or not path.is_file():
        raise ValueError("缺少有效的豆包会话登记文件")
    return sessions.read_unique(path)


def _validate(uid, row):
    if (
        not isinstance(row, dict)
        or set(row) != {"session", "title", "cwd", "conversation", "state", "job", "mode", "updated"}
        or row["session"] != uid
        or not sessions.local_workspace(row["cwd"])
        or row["mode"] != "resume"
        or row["state"] not in ("ready", "running", "uncertain")
        or not isinstance(row["updated"], str)
        or dt.datetime.fromisoformat(row["updated"]).tzinfo is None
    ):
        raise ValueError("豆包会话登记无效")
    _check_title(row["title"])
    _check_digest(row["conversation"])
    if uuid.UUID(uid[3:]).version == 5 and uid != _uid(row["conversation"]):
        raise ValueError("登记对话摘要已变化，未改派")
    if row["state"] != "ready":
        _check_job(row["job"])
    elif row["job"] is not None:
        raise ValueError("豆包会话任务号与状态不符")
    return row


def _blocked(row):
    if row["state"] == "running":
        return f"豆包会话已由任务 {row['job']} 占用"
    if row["state"] == "uncertain":
        return f"任务 {row['job']} 结果不确定，请核实任务已结束后显式恢复会话"
    return ""


def _rows(*, strict=True, on_invalid=None, skip_uid=None):
    # glob may silently skip an inaccessible directory. Only a missing catalog is empty.
    try:
        paths = list(SESSIONS.iterdir())
    except FileNotFoundError:
        return
    for path in paths:
        uid = path.stem
        if path.suffix.lower() != ".json" or uid == skip_uid or not sessions.valid_id("doubao", uid):
            continue
        row = None
        try:
            row = _read(uid)
            _validate(uid, row)
        except (ValueError, OSError):
            # An incomplete record may already own the same conversation.
            if strict:
                raise ValueError(f"登记不完整，无法确认豆包对话唯一，请核对 {uid}") from None
            if on_invalid:
                on_invalid(uid, row.get("title") if isinstance(row, dict) else None)
            print(f"登记不完整，跳过 {uid}", file=sys.stderr)
            continue
        yield row


def _name(row):
    return Path(row["cwd"]), row["title"].casefold()


def index(*, on_invalid=None):
    damaged = False

    def invalid(uid, title):
        nonlocal damaged
        damaged = True
        if on_invalid:
            on_invalid(uid, title)

    rows = list(_rows(strict=False, on_invalid=invalid))
    conversations = Counter(row["conversation"] for row in rows)
    names = Counter(map(_name, rows))
    for row in rows:
        why = "存在损坏登记，无法核实豆包对话唯一性" if damaged else _blocked(row)
        if conversations[row["conversation"]] > 1 or names[_name(row)] > 1:
            why = "豆包会话重复登记，请核对本机记录"
        del row["conversation"]
        yield dict(row, source="doubao", blocked=why)


def _check_unique(row):
    for other in _rows(skip_uid=row["session"]):
        if other["conversation"] == row["conversation"]:
            raise ValueError("此豆包对话已登记，不能重复绑定或跨目录复用")
        if _name(other) == _name(row):
            raise ValueError("此目录已登记同名豆包会话，请核对历史或使用新名称")


def _uid(digest):
    return "db-" + str(uuid.uuid5(uuid.NAMESPACE_URL, "tri-agent/doubao/" + digest))


def create(title, cwd):
    """Inspect the selected existing chat once. Persist only its opaque digest."""
    import doubao_ui

    _check_title(title)
    cwd = check_workspace(str(cwd))
    with sessions.hold("doubao-create"):
        selected = doubao_ui.inspect_current()
        if not isinstance(selected, dict) or selected.get("ready") is not True:
            raise ValueError("当前豆包对话尚未就绪")
        _check_digest(selected.get("conversation"))
        uid = _uid(selected["conversation"])
        if _path(uid).exists() or _path(uid).is_symlink():
            raise ValueError("此豆包对话已登记，请使用原会话")
        ref = dict(session=uid, title=title, cwd=cwd)
        row = dict(ref, conversation=selected["conversation"], state="ready", job=None, mode="resume")
        _check_unique(row)
        _save(row)
        return ref


def target(uid):
    """Read a unique local binding, including its status, without inspecting the UI."""
    row = _validate(uid, _read(uid))
    _check_unique(row)
    return row


def reserve(uid, job_id):
    """The worker holds doubao-run/<uid> throughout dispatch and finalization."""
    _path(uid)
    _check_job(job_id)
    with sessions.hold("doubao-state/" + uid):
        row = target(uid)
        if row["state"] != "ready":
            raise ValueError(_blocked(row))
        check_workspace(row["cwd"])
        row.update(state="running", job=job_id)
        _save(row)
        return row


def finish(uid, job_id, success):
    _path(uid)
    _check_job(job_id)
    if type(success) is not bool:
        raise ValueError("须明确指定任务是否成功")
    with sessions.hold("doubao-state/" + uid):
        row = _validate(uid, _read(uid))
        if row["state"] != "running" or row["job"] != job_id:
            raise ValueError("豆包会话与运行中的任务号不符")
        if success:
            row.update(state="ready", job=None)
        else:
            row.update(state="uncertain")
        _save(row)


def release_unsent(uid, job_id):
    """Only for a verified local failure before attempting to send."""
    finish(uid, job_id, True)


def recover(proof):
    if (
        not isinstance(proof, dict)
        or set(proof) != {"session", "job", "verified_idle", "evidence", "next_mode"}
        or proof["verified_idle"] is not True
        or not isinstance(proof["evidence"], str)
        or not proof["evidence"].strip()
        or proof["next_mode"] != "resume"
    ):
        raise ValueError("恢复需指定 session、job、verified_idle=true、核实依据 evidence 和 next_mode=resume")
    uid, job = proof["session"], proof["job"]
    _path(uid)
    _check_job(job)
    with sessions.hold("desktop-queue"), sessions.hold("dsh/" + uid), sessions.hold(
        "status/" + job
    ), sessions.hold("doubao-run/" + uid), sessions.hold("doubao-state/" + uid):
        row = _validate(uid, _read(uid))
        if row["state"] not in ("running", "uncertain") or row["job"] != job:
            raise ValueError("豆包会话与待核实任务号不符")
        row.update(state="ready", job=None)
        _save(row)
    return dict(session=uid, job=job, mode="resume", published=False)
