#pragma once

// Parameter checks shared by camera.capture and camera.record. Typed values arrive as real JSON (ABI v2).
#include "pai_plugin_common.h"

#include <regex>
#include <string>

namespace pai::camera {

constexpr int64_t kMinRecordMs = 1000;
constexpr int64_t kMaxRecordMs = 60000;

/// The parameter name the caller used: the shared contract name, else the 1.0.8 camelCase name (an alias kept for one
/// version, PAI-ORCH-034 4.7), else the contract name (absent: the caller's default applies).
inline const char *Spelling(const pai::plugin::Json &params, const char *name, const char *legacy)
{
    if (pai::plugin::Has(params, name) || !pai::plugin::Has(params, legacy))
        return name;
    return legacy;
}

/// The caller's `output_path` (or the legacy `outputPath`), or "" when none was given (the caller then uses its
/// default path).
///
/// A path that IS given must name a file: an empty string or one ending in '/' (a folder) is refused here, before the
/// device is opened. Which folders may be written is NOT decided here: the backend resolves and scopes the path
/// against the owner's folder rules (security/scopes/filesystem.py) and the device agent re-checks them, as for every
/// file-writing capability. Throws pai::plugin::BadParameter.
inline std::string OutputPath(const pai::plugin::Json &params)
{
    const char *key = Spelling(params, "output_path", "outputPath");
    if (!pai::plugin::Has(params, key))
        return "";
    const std::string path = pai::plugin::Str(params, key);
    const auto slash = path.find_last_of('/');
    const std::string name = slash == std::string::npos ? path : path.substr(slash + 1);
    if (path.empty() || name.empty() || name == "." || name == "..")
        throw pai::plugin::BadParameter("`output_path` must be the path of a file, e.g. /tmp/pai/photo.jpg");
    return path;
}

/// The optional `device`: a V4L2 node only (never another file the caller names).
inline std::string DevicePath(const pai::plugin::Json &params, const std::string &fallback)
{
    const std::string device = pai::plugin::Str(params, "device", fallback);
    if (device.empty())
        return fallback;
    static const std::regex node("/dev/video[0-9]{1,3}");
    if (!std::regex_match(device, node))
        throw pai::plugin::BadParameter("`device` must be a camera such as /dev/video0");
    return device;
}

/// `duration_ms` (or the legacy `durationMs`) of camera.record: 1000..60000, checked before anything is opened.
/// Throws BadParameter.
inline int64_t RecordDurationMs(const pai::plugin::Json &params)
{
    const int64_t ms = pai::plugin::Int(params, Spelling(params, "duration_ms", "durationMs"), 5000);
    if (ms < kMinRecordMs || ms > kMaxRecordMs)
        throw pai::plugin::BadParameter("`duration_ms` must be between " + std::to_string(kMinRecordMs) + " and " +
                                        std::to_string(kMaxRecordMs));
    return ms;
}

constexpr int64_t kMaxStreamFrames = 4;
constexpr int64_t kMinStreamIntervalMs = 100;
constexpr int64_t kMaxStreamIntervalMs = 2000;

/// `frames` of camera.stream: 1..4 (four stills fit one result with room to spare). Throws BadParameter.
inline int64_t StreamFrames(const pai::plugin::Json &params)
{
    const int64_t n = pai::plugin::Int(params, "frames", 3);
    if (n < 1 || n > kMaxStreamFrames)
        throw pai::plugin::BadParameter("`frames` must be between 1 and " + std::to_string(kMaxStreamFrames));
    return n;
}

/// `interval_ms` of camera.stream: 100..2000. Throws BadParameter.
inline int64_t StreamIntervalMs(const pai::plugin::Json &params)
{
    const int64_t ms = pai::plugin::Int(params, "interval_ms", 500);
    if (ms < kMinStreamIntervalMs || ms > kMaxStreamIntervalMs)
        throw pai::plugin::BadParameter("`interval_ms` must be between " + std::to_string(kMinStreamIntervalMs) + " and " +
                                        std::to_string(kMaxStreamIntervalMs));
    return ms;
}

} // namespace pai::camera
