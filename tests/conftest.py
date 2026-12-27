"""Allow core storage tests to run in minimal environments without zstandard installed."""
try:
    import zstandard  # noqa: F401
except ImportError:
    import sys
    import types
    import zlib

    class _Compressor:
        def __init__(self, level=3, **kwargs):
            self.level = max(0, min(9, int(level)))
        def compress(self, data):
            return zlib.compress(data, self.level)

    class _Decompressor:
        def decompress(self, data, max_output_size=0):
            result = zlib.decompress(data)
            if max_output_size and len(result) > max_output_size:
                raise ValueError("decompressed data exceeds expected size")
            return result

    stub = types.ModuleType("zstandard")
    stub.ZstdCompressor = _Compressor
    stub.ZstdDecompressor = _Decompressor
    sys.modules["zstandard"] = stub
