"""UPnP client tests against a simulated router (no real network needed)."""
import re
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from modifier_chess import upnp

DESC = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0"><device>
 <deviceType>urn:schemas-upnp-org:device:InternetGatewayDevice:1</deviceType>
 <deviceList><device><deviceList><device><serviceList><service>
  <serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>
  <controlURL>/ctl/IPConn</controlURL>
 </service></serviceList></device></deviceList></device></deviceList>
</device></root>"""


class FakeRouter(BaseHTTPRequestHandler):
    calls = []
    refuse_permanent = False
    external_ip = "203.0.113.7"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.end_headers()
        self.wfile.write(DESC.encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        action = self.headers["SOAPAction"].strip('"').split("#")[1]
        FakeRouter.calls.append((action, body))
        if action == "AddPortMapping" and self.refuse_permanent and \
                "<NewLeaseDuration>0<" in body:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"<s:Envelope><s:Body><s:Fault><detail><UPnPError>"
                             b"<errorCode>725</errorCode><errorDescription>OnlyPermanentLeasesSupported"
                             b"</errorDescription></UPnPError></detail></s:Fault></s:Body></s:Envelope>")
            return
        resp = ""
        if action == "GetExternalIPAddress":
            resp = f"<NewExternalIPAddress>{self.external_ip}</NewExternalIPAddress>"
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f'<s:Envelope xmlns:s="x"><s:Body><u:{action}Response xmlns:u="y">'
                         f"{resp}</u:{action}Response></s:Body></s:Envelope>".encode())


class UPnPTests(unittest.TestCase):
    def setUp(self):
        FakeRouter.calls = []
        FakeRouter.refuse_permanent = False
        self.httpd = HTTPServer(("127.0.0.1", 0), FakeRouter)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.loc = f"http://127.0.0.1:{self.httpd.server_port}/desc.xml"

    def tearDown(self):
        self.httpd.shutdown()

    def test_open_and_close(self):
        m = upnp.open_port(50777, locations=[self.loc])
        self.assertEqual(m.external_ip, "203.0.113.7")
        action, body = FakeRouter.calls[0]
        self.assertEqual(action, "AddPortMapping")
        self.assertIn("<NewExternalPort>50777</NewExternalPort>", body)
        self.assertIn("<NewInternalClient>127.0.0.1</NewInternalClient>", body)
        m.close()
        self.assertEqual(FakeRouter.calls[-1][0], "DeletePortMapping")

    def test_lease_fallback(self):
        FakeRouter.refuse_permanent = True
        upnp.open_port(50777, locations=[self.loc])
        adds = [b for a, b in FakeRouter.calls if a == "AddPortMapping"]
        self.assertEqual(len(adds), 2)
        self.assertIn("<NewLeaseDuration>7200<", adds[1])

    def test_no_router(self):
        with self.assertRaises(upnp.UPnPError):
            upnp.open_port(50777, locations=[])

    def test_private_detection(self):
        self.assertTrue(upnp.is_private_ip("100.72.1.2"))
        self.assertTrue(upnp.is_private_ip("192.168.0.5"))
        self.assertFalse(upnp.is_private_ip("203.0.113.7"))


if __name__ == "__main__":
    unittest.main()
