"""Verify the complete job path without any bench, credentials or network."""

import json
import socket
import sys

with socket.socket(socket.AF_UNIX) as client:
	client.settimeout(35)
	client.connect("/var/lib/press-shell/root/bridge/shell.sock")
	client.sendall(b"CONNECT 52\n")
	with client.makefile("rb") as reader:
		if not reader.readline(64).startswith(b"OK "):
			sys.exit("Shell VM did not accept a connection")
		# Both workers may be busy, with up to four more commands in the queue.
		client.settimeout(3 * (60 + 5))
		client.sendall(b'"printf ready"\n')
		if json.loads(reader.readline(512)) != {"exit_code": 0, "output": "ready", "truncated": False}:
			sys.exit("The isolated shell check failed")
