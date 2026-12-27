try:
    from . import _native
except Exception:
    _native = None
import zstandard as zstd

def compress(data: bytes, level: int) -> bytes:
    if _native:
        return _native.compress(data, level)
    return zstd.ZstdCompressor(level=level, write_checksum=True, write_content_size=True).compress(data)

def decompress(data: bytes, expected_size: int) -> bytes:
    if _native:
        return _native.decompress(data, expected_size)
    out = zstd.ZstdDecompressor().decompress(data, max_output_size=expected_size)
    if len(out) != expected_size:
        raise ValueError(f"decompressed size mismatch: expected {expected_size}, got {len(out)}")
    return out
