"""Local session metadata and project bindings. Never read transcript files."""
import datetime as dt
import errno
import hashlib
import json
import msvcrt
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from contextlib import contextmanager, closing
from urllib.parse import unquote, urlsplit

HOME = Path.home()
STATE = Path(os.environ["LOCALAPPDATA"]) / "tri-agent/v2"
UID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
_PREFIX = {"agy": "", "workbuddy": "wb-", "doubao": "db-", "dsh": "(?:wb|db)-"}


def valid_id(key, value):
    """Only IDs usable for a new dispatch."""
    return (
        isinstance(key, str)
        and key in _PREFIX
        and isinstance(value, str)
        and bool(re.fullmatch(_PREFIX[key] + UID, value))
    )


def legacy_id(value):
    return isinstance(value, str) and bool(re.fullmatch("session-" + UID, value))


def record_id(key, value):
    """Old job and binding records remain readable, never dispatchable."""
    return valid_id(key, value) or (key == "dsh" and legacy_id(value))


def read_unique(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("元数据包含重复字段")
        return obj

    try:
        return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    except RecursionError:
        raise ValueError("元数据嵌套过深") from None


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
    )
    tmp = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
        tmp.replace(path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def local_date(text):
    if isinstance(text, bool):
        raise ValueError("无效的时间戳")
    if isinstance(text, (float, int)):
        value = dt.datetime.fromtimestamp(text / 1000, dt.timezone.utc)
    else:
        # Python 3.9 only accepts three or six digits for fractional seconds.
        iso = re.sub(r"\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), text.replace("Z", "+00:00"))
        # Normalize basic UTC offsets for Python 3.9, which silently carries +01:60.
        offset = re.search(r"([+-]\d{2}):?(\d{2})$", iso)
        if offset:
            if int(offset[2]) >= 60:
                raise ValueError("无效的时区偏移")
            iso = iso[: offset.start()] + offset[1] + ":" + offset[2]
        value = dt.datetime.fromisoformat(iso)
    return value.astimezone().isoformat()


def local_workspace(cwd):
    """Check the spelling before any filesystem lookup, including UNC paths."""
    if not isinstance(cwd, str) or not re.match(r"^[A-Za-z]:[\\/]", cwd):
        return False
    parts = Path(cwd).parts[1:]
    return bool(parts) and all(
        not part.endswith((" ", "."))
        and not re.search(r'[\x00-\x1f<>:"|?*\ud800-\udfff]', part)
        and not Path(part).is_reserved()
        for part in parts
    )


def _workspace_uri(uri):
    if re.search(r"[\x00-\x1f]|%(?![0-9A-Fa-f]{2})", uri):
        return ""
    try:
        link = urlsplit(uri)
        if link.scheme != "file" or link.netloc or link.query or link.fragment:
            return ""
        cwd = unquote(link.path, errors="strict").removeprefix("/")
    except ValueError:
        return ""
    return str(Path(cwd)) if local_workspace(cwd) else ""


def _index_text(raw):
    # Keep malformed TEXT distinguishable from a real title without aborting the cursor.
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw


def agy_index(sid=None, desktop=True, *, on_invalid=None):
    origin = "antigravity"
    db = HOME / ".gemini" / origin / "conversation_summaries.db"
    if not db.is_file():
        return
    sql = """SELECT conversation_id, title, last_modified_time, workspace_uris, status, not_fully_idle
             FROM conversation_summaries WHERE COALESCE(parent_conversation_id,'')=''"""
    args = ()
    if sid:
        sql += " AND conversation_id=?"
        args = (sid,)
    try:
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
            conn.text_factory = _index_text
            for uid, title, date, uris, status, busy in conn.execute(sql, args):
                try:
                    if not valid_id("agy", uid) or not isinstance(title, (str, type(None))):
                        raise ValueError("无效的会话信息")
                    workspaces = json.loads(uris or "[]")
                    if not isinstance(workspaces, list) or not all(
                        isinstance(u, str) for u in workspaces
                    ):
                        raise ValueError("无效的工作目录列表")
                    cwd = _workspace_uri(workspaces[0]) if len(workspaces) == 1 else ""
                    stamp = local_date(date)
                except (
                    ValueError,
                    TypeError,
                    AttributeError,
                    OverflowError,
                    OSError,
                    RecursionError,
                ):
                    if on_invalid:
                        on_invalid(uid, title)
                    continue
                why = ""
                if not cwd:
                    why = "需要唯一的本地工作目录"
                elif busy or status not in ("CASCADE_RUN_STATUS_IDLE", "IDLE"):
                    why = "会话尚未空闲"
                yield dict(
                    session=uid,
                    title=title or "",
                    cwd=cwd,
                    updated=stamp,
                    source="app",
                    blocked=why,
                    desktop_busy=bool(
                        desktop and (busy or status not in ("CASCADE_RUN_STATUS_IDLE", "IDLE"))
                    ),
                )
    except sqlite3.Error as exc:
        raise ValueError(f"Antigravity 本地索引不可用 {exc}") from None


def legacy_dsh_index(sid=None, *, on_invalid=None):
    home = Path(os.environ.get("DSH_HOME") or HOME / ".dsh")
    if not home.is_absolute():
        raise ValueError("DSH_HOME 必须使用绝对路径")
    index = home / "storages/session_projcache/sessions"
    # Ignore stale cache entries and never decompress the session logs.
    paths = (home / "sessions").glob("*/" + (sid or "session-*"))
    for path in paths:
        uid = path.name
        if not legacy_id(uid) or not path.is_dir():
            continue
        title = None
        try:
            data = json.loads((index / (uid + ".json")).read_bytes())["record"]
            rows = data["rows"]

            def value(k):
                return rows.get(k, {}).get("val")

            if value("subagent"):
                continue
            title = value("title")
            ident = data["identity"]
            if any(ident.get(k, uid) != uid for k in ("sessionId", "session_id")):
                raise ValueError("会话 ID 与目录不符")
            info = value("sessionListMetadata")
            boundary = value("turnBoundary")
            if info is None:
                info = {}
            if boundary is None:
                boundary = {}
            if info.get("blank"):
                continue
            cwd = ident.get("cwd") or ""
            prompt = info.get("lastPromptAt")
            date = local_date(ident["createdAt"] if prompt in (None, "") else prompt)
            # Escaped unpaired surrogates survive json.loads but break UTF-8 output.
            for field in (title, cwd):
                if isinstance(field, str):
                    field.encode("utf-8")
            current = value("workingDirectory")
            why = ""
            if not local_workspace(cwd):
                cwd, why = "", "没有已记录的本地目录"
            elif current not in (None, "") and (
                not isinstance(current, str) or Path(current) != Path(cwd)
            ):
                why = "当前目录与会话原始目录不一致"
            elif boundary.get("openTurnStartSeq") is not None:
                why = "会话尚未空闲"
            yield dict(
                session=uid,
                title=title if isinstance(title, str) else "",
                cwd=cwd,
                updated=date,
                source="legacy-dsh",
                blocked=why or "旧会话仅供查阅，不能派发",
            )
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
            OverflowError,
            RecursionError,
        ):
            if on_invalid:
                on_invalid(uid, title)
            print(f"索引不完整，跳过 {uid}", file=sys.stderr)


def history(args):
    if args.history == "agy":
        rows = list(agy_index(desktop=True))
    elif args.history == "legacy-dsh":
        rows = list(legacy_dsh_index())
    elif args.history in ("dsh", "workbuddy"):
        from wb_sessions import index

        rows = list(index())
    elif args.history == "doubao":
        from doubao_sessions import index

        rows = list(index())
    else:
        raise ValueError("未知会话来源")

    def match(row):
        return (
            (not args.title or args.title.casefold() in row["title"].casefold())
            and (not args.cwd or (row["cwd"] and Path(row["cwd"]) == args.cwd))
            and (not args.id or row["session"].startswith(args.id))
        )

    rows = sorted(
        (r for r in rows if match(r)),
        key=lambda r: dt.datetime.fromisoformat(r["updated"]),
        reverse=True,
    )
    return {"total": len(rows), "matches": rows[: args.limit]}


def project_file(name):
    if not isinstance(name, str) or not name.strip() or len(name) > 160 or name.strip() != name:
        raise ValueError("请提供非空且不含首尾空白的项目名")
    return STATE / "projects" / (hashlib.sha256(name.encode()).hexdigest() + ".json")


class LockBusy(ValueError):
    """Transient contention. Never interpret this as invalid workflow evidence."""


@contextmanager
def hold(tag):
    folder = STATE / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / hashlib.sha256(tag.encode()).hexdigest()).open("a+b") as f:
        f.seek(0)
        try:
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if (
                exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK)
                and getattr(exc, "winerror", None) != 33
            ):
                raise
            raise LockBusy("另一个 Tri-Agent 任务正在使用该项目或会话") from None
        try:
            yield
        finally:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
