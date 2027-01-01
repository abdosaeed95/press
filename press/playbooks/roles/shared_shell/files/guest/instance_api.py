"""Read a Frappe resource on the instance selected for this command."""

import json
import os
import sys


def get(doctype, name=None, **params):
	"""Return a list or one document. Make one call at a time on the job's private channel."""
	request = json.dumps({"doctype": doctype, "name": name, "params": params}, ensure_ascii=False).encode()
	if len(request) > 8192:
		sys.exit("Instance request exceeds 8192 bytes")
	os.write(3, request)
	response = json.loads(os.read(3, 100000))
	if "error" in response:
		sys.exit(response["error"])
	return response["data"]


if __name__ == "__main__":
	print(json.dumps(get(**json.loads(sys.argv[1])), ensure_ascii=False))
