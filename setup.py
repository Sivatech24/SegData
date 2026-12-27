"""Optional native extension build. Python wheels remain portable by default.

Set SEGDATA_BUILD_NATIVE=1 and install pybind11 + libzstd headers to build it.
"""
import os
from setuptools import Extension, setup

ext_modules = []
if os.environ.get("SEGDATA_BUILD_NATIVE") == "1":
    import pybind11
    ext_modules = [Extension(
        "segdata._native", ["native/codec.cpp"],
        include_dirs=[pybind11.get_include()], libraries=["zstd"],
        language="c++", extra_compile_args=["-O3", "-std=c++17"],
        optional=True,
    )]
setup(ext_modules=ext_modules)
