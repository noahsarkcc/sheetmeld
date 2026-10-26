"""
Common utilities shared by svn_helper and git_helper.
Subprocess window hiding and output decoding.
"""
import os


_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def hidden_kwargs() -> dict:
    """Return subprocess kwargs that suppress the transient console window on Windows."""
    return {"creationflags": _NO_WINDOW} if _NO_WINDOW else {}


def decode_output(data: bytes) -> str:
    """Decode subprocess output, trying UTF-8 first, then GBK, then lossy UTF-8."""
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("gbk")
    except UnicodeDecodeError:
        pass
    return data.decode("utf-8", errors="replace")
