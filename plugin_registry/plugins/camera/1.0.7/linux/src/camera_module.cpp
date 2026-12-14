// Camera plugin entry: the shared plugin runtime (shared/pai_plugin_common.h) owns the C ABI, the result
// contract (ok / error / message) and exception handling; this file only dispatches capabilities.
// camera.stream (1.0.7): a real bounded preview, a few JPEG frames from one open of the camera, as blobs. Before 1.0.7
// it was declared but always answered stream_not_implemented.
#include "pai_plugin_common.h"
#include "camera_capture.h"
#include "camera_record.h"

namespace {

pai::plugin::Json Dispatch(const std::string &capability,
                           const pai::plugin::Json &params,
                           std::string &error)
{
    if (capability == "camera.capture")
        return pai::camera::capture(params);
    if (capability == "camera.stream")
        return pai::camera::stream(params);
    if (capability == "camera.record")
        return pai::camera::record(params);
    error = "unknown_capability";
    return {};
}

} // namespace

PAI_PLUGIN_REGISTER("pai.camera",
                    ({"camera.capture", "camera.record", "camera.stream"}),
                    ({"camera", "microphone", "filesystem"}),
                    &Dispatch)
