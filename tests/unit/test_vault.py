"""op_secrets: .env anahtarları DPAPI kasasına taşınır, .env'de yalnız yorum kalır,
kasa ortamı doldurur (ortamdaki değer kazanır), unseal geri alır. Yalnız Windows."""
from __future__ import annotations

import sys

import pytest

from packages.ops import vault

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI yalnız Windows")


def test_seal_load_unseal_roundtrip(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("LLM_MODE=ollama\nGROQ_API_KEY=\"gsk-test-123\"\nEXTRA_TOKEN=tok-9\nEMPTY_API_KEY=\n"
                   "GROQ_API_KEY=later\n", encoding="utf-8")      # tekrar: ilk satır geçerli
    assert sorted(vault.seal(env)) == ["EXTRA_TOKEN", "GROQ_API_KEY"]
    text = env.read_text(encoding="utf-8")
    assert "gsk-test-123" not in text and "tok-9" not in text and "later" not in text and "LLM_MODE=ollama" in text
    assert "gsk-test-123" not in vault.path().read_text(encoding="utf-8")       # kasada şifreli
    assert vault.status()["names"] == ["EXTRA_TOKEN", "GROQ_API_KEY"]
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("EXTRA_TOKEN", "kept")
    assert vault.load_into_env() == 1
    import os

    assert os.environ["GROQ_API_KEY"] == "gsk-test-123" and os.environ["EXTRA_TOKEN"] == "kept"
    assert sorted(vault.unseal(env)) == ["EXTRA_TOKEN", "GROQ_API_KEY"]
    assert "GROQ_API_KEY=gsk-test-123" in env.read_text(encoding="utf-8") and vault.status()["names"] == []
