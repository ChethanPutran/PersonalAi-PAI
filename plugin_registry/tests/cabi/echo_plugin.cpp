// Reference `contract.echo` plugin built on the shared C++ plugin runtime (shared/pai_plugin_common.h), plus a
// tiny driver: reads "capability<TAB>k=v<TAB>k=v..." lines on stdin, prints the result as one JSON object per line
// ("rc", "err", and the key/value result). tests/test_cabi_conformance.py feeds it interface/vectors.json.
#include "pai_plugin_common.h"

#include <iostream>
#include <sstream>

namespace {
pai::plugin::ResultMap Dispatch(const std::string &cap, const pai::plugin::ResultMap &p, std::string &error)
{
    if (cap == "contract.echo")
    {
        auto it = p.find("text");
        if (it == p.end())
        {
            error = "bad_parameter: text is required";
            return {};
        }
        return {{"ok", "true"}, {"text", it->second}, {"length", std::to_string([&] {
                    size_t n = 0; // count code points, like the Python reference
                    for (unsigned char c : it->second) if ((c & 0xC0) != 0x80) ++n;
                    return n; }())}};
    }
    if (cap == "contract.fail")
    {
        error = "device_error: always fails";
        return {{"hint", "this capability exists to test errors"}};
    }
    if (cap == "contract.throw")
        throw std::runtime_error("boom");
    error = "unknown_capability";
    return {};
}
} // namespace

PAI_PLUGIN_REGISTER("contract", ({"contract.echo", "contract.fail"}), ({}), &Dispatch)

static std::string J(const std::string &s)
{
    std::string o = "\"";
    for (unsigned char c : s)
    {
        if (c == '"' || c == '\\') { o += '\\'; o += c; }
        else if (c == '\n') o += "\\n";
        else if (c < 0x20) { char b[8]; snprintf(b, sizeof b, "\\u%04x", c); o += b; }
        else o += c;
    }
    return o + "\"";
}

int main()
{
    auto *m = pai_plugin_module_create();
    std::string line;
    while (std::getline(std::cin, line))
    {
        std::vector<std::string> parts;
        std::stringstream ss(line);
        for (std::string f; std::getline(ss, f, '\t');) parts.push_back(f);
        std::vector<std::string> keys, vals;
        for (size_t i = 1; i < parts.size(); ++i)
        {
            auto e = parts[i].find('=');
            keys.push_back(parts[i].substr(0, e));
            vals.push_back(e == std::string::npos ? "" : parts[i].substr(e + 1));
        }
        std::vector<pai_kv_t> kv;
        for (size_t i = 0; i < keys.size(); ++i) kv.push_back({keys[i].c_str(), vals[i].c_str()});
        pai_kv_list_t in{kv.data(), kv.size()}, out{};
        char *err = nullptr;
        int rc = m->invoke(parts.empty() ? "" : parts[0].c_str(), &in, &out, &err);
        std::cout << "{\"rc\":" << rc << ",\"err\":" << (err ? J(err) : "null") << ",\"result\":{";
        for (size_t i = 0; i < out.count; ++i)
            std::cout << (i ? "," : "") << J(out.items[i].key) << ":" << J(out.items[i].value);
        std::cout << "}}\n";
        m->free_kv_list(&out);
        if (err) m->free_string(err);
    }
}
