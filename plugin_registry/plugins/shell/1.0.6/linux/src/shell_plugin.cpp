#include "pai_plugin_common.h"
#include "pai_system_helpers.h"

#include <cstdlib>
#include <string>

namespace
{

    // Any command may run: the person approves each one after reading it (PAI-PLG-010). An owner who wants a limit
    // sets PAI_SHELL_WHITELIST (semicolon-separated prefixes); then only those run, without shell metacharacters.
    // The approval shows a command up to 4000 characters. A longer one would run a part nobody was shown.
    constexpr size_t kMaxCommandChars = 4000;

    // Characters as the approval counts them (UTF-8 continuation bytes do not start one).
    size_t Characters(const std::string &text)
    {
        size_t n = 0;
        for (unsigned char c : text)
            if ((c & 0xC0) != 0x80)
                ++n;
        return n;
    }

    // Control characters can hide or reorder what the person reads; a tab or a new line cannot.
    bool HasHiddenCharacters(const std::string &text)
    {
        for (unsigned char c : text)
            if ((c < 0x20 && c != '\t' && c != '\n') || c == 0x7F)
                return true;
        // U+200E/F, U+202A..E (E2 80 8E/8F/AA..AE) and U+2066..9 (E2 81 A6..A9) change the reading direction.
        for (size_t i = 0; i + 2 < text.size(); ++i)
        {
            const auto a = static_cast<unsigned char>(text[i]);
            const auto b = static_cast<unsigned char>(text[i + 1]);
            const auto d = static_cast<unsigned char>(text[i + 2]);
            if (a == 0xE2 && b == 0x80 && (d == 0x8E || d == 0x8F || (d >= 0xAA && d <= 0xAE)))
                return true;
            if (a == 0xE2 && b == 0x81 && d >= 0xA6 && d <= 0xA9)
                return true;
        }
        return false;
    }

    using pai::plugin::Json;

    Json DispatchShell(
        const std::string &capability,
        const Json &params,
        std::string &error)
    {

        if (capability != "shell.exec")
        {
            error = "unknown_capability";
            return {};
        }

        const std::string command = pai::plugin::Str(params, "command");
        if (command.empty())
        {
            error = "missing_required_param: command";
            return {};
        }

        // `timeout_sec` is the shared shell.exec contract name (1.0.4, PAI-ORCH-034 4.7); `timeoutSec` (the 1.0.3
        // manifest name) stays accepted for one version. An unusable value falls back to the default.
        int64_t timeout_sec = pai::plugin::Int(params, "timeout_sec", pai::plugin::Int(params, "timeoutSec", 30));
        if (timeout_sec <= 0)
            timeout_sec = 30;
        if (timeout_sec > 300)
            timeout_sec = 300;

        if (Characters(command) > kMaxCommandChars)
        {
            error = "command_too_long";
            return Json{
                {"message", "The command is longer than an approval can show, so it was not run"},
                {"hint", "Write the steps to a script file, then run that file."},
            };
        }
        if (HasHiddenCharacters(command))
        {
            error = "command_has_hidden_characters";
            return Json{{"message", "The command holds characters that do not show in the approval, so it was not run"}};
        }

        // --- optional limit set by the owner of this device ---
        // Set but empty (or only separators) means "nothing is allowed", never "no limit".
        if (std::getenv("PAI_SHELL_WHITELIST") != nullptr &&
            !pai::sys::CommandAllowed(command, pai::sys::EnvList("PAI_SHELL_WHITELIST", {})))
        {
            error = "command_not_whitelisted";
            return Json{
                {"command", command},
                {"hint",
                 "PAI_SHELL_WHITELIST on this device limits which commands run, without ; & | > < $ or `. "
                 "Add the command there, or unset it to be asked for any command."},
            };
        }

        // --- cwd resolution (new default + validation) ---
        // When caller omits cwd, default to the user's home directory
        // rather than inheriting the agent process's cwd (which may be
        // / when the agent runs as a service).
        std::string resolved_cwd = pai::sys::EnvString(
            "PAI_SHELL_DEFAULT_CWD", pai::sys::HomeDir());

        const std::string cwd = pai::plugin::Str(params, "cwd");
        if (!cwd.empty())
        {
            auto roots = pai::sys::EnvList(
                "PAI_SHELL_CWD_ROOTS", {pai::sys::HomeDir()});
            if (!pai::sys::PathInRoots(cwd, roots, resolved_cwd))
            {
                error = "cwd_outside_allowed_roots";
                return Json{{"cwd", cwd}};
            }
        }

        // --- execute ---
        auto result = pai::sys::RunShell(command, resolved_cwd, static_cast<int>(timeout_sec));

        Json out = {
            {"ok", result.exit_code == 0},
            {"exit_code", result.exit_code},
            {"stdout", result.stdout_data},
            {"stderr", result.stderr_data},
        };
        if (result.timed_out)
        {
            out["timed_out"] = true;
            out["ok"] = false;
            out["error"] = "timeout";
            out["message"] = "The command took too long and was stopped";
        }
        else if (result.exit_code != 0)
        {
            out["error"] = "command_failed";
            out["message"] = "The command exited with code " + std::to_string(result.exit_code);
        }
        return out;
    }

} // namespace

PAI_PLUGIN_REGISTER(
    "pai.shell",
    ({"shell.exec"}),
    // The name the manifest declares: the desktop app checks THIS list before every call, against what the user allowed.
    ({"shell"}),
    &DispatchShell)