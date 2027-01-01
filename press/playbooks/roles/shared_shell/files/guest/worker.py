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
INSTANCE_READ_TIMEOUT = 180


def read_line(connection, deadline, limit):
	line = bytearray()
	while not line.endswith(b"\n"):
		connection.settimeout(max(0, deadline - time.monotonic()))
		chunk = connection.recv(limit + 1 - len(line))
		if not chunk or len(chunk) + len(line) > limit:
			return None
		line.extend(chunk)
	return line


def run_with_reads(args, command, connection, options):
	# The job inherits only a private message channel. The worker owns the vsock connection.
	deadline = time.monotonic() + INSTANCE_READ_TIMEOUT
	relay, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
	with relay, child:
		script = "exec 3<&0 </dev/null\n" + command
		with subprocess.Popen([*args, "-c", script], stdin=child, **options) as process:
			child.close()
			try:
				while True:
					relay.settimeout(max(0, deadline - time.monotonic()))
					request = relay.recv(8193)
					if not request:
						break
					if len(request) > 8192 or time.monotonic() >= deadline:
						return None
					connection.settimeout(2)
					connection.sendall(json.dumps({"instance_get": json.loads(request)}).encode() + b"\n")
					response = read_line(connection, deadline, 100000)
					if not response:
						return None
					relay.settimeout(max(0, deadline - time.monotonic()))
					relay.send(response)
				return process.wait(timeout=max(0, deadline - time.monotonic()))
			finally:
				if process.poll() is None:
					process.kill()


def run(command, connection=None):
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
		]
		options = {
			"stdout": output,
			"stderr": subprocess.STDOUT,
			"pass_fds": (policy.fileno(),),
			"cwd": "/",
			"env": {"HOME": "/tmp", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
		}
		if connection is None:
			exit_code = subprocess.run(
				[*args, "-s"], input=command.encode(), timeout=COMMAND_TIMEOUT, **options
			).returncode
		else:
			exit_code = run_with_reads(args, command, connection, options)
			if exit_code is None:
				return {"timeout": True}
		output.seek(0)
		data = output.read(16385)
		return {
			"exit_code": exit_code,
			"output": data[:16384].decode(errors="replace"),
			"truncated": len(data) > 16384,
		}


def serve(connection):
	line = read_line(connection, time.monotonic() + 2, 32768)
	if not line:
		return
	command = json.loads(line)
	with_reads = isinstance(command, dict) and set(command) == {"read_command"}
	if with_reads:
		command = command["read_command"]
	if not isinstance(command, str) or not 0 < len(command) <= 4096 or "\0" in command:
		return
	connection.settimeout(2)
	try:
		result = run(command, connection if with_reads else None)
	except (subprocess.TimeoutExpired, TimeoutError):
		result = {"timeout": True}
	connection.settimeout(2)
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
