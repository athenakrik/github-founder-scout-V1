"""
server.py — Static file server for Railway deployment.

Serves dashboard.html and output/ from the project root.
Reads PORT from the environment (Railway sets this automatically).
"""

import http.server
import os
from pathlib import Path


PORT = int(os.environ.get("PORT", 8080))


class Handler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        # Redirect bare "/" to the dashboard
        if self.path == "/":
            self.send_response(302)
            self.send_header("Location", "/dashboard.html")
            self.end_headers()
            return
        super().do_GET()


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    os.chdir(root)
    print(f"Serving on http://0.0.0.0:{PORT}")
    with http.server.HTTPServer(("0.0.0.0", PORT), Handler) as server:
        server.serve_forever()
