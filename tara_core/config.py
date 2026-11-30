import os
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlsplit

from . import config_store
from .providers import (
    detect_provider_from_key,
    get_spec,
    is_placeholder_key,
    mask_key,
    normalize_base_url,
)


@dataclass(frozen=True)
class ProviderInfo:
    provider: str
    model: str
    base_url: str
    api_key: str
    api_style: str = "openai"


def load_env_file() -> None:
    env_path = config_store.ENV_FILE
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        if key == config_store.STORE_KEY:
            # The profile store is read directly from disk, never put into the process environment.
            continue
        os.environ.setdefault(key, value.strip().strip('"').strip("'"))


def _build_info(provider: str, api_key: str, model: str, base_url: str) -> ProviderInfo:
    spec = get_spec(provider)
    return ProviderInfo(
        provider=spec.name,
        model=(model or "").strip() or spec.default_model,
        base_url=normalize_base_url(base_url, spec.name),
        api_key=api_key or ("" if spec.requires_key else "ollama"),
        api_style=spec.api_style,
    )


def _resolve_env_provider() -> Optional[ProviderInfo]:
    """Resolve existing provider-specific environment variables without overwriting them."""
    load_env_file()
    def env_key(name: str) -> str:
        value = (os.getenv(name) or "").strip()
        return value if value and not is_placeholder_key(value) else ""

    keys = {name: env_key(name.upper() + "_API_KEY") for name in ("anthropic", "openai", "deepseek")}
    provider = (os.getenv("API_PROVIDER") or "auto").strip().lower()
    if provider not in ("anthropic", "openai", "deepseek", "local"):
        provider = next((name for name, key in keys.items() if key), "none")
    if provider == "none":
        return None
    key = keys.get(provider, "")
    if get_spec(provider).requires_key and not key:
        return None
    return _build_info(provider, key, os.getenv(provider.upper() + "_MODEL", ""), os.getenv(provider.upper() + "_BASE_URL", ""))


def _info_from_config(cfg: dict) -> Optional[ProviderInfo]:
    if not cfg:
        return None
    provider = cfg.get("provider", "")
    key = cfg.get("api_key", "")
    if provider == "auto":
        provider = detect_provider_from_key(key) or ""
        if not provider:
            # Legacy auto configurations: only choose a known explicit env provider.
            fallback = _resolve_env_provider()
            provider = fallback.provider if fallback else ("local" if not key else "")
    if provider not in ("anthropic", "openai", "deepseek", "local"):
        return None
    if get_spec(provider).requires_key and (not key or is_placeholder_key(key)):
        return None
    return _build_info(provider, key, cfg.get("model", ""), cfg.get("base_url", ""))


def _env_config() -> dict:
    info = _resolve_env_provider()
    if not info:
        return {}
    return {"provider": info.provider, "model": info.model, "base_url": info.base_url,
            "api_key": "" if info.provider == "local" else info.api_key}


def _current_raw(store: dict) -> dict:
    name = store["active"]
    return store["profiles"][name] if name is not None else _env_config()


def resolve_provider() -> Optional[ProviderInfo]:
    """Resolve the currently selected profile, restored from .env on every request."""
    store = config_store.read_store()
    return _info_from_config(_current_raw(store))


def get_current_api_key() -> str:
    return _current_raw(config_store.read_store()).get("api_key", "")


def _public_config(cfg: dict) -> dict:
    if not cfg:
        return {}
    key = cfg.get("api_key", "")
    info = _info_from_config(cfg)
    return {
        "provider": info.provider if info else cfg.get("provider", "auto"),
        "model": info.model if info else cfg.get("model", ""),
        "base_url": info.base_url if info else cfg.get("base_url", ""),
        "api_key": mask_key(key),
        "hasStoredKey": bool(key),
        "apiKeyIsPlaceholder": is_placeholder_key(key),
    }


def _serialize_saved(name: str, cfg: dict, active: str | None) -> dict:
    return {"name": name, **_public_config(cfg), "active": name == active}


def get_runtime_config() -> dict:
    store = config_store.read_store()
    cfg = _public_config(_current_raw(store))
    if cfg:
        cfg.update({"name": store["active"], "source": "profile" if store["active"] is not None else "env"})
    return cfg


def list_saved_configs() -> list[dict]:
    store = config_store.read_store()
    return [_serialize_saved(name, cfg, store["active"]) for name, cfg in store["profiles"].items()]


def _validate_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name in ('.', '..') or len(name) > 80 or "/" in name or "\\" in name or not name.isprintable():
        raise ValueError("Enter a configuration name of 1-80 characters without slashes or control characters.")
    return name


def _unique_name(store: dict, prefix: str) -> str:
    base = prefix[:65].strip() or "API"
    # Names are URL path parameters, so remove path separators from auto names.
    base = base.replace("/", "-").replace("\\", "-")
    name = base
    serial = 2
    while name in store["profiles"]:
        name = f"{base} ({serial})"
        serial += 1
    return name


def _prepare_config(store: dict, provider: str, api_key: str, model: str, base_url: str,
                    *, original_name: str | None = None, keep_key: bool = False, use_env_key: bool = False) -> dict:
    previous = {}
    if original_name is not None:
        if original_name not in store["profiles"]:
            raise ValueError("The configuration being edited no longer exists.")
        previous = store["profiles"][original_name]
    elif use_env_key:
        previous = _env_config()
    elif keep_key:
        previous = _current_raw(store)

    # Older clients submit the displayed mask. Accept it only when it exactly
    # matches the selected source, never persist the mask as a credential.
    api_key = (api_key or "").strip()
    if api_key and "*" in api_key:
        candidate = previous or _current_raw(store)
        if candidate.get("api_key") and api_key == mask_key(candidate["api_key"]):
            previous = candidate
            keep_key = True
            api_key = ""
        elif api_key.strip("*") == "" or len(api_key) >= 8:
            raise ValueError("Please enter the actual API Key, not a masked value.")
    if keep_key:
        if api_key:
            raise ValueError("Choose either the stored key or a new key.")
        api_key = previous.get("api_key", "")
        if not api_key:
            raise ValueError("There is no stored API Key to reuse.")

    selected = (provider or "auto").strip().lower()
    if selected == "auto":
        previous_info = _info_from_config(previous)
        selected = detect_provider_from_key(api_key) or (previous_info.provider if previous_info else "")
    if selected not in ("anthropic", "openai", "deepseek", "local"):
        raise ValueError("Please explicitly select the provider for this API Key.")
    if get_spec(selected).requires_key and (not api_key or is_placeholder_key(api_key)):
        raise ValueError("A valid API Key is required for this provider.")
    model = (model or "").strip() or get_spec(selected).default_model
    base_url = normalize_base_url(base_url, selected)
    parsed = urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("API address must be an HTTP(S) base URL without credentials, query, or fragment.")
    if keep_key:
        prev_info = _info_from_config(previous)
        if not prev_info or selected != prev_info.provider or base_url != prev_info.base_url:
            raise ValueError("Provider or API address changed. Re-enter the API Key for the new endpoint.")
    return {"provider": selected, "api_key": api_key, "model": model, "base_url": base_url}


def build_provider_info(provider: str, api_key: str, model: str = "", base_url: str = "",
                        *, original_name: str | None = None, keep_key: bool = False, use_env_key: bool = False) -> ProviderInfo:
    """Test form values without changing the active profile."""
    cfg = _prepare_config(config_store.read_store(), provider, api_key, model, base_url,
                          original_name=original_name, keep_key=keep_key, use_env_key=use_env_key)
    return _build_info(cfg["provider"], cfg["api_key"], cfg["model"], cfg["base_url"])


def set_runtime_config(provider: str, api_key: str, model: str = "", base_url: str = "",
                       *, name: str | None = None, original_name: str | None = None,
                       keep_key: bool = False, use_env_key: bool = False) -> dict:
    """Save a named profile to .env and activate it in one atomic transaction."""
    with config_store.edit_store() as store:
        cfg = _prepare_config(store, provider, api_key, model, base_url,
                              original_name=original_name, keep_key=keep_key, use_env_key=use_env_key)
        if name is None:
            # Compatibility for old clients saving the current settings.
            original_name = original_name or store["active"]
            name = original_name or _unique_name(store, f"{cfg['provider']} - {cfg['model']}")
        name = _validate_name(name)
        if name in store["profiles"] and name != original_name:
            raise ValueError("A configuration with this name already exists. Edit it or choose a different name.")
        if original_name is not None and original_name != name:
            del store["profiles"][original_name]
        store["profiles"][name] = cfg
        store["active"] = name
        entry = _serialize_saved(name, cfg, name)
    return entry


def clear_runtime_config() -> None:
    """Deactivate the selected profile without deleting any stored credentials."""
    with config_store.edit_store() as store:
        store["active"] = None


def save_current_config(name: str) -> dict | None:
    name = _validate_name(name)
    with config_store.edit_store() as store:
        cfg = _current_raw(store)
        if not cfg or not _info_from_config(cfg):
            return None
        if name in store["profiles"] and name != store["active"]:
            raise ValueError("A configuration with this name already exists.")
        store["profiles"][name] = dict(cfg)
        store["active"] = name
        entry = _serialize_saved(name, cfg, name)
    return entry


def delete_saved_config(name: str) -> bool:
    with config_store.edit_store() as store:
        if name not in store["profiles"]:
            return False
        del store["profiles"][name]
        if store["active"] == name:
            store["active"] = None
    return True


def activate_saved_config(name: str) -> dict | None:
    with config_store.edit_store() as store:
        cfg = store["profiles"].get(name)
        if not cfg:
            return None
        if not _info_from_config(cfg):
            raise ValueError("This configuration is incomplete. Edit it before activating.")
        store["active"] = name
        entry = _serialize_saved(name, cfg, name)
    return entry
