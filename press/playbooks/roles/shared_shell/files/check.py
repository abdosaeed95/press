"""Verify the complete job path without any bench, credentials or network."""

import json
import socket
import sys


def check(command, *, with_reads=False):
	with socket.socket(socket.AF_UNIX) as client:
		client.settimeout(35)
		client.connect("/var/lib/press-shell/root/bridge/shell.sock")
		client.sendall(b"CONNECT 52\n")
		with client.makefile("rb") as reader:
			if not reader.readline(64).startswith(b"OK "):
				sys.exit("Shell VM did not accept a connection")
			# Both workers may be busy, with up to four more commands in the queue.
			client.settimeout(3 * (180 + 5))
			payload = {"read_command": command} if with_reads else command
			client.sendall(json.dumps(payload).encode() + b"\n")
			if with_reads:
				query = {"doctype": "Item", "name": None, "params": {}}
				if json.loads(reader.readline(512)) != {"instance_get": query}:
					sys.exit("The isolated instance reader check failed")
				client.sendall(b'{"data":"ready"}\n')
			if json.loads(reader.readline(512)) != {"exit_code": 0, "output": "ready", "truncated": False}:
				sys.exit("The isolated shell check failed")


check("printf ready")
check("""python3 -c 'from instance_api import get; print(get("Item"), end="")'""", with_reads=True)
