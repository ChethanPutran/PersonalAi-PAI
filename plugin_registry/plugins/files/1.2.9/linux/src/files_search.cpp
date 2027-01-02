#include "files_search.h"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <memory>
#include <optional>
#include <regex>
#include <string_view>
#include <sys/stat.h>
#include <unordered_map>

namespace pai_files {
namespace {

using pai::plugin::Json;

constexpr size_t kLineMax = 2000;              // characters of a line a regular expression looks at
constexpr double kBudgetSeconds = 40.0;        // a file has no size limit, a search has this time
constexpr double kFullSeconds = 15.0;          // a folder of many files, when as many matches as asked for were found
constexpr size_t kShownMax = 400;              // characters of a line that are returned (cut around the match)
constexpr size_t kTextMax = 28000;             // bytes of text returned: a summary step reads 30 000 characters of it
constexpr size_t kSharedFiles = 20;            // up to this many files share the result fairly
constexpr size_t kBlockBytes = 4u << 20;       // of a file in memory at a time
constexpr size_t kLongestLine = 2 * kBlockBytes;  // a longer one is looked at in pieces
constexpr size_t kKindsMax = 1000;             // kinds of lines told apart in one file; more are only counted
constexpr long long kMaxMatches = 1000;

using Clock = std::chrono::steady_clock;

double Since(Clock::time_point start) { return std::chrono::duration<double>(Clock::now() - start).count(); }

struct CloseFile {
    void operator()(FILE* f) const { std::fclose(f); }
};
using File = std::unique_ptr<FILE, CloseFile>;

File Open(const std::string& path) { return File(std::fopen(path.c_str(), "rb")); }

size_t SizeOf(const std::string& path) {
    struct stat st;
    return ::stat(path.c_str(), &st) == 0 ? static_cast<size_t>(st.st_size) : 0;
}

void LowerAscii(std::string& s) {
    for (auto& c : s)
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
}

bool IsDigit(char c) { return c >= '0' && c <= '9'; }
bool IsHex(char c) { return IsDigit(c) || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F'); }

// ------------------------------------------------------------------------------------------------ what is looked for

// A quantified group that holds a quantifier, such as (a+)+, can take for ever in std::regex, which cannot be stopped.
bool RepeatsARepeat(const std::string& pattern) {
    auto unbounded = [&](size_t i) {
        if (i >= pattern.size()) return false;
        if (pattern[i] == '+' || pattern[i] == '*') return true;
        if (pattern[i] != '{') return false;
        const size_t end = pattern.find('}', i);
        return end != std::string::npos && end > i + 1 && pattern[end - 1] == ',';
    };
    std::vector<bool> groups;
    for (size_t i = 0; i < pattern.size(); ++i) {
        const char c = pattern[i];
        if (c == '\\') { ++i; continue; }
        if (c == '[') {
            for (++i; i < pattern.size() && pattern[i] != ']'; ++i)
                if (pattern[i] == '\\') ++i;
            continue;
        }
        if (c == '(') groups.push_back(false);
        else if (c == ')' && !groups.empty()) {
            const bool repeats = groups.back();
            groups.pop_back();
            if (repeats && unbounded(i + 1)) return true;
            if (repeats && !groups.empty()) groups.back() = true;
        } else if (unbounded(i) && !groups.empty()) {
            groups.back() = true;
        }
    }
    return false;
}

// Plain words where the pattern is plain words (`a|b|c` is three of them, and far faster than a regular expression),
// else a regular expression, which looks at the start of a line only.
class Matcher {
  public:
    // "" or why the pattern cannot be used (an error code).
    std::string Init(const std::string& pattern, bool regex, bool ignore_case) {
        icase_ = ignore_case;
        if (!regex) {
            words_.push_back(pattern);
        } else if (pattern.find_first_of("\\.^$*+?{}[]()") == std::string::npos) {
            for (size_t at = 0;;) {
                const size_t bar = pattern.find('|', at);
                words_.push_back(pattern.substr(at, bar == std::string::npos ? bar : bar - at));
                if (bar == std::string::npos) break;
                at = bar + 1;
            }
            if (std::any_of(words_.begin(), words_.end(), [](const std::string& w) { return w.empty(); })) words_.clear();
        }
        if (words_.empty()) {
            if (RepeatsARepeat(pattern)) return "pattern_too_slow";
            try {
                auto flags = std::regex::ECMAScript;
                if (ignore_case) flags |= std::regex::icase;
                rx_.emplace(pattern, flags);
            } catch (const std::regex_error&) {
                return "bad_parameter";
            }
        }
        if (icase_)
            for (auto& w : words_) LowerAscii(w);
        return "";
    }

    bool plain() const { return !words_.empty(); }
    bool ignore_case() const { return icase_; }

    // `line` as it is in the file, `lowered` the same in lower case (only read for a plain search that ignores case).
    bool Matches(std::string_view line, std::string_view lowered) const {
        if (rx_) {
            std::string_view seen = line.substr(0, kLineMax);
            while (!seen.empty() && seen.back() == '\r') seen.remove_suffix(1);
            return std::regex_search(seen.begin(), seen.end(), *rx_);
        }
        const std::string_view text = icase_ ? lowered : line;
        for (const auto& w : words_)
            if (text.find(w) != std::string_view::npos) return true;
        return false;
    }

    // Where the first word starts, npos for a regular expression.
    size_t Find(const std::string& line) const {
        std::string text = line;
        if (icase_) LowerAscii(text);
        size_t first = std::string::npos;
        for (const auto& w : words_) first = std::min(first, text.find(w));
        return first;
    }

  private:
    std::vector<std::string> words_;
    std::optional<std::regex> rx_;
    bool icase_ = false;
};

// ------------------------------------------------------------------------------------------------ lines of a file

// A UTF-8 character is never cut in two.
size_t Boundary(const std::string& text, size_t at) {
    while (at > 0 && at < text.size() && (static_cast<unsigned char>(text[at]) & 0xC0) == 0x80) --at;
    return at;
}

// A long line is cut around the match; for a regular expression its start is kept.
std::string Shown(const std::string& line, const Matcher& matcher) {
    if (line.size() <= kShownMax) return line;
    size_t start = 0;
    if (matcher.plain()) {
        const size_t found = matcher.Find(line);
        if (found != std::string::npos && found > kShownMax / 4) start = std::min(found - kShownMax / 4, line.size() - kShownMax);
    }
    start = Boundary(line, start);
    const size_t end = Boundary(line, start + kShownMax);
    return (start ? "..." : "") + line.substr(start, end - start) + (end < line.size() ? "..." : "");
}

std::string WithoutReturn(std::string_view line) {
    while (!line.empty() && line.back() == '\r') line.remove_suffix(1);
    return std::string(line);
}

// The lines of an open file, in blocks. `line` gets (offset, number from 1, text); `more` is asked after each block
// whether to go on. A line longer than kLongestLine arrives in pieces that have the same number.
template <class Line, class More>
void ForEachLine(FILE* f, Line line, More more) {
    std::string block, rest;
    std::vector<char> buffer(kBlockBytes);
    size_t offset = 0, number = 1;
    for (;;) {
        const size_t got = std::fread(buffer.data(), 1, buffer.size(), f);
        block = std::move(rest);
        rest.clear();
        block.append(buffer.data(), got);
        if (got != 0) {
            const size_t cut = block.rfind('\n');
            if (cut == std::string::npos) {
                if (block.size() < kLongestLine) { rest = std::move(block); continue; }
            } else {
                rest = block.substr(cut + 1);
                block.resize(cut + 1);
            }
        }
        if (block.empty()) return;
        size_t at = 0;
        while (at < block.size()) {
            const size_t end = block.find('\n', at);
            const size_t stop = end == std::string::npos ? block.size() : end;
            line(offset + at, number, std::string_view(block).substr(at, stop - at));
            if (end == std::string::npos) break;
            ++number;
            at = end + 1;
        }
        offset += block.size();
        if (!more(offset) || got == 0) return;
    }
}

// ------------------------------------------------------------------------------------------------ kinds of lines

// `shape` at `at`: d a digit, U an upper and l a lower case letter, b a space or a digit, anything else itself.
bool Take(const std::string& s, size_t& at, const char* shape) {
    size_t i = at;
    for (const char* c = shape; *c; ++c, ++i) {
        if (i >= s.size()) return false;
        const char have = s[i];
        const bool fits = *c == 'd' ? IsDigit(have)
                          : *c == 'U' ? have >= 'A' && have <= 'Z'
                          : *c == 'l' ? have >= 'a' && have <= 'z'
                          : *c == 'b' ? have == ' ' || IsDigit(have)
                                      : have == *c;
        if (!fits) return false;
    }
    at = i;
    return true;
}

bool TakeFraction(const std::string& s, size_t& at) {
    if (at + 1 >= s.size() || (s[at] != '.' && s[at] != ',') || !IsDigit(s[at + 1])) return false;
    size_t i = at + 1;
    for (int n = 0; n < 9 && i < s.size() && IsDigit(s[i]); ++n) ++i;
    at = i;
    return true;
}

// The end of the time that starts at `at`, npos when none does.
size_t TimeAt(const std::string& s, size_t at) {
    size_t i = at;
    if (Take(s, i, "dddd-dd-dd") && i < s.size() && (s[i] == 'T' || s[i] == ' ') && Take(s, ++i, "dd:dd")) {
        if (Take(s, i, ":dd")) TakeFraction(s, i);
        if (!Take(s, i, "Z") && i < s.size() && (s[i] == '+' || s[i] == '-')) {
            size_t zone = i + 1;
            if (Take(s, zone, "dd")) {
                Take(s, zone, ":");
                if (Take(s, zone, "dd")) i = zone;
            }
        }
        return i;
    }
    i = at;
    if (Take(s, i, "dd/Ull/dddd:dd:dd:dd")) {
        if (!Take(s, i, " +dddd")) Take(s, i, " -dddd");
        return i;
    }
    i = at;
    if (Take(s, i, "Ull bd dd:dd:dd")) return i;
    i = at;
    if (Take(s, i, "dd:dd:dd")) {
        TakeFraction(s, i);
        return i;
    }
    return std::string::npos;
}

std::string Strip(const std::string& s) {
    const size_t first = s.find_first_not_of(" \t\r\n\f\v");
    if (first == std::string::npos) return "";
    return s.substr(first, s.find_last_not_of(" \t\r\n\f\v") - first + 1);
}

// Numbers, hexadecimal values and long ids become '#': lines that differ only in them are one kind.
std::string Key(const std::string& s) {
    std::string out;
    size_t i = 0;
    while (i < s.size()) {
        if (s[i] == '0' && i + 2 < s.size() && s[i + 1] == 'x' && IsHex(s[i + 2])) {
            for (i += 2; i < s.size() && IsHex(s[i]); ++i) {}
            out += '#';
            continue;
        }
        if (IsHex(s[i])) {
            // an id: 12 or more hexadecimal characters and dashes, with a digit among the first ones
            size_t digit = i;
            while (digit < s.size() && digit - i < 40 &&
                   ((s[digit] >= 'a' && s[digit] <= 'f') || (s[digit] >= 'A' && s[digit] <= 'F') || s[digit] == '-'))
                ++digit;
            if (digit < s.size() && IsDigit(s[digit])) {
                size_t end = i + 1;
                while (end < s.size() && (IsHex(s[end]) || s[end] == '-')) ++end;
                if (end - i >= 12) {
                    i = end;
                    out += '#';
                    continue;
                }
            }
        }
        if (IsDigit(s[i])) {
            while (i < s.size() && IsDigit(s[i])) ++i;
            while (i + 1 < s.size() && (s[i] == '.' || s[i] == ':') && IsDigit(s[i + 1]))
                for (++i; i < s.size() && IsDigit(s[i]); ++i) {}
            out += '#';
            continue;
        }
        out += s[i++];
    }
    return out;
}

// Lines that are the same but for times, numbers and ids.
struct Kind {
    size_t count = 0, line = 0;
    std::string first, last, sample;

    std::string Told(const std::string& shown) const {
        std::string when = first.empty() ? "" : ", " + first;
        if (!last.empty() && last != first) when += " to " + last;
        return "  " + (count == 1 ? std::string("once") : std::to_string(count) + " times") + when + ", first in line " +
               std::to_string(line) + ": " + shown + "\n";
    }
};

struct Hit {
    size_t line, offset;
    std::string text;
};

// What a search found in one file.
struct Found {
    std::string path, label;
    size_t total = 0;          // matching lines
    size_t others = 0;         // lines of more kinds than are told apart
    std::vector<Hit> kept;
    std::vector<Kind> kinds;   // in the order they were first seen
    std::unordered_map<std::string, size_t> by_key;

    void AddKind(size_t line, const std::string& text) {
        size_t start = std::string::npos, end = std::string::npos;
        for (size_t i = 0; i < text.size() && end == std::string::npos; ++i) {
            end = TimeAt(text, i);
            start = i;
        }
        const bool timed = end != std::string::npos;
        const std::string when = timed ? text.substr(start, end - start) : "";
        const std::string rest = Strip(timed ? text.substr(0, start) + text.substr(end) : text);
        const std::string key = Key(rest);
        auto it = by_key.find(key);
        if (it == by_key.end()) {
            if (kinds.size() >= kKindsMax) { ++others; return; }
            it = by_key.emplace(key, kinds.size()).first;
            kinds.push_back({0, line, when, when, rest});
        }
        Kind& kind = kinds[it->second];
        ++kind.count;
        if (!when.empty()) kind.last = when;
    }
};

// ------------------------------------------------------------------------------------------------ what is returned

// The lines before and after the line that starts at `offset`.
void Around(const std::string& path, size_t offset, size_t context, std::vector<std::string>& before,
            std::vector<std::string>& after) {
    File f = Open(path);
    if (!f) return;
    const size_t room = context * kLineMax;
    const size_t from = offset > room ? offset - room : 0;
    std::string head(offset - from, '\0');
    if (fseeko(f.get(), static_cast<off_t>(from), SEEK_SET) != 0) return;
    head.resize(std::fread(head.data(), 1, head.size(), f.get()));
    if (!head.empty()) {
        std::vector<std::string> lines;
        for (size_t at = 0;;) {
            const size_t end = head.find('\n', at);
            lines.push_back(WithoutReturn(std::string_view(head).substr(at, end == std::string::npos ? end : end - at)));
            if (end == std::string::npos) break;
            at = end + 1;
        }
        lines.pop_back();   // what follows the last line end is the start of the match itself
        before.assign(lines.end() - std::min(lines.size(), context), lines.end());
    }
    if (fseeko(f.get(), static_cast<off_t>(offset), SEEK_SET) != 0) return;
    size_t wanted = context + 1;   // the match itself is read and left out
    std::string line;
    bool any = false;
    for (int c; wanted > 0 && (c = std::fgetc(f.get())) != EOF;) {
        any = true;
        if (c != '\n') {
            if (line.size() < kShownMax * 4) line += static_cast<char>(c);
            continue;
        }
        if (wanted <= context) after.push_back(WithoutReturn(line));
        --wanted;
        line.clear();
        any = false;
    }
    if (any && wanted > 0 && wanted <= context) after.push_back(WithoutReturn(line));
}

// One piece of text per match: its line and the context lines no earlier match has shown.
std::vector<std::string> HitBlocks(const Found& found, size_t context, const Matcher& matcher) {
    std::vector<std::string> blocks;
    std::vector<size_t> marked;
    for (const auto& hit : found.kept) marked.push_back(hit.line);
    size_t shown = 0;   // the last line already written: the matches are in the order of the file
    for (const auto& hit : found.kept) {
        std::vector<std::string> before, after;
        if (context) Around(found.path, hit.offset, context, before, after);
        size_t number = hit.line - before.size();
        std::vector<std::string> lines = std::move(before);
        lines.push_back(hit.text);
        lines.insert(lines.end(), after.begin(), after.end());
        std::string block;
        for (const auto& one : lines) {
            if (number > shown) {
                shown = number;
                const bool match = std::binary_search(marked.begin(), marked.end(), number);
                block += found.label + ":" + std::to_string(number) + (match ? ":" : "-") + " " + Shown(one, matcher) + "\n";
            }
            ++number;
        }
        if (context) block += "--\n";
        blocks.push_back(std::move(block));
    }
    return blocks;
}

// One piece of text per kind of line, the most frequent first. The first one starts with the name of the file.
std::vector<std::string> KindBlocks(const Found& found, const Matcher& matcher) {
    std::vector<const Kind*> kinds;
    for (const auto& kind : found.kinds) kinds.push_back(&kind);
    std::stable_sort(kinds.begin(), kinds.end(), [](const Kind* a, const Kind* b) { return a->count > b->count; });
    std::vector<std::string> blocks;
    for (const Kind* kind : kinds) blocks.push_back(kind->Told(Shown(kind->sample, matcher)));
    if (blocks.empty()) return blocks;
    const std::string number = found.others ? "more than " + std::to_string(kKindsMax) + " kinds"
                               : kinds.size() == 1 ? "1 kind" : std::to_string(kinds.size()) + " kinds";
    const std::string lines = found.total == 1 ? "1 matching line" : std::to_string(found.total) + " matching lines";
    blocks.front() = found.label + ": " + lines + ", " + number + "\n" + blocks.front();
    return blocks;
}

// How many matches of each file are returned: one from every file in turn, until `cap` or the text limit.
std::vector<size_t> Share(const std::vector<std::vector<std::string>>& groups, size_t cap) {
    std::vector<size_t> taken(groups.size(), 0), open;
    for (size_t n = 0; n < groups.size(); ++n)
        if (!groups[n].empty()) open.push_back(n);
    size_t left = cap, room = kTextMax;
    while (!open.empty()) {
        const std::vector<size_t> round = open;
        for (size_t n : round) {
            const size_t size = groups[n][taken[n]].size();
            if (left == 0 || size > room) return taken;
            ++taken[n];
            --left;
            room -= size;
            if (taken[n] == groups[n].size()) open.erase(std::find(open.begin(), open.end(), n));
        }
    }
    return taken;
}

// `17.3 MB`
std::string Amount(size_t bytes) {
    if (bytes < 1000) return std::to_string(bytes) + " bytes";
    double size = static_cast<double>(bytes) / 1000;
    const char* unit = "KB";
    if (size >= 1000) { size /= 1000; unit = "MB"; }
    if (size >= 1000) { size /= 1000; unit = "GB"; }
    char out[32];
    std::snprintf(out, sizeof out, "%.1f %s", size, unit);
    return out;
}

// One search through files of any size. Every matching line is counted; only some are kept.
class Run {
  public:
    Run(const SearchRequest& request, const Matcher& matcher) : request_(request), matcher_(matcher) {}

    void All() {
        for (const auto& path : request_.files) {
            if (IsOver()) { complete_ = false; return; }
            One(path);
        }
    }

    Json Result() const;

  private:
    bool IsOver() const {
        // few files: each gets its part, whatever the first ones hold
        const bool full = request_.files.size() > kSharedFiles && kept_ >= static_cast<size_t>(request_.cap) && !request_.group;
        return Since(started_) > (full ? kFullSeconds : kBudgetSeconds);
    }

    void One(const std::string& path) {
        File f = Open(path);
        if (!f) { ++skipped_; ++unread_; return; }
        char head[4096];
        const size_t got = std::fread(head, 1, sizeof head, f.get());
        if (std::ferror(f.get())) { ++skipped_; ++unread_; return; }
        if (std::memchr(head, 0, got)) { ++skipped_; return; }   // binary
        std::rewind(f.get());
        ++scanned_;
        Found found;
        found.path = path;
        found.label = request_.root_is_dir ? path : path.substr(path.find_last_of('/') + 1);
        const size_t cap = static_cast<size_t>(request_.cap);
        const size_t room = request_.files.size() <= kSharedFiles ? cap : cap - std::min(cap, kept_);
        const size_t size = SizeOf(path);
        const bool lower = matcher_.plain() && matcher_.ignore_case();
        std::string lowered;
        size_t read = 0;
        ForEachLine(
            f.get(),
            [&](size_t offset, size_t number, std::string_view line) {
                if (lower) {
                    lowered.assign(line);
                    LowerAscii(lowered);
                }
                if (!matcher_.Matches(line, lowered)) return;
                ++found.total;
                if (request_.group) found.AddKind(number, WithoutReturn(line));
                else if (found.kept.size() < room) found.kept.push_back({number, offset, WithoutReturn(line)});
            },
            [&](size_t done) {
                bytes_ += done - read;
                read = done;
                if (IsOver() && done < size) { complete_ = false; return false; }
                return true;
            });
        kept_ += found.kept.size();
        if (found.total) found_.push_back(std::move(found));
    }

    // What was not searched, for the user. Empty when everything was.
    std::string Note() const {
        std::string said;
        if (!complete_) {
            size_t whole = 0;
            for (const auto& path : request_.files) whole += SizeOf(path);
            said = "Not everything was searched: " + Amount(bytes_) + " of " + Amount(whole) + ", " +
                   std::to_string(scanned_) + " of " + std::to_string(request_.files.size()) + " files, then the time was up.";
        }
        if (unread_) {
            if (!said.empty()) said += " ";
            said += std::to_string(unread_) + (unread_ == 1 ? " file" : " files") + " could not be read.";
        }
        return said;
    }

    const SearchRequest& request_;
    const Matcher& matcher_;
    std::vector<Found> found_;
    size_t kept_ = 0, scanned_ = 0, skipped_ = 0, unread_ = 0, bytes_ = 0;
    bool complete_ = true;
    Clock::time_point started_ = Clock::now();
};

Json Run::Result() const {
    std::vector<std::vector<std::string>> groups;
    for (const auto& one : found_)
        groups.push_back(request_.group ? KindBlocks(one, matcher_)
                                        : HitBlocks(one, static_cast<size_t>(request_.context), matcher_));
    const auto taken = Share(groups, static_cast<size_t>(request_.group ? kMaxMatches : request_.cap));
    size_t total = 0, sent = 0, kinds = 0;
    bool shown = true;
    std::string text;
    for (size_t i = 0; i < found_.size(); ++i) {
        const Found& one = found_[i];
        total += one.total;
        sent += taken[i];
        kinds += one.kinds.size();
        shown = shown && taken[i] == groups[i].size() && !one.others;
        for (size_t n = 0; n < taken[i]; ++n) text += groups[i][n];
        if (request_.group && taken[i] > 0 && (taken[i] < groups[i].size() || one.others)) text += "  and lines of more kinds\n";
    }
    const bool whole = complete_ && !unread_;
    const size_t matches = request_.group ? total : sent;
    std::string searched;
    for (size_t i = 0; i < request_.files.size() && i < 50; ++i) searched += request_.files[i] + "\n";
    Json out = {{"ok", true},
                {"path", request_.root},
                {"matches", matches},
                {"total_matches", total},
                {"complete", whole},
                {"files_with_matches", found_.size()},
                {"files_scanned", scanned_},
                {"files_skipped", skipped_},
                {"truncated", !whole || !shown || matches < total},
                {"searched", searched},
                {"bytes_searched", bytes_},
                {"text", text}};
    const std::string note = Note();
    if (!note.empty()) out["note"] = note;
    if (request_.group) out["kinds"] = kinds;
    return out;
}

}  // namespace

Json Search(const SearchRequest& request) {
    Matcher matcher;
    const std::string problem = matcher.Init(request.pattern, request.regex, request.ignore_case);
    if (problem == "bad_parameter") return pai::plugin::detail::Failure(problem, "'pattern' is not a valid regular expression.");
    if (!problem.empty()) {
        Json out = pai::plugin::detail::Failure(problem, "That regular expression takes too long to match.");
        out["hint"] = "Use a simpler pattern, or search for plain text (regex: false).";
        return out;
    }
    Run run(request, matcher);
    run.All();
    return run.Result();
}

Json CountLines(const std::string& path) {
    struct stat st;
    if (::stat(path.c_str(), &st) != 0 || !S_ISREG(st.st_mode))
        return pai::plugin::detail::Failure("file_not_found", "That is not a file that exists.");
    File f = Open(path);
    if (!f) return pai::plugin::detail::Failure("permission_denied", "PAI may not read that file (the device's own permissions).");
    const auto started = Clock::now();
    std::vector<char> block(kBlockBytes);
    size_t lines = 0, size = 0;
    char last = '\n';
    for (size_t got; (got = std::fread(block.data(), 1, block.size(), f.get())) > 0;) {
        lines += static_cast<size_t>(std::count(block.data(), block.data() + got, '\n'));
        size += got;
        last = block[got - 1];
        if (Since(started) > kBudgetSeconds && size < static_cast<size_t>(st.st_size))
            return pai::plugin::detail::Failure("too_slow", "Counting the lines takes too long: " + Amount(size) +
                                                                " were read in 40 seconds.");
    }
    return {{"ok", true}, {"path", path}, {"lines", lines + (last != '\n')}, {"size", size}};
}

}  // namespace pai_files
