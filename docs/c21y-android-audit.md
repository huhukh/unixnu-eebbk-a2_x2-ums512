# C21Y: collect runtime evidence from Android
The collector targets the Realme C21Y RMX3261, running its existing Android OS with Magisk root. It does not flash, reboot, change properties, read partition contents, upload or modify firmware. Run it on the actual target handset, not an emulator or another phone.

## Run on the phone

Install a maintained Termux distribution, open it on the C21Y, and run:

```sh
pkg install curl
termux-setup-storage
curl -fL https://raw.githubusercontent.com/huhukh/unixnu-eebbk-a2_x2-ums512/dc841ef028133fd244900240efb3f0b75d51343f/tools/c21y-audit.sh -o c21y-audit.sh && sh c21y-audit.sh --downloads
```

Grant Termux shared-storage access and Magisk superuser access when prompted. The download is pinned to the collector's commit; inspect the script before executing it. If shared storage is unavailable, omit `--downloads` and the report remains in Termux's private home directory. This does not require ADB, a PC, or separate firmware files.

## Evidence and limitations

The single small text report collects an allowlisted device/OS property set, CPU and RAM observations, live DT memory/reserved-memory cells, Linux iomem, live FDT byte count/hash, display geometry/framebuffer information, renderer and advertised Vulkan features, disk size and partition names, and selected UART/interrupt/timer candidate properties. An unavailable, zeroed, or denied value is not proof of absence. Root does not guarantee every kernel interface is readable.

The live DT properties are displayed as raw big-endian bytes (decode using the respective parent node address/size cell counts). The recorded Android memory map is **not** a UEFI allocation map, and the running device tree does not disclose the original loader's x0 handoff pointer. A framebuffer sysfs geometry is not evidence of a working UEFI GOP; a reported Vulkan feature is not proof of XNU GPU support. The collector does not establish safe FD placement, the exact cboot handoff, or firmware ownership.

## Share only the reviewed report

The collector generates no raw boot image, full FDT, partition dump, boot arguments, full property dump, application inventory, or user files. It does not intentionally collect serial numbers, IMEI, MAC or account details. Review the text before sharing; do not commit it to this public repository or publish unreviewed device diagnostics. Send the reviewed small text file privately to the port researcher. If needed, the next stage can selectively request additional evidence rather than large dumps.

## Validation

Verified on a development host with an injected mock `su`: POSIX shell syntax (including all inner probe commands), nine sections, command-error recording, report copying, rejection without root, and rejection of unknown options. Not yet executed on RMX3261; Android/Toybox compatibility and hardware results remain pending.

The existing C21Y UEFI scaffold is non-functional until its memory ownership and loader handoff are established. Do not flash any build based on this audit.
