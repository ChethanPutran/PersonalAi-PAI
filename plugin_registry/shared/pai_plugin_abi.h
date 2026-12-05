// The C ABI header lives in plugin_registry/interface/c/ (the single canonical copy, see
// interface/CONTRACT.md). This forwarder keeps `#include "pai_plugin_abi.h"` working for the plugins that
// build with -I shared/ so no released plugin needs to change.
#include "../interface/c/pai_plugin_abi.h"
