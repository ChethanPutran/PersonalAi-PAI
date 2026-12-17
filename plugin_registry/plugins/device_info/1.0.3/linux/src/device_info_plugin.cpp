// Device info plugin for Linux desktops (`device.info`): battery, network, storage and system facts, the same sections as
// the Android plugin. Read-only and local: files under /proc, /sys and /etc, uname, statvfs and getifaddrs. It starts no
// program and makes no network call ("internet" means "has a default route", not "reached a server").
//
// PAI_DEVICE_INFO_ROOT (default "/") is prefixed to every /proc, /sys and /etc path: tests point it at a fake machine.
#include "pai_plugin_common.h"

#include <arpa/inet.h>
#include <dirent.h>
#include <ifaddrs.h>
#include <netinet/in.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/utsname.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <set>
#include <sstream>
#include <string>
#include <vector>

namespace
{
    using pai::plugin::Json;

    const std::vector<std::string> kSections = {"system", "battery", "network", "storage"};
    constexpr std::streamsize kMaxFileBytes = 256 * 1024;   // /proc/cpuinfo on a big machine is the largest we read
    constexpr int kMaxSupplies = 16;

    std::string Root()
    {
        const char *r = std::getenv("PAI_DEVICE_INFO_ROOT");
        std::string root = (r && *r) ? r : "";
        while (!root.empty() && root.back() == '/')
            root.pop_back();
        return root;
    }

    std::string ReadFile(const std::string &path)
    {
        std::ifstream f(Root() + path, std::ios::binary);
        if (!f)
            return "";
        std::string data(static_cast<size_t>(kMaxFileBytes), '\0');
        f.read(&data[0], kMaxFileBytes);
        data.resize(static_cast<size_t>(f.gcount()));
        return data;
    }

    std::string Trim(std::string s)
    {
        const char *ws = " \t\r\n\"'";
        s.erase(0, s.find_first_not_of(ws));
        const auto end = s.find_last_not_of(ws);
        s.erase(end == std::string::npos ? 0 : end + 1);
        return s;
    }

    std::string ReadLine(const std::string &path) { return Trim(ReadFile(path)); }

    bool Exists(const std::string &path)
    {
        struct stat st{};
        return ::stat((Root() + path).c_str(), &st) == 0;
    }

    std::vector<std::string> ListDir(const std::string &path)
    {
        std::vector<std::string> out;
        if (DIR *d = ::opendir((Root() + path).c_str()))
        {
            while (dirent *e = ::readdir(d))
            {
                const std::string n = e->d_name;
                if (n != "." && n != "..")
                    out.push_back(n);
            }
            ::closedir(d);
        }
        std::sort(out.begin(), out.end());
        return out;
    }

    // "key: value" / "KEY=value" lines -> value of `key` (first match).
    std::string Field(const std::string &text, const std::string &key, char sep)
    {
        std::istringstream in(text);
        std::string line;
        while (std::getline(in, line))
        {
            const auto p = line.find(sep);
            if (p != std::string::npos && Trim(line.substr(0, p)) == key)
                return Trim(line.substr(p + 1));
        }
        return "";
    }

    std::string Human(double bytes)
    {
        const char *units[] = {"B", "KB", "MB", "GB", "TB", "PB"};
        int i = 0;
        while (bytes >= 1024 && i < 5)
        {
            bytes /= 1024;
            ++i;
        }
        char buf[32];
        std::snprintf(buf, sizeof buf, i == 0 ? "%.0f %s" : "%.1f %s", bytes, units[i]);
        return buf;
    }

    // ------------------------------------------------------------------ system

    Json System()
    {
        Json s = Json::object();
        const std::string vendor = ReadLine("/sys/class/dmi/id/sys_vendor");
        const std::string product = ReadLine("/sys/class/dmi/id/product_name");
        if (!vendor.empty())
            s["manufacturer"] = vendor;
        if (!product.empty())
            s["model"] = product;
        const std::string os_release = ReadFile("/etc/os-release");
        std::string os = Field(os_release, "PRETTY_NAME", '=');
        if (os.empty())
            os = Field(os_release, "NAME", '=');
        if (!os.empty())
            s["os"] = os;
        struct utsname u{};
        if (::uname(&u) == 0)
        {
            s["kernel"] = u.release;
            s["arch"] = u.machine;
            s["hostname"] = u.nodename;
        }
        const char *lang = std::getenv("LC_ALL");
        if (!lang || !*lang)
            lang = std::getenv("LANG");
        if (lang && *lang)
            s["locale"] = lang;
        // time zone: /etc/timezone (Debian), else the zoneinfo name /etc/localtime points at
        std::string tz = ReadLine("/etc/timezone");
        if (tz.empty())
        {
            char buf[512];
            const ssize_t n = ::readlink((Root() + "/etc/localtime").c_str(), buf, sizeof buf - 1);
            if (n > 0)
            {
                const std::string target(buf, static_cast<size_t>(n));
                const auto p = target.find("zoneinfo/");
                if (p != std::string::npos)
                    tz = target.substr(p + 9);
            }
        }
        if (!tz.empty())
            s["time_zone"] = tz;
        const std::string uptime = ReadLine("/proc/uptime");
        if (!uptime.empty())
            s["uptime_hours"] = std::round(std::atof(uptime.c_str()) / 36.0) / 100.0;
        const std::string cpu = Field(ReadFile("/proc/cpuinfo"), "model name", ':');
        if (!cpu.empty())
            s["cpu_model"] = cpu;
        const long cores = ::sysconf(_SC_NPROCESSORS_ONLN);
        if (cores > 0)
            s["cpu_cores"] = static_cast<int64_t>(cores);
        const std::string meminfo = ReadFile("/proc/meminfo");
        const std::string total = Field(meminfo, "MemTotal", ':');
        const std::string avail = Field(meminfo, "MemAvailable", ':');
        if (!total.empty())
            s["memory_total_bytes"] = static_cast<int64_t>(std::atoll(total.c_str())) * 1024;
        if (!avail.empty())
            s["memory_available_bytes"] = static_cast<int64_t>(std::atoll(avail.c_str())) * 1024;
        const char *desktop = std::getenv("XDG_CURRENT_DESKTOP");
        if (desktop && *desktop)
            s["desktop"] = desktop;
        const char *session = std::getenv("XDG_SESSION_TYPE");
        if (session && *session)
            s["session_type"] = session;
        return s;
    }

    // ----------------------------------------------------------------- battery

    Json Battery()
    {
        Json b = {{"present", false}, {"plugged", "none"}};
        std::string plugged = "none";
        bool found = false;
        int count = 0, seen = 0;
        for (const auto &name : ListDir("/sys/class/power_supply"))
        {
            if (++seen > kMaxSupplies)
                break;
            const std::string dir = "/sys/class/power_supply/" + name;
            const std::string type = ReadLine(dir + "/type");
            if (type == "Mains" || type == "USB")
            {
                if (ReadLine(dir + "/online") == "1")
                    plugged = type == "Mains" ? "ac" : "usb";
                continue;
            }
            if (type != "Battery" || ReadLine(dir + "/scope") == "Device")   // a mouse's battery is not the computer's
                continue;
            ++count;
            if (found)
                continue;
            found = true;
            b["present"] = true;
            const std::string cap = ReadLine(dir + "/capacity");
            if (!cap.empty())
                b["percent"] = std::max(0, std::min(100, std::atoi(cap.c_str())));
            std::string status = ReadLine(dir + "/status");
            std::transform(status.begin(), status.end(), status.begin(), ::tolower);
            if (!status.empty())
            {
                b["status"] = status;
                b["charging"] = status == "charging";
            }
            const std::string temp = ReadLine(dir + "/temp");   // tenths of a degree
            if (!temp.empty())
                b["temperature_c"] = std::atof(temp.c_str()) / 10.0;
        }
        b["plugged"] = plugged;
        if (count > 1)
            b["count"] = count;
        return b;
    }

    // ----------------------------------------------------------------- network

    std::string DefaultRouteInterface()
    {
        std::istringstream in(ReadFile("/proc/net/route"));
        std::string line;
        std::getline(in, line);   // header
        while (std::getline(in, line))
        {
            std::istringstream f(line);
            std::string iface, dest;
            if (f >> iface >> dest && dest == "00000000")
                return iface;
        }
        return "";
    }

    std::string KindOf(const std::string &iface)
    {
        const std::string base = "/sys/class/net/" + iface;
        if (Exists(base + "/wireless") || Exists(base + "/phy80211"))
            return "wifi";
        if (iface.rfind("ww", 0) == 0)
            return "cellular";
        if (iface.rfind("tun", 0) == 0 || iface.rfind("wg", 0) == 0 || iface.rfind("tap", 0) == 0)
            return "vpn";
        return "ethernet";
    }

    Json Network()
    {
        const std::string iface = DefaultRouteInterface();
        Json n = {{"connected", false}, {"internet", false}, {"type", "none"}};
        if (iface.empty())
            return n;
        const std::string state = ReadLine("/sys/class/net/" + iface + "/operstate");
        // "unknown" is what many tunnels and some drivers report while working
        n["connected"] = state == "up" || state == "unknown";
        n["internet"] = n["connected"];
        n["type"] = KindOf(iface);
        n["interface"] = iface;
        std::vector<std::string> v4;
        ifaddrs *list = nullptr;
        if (Root().empty() && ::getifaddrs(&list) == 0)
        {
            for (ifaddrs *a = list; a; a = a->ifa_next)
            {
                if (!a->ifa_addr || a->ifa_addr->sa_family != AF_INET || iface != a->ifa_name)
                    continue;
                char buf[INET_ADDRSTRLEN];
                const auto *sin = reinterpret_cast<const sockaddr_in *>(a->ifa_addr);
                if (::inet_ntop(AF_INET, &sin->sin_addr, buf, sizeof buf))
                    v4.emplace_back(buf);
            }
            ::freeifaddrs(list);
        }
        if (!v4.empty())
            n["ipv4"] = v4;
        return n;
    }

    // ----------------------------------------------------------------- storage

    Json Volume(const struct statvfs &v)
    {
        const double total = static_cast<double>(v.f_blocks) * v.f_frsize;
        const double free_ = static_cast<double>(v.f_bavail) * v.f_frsize;
        const int used = total > 0 ? static_cast<int>(std::lround((total - free_) * 100.0 / total)) : 0;
        return {
            {"total_bytes", static_cast<int64_t>(total)},
            {"free_bytes", static_cast<int64_t>(free_)},
            {"used_percent", std::max(0, std::min(100, used))},
            {"total", Human(total)},
            {"free", Human(free_)},
        };
    }

    Json Storage()
    {
        Json s = Json::object();
        struct statvfs root{};
        struct stat root_st{};
        if (::statvfs("/", &root) == 0)
            s["internal"] = Volume(root);
        const char *home = std::getenv("HOME");
        struct statvfs hv{};
        struct stat home_st{};
        if (home && *home && ::stat("/", &root_st) == 0 && ::stat(home, &home_st) == 0 &&
            home_st.st_dev != root_st.st_dev && ::statvfs(home, &hv) == 0)
            s["home"] = Volume(hv);   // the home folder is on its own disk / partition
        return s;
    }

    Json DispatchDeviceInfo(const std::string &capability, const Json &params, std::string &error)
    {
        if (capability != "device.info")
        {
            error = "unknown_capability";
            return {};
        }
        std::set<std::string> want(kSections.begin(), kSections.end());
        if (pai::plugin::Has(params, "sections"))
        {
            const Json &raw = params.at("sections");
            if (!raw.is_array())
            {
                error = "bad_parameter: sections must be a list";
                return {};
            }
            want.clear();
            for (const auto &item : raw)
            {
                if (!item.is_string() ||
                    std::find(kSections.begin(), kSections.end(), item.get<std::string>()) == kSections.end())
                {
                    error = "bad_parameter: sections may only hold system, battery, network, storage";
                    return {};
                }
                want.insert(item.get<std::string>());
            }
            if (want.empty())
                want.insert(kSections.begin(), kSections.end());
        }
        Json out = {{"ok", true}};
        if (want.count("system"))
            out["system"] = System();
        if (want.count("battery"))
            out["battery"] = Battery();
        if (want.count("network"))
            out["network"] = Network();
        if (want.count("storage"))
            out["storage"] = Storage();
        return out;
    }

} // namespace

PAI_PLUGIN_REGISTER(
    "pai.device",
    ({"device.info"}),
    ({}),
    &DispatchDeviceInfo)
