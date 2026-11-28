"""Shared test setup: the real user folders are never touched"""

import os
import tempfile

_sandbox = os.path.join(tempfile.gettempdir(), "BackupTool-tests")
os.makedirs(_sandbox, exist_ok=True)
os.environ["LOCALAPPDATA"] = _sandbox
