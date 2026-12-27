#include <pybind11/pybind11.h>
#include <zstd.h>
#include <stdexcept>
#include <string>

namespace py = pybind11;

static std::string compress_zstd(const std::string& input, int level) {
    size_t bound = ZSTD_compressBound(input.size());
    std::string out(bound, '\0');
    size_t n = ZSTD_compress(out.data(), out.size(), input.data(), input.size(), level);
    if (ZSTD_isError(n)) throw std::runtime_error(ZSTD_getErrorName(n));
    out.resize(n);
    return out;
}
static std::string decompress_zstd(const std::string& input, size_t expected) {
    std::string out(expected, '\0');
    size_t n = ZSTD_decompress(out.data(), out.size(), input.data(), input.size());
    if (ZSTD_isError(n)) throw std::runtime_error(ZSTD_getErrorName(n));
    if (n != expected) throw std::runtime_error("decompressed size mismatch");
    return out;
}
PYBIND11_MODULE(_native, m) {
    m.def("compress", &compress_zstd, py::arg("data"), py::arg("level") = 6);
    m.def("decompress", &decompress_zstd, py::arg("data"), py::arg("expected_size"));
}
