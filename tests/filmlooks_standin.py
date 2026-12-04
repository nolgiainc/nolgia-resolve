# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 NOLGIA Inc
"""A local stand-in for NOLGIA's shared film looks, for the tests only.

Everything here is made up: NORTHPAW tables (an identity table and tinted ones), packed the way NOLGIA's API packs
them (nolgia-api internal/filmlooks/pack.go, written again here from that file, not from the plugin's reader), a list
shaped like GET /film-looks, the API's two routes on 127.0.0.1, and a storage host over HTTPS on 127.0.0.1 with a
certificate made for the test run. No real film look file is ever made, fetched or written, and production is never
called.
"""

import hashlib
import http.server
import json
import os
import shutil
import ssl
import struct
import subprocess
import tempfile
import threading
import urllib.parse
import zlib

# The two lists NOLGIA's API has given (NOL-2139): before 2026-12-04 only a grade took a strength; since then a film
# stock on Rec.709 takes one too. A stock from a camera's log takes none in either. The plugin reads which from each
# plan's has_strength, so the tests run both with no change to the plugin between them.
LIST_BEFORE = "the list before 2026-12-04"
LIST_NOW = "the list now"

TOKEN = "northpaw-token"
SECRET = "X-Northpaw-Signature=northpaw-secret-"  # the signed part of a link, which must never be logged or shown

# ------------------------------------------------------------------ tables and the packed format


def identity(points):
    n = points - 1
    out = []
    for b in range(points):
        for g in range(points):
            for r in range(points):
                out += [round(r / n * 65535), round(g / n * 65535), round(b / n * 65535)]
    return out


def tinted(points, gains=(0.9, 0.8, 0.7), lift=(0.05, 0.08, 0.12)):
    """A NORTHPAW table: out = lift + gain x in, per channel, inside 0 to 1."""
    n = points - 1
    out = []
    for b in range(points):
        for g in range(points):
            for r in range(points):
                for k, v in enumerate((r / n, g / n, b / n)):
                    out.append(round(min(1.0, max(0.0, lift[k] + gains[k] * v)) * 65535))
    return out


def cube_text(name, points, values):
    """The .cube text a packed file stands for, as pack.go's CubeText writes it."""
    lines = ['TITLE "%s"\n# NOLGIA.\nLUT_3D_SIZE %d\nDOMAIN_MIN 0.0 0.0 0.0\nDOMAIN_MAX 1.0 1.0 1.0\n' % (name, points)]
    for i in range(0, len(values), 3):
        cells = []
        for v in values[i:i + 3]:
            m = (v * 2000000 + 65535) // 131070
            cells.append("%d.%06d" % (m // 1000000, m % 1000000))
        lines.append(" ".join(cells) + "\n")
    return "".join(lines).encode("utf-8")


def pack(name, points, values, header_points=None, version=1):
    """A packed file, as pack.go's Pack writes it: header, then the differenced values, raw DEFLATE."""
    stored = []
    for i, v in enumerate(values):
        if (i // 3) % points != 0:
            v = (v - values[i - 3]) & 0xFFFF
        stored.append(v)
    raw = struct.pack("<%dH" % len(stored), *stored)
    comp = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = comp.compress(raw) + comp.flush()
    head = b"NLUT" + bytes([version, header_points or points, 0, 0]) + hashlib.sha256(
        cube_text(name, points, values)).digest()
    return head + body


# ------------------------------------------------------------------ the list

CAMERAS = [
    {"id": "rec709", "name": "Rec.709 (not log)", "input": "Rec.709"},
    {"id": "slog3", "name": "Sony S-Log3", "input": "Sony S-Log3"},
    {"id": "vlog", "name": "Panasonic V-Log", "input": "Panasonic V-Log"},
    {"id": "slog2", "name": "Sony S-Log2", "input": "Sony S-Log2"},  # a camera the plugin has no CST IN for
]
LOOKS = [
    {"id": "none", "name": "None", "kind": "none", "detail": "Conversion only"},
    {"id": "northpaw-dawn", "name": "NORTHPAW Dawn 200D", "kind": "stock", "detail": "Made-up daylight stock"},
    {"id": "northpaw-ember", "name": "NORTHPAW Ember", "kind": "grade", "detail": "Made-up warm grade"},
]
# A second made-up stock, for a set with two stocks. A look may carry "files_as": the NORTHPAW name its made-up files
# are named by when the test gives the look another name (it is not part of the list).
DUSK = {"id": "northpaw-dusk", "name": "NORTHPAW Dusk 500T", "kind": "stock", "detail": "Made-up tungsten stock"}


def _label(look):
    return look.get("files_as") or look["name"]


def file_names(looks=None):
    """{(kind, camera id, look id): file name}, by the rule the API's list carries."""
    looks = looks or LOOKS
    out = {}
    for cam in CAMERAS:
        if cam["id"] != "rec709":
            out[("conversion", cam["id"], None)] = "NOLGIA %s to Rec.709.cube" % cam["input"]
        for look in looks:
            if look["kind"] == "stock":
                out[("stock", cam["id"], look["id"])] = "NOLGIA %s %s.cube" % (_label(look), cam["input"])
    for look in looks:
        if look["kind"] == "grade":
            out[("grade", "rec709", look["id"])] = "NOLGIA Grade %s.cube" % _label(look)
    return out


def gains_for(index):
    """Each file its own tint, so a test can tell which file a picture went through."""
    return ((0.9 - 0.04 * index, 0.8 + 0.01 * index, 0.7 + 0.02 * index),
            (0.05 + 0.005 * index, 0.08, 0.12 - 0.004 * index))


class StandInSet(object):
    """The made-up set: the packed files (by nlut_sha256), their tables, and the list."""

    def __init__(self, points=5, version=7, looks=None, which=LIST_NOW, stock_points=None, list_points=True):
        """stock_points: another size for the stocks' tables (a set of two sizes); list_points False: the list has
        no list-wide "points", as from set 2 on."""
        assert which in (LIST_BEFORE, LIST_NOW)
        self.points, self.version, self.which = points, version, which
        self.list_points = list_points
        base_points = points
        self.looks = looks or LOOKS
        self.blobs, self.tables, self.entries = {}, {}, []
        names = file_names(self.looks)
        for index, ((kind, camera, look), name) in enumerate(sorted(names.items(), key=lambda kv: kv[1])):
            points = stock_points if (stock_points and kind == "stock") else base_points
            if kind == "conversion":
                values = identity(points) if camera == "vlog" else tinted(points, *gains_for(index))
            else:
                values = tinted(points, *gains_for(index))
            blob = pack(name[:-5], points, values)
            sha = hashlib.sha256(blob).hexdigest()
            entry = {"file": name, "kind": kind, "input": next(c["input"] for c in CAMERAS if c["id"] == camera),
                     "camera": camera, "points": points,
                     "cube_sha256": hashlib.sha256(cube_text(name[:-5], points, values)).hexdigest(),
                     "nlut_sha256": sha, "nlut_bytes": len(blob)}
            if look:
                entry["look"] = look
            self.entries.append(entry)
            self.blobs[sha] = blob
            self.tables[name] = values

    def entry(self, name):
        return next(e for e in self.entries if e["file"] == name)

    def takes_strength(self, camera, look):
        """The API's rule for has_strength (nolgia-api internal/filmlooks): a grade always; a stock on Rec.709 in the
        list now; a stock from a camera's log never."""
        if look["kind"] == "grade":
            return True
        return look["kind"] == "stock" and camera == "rec709" and self.which == LIST_NOW

    def plans(self):
        """The API's rule, as its list carries it: a stock is its one file for the camera; a grade is the camera's
        conversion (none for Rec.709), then the grade; no look is the conversion alone. A plan with a strength names
        the file the strength mixes (strength_file): the last one."""
        out = []
        names = file_names(self.looks)
        for cam in CAMERAS:
            for look in self.looks:
                if look["kind"] == "stock":
                    files = [names[("stock", cam["id"], look["id"])]]
                else:
                    files = [names[("conversion", cam["id"], None)]] if cam["id"] != "rec709" else []
                    if look["kind"] == "grade":
                        files.append(names[("grade", "rec709", look["id"])])
                plan = {"camera": cam["id"], "look": look["id"],
                        "files": [self.entry(f)["nlut_sha256"] for f in files],
                        "has_strength": self.takes_strength(cam["id"], look)}
                if plan["has_strength"] and plan["files"]:
                    plan["strength_file"] = plan["files"][-1]
                out.append(plan)
        return out

    def listing(self):
        out = {"set_version": self.version, "pack_format": 1, "points": self.points, "strength_min": 10,
               "strength_max": 100, "cameras": CAMERAS,
               "looks": [dict((k, v) for k, v in look.items() if k != "files_as") for look in self.looks],
               "files": self.entries, "plans": self.plans()}
        if not self.list_points:
            del out["points"]
        return out


# ------------------------------------------------------------------ a certificate for 127.0.0.1, made per run

def make_certificates(folder):
    """A test CA and a server certificate for 127.0.0.1 and localhost, with openssl. None when openssl is missing."""
    openssl = shutil.which("openssl")
    if not openssl:
        return None
    ext = os.path.join(folder, "leaf.ext")
    with open(ext, "w") as handle:
        handle.write("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
                     "extendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1,DNS:localhost\n"
                     "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n")
    run = lambda *args: subprocess.run([openssl] + list(args), cwd=folder, check=True, capture_output=True)
    run("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.pem", "-days", "30",
        "-subj", "/CN=NORTHPAW test CA", "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-addext", "subjectKeyIdentifier=hash")
    run("req", "-newkey", "rsa:2048", "-nodes", "-keyout", "leaf.key", "-out", "leaf.csr", "-subj", "/CN=127.0.0.1")
    run("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "leaf.pem",
        "-days", "30", "-extfile", "leaf.ext")
    return {"ca": os.path.join(folder, "ca.pem"), "cert": os.path.join(folder, "leaf.pem"),
            "key": os.path.join(folder, "leaf.key")}


# ------------------------------------------------------------------ the servers

class _Quiet(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # a client that gave up (a timeout test) closes its end; that is not the test's failure


class StandIn(object):
    """The API's two film look routes over HTTP, and a storage host over HTTPS, both on 127.0.0.1."""

    def __init__(self, film_set, certs):
        self.set = film_set
        self.certs = certs
        self.api_requests = []      # (path, Authorization header or None)
        self.storage_requests = []  # (path with query, headers dict)
        self.not_stored = set()     # nlut_sha256 answered 409 film_look_file_not_stored
        self.serve_instead = {}     # nlut_sha256 -> other bytes from storage
        self.redirect = {}          # nlut_sha256 -> a Location storage answers with (302)
        self.link_scheme = "https"
        self.list_status = 200
        self.link_status = None     # an error status for every link request
        self.list_delay = 0.0       # seconds the API waits before it answers the list (a slow or dead network)
        self.trickle = 0.0          # seconds storage waits between 64-byte pieces of a file
        self.calls = []             # in order: ("api", path), ("storage", path), and what a test adds ("say", line)
        self.gate = threading.Event()  # set when the stand-in stops, so no answer waits on after its test
        self._links = 0
        self.servers = []

    def start(self):
        stand = self

        class Api(_Quiet):
            def do_GET(self):
                auth = self.headers.get("Authorization")
                stand.api_requests.append((self.path, auth))
                stand.calls.append(("api", self.path))
                if auth != "Bearer " + TOKEN:
                    return self.problem(401, "unauthorized", "Sign in again.")
                if self.path == "/v1/film-looks":
                    if stand.list_delay:
                        stand.gate.wait(stand.list_delay)
                    if stand.list_status != 200:
                        return self.problem(stand.list_status, "unavailable", "The list is not available.")
                    return self.send(200, stand.set.listing())
                if self.path.startswith("/v1/film-looks/files/"):
                    sha = self.path.rsplit("/", 1)[1]
                    entry = next((e for e in stand.set.entries if e["nlut_sha256"] == sha), None)
                    if entry is None:
                        return self.problem(404, "not_found", "No such file in the set.")
                    if stand.link_status:
                        return self.problem(stand.link_status, "unavailable", "Storage is not answering.")
                    if sha in stand.not_stored:
                        return self.problem(409, "film_look_file_not_stored", "The file is not in storage yet.")
                    stand._links += 1
                    port = stand.storage_port if stand.link_scheme == "https" else stand.plain_port
                    host = "%s://127.0.0.1:%d" % (stand.link_scheme, port)
                    url = "%s/o/%s.nlut?%s%d" % (host, sha, SECRET, stand._links)
                    return self.send(200, dict(url=url, expires_at="2026-12-03T12:10:00Z", set_version=stand.set.version,
                                               **{k: entry[k] for k in ("file", "cube_sha256", "nlut_sha256",
                                                                        "nlut_bytes")}))
                return self.problem(404, "not_found", "No route.")

            def send(self, status, body):
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def problem(self, status, code, detail):
                return self.send(status, {"title": code, "code": code, "detail": detail, "status": status})

        class Storage(_Quiet):
            def do_GET(self):
                stand.storage_requests.append((self.path, dict(self.headers.items())))
                stand.calls.append(("storage", self.path.split("?")[0]))
                sha = urllib.parse.urlsplit(self.path).path.rsplit("/", 1)[1].split(".")[0]
                if sha in stand.redirect:
                    self.send_response(302)
                    self.send_header("Location", stand.redirect[sha])
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                blob = stand.serve_instead.get(sha, stand.set.blobs.get(sha))
                if blob is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(blob)))
                self.end_headers()
                if not stand.trickle:
                    self.wfile.write(blob)
                    return
                for start in range(0, len(blob), 64):  # a slow network: the bytes come, but slowly
                    if stand.gate.wait(stand.trickle):
                        return
                    self.wfile.write(blob[start:start + 64])
                    self.wfile.flush()

        api = _Server(("127.0.0.1", 0), Api)
        storage = _Server(("127.0.0.1", 0), Storage)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.certs["cert"], self.certs["key"])
        storage.socket = ctx.wrap_socket(storage.socket, server_side=True)
        plain = _Server(("127.0.0.1", 0), Storage)  # the same storage without TLS
        for server in (api, storage, plain):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.servers.append(server)
        self.api_url = "http://127.0.0.1:%d" % api.server_address[1]
        self.storage_port = storage.server_address[1]
        self.plain_port = plain.server_address[1]
        return self

    def stop(self):
        self.gate.set()
        for server in self.servers:
            server.shutdown()
            server.server_close()

    def client_context(self):
        return ssl.create_default_context(cafile=self.certs["ca"])


def temp_folder(prefix="northpaw-"):
    return tempfile.mkdtemp(prefix=prefix)
