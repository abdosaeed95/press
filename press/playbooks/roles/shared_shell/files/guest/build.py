"""Prepare the Debian cloud kernel and the offline job's seccomp filter."""

import errno
import struct
import subprocess
import sys
from pathlib import Path

import seccomp

# Debian's signed amd64 bzImage carries a legacy LZ4 payload and a trailing size word.
image = next(Path("linux/boot").glob("vmlinuz-*")).read_bytes()
offset, size = struct.unpack_from("<II", image, 0x248)
start = (image[0x1F1] + 1) * 512 + offset
kernel = subprocess.check_output(["lz4", "-dc"], input=image[start : start + size - 4])
if not kernel.startswith(b"\x7fELF"):
	sys.exit("Unsupported Debian kernel format")
Path("vmlinux").write_bytes(kernel)

# A network namespace alone is insufficient for VM sockets.
policy = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
for call in ("socket", "socketpair", "io_uring_setup", "ptrace", "bpf", "perf_event_open", "keyctl"):
	policy.add_rule(seccomp.ERRNO(errno.EPERM), call)
with open("/filter.bpf", "wb") as stream:
	policy.export_bpf(stream)
