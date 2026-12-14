// Camera plugin entry: the shared plugin runtime (shared/pai_plugin_common.h) owns the C ABI, the result
// contract (ok / error / message) and exception handling; this file only dispatches capabilities.
#include "pai_plugin_common.h"
#include "camera_capture.h"
#include "camera_record.h"

namespace {

pai::plugin::ResultMap Dispatch(const std::string &capability,
                                const pai::plugin::ResultMap &params,
                                std::string &error)
{
    pai::plugin::ResultMap result;
    if (capability == "camera.capture")
        result = pai::camera::capture(params);
    else if (capability == "camera.record")
        result = pai::camera::record(params);
    else if (capability == "camera.stream")
        result = {{"ok", "false"}, {"error", "stream_not_implemented"}};
    else
    {
        error = "unknown_capability";
        return {};
    }

    // A logical failure is signalled by `error` (the runtime then fills message and keeps the rest of the map).
    auto ok = result.find("ok");
    if (ok != result.end() && ok->second == "false")
    {
        auto e = result.find("error");
        error = (e != result.end() && !e->second.empty()) ? e->second : "operation_failed";
    }
    return result;
}

} // namespace

PAI_PLUGIN_REGISTER("pai.camera",
                    ({"camera.capture", "camera.record", "camera.stream"}),
                    ({"camera", "microphone", "filesystem"}),
                    &Dispatch)
