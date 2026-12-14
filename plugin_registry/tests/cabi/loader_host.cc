// Drives the Linux app's REAL plugin loader (frontend/linux/runner/agent/plugins/dynamic_loader.cc + blob_store.cc):
//   loader_host <library.so> <blob dir> <capability> <params json>
// prints the result JSON the app would hand to Dart; a load failure prints {"load_error": "<text>"}.
#include <iostream>

#include "agent/plugins/blob_store.h"
#include "agent/plugins/dynamic_loader.h"

int main(int argc, char** argv) {
  if (argc < 5) return 2;
  pai::agent::BlobStore store(argv[2]);
  try {
    auto mod = pai::agent::DynamicLoader::Load(argv[1], &store);
    auto result = mod->Invoke(argv[3], pai::agent::Json::parse(argv[4]));
    std::cout << result.dump() << "\n";
  } catch (const std::exception& e) {
    std::cout << pai::agent::Json{{"load_error", e.what()}}.dump() << "\n";
  }
}
