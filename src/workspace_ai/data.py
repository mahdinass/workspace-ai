"""Operator-pinned, public JSON sources. No agent-selected URLs or client credentials."""
import http.client
import ipaddress
import json
import socket
import ssl
from urllib.parse import urlsplit


def validate(url,origins):
    u=urlsplit(url)
    if (u.scheme!="https" or u.netloc not in origins or u.netloc!=u.hostname
            or u.query or u.fragment or not u.path.startswith("/") or not url.isascii()):
        raise PermissionError
    return u


def fetch(url,origins):
    u=validate(url,origins)
    address=socket.getaddrinfo(u.hostname,443,type=socket.SOCK_STREAM)[0][4][0]
    ip=ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast:
        raise PermissionError
    conn=http.client.HTTPSConnection(u.hostname,timeout=8)
    with socket.create_connection((address,443),timeout=8) as sock:
        conn.sock=ssl.create_default_context().wrap_socket(sock,server_hostname=u.hostname)
        try:
            conn.request("GET",u.path,headers={"Accept":"application/json"})
            response=conn.getresponse()
            if response.status!=200 or response.headers.get_content_type()!="application/json":
                raise PermissionError
            body=response.read(8193)
            if len(body)>8192:
                raise ValueError("Response too large")
            return json.loads(body)
        finally:
            conn.close()
