"""Opt-in local acceptance fence; never enabled by the installed executable itself."""
import ipaddress
import socket


def install():
    original = socket.socket.connect
    def local_connect(sock, address):
        host = address[0] if isinstance(address, tuple) else ''
        try:
            permitted = ipaddress.ip_address(host).is_loopback
        except ValueError:
            permitted = host == 'localhost'
        if not permitted:
            raise OSError('Isolated delivery check: external network disabled')
        return original(sock, address)
    socket.socket.connect = local_connect
