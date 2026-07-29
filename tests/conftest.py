import os
import tempfile

# Settings are read at import time, so this has to happen before `app.*` is imported.
os.environ.setdefault("BACKEND_TOKEN", "test-token")
os.environ.setdefault("UPSTREAM_KEY", "test-key")
# The default is the container's volume, which a test runner has no business writing to
# — and does not have permission to create on a CI machine.
os.environ.setdefault("IMAGE_CACHE_DIR", tempfile.mkdtemp(prefix="dosmotr-img-cache-"))
