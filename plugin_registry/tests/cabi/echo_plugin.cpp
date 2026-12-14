// Reference `contract` plugin built on the shared C++ plugin runtime (shared/pai_plugin_common.h, C ABI v2), plus a
// tiny driver. The driver reads one request per stdin line, "capability<TAB>params json", calls the module through the
// real C ABI and prints one JSON line: {"abi":N,"rc":N,"result":<the result json>,"blobs":[{name,mime_type,hex}]}.
// tests/test_cabi_conformance.py feeds it interface/vectors.json.
#include "pai_plugin_common.h"

#include <iostream>
#include <sstream>

using pai::plugin::Json;

namespace {
Json Dispatch(const std::string &cap, const Json &p, std::string &error)
{
    if (cap == "contract.echo")
    {
        if (!pai::plugin::Has(p, "text"))
        {
            error = "bad_parameter: text is required";
            return {};
        }
        const std::string text = pai::plugin::Str(p, "text");
        size_t n = 0; // count code points, like the Python reference
        for (unsigned char c : text)
            if ((c & 0xC0) != 0x80)
                ++n;
        return Json{{"text", text}, {"length", n}};
    }
    if (cap == "contract.typed")
        return Json{{"value", p.value("value", Json())}};
    if (cap == "contract.sum")
        return Json{{"sum", pai::plugin::Int(p, "a") + pai::plugin::Int(p, "b")}, {"big", int64_t{9007199254740993}}};
    if (cap == "contract.fail")
    {
        error = "device_error: always fails";
        return Json{{"hint", "this capability exists to test errors"}};
    }
    if (cap == "contract.throw")
        throw std::runtime_error("boom");
    if (cap == "contract.blob")
    {
        if (pai::plugin::Bool(p, "dangling"))
            return Json{{"data", Json{{"$blob", "nowhere"}}}};
        if (pai::plugin::Bool(p, "fail"))
        {
            pai::plugin::AttachBlob("payload", "text/plain", {'x'});
            error = "device_error: failed after attaching a blob";
            return {};
        }
        if (pai::plugin::Bool(p, "badtext"))
            return Json{{"text", std::string("a\xff") + "b"}};
        std::vector<unsigned char> bytes;
        std::string mime = "text/plain";
        if (pai::plugin::Has(p, "size"))
        {
            bytes.assign(static_cast<size_t>(pai::plugin::Int(p, "size")), 'z');
            mime = "application/octet-stream";
        }
        else if (pai::plugin::Has(p, "bytes"))
        {
            for (const auto &b : p.at("bytes"))
                bytes.push_back(static_cast<unsigned char>(b.get<int>()));
            mime = "application/octet-stream";
        }
        else
        {
            const std::string t = pai::plugin::Str(p, "text");
            bytes.assign(t.begin(), t.end());
        }
        return Json{{"data", pai::plugin::AttachBlob("payload", mime, std::move(bytes))}};
    }
    error = "unknown_capability";
    return {};
}
} // namespace

PAI_PLUGIN_REGISTER("contract", ({"contract.echo", "contract.fail", "contract.typed", "contract.sum", "contract.blob"}), ({}), &Dispatch)

static std::string Hex(const unsigned char *d, size_t n)
{
    static const char *k = "0123456789abcdef";
    std::string s;
    for (size_t i = 0; i < n; ++i)
    {
        s += k[d[i] >> 4];
        s += k[d[i] & 15];
    }
    return s;
}

int main()
{
    if (pai_plugin_abi_version() != PAI_PLUGIN_ABI_VERSION)
        return 3;
    auto *m = pai_plugin_module_create();
    std::string line;
    while (std::getline(std::cin, line))
    {
        const auto tab = line.find('\t');
        const std::string cap = line.substr(0, tab);
        const std::string params = tab == std::string::npos ? "{}" : line.substr(tab + 1);
        pai_result_t out{};
        const int rc = m->invoke(cap.c_str(), params.c_str(), &out);
        Json blobs = Json::array();
        for (size_t i = 0; i < out.blob_count; ++i)
            blobs.push_back(Json{{"name", out.blobs[i].name}, {"mime_type", out.blobs[i].mime_type}, {"hex", Hex(out.blobs[i].data, out.blobs[i].length)}});
        // The result is printed as text so the test sees exactly what the host would parse.
        std::cout << "{\"abi\":" << m->abi_version << ",\"rc\":" << rc << ",\"result\":" << out.json << ",\"blobs\":" << blobs.dump() << "}\n";
        m->free_result(&out);
        if (out.json || out.blobs || out.blob_count)
            return 4; // free_result must leave the struct zeroed
    }
}
