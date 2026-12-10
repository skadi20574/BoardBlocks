from __future__ import annotations

from app.settings_store import decrypt_secret, encrypt_secret


def test_secret_roundtrip_is_not_plaintext() -> None:
    plain = "sk-test-boardblocks-123456"
    cipher, kind = encrypt_secret(plain)
    assert kind in {"windows-dpapi", "file-0600"}
    assert plain not in cipher
    recovered, kind2 = decrypt_secret(cipher)
    assert recovered == plain
    assert kind2 == kind
