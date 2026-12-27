#!/bin/sh
#
# Compile the Realme C21Y EDK2 platform scaffold.
# This produces an FV only; it is NOT a boot.img and is NOT flashable.
#
# Required:
#   C21Y_ENV=/path/to/edk2-env.sh
#   C21Y_FD_BASE=... (must be measured from C21Y cboot before any device use)
# Optional:
#   C21Y_FD_SIZE=0x400000
#   C21Y_FD_BLOCKS=0x400
#   C21Y_BUILD_MODE=DEBUG|RELEASE
#   C21Y_ENABLE_XNU=1 and C21Y_UNIXNU=/path/to/UniXNU to compile/link loader
#
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
MODE=${C21Y_BUILD_MODE:-DEBUG}
XNU=${C21Y_ENABLE_XNU:-0}
: "${C21Y_ENV:?Set C21Y_ENV to a prepared EDK2 environment script}"
: "${C21Y_FD_BASE:?Set C21Y_FD_BASE only after measuring C21Y cboot relocation address}"

case "$MODE" in DEBUG|RELEASE) ;; *) echo "MODE must be DEBUG or RELEASE" >&2; exit 2;; esac
case "$XNU" in 0|1) ;; *) echo "C21Y_ENABLE_XNU must be 0 or 1" >&2; exit 2;; esac
case "$C21Y_FD_BASE" in 0x[0-9a-fA-F]*|[0-9]*) ;; *) echo "Invalid C21Y_FD_BASE" >&2; exit 2;; esac

export BBK_A2_REPO="$ROOT"
export BBK_A2_DEPS=${C21Y_DEPS:-$HOME/c21y-uefi}
if [ "$XNU" = 1 ]; then
  : "${C21Y_UNIXNU:?Set C21Y_UNIXNU to a UniXNU checkout with DarwinBoot submodule}"
  export BBK_A2_UNIXNU="$C21Y_UNIXNU"
else
  unset BBK_A2_UNIXNU || true
fi
. "$C21Y_ENV"

OUT="$ROOT/build-c21y"
BUILD_DIR="${WORKSPACE}/Build/c21yPkg/${MODE}_CLANGDWARF"
mkdir -p "$OUT"

echo "== Compiling C21Y EDK2 scaffold (XNU integration=$XNU; not bootable) =="
build -a AARCH64 -t CLANGDWARF -b "$MODE" -p c21yPkg/c21y.dsc -n "${C21Y_JOBS:-2}" \
  -D C21Y_ENABLE_XNU="$XNU" \
  -D FD_BASE="$C21Y_FD_BASE" \
  -D FD_SIZE="${C21Y_FD_SIZE:-0x400000}" \
  -D FD_BLOCKS="${C21Y_FD_BLOCKS:-0x400}"

FD="$BUILD_DIR/FV/SILICIUM_UEFI.fd"
test -s "$FD"
NAME=realme-c21y-uefi-scaffold.fd
if [ "$XNU" = 1 ]; then
  for efi in \
    UniXNUPkg/Application/UniXNU/UniXNU/OUTPUT/UniXNU.efi \
    UniXNUPkg/Driver/UniXNUDxe/UniXNUDxe/OUTPUT/UniXNUDxe.efi \
    UniXNUPkg/Driver/UniXNURamDiskDxe/UniXNURamDiskDxe/OUTPUT/UniXNURamDiskDxe.efi \
    DarwinBootPkg/Driver/DarwinBoot/OUTPUT/DarwinBoot.efi; do
    test -s "$BUILD_DIR/AARCH64/$efi"
  done
  NAME=realme-c21y-xnu-COMPILE-ONLY.fd
fi
cp "$FD" "$OUT/$NAME"
printf '%s\n' "Built: $OUT/$NAME" \
  "WARNING: compile success does not validate cboot handoff, memory map, or boot safety." \
  "DO NOT package or flash this scaffold."

