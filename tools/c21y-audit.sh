#!/system/bin/sh
# Read-only Android hardware audit for RMX3261 / UMS512.
# Run as the ordinary Termux user; Magisk su is used only for bounded reads.
set -u
umask 077

downloads=0
case "${1:-}" in
  "") ;;
  --downloads) downloads=1 ;;
  *) printf 'Usage: sh c21y-audit.sh [--downloads]\n' >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || exit 2
if ! command -v su >/dev/null 2>&1 || [ "$(su -c 'id -u' 2>/dev/null)" != 0 ]; then
  printf 'Magisk root is unavailable. Grant Termux superuser access, then retry.\n' >&2
  exit 1
fi
if [ -z "${HOME:-}" ] || [ ! -d "$HOME" ]; then
  printf 'Run this script from Termux.\n' >&2
  exit 1
fi

out=$(mktemp -d "$HOME/c21y-audit.XXXXXX") || exit 1
report="$out/c21y-audit.txt"
: > "$report" || exit 1

section() {
  title=$1
  cmd=$2
  printf '\n===== %s =====\n' "$title" >> "$report"
  printf 'Reading %s...\n' "$title"
  su -c "$cmd" >> "$report" 2>&1
  status=$?
  printf '\n[exit=%s]\n' "$status" >> "$report"
}

printf 'C21Y read-only hardware audit v1\nCaptured UTC: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$report"
printf 'Runtime Android evidence only; not a verified firmware handoff or safe UEFI map.\n' >> "$report"

section 'Identity and OS (allowlisted properties)' '
for key in ro.product.manufacturer ro.product.model ro.product.device ro.product.board ro.board.platform ro.hardware ro.boot.hardware ro.soc.manufacturer ro.soc.model ro.product.cpu.abilist ro.build.version.release ro.build.version.sdk ro.build.version.security_patch ro.hardware.egl ro.hardware.vulkan ro.opengles.version; do
  value=$(getprop "$key")
  printf "%s=%s\n" "$key" "${value:-[unavailable]}"
done
uname -m
uname -r
'

section 'CPU and RAM' '
grep -E "^(processor|CPU architecture|CPU implementer|CPU variant|CPU part|CPU revision|Hardware)[[:space:]]*:" /proc/cpuinfo
for f in /sys/devices/system/cpu/present /sys/devices/system/cpu/possible /sys/devices/system/cpu/online; do
  printf "%s: " "$f"; cat "$f"
done
grep -E "^(MemTotal|MemAvailable|SwapTotal|CmaTotal|CmaFree):" /proc/meminfo
'

section 'Live device tree: memory cells and reservations (big-endian bytes)' '
dt=/proc/device-tree
[ -d "$dt" ] || dt=/sys/firmware/devicetree/base
[ -d "$dt" ] || { echo "Live device tree unavailable"; exit 1; }
bytes() {
  if [ -r "$1" ]; then
    printf "%s:\n" "${1#"$dt"/}"
    od -An -v -tx1 "$1"
  fi
}
for prop in model compatible; do
  if [ -r "$dt/$prop" ]; then
    printf "%s: " "$prop"; tr "\000" " " < "$dt/$prop"; printf "\n"
  fi
done
bytes "$dt/#address-cells"
bytes "$dt/#size-cells"
for node in "$dt"/memory "$dt"/memory@*; do
  [ -d "$node" ] || continue
  bytes "$node/reg"
done
if [ -d "$dt/reserved-memory" ]; then
  bytes "$dt/reserved-memory/#address-cells"
  bytes "$dt/reserved-memory/#size-cells"
  bytes "$dt/reserved-memory/ranges"
  for node in "$dt"/reserved-memory/*; do
    [ -d "$node" ] || continue
    printf "node: %s\n" "${node#"$dt"/}"
    for prop in reg size alignment alloc-ranges; do bytes "$node/$prop"; done
    for prop in no-map reusable; do
      [ ! -e "$node/$prop" ] || printf "%s present\n" "$prop"
    done
  done
else
  echo "reserved-memory unavailable"
fi
'

section 'Linux physical memory resource map' 'cat /proc/iomem'

section 'Live FDT size and SHA-256 only' '
if [ -r /sys/firmware/fdt ]; then
  wc -c < /sys/firmware/fdt
  sha256sum /sys/firmware/fdt
else
  echo "Raw FDT unavailable"; exit 1
fi
'

section 'Display geometry and framebuffer sysfs' '
wm size
wm density
for fb in /sys/class/graphics/fb*; do
  [ -d "$fb" ] || continue
  for prop in name virtual_size stride bits_per_pixel modes; do
    if [ -r "$fb/$prop" ]; then
      printf "%s: " "$fb/$prop"; cat "$fb/$prop"
    fi
  done
done
for connector in /sys/class/drm/card*-*; do
  [ -d "$connector" ] || continue
  for prop in status modes; do
    if [ -r "$connector/$prop" ]; then
      printf "%s: " "$connector/$prop"; cat "$connector/$prop"
    fi
  done
done
'

section 'Graphics renderer and reported Vulkan features' '
dumpsys SurfaceFlinger | grep -E "^[[:space:]]*GLES:"
pm list features | grep -E "^feature:android\.hardware\.vulkan\."
'

section 'Storage size and partition inventory (names/sizes only)' '
cat /proc/partitions
for disk in /sys/block/mmcblk0 /sys/block/sda; do
  [ -d "$disk" ] || continue
  for prop in size queue/logical_block_size queue/physical_block_size; do
    if [ -r "$disk/$prop" ]; then
      printf "%s: " "$disk/$prop"; cat "$disk/$prop"
    fi
  done
done
for path in /dev/block/by-name /dev/block/bootdevice/by-name; do
  if [ -d "$path" ]; then
    printf "Partition names (%s):\n" "$path"
    ls -1 "$path"
    break
  fi
done
'

section 'UART and interrupt controller candidates from live tree' '
dt=/proc/device-tree
[ -d "$dt" ] || dt=/sys/firmware/devicetree/base
[ -d "$dt" ] || exit 1
if [ -r "$dt/chosen/stdout-path" ]; then
  printf "chosen/stdout-path: "; tr "\000" " " < "$dt/chosen/stdout-path"; printf "\n"
fi
# The name patterns select controller nodes, not arbitrary device properties.
find "$dt/" -type d \( -name "serial@*" -o -name "interrupt-controller@*" -o -name "timer@*" \) | while IFS= read -r node; do
  printf "node: %s\n" "${node#"$dt"/}"
  for prop in compatible status; do
    if [ -r "$node/$prop" ]; then
      printf "%s: " "$prop"; tr "\000" " " < "$node/$prop"; printf "\n"
    fi
  done
  if [ -r "$node/reg" ]; then
    printf "reg (big-endian bytes):\n"; od -An -v -tx1 "$node/reg"
  fi
done
'

printf '\nEnd of audit. Missing or zeroed kernel values are not evidence of absence.\n' >> "$report"
printf '\nReport saved: %s\n' "$report"
printf 'Size (bytes): '; wc -c < "$report"
if [ "$downloads" -eq 1 ]; then
  dest="$HOME/storage/downloads/c21y-audit-${out##*.}.txt"
  if [ -d "$HOME/storage/downloads" ] && [ ! -e "$dest" ] && cp "$report" "$dest"; then
    printf 'Copy in Android Download: %s\n' "${dest##*/}"
  else
    printf 'Download copy failed; original report is intact. Run termux-setup-storage and copy it manually.\n' >&2
  fi
fi
printf 'Review the report before sharing privately; nothing was uploaded.\n'
