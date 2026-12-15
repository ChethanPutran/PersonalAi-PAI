#include "pai_plugin_common.h"
#include "pai_system_helpers.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fcntl.h>
#include <fnmatch.h>
#include <poll.h>
#include <regex>
#include <signal.h>
#include <sys/wait.h>
#include <cstring>
#include <fstream>
#include <map>
#include <sstream>
#include <sys/stat.h>
#include <unistd.h>

namespace fs = std::filesystem;

namespace {

std::vector<std::string> AllowedRoots() {
    return pai::sys::EnvList(
        "PAI_FILES_ROOTS",
        {
            std::string(pai::sys::HomeDir()) + "/Documents",
            std::string(pai::sys::HomeDir()) + "/Downloads",
            std::string(pai::sys::HomeDir()) + "/Pictures",
            std::string(pai::sys::HomeDir()) + "/Videos",
            "/tmp/pai",
            "/data/pai",
        });
}



bool CheckPath(const std::string& p, std::string& resolved, std::string& error) {
    auto roots = AllowedRoots();
    if (!pai::sys::PathInRoots(p, roots, resolved)) {
        error = "path_outside_allowed_roots";
        return false;
    }
    return true;
}


// ------------------------------------------------------------------------------------------------ small helpers

using pai::plugin::Json;

// A text parameter ("" when missing or null); a value of another type is a bad_parameter.
std::string Param(const Json& p, const char* key) { return pai::plugin::Str(p, key); }
bool IsTrue(const Json& p, const char* key) { return pai::plugin::Bool(p, key, false); }
// Given and not an empty string.
bool Has(const Json& p, const char* key) {
    if (!pai::plugin::Has(p, key)) return false;
    const Json& v = p.at(key);
    return !(v.is_string() && v.get<std::string>().empty());
}

// A whole number in [lo, hi] (clamped); false when the value is not a whole number. Typed parameters: a string is refused.
bool IntParam(const Json& p, const char* key, long long lo, long long hi, long long& out) {
    if (!pai::plugin::Has(p, key)) return false;
    const Json& v = p.at(key);
    if (v.is_number_integer()) { out = std::max(lo, std::min(v.get<long long>(), hi)); return true; }
    if (v.is_number_float()) {
        const double d = v.get<double>();
        if (std::isfinite(d) && d == std::floor(d)) { out = std::max(lo, std::min(static_cast<long long>(d), hi)); return true; }
    }
    return false;
}

Json Bad(const std::string& message) { return pai::plugin::detail::Failure("bad_parameter", message); }

std::string Stamp(double seconds) {
    time_t t = static_cast<time_t>(seconds);
    struct tm tmv;
    gmtime_r(&t, &tmv);
    char buf[32];
    strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", &tmv);
    return buf;
}

// Epoch seconds from a number, 2026-12-01, or 2026-12-01T10:30:00 (UTC).
bool ParseTime(const std::string& text, double& out) {
    if (text.empty()) return false;
    bool digits = true;
    for (char c : text) if (!std::isdigit(static_cast<unsigned char>(c)) && c != '.') digits = false;
    if (digits) { try { out = std::stod(text); return true; } catch (...) { return false; } }
    int y, mo, d, h = 0, mi = 0, se = 0;
    int n = std::sscanf(text.c_str(), "%d-%d-%d%*[T ]%d:%d:%d", &y, &mo, &d, &h, &mi, &se);
    if (n < 3) return false;
    struct tm tmv {};
    tmv.tm_year = y - 1900; tmv.tm_mon = mo - 1; tmv.tm_mday = d; tmv.tm_hour = h; tmv.tm_min = mi; tmv.tm_sec = se;
    out = static_cast<double>(timegm(&tmv));
    return true;
}

// Epoch seconds as a number, or a date / date-time / number as text.
bool TimeParam(const Json& p, const char* key, double& out) {
    const Json& v = p.at(key);
    if (v.is_number()) { out = v.get<double>(); return std::isfinite(out); }
    if (v.is_string()) return ParseTime(v.get<std::string>(), out);
    return false;
}

struct Row {
    std::string label, name, kind;
    uintmax_t size = 0;
    double mtime = 0, ctime = 0;
};

Row MakeRow(const fs::path& path, const std::string& label) {
    Row r;
    r.label = label;
    r.name = path.filename().string();
    struct stat st;
    if (::lstat(path.c_str(), &st) == 0) {
        r.kind = S_ISDIR(st.st_mode) ? "dir" : "file";
        r.size = S_ISREG(st.st_mode) ? static_cast<uintmax_t>(st.st_size) : 0;
        r.mtime = static_cast<double>(st.st_mtime);
        r.ctime = static_cast<double>(st.st_ctime);
    } else {
        r.kind = "file";
    }
    return r;
}

std::string LowerStr(std::string s) {
    for (auto& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}

constexpr size_t kMaxScan = 100000;

// Entries of one folder by name (a folder that cannot be opened has none).
std::vector<fs::directory_entry> SortedEntries(const fs::path& dir) {
    std::vector<fs::directory_entry> out;
    std::error_code ec;
    for (fs::directory_iterator it(dir, fs::directory_options::skip_permission_denied, ec), end; !ec && it != end; it.increment(ec))
        out.push_back(*it);
    std::sort(out.begin(), out.end(), [](const fs::directory_entry& a, const fs::directory_entry& b) {
        return a.path().filename().string() < b.path().filename().string();
    });
    return out;
}

bool IsRealDir(const fs::path& p) {
    struct stat st;
    return ::lstat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}
bool IsRealFile(const fs::path& p) {
    struct stat st;
    return ::lstat(p.c_str(), &st) == 0 && S_ISREG(st.st_mode);
}

// Regular files under `root` (a symlink is never followed), by name, at most `limit`.
std::vector<std::string> WalkFiles(const std::string& root, const std::string& glob, size_t limit) {
    std::vector<std::string> out;
    if (IsRealFile(root)) { out.push_back(root); return out; }
    std::vector<std::string> stack{root};
    while (!stack.empty() && out.size() <= limit) {
        std::string here = stack.back();
        stack.pop_back();
        for (const auto& e : SortedEntries(here)) {
            const std::string name = e.path().filename().string();
            if (IsRealDir(e.path())) stack.push_back(e.path().string());
            else if (IsRealFile(e.path()) && (glob.empty() || ::fnmatch(glob.c_str(), name.c_str(), FNM_CASEFOLD) == 0)) {
                if (out.size() >= limit) return out;
                out.push_back(e.path().string());
            }
        }
    }
    return out;
}

// ----------------------------------------------------------------------------------------------------------- list

Json ListOp(const Json& params, std::string& error) {
    std::string resolved;
    if (!CheckPath(Param(params, "path"), resolved, error)) return {};
    std::error_code ec;
    if (!fs::is_directory(resolved, ec)) {
        return fs::exists(resolved, ec) ? pai::plugin::detail::Failure("not_a_directory", "That is not a folder.")
                                        : pai::plugin::detail::Failure("file_not_found", "That path does not exist.");
    }
    bool recursive = IsTrue(params, "recursive");
    long long limit = 500;
    if (Has(params, "limit")) IntParam(params, "limit", 1, 10000, limit);

    const std::string sort = Param(params, "sort");
    static const char* kSorts[] = {"name", "size", "modified", "changed", "type", "extension"};
    if (!sort.empty() && std::find_if(std::begin(kSorts), std::end(kSorts), [&](const char* k) { return sort == k; }) == std::end(kSorts))
        return Bad("'sort' must be one of name, size, modified, changed, type, extension.");
    std::string order = Param(params, "order");
    if (order.empty()) order = (sort == "size" || sort == "modified" || sort == "changed") ? "desc" : "asc";
    if (order != "asc" && order != "desc") return Bad("'order' must be asc or desc.");
    const std::string want = Param(params, "type");
    if (!want.empty() && want != "any" && want != "file" && want != "dir") return Bad("'type' must be file, dir or any.");
    const std::string pattern = Param(params, "pattern");
    if (!pattern.empty() && pattern.size() > 200) return Bad("'pattern' must be a short name pattern such as *.log.");

    long long min_size = -1, max_size = -1;
    double after = 0, before = 0;
    bool has_after = false, has_before = false;
    if (Has(params, "min_size") && !IntParam(params, "min_size", 0, (1LL << 62), min_size)) return Bad("'min_size' must be a number of bytes.");
    if (Has(params, "max_size") && !IntParam(params, "max_size", 0, (1LL << 62), max_size)) return Bad("'max_size' must be a number of bytes.");
    if (Has(params, "modified_after")) { if (!TimeParam(params, "modified_after", after)) return Bad("'modified_after' must be a date such as 2026-12-01, a date and time, or epoch seconds."); has_after = true; }
    if (Has(params, "modified_before")) { if (!TimeParam(params, "modified_before", before)) return Bad("'modified_before' must be a date such as 2026-12-01, a date and time, or epoch seconds."); has_before = true; }

    const bool keep_all = !sort.empty() || min_size >= 0 || max_size >= 0 || has_after || has_before;
    const size_t cap = keep_all ? kMaxScan : static_cast<size_t>(limit);
    std::vector<Row> rows;
    bool truncated = false;

    auto take = [&](const fs::path& p, const std::string& label) {  // false once no more entries are wanted
        Row r = MakeRow(p, label);
        if (!pattern.empty() && ::fnmatch(pattern.c_str(), r.name.c_str(), FNM_CASEFOLD) != 0) return true;
        if ((want == "file" || want == "dir") && r.kind != want) return true;
        if ((min_size >= 0 && static_cast<long long>(r.size) < min_size) || (max_size >= 0 && static_cast<long long>(r.size) > max_size) ||
            (has_after && r.mtime < after) || (has_before && r.mtime > before)) return true;
        if (rows.size() >= cap) { truncated = true; return false; }
        rows.push_back(std::move(r));
        return true;
    };

    if (recursive) {
        std::vector<std::string> stack{resolved};
        while (!stack.empty() && !truncated) {
            std::string here = stack.back();
            stack.pop_back();
            for (const auto& e : SortedEntries(here)) {
                if (!take(e.path(), e.path().string())) break;
                if (IsRealDir(e.path())) stack.push_back(e.path().string());   // a symlinked folder is listed, never entered
            }
        }
    } else {
        for (const auto& e : SortedEntries(resolved))
            if (!take(e.path(), e.path().filename().string())) break;
    }

    if (keep_all) {
        const std::string key = sort.empty() ? "name" : sort;
        auto ext = [](const Row& r) { return LowerStr(fs::path(r.name).extension().string()); };
        auto less = [&](const Row& a, const Row& b) {
            const std::string an = LowerStr(a.name), bn = LowerStr(b.name);
            if (key == "size") return a.size != b.size ? a.size < b.size : an < bn;
            if (key == "modified") return a.mtime != b.mtime ? a.mtime < b.mtime : an < bn;
            if (key == "changed") return a.ctime != b.ctime ? a.ctime < b.ctime : an < bn;
            if (key == "type") return a.kind != b.kind ? a.kind < b.kind : an < bn;
            if (key == "extension") return ext(a) != ext(b) ? ext(a) < ext(b) : an < bn;
            return an < bn;
        };
        std::stable_sort(rows.begin(), rows.end(), [&](const Row& a, const Row& b) { return order == "desc" ? less(b, a) : less(a, b); });
        if (static_cast<long long>(rows.size()) > limit) { rows.resize(static_cast<size_t>(limit)); truncated = true; }
    }

    // entries: the names (a list, as files_server returns them; one is a file handle on this device), details: the
    // same rows as tab text (the 1.2.7 `entries`), items: the rows as objects for data.select. All three in one order;
    // `name` of an item is exactly the matching element of entries (shared files.list contract, PAI-ORCH-034 4.7).
    std::ostringstream details;
    Json names = Json::array();
    Json items = Json::array();
    for (const auto& r : rows) {
        const std::string stamp = Stamp(r.mtime);
        details << r.label << "\t" << r.kind << "\t" << r.size << "\t" << stamp << "\n";
        names.push_back(r.label);
        items.push_back(Json{{"name", r.label}, {"kind", r.kind}, {"size", r.size}, {"modified", stamp}});
    }
    Json out;
    out["ok"] = true;
    out["path"] = resolved;
    out["count"] = rows.size();
    out["truncated"] = truncated;
    out["entries"] = std::move(names);
    out["details"] = details.str();  // format: path\ttype\tsize\tmodified\n
    out["items"] = std::move(items);
    return out;
}

// A piece of a big file: head / tail lines, or offset + length bytes. The rest is never read.
Json ReadPart(const std::string& resolved, const Json& params, uintmax_t size, long long max_bytes) {
    long long head = -1, tail = -1, offset = -1, length = -1;
    for (auto [key, ref] : {std::pair<const char*, long long*>{"head", &head}, {"tail", &tail}, {"offset", &offset}, {"length", &length}}) {
        if (!Has(params, key)) continue;
        if (!IntParam(params, key, 0, std::string(key) == "offset" ? (1LL << 62) : (std::string(key) == "length" ? max_bytes : 100000), *ref))
            return Bad(std::string("'") + key + "' must be a whole number.");
    }
    if ((head >= 0) + (tail >= 0) + (offset >= 0 || length >= 0) > 1) return Bad("Use only one of head, tail, or offset with length.");
    std::ifstream f(resolved, std::ios::binary);
    if (!f) return pai::plugin::detail::Failure("permission_denied", "PAI may not read that file.");
    std::string data;
    if (tail >= 0) {
        const size_t block = 65536;
        uintmax_t pos = size;
        long long newlines = 0;
        while (pos > 0 && newlines <= tail && static_cast<long long>(data.size()) < max_bytes) {
            size_t step = static_cast<size_t>(std::min<uintmax_t>(block, pos));
            pos -= step;
            std::string chunk(step, '\0');
            f.seekg(static_cast<std::streamoff>(pos));
            f.read(&chunk[0], static_cast<std::streamsize>(step));
            newlines += std::count(chunk.begin(), chunk.end(), '\n');
            data = chunk + data;
        }
        // keep the last `tail` lines (the file's final newline ends the last line, it does not start another)
        size_t start = 0;
        long long seen = 0;
        for (size_t k = data.size(); k > 0 && tail > 0; --k) {
            if (data[k - 1] == '\n' && k != data.size() && ++seen == tail) { start = k; break; }
        }
        data = tail == 0 ? std::string() : data.substr(start);
    } else if (head >= 0) {
        std::string line;
        long long n = 0;
        while (n < head && std::getline(f, line)) {
            data += line;
            if (!f.eof()) data += '\n';
            ++n;
            if (static_cast<long long>(data.size()) >= max_bytes) break;
        }
    } else {
        f.seekg(offset >= 0 ? offset : 0);
        long long n = length >= 0 ? length : max_bytes;
        data.resize(static_cast<size_t>(std::min<long long>(n, max_bytes)));
        f.read(&data[0], static_cast<std::streamsize>(data.size()));
        data.resize(static_cast<size_t>(f.gcount()));
    }
    if (static_cast<long long>(data.size()) > max_bytes) data = tail >= 0 ? data.substr(data.size() - max_bytes) : data.substr(0, max_bytes);
    if (data.find('\0') != std::string::npos) return pai::plugin::detail::Failure("binary_file", "This is a binary file.");
    Json out{{"ok", true}, {"path", resolved}, {"size", size}, {"encoding", "raw"}, {"part", true},
                  {"returned_bytes", data.size()}};
    out["content"] = std::move(data);
    return out;
}

// Media type from the file extension (only a hint for the reader; nothing is executed or trusted because of it).
std::string MediaType(const std::string& path) {
    static const std::map<std::string, std::string> types = {
        {".txt", "text/plain"}, {".log", "text/plain"}, {".md", "text/markdown"}, {".json", "application/json"},
        {".csv", "text/csv"}, {".xml", "application/xml"}, {".html", "text/html"}, {".py", "text/x-python"},
        {".png", "image/png"}, {".jpg", "image/jpeg"}, {".jpeg", "image/jpeg"}, {".gif", "image/gif"},
        {".pdf", "application/pdf"}, {".zip", "application/zip"}, {".gz", "application/gzip"}, {".tar", "application/x-tar"}};
    auto it = types.find(LowerStr(fs::path(path).extension().string()));
    return it == types.end() ? "application/octet-stream" : it->second;
}

Json ReadOp(const Json& params, std::string& error) {
    std::string resolved;
    if (!CheckPath(Param(params, "path"), resolved, error))
        return {};

    long long max_bytes = 1024 * 1024;  // 1 MiB default
    {
        // The manifest calls it maxBytes; max_bytes is the older spelling. A value that is not a whole number keeps the default.
        long long v = 0;
        if (IntParam(params, "max_bytes", 1, 10 * 1024 * 1024, v) || IntParam(params, "maxBytes", 1, 10 * 1024 * 1024, v))
            max_bytes = v;
    }

    std::error_code ec;
    auto size = fs::file_size(resolved, ec);
    if (ec) { error = "stat_failed: " + ec.message(); return {}; }
    if (Has(params, "head") || Has(params, "tail") || Has(params, "offset") || Has(params, "length"))
        return ReadPart(resolved, params, size, max_bytes);
    if (size > static_cast<uintmax_t>(max_bytes)) {
        error = "file_too_large";
        return {
            {"ok", false},
            {"error", "file_too_large"},
            {"size", size},
            {"max_bytes", max_bytes},
            {"hint", "Ask for a larger max_bytes (at most 10 MB), or read part of it with tail, head, or offset and length."},
        };
    }

        std::ifstream f(resolved, std::ios::binary);
    if (!f) { error = "open_failed"; return {}; }

    std::ostringstream ss;
    ss << f.rdbuf();
    std::string data = ss.str();

    // Detect binary (NUL byte anywhere). If found and the caller didn't ask for it
    // (binary=true), reject with a hint rather than returning bytes that are not text.
    bool is_binary = data.find('\0') != std::string::npos;
    bool want_binary = IsTrue(params, "binary");

    if (is_binary) {
        if (!want_binary) {
            error = "binary_file";
            return {
                {"ok", false},
                {"error", "binary_file"},
                {"path", resolved},
                {"size", size},
                {"hint",
                 "Set binary=true to receive the bytes as a binary result (a file on this device), "
                 "not as text."},
            };
        }
        // Bytes travel beside the JSON as a blob (plugin ABI 2): the host stores them as a file and the result
        // carries its path, never a base64 copy. A blob is at most PAI_MAX_BLOB_BYTES.
        if (data.size() > PAI_MAX_BLOB_BYTES) {
            error = "file_too_large";
            return Json{{"size", size}, {"max_bytes", static_cast<uint64_t>(PAI_MAX_BLOB_BYTES)},
                        {"hint", "A binary read returns at most 8 MiB. Use files.copy or a transfer for bigger files."}};
        }
        return Json{
            {"ok", true},
            {"path", resolved},
            {"size", size},
            {"blob", pai::plugin::AttachBlob("content", MediaType(resolved),
                                             std::vector<unsigned char>(data.begin(), data.end()))},
            {"encoding", "blob"},
        };
    }

    return {
        {"ok", true},
        {"path", resolved},
        {"size", size},
        {"content", std::move(data)},
        {"encoding", "raw"},
    };
}


Json WriteOp(const Json& params, std::string& error) {
    std::string resolved;
    if (!CheckPath(Param(params, "path"), resolved, error))
        return {};

    if (!pai::plugin::Has(params, "content")) {
        error = "missing_required_param: content";
        return {};
    }
    const std::string content = Param(params, "content");

    bool append = IsTrue(params, "append");
    // create_dirs (default true, the 1.2.7 behaviour): make missing parent folders; false refuses instead.
    const bool create_dirs = pai::plugin::Bool(params, "create_dirs", true);

    std::error_code ec;
    const fs::path parent = fs::path(resolved).parent_path();
    if (!create_dirs && !fs::is_directory(parent, ec))
        return pai::plugin::detail::Failure("parent_missing",
                                            "The parent folder does not exist (set create_dirs to create it).");
    fs::create_directories(parent, ec);

    std::ofstream f(resolved,
        std::ios::binary | (append ? std::ios::app : std::ios::trunc));
    if (!f) { error = "open_failed"; return {}; }
    f.write(content.data(), content.size());
    f.close();

    return {
        {"ok", true},
        {"path", resolved},
        {"bytes_written", content.size()},
    };
}

Json StatOp(const Json& params, std::string& error) {
    std::string resolved;
    if (!CheckPath(Param(params, "path"), resolved, error))
        return {};

    std::error_code ec;
    if (!fs::exists(resolved, ec)) {
        return Json{{"ok", true}, {"exists", false}, {"path", resolved}};
    }

    Json out = {
        {"ok", true},
        {"exists", true},
        {"path", resolved},
        {"is_dir", fs::is_directory(resolved, ec)},
        {"is_file", fs::is_regular_file(resolved, ec)},
    };
    if (fs::is_regular_file(resolved, ec)) {
        out["size"] = fs::file_size(resolved, ec);
    }
    {
        struct stat st;
        if (::stat(resolved.c_str(), &st) == 0) {
            char mode[16];
            std::snprintf(mode, sizeof mode, "0o%o", static_cast<unsigned>(st.st_mode & 07777));
            out["mode"] = mode;
            out["owner_uid"] = st.st_uid;
            out["changed_epoch"] = static_cast<long long>(st.st_ctime);
            out["modified"] = Stamp(static_cast<double>(st.st_mtime));
            if (S_ISREG(st.st_mode)) {
                out["media_type"] = MediaType(resolved);
            }
        }
    }
    auto ftime = fs::last_write_time(resolved, ec);
    if (!ec) {
        auto sctp = std::chrono::time_point_cast<std::chrono::system_clock::duration>(
            ftime - fs::file_time_type::clock::now() + std::chrono::system_clock::now());
        out["modified_epoch"] = 
            std::chrono::system_clock::to_time_t(sctp);
    }
    return out;
}

Json DeleteOp(const Json& params, std::string& error) {
    std::string resolved;
    if (!CheckPath(Param(params, "path"), resolved, error))
        return {};

    bool recursive = IsTrue(params, "recursive");

    std::error_code ec;
    if (recursive) {
        fs::remove_all(resolved, ec);
    } else {
        fs::remove(resolved, ec);
    }
    if (ec) { error = "delete_failed: " + ec.message(); return {}; }
    return {{"ok", true}, {"path", resolved}};
}

Json CopyMoveOp(
    const Json& params, bool move, std::string& error) {
    std::string src, dst;
    if (!CheckPath(Param(params, "source"), src, error))
        return {};
    if (!CheckPath(Param(params, "destination"), dst, error))
        return {};
    // overwrite (default false): an existing destination (a dangling link included) is refused instead of replaced.
    // The destination is the exact target path: copying "into" an existing folder is not special-cased.
    const bool overwrite = pai::plugin::Bool(params, "overwrite", false);

    std::error_code ec;
    if (!overwrite && fs::exists(fs::symlink_status(dst, ec)))
        return pai::plugin::detail::Failure("destination_exists",
                                            "The destination already exists (set overwrite to replace it).");
    ec.clear();
    if (move) {
        fs::rename(src, dst, ec);
        if (ec) {
            // Cross-filesystem move — fall back to copy+delete.
            ec.clear();
            fs::copy(src, dst,
                fs::copy_options::recursive |
                fs::copy_options::overwrite_existing, ec);
            if (ec) {
                error = "move_failed: " + ec.message();
                return {};
            }
            std::error_code cleanup_ec;
            fs::remove_all(src, cleanup_ec);
            if (cleanup_ec) {
                error = "move_partial: copied but source cleanup failed: "
                    + cleanup_ec.message();
                return {
                    {"ok", false},
                    {"error", "move_partial"},
                    {"source", src},
                    {"destination", dst},
                    {"cleanup_error", cleanup_ec.message()},
                };
            }
        }
    } else {
        fs::copy(src, dst,
            fs::copy_options::recursive | fs::copy_options::overwrite_existing, ec);
        if (ec) { error = "copy_failed: " + ec.message(); return {}; }
    }
    return {
        {"ok", true},
        {"source", src},
        {"destination", dst},
    };
}


// ------------------------------------------------------------------------------------------------ search, size, compare

constexpr uintmax_t kGrepFileMax = 50ull * 1024 * 1024;
constexpr size_t kGrepLineMax = 2000;

Json GrepOp(const Json& params, std::string& error) {
    std::string root;
    if (!CheckPath(Param(params, "path"), root, error)) return {};
    const std::string needle = Param(params, "pattern");
    if (needle.empty() || needle.size() > 200) return Bad("'pattern' is required (at most 200 characters).");
    std::error_code ec;
    if (!fs::exists(root, ec)) return pai::plugin::detail::Failure("file_not_found", "That path does not exist.");
    const bool icase = IsTrue(params, "ignore_case");
    std::regex rx;
    const bool use_regex = IsTrue(params, "regex");
    if (use_regex) {
        try {
            rx = std::regex(needle, std::regex::ECMAScript | (icase ? std::regex::icase : std::regex::flag_type(0)));
        } catch (const std::regex_error&) {
            return Bad("'pattern' is not a valid regular expression.");
        }
    }
    long long context = 0, cap = 200;
    if (Has(params, "context") && !IntParam(params, "context", 0, 5, context)) return Bad("'context' and 'max_matches' must be whole numbers.");
    if (Has(params, "max_matches") && !IntParam(params, "max_matches", 1, 1000, cap)) return Bad("'context' and 'max_matches' must be whole numbers.");
    const std::string glob = Param(params, "glob");
    const std::string sort = Param(params, "sort");
    if (!sort.empty() && sort != "name" && sort != "size" && sort != "modified") return Bad("'sort' must be name, size or modified.");
    std::string order = Param(params, "order");
    if (order.empty()) order = (sort.empty() || sort == "name") ? "asc" : "desc";
    if (order != "asc" && order != "desc") return Bad("'order' must be asc or desc.");
    long long max_files = -1;
    if (Has(params, "max_files") && !IntParam(params, "max_files", 1, 1000, max_files)) return Bad("'max_files' must be a whole number.");
    auto files = WalkFiles(root, glob, kMaxScan);
    if (sort == "size" || sort == "modified") {                      // choose the files here: "the 3 largest logs" is one call
        std::map<std::string, double> key;
        for (const auto& f : files) {
            struct stat st;
            key[f] = ::lstat(f.c_str(), &st) == 0 ? (sort == "size" ? static_cast<double>(st.st_size) : static_cast<double>(st.st_mtime)) : 0;
        }
        std::stable_sort(files.begin(), files.end(), [&](const std::string& a, const std::string& b) {
            return key[a] != key[b] ? (order == "desc" ? key[a] > key[b] : key[a] < key[b]) : a < b;
        });
    } else if (sort == "name" && order == "desc") {
        std::sort(files.rbegin(), files.rend());
    }
    if (max_files > 0 && static_cast<long long>(files.size()) > max_files) files.resize(static_cast<size_t>(max_files));
    const std::string lowered = LowerStr(needle);
    std::ostringstream out;
    long long matches = 0, files_with = 0, scanned = 0, skipped = 0;
    bool truncated = false;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
    const bool dir = IsRealDir(root);
    std::ostringstream searched;
    for (size_t shown = 0; shown < files.size() && shown < 50; ++shown) searched << files[shown] << "\n";
    for (const auto& path : files) {
        if (std::chrono::steady_clock::now() > deadline || matches >= cap) { truncated = true; break; }
        std::error_code sec;
        if (fs::file_size(path, sec) > kGrepFileMax || sec) { ++skipped; continue; }
        std::ifstream f(path, std::ios::binary);
        if (!f) { ++skipped; continue; }
        char head[4096];
        f.read(head, sizeof head);
        if (std::memchr(head, 0, static_cast<size_t>(f.gcount()))) { ++skipped; continue; }
        f.clear();
        f.seekg(0);
        std::vector<std::string> lines;
        for (std::string line; std::getline(f, line);) {
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line.size() > kGrepLineMax) line.resize(kGrepLineMax);
            lines.push_back(std::move(line));
        }
        ++scanned;
        std::vector<size_t> hits;
        for (size_t i = 0; i < lines.size(); ++i) {
            bool hit = use_regex ? std::regex_search(lines[i], rx)
                                 : (icase ? LowerStr(lines[i]).find(lowered) != std::string::npos : lines[i].find(needle) != std::string::npos);
            if (hit) hits.push_back(i);
        }
        if (hits.empty()) continue;
        ++files_with;
        const std::string label = dir ? path : fs::path(path).filename().string();
        std::vector<bool> shown(lines.size(), false);
        for (size_t i : hits) {
            if (matches >= cap) { truncated = true; break; }
            ++matches;
            size_t lo = i >= static_cast<size_t>(context) ? i - static_cast<size_t>(context) : 0;
            size_t hi = std::min(lines.size(), i + static_cast<size_t>(context) + 1);
            for (size_t j = lo; j < hi; ++j) {
                if (shown[j]) continue;
                shown[j] = true;
                out << label << ":" << (j + 1) << (j == i ? ":" : "-") << " " << lines[j] << "\n";
            }
            if (context) out << "--\n";
        }
    }
    return {{"ok", true}, {"path", root}, {"matches", matches}, {"files_with_matches", files_with},
            {"files_scanned", scanned}, {"files_skipped", skipped},
            {"truncated", truncated}, {"searched", searched.str()}, {"text", out.str()}};
}

Json MkdirOp(const Json& params, std::string& error) {
    std::string resolved;
    if (!CheckPath(Param(params, "path"), resolved, error)) return {};
    std::error_code ec;
    if (fs::exists(resolved, ec) && !fs::is_directory(resolved, ec)) return pai::plugin::detail::Failure("not_a_directory", "That path is a file.");
    if ((pai::plugin::Has(params, "parents") && !pai::plugin::Bool(params, "parents", true)) && !fs::is_directory(fs::path(resolved).parent_path(), ec))
        return pai::plugin::detail::Failure("file_not_found", "The parent folder does not exist.");
    fs::create_directories(resolved, ec);
    if (ec) return pai::plugin::detail::Failure("mkdir_failed", "Could not create the folder: " + ec.message());
    return {{"ok", true}, {"path", resolved}};
}

// SHA-256 (FIPS 180-4), streaming.
struct Sha256 {
    uint32_t h[8] = {0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19};
    uint8_t buf[64];
    size_t fill = 0;
    uint64_t total = 0;
    static uint32_t R(uint32_t x, int n) { return (x >> n) | (x << (32 - n)); }
    void Block(const uint8_t* p) {
        static const uint32_t k[64] = {
            0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01,
            0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc,
            0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147,
            0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
            0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08,
            0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208,
            0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2};
        uint32_t w[64];
        for (int i = 0; i < 16; ++i) w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
        for (int i = 16; i < 64; ++i) {
            uint32_t s0 = R(w[i - 15], 7) ^ R(w[i - 15], 18) ^ (w[i - 15] >> 3), s1 = R(w[i - 2], 17) ^ R(w[i - 2], 19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16] + s0 + w[i - 7] + s1;
        }
        uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
        for (int i = 0; i < 64; ++i) {
            uint32_t t1 = hh + (R(e, 6) ^ R(e, 11) ^ R(e, 25)) + ((e & f) ^ (~e & g)) + k[i] + w[i];
            uint32_t t2 = (R(a, 2) ^ R(a, 13) ^ R(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
            hh = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
        }
        h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e; h[5] += f; h[6] += g; h[7] += hh;
    }
    void Update(const uint8_t* p, size_t n) {
        total += n;
        while (n > 0) {
            size_t take = std::min(n, sizeof buf - fill);
            std::memcpy(buf + fill, p, take);
            fill += take; p += take; n -= take;
            if (fill == sizeof buf) { Block(buf); fill = 0; }
        }
    }
    std::string Hex() {
        uint64_t bits = total * 8;
        uint8_t pad = 0x80;
        Update(&pad, 1);
        uint8_t zero = 0;
        while (fill != 56) Update(&zero, 1);
        uint8_t len[8];
        for (int i = 0; i < 8; ++i) len[i] = static_cast<uint8_t>(bits >> (56 - 8 * i));
        Update(len, 8);
        char out[65];
        for (int i = 0; i < 8; ++i) std::snprintf(out + 8 * i, 9, "%08x", h[i]);
        return out;
    }
};

bool DigestFile(const std::string& path, std::string& hex, uintmax_t& size) {
    std::ifstream f(path, std::ios::binary);
    if (!f) return false;
    Sha256 sha;
    std::vector<char> block(1 << 20);
    size = 0;
    while (f) {
        f.read(block.data(), static_cast<std::streamsize>(block.size()));
        auto n = static_cast<size_t>(f.gcount());
        sha.Update(reinterpret_cast<const uint8_t*>(block.data()), n);
        size += n;
    }
    hex = sha.Hex();
    return true;
}

Json HashOp(const Json& params, std::string& error) {
    std::string resolved;
    if (!CheckPath(Param(params, "path"), resolved, error)) return {};
    const std::string algo = Param(params, "algorithm");
    if (!algo.empty() && algo != "sha256")
        return Bad("'algorithm' must be sha256 on this device (sha1 and md5 need the server Files plugin).");
    if (!IsRealFile(resolved) && !fs::is_regular_file(resolved)) return pai::plugin::detail::Failure("file_not_found", "That is not a file that exists.");
    std::string hex;
    uintmax_t size = 0;
    if (!DigestFile(resolved, hex, size)) return pai::plugin::detail::Failure("permission_denied", "PAI may not read that file.");
    return {{"ok", true}, {"path", resolved}, {"algorithm", "sha256"}, {"hash", hex}, {"size", size}};
}

constexpr uintmax_t kDiffMax = 1024 * 1024;
constexpr size_t kDiffLines = 200, kDiffGrid = 4000;

std::vector<std::string> SplitLines(const std::string& text) {
    std::vector<std::string> out;
    std::istringstream in(text);
    for (std::string line; std::getline(in, line);) out.push_back(line);
    return out;
}

// Unified diff (2 lines of context) of two line lists, by longest common subsequence after trimming the shared ends.
std::vector<std::string> UnifiedDiff(const std::vector<std::string>& a, const std::vector<std::string>& b, bool& skipped) {
    size_t pre = 0;
    while (pre < a.size() && pre < b.size() && a[pre] == b[pre]) ++pre;
    size_t suf = 0;
    while (suf < a.size() - pre && suf < b.size() - pre && a[a.size() - 1 - suf] == b[b.size() - 1 - suf]) ++suf;
    const size_t n = a.size() - pre - suf, m = b.size() - pre - suf;
    skipped = n > kDiffGrid || m > kDiffGrid;
    std::vector<std::string> out;
    if (skipped) return out;
    std::vector<std::vector<uint16_t>> lcs(n + 1, std::vector<uint16_t>(m + 1, 0));
    for (size_t i = n; i-- > 0;)
        for (size_t j = m; j-- > 0;)
            lcs[i][j] = a[pre + i] == b[pre + j] ? lcs[i + 1][j + 1] + 1 : std::max(lcs[i + 1][j], lcs[i][j + 1]);
    struct Op { char kind; std::string text; };
    std::vector<Op> ops;
    for (size_t k = 0; k < pre; ++k) ops.push_back({' ', a[k]});
    size_t i = 0, j = 0;
    while (i < n || j < m) {
        if (i < n && j < m && a[pre + i] == b[pre + j]) { ops.push_back({' ', a[pre + i]}); ++i; ++j; }
        else if (j < m && (i == n || lcs[i][j + 1] >= lcs[i + 1][j])) { ops.push_back({'+', b[pre + j]}); ++j; }
        else { ops.push_back({'-', a[pre + i]}); ++i; }
    }
    for (size_t k = a.size() - suf; k < a.size(); ++k) ops.push_back({' ', a[k]});
    const size_t ctx = 2;
    size_t idx = 0, la = 1, lb = 1;
    std::vector<size_t> ia(ops.size() + 1), ib(ops.size() + 1);
    for (size_t k = 0; k < ops.size(); ++k) { ia[k] = la; ib[k] = lb; if (ops[k].kind != '+') ++la; if (ops[k].kind != '-') ++lb; }
    while (idx < ops.size()) {
        while (idx < ops.size() && ops[idx].kind == ' ') ++idx;
        if (idx >= ops.size()) break;
        size_t start = idx >= ctx ? idx - ctx : 0, end = idx;
        while (end < ops.size()) {                                   // grow the hunk while changes are within 2*ctx
            size_t next = end;
            while (next < ops.size() && ops[next].kind != ' ') ++next;
            end = next;
            size_t gap = end;
            while (gap < ops.size() && ops[gap].kind == ' ' && gap - end <= 2 * ctx) ++gap;
            if (gap < ops.size() && ops[gap].kind != ' ') { end = gap; continue; }
            break;
        }
        size_t stop = std::min(ops.size(), end + ctx);
        size_t ca = 0, cb = 0;
        for (size_t k = start; k < stop; ++k) { if (ops[k].kind != '+') ++ca; if (ops[k].kind != '-') ++cb; }
        out.push_back("@@ -" + std::to_string(ia[start]) + "," + std::to_string(ca) + " +" + std::to_string(ib[start]) + "," + std::to_string(cb) + " @@");
        for (size_t k = start; k < stop; ++k) out.push_back(std::string(1, ops[k].kind) + ops[k].text);
        idx = stop;
    }
    return out;
}

Json DiffOp(const Json& params, std::string& error) {
    std::string a, b;
    if (!CheckPath(Param(params, "path"), a, error)) return {};
    if (!CheckPath(Param(params, "other"), b, error)) return {};
    for (const auto& p : {a, b})
        if (!fs::is_regular_file(p)) return pai::plugin::detail::Failure("file_not_found", "'" + p + "' is not a file that exists.");
    std::string ha, hb;
    uintmax_t sa = 0, sb = 0;
    if (!DigestFile(a, ha, sa) || !DigestFile(b, hb, sb)) return pai::plugin::detail::Failure("permission_denied", "PAI may not read one of the files.");
    Json out{{"ok", true}, {"path", a}, {"other", b}, {"identical", ha == hb}, {"size", sa}, {"other_size", sb}};
    if (ha != hb && sa <= kDiffMax && sb <= kDiffMax) {
        std::ifstream fa(a, std::ios::binary), fb(b, std::ios::binary);
        std::ostringstream ta, tb;
        ta << fa.rdbuf();
        tb << fb.rdbuf();
        if (ta.str().find('\0') == std::string::npos && tb.str().find('\0') == std::string::npos) {
            bool skipped = false;
            auto lines = UnifiedDiff(SplitLines(ta.str()), SplitLines(tb.str()), skipped);
            if (skipped) { out["diff_skipped"] = true; return out; }
            std::ostringstream text;
            text << "--- " << fs::path(a).filename().string() << "\n+++ " << fs::path(b).filename().string() << "\n";
            for (size_t i = 0; i < lines.size() && i < kDiffLines; ++i) text << lines[i] << "\n";
            out["diff"] = text.str();
            out["diff_truncated"] = lines.size() > kDiffLines;
        }
    }
    return out;
}

Json DuOp(const Json& params, std::string& error) {
    std::string root;
    if (!CheckPath(Param(params, "path"), root, error)) return {};
    std::error_code ec;
    if (!fs::is_directory(root, ec)) {
        return fs::exists(root, ec) ? pai::plugin::detail::Failure("not_a_directory", "That is not a folder.")
                                    : pai::plugin::detail::Failure("file_not_found", "That path does not exist.");
    }
    long long top = 20;
    if (Has(params, "top")) IntParam(params, "top", 1, 200, top);
    struct Child { uintmax_t size; std::string name, kind; size_t files; };
    std::vector<Child> kids;
    uintmax_t total = 0;
    size_t files = 0, dirs = 0, scanned = 0;
    bool truncated = false;
    for (const auto& e : SortedEntries(root)) {
        Child c{0, e.path().filename().string(), "file", 0};
        if (IsRealDir(e.path())) {
            c.kind = "dir";
            ++dirs;
            for (const auto& f : WalkFiles(e.path().string(), "", kMaxScan)) {
                struct stat st;
                if (::lstat(f.c_str(), &st) == 0) { c.size += static_cast<uintmax_t>(st.st_size); ++c.files; }
                if (++scanned >= kMaxScan) { truncated = true; break; }
            }
            files += c.files;
        } else {
            c.size = MakeRow(e.path(), "").size;
            c.files = 1;
            ++files;
            ++scanned;
        }
        total += c.size;
        kids.push_back(std::move(c));
        if (truncated) break;
    }
    std::sort(kids.begin(), kids.end(), [](const Child& a, const Child& b) { return a.size != b.size ? a.size > b.size : a.name < b.name; });
    // entries: the names, biggest first (a list); details: the same rows as tab text (the 1.2.7 `entries`); items: the
    // rows as objects. Same order in all three (shared files.du contract, PAI-ORCH-034 4.4 / 4.7).
    std::ostringstream details;
    Json names = Json::array();
    Json items = Json::array();
    for (size_t i = 0; i < kids.size() && i < static_cast<size_t>(top); ++i) {
        details << kids[i].name << "\t" << kids[i].kind << "\t" << kids[i].size << "\t" << kids[i].files << "\n";
        names.push_back(kids[i].name);
        items.push_back(Json{{"name", kids[i].name}, {"kind", kids[i].kind}, {"size", kids[i].size}});
    }
    return {{"ok", true}, {"path", root}, {"total_bytes", total}, {"files", files},
            {"folders", dirs}, {"truncated", truncated}, {"entries", std::move(names)},
            {"details", details.str()}, {"items", std::move(items)}};
}

// ------------------------------------------------------------------------------------------- archive (tar.gz via tar)

// Runs argv (no shell) and returns its stdout; false when it cannot start, times out, or exits non-zero.
bool RunTar(const std::vector<std::string>& argv, std::string& output, int& status, int timeout_s = 300) {
    int fds[2];
    if (::pipe(fds) != 0) return false;
    pid_t pid = ::fork();
    if (pid < 0) { ::close(fds[0]); ::close(fds[1]); return false; }
    if (pid == 0) {
        ::dup2(fds[1], 1);
        int null = ::open("/dev/null", O_WRONLY);
        if (null >= 0) ::dup2(null, 2);
        ::close(fds[0]); ::close(fds[1]);
        std::vector<char*> args;
        for (const auto& a : argv) args.push_back(const_cast<char*>(a.c_str()));
        args.push_back(nullptr);
        char path_env[] = "PATH=/usr/bin:/bin";
        char lc_env[] = "LC_ALL=C";
        char* envp[] = {path_env, lc_env, nullptr};
        ::execvpe(args[0], args.data(), envp);
        ::_exit(127);
    }
    ::close(fds[1]);
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(timeout_s);
    char buf[65536];
    bool timed_out = false;
    for (;;) {
        struct pollfd pfd{fds[0], POLLIN, 0};
        int r = ::poll(&pfd, 1, 1000);
        if (r > 0) {
            ssize_t n = ::read(fds[0], buf, sizeof buf);
            if (n <= 0) break;
            if (output.size() < (64u << 20)) output.append(buf, static_cast<size_t>(n));
        } else if (std::chrono::steady_clock::now() > deadline) { timed_out = true; ::kill(pid, SIGKILL); break; }
    }
    ::close(fds[0]);
    int st = 0;
    ::waitpid(pid, &st, 0);
    status = WIFEXITED(st) ? WEXITSTATUS(st) : -1;
    return !timed_out && status == 0;
}

Json ArchiveOp(const Json& params, std::string& error) {
    std::string src, dst;
    if (!CheckPath(Param(params, "source"), src, error)) return {};
    if (!CheckPath(Param(params, "destination"), dst, error)) return {};
    const std::string fmt = Param(params, "format");
    if (fmt == "zip" || (fmt.empty() && dst.size() > 4 && dst.substr(dst.size() - 4) == ".zip"))
        return Bad("This device packs tar.gz only (zip needs the server Files plugin).");
    if (!fmt.empty() && fmt != "tar.gz") return Bad("'format' must be tar.gz.");
    std::error_code ec;
    if (!fs::exists(src, ec)) return pai::plugin::detail::Failure("file_not_found", "The source does not exist.");
    if (fs::exists(dst, ec) || fs::is_symlink(dst, ec)) return pai::plugin::detail::Failure("already_exists", "The destination already exists; it is never overwritten.");
    if (fs::is_directory(src, ec) && (dst == src || dst.rfind(src + "/", 0) == 0))
        return Bad("The archive cannot be created inside the folder it packs.");
    fs::create_directories(fs::path(dst).parent_path(), ec);
    fs::path sp(src);
    std::string out;
    int status = 0;
    if (!RunTar({"tar", "-czf", dst, "-C", sp.parent_path().string(), sp.filename().string()}, out, status)) {
        fs::remove(dst, ec);
        return pai::plugin::detail::Failure("archive_failed", "Could not create the archive.");
    }
    return {{"ok", true}, {"source", src}, {"destination", dst}, {"format", "tar.gz"}, {"size", fs::file_size(dst, ec)}};
}

// Every member must be a plain file or folder with a name that stays inside the destination: otherwise nothing is unpacked.
Json ExtractOp(const Json& params, std::string& error) {
    std::string src, dst;
    if (!CheckPath(Param(params, "source"), src, error)) return {};
    if (!CheckPath(Param(params, "destination"), dst, error)) return {};
    std::error_code ec;
    if (!fs::is_regular_file(src, ec)) return pai::plugin::detail::Failure("file_not_found", "The source is not a file that exists.");
    std::string names, verbose;
    int status = 0;
    if (!RunTar({"tar", "-tzf", src}, names, status) || !RunTar({"tar", "-tzvf", src}, verbose, status))
        return Bad("That is not a tar.gz archive (zip needs the server Files plugin).");
    auto name_lines = SplitLines(names), verbose_lines = SplitLines(verbose);
    if (name_lines.size() != verbose_lines.size() || name_lines.size() > 20000)
        return pai::plugin::detail::Failure("unsafe_archive", "The archive has too many members or unusual names.");
    uintmax_t total = 0;
    for (size_t i = 0; i < name_lines.size(); ++i) {
        const std::string& name = name_lines[i];
        const std::string& v = verbose_lines[i];
        bool dir = !v.empty() && v[0] == 'd';
        if (v.empty() || (v[0] != '-' && !dir)) return pai::plugin::detail::Failure("unsafe_archive", "The archive holds links or special files; nothing was unpacked.");
        if (name.empty() || name[0] == '/' || name[0] == '\\') return pai::plugin::detail::Failure("unsafe_archive", "The archive has absolute names; nothing was unpacked.");
        for (size_t s = 0, e; s <= name.size(); s = e + 1) {
            e = name.find('/', s);
            if (e == std::string::npos) e = name.size();
            if (name.substr(s, e - s) == "..") return pai::plugin::detail::Failure("unsafe_archive", "The archive has '..' names; nothing was unpacked.");
        }
        // verbose: perms owner/group size date time name
        std::istringstream cols(v);
        std::string perms, owner, size;
        cols >> perms >> owner >> size;
        try { total += std::stoull(size); } catch (...) {}
        if (total > (1ull << 30)) return pai::plugin::detail::Failure("unsafe_archive", "The archive would unpack to more than 1 GB.");
    }
    fs::create_directories(dst, ec);
    std::string out;
    if (!RunTar({"tar", "-xzf", src, "-C", dst, "--no-same-owner", "--no-same-permissions", "--skip-old-files"}, out, status))
        return pai::plugin::detail::Failure("extract_failed", "Could not unpack the archive.");
    size_t files = 0;
    for (const auto& v : verbose_lines) if (!v.empty() && v[0] == '-') ++files;
    return {{"ok", true}, {"source", src}, {"destination", dst}, {"extracted", files}, {"bytes", total}};
}

Json DispatchFiles(
    const std::string& capability,
    const Json& params,
    std::string& error) {
    if (capability == "files.list")   return ListOp(params, error);
    if (capability == "files.read")   return ReadOp(params, error);
    if (capability == "files.write")  return WriteOp(params, error);
    if (capability == "files.stat")   return StatOp(params, error);
    if (capability == "files.delete") return DeleteOp(params, error);
    if (capability == "files.copy")   return CopyMoveOp(params, false, error);
    if (capability == "files.move")   return CopyMoveOp(params, true, error);
    if (capability == "files.grep")    return GrepOp(params, error);
    if (capability == "files.mkdir")   return MkdirOp(params, error);
    if (capability == "files.hash")    return HashOp(params, error);
    if (capability == "files.diff")    return DiffOp(params, error);
    if (capability == "files.du")      return DuOp(params, error);
    if (capability == "files.archive") return ArchiveOp(params, error);
    if (capability == "files.extract") return ExtractOp(params, error);
    error = "unknown_capability";
    return {};
}

}  // namespace

PAI_PLUGIN_REGISTER(
    "pai.files",
    ({"files.list", "files.read", "files.write", "files.stat",
      "files.delete", "files.copy", "files.move", "files.grep", "files.mkdir", "files.hash", "files.diff",
      "files.du", "files.archive", "files.extract"}),
    ({"filesystem"}),
    &DispatchFiles
)