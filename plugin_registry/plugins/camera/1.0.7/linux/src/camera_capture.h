#pragma once

#include "pai_plugin_common.h"

namespace pai::camera {

/// Capture a single still frame from /dev/video* and write it as JPEG.
/// Returns the result object; throws std::runtime_error on unrecoverable failure and
/// pai::plugin::BadParameter for a parameter it refuses (before the device is opened).
pai::plugin::Json capture(const pai::plugin::Json& params);

/// camera.stream: a bounded live preview. Opens the camera ONCE and returns `frames` JPEG stills taken `intervalMs`
/// apart, each as a blob (never written to disk). The ABI returns one result per call, so a preview is a short burst
/// the caller repeats; it is not an open-ended stream. Throws BadParameter before the device is opened.
pai::plugin::Json stream(const pai::plugin::Json& params);

}  // namespace pai::camera
