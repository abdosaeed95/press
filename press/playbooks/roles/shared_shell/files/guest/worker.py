"""Guest PID 1. Two unprivileged workers serve the bounded vsock accept queue."""

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CGROUP = Path("/sys/fs/cgroup")
COMMAND_TIMEOUT = 60


def run(command):
	with open("/filter.bpf", "rb") as policy, tempfile.TemporaryFile() as output:
		args = [
			"/usr/bin/bwrap",
			"--unshare-all",
			"--unshare-user",
			"--disable-userns",
			"--die-with-parent",
			"--new-session",
			"--cap-drop",
			"ALL",
			"--ro-bind",
			"/usr",
			"/usr",
			"--symlink",
			"usr/bin",
			"/bin",
			"--symlink",
			"usr/lib",
			"/lib",
			"--symlink",
			"usr/lib64",
			"/lib64",
			"--proc",
			"/proc",
			"--dev",
			"/dev",
			"--size",
			"67108864",
			"--tmpfs",
			"/tmp",
			"--chdir",
			"/tmp",
			"--remount-ro",
			"/",
			"--seccomp",
			str(policy.fileno()),
			"--",
			"/usr/bin/prlimit",
			"--as=536870912",
			f"--cpu={COMMAND_TIMEOUT}",
			"--nproc=12",
			"--nofile=64",
			"--core=0",
			"--fsize=65536",
			"--",
			"/bin/sh",
			"-s",
		]
		result = subprocess.run(
			args,
			input=command.encode(),
			stdout=output,
			stderr=subprocess.STDOUT,
			pass_fds=(policy.fileno(),),
			cwd="/",
			timeout=COMMAND_TIMEOUT,
			env={"HOME": "/tmp", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
		)
		output.seek(0)
		data = output.read(16385)
		return {
			"exit_code": result.returncode,
			"output": data[:16384].decode(errors="replace"),
			"truncated": len(data) > 16384,
		}


def serve(connection):
	deadline = time.monotonic() + 2
	line = bytearray()
	while not line.endswith(b"\n"):
		connection.settimeout(max(0, deadline - time.monotonic()))
		chunk = connection.recv(32769 - len(line))
		if not chunk or len(chunk) + len(line) > 32768:
			return
		line.extend(chunk)
	command = json.loads(line)
	if not isinstance(command, str) or not 0 < len(command) <= 4096 or "\0" in command:
		return
	connection.settimeout(2)
	try:
		result = run(command)
	except subprocess.TimeoutExpired:
		result = {"timeout": True}
	connection.sendall(json.dumps(result).encode() + b"\n")


def worker(listener, uid):
	group = CGROUP / str(uid)
	group.mkdir()
	(group / "memory.max").write_text("536870912")
	(group / "cpu.max").write_text("100000 100000")
	(group / "pids.max").write_text("20")
	(group / "cgroup.procs").write_text(str(os.getpid()))
	os.setgroups([])
	os.setgid(uid)
	os.setuid(uid)
	while True:
		connection, _ = listener.accept()
		with connection:
			try:
				serve(connection)
			except (OSError, ValueError, RecursionError):
				continue


def main():
	(CGROUP / "cgroup.subtree_control").write_text("+memory +pids +cpu")
	with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as listener:
		listener.bind((socket.VMADDR_CID_ANY, 52))
		listener.listen(4)
		workers = set()
		for uid in (1001, 1002):
			pid = os.fork()
			if not pid:
				worker(listener, uid)
				return
			workers.add(pid)
		# Reap orphans. Let the service restart the VM if a worker dies.
		while True:
			pid, _ = os.wait()
			if pid in workers:
				sys.exit("Shell worker stopped")


if __name__ == "__main__":
	main()
