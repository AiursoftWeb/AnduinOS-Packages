"""Fixed Polkit entry point. No caller-supplied commands, keys or APT options."""
import argparse
import json
import os
from pathlib import Path

from . import jobs
from .license_gate import require_pro_license_exact
from .manifest import require


def main(argv=None):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    command = sub.add_parser("prepare")
    command.add_argument("file", type=Path)
    command.add_argument("--allow-foreign-removals", action="store_true")
    command.add_argument("--bypass-payment", action="store_true")
    command = sub.add_parser("start")
    command.add_argument("job")
    command.add_argument("plan")
    command.add_argument("--bypass-payment", action="store_true")
    command = sub.add_parser("run")
    command.add_argument("job")
    command.add_argument("--bypass-payment", action="store_true")
    sub.add_parser("discard").add_argument("job")
    args = parser.parse_args(argv)
    bypass_payment = bool(getattr(args, "bypass_payment", False))
    try:
        require(os.geteuid() == 0, "Administrator authorization is required")
        uid = int(os.environ.get("PKEXEC_UID", "0"))
        # Do not inherit custom Python/APT/loader/configuration settings from callers.
        os.environ.clear()
        os.environ.update(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root", LANG="C.UTF-8",
                          LC_ALL="C.UTF-8", DEBIAN_FRONTEND="noninteractive")
        os.umask(0o022)
        if args.action in {"prepare", "start", "run"}:
            require_pro_license_exact(bypass_payment=bypass_payment)
        if args.action == "run":
            require(uid == 0, "Only the authorized installer can run a package transaction")
            from .install import execute
            return execute(args.job)
        if args.action == "prepare":
            result = jobs.prepare(args.file, uid, allow_foreign_removals=True) if args.allow_foreign_removals else jobs.prepare(args.file, uid)
        elif args.action == "start":
            result = jobs.start(args.job, args.plan, uid, bypass_payment=bypass_payment) if bypass_payment else jobs.start(args.job, args.plan, uid)
        else: result = jobs.discard(args.job, uid)
        print(json.dumps(result, indent=2))
        return 2 if args.action == "start" and result["state"] in {"blocked", "partial", "interrupted", "failed"} else 0
    except Exception as error:
        print(json.dumps({"state": "blocked", "blockers": [str(error)]}))
        return 2
