"""Check output that says the monitoring agent or its connection did not answer, as opposed to a finding about the
service the check is about (#957; the patterns are listed in docs/plugins/icinga.md).

Every pattern is tied to the transport's own wording and to the start of the output: a bare "Socket timeout" or
"Connection refused" comes from check_http or check_tcp too, where it is the fault of that one service. Pure."""
from __future__ import annotations

import re

# an optional "CRITICAL - ", "SNMP UNKNOWN: ", "ERROR: " in front of the message
_STATE = r"(?:(?:SNMP )?(?:CRITICAL|UNKNOWN|WARNING|ERROR) ?[-:] ?)?"
_NRPE = r"CHECK_NRPE(?: STATE (?:CRITICAL|UNKNOWN|WARNING))? ?: ?(?:\(ssl[^)]{0,20}\) ?)?(?:Error ?[-:] ?)?"
_NET = (r"(?P<why>Connection refused|Connection timed out|No route to host|Host is unreachable|"
        r"Network is unreachable)")
_SSH = r"(?:Remote command execution failed: ?)?ssh: connect to host \S+ port \d+: " + _NET

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple((kind, re.compile(_STATE + p, re.I)) for kind, p in (
    ("nrpe timeout", _NRPE + r"Socket timeout after \d+ seconds"),
    ("nrpe handshake", _NRPE + r"Could not complete SSL handshake"),
    ("nrpe", _NRPE + r"Could not connect to \S+: (?P<why>Connection reset by peer)"),
    # check_nrpe writes "address A port N", check_tcp and check_http write "address A and port N" (not matched)
    ("nrpe", r"(?:CHECK_NRPE: Error - )?connect to address \S+ port \d+: " + _NET),
    ("ssh", _SSH),
    ("ssh login", r"Remote command execution failed: ?(?:\S+: )?Permission denied \((?:publickey|password)"),
    ("ssh host key", r"Remote command execution failed: ?Host key verification failed"),
    ("snmp timeout", r"(?:External command error: )?Timeout: No Response from "),
    ("snmp timeout", r"(?:[A-Za-z /]{1,40}: ?)?No response from remote host\b"),
    ("nsclient", r"could not fetch information from server\b"),
    ("nsclient", r"connect to address \S+ and port 12489: " + _NET),       # check_nt's own port
    ("icinga agent", r"Remote Icinga instance '[^']*' is not connected"),
))


def agent_failure(output: object) -> str:
    """The kind of agent or connection failure ``output`` reports ("nrpe timeout", "ssh connection refused", ...);
    "" when it is anything else."""
    text = " ".join(str(output or "")[:600].split())
    for kind, pattern in _PATTERNS:
        m = pattern.match(text)
        if m:
            why = m.groupdict().get("why")
            return f"{kind} {why.lower()}" if why else kind
    return ""
