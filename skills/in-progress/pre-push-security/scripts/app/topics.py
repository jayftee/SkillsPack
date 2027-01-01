"""Rules of different tools that report the same problem, so that it is shown, and accepted, only once."""

from __future__ import annotations

TOPICS: dict[str, tuple[str, ...]] = {
    "weak-cryptography": (
        *("B303", "B304", "B305", "B324", "CA5350", "CA5351"),
        *("DS106863", "DS106864", "DS109501", "DS126858", "DS156431", "DS168931", "DS187371", "DS196098"),
        *("insecure-hash-algorithm-md2", "insecure-hash-algorithm-md4", "insecure-hash-algorithm-md5"),
        *("insecure-hash-algorithm-sha1", "md5-used-as-password", "insecure-cipher-algorithm-arc4"),
        *("insecure-cipher-algorithm-blowfish", "insecure-cipher-algorithm-des", "insecure-cipher-algorithm-idea"),
        *("insecure-cipher-algorithm-rc2", "insecure-cipher-algorithm-rc4", "insecure-cipher-mode-ecb"),
        *("use_deprecated_cipher_algorithm", "use_ecb_mode"),
    ),
    "certificate-not-checked": (
        *("B501", "CA5359", "LEAK112", "DS101155", "DS126186", "DS126187", "DS130822"),
        "disabled-cert-validation",
    ),
    "old-tls": (
        *("B502", "B503", "B504", "CA5364", "CA5386", "CA5397"),
        *("DS144436", "DS169125", "DS169126", "DS169128", "weak-ssl-version"),
    ),
    "deserialization": (
        *("B301", "B302", "B506", "B614", "CA2300", "CA2301", "CA2302", "CA2305", "CA2310", "CA2311", "CA2315"),
        *("CA2321", "CA2322", "CA2326", "CA2327", "CA2328", "CA2329", "CA2330"),
        *("DS425000", "DS425040", "DS425050", "DS425060", "DS425070", "DS425080"),
        *("avoid-pickle", "avoid-pyyaml-load", "avoid-shelve", "marshal-usage", "tainted-pickle-deserialization"),
        *("insecure-binaryformatter-deserialization", "insecure-javascriptserializer-deserialization"),
        *("insecure-losformatter-deserialization", "insecure-netdatacontract-deserialization"),
        *("insecure-newtonsoft-deserialization", "insecure-soapformatter-deserialization"),
    ),
    "eval": ("B307", "DS189424", "eval-detected", "eval-injection", "user-eval"),
    "shell": (
        *("B602", "B604", "B605", "subprocess-shell-true", "subprocess-injection", "dangerous-subprocess-use"),
        *("dangerous-subprocess-use-audit", "dangerous-subprocess-use-tainted-env-args", "dangerous-system-call"),
        *("dangerous-system-call-audit", "dangerous-system-call-tainted-env-args"),
    ),
    "sql": (
        *("B608", "CA2100", "csharp-sqli", "formatted-sql-query", "sqlalchemy-execute-raw-query", "tainted-sql-string"),
        *("aiopg-sqli", "asyncpg-sqli", "mysql-sqli", "pg8000-sqli", "psycopg-sqli", "pymssql-sqli", "pymysql-sqli"),
        *("sql-injection-db-cursor-execute", "sqlalchemy-sql-injection", "sqlalchemy-sqli"),
    ),
    "xml-entities": (
        *("B314", "CA3075", "CA3077", "DS132782", "DS132783", "DS132786", "use-defused-xml-parse"),
        *("xmldocument-unsafe-parser-override", "xmlreadersettings-unsafe-parser-override"),
        "xmltextreader-unsafe-defaults",
    ),
    "debug-mode": ("B201", "LEAK109", "debug-enabled"),
    "secret-in-log": ("LEAK101", "python-logger-credential-disclosure"),
}
"""Ruff's rules are left out: Finding.shared_rule gives them the names of Bandit's. Those of Semgrep are without their folder."""

TOPIC_OF = {rule: topic for topic, rules in TOPICS.items() for rule in rules}
