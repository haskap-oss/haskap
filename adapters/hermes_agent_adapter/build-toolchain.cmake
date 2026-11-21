# adapters/hermes_agent_adapter/build-toolchain.cmake
# Purpose: The CMake toolchain file of Hermes Agent's source builds (named by CMAKE_TOOLCHAIN_FILE,
#   which CMake reads from the environment, so a build that runs `cmake` itself uses it without a
#   change to its source): the pinned Zig as its C and C++ compiler, archiver and ranlib (the
#   run's own programs, runner.build_toolchain), and what a pinned package needs with that
#   compiler:
#   * python-olm 3.2.16 (the matrix extra) builds its vendored libolm with CMake. Its
#     include/olm/list.hh holds a template member assigning to a const pointer that is never
#     instantiated by the library; GCC accepts it, while the Clang inside Zig 0.17 (22.1) rejects
#     it as it parses the template. Clang's -fdelayed-template-parsing checks a template's body
#     only where it is instantiated, as GCC does here, so the library builds unchanged. libolm's
#     own tests (OLM_TESTS, its option) do instantiate it, so they are not built; they were never
#     installed or used.
# Used by: adapters/hermes_agent_adapter/runner.py (build_toolchain).

set(CMAKE_C_COMPILER "$ENV{CC}")
set(CMAKE_CXX_COMPILER "$ENV{CXX}")
set(CMAKE_AR "$ENV{AR}" CACHE FILEPATH "The pinned Zig's archiver")
set(CMAKE_RANLIB "$ENV{HASKAP_RANLIB}" CACHE FILEPATH "The pinned Zig's ranlib")
set(CMAKE_CXX_FLAGS_INIT "-fdelayed-template-parsing")
set(OLM_TESTS OFF CACHE BOOL "libolm's tests: not built (they instantiate what Zig's Clang rejects)")
