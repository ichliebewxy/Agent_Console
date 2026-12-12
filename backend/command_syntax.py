"""Recognize OpenCLI operations and shell control characters without executing a command."""

import re

_OPENCLI_SAFE_COMMANDS = {
    "version",
    "help",
    "list",
    "validate",
    "verify",
    "skills",
    "doctor",
    "state",
    "find",
    "get",
    "extract",
    "search",
    "query",
    "top",
    "hot",
    "trending",
    "current",
    "weather",
    "geo",
    "info",
    "detail",
    "read",
    "history",
    "projects",
    "status",
    "title",
    "url",
    "text",
    "value",
    "html",
    "attributes",
    "network",
    "download",
    "export",
    "screenshot",
    "open",
    "bind",
    "unbind",
    "close",
    "back",
    "scroll",
    "tab",
    "wait",
}


def _command_words(command: str) -> list[str]:
    return re.findall(r"[^\s\"']+", command)


def opencli_needs_authorization(command: str) -> bool:
    words = [word.lower() for word in _command_words(command)]
    if not words or words[0] != "opencli":
        return False
    words = words[1:]
    if not words:
        return False
    if words[0].startswith("-"):
        return words[0] not in {"--version", "--help", "-h"}
    top_level_read = {"list", "validate", "verify", "skills", "doctor", "completion"}
    if words[0] in top_level_read:
        return False
    if words[0] == "browser":
        # browser <session> <command>; a missing command is help/discovery.
        operation = words[2] if len(words) > 2 else "help"
        return operation not in _OPENCLI_SAFE_COMMANDS
    if words[0] in {"plugin", "adapter", "profile", "daemon", "external", "auth"}:
        operation = words[1] if len(words) > 1 else "help"
        return operation not in {"help", "list", "status", "read"}
    operation = words[1] if len(words) > 1 else words[0]
    return operation not in _OPENCLI_SAFE_COMMANDS


def unquoted_shell_control(command: str) -> str | None:
    """Return shell syntax that could introduce a second command."""
    single = False
    double = False
    escaped = False
    for index, character in enumerate(command):
        if character in "\r\n":
            return "newline"
        if escaped:
            escaped = False
            continue
        if character == "\\" and (single or double):
            escaped = True
            continue
        if character == "'" and not double:
            single = not single
            continue
        if character == '"' and not single:
            double = not double
            continue
        if single:
            continue
        if character == "`":
            return "backtick"
        if character == "^":
            return "cmd-caret"
        if character == "$" and index + 1 < len(command) and command[index + 1] == "(":
            return "command-substitution"
        if not double and character in ";&|":
            return character
    return None
