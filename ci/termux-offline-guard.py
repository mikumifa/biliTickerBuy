"""Runtime boundary for the downloadable Termux UI test package."""

import ipaddress
import socket
import sys


class RiskStop(SystemExit):
    pass


def disabled(*args, **kwargs):
    raise RiskStop("已停止：离线界面测试包不执行在线操作。")


def _local(host):
    if isinstance(host, bytes):
        host = host.decode("ascii")
    if host is None or host == "" or str(host).lower().rstrip(".") == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise PermissionError("离线测试包仅允许访问回环地址。")


def _audit(event, args):
    if event in ("socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"):
        _local(args[0])
    elif event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"):
        sock, address = args
        if sock.family in (socket.AF_INET, socket.AF_INET6) and address:
            _local(address[0])


sys.addaudithook(_audit)
