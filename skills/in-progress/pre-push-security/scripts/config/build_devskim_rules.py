"""Write devskim-rules/leaks.json: our own DevSkim rules about sensitive data in logs, error messages and connections.

DevSkim only reads regular expressions in JSON. Ours share many parts, so they are put together here. Run this again after
a change, from the repository root, then run the tests, which also start "devskim verify":

    .dev/venv/Scripts/python skills/in-progress/pre-push-security/scripts/config/build_devskim_rules.py

The examples of each rule become its "must-match" and "must-not-match" tests. Never put a real-looking value in them.
DevSkim finds them here too, so those that would block a push have a comment to ignore them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FILE = Path(__file__).with_name("devskim-rules") / "leaks.json"

# A string is taken whole, "(?>...)", so that the words in a message do not count as names of variables.
PYTHON_STRING = r"""(?>"{3}[\s\S]*?"{3}|'{3}[\s\S]*?'{3}|"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*')"""
CSHARP_STRING = (
    r"""(?>"{3}[\s\S]*?"{3}|(?:@\$?|\$@)"(?:""|[^"])*"|(?<!@|@\$)"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])+')"""
)


def inside(string: str) -> str:
    """Match anything between the opening parenthesis of a call and one of its arguments, also in nested calls."""
    group = rf"(?>\((?:{string}|[^\"'()]|\((?:{string}|[^\"'()])*\))*\))"
    return rf"(?:{string}|[^\"'()]|{group}|\(){{0,400}}?"


IN_PYTHON, IN_CSHARP = inside(PYTHON_STRING), inside(CSHARP_STRING)
# The start of a string, up to the "{" before a value. In C#, a log message without "$" has such values too.
PYTHON_VALUE = r"""\b[rR]?[fF][rR]?(?:"[^"\r\n]*?|'[^'\r\n]*?)(?<!\{)\{[^{}"'\r\n]*?"""
CSHARP_VALUE = r""""[^"\r\n]*?(?<!\{)\{[^{}"\r\n]*?"""
CSHARP_FORMATTED = rf"\$@?{CSHARP_VALUE}"

PYTHON_LOG = (
    r"(?:\b\w*log(?:ger|ging)?(?:\(\))?\.(?:debug|info|warn(?:ing)?|error|critical|exception|log)"
    r"|(?<![\w.])print|\bwarnings\.warn|\bsys\.std(?:out|err)\.write)\("
)
CSHARP_LOG = (
    r"(?:\b\w*log(?:ger)?[?!]?\.(?:Log(?:Trace|Debug|Information|Warning|Error|Critical)?|Trace|Debug|Verbose"
    r"|Info(?:rmation)?|Warn(?:ing)?|Error|Fatal|Critical)"
    r"|\bConsole\.(?:(?:Out|Error)\.)?Write(?:Line)?(?:Async)?"
    r"|\b(?:Debug|Trace)\.(?:Write(?:Line)?|Print|Trace(?:Information|Warning|Error)))\("
)
# These give something harmless, such as len(password).
HARMLESS_CALL = (
    r"(?<!\b(?:len|bool|type|typeof|nameof|IsNullOr\w+|\w*(?:mask|redact|sanitize|obfuscate|scrub|encrypt)\w*)\([^()]*)"
)
# As in password_length, token_type or "password is None".
HARMLESS_ENDING = (
    r"(?!\w*?(?:count|length|len\b|size|expir|valid|changed|reset|polic|type|name|service|provider|manager|handler"
    r"|factory|generator|options|settings|field|file|path|url|uri|endpoint|enabled|required|missing|exists|sent"
    r"|template|sender|client|subject|host|server|queue|source|location|index|position)"
    r"|\w*\s*(?:\bis\b|==|!=)|\w*\??\.(?:Length|Count|HasValue)\b)"
)
SECRET = (
    rf"{HARMLESS_CALL}(?<!(?:\b|_)(?:has|is|needs|no|invalid|missing|forgot|reset|change)_?)"
    r"(?:password|passwd|(?<![a-z])pwd|passphrase|secret(?!ar)|credential|connection_?string|(?:api|access|private)_?key"
    r"|(?<!(?:cancellation|next|page|continuation|start|end|last|current|stop)_?)token(?![a-z]))"
    rf"{HARMLESS_ENDING}"
)
PERSONAL = (
    rf"{HARMLESS_CALL}(?<!(?:\b|_)(?:has|is|needs|no|invalid|missing|send|sent)_?)"
    r"(?:(?<![a-z])ssn(?![a-z])|social_?(?:security|insurance)|credit_?card|card_?number|(?<![a-z])(?:cvv|iban)(?![a-z])"
    r"|date_?of_?birth|birth_?date|passport|(?<![a-z])e?_?mail_?address|(?<![a-z])email(?![a-z])|phone(?:_?number)?"
    r"|(?:home|street|postal)_?address|driver_?licen[cs]e)"
    rf"{HARMLESS_ENDING}"
)

PYTHON_ANSWER = (
    r"(?:\b(?:jsonify|make_response|abort|render|render_template(?:_string)?|HTTPException|HttpResponse\w*|\w*Response)"
    r"|\bself\.(?:write|finish|send_error|wfile\.write)|\b(?:response|resp)\.write)\("
)
CSHARP_ANSWER = (
    r"(?:\b(?:Ok|BadRequest|StatusCode|Problem|Content|Json|NotFound|Conflict|UnprocessableEntity|InternalServerError"
    r"|\w*(?:Object|Json|Content)Result)|\bResponse\.(?:Body\.)?Write(?:Async|AsJsonAsync)?)\("
)
PYTHON_ERROR = r"(?<![\w.])(?:e|ex|exc|err|error|exception)(?![\w(=]|\.(?!args|message))"
# A dictionary that is returned with an error code. The code is required: without one, it may not be an answer to a user.
IN_PYTHON_DICT = rf"(?:{PYTHON_STRING}|[^\"'{{}}]|\{{(?:{PYTHON_STRING}|[^\"'{{}}])*\}}){{0,400}}?"
PYTHON_DICT = rf"\breturn\s*\(?\s*(?:\{{{IN_PYTHON_DICT}){{1,3}}"
PYTHON_DICT_END = rf"(?:{IN_PYTHON_DICT}\}}){{1,3}}\s*,\s*[45]\d\d\b"
CSHARP_ERROR = r"(?<![\w.])(?:e|ex|exc|err|error|exception|\w+Exception)"
CSHARP_DETAILS = rf"{CSHARP_ERROR}\??\.(?:ToString\(\)|StackTrace\b|InnerException\b)"
# CA5359 knows only the callback of ServicePointManager, not the one of HttpClientHandler.
ACCEPT_ALL = (
    r"(?:delegate\s*(?:\([^()]*\)\s*)?\{\s*return\s+true\s*;"
    r"|(?:static\s+)?(?:\([^()]*\)|\w+)\s*=>\s*(?:true\s*[;,})]|\{\s*return\s+true\s*;))"
)
IN_DEVELOPMENT = [
    {
        "pattern": {
            "pattern": r"(?<!!\s*[\w.]{0,60})IsDevelopment\(\)",
            "type": "regex",
            "scopes": ["code"],
        },
        "negate_finding": True,
        "search_in": "finding-region(-5, 0)",
    }
]
DJANGO = [
    {
        "pattern": {"pattern": r"\b(?:INSTALLED_APPS|ALLOWED_HOSTS|MIDDLEWARE)\b", "type": "regex", "scopes": ["code"]},
        "negate_finding": False,
        "search_in": "same-file",
    }
]

LOG_ADVICE = "Leave the value out of the message, or hide it. Logs are copied, kept and read by many people."
ERROR_ADVICE = "Log the exception on the server, and return a general message with an identifier to find it again."
PAGE_ADVICE = "Turn this on only in development, for example from an environment variable that is off by default."


def rule(  # noqa: PLR0913, PLR0917
    number: int,
    language: str,
    name: str,
    severity: str,
    advice: str,
    patterns: list[str],
    *,
    matches: list[str],
    others: list[str],
    modifiers: str = "",
    conditions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a rule in DevSkim's format."""
    content: dict[str, Any] = {
        "name": name,
        "id": f"LEAK{number}",
        "description": name,
        "recommendation": advice,
        "applies_to": [language, "razor"] if language == "csharp" else [language],
        "tags": ["PrePushSecurity.Leak"],
        "severity": severity,
        "confidence": "high",
        "rule_info": "",
        "patterns": [
            {"pattern": pattern, "type": "regex", "scopes": ["code"], "modifiers": list(modifiers)}
            for pattern in patterns
        ],
        "must-match": matches,
        "must-not-match": others,
    }
    if conditions:
        content["conditions"] = conditions
    return content


RULES = [
    rule(
        101,
        "python",
        "A password, token or key is written to a log",
        "important",
        LOG_ADVICE,
        [rf"{PYTHON_LOG}{IN_PYTHON}{SECRET}", rf"{PYTHON_LOG}{IN_PYTHON}{PYTHON_VALUE}{SECRET}"],
        modifiers="i",
        matches=[
            'logger.info("Signed in with %s", password)',  # DevSkim: ignore LEAK101
            'logging.debug(f"token: {user.access_token}")',  # DevSkim: ignore LEAK101
            'self._log.error(\n    "Failed (%s): %s",\n    str(error),\n    settings["x"].api_key,\n)',  # DevSkim: ignore LEAK101
            "print(client_secret)",  # DevSkim: ignore LEAK101
        ],
        others=[
            'logger.info("The password was changed")',
            'logger.info("Password length: %d", len(password))',
            'logger.info(f"password: {mask(password)}")',
            'logger.info("Done"); save(password)',
            'logger.debug("Has one: %s", password is not None)',
            'logger.debug("Kind: %s", token_type)',
        ],
    ),
    rule(
        102,
        "csharp",
        "A password, token or key is written to a log",
        "important",
        LOG_ADVICE,
        [rf"{CSHARP_LOG}{IN_CSHARP}{SECRET}", rf"{CSHARP_LOG}{IN_CSHARP}[$@]{{0,2}}{CSHARP_VALUE}{SECRET}"],
        modifiers="i",
        matches=[
            '_logger.LogInformation("Signed in with {Value}", user.Password);',
            '_logger.LogDebug("Signed in with {Password}", value);',
            'Log.Error(ex, $"Failed for {name} with {accessToken}");',
            "Console.WriteLine(connectionString);",
        ],
        others=[
            '_logger.LogInformation("The password was changed");',
            '_logger.LogInformation("Length: {Length}", password.Length);',
            '_logger.LogInformation("Missing: {Missing}", string.IsNullOrEmpty(password));',
            '_logger.LogInformation("Stopped: {Value}", cancellationToken);',
            '_logger.LogInformation("Done"); Save(password);',
        ],
    ),
    rule(
        103,
        "python",
        "Personal data is written to a log",
        "moderate",
        LOG_ADVICE,
        [rf"{PYTHON_LOG}{IN_PYTHON}{PERSONAL}", rf"{PYTHON_LOG}{IN_PYTHON}{PYTHON_VALUE}{PERSONAL}"],
        modifiers="i",
        matches=[
            'logger.info("New user: %s", user.email)',
            'logger.info(f"Checked {credit_card}")',
            "print(person.date_of_birth)",
        ],
        others=[
            'logger.info("The email was sent")',
            'logger.info("Sent: %d", email_count)',
            'logger.info("Loaded %s", className)',
        ],
    ),
    rule(
        104,
        "csharp",
        "Personal data is written to a log",
        "moderate",
        LOG_ADVICE,
        [rf"{CSHARP_LOG}{IN_CSHARP}{PERSONAL}", rf"{CSHARP_LOG}{IN_CSHARP}[$@]{{0,2}}{CSHARP_VALUE}{PERSONAL}"],
        modifiers="i",
        matches=[
            '_logger.LogInformation("New user: {Value}", user.Email);',
            '_logger.LogInformation("New user: {EmailAddress}", value);',
            "Console.WriteLine(person.DateOfBirth);",
        ],
        others=[
            '_logger.LogInformation("The email was sent");',
            '_logger.LogInformation("Loaded {Name}", className);',
            '_logger.LogInformation("Sent by {Name}", nameof(Email));',
        ],
    ),
    rule(
        105,
        "python",
        "The details of an exception are returned to the user",
        "important",
        ERROR_ADVICE,
        [
            rf"{PYTHON_ANSWER}{IN_PYTHON}\b(?:traceback\.)?format_(?:exc|exception|tb|stack)\(",
            r"\breturn\s+(?:traceback\.)?format_(?:exc|exception)\([^()\r\n]*\)\s*,\s*[45]\d\d\b",
            rf"{PYTHON_DICT}\b(?:traceback\.)?format_(?:exc|exception|tb|stack)\({PYTHON_DICT_END}",
        ],
        matches=[
            'return jsonify({"error": traceback.format_exc()}), 500',  # DevSkim: ignore LEAK105
            "return traceback.format_exc(), 500",  # DevSkim: ignore LEAK105
            'return {"error": traceback.format_exc()}, 500',  # DevSkim: ignore LEAK105
            'return {\n    "error": {"kind": "x", "details": traceback.format_exc()},\n}, 500',  # DevSkim: ignore LEAK105
            "return HttpResponse(traceback.format_exc(), status=500)",  # DevSkim: ignore LEAK105
        ],
        others=[
            "logger.error(traceback.format_exc())",
            'logger.error(traceback.format_exc())\nreturn jsonify({"error": "Something failed"}), 500',
            'return {"error": "x"}, 500\nlogger.error(traceback.format_exc(), {"a": 1}, 500)',
            'results.append({"error": traceback.format_exc()})',
        ],
    ),
    rule(
        106,
        "csharp",
        "The details of an exception are returned to the user",
        "important",
        ERROR_ADVICE,
        [
            rf"{CSHARP_ANSWER}{IN_CSHARP}{CSHARP_DETAILS}",
            rf"{CSHARP_ANSWER}{IN_CSHARP}(?<![\w.])(?:ex|exception)\s*[,)]",
            rf"{CSHARP_ANSWER}{IN_CSHARP}{CSHARP_FORMATTED}(?:{CSHARP_DETAILS}|(?<![\w.])(?:ex|exception)\}})",
            rf"\bDetail\s*=\s*{CSHARP_DETAILS}",
        ],
        matches=[
            "return StatusCode(500, ex.ToString());",
            "return BadRequest(new { error = ex.StackTrace });",
            "return StatusCode(500, ex);",
            'return Problem($"Failed: {ex}");',
            "var problem = new ProblemDetails { Detail = exception.ToString() };",
        ],
        others=[
            '_logger.LogError(ex, "Failed");\nreturn StatusCode(500, "Something failed");',
            "return Ok(example.ToString());",
        ],
    ),
    rule(
        107,
        "python",
        "The message of an exception is returned to the user",
        "moderate",
        ERROR_ADVICE,
        [
            rf"{PYTHON_ANSWER}{IN_PYTHON}\b(?:str|repr)\(\s*{PYTHON_ERROR}",
            rf"{PYTHON_ANSWER}{IN_PYTHON}{PYTHON_VALUE}{PYTHON_ERROR}",
            rf"\breturn\s+(?:str|repr)\(\s*{PYTHON_ERROR}\s*\)\s*,\s*[45]\d\d\b",
            rf"{PYTHON_DICT}\b(?:str|repr)\(\s*{PYTHON_ERROR}{PYTHON_DICT_END}",
        ],
        matches=[
            "raise HTTPException(status_code=500, detail=str(e))",
            'return jsonify(error=f"Failed: {exc}"), 500',
            "return str(e), 500",
            'return {"error": str(e)}, 400',
        ],
        others=[
            'logger.error(str(e))\nraise HTTPException(status_code=500, detail="Something failed")',
            "return JSONResponse(content=str(entry))",
            'return PlainTextResponse(headers={"Range": f"*/{exc.max_size}"})',
        ],
    ),
    rule(
        108,
        "csharp",
        "The message of an exception is returned to the user",
        "moderate",
        ERROR_ADVICE,
        [
            rf"{CSHARP_ANSWER}{IN_CSHARP}{CSHARP_ERROR}\??\.Message\b",
            rf"{CSHARP_ANSWER}{IN_CSHARP}{CSHARP_FORMATTED}{CSHARP_ERROR}\??\.Message\b",
            rf"\bDetail\s*=\s*{CSHARP_ERROR}\??\.Message\b",
        ],
        matches=[
            "return BadRequest(ex.Message);",
            'return StatusCode(500, $"Failed: {ex.Message}");',
        ],
        others=[
            '_logger.LogError(ex.Message);\nreturn StatusCode(500, "Something failed");',
            "return Ok(chat.Message);",
        ],
    ),
    rule(
        109,
        "python",
        "Detailed error pages are turned on",
        "important",
        PAGE_ADVICE,
        [
            rf"\b(?:\w*app|application|server)\.run(?:_server)?\({IN_PYTHON}\bdebug\s*=\s*True\b",
            rf"\b(?:Flask|FastAPI|Starlette|Dash)\({IN_PYTHON}\bdebug\s*=\s*True\b",
            r"\b\w*app\.debug\s*=\s*True\b",
            r"""\bconfig\[\s*["']DEBUG["']\s*\]\s*=\s*True\b""",
        ],
        matches=[
            'app.run(host="0.0.0.0", debug=True)',  # DevSkim: ignore LEAK109
            "app = FastAPI(debug=True)",  # DevSkim: ignore LEAK109
            'app.config["DEBUG"] = True',  # DevSkim: ignore LEAK109
        ],
        others=["app.run(debug=False)", "app.run(debug=settings.debug)", "run_tests(debug=True)"],
    ),
    rule(
        110,
        "python",
        "Django shows detailed error pages",
        "important",
        PAGE_ADVICE,
        [r"^DEBUG\s*=\s*True\b"],
        modifiers="m",
        conditions=DJANGO,
        matches=["DEBUG = True\nALLOWED_HOSTS = []"],
        others=["DEBUG = False\nALLOWED_HOSTS = []", "DEBUG = True"],
    ),
    rule(
        111,
        "csharp",
        "Detailed error pages are turned on",
        "important",
        PAGE_ADVICE,
        [
            r"\.Use(?:DeveloperExceptionPage|DatabaseErrorPage)\(",
            r"\b(?:EnableDetailedErrors|DetailedErrors|IncludeExceptionDetailInFaults)\s*=\s*true\b",
            r"\.EnableDetailedErrors\(\s*(?:true\s*)?\)",
            r"\bIncludeErrorDetailPolicy\.Always\b",
        ],
        conditions=IN_DEVELOPMENT,
        matches=[
            "app.UseDeveloperExceptionPage();",
            "options.EnableDetailedErrors = true;",
            "if (!app.Environment.IsDevelopment())\n{\n    app.UseDeveloperExceptionPage();\n}",
        ],
        others=[
            "if (app.Environment.IsDevelopment())\n{\n    app.UseDeveloperExceptionPage();\n}",
            "options.EnableDetailedErrors = false;",
        ],
    ),
    rule(
        112,
        "csharp",
        "The certificate of the server is not checked",
        "important",
        "Remove this. To trust a certificate of your own, install it, or compare its fingerprint.",
        [
            rf"\bServerCertificate(?:Custom)?ValidationCallback\s*\+?=\s*{ACCEPT_ALL}",
            r"\bDangerousAcceptAnyServerCertificateValidator\b",
        ],
        conditions=IN_DEVELOPMENT,
        matches=[
            "handler.ServerCertificateCustomValidationCallback = (_, _, _, _) => true;",
            "ServerCertificateCustomValidationCallback = (message, cert, chain, errors) =>\n{\n    return true;\n},",
            "ServicePointManager.ServerCertificateValidationCallback += delegate { return true; };",
            "x.ServerCertificateCustomValidationCallback = HttpClientHandler.DangerousAcceptAnyServerCertificateValidator;",
        ],
        others=[
            "handler.ServerCertificateCustomValidationCallback = (_, _, _, errors) => errors == SslPolicyErrors.None;",
            "handler.ServerCertificateCustomValidationCallback = (_, cert, _, _) => trueNames.Contains(cert!.Subject);",
            "if (app.Environment.IsDevelopment())\n{\n    h.ServerCertificateCustomValidationCallback = (_, _, _, _) => true;\n}",
        ],
    ),
]


def render() -> str:
    """Return the content of the file."""
    return json.dumps(RULES, indent=2) + "\n"


if __name__ == "__main__":
    FILE.parent.mkdir(exist_ok=True)
    FILE.write_text(render(), encoding="utf-8", newline="\n")
