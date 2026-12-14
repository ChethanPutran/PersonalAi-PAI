cmake_minimum_required(VERSION 3.13)
project(runner LANGUAGES CXX)

add_executable(${BINARY_NAME}
  "main.cc"
  "my_application.cc"
  "agent/bridge/plugin_channel.cc"
  "agent/permissions/permission_manager.cc"
  "agent/plugins/native_module_registry.cc"
  "agent/plugins/plugin_manager.cc"
  "agent/plugins/dynamic_loader.cc"
  "agent/plugins/blob_store.cc"
  "${FLUTTER_MANAGED_DIR}/generated_plugin_registrant.cc"
)

# The plugin C ABI header has ONE copy: plugin_registry/interface/c (repo root, two levels above frontend/linux).
target_include_directories(${BINARY_NAME} PRIVATE
  "${FLUTTER_MANAGED_DIR}/cpp_client_wrapper/include"
  "${CMAKE_SOURCE_DIR}/../../plugin_registry/interface/c"
  # nlohmann/json (vendored once, MIT) for the typed JSON of plugin ABI v2
  "${CMAKE_SOURCE_DIR}/../../plugin_registry/shared/third_party"
)

target_link_libraries(${BINARY_NAME} PRIVATE flutter)
target_link_libraries(${BINARY_NAME} PRIVATE PkgConfig::GTK)
target_link_libraries(${BINARY_NAME} PRIVATE ${CMAKE_DL_LIBS})

apply_standard_settings(${BINARY_NAME})

add_definitions(-DAPPLICATION_ID="${APPLICATION_ID}")

target_include_directories(${BINARY_NAME} PRIVATE "${CMAKE_SOURCE_DIR}")