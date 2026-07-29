import os

# Settings are read at import time, so this has to happen before `app.*` is imported.
os.environ.setdefault("BACKEND_TOKEN", "test-token")
os.environ.setdefault("UPSTREAM_KEY", "test-key")
