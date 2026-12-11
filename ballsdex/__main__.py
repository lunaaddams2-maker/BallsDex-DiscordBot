import os, threading; from http.server import BaseHTTPRequestHandler, HTTPServer; H = type("H", (BaseHTTPRequestHandler,), {"do_GET": lambda s: (s.send_response(200), s.end_headers(), s.wfile.write(b"OK")), "log_message": lambda *a: None}); threading.Thread(target=lambda: HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), H).serve_forever(), daemon=True).start()
import os, threading; from http.server import BaseHTTPRequestHandler, HTTPServer; H = type("H", (BaseHTTPRequestHandler,), {"do_GET": lambda s: (s.send_response(200), s.end_headers(), s.wfile.write(b"OK")), "log_message": lambda *a: None}); threading.Thread(target=lambda: HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), H).serve_forever(), daemon=True).start()
import os, threading; from http.server import BaseHTTPRequestHandler, HTTPServer; H = type("H", (BaseHTTPRequestHandler,), {"do_GET": lambda s: (s.send_response(200), s.end_headers(), s.wfile.write(b"OK")), "log_message": lambda *a: None}); threading.Thread(target=lambda: HTTPServer(("0.0.0.0", int(os.environ.get("PORT", 10000))), H).serve_forever(), daemon=True).start()
import os
import sys

from django.core.management import execute_from_command_line


def main():
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "admin_panel.settings")
    sys.path.append("./admin_panel")
    sys.argv.insert(1, "startbot")
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
