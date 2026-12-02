"""Root-only JSON-lines entry point for the installer executor."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

try:
    from anduinos_license.crypto import LicenseVerificationError, verify_signed_license
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[2] / "anduinos-license-client" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license.crypto import LicenseVerificationError, verify_signed_license

from installer_core.executor import InstallerExecutor
from installer_core.encryption import read_encryption_credentials
from installer_core.destructive_test import (
    GUIDED_TEST_ENVIRONMENT,
    GUIDED_TEST_FLAG,
    execution_policy,
    require_disposable_guided_vm,
)
from installer_core.model import EncryptionMode, InstallPlan
from installer_core.mount_namespace import isolate_mount_namespace
from installer_core.validation import (
    ExecutionPolicy,
    validate_plan_for_execution,
)


def emit(event: dict[str, object]) -> None:
    print(json.dumps(event, ensure_ascii=False), flush=True)


def read_optional_signed_license(stream) -> dict[str, str] | None:
    """Read one optional bounded signed-license line from stdin and verify it."""
    line = stream.readline(16385)
    if not line:
        return None
    if len(line) > 16384:
        raise ValueError("Signed license payload exceeds maximum size")
    try:
        wrapper = json.loads(line)
    except ValueError:
        raise ValueError("Invalid signed license envelope") from None
    if not isinstance(wrapper, dict) or set(wrapper) != {"signed_license"}:
        raise ValueError("Invalid signed license envelope")
    try:
        verified = verify_signed_license(wrapper["signed_license"])
    except LicenseVerificationError as error:
        raise ValueError(f"Invalid signed license: {error}") from None
    return verified.to_dict()


def main() -> int:
    if os.geteuid() != 0:
        emit({"event": "complete", "error": "Executor must run as root"})
        return 1
    credentials = None
    try:
        policy = execution_policy(sys.argv[1:], dict(os.environ))
        isolate_mount_namespace()
        line = sys.stdin.readline()
        if not line:
            raise ValueError("No installation plan was provided")
        plan = InstallPlan.from_dict(json.loads(line))
        if policy in (ExecutionPolicy.GUIDED_DESTRUCTIVE_TEST, ExecutionPolicy.GUIDED_DESTRUCTIVE_TEST_PRO):
            require_disposable_guided_vm(plan)
        validate_plan_for_execution(plan, policy)
        if plan.storage.encryption is EncryptionMode.LUKS2:
            credentials = read_encryption_credentials(sys.stdin)
        signed_license = read_optional_signed_license(sys.stdin)
        if signed_license is not None and policy not in (
            ExecutionPolicy.PRO,
            ExecutionPolicy.GUIDED_DESTRUCTIVE_TEST_PRO,
        ):
            raise ValueError("Signed license requires Pro execution policy")

        executor = InstallerExecutor(
            lambda message: emit({"event": "log", "message": message}),
            lambda step, done, total: emit(
                {
                    "event": "progress",
                    "step": step,
                    "done": done,
                    "total": total,
                }
            ),
            lambda step, status, message: emit(
                {
                    "event": "step-status",
                    "step": step,
                    "status": status.value,
                    "message": message,
                }
            ),
            execution_policy=policy,
        )
        result = executor.run(
            plan,
            encryption_credentials=credentials,
            signed_license=signed_license,
        )
        if not result.succeeded:
            error = next(
                (
                    item.message
                    for item in reversed(result.results)
                    if item.message
                ),
                "Installation failed",
            )
            emit({"event": "complete", "error": error})
            return 1
        emit({"event": "complete", "error": ""})
        return 0
    except Exception as error:
        emit({"event": "complete", "error": str(error)})
        return 1
    finally:
        if credentials is not None:
            credentials.clear()


if __name__ == "__main__":
    raise SystemExit(main())
