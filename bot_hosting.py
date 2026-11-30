"""Run the web panel and synchronizer in a Bot-Hosting.net Python deployment."""
import os
import threading

from waitress import serve

from app import app
from worker import main as run_worker


def main():
    port = int(os.environ.get("SERVER_PORT") or os.environ.get("PORT") or os.environ.get("WEB_PORT") or 18080)
    threading.Thread(target=run_worker, name="clashbot-worker", daemon=True).start()
    serve(app, host="0.0.0.0", port=port, threads=4)


if __name__ == "__main__":
    main()
