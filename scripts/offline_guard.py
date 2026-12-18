"""Installed as sitecustomize only in ephemeral Python development/test copies."""
import sys


def deny_network(event, args):
    if event in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        if isinstance(args[1], tuple):
            raise PermissionError("Offline gate: outbound IP connection denied")
    if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        if args[0] not in (None, "localhost", "127.0.0.1", "::1"):
            raise PermissionError("Offline gate: name resolution denied")


sys.addaudithook(deny_network)
