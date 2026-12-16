#!/usr/bin/env bash
set -euo pipefail

# Interactive BIOS/UEFI evidence capture. Each checkpoint is a screenshot
# requested by the operator; this harness does not infer successful boot or
# kiosk launch from elapsed time or QEMU's exit status.
if [[ $# -ne 1 || ! -f "$1" ]]; then
    printf 'Usage: %s /path/to/TruWipe.iso\n' "$0" >&2
    exit 2
fi

iso_path=$(realpath "$1")
script_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
qemu_bin=${QEMU_BIN:-qemu-system-x86_64}
uefi_code=${UEFI_CODE:-/usr/share/OVMF/OVMF_CODE_4M.fd}
uefi_vars_template=${UEFI_VARS_TEMPLATE:-/usr/share/OVMF/OVMF_VARS_4M.fd}
timeout_seconds=${QEMU_BOOT_TIMEOUT:-300}
capture_root=${QEMU_CAPTURE_ROOT:-"$(dirname "$iso_path")/qemu-boot-captures"}

command -v "$qemu_bin" >/dev/null
command -v python3 >/dev/null
test -r "$uefi_code"
test -r "$uefi_vars_template"
mkdir -p "$capture_root"

monitor_dir=$(mktemp -d "${TMPDIR:-/tmp}/twqemu.XXXXXX")
qemu_pid=
cleanup() {
    if [[ -n "$qemu_pid" ]] && kill -0 "$qemu_pid" 2>/dev/null; then
        kill "$qemu_pid" 2>/dev/null || true
        wait "$qemu_pid" 2>/dev/null || true
    fi
    rm -rf -- "$monitor_dir"
}
trap cleanup EXIT INT TERM

capture_checkpoint() {
    local mode=$1 label=$2 directory=$3 socket_path=$4
    read -r -p "$mode: $label. Inspect QEMU, then press Enter to capture (Ctrl-C aborts): "
    python3 "$script_dir/qemu_hmp_capture.py" \
        "$socket_path" "$directory/$label.ppm"
    printf 'Captured %s\n' "$directory/$label.ppm"
}

run_mode() {
    local mode=$1
    shift
    local capture_dir socket_path qemu_status=0
    capture_dir=$(mktemp -d "$capture_root/$mode-XXXXXX")
    socket_path="$monitor_dir/$mode.sock"

    printf '\n%s boot captures: %s\n' "$mode" "$capture_dir"
    printf 'QEMU logs: %s/qemu.log\n' "$capture_dir"
    timeout --foreground --signal=TERM "$timeout_seconds" \
        "$qemu_bin" \
        -machine q35 -m 4096 -smp 2 \
        -cdrom "$iso_path" -boot order=d \
        -snapshot -no-reboot -display gtk \
        -monitor "unix:$socket_path,server=on,wait=off" \
        "$@" >"$capture_dir/qemu.log" 2>&1 &
    qemu_pid=$!

    capture_checkpoint "$mode" grub-menu "$capture_dir" "$socket_path"
    capture_checkpoint "$mode" casper-startup "$capture_dir" "$socket_path"
    capture_checkpoint "$mode" graphical-session "$capture_dir" "$socket_path"
    capture_checkpoint "$mode" truwipe-kiosk "$capture_dir" "$socket_path"

    python3 "$script_dir/qemu_hmp_capture.py" "$socket_path" --quit
    wait "$qemu_pid" || qemu_status=$?
    qemu_pid=
    if [[ $qemu_status -ne 0 && $qemu_status -ne 124 && $qemu_status -ne 143 ]]; then
        printf '%s QEMU exited unexpectedly with status %s. See %s/qemu.log\n' \
            "$mode" "$qemu_status" "$capture_dir" >&2
        return "$qemu_status"
    fi
    printf '%s capture set complete: %s\n' "$mode" "$capture_dir"
}

run_mode BIOS

cp -- "$uefi_vars_template" "$monitor_dir/OVMF_VARS.fd"
run_mode UEFI \
    -drive "if=pflash,format=raw,readonly=on,file=$uefi_code" \
    -drive "if=pflash,format=raw,file=$monitor_dir/OVMF_VARS.fd"

cat <<'EOF'
Manual review required: inspect all BIOS and UEFI screenshots and QEMU logs.
The operator must confirm GRUB selection, Casper progress, desktop/Xorg/Openbox,
and the TruWipe kiosk window. Screenshots are evidence for review, not an
automated assertion that any boot stage or GUI startup succeeded.
EOF
