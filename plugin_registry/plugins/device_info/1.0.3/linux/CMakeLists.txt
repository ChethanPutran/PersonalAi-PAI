cmake_minimum_required(VERSION 3.18)
project(pai_device_info CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

set(SHARED_DIR "${CMAKE_CURRENT_SOURCE_DIR}/../../../../shared")

add_library(pai_device_info SHARED
    src/device_info_plugin.cpp
)

target_include_directories(pai_device_info PRIVATE ${SHARED_DIR})

set_target_properties(pai_device_info PROPERTIES
    CXX_VISIBILITY_PRESET hidden
    VISIBILITY_INLINES_HIDDEN ON
    PREFIX "libpai_"
    OUTPUT_NAME "device_info"
)

target_link_options(pai_device_info PRIVATE
    "-Wl,--export-dynamic"
    "-Wl,--no-undefined"
)
