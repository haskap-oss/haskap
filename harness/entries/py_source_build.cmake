# harness/entries/py_source_build.cmake
# Purpose: The CMake toolchain file of an entry's Python source builds at install time (named by
#   CMAKE_TOOLCHAIN_FILE, which CMake reads from the environment, so a package whose build runs
#   `cmake` itself uses it without a change to its source): the pinned Zig as its C and C++
#   compiler, archiver and ranlib, the programs harness.entries.source_build writes for each
#   build.
# Used by: harness/entries/py_source_build.py (toolchain_env).

set(CMAKE_C_COMPILER "$ENV{CC}")
set(CMAKE_CXX_COMPILER "$ENV{CXX}")
set(CMAKE_AR "$ENV{AR}" CACHE FILEPATH "The pinned Zig's archiver")
set(CMAKE_RANLIB "$ENV{HASKAP_RANLIB}" CACHE FILEPATH "The pinned Zig's ranlib")
