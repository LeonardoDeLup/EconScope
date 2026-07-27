"""Run the EconScope app locally for development.

For production use gunicorn (see Dockerfile / fly.toml).
"""
import os

from econscope.app import app

if __name__ == "__main__":
    app.run(
        debug=os.environ.get("FLASK_DEBUG", "1") == "1",
        port=int(os.environ.get("PORT", 5555)),
    )
