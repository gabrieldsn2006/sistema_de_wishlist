import importlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WISHLIST_DIR = PROJECT_ROOT / "src"
PRICE_DIR = PROJECT_ROOT / "price_service"

_SHARED_MODULES = (
    "main",
    "database",
    "models",
    "schemas",
    "controllers",
    "security",
    "signing",
    "price_client",
    "github_oauth",
    "cheapshark",
    "notifier",
    "routers",
    "routers.auth",
    "routers.users",
    "routers.games",
    "routers.wishlist",
    "routers.alerts",
)


def load_service(service_dir: Path, env: dict[str, str], extra_modules: tuple[str, ...] = ()) -> SimpleNamespace:
    """Importa um dos serviços isoladamente com suas próprias variáveis de ambiente."""
    for key, value in env.items():
        os.environ[key] = value

    for name in _SHARED_MODULES:
        sys.modules.pop(name, None)

    service_str = str(service_dir)
    sys.path.insert(0, service_str)
    try:
        main_mod = importlib.import_module("main")
        database_mod = importlib.import_module("database")
        models_mod = importlib.import_module("models")
        schemas_mod = importlib.import_module("schemas")
        signing_mod = importlib.import_module("signing")

        loaded = {
            "app": main_mod.app,
            "main": main_mod,
            "database": database_mod,
            "engine": database_mod.engine,
            "SessionLocal": database_mod.SessionLocal,
            "models": models_mod,
            "schemas": schemas_mod,
            "signing": signing_mod,
        }
        for mod_name in extra_modules:
            loaded[mod_name.replace(".", "_")] = importlib.import_module(mod_name)
        return SimpleNamespace(**loaded)
    finally:
        if sys.path and sys.path[0] == service_str:
            sys.path.pop(0)
