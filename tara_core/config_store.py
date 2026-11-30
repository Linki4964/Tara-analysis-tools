"""Local, atomic storage for the named API configurations in the project's .env."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import tempfile
from threading import RLock

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
LEGACY_CONFIG_FILE = ENV_FILE.with_name(".tara_configs.json")
STORE_KEY = "TARA_API_CONFIG_STORE"
_STORE_LINE = re.compile(rb"^[ \t]*(?:export[ \t]+)?TARA_API_CONFIG_STORE[ \t]*=")
_THREAD_LOCK = RLock()


class ConfigStoreError(ValueError):
    """A safe, displayable configuration storage error."""


def _empty_store() -> dict:
    return {"version": 1, "active": None, "profiles": {}}


def _read_env_bytes() -> bytes:
    try:
        return ENV_FILE.read_bytes()
    except FileNotFoundError:
        return b""
    except OSError as exc:
        raise ConfigStoreError("Cannot read the .env configuration file.") from exc


def _normalize_profiles(profiles: dict) -> dict:
    clean = {}
    for name, cfg in profiles.items():
        if not isinstance(name, str) or not isinstance(cfg, dict):
            raise ConfigStoreError("Invalid saved API configuration format.")
        if not all(isinstance(cfg.get(field, ""), str) for field in ("provider", "model", "base_url", "api_key")):
            raise ConfigStoreError("Invalid saved API configuration fields.")
        clean[name] = {field: cfg.get(field, "") for field in ("provider", "model", "base_url", "api_key")}
    return clean


def _read_store() -> dict | None:
    for line in reversed(_read_env_bytes().splitlines()):
        match = _STORE_LINE.match(line)
        if not match:
            continue
        try:
            value = line[match.end():].strip().decode("utf-8")
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            data = json.loads(value)
            if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("profiles"), dict):
                raise ValueError("Invalid structure")
            profiles = _normalize_profiles(data["profiles"])
            active = data.get("active")
            if active is not None and (not isinstance(active, str) or active not in profiles):
                raise ValueError("Invalid active profile")
            return {"version": 1, "active": active, "profiles": profiles}
        except (ValueError, UnicodeError) as exc:
            raise ConfigStoreError("The API configuration data in .env is invalid; it was not overwritten.") from exc
    return None


@contextmanager
def _write_lock():
    """Serialize writes, including writes from separate Linux backend workers."""
    with _THREAD_LOCK:
        try:
            import fcntl
        except ImportError:
            yield
            return
        try:
            handle = ENV_FILE.with_name(".env.tara.lock").open("a+b")
        except OSError as exc:
            raise ConfigStoreError("Cannot lock the .env configuration file.") from exc
        with handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except OSError as exc:
                raise ConfigStoreError("Cannot lock the .env configuration file.") from exc
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def write_store(store: dict) -> None:
    """Replace only the managed variable; preserve all unrelated bytes and comments."""
    data = _read_env_bytes()
    lines = data.splitlines(keepends=True)
    # Single quotes make the JSON usable as a dotenv value and a shell value.
    # Escape apostrophes inside JSON strings as Unicode escapes.
    encoded = json.dumps(store, ensure_ascii=True, separators=(",", ":")).replace("'", r"\u0027")
    newline = b"\r\n" if b"\r\n" in data else b"\n"
    managed_line = (STORE_KEY + "='" + encoded + "'").encode("ascii") + newline
    result = []
    replaced = False
    for line in lines:
        if _STORE_LINE.match(line):
            if not replaced:
                result.append(managed_line)
                replaced = True
        else:
            result.append(line)
    if not replaced:
        if data and not data.endswith((b"\r", b"\n")):
            result.append(newline)
        result.append(managed_line)

    temp_path = None
    try:
        # mkstemp creates a private file (0600 on Linux); replace atomically.
        fd, temp_path = tempfile.mkstemp(prefix=".env.tara.", dir=ENV_FILE.parent)
        with os.fdopen(fd, "wb") as handle:
            handle.write(b"".join(result))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, ENV_FILE)
        temp_path = None
    except OSError as exc:
        raise ConfigStoreError("Cannot save API configurations to .env. Check the backend file permissions.") from exc
    finally:
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def _load_or_migrate_locked() -> dict:
    existing = _read_store()
    if existing is not None:
        return existing
    if not LEGACY_CONFIG_FILE.exists():
        return _empty_store()
    try:
        data = json.loads(LEGACY_CONFIG_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid legacy structure")
        store = {"version": 1, "active": None, "profiles": _normalize_profiles(data)}
    except (ValueError, OSError) as exc:
        raise ConfigStoreError("The previous saved configuration file could not be migrated. It was left unchanged.") from exc
    # The legacy store never persisted the active selection. Do not guess it.
    write_store(store)
    return store


def read_store() -> dict:
    existing = _read_store()
    if existing is not None:
        return existing
    if not LEGACY_CONFIG_FILE.exists():
        return _empty_store()
    with _write_lock():
        return _load_or_migrate_locked()


@contextmanager
def edit_store():
    """Read/modify/write under one lock; failed edits leave the prior state intact."""
    with _write_lock():
        store = _load_or_migrate_locked()
        yield store
        write_store(store)
