"""Opens web addresses, for feeds, pages and pictures alike.

Strangers choose many of them: a page names its feed, a feed links to an article, a site redirects. So one rule holds for every
request and every redirect: look the name up, go on only if all it leads to is public, and connect to exactly that.
"""

import contextlib
import http.client
import ipaddress
import re
import socket
import ssl
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (compatible; FeedReader/1.0)"}
TLS = ssl.create_default_context()
TLS.set_alpn_protocols(["http/1.1"])


# Some VPN apps answer every name with a stand-in from this range and go to the real address themselves. Fine for a public name, not for one that's inside
STAND_IN = ipaddress.ip_network("198.18.0.0/15")
INSIDE = re.compile(
    r"^[^.]*$|^[\d.]+$|:|\.(local|localhost|localdomain|lan|home|internal|intranet|corp|private|test|arpa)\.?$", re.I
)


class Private(OSError):
    """The address is this computer or something on its own network."""


def look_up(host, port):
    found = [a[4][:2] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
    if not all(
        a.is_global or a in STAND_IN and not INSIDE.search(host) for a in (ipaddress.ip_address(ip) for ip, _ in found)
    ):
        raise Private(host)
    return found


def dial(host, port, timeout):
    """Connects to what was just looked up, so a name can't lead somewhere else a moment later."""
    found = look_up(host, port)
    for address in found:
        try:
            return socket.create_connection(address, timeout)
        except OSError:
            if address == found[-1]:
                raise


class Http(http.client.HTTPConnection):
    def connect(self):
        self.sock = dial(self.host, self.port, self.timeout)


class Https(http.client.HTTPSConnection):
    def connect(self):
        self.sock = dial(self.host, self.port, self.timeout)
        self.sock = TLS.wrap_socket(self.sock, server_hostname=self.host)


class Handler(urllib.request.AbstractHTTPHandler):
    def send(self, req, ours, through_proxy, **k):
        if not (req.has_proxy() or req._tunnel_host):
            return self.do_open(ours, req, **k)
        # the proxy connects, so all there is to do here is look first. On some networks only the proxy can
        with contextlib.suppress(socket.gaierror):
            look_up(urllib.parse.urlsplit(req.full_url).hostname, 443)
        return self.do_open(through_proxy, req, **k)


class Plain(Handler):
    http_request = urllib.request.AbstractHTTPHandler.do_request_

    def http_open(self, req):
        return self.send(req, Http, http.client.HTTPConnection)


class Secure(Handler):
    https_request = urllib.request.AbstractHTTPHandler.do_request_

    def https_open(self, req):
        return self.send(req, Https, http.client.HTTPSConnection, context=TLS)


def opener(*kinds):
    """Knows only the kinds of address it's given. urllib's own also opens files and ftp."""
    o = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler,
        *kinds,
        urllib.request.HTTPRedirectHandler,
        urllib.request.HTTPErrorProcessor,
        urllib.request.HTTPDefaultErrorHandler,
        urllib.request.UnknownHandler,
    ):
        o.add_handler(handler())
    return o


_any, _secure = opener(Plain, Secure), opener(Secure)


def ask(url, timeout, secure=False):
    """The answer from an address. `secure` is https only, redirects included."""
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")
    return (_secure if secure else _any).open(urllib.request.Request(url, headers=UA), timeout=timeout)
