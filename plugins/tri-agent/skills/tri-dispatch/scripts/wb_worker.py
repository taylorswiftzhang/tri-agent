"""One hidden, short-lived WorkBuddy Code process per approved job. No receiver daemon."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import autodispatch as auto
import desktop
import handoff
import tri_sessions as sessions
import wb_files
import wb_runtime as wb
import wb_sessions
import doubao_sessions
import doubao_ui as db


def fingerprint(item):
    data = [
        item[k]
        for k in (
            "root",
            "session",
            "title",
            "folder",
            "token",
            "instance",
            "scope",
            "readonly",
            "provider",
            "model",
        )
    ]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def stage(ident, cleanup):
    # Only a direct pipe from the publisher can release this worker. The legacy
    # receiver does not receive a pending packet, even on publication failure.
    proc = sp.Popen(
        [sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "wb_worker.py"), ident],
        stdin=sp.PIPE,
        stdout=sp.DEVNULL,
        stderr=sp.DEVNULL,
        cwd=HERE,
        creationflags=sp.CREATE_NO_WINDOW,
        env=wb.clean_env(os.environ),
    )
    cleanup.callback(proc.stdin.close)
    return proc


def release(proc, job, task, previous):
    body = dict(
        task=task,
        previous=previous,
        check=fingerprint(job["workers"]["dsh"]),
        expires=job["expires"],
        deadline=job["deadline"],
    )
    proc.stdin.write(json.dumps(body, ensure_ascii=False).encode())
    proc.stdin.close()


def current(ident, ticket):
    job = auto.read(auto.OUT / (ident + ".json"))
    if (
        not isinstance(job, dict)
        or job["id"] != ident
        or not job.get("published")
        or job.get("verified_closed")
        or job.get("ok")
    ):
        raise wb.Failure("stale_job")
    item = job["workers"]["dsh"]
    if (
        not sessions.valid_id("dsh", item["session"])
        or item.get("provider") != auto.implementation(item["session"])["provider"]
        or item.get("model") != wb.MODEL
        or ticket["check"] != fingerprint(item)
        or ticket["deadline"] != job["deadline"]
        or ticket["expires"] != job["expires"]
    ):
        raise wb.Failure("stale_job")
    root = Path(item["root"])
    dest = root / ".tri-agent" / (ident + "-dsh")
    if (
        dest != Path(item["folder"])
        or root.resolve(strict=True) != root
        or dest.resolve(strict=True) != dest
    ):
        raise wb.Failure("stale_job")
    handoff.normal(dest.parent)
    handoff.normal(dest)
    if os.path.lexists(dest / "reply.txt"):
        raise wb.Failure("stale_job")
    if ticket.get("previous") is not None:
        ref = handoff.normal(dest / "previous.txt")
        if ref.stat().st_size > 8192 or ref.read_bytes() != ticket["previous"].encode("utf8"):
            raise wb.Failure("stale_job")
    return job, item


def record(path, body):
    for retry in range(6):
        try:
            if auto.read(path, {}).get("instance") != body["instance"]:
                raise wb.Failure("stale_job")
            desktop.write(path, body)
            return
        except PermissionError:
            if retry == 5:
                raise
            time.sleep(0.02 * (retry + 1))


def execute(ident, ticket):
    job, item = current(ident, ticket)
    uid = item["session"]
    rc = auto.ROOT / "receipts" / (ident + "-dsh.json")
    rc.parent.mkdir(exist_ok=True, parents=True)
    handoff.normal(rc.parent)
    stamp = auto.now()
    if stamp >= job["deadline"]:
        return 1
    claim = dict(
        id=ident,
        key="dsh",
        instance=item["instance"],
        session=uid,
        started=stamp,
        provider=item["provider"],
        requested_effort=wb.EFFORT,
        model=wb.MODEL,
        status="claim",
    )
    with rc.open("x", encoding="utf8") as dst:
        json.dump(claim, dst)
    sent = False
    verified = False
    is_db = item["provider"] == db.PROVIDER
    registry = doubao_sessions if is_db else wb_sessions
    try:
        with sessions.hold(("doubao-run/" if is_db else "workbuddy-run/") + uid):
            ref = registry.reserve(uid, ident)
            try:
                if ref["title"] != item["title"] or Path(ref["cwd"]) != Path(item["root"]):
                    raise wb.Failure("stale_job")
                prompt, guard = wb_files.prepare(job, item, ticket["task"], ticket.get("previous"))
                deadline = dt.datetime.fromisoformat(job["expires"]).timestamp()
                current(ident, ticket)
                if auto.now() >= job["deadline"] or deadline - time.time() <= 1:
                    raise wb.Failure("stale_job")
                sent = True
                if is_db:
                    try:
                        raw, model = db.infer(
                            dict(ref, instance=item["instance"], deadline=job["deadline"]),
                            prompt,
                            deadline - time.time(),
                        )
                    except db.Unsent as exc:
                        sent = False
                        raise wb.Failure("doubao_unsent") from exc
                    except db.Unknown as exc:
                        raise wb.Failure("doubao_unconfirmed") from exc
                    if not db.highest(model):
                        raise wb.Failure("model_mismatch")
                    claim["model_source"] = "desktop_selector"
                else:
                    raw, model = wb.infer(ref, prompt, deadline - time.time())
                claim.update(reported_model=model, mode=ref["mode"])
                verified = True
                job, item = current(ident, ticket)
                if auto.read(rc).get("status") != "claim":
                    raise wb.Failure("stale_job")
                answer = wb_files.deliver(job, item, guard, raw, evidence=claim)
                reply = (item["token"] + "\n" + answer).encode("utf8")
                if len(reply) > 8192 or time.time() >= deadline:
                    raise wb.Failure("invalid_delivery")
                with (Path(item["folder"]) / "reply.txt").open("xb") as fh:
                    fh.write(reply)
                claim["status"] = "accepted"
            finally:
                # A verified model response establishes the session even if file
                # validation later refuses its output. Never silently start over.
                if sent:
                    registry.finish(uid, ident, verified)
                else:
                    registry.release_unsent(uid, ident)
    except Exception as exc:
        claim["status"] = "unconfirmed" if sent and not verified else "failed"
        claim["reason"] = exc.code if isinstance(exc, wb.Failure) else "invalid_delivery"
    claim["finished"] = auto.now()
    record(rc, claim)
    return int(claim["status"] != "accepted")


def main():
    if len(sys.argv) != 2 or not re.fullmatch(r"[0-9a-f]{10}", sys.argv[1]):
        return 2
    raw = sys.stdin.buffer.read(65001)
    if not raw or len(raw) > 65000:
        return 2
    return execute(sys.argv[1], json.loads(raw.decode("utf8"), object_pairs_hook=auto._unique_fields))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(1)
