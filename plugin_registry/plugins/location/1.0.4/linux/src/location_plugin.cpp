// Location plugin for Linux desktops (`location.get`), the same contract as the Android plugin.
//
// The position comes from the desktop's Location portal (org.freedesktop.portal.Location), which asks GeoClue and shows
// the desktop's own permission prompt; the user can revoke it in the system settings. Nothing here talks to the network
// itself and there is no IP-address fallback: a computer whose location service finds nothing says so.
#include "pai_plugin_common.h"
#include "pai_portal.h"

#include <chrono>
#include <cstdint>
#include <mutex>
#include <optional>
#include <string>

namespace
{
    using pai::plugin::Json;
    using pai::portal::LocationAccuracy;
    using pai::portal::LocationFix;

    constexpr int64_t kDefaultTimeoutMs = 10000;
    constexpr int64_t kMinTimeoutMs = 1000;
    constexpr int64_t kMaxTimeoutMs = 30000;

    int64_t NowMs()
    {
        return std::chrono::duration_cast<std::chrono::milliseconds>(
                   std::chrono::system_clock::now().time_since_epoch())
            .count();
    }

    // The last fix of this process, for precision "last_known" (the portal has no "last known position" call).
    std::mutex g_last_mutex;
    std::optional<LocationFix> g_last;

    Json FixToResult(const LocationFix &fix, const std::string &provider)
    {
        const int64_t now = NowMs();
        const int64_t taken = fix.timestamp_ms > 0 ? fix.timestamp_ms : now;
        Json out = {
            {"ok", true},
            {"latitude", fix.latitude},
            {"longitude", fix.longitude},
            {"provider", provider},
            {"time_ms", taken},
            {"age_ms", now > taken ? now - taken : 0},
        };
        if (fix.accuracy_m >= 0)
            out["accuracy_m"] = fix.accuracy_m;
        if (fix.has_altitude)
            out["altitude_m"] = fix.altitude_m;
        if (!fix.description.empty())
            out["description"] = fix.description.substr(0, 200);
        return out;
    }

    std::string HintFor(const std::string &code)
    {
        if (code == "portal_unavailable")
            return "This desktop has no location portal. Install xdg-desktop-portal with a desktop backend "
                   "(GNOME or KDE) and GeoClue, then try again.";
        if (code == "permission_denied")
            return "Turn on Location Services for this computer (Settings > Privacy > Location) and allow PAI.";
        if (code == "no_fix")
            return "The location service found no position. It needs Wi-Fi or a GPS source; try again with a longer "
                   "timeout or precision balanced.";
        return "";
    }

    Json DispatchLocation(const std::string &capability, const Json &params, std::string &error)
    {
        if (capability != "location.get")
        {
            error = "unknown_capability";
            return {};
        }
        const std::string precision = pai::plugin::Str(params, "precision", "high");
        if (precision != "high" && precision != "balanced" && precision != "last_known")
        {
            error = "bad_parameter: precision must be high, balanced or last_known";
            return {};
        }
        int64_t timeout_ms = pai::plugin::Int(params, "timeout_ms", kDefaultTimeoutMs);
        if (timeout_ms < kMinTimeoutMs)
            timeout_ms = kMinTimeoutMs;
        if (timeout_ms > kMaxTimeoutMs)
            timeout_ms = kMaxTimeoutMs;

        if (precision == "last_known")
        {
            std::lock_guard<std::mutex> lock(g_last_mutex);
            if (g_last)
                return FixToResult(*g_last, "last_known");
        }

        const LocationAccuracy accuracy = precision == "high" ? LocationAccuracy::kExact : LocationAccuracy::kStreet;
        LocationFix fix = pai::portal::Location(accuracy, static_cast<int>(timeout_ms));
        if (!fix.ok)
        {
            error = fix.error.empty() ? "failed" : fix.error;
            Json out = {{"message", fix.detail.empty() ? "Could not get this computer's location" : fix.detail}};
            const std::string hint = HintFor(error);
            if (!hint.empty())
                out["hint"] = hint;
            return out;
        }
        {
            std::lock_guard<std::mutex> lock(g_last_mutex);
            g_last = fix;
        }
        return FixToResult(fix, "geoclue");
    }

} // namespace

PAI_PLUGIN_REGISTER(
    "pai.location",
    ({"location.get"}),
    ({"location"}),
    &DispatchLocation)
