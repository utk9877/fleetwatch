import json
import logging
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

VERSION = os.environ["VERSION"]
BROKEN = os.environ.get("BROKEN") == "1"
COMPACT = (",", ":")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/":
            self.reply(200, "text/plain", f"FleetWatch demo app {VERSION}")
        elif self.path == "/health" and BROKEN:
            self.reply(500, "application/json", json.dumps({"status": "broken"}, separators=COMPACT))
        elif self.path == "/health":
            body = json.dumps({"status": "ok", "version": VERSION}, separators=COMPACT)
            self.reply(200, "application/json", body)
        else:
            self.reply(404, "text/plain", "not found")

    def reply(self, status, content_type, text):
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        logging.info("%s %s", self.address_string(), format % args)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%SZ",
    )
    logging.Formatter.converter = time.gmtime
    HTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
