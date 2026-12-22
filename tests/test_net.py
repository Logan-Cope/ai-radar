import email.message
import http.server
import io
import os
import pathlib
import socket
import ssl
import threading
import unittest
import urllib.error
import urllib.response
from unittest import mock

from app import feeds, net

PUBLIC = "93.184.216.34"
INSIDE = (
    "127.0.0.1",
    "10.0.0.8",
    "192.168.1.1",
    "172.16.0.1",
    "169.254.169.254",
    "100.64.0.1",
    "0.0.0.0",
    "::1",
    "fe80::1",
    "fd00::1",
    "::ffff:127.0.0.1",
)
NAMES = {"acme.test": [PUBLIC], "inside.test": ["10.0.0.8"], "both.test": [PUBLIC, "127.0.0.1"]}


class Net(unittest.TestCase):
    """A pretend web on this computer: names are looked up in NAMES, and the public address is a small real server."""

    def setUp(self):
        test = self

        class Server(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                test.asked.append(f"{self.command} {self.path}")
                self.send_response(302 if "to=" in self.path else 200)
                if "to=" in self.path:
                    self.send_header("Location", self.path.split("to=")[1])
                self.end_headers()
                self.wfile.write(b"hello")

            do_CONNECT = do_GET

            def log_message(self, *a):
                pass

        self.asked, self.dialed, self.names = [], [], dict(NAMES)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        real_look, real_dial = socket.getaddrinfo, socket.create_connection

        def look(host, port, *a, **k):
            if host == "127.0.0.1":
                return real_look(host, port, *a, **k)
            if host not in self.names:
                raise socket.gaierror("no such name")
            return [(0, 0, 0, "", (ip, port)) for ip in self.names[host]]

        def dial(address, timeout=None, *a, **k):
            self.dialed.append(address)
            return real_dial(address if address[1] == self.port else ("127.0.0.1", self.port), timeout)

        for what, pretend in (("getaddrinfo", look), ("create_connection", dial)):
            patch = mock.patch.object(socket, what, pretend)
            patch.start()
            self.addCleanup(patch.stop)

    def refused(self, url, **k):
        with self.assertRaises(OSError) as e:
            net.ask(url, 3, **k)
        return getattr(e.exception, "reason", None) or e.exception

    def test_a_public_address_is_read_by_the_address_that_was_checked(self):
        with net.ask("http://acme.test/feed", 3) as r:
            self.assertEqual((r.read(), r.geturl()), (b"hello", "http://acme.test/feed"))
        self.assertEqual((self.asked, self.dialed), (["GET /feed"], [(PUBLIC, 80)]))

    def test_nothing_on_this_computer_or_its_network_is_asked(self):
        for ip in INSIDE:
            self.names["acme.test"] = [PUBLIC, ip]
            for url in ("http://acme.test/", "https://acme.test/"):
                self.assertIsInstance(self.refused(url), net.Private, ip)
        self.assertIsInstance(self.refused(f"http://127.0.0.1:{self.port}/"), net.Private)
        self.assertEqual((self.asked, self.dialed), ([], []))

    def test_a_vpns_stand_in_address_still_works(self):
        """Some VPN apps answer every name with an address from a range nobody uses, and go to the real one themselves."""
        for ip, fine in (("198.18.0.7", True), ("198.19.255.1", True), ("198.20.0.1", True), ("10.0.0.8", False)):
            with mock.patch.object(socket, "getaddrinfo", lambda *a, ip=ip, **k: [(0, 0, 0, "", (ip, 443))]):
                if fine:
                    self.assertEqual(net.look_up("openai.com", 443), [(ip, 443)])
                else:
                    self.assertRaises(net.Private, net.look_up, "openai.com", 443)
        with mock.patch.object(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("198.18.0.7", 443))]):
            # the app would lead these to your own network
            for name in (
                "localhost",
                "nas",
                "nas.local",
                "router.LAN",
                "wiki.corp",
                "db.internal",
                "pi.home.arpa",
                "198.18.0.7",
            ):
                self.assertRaises(net.Private, net.look_up, name, 443)

    def test_every_redirect_is_checked_again(self):
        for to in ("http://inside.test/secret", "https://both.test/", f"http://127.0.0.1:{self.port}/secret"):
            self.assertIsInstance(self.refused("http://acme.test/?to=" + to), net.Private, to)
        self.assertEqual(self.dialed, [(PUBLIC, 80)] * 3)
        with net.ask("http://acme.test/?to=/next", 3) as r:
            self.assertEqual(r.geturl(), "http://acme.test/next")

    def test_only_web_addresses(self):
        here = pathlib.Path(__file__).as_uri()  # a file that's really there
        for url in (here, "ftp://acme.test/a", "data:text/plain,x", "/feed", ""):
            for secure in (False, True):
                with self.assertRaises((ValueError, urllib.error.URLError)):
                    net.ask(url, 3, secure=secure)
        with self.assertRaises((ValueError, urllib.error.URLError)):
            net.ask("http://acme.test/?to=" + here, 3)
        self.assertEqual(len(self.asked), 1)

    def test_secure_means_https_all_the_way(self):
        def answer(handler, req):
            head = email.message.Message()
            head["Location"] = "http://acme.test/plain"
            r = urllib.response.addinfourl(io.BytesIO(b""), head, req.full_url, 302)
            r.msg = "Found"
            return r

        self.assertIn("unknown url type", str(self.refused("http://acme.test/", secure=True)))
        with mock.patch.object(net.Secure, "https_open", answer):
            self.assertIn("unknown url type", str(self.refused("https://acme.test/", secure=True)))
        self.assertEqual(self.dialed, [])

    def test_the_next_address_is_tried_and_the_certificate_is_for_the_name(self):
        self.names["acme.test"] = ["2606:2800:21f:cb07::1", PUBLIC]
        tls = mock.Mock()
        with (
            mock.patch.object(socket, "create_connection", side_effect=[OSError("no route"), "a socket"]) as dial,
            mock.patch.object(net, "TLS", tls),
        ):
            net.Https("acme.test", timeout=3).connect()
        self.assertEqual([c.args[0] for c in dial.call_args_list], [("2606:2800:21f:cb07::1", 443), (PUBLIC, 443)])
        tls.wrap_socket.assert_called_once_with("a socket", server_hostname="acme.test")

    def test_a_certificate_that_cannot_be_checked_is_still_told_apart(self):
        with (
            mock.patch.object(ssl.SSLContext, "wrap_socket", side_effect=ssl.SSLCertVerificationError(1, "x")),
            self.assertRaises(OSError) as e,
        ):
            net.ask("https://acme.test/", 3)
        self.assertEqual(feeds.trouble(e.exception), "Has a certificate Python can't check")

    def test_a_proxy_from_the_environment_is_used_and_is_no_way_around_the_rule(self):
        proxy = f"http://127.0.0.1:{self.port}"
        with mock.patch.dict(os.environ, {"http_proxy": proxy, "https_proxy": proxy, "no_proxy": "inside.test"}):
            through = net.opener(net.Plain, net.Secure)
        # only the proxy can look up the rest
        self.names = {"inside.test": ["10.0.0.8"], "router.test": ["192.168.1.1"]}
        with mock.patch.object(net, "_any", through):
            with net.ask("http://acme.test/feed", 3) as r:
                self.assertEqual(r.read(), b"hello")
            self.refused("https://acme.test/feed")  # this one can't speak TLS, but it was asked
            self.assertEqual(self.asked, ["GET http://acme.test/feed", "CONNECT acme.test:443"])
            for url in (
                "http://router.test/",
                "https://router.test/",
                "http://inside.test/",
                f"http://127.0.0.1:{self.port}/",
            ):
                self.assertIsInstance(self.refused(url), net.Private, url)
            self.assertEqual(len(self.asked), 2)


if __name__ == "__main__":
    unittest.main()
