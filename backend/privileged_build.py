#!/usr/bin/env python3

import argparse
import json
import os
import pwd
import sys
import traceback
from pathlib import Path


# When installed, this file and the backend package will live together
# under /usr/local/lib/truwipe-iso-builder/backend/.
INSTALL_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(INSTALL_ROOT))


class BuildCancelled(Exception):
    pass


def send_event(event_type, **data):
    """Send one machine-readable JSON event to the GUI."""
    payload = {
        "type": event_type,
        **data,
    }
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def parse_arguments():
    parser = argparse.ArgumentParser(
        description="Privileged TruWipe ISO build helper."
    )

    parser.add_argument("--source-iso", required=True)
    parser.add_argument("--truwipe-build", required=True)
    parser.add_argument("--output-iso", required=True)
    parser.add_argument("--project-root", required=True)

    parser.add_argument(
        "--workspace",
        default="/var/lib/truwipe-iso-builder/24-noble",
    )

    parser.add_argument("--cancel-file")
    parser.add_argument("--os-version", default="24.04.4 LTS")
    parser.add_argument("--aggressive-debloat", action="store_true")

    return parser.parse_args()


def main():
    args = parse_arguments()

    if os.geteuid() != 0:
        raise RuntimeError("This helper must run through pkexec.")

    caller_uid_text = os.environ.get("PKEXEC_UID")

    if not caller_uid_text or not caller_uid_text.isdigit():
        raise RuntimeError(
            "Could not identify the user who requested authorization."
        )

    caller_uid = int(caller_uid_text)
    caller = pwd.getpwuid(caller_uid)

    # Import only from this trusted, system-installed backend.
    from backend.config_manager import BuildConfig
    from backend.iso_builder import IsoBuilder

    config = BuildConfig(
        source_iso=Path(args.source_iso),
        truwipe_build=Path(args.truwipe_build),
        output_iso=Path(args.output_iso),
        project_root=Path(args.project_root),
        workspace=Path(args.workspace),
        aggressive_debloat=True,
        os_version=args.os_version,
    )

    def report_progress(value, message):
        if args.cancel_file and Path(args.cancel_file).exists():
            raise BuildCancelled(
                "Cancellation requested. Stopping at a safe checkpoint."
            )

        send_event(
            "progress",
            value=int(value),
            message=str(message),
        )

    def request_debloat_approval(plan):
        if args.cancel_file and Path(args.cancel_file).exists():
            raise BuildCancelled(
                "Build cancelled before debloat plan review."
            )
        send_event("debloat_plan", **plan)
        response_line = sys.stdin.readline()
        if not response_line:
            raise BuildCancelled(
                "Debloating was not approved; no package removal was started."
            )
        try:
            response = json.loads(response_line)
        except json.JSONDecodeError as error:
            raise RuntimeError("Invalid debloat approval response.") from error
        if (
            (args.cancel_file and Path(args.cancel_file).exists())
            or
            response.get("approved") is not True
            or response.get("plan_hash") != plan.get("plan_hash")
        ):
            raise BuildCancelled(
                "Debloating was not approved; no package removal was started."
            )
        return response["plan_hash"]

    if args.cancel_file and Path(args.cancel_file).exists():
        raise BuildCancelled("Build cancelled before starting.")

    send_event("status", message="Authorization successful. Starting builder.")

    builder = IsoBuilder(
        config=config,
        progress_callback=report_progress,
        debloat_approval_callback=(
            request_debloat_approval
        ),
    )

    result = builder.build()
    output_path = Path(result).resolve()

    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise RuntimeError("Builder returned an invalid output ISO.")
    if not builder.recovery_username or not builder.recovery_password:
        raise RuntimeError(
            "The ISO was built without recovery credentials; refusing to "
            "report a successful build."
        )

    # Give the completed ISO back to the user who launched the GUI.
    os.chown(output_path, caller_uid, caller.pw_gid)

    send_event(
        "success",
        path=str(output_path),
        recovery_username=builder.recovery_username,
        recovery_password=builder.recovery_password,
        message="TruWipe custom ISO created successfully.",
    )


if __name__ == "__main__":
    try:
        main()

    except BuildCancelled as error:
        send_event("cancelled", message=str(error))
        sys.exit(130)

    except Exception as error:
        print("TruWipe privileged build failed:", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)

        send_event(
            "error",
            message=str(error),
        )
        sys.exit(1)
