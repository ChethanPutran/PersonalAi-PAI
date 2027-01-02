#pragma once

// files.grep, files.grep_groups and files.count: a file of any size is searched here, on the device, and only what was
// found travels back. The results are the ones of the server plugin (files_server), so one plan reads the same anywhere.

#include "pai_plugin_common.h"

#include <string>
#include <vector>

namespace pai_files {

struct SearchRequest {
    std::string root;                 // checked, resolved path
    bool root_is_dir = false;
    std::vector<std::string> files;   // what is searched, in order
    std::string pattern;
    bool regex = false;
    bool ignore_case = false;
    long long context = 0;            // lines around a match, 0 to 5
    long long cap = 200;              // matching lines returned
    bool group = false;               // each kind of line once, with its number
};

pai::plugin::Json Search(const SearchRequest& request);

// The number of lines of a file of any size, as `wc -l` counts them, and a last line without an end.
pai::plugin::Json CountLines(const std::string& path);

}  // namespace pai_files
