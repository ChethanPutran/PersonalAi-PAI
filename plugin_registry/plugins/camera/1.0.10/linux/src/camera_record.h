#pragma once

#include "pai_plugin_common.h"

namespace pai::camera {

/// Record a video. `durationMs` must be 1000..60000 (BadParameter otherwise, before the device is opened).
pai::plugin::Json record(const pai::plugin::Json& params);

}  // namespace pai::camera
