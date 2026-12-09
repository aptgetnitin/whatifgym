#!/usr/bin/env python3
"""Pod-side file server on port 8000: GET serves /root/pub (status, logs, results), PUT /SECRET/<name> stores an upload.

    python3 training/pod_file_server.py SECRET PUB_DIR UPLOAD_DIR

Uploads are accepted only under the secret path and only as plain file names (no folders, no dot files).
"""
import functools
import http.server
import os
import sys

SECRET, PUB, UP = sys.argv[1], sys.argv[2], sys.argv[3]
os.makedirs(UP, exist_ok=True)


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_PUT(self):
        parts = self.path.strip("/").split("/")
        if len(parts) != 2 or parts[0] != SECRET or not parts[1] or parts[1].startswith(".") or "%" in parts[1]:
            self.send_response(404)
            self.end_headers()
            return
        n = int(self.headers.get("Content-Length", 0))
        left = n
        tmp = os.path.join(UP, "." + parts[1] + ".part")
        with open(tmp, "wb") as f:
            while left > 0:
                b = self.rfile.read(min(1 << 20, left))
                if not b:
                    break
                f.write(b)
                left -= len(b)
        if left:                       # connection dropped: keep nothing, the sender retries
            os.remove(tmp)
            self.send_response(400)
            self.end_headers()
            return
        os.replace(tmp, os.path.join(UP, parts[1]))
        self.send_response(201)
        self.end_headers()
        self.wfile.write(f"{n}\n".encode())


http.server.ThreadingHTTPServer(("0.0.0.0", 8000), functools.partial(Handler, directory=PUB)).serve_forever()
