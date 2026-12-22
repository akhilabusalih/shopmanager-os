import json
import os
from pathlib import Path

MIB = 1024 * 1024
REPOSITORY = Path(__file__).resolve().parents[2]
ROLES = ("backend", "monitor", "supervisor")
DEFAULT_LIMITS = {
    "debug": (24, 3), "routine": (136, 14), "error": (80, 30), "critical": (64, 90),
}


def home() -> Path:
    return Path(os.getenv("SHOP_MONITOR_HOME", str(REPOSITORY / "logs" / "monitoring"))).absolute()


def settings(root: Path) -> dict:
    try:
        path = root / "config" / "settings.json"
        with path.open(encoding="utf-8") as handle:
            result = json.loads(handle.read(16385))
        return result if isinstance(result, dict) else {}
    except (ValueError, OSError):
        return {}


def number(value, default, minimum, maximum):
    return value if type(value) is int and minimum <= value <= maximum else default


def raw_limits(root: Path):
    config = settings(root)
    return {
        lane: (
            number(config.get(f"{lane}_mib"), size, 1, size) * MIB,
            number(config.get(f"{lane}_days"), days, 1, 365),
        )
        for lane, (size, days) in DEFAULT_LIMITS.items()
    }


def port() -> int:
    value = int(os.getenv("SHOP_MONITOR_PORT", "8765"))
    if not 1024 <= value <= 65535:
        raise ValueError("Invalid monitoring port")
    return value


def backend_port() -> int:
    try:
        return number(int(os.getenv("SHOP_MONITOR_BACKEND_PORT", "8000")), 8000, 1024, 65535)
    except ValueError:
        return 8000


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(value, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
