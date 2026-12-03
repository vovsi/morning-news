"""Isolated data dir for every test run: settings are read from env at import time."""
import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="morning-news-tests-")
os.environ.setdefault("PERSONAL_RELEVANCE_THRESHOLD", "7")
