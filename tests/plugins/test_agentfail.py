"""Which check output says the agent did not answer (#957). Synthetic addresses and names only."""
import pytest

from ttywall.plugins._agentfail import agent_failure


@pytest.mark.parametrize("output,kind", [
    ("CHECK_NRPE STATE CRITICAL: Socket timeout after 10 seconds.", "nrpe timeout"),
    ("CHECK_NRPE: Socket timeout after 60 seconds.", "nrpe timeout"),
    ("CHECK_NRPE: (ssl) Error - Could not complete SSL handshake.", "nrpe handshake"),
    ("CHECK_NRPE: Error - Could not complete SSL handshake with 192.0.2.10", "nrpe handshake"),
    ("CHECK_NRPE: (ssl_err != 5) Error - Could not complete SSL handshake with 192.0.2.10: 1", "nrpe handshake"),
    ("CHECK_NRPE: Error - Could not connect to 192.0.2.10: Connection reset by peer", "nrpe connection reset by peer"),
    ("connect to address 192.0.2.10 port 5666: Connection refused\nconnect to host node1 port 5666",
     "nrpe connection refused"),
    ("Remote command execution failed: ssh: connect to host node1.example.com port 22: Connection timed out",
     "ssh connection timed out"),
    ("UNKNOWN - ssh: connect to host 192.0.2.10 port 22: No route to host", "ssh no route to host"),
    ("Remote command execution failed: monitor@node1: Permission denied (publickey,password).", "ssh login"),
    ("Remote command execution failed: Host key verification failed.", "ssh host key"),
    ("SNMP CRITICAL - External command error: Timeout: No Response from 192.0.2.10:161.", "snmp timeout"),
    ("ERROR: Description table : No response from remote host '192.0.2.10'.", "snmp timeout"),
    ("could not fetch information from server", "nsclient"),
    ("connect to address 192.0.2.10 and port 12489: Connection refused", "nsclient connection refused"),
    ("Remote Icinga instance 'node1' is not connected to 'icinga.example.com'", "icinga agent"),
])
def test_agent_and_connection_failures(output, kind):
    assert agent_failure(output) == kind


@pytest.mark.parametrize("output", [
    "", None, "CRITICAL - Socket timeout after 10 seconds", "Connection refused",
    "connect to address 192.0.2.10 and port 80: Connection refused",
    "HTTP CRITICAL - Socket timeout", "NRPE: Unable to read output", "NRPE: Command 'check_x' not defined",
    "CHECK_NRPE: Received 0 bytes from daemon.  Check the remote server logs for error messages.",
    "DISK CRITICAL - free space: / 1% inode=2%",
    "CRITICAL: 3 log lines: ssh: connect to host node2 port 22: Connection refused",
    "Remote command execution failed: /usr/lib/nagios/plugins/check_x: not found",
    "<Timeout exceeded.>", "(Service check timed out)",
])
def test_anything_else_is_a_finding_of_its_own(output):
    assert agent_failure(output) == ""
