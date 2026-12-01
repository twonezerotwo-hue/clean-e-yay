"""Yerel şifreli anahtar kasası (op_secrets; owner kararı 1 Aralık 2026: yerel DPAPI + AWS).

Bu bilgisayarda API anahtarları düz ``.env`` yerine Windows DPAPI ile şifreli kasada
durur (``data/runtime/secrets_vault.json``): yalnız aynı Windows kullanıcısı çözebilir,
dosya kopyalansa da başka hesapta/bilgisayarda açılmaz. Keeper (scripts/local-autostart.ps1)
açılışta kasayı çözüp süreç ortamına koyar; Python'un .env yedek yükleyicisi de kasayı
okur. Ortamda zaten tanımlı değer her zaman kazanır.

``python -m packages.ops.vault seal``: .env'deki anahtarları (env defterindeki ``secret``
türü ve adı _API_KEY/_TOKEN/_SECRET ile biten) kasaya taşır, .env'de yerine yorum bırakır.
``unseal`` geri alır, ``status`` yalnız adları gösterir. Değerler hiçbir yere yazdırılmaz.
Windows dışında (AWS) kasa yoktur; orada anahtarlar dağıtımda GitHub secret'larından gelir.
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

from packages.ops.store import write_text_atomic

ROOT = Path(__file__).resolve().parents[2]
SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")
MARK = "→ kasada (DPAPI, packages/ops/vault.py)"


def available() -> bool:
    return sys.platform == "win32"


def path() -> Path:
    return Path(os.environ.get("SECRETS_VAULT_PATH", str(ROOT / "data" / "runtime" / "secrets_vault.json")))


def _crypt(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = Blob()
    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):  # UI_FORBIDDEN
        raise OSError("DPAPI failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))  # type: ignore[attr-defined]


def _read() -> dict[str, str]:
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _is_secret(name: str) -> bool:
    from packages.ops import secrets

    return name in secrets.names() or name.endswith(SUFFIXES)


def load_into_env() -> int:
    """Kasadaki anahtarları ortamda olmayanlar için yükle; hata sessiz (değer yazdırılmaz)."""
    if not available():
        return 0
    n = 0
    for name, blob in _read().items():
        if os.environ.get(name):
            continue
        try:
            os.environ[name] = _crypt(base64.b64decode(blob), protect=False).decode("utf-8")
            n += 1
        except (OSError, ValueError):
            continue
    return n


def seal(env_path: Path | None = None) -> list[str]:
    """.env'deki anahtarları kasaya taşı; önce kasa yazılır, sonra .env."""
    env_path = env_path or ROOT / ".env"
    lines = env_path.read_text(encoding="utf-8").splitlines()
    vault, out, moved = _read(), [], []
    for raw in lines:
        key, sep, value = raw.strip().partition("=")
        key, value = key.strip(), value.strip()
        if sep and not key.startswith("#") and value and _is_secret(key):
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            if key not in moved:  # yükleyiciler gibi ilk satır geçerli; tekrarlar yalnız yoruma döner
                vault[key] = base64.b64encode(_crypt(value.encode("utf-8"), protect=True)).decode()
                moved.append(key)
            out.append(f"# {key} {MARK}")
        else:
            out.append(raw)
    if moved:
        path().parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path(), json.dumps(vault, indent=1))
        write_text_atomic(env_path, "\n".join(out) + "\n")
    return moved


def unseal(env_path: Path | None = None) -> list[str]:
    """Kasadakileri .env'e geri yaz (kurtarma)."""
    env_path = env_path or ROOT / ".env"
    vault = _read()
    lines = env_path.read_text(encoding="utf-8").splitlines()
    out, back = [], []
    for raw in lines:
        name = raw.strip()[2:].split(" ", 1)[0] if raw.strip().startswith("# ") and MARK in raw else None
        if name and name in vault:
            out.append(f"{name}={_crypt(base64.b64decode(vault[name]), protect=False).decode('utf-8')}")
            back += [] if name in back else [name]
        else:
            out.append(raw)
    write_text_atomic(env_path, "\n".join(out) + "\n")
    write_text_atomic(path(), json.dumps({k: v for k, v in vault.items() if k not in back}, indent=1))
    return back


def status() -> dict[str, object]:
    return {"available": available(), "path": str(path()), "names": sorted(_read())}


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "seal":
        print("kasaya taşındı:", ", ".join(seal()) or "yok")
    elif cmd == "unseal":
        print(".env'e geri yazıldı:", ", ".join(unseal()) or "yok")
    else:
        print(json.dumps(status(), ensure_ascii=False))
