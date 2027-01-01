"""Explain the most common findings in plain words, for the report that people read.

The texts of the scanners are written for specialists. A rule that is not here keeps its own text, and the AI explains it.
"""

from __future__ import annotations

from typing import Any, NamedTuple

PACKAGE_TOOLS = {"pip-audit", "nuget", "dep-scan"}


class Plain(NamedTuple):
    """A title, and what the problem is."""

    title: str
    text: str


SECRET = Plain(
    "Possible secret",
    "This looks like a password, a key or a token. If it is real, everyone who can read the code can use it, now or later: "
    "Git keeps it in the history, even after it is deleted.",
)
XML = Plain(
    "XML read without protection",
    "An XML file made to do harm can read files of this computer, or use up its memory. This matters if the XML can come "
    "from someone else.",
)
SUBPROCESS = Plain(
    "Another program is started",
    "This is normal in many tools. It is a problem only if someone else can choose the program or its arguments.",
)
PASSWORD_IN_CODE = Plain(
    "Possible password in the code", "A password in the code is known to everyone who can read the code, now or later."
)
TEMPLATE = Plain(
    "Web page built without protection",
    "Text from a user can become part of the page, with a script that then runs in the browser of other users.",
)
RAW_SQL = Plain(
    "SQL built by hand", "If a value from a user is part of this text, that user can change what the query does."
)
IGNORED_ERROR = Plain("Error ignored", "An error here leaves no trace, so a failure or an attack can go unseen.")
SECRET_IN_LOG = Plain(
    "A secret is written to a log",
    "Logs are copied, kept and read by many people, so the password or key is no longer secret.",
)
PERSONAL_DATA = Plain(
    "Personal data is written to a log", "Logs are copied, kept and read by many people who should not see this data."
)
ERROR_DETAILS = Plain(
    "Details of an error are shown to the user",
    "They can reveal paths, queries and names of servers, which help an attacker. They belong in the log, and the user gets "
    "a general message.",
)
DEBUG_MODE = Plain(
    "Debug mode is on",
    "Error pages then show code and settings to any visitor, and some let a visitor run code on the server.",
)
PLAIN_WORDS: dict[str, Plain] = {
    "weak-cryptography": Plain(
        "Weak cryptography",
        "This method is old and can be broken. It does not protect a password, a signature or private data. It is fine for "
        "something harmless, such as the name of a cache file.",
    ),
    "certificate-not-checked": Plain(
        "The server's certificate is not checked",
        "The program cannot tell whether it talks to the right server. Someone on the network can pretend to be that server, "
        "and read or change everything.",
    ),
    "old-tls": Plain(
        "Old encryption for the network",
        "This version of SSL or TLS has known weaknesses, so others may read the traffic.",
    ),
    "deserialization": Plain(
        "Objects are loaded from data in an unsafe way",
        "Loading this format can run code that is hidden in the data. Whoever can change the data can then control the program.",
    ),
    "eval": Plain(
        "Text is run as code", "If someone else can change this text, they can make the program do anything."
    ),
    "shell": Plain(
        "A command that others may be able to change",
        "If a part of this command comes from outside, someone can add a command of their own to it.",
    ),
    "sql": Plain(
        "SQL built from strings",
        "If one of the values comes from a user, that user can change the query, to read or delete other data. A query with "
        "parameters prevents this.",
    ),
    "xml-entities": XML,
    "debug-mode": DEBUG_MODE,
    "LEAK110": DEBUG_MODE,
    "LEAK111": DEBUG_MODE,
    "secret-in-log": SECRET_IN_LOG,
    "LEAK102": SECRET_IN_LOG,
    "LEAK103": PERSONAL_DATA,
    "LEAK104": PERSONAL_DATA,
    "LEAK105": ERROR_DETAILS,
    "LEAK106": ERROR_DETAILS,
    "LEAK107": ERROR_DETAILS,
    "LEAK108": ERROR_DETAILS,
    "use-defused-xml": XML,
    "use-defusedcsv": Plain(
        "A CSV file that may hold formulas",
        "A value that starts with a sign such as = becomes a formula when the file is opened in Excel. This matters if the "
        "values come from someone else.",
    ),
    "unsafe-path-combine": Plain(
        "A path built from a value",
        "If the value comes from outside, it can lead to a file in another folder: a full path replaces the folder before it.",
    ),
    "B102": Plain(
        "Text is run as code", "If someone else can change this text, they can make the program do anything."
    ),
    "B103": Plain("A file that everyone may change", "Other users of this computer can read or change this file."),
    "B104": Plain(
        "The server listens on every network",
        "Other computers can reach it, not only this one. Check that this is intended.",
    ),
    "B105": PASSWORD_IN_CODE,
    "B106": PASSWORD_IN_CODE,
    "B107": PASSWORD_IN_CODE,
    "B108": Plain(
        "A fixed name in a folder for temporary files",
        "Another user of the computer can create this file first, and so change what the program reads.",
    ),
    "B110": IGNORED_ERROR,
    "B112": IGNORED_ERROR,
    "B113": Plain("No time limit", "If the server does not answer, the program waits forever."),
    "B202": Plain(
        "An archive is unpacked without a check",
        "An archive made to do harm can write files outside the chosen folder.",
    ),
    "B306": Plain(
        "Unsafe temporary file", "Another user of the computer can create the file first, under the same name."
    ),
    "B308": TEMPLATE,
    "B310": Plain(
        "Any kind of address is opened",
        "If someone else can choose the address, they can use one that starts with file: to read a file of this computer.",
    ),
    "B311": Plain(
        "Random numbers that can be guessed",
        "They are fine for games and samples, but not for a password, a token or anything that must stay secret.",
    ),
    "B403": Plain(
        "A module that can load unsafe data",
        "Using pickle on data from someone else can run code that is hidden in it.",
    ),
    "B404": SUBPROCESS,
    "B405": XML,
    "B406": XML,
    "B407": XML,
    "B408": XML,
    "B409": XML,
    "B410": XML,
    "B411": XML,
    "B505": Plain("The key is too short", "A short key can be calculated by an attacker."),
    "B507": Plain(
        "The SSH server is not checked",
        "The program cannot tell whether it talks to the right server, or to an attacker.",
    ),
    "B603": SUBPROCESS,
    "B606": SUBPROCESS,
    "B607": Plain(
        "A program is started by its name only",
        "Windows or Linux looks for it in several folders. Someone who can write in one of them can put another program there.",
    ),
    "B610": RAW_SQL,
    "B611": RAW_SQL,
    "B701": TEMPLATE,
    "B702": TEMPLATE,
    "B703": TEMPLATE,
    "B704": TEMPLATE,
    "CA5392": Plain(
        "A Windows library is loaded by its name only",
        "Windows looks for it in several folders. Someone who can write in one of them can put another library there.",
    ),
    "CA5394": Plain(
        "Random numbers that can be guessed",
        "They are fine for games and samples, but not for a password, a token or anything that must stay secret.",
    ),
}
"""By the topic of a rule, as in Finding.shared_rule. Semgrep's rules are without their folder."""


def is_package(finding: dict[str, Any]) -> bool:
    """Whether the finding is about a vulnerable package."""
    return not PACKAGE_TOOLS.isdisjoint(finding["tools"])


def topic_of(finding: dict[str, Any]) -> str:
    """Return what the rule is about."""
    # A result from before this field was added has only the rule.
    return str(finding.get("topic", finding["rule"]))


def package_of(finding: dict[str, Any]) -> str:
    """Return the name and version of a vulnerable package. Its message starts with them."""
    return str(finding["message"]).partition(" has a known vulnerability")[0]


def explain(finding: dict[str, Any]) -> Plain | None:
    """Return the explanation of a finding in plain words, if there is one."""
    if finding["secret"]:
        return SECRET
    if is_package(finding):
        return Plain(
            f"Vulnerable package: {package_of(finding)}",
            "This version has a weakness that is public, so attackers know it too. A newer version usually corrects it.",
        )
    return PLAIN_WORDS.get(topic_of(finding).rpartition(".")[2])
