"""Create isolated local API keys for named profiles; never send them to GitHub."""
import hashlib
import hmac
import json
import os
import re
import tempfile
from pathlib import Path

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_KEY_LINE = re.compile(r"^\s*(?:export\s+)?API_SERVER_KEY\s*=")
_MODEL_KEY_LINE = re.compile(r"^\s*(?:export\s+)?HERMES_MODEL_API_KEY\s*=")


def derived_profile_key(root_key, name):
    if not root_key or not isinstance(name, str) or not _NAME.fullmatch(name) or name == "default":
        raise ValueError("Invalid profile credentials")
    return hmac.new(root_key.encode(), ("hermes-render-profile:" + name).encode(), hashlib.sha256).hexdigest()


def ensure_profile_key(home, name, root_key, model_key=None):
    key = derived_profile_key(root_key, name)
    if model_key is not None and (not isinstance(model_key, str) or not model_key or any(c in model_key for c in "\r\n\x00")):
        raise ValueError("Invalid model credentials")
    profiles_source = Path(home).resolve() / "profiles"
    if profiles_source.is_symlink():
        raise ValueError("Invalid profiles directory")
    profiles = profiles_source.resolve()
    directory = profiles / name
    if directory.is_symlink() or not directory.is_dir() or directory.resolve().parent != profiles:
        raise ValueError("Invalid profile directory")
    env = directory / ".env"
    if env.is_symlink() or (env.exists() and not env.is_file()):
        raise ValueError("Invalid profile environment file")
    if env.exists() and env.stat().st_size > 1024 * 1024:
        raise ValueError("Profile environment file is too large")
    old = env.read_text(encoding="utf-8") if env.exists() else ""
    kept = [line for line in old.splitlines() if not _KEY_LINE.match(line) and not (model_key is not None and _MODEL_KEY_LINE.match(line))]
    updated = kept + ["API_SERVER_KEY=" + key]
    if model_key is not None:
        updated.append("HERMES_MODEL_API_KEY=" + json.dumps(model_key, ensure_ascii=True))
    new = "\n".join(updated) + "\n"
    if new == old:
        return
    fd, temp = tempfile.mkstemp(prefix=".profile-env-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            file.write(new)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp, 0o600)
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            owner = directory.stat()
            os.chown(temp, owner.st_uid, owner.st_gid)
        os.replace(temp, env)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
