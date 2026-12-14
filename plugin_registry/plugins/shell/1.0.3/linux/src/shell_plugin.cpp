#include "pai_plugin_common.h"
#include "pai_system_helpers.h"

#include <sstream>

namespace
{

    // DEFAULTS — always active. Override via PAI_SHELL_WHITELIST env
    // (semicolon-separated) if you need different commands. The override
    // REPLACES the defaults, it does not append.
    std::vector<std::string> DefaultWhitelist()
    {
        return {
            "ls",
            "pwd",
            "whoami",
            "date",
            "uptime",
            "hostname",
            "uname",
            "df",
            "du",
            "free",
            "ps",
            "top",
            "htop",
            "iostat",
            "vmstat",
            "cat",
            "head",
            "tail",
            "wc",
            "grep",
            "find",
            "stat",
            "file",
            "git status",
            "git log",
            "git diff",
            "git branch",
            "git show",
            "systemctl status",
            "systemctl list-units",
            "docker ps",
            "docker images",
            "docker logs",
            "echo",
        };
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

        // The manifest names the parameter `timeoutSec`; the 1.0.2 code read `timeout_sec`, so the manifest name was
        // silently ignored (ISS-0308). Both spellings are accepted; an unusable value falls back to the default.
        int64_t timeout_sec = pai::plugin::Int(params, "timeoutSec", pai::plugin::Int(params, "timeout_sec", 30));
        if (timeout_sec <= 0)
            timeout_sec = 30;
        if (timeout_sec > 300)
            timeout_sec = 300;

        // --- whitelist check on the raw command (unchanged) ---
        auto allowed = pai::sys::EnvList(
            "PAI_SHELL_WHITELIST", DefaultWhitelist());
        if (!pai::sys::CommandAllowed(command, allowed))
        {
            error = "command_not_whitelisted";
            return Json{
                {"command", command},
                {"hint",
                 "Set PAI_SHELL_WHITELIST env or add this command prefix to the "
                 "plugin manifest. Metacharacters (; & | > < $ `) are never allowed."},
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
    ({"process"}),
    &DispatchShell)