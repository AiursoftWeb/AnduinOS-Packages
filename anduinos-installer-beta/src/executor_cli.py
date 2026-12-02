"""Root-only JSON-lines entry point for the installer executor."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys

try:
    from anduinos_license.code import try_normalize_code
    from anduinos_license.crypto import LicenseVerificationError, verify_signed_license
except ModuleNotFoundError:
    _license_src = Path(__file__).resolve().parents[2] / "anduinos-license-client" / "src"
    if str(_license_src) not in sys.path:
        sys.path.insert(0, str(_license_src))
    from anduinos_license.code import try_normalize_code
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


def read_optional_pro_activation(stream) -> tuple[str | None, dict[str, str] | None]:
    """Read one optional bounded Pro activation line from stdin.

    Accepts either ``{"pro_activation_code": "XXXXX-XXXXX-XXXXX-XXXXX"}``
    (for Step B online activation with real target hostname + offline fallback)
    or ``{"signed_license": {...}}`` (pre-signed envelope).
    """
    line = stream.readline(16385)
    if not line:
        return None, None
    if len(line) > 16384:
        raise ValueError("Pro activation payload exceeds maximum size")
    try:
        wrapper = json.loads(line)
    except ValueError:
        raise ValueError("Invalid Pro activation payload") from None
    if not isinstance(wrapper, dict):
        raise ValueError("Invalid Pro activation payload")
    keys = set(wrapper)
    if keys == {"pro_activation_code"}:
        raw_code = wrapper["pro_activation_code"]
        if not isinstance(raw_code, str):
            raise ValueError("Invalid Pro activation code")
        normalized = try_normalize_code(raw_code)
        if normalized is None:
            raise ValueError("Invalid Pro activation code format")
        return normalized, None
    if keys == {"signed_license"}:
        try:
            verified = verify_signed_license(wrapper["signed_license"])
        except LicenseVerificationError as error:
            raise ValueError(f"Invalid signed license: {error}") from None
        return None, verified.to_dict()
    raise ValueError("Invalid Pro activation payload")


def read_optional_signed_license(stream) -> dict[str, str] | None:
    """Backward-compatible helper returning only a verified signed license."""
    _code, signed = read_optional_pro_activation(stream)
    return signed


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
        pro_activation_code, signed_license = read_optional_pro_activation(sys.stdin)
        if (pro_activation_code is not None or signed_license is not None) and policy not in (
            ExecutionPolicy.PRO,
            ExecutionPolicy.GUIDED_DESTRUCTIVE_TEST_PRO,
        ):
            raise ValueError("Pro activation requires Pro execution policy")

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
            pro_activation_code=pro_activation_code,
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
