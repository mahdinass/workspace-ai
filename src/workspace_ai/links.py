"""Does a source that a model named really open? Only public web addresses are asked, and nothing of the page is kept."""
import http.client
import ipaddress
import re
import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

MOST=12
SECONDS=6
WRAPPED="vertexaisearch.cloud.google.com"       # Gemini names its sources through this address.
ADDRESS=re.compile(r"https?://[^\s<>\"'`\]\[|]+")


def named(text):
    found=[]
    for url in ADDRESS.findall(text):
        url=url.rstrip(".,;:!?*_")
        while url.endswith(")") and url.count("(")<url.count(")"):
            url=url[:-1].rstrip(".,;:")
        if url not in found:
            found.append(url)
    return found[:MOST]


def ask(url):
    parts=urlsplit(url)
    secure=parts.scheme=="https"
    if parts.scheme not in ("http","https") or not parts.hostname or parts.username or parts.port not in (None,80,443):
        raise ValueError
    port=parts.port or (443 if secure else 80)
    address=socket.getaddrinfo(parts.hostname,port,socket.AF_INET,socket.SOCK_STREAM)[0][4][0]
    ip=ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast:
        raise ValueError
    link=http.client.HTTPConnection(parts.hostname,port,timeout=SECONDS)
    try:
        link.sock=socket.create_connection((address,port),timeout=SECONDS)
        if secure:
            link.sock=ssl.create_default_context().wrap_socket(link.sock,server_hostname=parts.hostname)
        link.request("GET",(parts.path or "/")+("?"+parts.query if parts.query else ""),headers={"Accept":"*/*","User-Agent":"Mozilla/5.0 (compatible; link check)"})
        answer=link.getresponse()
        return answer.status,answer.headers.get("Location")
    finally:
        link.close()


def look(url):
    """Returns gone, opens, unknown or nowhere, and the address it leads to."""
    at=url
    try:
        for _ in range(5):
            status,to=ask(at)
            if status not in (301,302,303,307,308) or not to:
                return ("gone" if status in (404,410) else "opens" if status<300 else "unknown"),at
            at=urljoin(at,to)
    except socket.gaierror:
        return "nowhere",at
    except (OSError,ValueError,http.client.HTTPException):
        pass
    return "unknown",at


def check(text):
    """The text with readable addresses, and those that do not open. A site that refuses to answer is not called broken."""
    urls=named(text)
    if not urls:
        return text,[]
    with ThreadPoolExecutor(6) as pool:
        found=dict(zip(urls,pool.map(look,urls)))
    offline=all(state in ("nowhere","unknown") for state,_ in found.values())
    broken=[]
    for url,(state,at) in found.items():
        if urlsplit(url).hostname==WRAPPED and urlsplit(at).hostname!=WRAPPED:
            text=text.replace(url,at)
            url=at
        if state=="gone" or state=="nowhere" and not offline:
            broken.append(url)
    return text,broken
