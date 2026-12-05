cmake_minimum_required(VERSION 3.18)
project(pai_agent_host)

add_library(pai_agent_host SHARED
    native_loader.cpp
)

# The plugin C ABI header has ONE copy: plugin_registry/interface/c (repo root, six levels above this folder).
target_include_directories(pai_agent_host PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/../../../../../../plugin_registry/interface/c")

find_library(log-lib log)
target_link_libraries(pai_agent_host
    ${log-lib}
    dl
)