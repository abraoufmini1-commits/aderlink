"""Tests : client RouterOS contre un faux routeur, puis collecte et serveur web.

    python3 -m unittest discover -s tests -v
"""
import base64
import json
import socket
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from http.server import ThreadingHTTPServer

from app.collector import Collector, Store, parse_duration
from app.routeros import RouterOS, RouterOSError, _encode_length
from app.server import App, hash_password, make_handler, verify_password


# --- faux routeur MikroTik -------------------------------------------------------------
def _read_word(conn):
    c = conn.recv(1)[0]
    if c < 0x80:
        n = c
    elif c < 0xC0:
        n = ((c & 0x3F) << 8) | conn.recv(1)[0]
    else:
        raise NotImplementedError
    data = b""
    while len(data) < n:
        data += conn.recv(n - len(data))
    return data.decode()


def _sentence(conn):
    words = []
    while True:
        w = _read_word(conn)
        if w == "":
            return words
        words.append(w)


def _send(conn, *words):
    conn.sendall(b"".join(_encode_length(len(w.encode())) + w.encode() for w in words) + b"\x00")


class FakeRouter(threading.Thread):
    def __init__(self, password="secret", rx=1_000_000):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.password = password
        self.rx = rx
        self.users = {}
        self.added = []
        self.profiles = {"default": {".id": "*0", "name": "default"}, "1-heure": {".id": "*1", "name": "1-heure"}}
        self.active_users = ["482915", "771204"]
        self.tables = {"/system/script": {}, "/system/scheduler": {}}  # .id -> enregistrement
        self.logins = 0

    def run(self):
        while True:
            conn, _ = self.sock.accept()
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        try:
            while True:
                words = _sentence(conn)
                tag = next((w for w in words if w.startswith(".tag=")), None)
                words = [w for w in words if not w.startswith(".tag=")]
                # réponses étiquetées (.tag) quand l'application envoie plusieurs commandes d'un coup
                _send = (lambda c, *w, _t=tag: globals()["_send"](c, *w, _t)) if tag else globals()["_send"]
                cmd = words[0]
                attrs = dict(w[1:].split("=", 1) for w in words[1:] if w.startswith("="))
                if cmd == "/login":
                    self.logins += 1
                    if attrs.get("password") == self.password:
                        _send(conn, "!done")
                    else:
                        _send(conn, "!trap", "=message=invalid user name or password (6)")
                        _send(conn, "!done")
                elif cmd == "/system/resource/print":
                    _send(conn, "!re", "=uptime=1w2d03:04:05", "=cpu-load=12",
                          "=free-memory=50000000", "=total-memory=200000000",
                          "=board-name=hEX S", "=version=7.16.1 (stable)")
                    _send(conn, "!done")
                elif cmd == "/system/identity/print":
                    _send(conn, "!re", "=name=Zone Test")
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/active/print":
                    q = next((w[len("?user="):] for w in words if w.startswith("?user=")), None)
                    for i, user in enumerate(self.active_users):
                        if q is None or q == user:
                            _send(conn, "!re", f"=.id=*A{i}", f"=user={user}", f"=address=10.5.50.{12 + i}",
                                  f"=mac-address=AA:BB:CC:00:11:{22 + i}", "=uptime=1h2m3s",
                                  "=bytes-in=12345678", "=bytes-out=2345678")
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/active/remove":
                    idx = int(attrs[".id"][2:])
                    self.active_users = [u for i, u in enumerate(self.active_users) if i != idx]
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/print" and "=count-only=" in words:
                    _send(conn, "!done", "=ret=250")
                elif cmd == "/ip/hotspot/user/profile/print":
                    q = next((w[len("?name="):] for w in words if w.startswith("?name=")), None)
                    for name, pr in self.profiles.items():
                        if q is None or q == name:
                            _send(conn, "!re", *[f"={k}={v}" for k, v in pr.items()])
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/profile/add":
                    self.profiles[attrs["name"]] = dict(attrs, **{".id": f"*P{len(self.profiles)}"})
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/profile/set":
                    for pr in self.profiles.values():
                        if pr[".id"] == attrs[".id"]:
                            pr.update({k: v for k, v in attrs.items() if k != ".id"})
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/add":
                    if attrs["name"] in self.users:
                        _send(conn, "!trap", "=message=failure: already have user with this name")
                    else:
                        self.users[attrs["name"]] = dict(attrs, **{".id": f"*{len(self.users) + 1}", "uptime": "0s"})
                        self.added.append(attrs)
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/print" and any(w.startswith("?") for w in words):
                    key, _, val = next(w for w in words if w.startswith("?"))[1:].partition("=")
                    for u in list(self.users.values()):
                        if u.get(key) == val:
                            _send(conn, "!re", *[f"={k}={v}" for k, v in u.items()])
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/print":  # liste complète (=.proplist=…)
                    for u in list(self.users.values()):
                        _send(conn, "!re", f"=.id={u['.id']}", f"=name={u['name']}")
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/remove":
                    for name, u in list(self.users.items()):
                        if u[".id"] == attrs[".id"]:
                            del self.users[name]
                    _send(conn, "!done")
                elif cmd == "/ip/hotspot/user/set":
                    for u in self.users.values():
                        if u[".id"] == attrs[".id"]:
                            u.update({k: v for k, v in attrs.items() if k != ".id"})
                    _send(conn, "!done")
                elif cmd.rsplit("/", 1)[0] in self.tables:
                    table, op = self.tables[cmd.rsplit("/", 1)[0]], cmd.rsplit("/", 1)[1]
                    if op == "print":
                        flt = [w[1:].split("=", 1) for w in words if w.startswith("?")]
                        for r in list(table.values()):
                            if all(r.get(k) == v for k, v in flt):
                                _send(conn, "!re", *[f"={k}={v}" for k, v in r.items()])
                    elif op == "add":
                        i = f"*S{len(table) + 1}"
                        table[i] = dict(attrs, **{".id": i})
                    elif op == "set":
                        table[attrs[".id"]].update({k: v for k, v in attrs.items() if k != ".id"})
                    elif op == "remove":
                        table.pop(attrs[".id"], None)
                    _send(conn, "!done")
                elif cmd == "/interface/print":
                    self.rx += 2_500_000
                    _send(conn, "!re", "=name=ether1", f"=rx-byte={self.rx}", f"=tx-byte={self.rx // 5}")
                    _send(conn, "!done")
                else:
                    _send(conn, "!trap", "=message=no such command")
                    _send(conn, "!done")
        except (IndexError, OSError):
            conn.close()


class RouterOSTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.router = FakeRouter()
        cls.router.start()

    def test_length_encoding(self):
        self.assertEqual(_encode_length(5), b"\x05")
        self.assertEqual(_encode_length(0x80), b"\x80\x80")
        self.assertEqual(_encode_length(0x4000), b"\xC0\x40\x00")

    def test_query_and_count(self):
        with RouterOS("127.0.0.1", "aderlink", "secret", port=self.router.port) as api:
            res = api.query("/system/resource/print")[0]
            self.assertEqual(res["board-name"], "hEX S")
            self.assertEqual(len(api.query("/ip/hotspot/active/print")), 2)
            self.assertEqual(api.count("/ip/hotspot/user/print"), 250)

    def test_bad_password(self):
        with self.assertRaises(RouterOSError):
            RouterOS("127.0.0.1", "aderlink", "faux", port=self.router.port).connect()

    def test_unreachable(self):
        with self.assertRaises(RouterOSError):
            RouterOS("127.0.0.1", "a", "b", port=1, timeout=1).connect()

    def test_parse_duration(self):
        self.assertEqual(parse_duration("1w2d03:04:05"), 604800 + 2 * 86400 + 3 * 3600 + 4 * 60 + 5)
        self.assertEqual(parse_duration("1h2m3s"), 3723)


class CollectorAndServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.router = FakeRouter()
        cls.router.start()
        cls.config = {
            "admin": {"username": "admin", "password_hash": hash_password("motdepasse-test")},
            "secret_key": "x" * 64,
            "poll_seconds": 30,
            "zones": [
                {"id": "z1", "name": "Zone Test", "router": {
                    "host": "127.0.0.1", "port": cls.router.port, "username": "aderlink",
                    "password": "secret", "wan_interface": "ether1"}},
                {"id": "z2", "name": "Zone Coupée", "router": {
                    "host": "127.0.0.1", "port": 1, "username": "a", "password": "b"}},
            ],
        }
        cls.store = Store(":memory:")
        cls.collector = Collector(cls.config, cls.store)
        cls.collector.poll_all()
        time.sleep(0.2)
        cls.collector.poll_all()  # 2e passage : calcul du débit
        app = App(cls.config, cls.collector, cls.store)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_snapshot(self):
        snap = self.collector.snapshot()
        self.assertTrue(snap["z1"]["online"])
        self.assertEqual(snap["z1"]["active"], 2)
        self.assertEqual(snap["z1"]["tickets"], 250)
        self.assertEqual(snap["z1"]["memory"], 75)
        self.assertGreater(snap["z1"]["rx_bps"], 0)
        self.assertFalse(snap["z2"]["online"])
        self.assertTrue(any(e["kind"] == "offline" for e in self.store.events()))

    def test_password_hash(self):
        h = hash_password("abc")
        self.assertTrue(verify_password("abc", h))
        self.assertFalse(verify_password("abd", h))

    def test_api_requires_login(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base + "/api/overview")
        self.assertEqual(ctx.exception.code, 401)

    def _opener(self, password):
        jar = CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        data = f"username=admin&password={password}".encode()
        opener.open(self.base + "/login", data=data)
        return opener

    def test_login_and_overview(self):
        opener = self._opener("motdepasse-test")
        data = json.loads(opener.open(self.base + "/api/overview?range=24h").read())
        self.assertEqual(data["totals"]["zones"], 2)
        self.assertEqual(data["totals"]["zones_online"], 1)
        self.assertEqual(data["totals"]["active"], 2)
        self.assertTrue(data["history"])
        sessions = json.loads(opener.open(self.base + "/api/zones/z1/sessions").read())
        self.assertEqual(sessions["sessions"][0]["user"], "482915")
        page = opener.open(self.base + "/").read().decode()
        self.assertIn("ADER LINK", page)

    def test_wrong_password(self):
        opener = self._opener("mauvais")
        with self.assertRaises(urllib.error.HTTPError):
            opener.open(self.base + "/api/overview")


class TicketTests(unittest.TestCase):
    def setUp(self):
        from app.tickets import Tickets, router_duration
        self.router_duration = router_duration
        self.router = FakeRouter()
        self.router.start()
        self.config = {"zones": [{"id": "z1", "name": "Zone Test", "ssid": "ADER WIFI", "router": {
            "host": "127.0.0.1", "port": self.router.port, "username": "aderlink", "password": "secret"}}]}
        self.store = Store(":memory:")
        self.t = Tickets(self.config, self.store)

    def test_batch_while_router_offline(self):
        """Routeur hors ligne : refusé d'abord (message reconnu par l'application), puis créé « en attente »
        et envoyé tout seul au routeur à son retour."""
        from app.tickets import TicketError, OFFLINE, open_router, _POOL
        _POOL.clear()
        zone = self.config["zones"][0]
        port = zone["router"]["port"]
        zone["router"]["port"] = 1  # personne n'écoute : routeur injoignable
        req = {"zone_id": "z1", "count": 4, "price": 100, "data_mb": 500, "profile": "1-heure"}
        with self.assertRaises(TicketError) as ctx:
            self.t.create_batch(req)
        self.assertTrue(str(ctx.exception).startswith(OFFLINE))
        self.assertEqual(self.t.list_batches(), [])  # rien de créé
        res = self.t.create_batch(dict(req, queue_if_offline=True))
        self.assertEqual((res["created"], res["pending"]), (4, True))
        b = self.t.get_batch(res["id"])
        self.assertTrue(b["pending"])
        self.assertEqual(len(self.router.users), 0)
        # le routeur revient : l'entretien du relevé envoie le lot
        zone["router"]["port"] = port
        self.assertTrue(self.t._maintenance_due(zone, int(time.time())))
        with open_router(zone) as api:
            self.t._maintain(zone, api, int(time.time()))
        codes = [x["code"] for x in b["tickets"]]
        self.assertEqual(sorted(self.router.users), sorted(codes))
        u = self.router.users[codes[0]]
        self.assertEqual((u["password"], u["profile"], u["limit-bytes-total"]), (codes[0], "1-heure", str(500 * 1024 * 1024)))
        self.assertFalse(self.t.get_batch(res["id"])["pending"])
        self.t._pending_seen = 0
        self.assertNotIn("z1", self.t._pending_zones(int(time.time())))

    def test_duration(self):
        self.assertEqual(self.router_duration(3600), "1h")
        self.assertEqual(self.router_duration(90061), "1d1h1m1s")

    def test_profiles(self):
        self.assertEqual(self.t.profiles("z1"), ["default", "1-heure"])

    def test_create_and_remove(self):
        res = self.t.create_batch({"zone_id": "z1", "count": 5, "price": 200, "uptime_s": 3600,
                                   "data_mb": 500, "validity_s": 86400, "profile": "1-heure"})
        self.assertEqual(res["created"], 5)
        self.assertEqual(len(self.router.users), 5)
        sent = self.router.added[0]
        self.assertEqual(sent["limit-uptime"], "1h")
        self.assertEqual(sent["password"], sent["name"])
        self.assertEqual(sent["limit-bytes-total"], str(500 * 1024 * 1024))
        self.assertEqual(sent["comment"], f"ADERLINK-{res['id']}")
        b = self.t.get_batch(res["id"])
        self.assertEqual(len(b["tickets"]), 5)
        self.assertEqual(b["ssid"], "ADER WIFI")
        # un ticket est utilisé -> il ne doit pas être supprimé
        used = b["tickets"][0]["code"]
        self.t.on_poll(self.config["zones"][0], None, [{"user": used}])
        out = self.t.remove_unused(res["id"])
        self.assertEqual(out["removed"], 4)
        self.assertEqual(list(self.router.users), [used])
        self.assertEqual(self.t.list_batches()[0]["used"], 1)
        self.assertEqual(self.t.sales(0)[0]["amount"], 200)

    def test_validity_expiry(self):
        res = self.t.create_batch({"zone_id": "z1", "count": 1, "price": 500, "validity_s": 86400})
        code = self.t.get_batch(res["id"])["tickets"][0]["code"]
        self.t._mark_used("z1", code, int(time.time()) - 90000)  # 1re connexion il y a 25 h
        self.router.active_users.append(code)
        from app.routeros import RouterOS
        with RouterOS("127.0.0.1", "aderlink", "secret", port=self.router.port) as api:
            self.t.on_poll(self.config["zones"][0], api, [])
        self.assertEqual(self.router.users[code]["disabled"], "yes")
        self.assertNotIn(code, self.router.active_users)
        self.assertTrue(self.t.find(code)[0]["expired_at"])

    def test_finished_ticket_kept_one_week(self):
        res = self.t.create_batch({"zone_id": "z1", "count": 1, "price": 500, "validity_s": 86400})
        code = self.t.get_batch(res["id"])["tickets"][0]["code"]
        self.t._mark_used("z1", code, int(time.time()) - 90000)
        from app.routeros import RouterOS
        with RouterOS("127.0.0.1", "aderlink", "secret", port=self.router.port) as api:
            self.t.on_poll(self.config["zones"][0], api, [])
            self.assertEqual(self.router.users[code]["disabled"], "yes")  # désactivé, gardé
            self.t._q("UPDATE tickets SET expired_at = ? WHERE code = ?", (int(time.time()) - 6 * 86400, code), commit=True)
            self.t.on_poll(self.config["zones"][0], api, [])
            self.assertIn(code, self.router.users)  # 6 jours : toujours là
            self.t._q("UPDATE tickets SET expired_at = ? WHERE code = ?", (int(time.time()) - 8 * 86400, code), commit=True)
            self.t._purged_at["z1"] = 0  # le nettoyage passe toutes les 6 heures par routeur : on fait comme si c'était l'heure
            self.t.on_poll(self.config["zones"][0], api, [])
        self.assertNotIn(code, self.router.users)  # 8 jours : supprimé
        self.assertTrue(self.t.find(code)[0]["first_used"])  # la vente reste dans l'historique

    def test_sync_existing_router(self):
        """Un routeur installé avec une ancienne version est mis à jour à distance, sans rien recoller."""
        from app import mikrotik as m
        from app.routeros import RouterOS
        self.router.tables["/system/script"]["*S1"] = {".id": "*S1", "name": "aderlink-end", "source": "ancien"}
        self.router.tables["/system/scheduler"]["*S9"] = {".id": "*S9", "name": "AL-EXP-123456",
                                                          "comment": "ADER LINK : fin du ticket", "on-event": "ancien"}
        self.router.profiles["AL-1h"] = {".id": "*P9", "name": "AL-1h",
                                         "on-login": ':local f [:parse [/system script get [find name="aderlink-login"] source]]; $f u=$user v="01:00:00"'}
        with RouterOS("127.0.0.1", "aderlink", "secret", port=self.router.port) as api:
            self.t.sync_router(api)
            scripts = {r["name"]: r for r in self.router.tables["/system/script"].values()}
            self.assertEqual(scripts["aderlink-end"]["source"], m.END_SOURCE)
            self.assertEqual(scripts["aderlink-start"]["source"], m.LOGIN_SOURCE)
            self.assertEqual(scripts["aderlink-logout"]["source"], m.LOGOUT_SOURCE)
            pr = self.router.profiles["AL-1h"]
            self.assertEqual(pr["on-logout"], m.ON_LOGOUT)
            self.assertIn('name="aderlink-start"', pr["on-login"])
            self.assertNotIn("on-logout", self.router.profiles["default"])  # profils hors ADER LINK : pas touchés
            self.assertIn('u="123456"', self.router.tables["/system/scheduler"]["*S9"]["on-event"])
            # une erreur du routeur ne décale pas les réponses suivantes
            with self.assertRaises(RouterOSError):
                api.query("/commande/inconnue")
            self.assertEqual(api.query("/system/identity/print")[0]["name"], "Zone Test")

    def test_batches_reuse_router_connection(self):
        """Plusieurs lots à la suite sur le même routeur : une seule connexion (pas d'identification à chaque fois)."""
        from app import tickets as tk
        tk._POOL.clear()
        before = self.router.logins
        a = self.t.create_batch({"zone_id": "z1", "count": 3, "price": 100})
        b = self.t.create_batch({"zone_id": "z1", "count": 4, "price": 100})
        self.assertEqual((a["created"], b["created"]), (3, 4))
        self.assertEqual(self.router.logins - before, 1)
        self.assertEqual(tk.timing.detail.split(" · ")[0], "connexion déjà ouverte")
        self.assertIn("4 tickets ajoutés", tk.timing.detail)
        # connexion trop ancienne : refaite proprement
        key = next(iter(tk._POOL))
        api, _ = tk._POOL[key]
        tk._POOL[key] = (api, time.time() - 200)
        self.assertEqual(self.t.create_batch({"zone_id": "z1", "count": 2, "price": 100})["created"], 2)
        self.assertEqual(self.router.logins - before, 2)
        # connexion coupée par le routeur : refaite sans perdre le lot
        api, _ = tk._POOL[key]
        api.sock.close()
        self.assertEqual(self.t.create_batch({"zone_id": "z1", "count": 2, "price": 100})["created"], 2)
        self.assertEqual(self.router.logins - before, 3)

    def test_empty_batch_disappears(self):
        res = self.t.create_batch({"zone_id": "z1", "count": 3, "price": 100})
        out = self.t.remove_unused(res["id"])
        self.assertEqual((out["removed"], out["deleted"]), (3, True))
        self.assertIsNone(self.t.get_batch(res["id"]))
        self.assertNotIn(res["id"], [b["id"] for b in self.t.list_batches()])

    def test_remove_unused_when_tickets_gone_from_router(self):
        """Tickets déjà effacés du routeur (ou commentaire changé ailleurs) : le lot disparaît quand même."""
        res = self.t.create_batch({"zone_id": "z1", "count": 4, "price": 100})
        codes = [x["code"] for x in self.t.get_batch(res["id"])["tickets"]]
        del self.router.users[codes[0]]                       # effacé à la main sur le routeur
        self.router.users[codes[1]]["comment"] = "autre chose"  # commentaire changé par un autre système
        out = self.t.remove_unused(res["id"])
        self.assertEqual((out["removed"], out["deleted"]), (4, True))
        self.assertIsNone(self.t.get_batch(res["id"]))
        self.assertFalse(any(c in self.router.users for c in codes))

    def test_ticket_status(self):
        res = self.t.create_batch({"zone_id": "z1", "count": 2, "price": 200, "data_mb": 100, "uptime_s": 3600,
                                   "validity_s": 86400})
        codes = [x["code"] for x in self.t.get_batch(res["id"])["tickets"]]
        st = self.t.status(self.t.find(codes[0]))[0]["live"]
        self.assertIsNone(st["finished"])  # neuf
        self.t._mark_used("z1", codes[0])
        self.router.users[codes[0]].update({"bytes-in": str(30 * 1048576), "bytes-out": str(10 * 1048576), "uptime": "20m"})
        st = self.t.status(self.t.find(codes[0]))[0]["live"]
        self.assertEqual(st["data_left"], 60 * 1048576)
        self.assertEqual(st["uptime_left"], 2400)
        self.assertIsNone(st["finished"])
        self.t._mark_used("z1", codes[1])
        self.router.users[codes[1]].update({"bytes-in": str(100 * 1048576), "bytes-out": "0", "uptime": "5m"})
        st = self.t.status(self.t.find(codes[1]))[0]["live"]
        self.assertEqual(st["finished"], "data")

    def test_end_scripts(self):
        from app import mikrotik as m
        self.assertIn("aderlink-end", m.LOGIN_SOURCE)
        self.assertNotIn("user remove", m.LOGIN_SOURCE)
        self.assertIn("disabled=yes", m.END_SOURCE)
        self.assertIn("interval=7d", m.END_SOURCE)
        self.assertIn("aderlink-end", m.LOGOUT_SOURCE)
        s = m.install_script("Z", "p", "1.2.3.4", 8728, "http://x/ok",
                             [{"profile": "AL-1h", "shared": 1, "rate": "", "validity_s": 3600}])
        for part in ('name="aderlink-end"', 'name="aderlink-logout"', "on-logout="):
            self.assertIn(part, s)

    def test_forfait_then_batch(self):
        f = self.t.create_forfait({"zone_id": "z1", "name": "1 heure", "price": 200, "uptime_s": 3600,
                                   "data_mb": 500, "validity_s": 86400, "down_mbps": 2, "up_mbps": 1,
                                   "shared_users": 1})
        self.assertEqual(f["router_profile"], "AL-1-heure")
        pr = self.router.profiles["AL-1-heure"]
        self.assertEqual(pr["rate-limit"], "1M/2M")
        self.assertEqual(pr["shared-users"], "1")
        res = self.t.create_batch({"forfait_id": f["id"], "count": 3})
        self.assertEqual(res["created"], 3)
        self.assertEqual(self.router.added[0]["profile"], "AL-1-heure")
        self.assertEqual(self.router.added[0]["limit-uptime"], "1h")
        self.assertEqual(self.t.list_forfaits("z1")[0]["stock"], 3)
        from app.tickets import TicketError
        with self.assertRaises(TicketError):  # même nom
            self.t.create_forfait({"zone_id": "z1", "name": "1 HEURE"})
        # mise à jour d'un profil routeur existant au lieu d'un doublon
        self.t.archive_forfait(f["id"])
        self.t.create_forfait({"zone_id": "z1", "name": "1 heure", "down_mbps": 5, "up_mbps": 2.5})
        self.assertEqual(self.router.profiles["AL-1-heure"]["rate-limit"], "2500k/5M")
        self.assertEqual(len([n for n in self.router.profiles if n.startswith("AL-")]), 1)

    def test_update_forfait(self):
        from app.tickets import TicketError
        f = self.t.create_forfait({"zone_id": "z1", "name": "100F", "price": 100, "data_mb": 2048, "validity_s": 86400})
        self.t.create_forfait({"zone_id": "z1", "name": "200F", "price": 200})
        g = self.t.update_forfait(f["id"], {"name": "100F Go", "price": 150, "data_mb": 3072, "validity_s": 2 * 86400,
                                            "down_mbps": 4, "shared_users": 2, "color": "vert"})
        self.assertEqual((g["name"], g["price"], g["data_mb"], g["validity_s"], g["color"]), ("100F Go", 150, 3072, 172800, "vert"))
        self.assertEqual(g["router_profile"], f["router_profile"])  # même profil sur le routeur
        prof = self.router.profiles[f["router_profile"]]
        self.assertEqual(prof["shared-users"], "2")
        self.assertIn('v="2d00:00:00"', prof["on-login"])
        with self.assertRaises(TicketError):
            self.t.update_forfait(f["id"], {"name": "200f"})  # nom déjà pris
        b = self.t.create_batch({"forfait_id": f["id"], "count": 1})
        code = self.t.get_batch(b["id"])["tickets"][0]["code"]
        self.assertEqual(self.router.users[code]["limit-bytes-total"], str(3072 * 1024 * 1024))

    def test_sales_history(self):
        f = self.t.create_forfait({"zone_id": "z1", "name": "Jour", "price": 100})
        b = self.t.create_batch({"forfait_id": f["id"], "count": 4})
        codes = [t["code"] for t in self.t.get_batch(b["id"])["tickets"]]
        now = int(time.time())
        self.t._mark_used("z1", codes[0], now)
        self.t._mark_used("z1", codes[1], now - 3 * 86400)
        h = self.t.sales_history(7)
        self.assertEqual(len(h["series"]), 7)
        self.assertEqual(h["series"][-1]["amount"], 100)
        self.assertEqual(h["period"]["tickets"], 2)
        self.assertEqual(h["all_time"], {"tickets": 2, "amount": 200, "generated": 4})

    def test_bad_input(self):
        from app.tickets import TicketError
        with self.assertRaises(TicketError):
            self.t.create_batch({"zone_id": "z1", "count": 0})
        with self.assertRaises(TicketError):
            self.t.create_batch({"zone_id": "inconnue", "count": 3})


if __name__ == "__main__":
    unittest.main()


class RoutersAndUpdaterTests(unittest.TestCase):
    def test_routers_crud_install_pv(self):
        from app.routers import Routers, RouterError
        saved = []
        cfg = {"zones": []}
        r = Routers(cfg, Store(":memory:"), None, save=lambda c: saved.append(True))
        z = r.create({"name": "WIFI TASSI", "host": "127.0.0.1", "ssid": "TASSI", "code_length": 8})
        self.assertTrue(saved)
        self.assertEqual(z["code_length"], 8)
        self.assertEqual([p["code"] for p in z["points_vente"]], ["PV-01"])
        with self.assertRaises(RouterError):
            r.create({"name": "wifi tassi", "host": "127.0.0.1"})
        with self.assertRaises(RouterError):
            r.create({"name": "X", "host": "bad host;"})
        info = r.install_info(z["id"], "127.0.0.1:8080")
        self.assertIn("/install/", info["line"])
        self.assertIn(":8080/install/", info["url"])
        token = info["url"].rsplit("/", 1)[1][:-4]
        zone = r.by_token(token)
        script = r.install_script(zone)
        self.assertIn(zone["router"]["password"], script)
        self.assertIn('/ip service set api disabled=no port=8728 address=127.0.0.1/32', script)
        self.assertIsNone(r.by_token("faux"))
        r.update(z["id"], {"name": "WIFI TASSI 2", "host": "10.0.0.1", "code_length": 6})
        self.assertEqual(cfg["zones"][0]["router"]["host"], "10.0.0.1")
        pv = r.create_pv(z["id"], {"name": "Revendeur Moussa"})
        self.assertEqual(pv["code"], "PV-02")
        r.archive_pv(pv["id"])
        self.assertEqual(len(r.list_pv(z["id"])), 1)
        r.delete(z["id"])
        self.assertEqual(cfg["zones"], [])

    def test_updater_installs_and_keeps_config(self):
        import io, tempfile, zipfile
        from pathlib import Path
        from app import updater as U
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            (root / "app").mkdir()
            (root / "app" / "__main__.py").write_text("old")
            (root / "config.json").write_text('{"secret": 1}')
            (root / "VERSION").write_text("5.0.0")
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("aderlink-main/app/__main__.py", "new")
                zf.writestr("aderlink-main/app/static/x.js", "js")
                zf.writestr("aderlink-main/VERSION", "5.1.0")
                zf.writestr("aderlink-main/config.json", "PIEGE")
            calls = []

            def fake_get(url, timeout=20):
                return b"5.1.0\n" if url.startswith("https://raw.githubusercontent.com") else buf.getvalue()
            old = (U.ROOT, U.VERSION_FILE, U._get)
            U.ROOT, U.VERSION_FILE, U._get = root, root / "VERSION", fake_get
            try:
                up = U.Updater({"update": {"repo": "ader/aderlink"}}, on_restart=lambda: calls.append(1))
                info = up.check(install=True)
                time.sleep(1.8)
            finally:
                U.ROOT, U.VERSION_FILE, U._get = old
            self.assertEqual(info["current"], "5.1.0")
            self.assertEqual((root / "app" / "__main__.py").read_text(), "new")
            self.assertEqual((root / "app" / "static" / "x.js").read_text(), "js")
            self.assertEqual((root / "config.json").read_text(), '{"secret": 1}')
            self.assertEqual(calls, [1])


class UsersAndRolesTests(unittest.TestCase):
    """Administrateur, gérant et revendeur : chacun ne voit que ce qui lui revient."""

    @classmethod
    def setUpClass(cls):
        from app.routers import Routers
        from app.tickets import Tickets
        from app.users import Users
        cls.config = {
            "admin": {"username": "admin", "password_hash": hash_password("admin-secret-1")},
            "secret_key": "y" * 64, "poll_seconds": 30, "server_ip_for_routers": "127.0.0.1",
            "zones": [{"id": "a", "name": "Zone A", "router": {"host": "127.0.0.1", "port": 1, "username": "u", "password": "p"}},
                      {"id": "b", "name": "Zone B", "router": {"host": "127.0.0.1", "port": 1, "username": "u", "password": "p"}}],
        }
        store = Store(":memory:")
        collector = Collector(cls.config, store, demo=True)
        cls.tickets = Tickets(cls.config, store, demo=True)
        routers = Routers(cls.config, store, collector, save=lambda c: None, demo=True)
        for z in cls.config["zones"]:
            routers.ensure_default_pv(z["id"])
        cls.users = Users(cls.config, store, routers, hash_password, verify_password)
        cls.fa = cls.tickets.create_forfait({"zone_id": "a", "name": "1H", "price": 200, "uptime_s": 3600})
        cls.fb = cls.tickets.create_forfait({"zone_id": "b", "name": "1H", "price": 200, "uptime_s": 3600})
        cls.tickets.create_batch({"forfait_id": cls.fa["id"], "count": 5}, created_by="admin")
        app = cls.app = App(cls.config, collector, store, demo=True, tickets=cls.tickets, routers=routers, users=cls.users)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def login(self, user, pwd):
        jar = CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        op.open(self.base + "/login", data=f"username={user}&password={pwd}".encode())
        if user == "admin" and pwd == "admin-secret-1":  # partie Utilisateurs : ouverte avec son mot de passe
            code, r = self.post(op, "/api/users-lock/open", {"password": "partie-123"})
            if code != 200:
                code, r = self.post(op, "/api/users-lock/create", {"password": "partie-123", "confirm": "partie-123"})
            op.addheaders.append(("X-Users-Key", r["key"]))
        return op

    def test_hide_validity_on_printed_tickets(self):
        """Routeur réglé « cacher la validité » : le lot à imprimer le dit ; une fois pour SAMBO GOUNA et ADER TECHNOLOGIE Dubaï."""
        from app.routers import Routers
        cfg = {"zones": [{"id": "s", "name": "SAMBO GOUNA", "router": {}}, {"id": "d", "name": "ADER TECHNOLOGIE DUBAÏ", "router": {}},
                         {"id": "o", "name": "ADER TECHNOLOGIE", "router": {}}]}
        saved = []
        Routers(cfg, Store(":memory:"), None, save=lambda c: saved.append(1))
        self.assertEqual([bool(z.get("hide_validity")) for z in cfg["zones"]], [True, True, False])
        cfg["zones"][0]["hide_validity"] = False  # réglé ensuite à la main : la reprise ne le refait pas
        Routers(cfg, Store(":memory:"), None, save=lambda c: None)
        self.assertFalse(cfg["zones"][0]["hide_validity"])
        # par l'application : la case du routeur arrive dans le lot à imprimer
        admin = self.login("admin", "admin-secret-1")
        code, r = self.post(admin, "/api/routers/a/update", {"name": "Zone A", "hide_validity": True})
        self.assertEqual(code, 200, r)
        self.assertTrue(r["hide_validity"])
        code, b = self.post(admin, "/api/batches", {"zone_id": "a", "count": 2, "price": 100, "validity_s": 86400})
        self.assertTrue(self.get(admin, f"/api/batches/{b['id']}")["hide_validity"])
        self.post(admin, "/api/routers/a/update", {"name": "Zone A", "hide_validity": False})
        self.assertFalse(self.get(admin, f"/api/batches/{b['id']}")["hide_validity"])
        with self.tickets.store.lock:  # ce lot d'essai ne doit pas compter dans les autres tests
            self.tickets.store.db.execute("DELETE FROM tickets WHERE batch_id = ?", (b["id"],))
            self.tickets.store.db.execute("DELETE FROM batches WHERE id = ?", (b["id"],))
            self.tickets.store.db.commit()
        self.app.forget_pages()

    def test_public_presentation_page(self):
        """Page de présentation publique : sans connexion, avec les prix des formules, sans rien de privé."""
        op = urllib.request.build_opener()
        html = op.open(self.base + "/decouvrir").read().decode()
        self.assertIn("ADER LINK", html)
        self.assertNotIn("__BASE__", html)
        d = json.load(op.open(self.base + "/api/vitrine"))
        self.assertNotIn("plans", d)  # aucun prix public : ils se discutent avec le client
        self.assertEqual(set(d["billing"]), {"trial_days"})
        self.assertNotIn("secret", json.dumps(d).lower())

    def test_users_lock_removed(self):
        """Mot de passe de la partie Utilisateurs retiré : la connexion suffit."""
        jar = CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        op.open(self.base + "/login", data=b"username=admin&password=admin-secret-1")
        self.assertFalse(self.get(op, "/api/users-lock")["concerned"])
        self.assertIn("users", self.get(op, "/api/users"))

    @unittest.skipUnless(__import__("app.server").server.USERS_LOCK_ON, "mot de passe de la partie Utilisateurs retiré")
    def test_users_lock(self):
        """La partie Utilisateurs demande son propre mot de passe (en plus de la connexion)."""
        bare = self.login("admin", "x")  # pas connecté
        jar = CookieJar()
        op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        op.open(self.base + "/login", data=b"username=admin&password=admin-secret-1")
        self.login("admin", "admin-secret-1")  # crée le mot de passe s'il n'existe pas
        st = self.get(op, "/api/users-lock")
        self.assertTrue(st["set"]) ; self.assertFalse(st["unlocked"])
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            op.open(self.base + "/api/users")
        self.assertEqual(ctx.exception.code, 403)
        code, r = self.post(op, "/api/users/1/subscription", {"action": "unlimited"})
        self.assertEqual(code, 403)
        self.assertIn("verrouillée", r["error"])
        self.assertEqual(self.post(op, "/api/users-lock/open", {"password": "mauvais"})[0], 403)
        self.assertEqual(self.post(op, "/api/users-lock/create", {"password": "autre-123", "confirm": "autre-123"})[0], 403)
        code, r = self.post(op, "/api/users-lock/open", {"password": "partie-123"})
        self.assertEqual(code, 200)
        op.addheaders.append(("X-Users-Key", r["key"]))  # la clé : seulement dans la page ouverte
        self.assertIn("users", self.get(op, "/api/users"))
        code, r = self.post(op, "/api/users-lock/touch", {})  # page ouverte : prolongée
        self.assertEqual(code, 200)
        self.assertTrue(r["key"])
        op.addheaders.pop()  # page quittée : plus de clé, refermée
        self.assertEqual(self.post(op, "/api/users-lock/touch", {})[0], 403)
        with self.assertRaises(urllib.error.HTTPError):
            op.open(self.base + "/api/users")
        # clé périmée (plus de 5 minutes sans signe de vie) : refusée
        from app.server import read_ulock
        import app.server as srv
        real = time.time
        try:
            srv.time.time = lambda: real() - 400
            old_key = srv.make_ulock(self.config["secret_key"], "admin")
        finally:
            srv.time.time = real
        self.assertIsNone(read_ulock(self.config["secret_key"], old_key))
        del bare

    def get(self, op, path):
        return json.loads(op.open(self.base + path).read())

    def post(self, op, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", "X-AderLink": "1"})
        try:
            return 200, json.loads(op.open(req).read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_plans_and_limits(self):
        """Formules : prix avec remise, limites de routeurs, options bloquées selon la formule."""
        P = self.users.plans
        names = [p["name"] for p in P.list()]
        self.assertEqual(names, ["Découverte", "Starter", "Pro", "Business"])
        pro = P.by_name("Pro")
        self.assertEqual(P.quote(pro, 12)["total"], 122400)  # 12 000 × 12 − 15 %
        self.assertEqual(P.quote(pro, 1, extra_routers=2)["total"], 13400)
        admin = self.login("admin", "admin-secret-1")
        code, c = self.post(admin, "/api/users", {"name": "Ibrahim", "username": "ibra", "role": "client",
                                                  "password": "ibra-123456", "max_routers": 2})
        self.assertEqual(code, 200, c)
        dec = P.by_name("Découverte")
        code, res = self.post(admin, f"/api/users/{c['id']}/plan", {"plan_id": dec["id"], "months": 3})
        self.assertEqual(code, 200, res)
        self.assertEqual(res["plan_name"], "Découverte")
        self.assertEqual(res["max_routers"], 3)
        self.assertEqual(res["history"][0]["amount"], 8550)  # 3 000 × 3 − 5 %
        self.assertGreater(res["expires_at"], time.time() + 80 * 86400)
        me = self.login("ibra", "ibra-123456")
        info = self.get(me, "/api/me")
        self.assertFalse(info["features"]["roaming"])
        code, err = self.post(me, "/api/roaming", {"name": "Réseau", "zones": ["a", "b"]})
        self.assertEqual(code, 403)
        sub = self.get(me, "/api/subscription")
        self.assertEqual(sub["plan"]["name"], "Découverte")
        self.assertEqual(len(sub["plans"][0]["quotes"]), 4)
        code, _ = self.post(me, "/api/plans", {"name": "Pirate", "price": 0, "routers": 999})  # un gérant ne crée pas de formule
        self.assertEqual(code, 403)

    def test_roles(self):
        admin = self.login("admin", "admin-secret-1")
        code, rev = self.post(admin, "/api/users", {"name": "Moussa Issa", "username": "moussa", "role": "revendeur",
                                                    "zones": ["a"], "commission": 10, "see_all": False})
        self.assertFalse(rev["see_all"])
        # client par défaut : voit toutes les ventes de ses routeurs (même les tickets créés par l'administrateur)
        code, naz = self.post(admin, "/api/users", {"name": "Nazirou", "username": "nazirou", "role": "revendeur",
                                                    "zones": ["a"]})
        self.assertTrue(naz["see_all"])
        n = self.login("nazirou", naz["password"])
        self.assertEqual([b["created_by"] for b in self.get(n, "/api/batches")["batches"]], ["admin"])
        code, upd = self.post(admin, f"/api/users/{naz['id']}/update", {"name": "Nazirou", "username": "nazirou", "role": "revendeur",
                                                                 "zones": ["a"], "see_all": False})
        self.assertEqual(code, 200, upd)
        self.assertFalse(upd["see_all"])
        self.assertEqual(self.get(n, "/api/batches")["batches"], [])  # décoché : seulement ses propres tickets
        self.assertEqual(code, 200, rev)
        self.assertEqual(len(rev["password"]), 10)  # mot de passe créé automatiquement
        code, ger = self.post(admin, "/api/users", {"name": "Awa", "username": "awa", "role": "gerant",
                                                    "zones": ["b"], "password": "awa-123456"})
        self.assertEqual(code, 200, ger)
        code, err = self.post(admin, "/api/users", {"name": "X", "username": "moussa", "role": "gerant", "zones": ["a"]})
        self.assertEqual(code, 400)

        # Revendeur : une seule zone, son point de vente, ses lots
        r = self.login("moussa", rev["password"])
        me = self.get(r, "/api/me")
        self.assertEqual(me["role"], "revendeur")
        zones = self.get(r, "/api/zones")["zones"]
        self.assertEqual([z["id"] for z in zones], ["a"])
        self.assertEqual([p["name"] for p in zones[0]["points_vente"]], ["Moussa Issa"])
        self.assertEqual(self.get(r, "/api/batches")["batches"], [])  # ne voit pas le lot de l'admin
        code, lot = self.post(r, "/api/batches", {"forfait_id": self.fa["id"], "count": 3, "pos_id": 1})
        self.assertEqual(code, 200, lot)
        detail = self.get(r, f"/api/batches/{lot['id']}")
        self.assertEqual(detail["pos_name"], "Moussa Issa")  # forcé sur son point de vente
        self.assertEqual(detail["created_by"], "moussa")
        self.assertEqual(len(self.get(r, "/api/batches")["batches"]), 1)
        self.assertEqual(self.post(r, "/api/batches", {"forfait_id": self.fb["id"], "count": 1})[0], 403)
        # le client crée son profil et son point de vente, et ses tickets avec
        code, mf = self.post(r, "/api/forfaits", {"zone_id": "a", "name": "Moussa 1 Go", "price": 100})
        self.assertEqual(code, 200, mf)
        self.assertEqual(self.post(r, "/api/forfaits", {"zone_id": "b", "name": "Y", "price": 1})[0], 403)  # pas son routeur
        code, mpv = self.post(r, "/api/routers/a/pv", {"name": "Boutique Marché"})
        self.assertEqual(code, 200, mpv)
        zones = self.get(r, "/api/zones")["zones"]
        self.assertEqual([p["name"] for p in zones[0]["points_vente"]], ["Moussa Issa", "Boutique Marché"])
        code, lot2 = self.post(r, "/api/batches", {"forfait_id": mf["id"], "count": 2, "pos_id": mpv["id"]})
        self.assertEqual(code, 200, lot2)
        self.assertEqual(self.get(r, f"/api/batches/{lot2['id']}")["pos_name"], "Boutique Marché")
        mine = {f["name"]: f for f in self.get(r, "/api/zones/a/forfaits")["forfaits"]}
        self.assertTrue(mine["Moussa 1 Go"]["mine"])
        self.assertFalse(mine[self.fa["name"]]["mine"])
        # il ne touche pas aux profils et points de vente des autres
        self.assertEqual(self.post(r, f"/api/forfaits/{self.fa['id']}", {"name": "Pirate", "price": 1})[0], 403)
        self.assertEqual(self.post(r, f"/api/forfaits/{self.fa['id']}/archive", {})[0], 403)
        self.assertEqual(self.post(r, "/api/pv/1/archive", {})[0], 403)
        main_pv = zones[0]["points_vente"][0]["id"]
        self.assertEqual(self.post(r, f"/api/pv/{main_pv}/archive", {})[0], 403)  # son point de vente principal reste
        self.assertEqual(self.post(r, f"/api/forfaits/{mf['id']}", {"name": "Moussa 1 Go", "price": 150})[0], 200)
        # un autre client ne voit pas le profil de Moussa ; l'admin le voit
        self.assertIn("Moussa 1 Go", [f["name"] for f in self.get(admin, "/api/zones/a/forfaits")["forfaits"]])
        code, rev2 = self.post(admin, "/api/users", {"name": "Client Deux", "username": "client-deux", "role": "revendeur", "zones": ["a"]})
        r2 = self.login("client-deux", rev2["password"])
        self.assertNotIn("Moussa 1 Go", [f["name"] for f in self.get(r2, "/api/zones/a/forfaits")["forfaits"]])
        self.assertEqual(self.post(r2, "/api/batches", {"forfait_id": mf["id"], "count": 1})[0], 403)
        self.assertEqual(self.post(r2, f"/api/pv/{mpv['id']}/archive", {})[0], 403)
        self.assertEqual(self.post(r, f"/api/pv/{mpv['id']}/archive", {})[0], 200)  # il retire le sien
        self.assertEqual(self.post(r, "/api/users", {})[0], 403)
        for path in ("/api/routers", "/api/users", "/api/settings", "/api/zones/b/forfaits"):
            with self.assertRaises(urllib.error.HTTPError, msg=path):
                r.open(self.base + path)
        admin_lot = self.get(admin, "/api/batches")["batches"][-1]["id"]
        with self.assertRaises(urllib.error.HTTPError):
            r.open(self.base + f"/api/batches/{admin_lot}")

        # Gérant : zone B seulement, peut créer un profil, pas d'utilisateurs
        g = self.login("awa", "awa-123456")
        self.assertEqual([z["id"] for z in self.get(g, "/api/zones")["zones"]], ["b"])
        self.assertEqual(self.post(g, "/api/forfaits", {"zone_id": "b", "name": "Jour", "price": 500})[0], 200)
        self.assertEqual(self.post(g, "/api/forfaits", {"zone_id": "a", "name": "Jour", "price": 500})[0], 403)
        self.assertEqual(self.get(g, "/api/batches")["batches"], [])
        with self.assertRaises(urllib.error.HTTPError):
            g.open(self.base + "/api/users")

        # Statistiques et commission vues par l'admin
        self.tickets._q("UPDATE tickets SET first_used = ? WHERE batch_id = ?", (int(time.time()), lot["id"]), commit=True)
        users = {u["username"]: u for u in self.get(admin, "/api/users")["users"]}
        self.assertEqual(users["moussa"]["stats"]["sold"], 3)
        self.assertEqual(users["moussa"]["stats"]["commission_due"], 60)  # lot 2 pas encore vendu

        # Changer son mot de passe, puis désactivation : la session tombe
        self.assertEqual(self.post(r, "/api/me/password", {"old": "faux", "new": "nouveau-1"})[0], 400)
        self.assertEqual(self.post(r, "/api/me/password", {"old": rev["password"], "new": "nouveau-1"})[0], 200)
        self.post(admin, f"/api/users/{rev['id']}/disable", {})
        with self.assertRaises(urllib.error.HTTPError):
            r.open(self.base + "/api/me")
        with self.assertRaises(urllib.error.HTTPError):
            self.login("moussa", "nouveau-1").open(self.base + "/api/me")
        self.post(admin, f"/api/users/{rev['id']}/enable", {})
        self.assertEqual(self.get(self.login("moussa", "nouveau-1"), "/api/me")["username"], "moussa")
        # Rapport des ventes : l'admin voit tout, le revendeur seulement ses ventes
        today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 3600))
        rep = self.get(admin, f"/api/report?from=2000-01-01&to={today}")
        self.assertEqual(rep["totals"]["tickets"], 3)
        self.assertEqual(rep["totals"]["amount"], 600)
        self.assertEqual(rep["by_seller"][0]["label"], "Moussa Issa")
        self.assertEqual(rep["by_pos"][0]["label"], "Moussa Issa")
        self.assertEqual(sum(d["amount"] for d in rep["by_day"]), 600)
        self.assertLessEqual(len(rep["by_day"]), 367)  # période limitée à un an
        mine = self.get(self.login("moussa", "nouveau-1"), "/api/report")
        self.assertEqual(mine["totals"]["amount"], 600)
        self.assertEqual(mine["commission"], 60)
        an = self.get(admin, "/api/analytique?days=7")
        self.assertEqual(an["insights"]["tickets"], 3)
        self.assertEqual(len(an["hours"]), 24)
        self.assertEqual(sum(x["tickets"] for x in an["weekdays"]), 3)
        self.assertEqual(an["forfaits"][0]["sold"], 3)
        self.assertEqual(self.get(self.login("moussa", "nouveau-1"), "/api/analytique")["insights"]["amount"], 600)
        g_rep = self.get(g, "/api/report")
        self.assertEqual(g_rep["totals"]["tickets"], 0)  # le gérant de la zone B ne voit pas la zone A
        self.assertEqual(self.post(admin, f"/api/users/{rev['id']}/delete", {})[0], 200)

    def test_subscription(self):
        from app.users import add_months
        # mois de calendrier : 31 janvier + 1 mois = 28 février ; + 1 an
        jan31 = 1769817600 - 3600  # 31/01/2026 00:00 heure du Niger
        self.assertEqual(time.strftime("%Y-%m-%d", time.gmtime(add_months(jan31, 1) + 3600)), "2026-02-28")
        self.assertEqual(time.strftime("%Y-%m-%d", time.gmtime(add_months(jan31, 12) + 3600)), "2027-01-31")

        admin = self.login("admin", "admin-secret-1")
        code, u = self.post(admin, "/api/users", {"name": "Ali", "username": "ali", "role": "revendeur", "zones": ["a"],
                                                  "password": "ali-123456", "subscription": {"n": 1, "unit": "mois"}})
        self.assertEqual(code, 200, u)
        self.assertGreater(u["expires_at"], time.time() + 27 * 86400)
        first = u["expires_at"]
        # ajout à partir de la fin actuelle
        code, r = self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "add", "n": 16, "unit": "heure", "note": "payé"})
        self.assertEqual(r["expires_at"], first + 16 * 3600)
        self.assertEqual(r["history"][0]["label"], "+ 16 heures")
        # retirer du temps : 9 mois donnés, 3 retirés -> 6 mois
        code, r = self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "add", "n": 9, "unit": "mois"})
        nine = r["expires_at"]
        code, r = self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "remove", "n": 3, "unit": "mois"})
        self.assertEqual(code, 200, r)
        self.assertEqual(r["expires_at"], add_months(nine, -3))
        self.assertEqual(r["history"][0]["label"], "− 3 mois")
        code, r = self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "remove", "n": 2, "unit": "an"})
        self.assertEqual(code, 400)  # plus que ce qui reste : refusé, rien ne change
        self.assertIn("Arrêter maintenant", r["error"])
        code, r = self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "remove", "n": 6, "unit": "mois"})
        self.assertEqual(r["expires_at"], first + 16 * 3600)  # retour à la fin d'avant
        for bad in ({"action": "add", "n": 0, "unit": "jour"}, {"action": "add", "n": "x", "unit": "jour"},
                    {"action": "add", "n": 2, "unit": "semaine"}, {"action": "set", "until": 5}):
            self.assertEqual(self.post(admin, f"/api/users/{u['id']}/subscription", bad)[0], 400, bad)

        ali = self.login("ali", "ali-123456")
        me = self.get(ali, "/api/me")
        self.assertEqual(me["expires_at"], first + 16 * 3600)
        self.assertEqual(self.post(ali, f"/api/users/{u['id']}/subscription", {"action": "unlimited"})[0], 403)

        # arrêt : la session tombe et la connexion affiche « abonnement terminé »
        self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "stop"})
        time.sleep(1.1)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            ali.open(self.base + "/api/me")
        self.assertEqual(ctx.exception.code, 401)
        self.assertIn("e=expire", ali.open(self.base + "/login").geturl())
        land = lambda pwd: urllib.request.urlopen(self.base + "/login", data=f"username=ali&password={pwd}".encode()).geturl()
        self.assertIn("e=expire", land("ali-123456"))
        self.assertIn("e=1", land("mauvais"))  # pas d'indice sans le bon mot de passe

        # renouvellement après la fin : on repart de maintenant
        code, r = self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "add", "n": 3, "unit": "jour"})
        self.assertAlmostEqual(r["expires_at"], time.time() + 3 * 86400, delta=5)
        self.assertEqual(self.get(self.login("ali", "ali-123456"), "/api/me")["username"], "ali")
        code, r = self.post(admin, f"/api/users/{u['id']}/subscription", {"action": "unlimited"})
        self.assertIsNone(r["expires_at"])
        self.assertEqual(len(self.get(admin, f"/api/users/{u['id']}/history")["history"]), 8)
        # contact affiché sur la page de connexion
        self.post(admin, "/api/settings/contact", {"name": "ADER TECHNOLOGIE", "phone": "+227 90 11 22 33"})
        pub = json.loads(urllib.request.urlopen(self.base + "/api/public").read())
        self.assertEqual(pub["contact"]["phone"], "+227 90 11 22 33")
        self.post(admin, f"/api/users/{u['id']}/delete", {})

    def test_client_routers(self):
        admin = self.login("admin", "admin-secret-1")
        code, c = self.post(admin, "/api/users", {"name": "Wifi Tassi", "username": "tassi", "role": "client",
                                                  "max_routers": 1, "password": "tassi-1234"})
        self.assertEqual(code, 200, c)
        self.assertEqual((c["max_routers"], c["routers_used"], c["zones"]), (1, 0, []))
        t = self.login("tassi", "tassi-1234")
        d = self.get(t, "/api/routers")
        self.assertEqual((d["routers"], d["quota"]), ([], {"max": 1, "used": 0}))
        self.assertEqual(self.get(t, "/api/zones")["zones"], [])  # ne voit pas les routeurs des autres
        code, r = self.post(t, "/api/routers", {"name": "Zone A", "code_length": 8, "currency": "FCFA"})  # même nom qu'ailleurs : permis
        self.assertEqual(code, 200, r)
        self.assertEqual(r["owner"], "tassi")
        code, err = self.post(t, "/api/routers", {"name": "Deuxième", "host": "10.0.0.10"})
        self.assertEqual(code, 403)
        self.assertIn("1 routeur", err["error"])
        self.assertEqual(self.post(t, "/api/routers/a/update", {"name": "Pirate", "host": "1.1.1.1"})[0], 403)
        with self.assertRaises(urllib.error.HTTPError):
            t.open(self.base + "/api/routers/a/install")
        self.assertFalse(r["installed"])  # créé sans adresse IP : en attente d'installation
        self.assertEqual(r["status"], "pending")
        info = self.get(t, f"/api/routers/{r['id']}/install")
        script = urllib.request.urlopen(info["url"]).read().decode()
        self.assertIn("/ok", script)
        for part in ('/system scheduler add name="ADER LINK"', 'name="aderlink-start"', 'name="aderlink-ping"'):
            self.assertIn(part, script)
        self.assertEqual(urllib.request.urlopen(info["url"][:-4] + "/ok").read(), b"ok")  # le routeur se signale
        mine = self.get(t, "/api/routers")["routers"][0]
        self.assertEqual((mine["installed"], mine["host"]), (True, "127.0.0.1"))
        # modifier sans toucher à l'IP garde l'adresse détectée ; logo carré
        self.post(t, f"/api/routers/{r['id']}/update", {"name": "Zone A", "host": "", "currency": "F"})
        mine = self.get(t, "/api/routers")["routers"][0]
        self.assertEqual((mine["host"], mine["currency"]), ("127.0.0.1", "F"))
        png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
        self.assertEqual(self.post(t, f"/api/routers/{r['id']}/logo", {"image": png})[0], 200)
        self.assertEqual(t.open(self.base + f"/api/routers/{r['id']}/logo").read()[:4], b"\x89PNG")
        self.assertEqual(self.post(t, f"/api/routers/{r['id']}/logo", {"image": "data:text/html;base64,AAAA"})[0], 400)
        self.assertEqual(self.post(t, "/api/routers/a/logo", {"image": png})[0], 403)
        code, wb = self.post(t, f"/api/routers/{r['id']}/winbox", {})
        self.assertEqual((code, wb["host"]), (200, "127.0.0.1"))  # hors Windows : l'adresse est rendue pour être copiée
        self.assertEqual(self.post(t, "/api/routers/a/winbox", {})[0], 403)
        bat = urllib.request.urlopen(self.base + "/winbox/activer-winbox.bat").read().decode()
        self.assertIn("/winbox/install.ps1", bat)
        ps1 = urllib.request.urlopen(self.base + "/winbox/install.ps1").read().decode()
        self.assertIn("aderlink-winbox", ps1)
        self.assertIn("-notmatch", ps1)  # l'adresse reçue du navigateur est vérifiée avant de lancer Winbox
        self.post(t, f"/api/routers/{r['id']}/update", {"name": "Zone A", "winbox": "41.203.10.5:8291"})
        self.assertEqual(self.get(t, "/api/routers")["routers"][0]["winbox"], "41.203.10.5:8291")
        self.assertEqual(self.post(t, f"/api/routers/{r['id']}/update", {"name": "Zone A", "winbox": "a;calc"})[0], 400)
        self.assertEqual(self.post(t, "/api/forfaits", {"zone_id": r["id"], "name": "1H", "price": 100})[0], 200)
        self.assertEqual(self.post(t, "/api/users", {})[0], 400)  # formulaire vide
        # équipe du client : seulement sur ses routeurs, jamais un autre client
        self.assertEqual(self.post(t, "/api/users", {"name": "X", "username": "xclient", "role": "client"})[0], 400)
        self.assertEqual(self.post(t, "/api/users", {"name": "Vol", "username": "vol", "role": "revendeur", "zones": ["a"]})[0], 400)
        code, rev = self.post(t, "/api/users", {"name": "Issa", "username": "issa", "role": "revendeur",
                                                "zones": [r["id"]], "password": "issa-1234"})
        self.assertEqual(code, 200, rev)
        self.assertEqual(rev["parent"], "tassi")
        team = self.get(t, "/api/users")["users"]
        self.assertEqual([u["username"] for u in team], ["issa"])  # ne voit pas les autres comptes
        self.assertEqual(self.post(t, f"/api/users/{rev['id']}/subscription", {"action": "unlimited"})[0], 403)
        self.assertEqual(self.post(t, f"/api/users/{rev['id']}/routers", {"max_routers": 9})[0], 403)
        others = [u for u in self.get(admin, "/api/users")["users"] if u["username"] != "issa"]
        self.assertEqual(self.post(t, f"/api/users/{others[0]['id']}/disable", {})[0], 403)
        issa = self.login("issa", "issa-1234")
        self.assertEqual([z["id"] for z in self.get(issa, "/api/zones")["zones"]], [r["id"]])
        # l'équipe suit l'abonnement du client
        self.post(admin, f"/api/users/{c['id']}/subscription", {"action": "stop"})
        time.sleep(1.1)
        with self.assertRaises(urllib.error.HTTPError):
            issa.open(self.base + "/api/me")
        self.post(admin, f"/api/users/{c['id']}/subscription", {"action": "unlimited"})
        self.assertEqual(self.get(self.login("issa", "issa-1234"), "/api/me")["parent"], "tassi")
        # l'administrateur augmente la limite à la main
        code, up = self.post(admin, f"/api/users/{c['id']}/routers", {"max_routers": 3, "note": "payé"})
        self.assertEqual((up["max_routers"], up["routers_used"]), (3, 1))
        self.assertEqual(up["history"][0]["label"], "Routeurs : 1 → 3")
        self.assertEqual(self.post(admin, f"/api/users/{c['id']}/routers", {"max_routers": -1})[0], 400)
        self.assertEqual(self.post(t, "/api/routers", {"name": "Deuxième", "host": "10.0.0.10"})[0], 200)
        self.assertEqual(self.get(t, "/api/routers")["quota"], {"max": 3, "used": 2})
        # l'administrateur voit tout, avec le nom du client
        mine = [x for x in self.get(admin, "/api/routers")["routers"] if x.get("owner") == "tassi"]
        self.assertEqual({x["owner_name"] for x in mine}, {"Wifi Tassi"})
        # suppression du client : ses routeurs reviennent à l'administrateur
        self.post(admin, f"/api/users/{c['id']}/delete", {})
        self.assertFalse([z for z in self.config["zones"] if z.get("owner") == "tassi"])
        self.assertFalse([u for u in self.get(admin, "/api/users")["users"] if u["username"] == "issa"])  # équipe supprimée
        for z in [z for z in self.config["zones"] if z["id"] not in ("a", "b")]:
            self.config["zones"].remove(z)


class MikrotikScriptTests(unittest.TestCase):
    def test_script(self):
        from app.mikrotik import duration, install_script, on_login, q
        self.assertEqual(duration(3600), "01:00:00")
        self.assertEqual(duration(86400 * 3 + 90), "3d00:01:30")
        self.assertEqual(on_login(0), "")
        self.assertIn('v="1d00:00:00"', on_login(86400))
        self.assertEqual(q('a"b$c\\d'), '"a\\"b\\$c\\\\d"')
        s = install_script("Zone; /system reset", 'p"w', "10.0.0.2", 8728, "http://10.0.0.2:8080/install/T/ok",
                           [{"profile": "AL-1h", "shared": 1, "rate": "1M/2M", "validity_s": 3600}])
        self.assertNotIn("/system reset", s)  # le nom ne peut pas injecter de commande
        self.assertIn('password="p\\"w"', s)
        self.assertIn('/ip hotspot user profile set [find name="AL-1h"] shared-users=1 rate-limit="1M/2M"', s)
        self.assertIn('v=\\"01:00:00\\"', s)
        self.assertIn("keep-result=no", s)
        self.assertIn("output=none", s)


class RoamingTests(unittest.TestCase):
    """ADER Roaming : un ticket, plusieurs routeurs, temps et données comptés ensemble."""
    def setUp(self):
        from app.roaming import Roaming
        from app.tickets import Tickets
        self.config = {"zones": [
            {"id": "a", "name": "Zone A", "router": {"host": "10.1.0.1", "username": "x", "password": "y"}},
            {"id": "b", "name": "Zone B", "router": {"host": "10.2.0.1", "username": "x", "password": "y"}, "last_ip": "41.0.0.9"},
            {"id": "c", "name": "Zone C", "router": {"host": "10.3.0.1", "username": "x", "password": "y"}}],
            "radius": {"auth_port": 0, "acct_port": 0}}
        self.store = Store(":memory:")
        self.t = Tickets(self.config, self.store, demo=True)
        self.r = Roaming(self.config, self.store, self.t, log=lambda m: None)
        self.t.roaming = self.r
        self.kicked = []
        self.r.kicker = lambda zid, code: self.kicked.append((zid, code))
        self.g = self.r.save_group({"name": "Réseau ADER", "zones": ["a", "b"]})
        self.secret = self.r.group(self.g["id"])["secret"].encode()
        f = self.t.create_forfait({"zone_id": "a", "name": "100F", "price": 100, "data_mb": 1, "validity_s": 3600,
                                   "down_mbps": 2, "up_mbps": 1})
        b = self.t.create_batch({"forfait_id": f["id"], "count": 2, "roaming": True})
        self.batch = self.t.get_batch(b["id"])
        self.codes = [x["code"] for x in self.batch["tickets"]]

    def auth(self, ip, code, password=None, chap=False, secret=None, mac=None):
        import hashlib
        import os
        from app import radius as R
        secret = secret or self.secret
        ra = os.urandom(16)
        attrs = [R.attr(R.USER_NAME, code), R.attr(R.NAS_IDENTIFIER, "x")] + ([R.attr(R.CALLING_STATION_ID, mac)] if mac else [])
        pw = (password if password is not None else code)
        if chap:
            ch = os.urandom(16)
            attrs += [R.attr(R.CHAP_PASSWORD, b"\x07" + hashlib.md5(b"\x07" + pw.encode() + ch).digest()),
                      R.attr(R.CHAP_CHALLENGE, ch)]
        else:
            attrs.append(R.attr(R.USER_PASSWORD, R.pap_encrypt(pw, secret, ra)))
        out = self.r.handle(R.build_request(R.ACCESS_REQUEST, 1, secret, attrs, ra), ip, "auth")
        return None if out is None else R.Packet.parse(out)

    def acct(self, ip, code, sid, status, octets, secs=60, mac=None, cls=None):
        from app import radius as R
        attrs = [R.attr(R.USER_NAME, code), R.attr(R.ACCT_SESSION_ID, sid), R.attr(R.ACCT_STATUS_TYPE, status)]
        attrs += ([R.attr(R.CALLING_STATION_ID, mac)] if mac else []) + ([R.attr(R.CLASS, cls)] if cls else [])
        attrs += [
                 R.attr(R.ACCT_INPUT_OCTETS, octets // 2), R.attr(R.ACCT_OUTPUT_OCTETS, octets - octets // 2),
                 R.attr(R.ACCT_SESSION_TIME, secs)]
        out = self.r.handle(R.build_request(R.ACCOUNTING_REQUEST, 2, self.secret, attrs), ip, "acct")
        return None if out is None else R.Packet.parse(out)

    def test_session_id_reused_after_reboot(self):
        """Le routeur redémarre et réutilise un numéro de session : la consommation va au bon ticket."""
        from app import radius as R
        a, b = self.codes[0], self.codes[1]
        self.auth("10.1.0.1", a); self.acct("10.1.0.1", a, "81e00001", R.ACCT_INTERIM, 5_000_000)
        self.auth("10.1.0.1", b); self.acct("10.1.0.1", b, "81e00001", R.ACCT_INTERIM, 1_000_000)
        used = dict(self.store.db.execute("SELECT code, bytes_used FROM tickets WHERE code IN (?,?)", (a, b)).fetchall())
        self.assertEqual(used[a], 5_000_000)
        self.assertEqual(used[b], 1_000_000)

    def test_burned_ticket_revived(self):
        from app import radius as R
        code, used = self.codes[0], self.codes[1]
        old = int(time.time()) - 7200
        self.auth("10.1.0.1", used)
        self.acct("10.1.0.1", used, "s9", R.ACCT_INTERIM, 9000)  # vraiment consommé : on n'y touche pas
        with self.store.lock:  # ancienne règle : « utilisé » puis « fini » sans aucune donnée
            self.store.db.execute("UPDATE tickets SET first_used = ?, expired_at = ? WHERE code = ?", (old, old + 60, code))
            self.store.db.execute("UPDATE tickets SET first_used = ? WHERE code = ?", (old, used))
            self.store.db.commit()
        self.assertEqual(self.r.revive_unused(), 1)
        t = self.t.find(code)[0]
        self.assertIsNone(t["first_used"]); self.assertIsNone(t["expired_at"])
        self.assertEqual(self.t.find(used)[0]["first_used"], old)
        self.assertEqual(self.auth("10.1.0.1", code).code, R.ACCESS_ACCEPT)

    def test_roaming_sales_report(self):
        from app import radius as R
        self.auth("10.1.0.1", self.codes[0])          # 1er ticket : 1re connexion sur A
        self.acct("10.1.0.1", self.codes[0], "s1", R.ACCT_START, 0)
        self.assertIsNone(self.t.find(self.codes[0])[0]["first_used"])  # 0 Ko : pas encore vendu
        self.acct("10.1.0.1", self.codes[0], "s1", R.ACCT_INTERIM, 5000)
        time.sleep(0.01)
        self.auth("41.0.0.9", self.codes[1])          # 2e ticket : 1re connexion sur B
        self.acct("41.0.0.9", self.codes[1], "s2", R.ACCT_START, 0)
        self.acct("41.0.0.9", self.codes[1], "s2", R.ACCT_INTERIM, 5000)
        self.store.db.execute("CREATE TABLE IF NOT EXISTS points_vente (id INTEGER PRIMARY KEY, name TEXT)")
        now = int(time.time())
        rep = self.t.report(now - 3600, now + 3600)
        self.assertEqual(rep["totals"]["amount"], 200)
        self.assertEqual(rep["by_zone_price"], [])     # Roaming compté à part
        g = rep["by_roaming"][0]
        self.assertEqual((g["name"], g["tickets"], g["amount"]), ("Réseau ADER", 2, 200))
        self.assertEqual(g["lines"][0]["price"], 100)
        # détail par point de vente (sans point de vente nommé : le nom du routeur du lot)
        self.assertEqual(sum(p["tickets"] for p in g["pos"]), 2)
        self.assertTrue(all(p["lines"] for p in g["pos"]))

    def test_auto_setup_on_router(self):
        """Le routeur est réglé tout seul par l'API (RADIUS + profil hotspot), sans coller de script."""
        calls = []
        class Api:
            def query(self, cmd, *w):
                calls.append((cmd,) + w)
                return ([{".id": "*1", "name": "hsprof1", "login-by": "cookie,http-chap,https,http-pap,mac-cookie"}]
                        if cmd == "/ip/hotspot/profile/print" else [])
        z = self.r._zone("a")
        ok, msg = self.r.apply_zone(z, Api())
        self.assertFalse(ok)  # pas de tunnel dans ce test
        self.r.wg_conf = lambda: {"server": "10.66.0.1", "ovpn_server": "10.67.0.1"}
        z["router"]["tunnel"] = "wg"
        self.r.ensure(z, Api())
        self.assertTrue(self.r.setup["a"]["ok"])
        add = next(c for c in calls if c[0] == "/radius/add")
        self.assertIn("=address=10.66.0.1", add)
        self.assertIn(f"=secret={self.secret.decode()}", add)
        self.assertTrue(any(c[0] == "/ip/hotspot/profile/set" and "=use-radius=yes" in c for c in calls))
        # l'onglet Login n'est jamais modifié
        self.assertFalse(any(c[0] == "/ip/hotspot/profile/set" and any(w.startswith("=login-by") for w in c) for c in calls))
        n = len(calls)
        self.r.ensure(z, Api())  # déjà fait : rien de plus
        self.assertEqual(len(calls), n)
        st = self.r.groups()[0]["zones"]
        self.assertTrue(next(x for x in st if x["id"] == "a")["setup_ok"])

    def test_shared_with_other_radius(self):
        """Un autre système de tickets sur le routeur : ADER passe en premier et se tait pour les codes inconnus."""
        from app import radius as R
        from app.routeros import RouterOSError
        calls = []

        class Api:
            """Faux routeur qui garde l'ordre des entrées RADIUS."""
            def __init__(self, move=True, place=True, show_secret=False):
                self.move, self.place = move, place
                self.n = 10
                self.radius = [{".id": "*5", "address": "148.251.44.3", "service": "hotspot", "secret": "s3" if show_secret else ""}]

            def query(self, cmd, *w):
                calls.append((cmd,) + w)
                kv = dict(x[1:].split("=", 1) for x in w if x.startswith("="))
                if cmd == "/radius/print":
                    flt = dict(x[1:].split("=", 1) for x in w if x.startswith("?"))
                    return [dict(e) for e in self.radius if all(e.get(k) == v for k, v in flt.items())]
                if cmd == "/radius/add":
                    if "place-before" in kv and not self.place:
                        raise RouterOSError("unknown parameter place-before")
                    self.n += 1
                    e = {k: v for k, v in kv.items() if k != "place-before"}
                    e[".id"] = f"*{self.n}"
                    i = next((i for i, x in enumerate(self.radius) if x[".id"] == kv.get("place-before")), len(self.radius))
                    self.radius.insert(i, e)
                if cmd == "/radius/remove":
                    self.radius = [e for e in self.radius if e[".id"] != kv[".id"]]
                if cmd == "/radius/move":
                    if not self.move:
                        raise RouterOSError("no such command")
                    e = next(x for x in self.radius if x[".id"] == kv["numbers"])
                    self.radius.remove(e)
                    i = next(i for i, x in enumerate(self.radius) if x[".id"] == kv["destination"])
                    self.radius.insert(i, e)
                return []

            def order(self):
                return [e.get("comment") or e["address"] for e in self.radius]

        self.r.wg_conf = lambda: {"server": "10.66.0.1"}
        z = self.r._zone("a"); z["router"]["tunnel"] = "wg"
        api = Api()
        ok, msg = self.r.apply_zone(z, api)
        self.assertTrue(ok, msg)
        self.assertEqual(api.order(), ["ADER Roaming", "148.251.44.3"])
        # « move » refusé : notre entrée est recréée juste avant l'autre, l'autre ne bouge pas
        api = Api(move=False)
        ok, msg = self.r.apply_zone(z, api)
        self.assertTrue(ok, msg)
        self.assertEqual(api.order(), ["ADER Roaming", "148.251.44.3"])
        self.assertEqual(api.radius[1][".id"], "*5")
        # ni move ni place-before, mot de passe de l'autre caché : on ne touche pas à l'autre, on le signale
        api = Api(move=False, place=False)
        ok, msg = self.r.apply_zone(z, api)
        self.assertFalse(ok)
        self.assertEqual(api.order(), ["148.251.44.3", "ADER Roaming"])
        # ... mot de passe lisible : copie identique de l'autre après la nôtre
        api = Api(move=False, place=False, show_secret=True)
        ok, msg = self.r.apply_zone(z, api)
        self.assertTrue(ok, msg)
        self.assertEqual(api.order(), ["ADER Roaming", "148.251.44.3"])
        self.assertEqual(api.radius[1]["secret"], "s3")
        self.r.shared["a"] = True
        self.assertIsNone(self.auth("10.1.0.1", "99999999"))           # pas à nous : silence
        self.assertEqual(self.auth("10.1.0.1", self.codes[0]).code, R.ACCESS_ACCEPT)  # nos codes marchent
        self.r.shared["a"] = False
        self.assertEqual(self.auth("10.1.0.1", "99999999").code, R.ACCESS_REJECT)    # routeur seul : refus clair

    def test_batch_not_on_router_and_flagged(self):
        self.assertEqual(self.batch["roaming_id"], self.g["id"])
        self.assertEqual(self.batch["roaming_name"], "Réseau ADER")
        self.assertEqual(len(self.codes), 2)
        from app.tickets import TicketError
        with self.assertRaises(TicketError):  # routeur hors réseau
            self.t.create_batch({"zone_id": "c", "count": 1, "roaming": True})

    def test_accept_on_both_routers_and_shared_counting(self):
        from app import radius as R
        code = self.codes[0]
        p = self.auth("10.1.0.1", code)  # routeur A
        self.assertEqual(p.code, R.ACCESS_ACCEPT)
        self.assertTrue(0 < p.int(R.SESSION_TIMEOUT) <= 3600)
        vs = [v for t, v in p.attrs if t == R.VENDOR_SPECIFIC]
        self.assertTrue(any(v[4] == R.MT_TOTAL_LIMIT and int.from_bytes(v[6:10], "big") == 1024 * 1024 for v in vs))
        self.assertTrue(any(v[4] == R.MT_RATE_LIMIT and v[6:] == b"1M/2M" for v in vs))
        self.assertIsNone(self.t.find(code)[0]["first_used"])  # accepté, mais la validité ne part qu'avec les données
        # 700 Ko consommés sur A, session terminée
        self.assertEqual(self.acct("10.1.0.1", code, "s1", R.ACCT_START, 0).code, R.ACCOUNTING_RESPONSE)
        self.acct("10.1.0.1", code, "s1", R.ACCT_STOP, 700 * 1024)
        # sur B (reconnu par sa dernière adresse publique) : il ne reste que 324 Ko
        p = self.auth("41.0.0.9", code, chap=True)
        self.assertEqual(p.code, R.ACCESS_ACCEPT)
        vs = [v for t, v in p.attrs if t == R.VENDOR_SPECIFIC]
        self.assertTrue(any(v[4] == R.MT_TOTAL_LIMIT and int.from_bytes(v[6:10], "big") == 324 * 1024 for v in vs))
        # un 2e appareil pendant que le 1er est connecté : refusé (1 appareil par ticket)
        self.acct("41.0.0.9", code, "s2", R.ACCT_START, 0)
        p = self.auth("10.1.0.1", code)
        self.assertEqual(p.code, R.ACCESS_REJECT)
        self.assertIn(b"autre routeur", p.get(R.REPLY_MESSAGE))
        # données épuisées pendant qu'il est connecté sur B
        self.acct("41.0.0.9", code, "s2", R.ACCT_INTERIM, 400 * 1024)
        p = self.auth("10.2.0.1", code)
        self.assertEqual(p.code, R.ACCESS_REJECT)
        self.assertIn(b"epuisees", p.get(R.REPLY_MESSAGE))
        self.assertIsNotNone(self.t.find(code)[0]["expired_at"])   # fermé pour tout le réseau
        time.sleep(0.3)
        # coupé là où il est connecté (B) ; sur A il n'est plus connecté : aucun appel inutile au routeur
        self.assertEqual(sorted(self.kicked), [("b", code)])

    def test_no_simultaneous_use_on_two_routers(self):
        from app import radius as R
        code = self.codes[1]
        self.assertEqual(self.auth("10.1.0.1", code).code, R.ACCESS_ACCEPT)        # connecté sur A
        p = self.auth("41.0.0.9", code)                                            # aussitôt sur B : refusé,
        self.assertEqual(p.code, R.ACCESS_REJECT)                                  # même avant que A confirme
        self.assertIn(b"autre routeur", p.get(R.REPLY_MESSAGE))
        self.acct("10.1.0.1", code, "sA", R.ACCT_START, 0)
        self.assertEqual(self.auth("41.0.0.9", code).code, R.ACCESS_REJECT)
        self.acct("10.1.0.1", code, "sA", R.ACCT_STOP, 1000)                       # déconnecté de A
        self.assertEqual(self.auth("41.0.0.9", code).code, R.ACCESS_ACCEPT)        # maintenant possible sur B

    def test_seamless_roaming_by_mac(self):
        """Le téléphone connecté sur A passe sur B : B le connecte tout seul, A est coupé, la conso continue."""
        from app import radius as R
        code, phone, other = self.codes[0], "AA:BB:CC:11:22:33", "DE:AD:BE:EF:00:01"
        p = self.auth("10.1.0.1", code, mac=phone)                              # code tapé sur A
        self.assertEqual(p.code, R.ACCESS_ACCEPT)
        self.assertEqual(p.get(R.CLASS), b"AL:" + code.encode())
        self.acct("10.1.0.1", code, "sA", R.ACCT_START, 0, mac=phone)
        self.acct("10.1.0.1", code, "sA", R.ACCT_INTERIM, 300 * 1024, mac=phone)
        # il arrive sur B : le routeur essaie l'adresse MAC, sans page de connexion
        p = self.auth("41.0.0.9", phone, password=phone, mac=phone)
        self.assertEqual(p.code, R.ACCESS_ACCEPT)
        vs = [v for t, v in p.attrs if t == R.VENDOR_SPECIFIC]
        self.assertTrue(any(v[4] == R.MT_TOTAL_LIMIT and int.from_bytes(v[6:10], "big") == 724 * 1024 for v in vs))
        time.sleep(0.3)
        self.assertIn(("a", code), self.kicked)                                  # ancienne connexion fermée sur A
        # la consommation sur B (nom = MAC, Class = code) s'ajoute au même ticket
        self.acct("41.0.0.9", phone, "sB", R.ACCT_START, 0, mac=phone, cls="AL:" + code)
        self.acct("41.0.0.9", phone, "sB", R.ACCT_INTERIM, 200 * 1024, mac=phone, cls="AL:" + code)
        self.assertEqual(self.t.find(code)[0]["batch"]["id"], self.batch["id"])
        used = self.store.db.execute("SELECT bytes_used FROM tickets WHERE code = ?", (code,)).fetchone()[0]
        self.assertEqual(used, 500 * 1024)
        # un autre téléphone inconnu : pas de connexion automatique
        self.assertEqual(self.auth("41.0.0.9", other, password=other, mac=other).code, R.ACCESS_REJECT)
        # un autre téléphone avec le même code pendant ce temps : refusé
        self.assertEqual(self.auth("10.1.0.1", code, mac=other).code, R.ACCESS_REJECT)

    def test_rejections(self):
        from app import radius as R
        code = self.codes[1]
        self.assertEqual(self.auth("10.1.0.1", code, password="faux").code, R.ACCESS_REJECT)
        self.assertEqual(self.auth("10.1.0.1", "99999999").code, R.ACCESS_REJECT)
        self.assertIsNone(self.auth("10.3.0.1", code))         # routeur hors réseau : ignoré
        self.assertIsNone(self.auth("10.1.0.1", code, secret=b"mauvais"))  # mauvais secret : ignoré
        # validité dépassée
        self.store.db.execute("UPDATE tickets SET first_used = ? WHERE code = ?", (int(time.time()) - 4000, code))
        self.store.db.commit()
        p = self.auth("10.1.0.1", code)
        self.assertEqual(p.code, R.ACCESS_REJECT)
        self.assertIsNotNone(self.t.find(code)[0]["expired_at"])

    def test_udp_server_and_script(self):
        from app import radius as R
        self.config["zones"][0]["router"]["host"] = "127.0.0.1"
        self.r.start("127.0.0.1")
        port = self.r.listening["auth"]
        import os
        ra = os.urandom(16)
        req = R.build_request(R.ACCESS_REQUEST, 9, self.secret, [R.attr(R.USER_NAME, self.codes[0]),
                              R.attr(R.USER_PASSWORD, R.pap_encrypt(self.codes[0], self.secret, ra))], ra)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(3)
        s.sendto(req, ("127.0.0.1", port))
        data, _ = s.recvfrom(4096)
        p = R.Packet.parse(data)
        self.assertEqual((p.code, p.ident), (R.ACCESS_ACCEPT, 9))
        # la réponse est bien signée avec le secret
        import hashlib
        self.assertEqual(p.authenticator, hashlib.md5(data[:4] + ra + data[20:] + self.secret).digest())
        resp = R.Packet.parse(data)
        resp.raw = data[:4] + ra + data[20:]  # le Message-Authenticator de la réponse se calcule avec l'authentificateur de la demande
        self.assertTrue(R.check_message_authenticator(resp, self.secret))
        lines = "\n".join(self.r.script_lines(self.r.group(self.g["id"]), "5.6.7.8"))
        self.assertIn(':local rs "5.6.7.8"; /radius add service=hotspot address=$rs secret="%s"' % self.secret.decode(), lines)
        self.assertIn('= "6") do={ :set rs "10.67.0.1" }', "\n".join(self.r.script_lines(self.r.group(self.g["id"]), "10.66.0.1", "10.67.0.1")))
        self.assertIn("use-radius=yes", lines)


class TunnelTests(unittest.TestCase):
    """Tunnel WireGuard : le routeur envoie sa clé, ADER LINK passe par le tunnel."""
    def test_tunnel_flow(self):
        import tempfile
        from pathlib import Path
        from app.mikrotik import install_script
        from app.routers import RouterError, Routers
        pub = "A" * 43 + "="
        cfg = {"zones": [{"id": "z1", "name": "Zone 1", "router": {"host": "10.10.2.1", "username": "aderlink", "password": "p"}},
                         {"id": "z2", "name": "Zone 2", "router": {"host": "", "username": "aderlink", "password": "p"}}],
               "wireguard": {"enabled": True, "endpoint": "169.58.168.195", "port": 51820, "pubkey": "B" * 43 + "=",
                             "server": "10.66.0.1", "net": "10.66.0"}}
        r = Routers(cfg, Store(":memory:"), None)
        r.wg_file = Path(tempfile.mkdtemp()) / "wg-peers.conf"
        z1 = cfg["zones"][0]
        r.ensure_token(z1)
        s = r.install_script(z1, "169.58.168.195", [])
        self.assertIn("address=10.66.0.1/32", s)              # l'API n'accepte que le serveur, par le tunnel
        self.assertIn("endpoint-address=169.58.168.195", s)
        self.assertIn("10.66.0.10/24", s)
        self.assertIn("/install/%s/wg" % z1["install_token"], s)
        self.assertIn(':if ([:pick [/system resource get version] 0 1] = "7")', s)
        self.assertIn("address=10.66.0.1/32,10.67.0.1/32", s)  # RouterOS 6 : par OpenVPN
        self.assertIn('ovpn-client add name=\\"ovpn-aderlink\\" connect-to=169.58.168.195 port=1194', s)
        self.assertIn('user=\\"al10\\"', s)
        self.assertIn("/install/%s/ovpn" % z1["install_token"], s)
        users = (r.wg_file.with_name("ovpn-users.conf")).read_text()
        self.assertRegex(users, r"^al10 [0-9a-f]{24} 10\.67\.0\.10\n$")
        import re as _re, subprocess
        line = users.strip()
        self.assertTrue(_re.fullmatch(r"al[0-9]{1,3} [A-Za-z0-9]{8,64} 10\.67\.0\.[0-9]{1,3}", line))  # filtre de l'aide système
        self.assertEqual(r.tunnel_ip(cfg["zones"][1]), "10.66.0.11")
        with self.assertRaises(RouterError):
            r.tunnel_up(z1, "PostUp = rm -rf /")
        # la clé arrive par l'URL : « + » devient une espace, on le remet
        self.assertEqual(r.tunnel_up(z1, ("A" * 20 + "+" + "A" * 22 + "=").replace("+", " ")), "10.66.0.10")
        self.assertEqual(z1["router"]["host"], "10.66.0.10")
        self.assertFalse(z1["router"]["auto_host"])
        self.assertIn("AllowedIPs = 10.66.0.10/32", r.wg_file.read_text())
        self.assertIn("PublicKey = " + "A" * 20 + "+", r.wg_file.read_text())
        # RouterOS 6 : le routeur signale son tunnel OpenVPN
        z2 = cfg["zones"][1]
        r.ensure_token(z2)
        r.install_script(z2, "169.58.168.195", [])
        self.assertEqual(r.ovpn_up(z2), "10.67.0.11")
        self.assertEqual(z2["router"]["tunnel"], "ovpn")
        self.assertIn("al11 ", r.wg_file.with_name("ovpn-users.conf").read_text())
        # accès à distance : Winbox / WebFig par le serveur
        self.assertEqual(r.remote(z1), {"winbox": "169.58.168.195:50010", "webfig": "http://169.58.168.195:52010",
                                        "tunnel": "10.66.0.10", "kind": "WireGuard"})
        fw = r.wg_file.with_name("forwards.conf").read_text()
        self.assertIn("50010 10.66.0.10 8291\n", fw)
        self.assertIn("52011 10.67.0.11 80\n", fw)
        self.assertEqual(r.remote(z2)["kind"], "OpenVPN")
        # appareil derrière le routeur (antenne) : redirection serveur -> routeur
        r.demo = True
        res = r.add_device("z1", {"name": "Antenne Grandstream", "ip": "192.168.88.20", "proto": "https"})
        self.assertEqual(res["devices"][0]["public"], "https://169.58.168.195:53001")
        self.assertEqual(res["devices"][0]["port"], 443)
        self.assertIn("53001 10.66.0.10 53001\n", r.wg_file.with_name("forwards.conf").read_text())
        with self.assertRaises(RouterError):
            r.add_device("z1", {"name": "X", "ip": "8.8.8.8"})
        r.remove_device("z1", 1)
        self.assertNotIn("53001", r.wg_file.with_name("forwards.conf").read_text())
        r.demo = False
        # le signal toutes les 5 min ne remplace plus l'adresse du tunnel
        r.installed(z1, "41.0.0.5")
        self.assertEqual(z1["router"]["host"], "10.66.0.10")
        # sans tunnel configuré : script inchangé
        s2 = install_script("Z", "p", "192.168.1.5", 8728, "http://x/ok", [])
        self.assertNotIn("wireguard", s2)
        self.assertIn("address=192.168.1.5/32", s2)


class GuardTests(unittest.TestCase):
    """Sécurité : alertes (avec délai anti-micro-coupure), résumé, sauvegardes gardées 14 jours."""
    def test_alerts_and_backups(self):
        import tempfile
        from app.guard import Guard, GuardError
        cfg = {"zones": [{"id": "z1", "name": "Zone A"}], "telegram": {"token": "x", "chat_id": 1}}
        store = Store(":memory:")
        tmp = tempfile.mkdtemp()
        g = Guard(cfg, store, tmp)
        sent = []
        g.send = lambda text: sent.append(text) or True
        t0 = int(time.time()) - 50000
        g.last_event = t0 - 1
        store.add_event(t0, "z1", "offline", "Zone A hors ligne")
        g.check_events(t0 + 6 * 3600)
        self.assertEqual(sent, [])                       # coupure de 6 h : pas encore d'alerte
        g.check_events(t0 + 12 * 3600)
        self.assertIn("Zone A</b> est hors ligne", sent[-1])
        store.add_event(t0 + 43300, "z1", "online", "Zone A de nouveau en ligne")
        g.check_events(t0 + 43310)
        self.assertIn("de nouveau en ligne", sent[-1])
        # coupure de 1 min : aucune alerte
        n = len(sent)
        store.add_event(t0 + 43400, "z1", "offline", "x")
        store.add_event(t0 + 43450, "z1", "online", "x")
        g.check_events(t0 + 43600)
        self.assertEqual(len(sent), n)
        # sauvegardes : 14 gardées
        from pathlib import Path
        d = Path(tmp) / "backups"
        d.mkdir()
        for i in range(20):
            (d / f"aderlink-auto-2026-01-{i + 1:02d}.zip").write_bytes(b"x")
        r = g.backup_now(send=False)
        self.assertEqual(len(g.backups()), 14)
        self.assertTrue(g.backup_path(r["name"]))
        self.assertIsNone(g.backup_path("../config.json"))
        import zipfile
        with zipfile.ZipFile(g.backup_path(r["name"])) as zf:
            self.assertEqual(set(zf.namelist()), {"config.json", "aderlink.db", "LISEZMOI.txt"})
        with self.assertRaises(GuardError):
            g.set_token("pas un jeton")


class TelegramBackupTest(unittest.TestCase):
    """Sauvegarde de la nuit : copiée sans bloquer la base, plus compressée pour Telegram, renvoyée sans être refaite."""

    def test_backup_light_split_resend(self):
        import tempfile, zipfile, io
        from pathlib import Path
        from app import guard as G
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(str(Path(tmp) / "a.db"))
            with store.lock:
                store.db.execute("CREATE TABLE IF NOT EXISTS t (x TEXT)")
                store.db.executemany("INSERT INTO t VALUES (?)", [("ticket %d " % i * 20,) for i in range(20000)])
                store.db.commit()
            cfg = {"admin": {"password_hash": "h"}, "secret_key": "s", "telegram": {"token": "1:x", "chat_id": "42"}}
            g = G.Guard(cfg, store, data_dir=tmp)
            calls = []
            g._api = lambda m, data=None, files=None, timeout=20: calls.append((data["caption"], files["document"][0], len(files["document"][1])))
            # la base n'est pas bloquée pendant la copie : la sauvegarde se fait même si l'application tient la base
            import threading
            (Path(tmp) / "backups").mkdir()
            old_part = G.TG_PART
            G.TG_PART = 10_000  # petit seuil : force la version allégée puis le découpage
            out = {}
            with store.lock:
                th = threading.Thread(target=lambda: out.update(r=g.backup_now()))
                th.start()
                th.join(30)
            self.assertFalse(th.is_alive())
            r = out["r"]
            self.assertTrue(r["telegram"])
            self.assertGreater(len(calls), 1)  # en plusieurs parties
            self.assertTrue(all(n <= 10_000 for _, _, n in calls))
            self.assertIn("partie 1/", calls[0][0])
            self.assertTrue(calls[0][1].endswith(".zip.001"))
            # les parties remises bout à bout = une sauvegarde valide (base compressée LZMA)
            doc = (Path(tmp) / "backups" / f"aderlink-tg-{g.today()}.zip").read_bytes()
            with zipfile.ZipFile(io.BytesIO(doc)) as zf:
                self.assertEqual(zf.getinfo("aderlink.db").compress_type, zipfile.ZIP_LZMA)
                self.assertEqual(zf.read("aderlink.db")[:16], b"SQLite format 3\x00")
            # nouvel essai : le même fichier, sans refaire la sauvegarde
            n, calls[:] = len(calls), []
            import os
            os.remove(Path(tmp) / "a.db")  # si la sauvegarde était refaite, elle échouerait
            try:
                self.assertTrue(g.resend_backup(g.today()))
            finally:
                G.TG_PART = old_part
            self.assertEqual(len(calls), n)


class RecoverUsedTest(unittest.TestCase):
    """Rattrapage des ventes : tickets utilisés pendant une panne d'ADER LINK, comptés au bon moment."""

    def test_recover_from_router_schedulers(self):
        import calendar
        from app.tickets import Tickets, _router_time
        store = Store(":memory:")
        t = Tickets({"zones": [{"id": "z1", "name": "Zone"}]}, store)
        now = calendar.timegm((2026, 11, 12, 10, 20, 0, 0, 0, 0))  # 11:20 au Niger (UTC+1)
        with store.lock:
            store.db.execute("INSERT INTO batches (id, zone_id, created_at, count, profile, price, uptime_s, data_mb, validity_s, removed) "
                             "VALUES (1, 'z1', ?, 3, 'p', 100, 0, 0, 86400, 0)", (now - 5 * 86400,))
            for c in ("1111", "2222", "3333"):
                store.db.execute("INSERT INTO tickets (code, zone_id, batch_id, removed) VALUES (?, 'z1', 1, 0)", (c,))
            store.db.commit()

        class Api:
            def query(self, cmd, *a):
                if cmd == "/system/clock/print":
                    return [{"date": "nov/12/2026", "time": "11:20:00"}]
                if cmd == "/system/scheduler/print":
                    return [{"name": "AL-EXP-1111", "start-date": "nov/12/2026", "start-time": "08:15:00", "comment": ""},
                            {"name": "AL-EXP-2222", "start-date": "2026-11-11", "start-time": "21:00:00",
                             "comment": "ADER LINK : a supprimer"},
                            {"name": "ADER LINK", "start-date": "nov/01/2026", "start-time": "startup"}]
                return []
        t._recovered_at["z1"] = 0  # rattrapage dû (en vrai : quelques minutes après le démarrage)
        self.assertEqual(t.recover_used({"id": "z1"}, Api(), now), 2)
        got = {c: (fu, ex) for c, fu, ex in store.db.execute("SELECT code, first_used, expired_at FROM tickets")}
        self.assertEqual(got["1111"][0], calendar.timegm((2026, 11, 12, 7, 15, 0, 0, 0, 0)))  # 8 h 15 heure du Niger
        self.assertIsNone(got["1111"][1])
        self.assertEqual(got["2222"][0], calendar.timegm((2026, 11, 10, 20, 0, 0, 0, 0, 0)))  # fin le 11 à 21 h - 24 h
        self.assertIsNotNone(got["2222"][1])  # déjà fini sur le routeur : marqué fini aussi
        self.assertIsNone(got["3333"][0])     # jamais utilisé : pas compté
        self.assertEqual(t.recover_used({"id": "z1"}, Api(), now + 60), 0)  # pas avant 30 minutes
        self.assertEqual(_router_time("2026-11-12", "08:15:00"), _router_time("nov/12/2026", "08:15:00"))


class OldSystemImportTest(unittest.TestCase):
    """Tickets créés avec l'ancien système (Mikhmon, Winbox) : comptés dans les rapports sans double compte."""

    def test_import_old_profile_tickets(self):
        import calendar
        from app.tickets import Tickets
        store = Store(":memory:")
        enabled = calendar.timegm((2026, 11, 16, 13, 0, 0, 0, 0, 0))  # profil géré par ADER LINK depuis 14 h (Niger)
        zone = {"id": "z1", "name": "Zone", "old_profiles": {"1JOUR": {"validity_s": 86400, "price": 100, "pos_id": None,
                                                                         "enabled_at": enabled}}}
        t = Tickets({"zones": [zone]}, store)
        users = [{"name": "111111", "uptime": "0s"},                       # neuf
                 {"name": "222222", "uptime": "3h10m", "bytes-in": "500"},  # vendu AVANT par l'ancien système
                 {"name": "333333", "uptime": "20m", "bytes-in": "900"}]     # créé et vendu APRÈS (tâche AL-EXP récente)
        scripted = []

        class Api:
            def query(self, cmd, *a):
                if cmd == "/system/clock/print":
                    return [{"date": "nov/16/2026", "time": "15:00:00"}]
                if cmd == "/system/scheduler/print":
                    return [{"name": "AL-EXP-222222", "start-date": "nov/15/2026", "start-time": "09:00:00"},
                            {"name": "AL-EXP-333333", "start-date": "nov/16/2026", "start-time": "14:30:00"}]
                if cmd == "/ip/hotspot/user/profile/print":
                    return [{".id": "*1", "name": "1JOUR", "on-login": ":put mikhmon"}]
                if cmd == "/ip/hotspot/user/profile/set":
                    scripted.append(a)
                    return []
                if cmd == "/ip/hotspot/user/print":
                    return users
                return []
        now = calendar.timegm((2026, 11, 16, 14, 0, 0, 0, 0, 0))
        self.assertEqual(t.import_old(zone, Api(), now), 2)
        codes = {c for (c,) in store.db.execute("SELECT code FROM tickets")}
        self.assertEqual(codes, {"111111", "333333"})
        self.assertEqual([c for (c,) in store.db.execute("SELECT code FROM old_skip")], ["222222"])
        self.assertTrue(scripted)  # script de l'ancien système remplacé par la validité ADER LINK
        b = store.db.execute("SELECT count, price, profile, created_by FROM batches").fetchone()
        self.assertEqual(b, (2, 100, "1JOUR", "ancien système"))
        # nouveau ticket créé dans l'ancien système : pris au tour suivant, les autres pas en double
        users.append({"name": "444444", "uptime": "0s"})
        t._imported_at["z1"] = 0
        self.assertEqual(t.import_old(zone, Api(), now + 1000), 1)
        self.assertEqual(store.db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0], 3)
        # le ticket vendu après est compté à son heure de 1re connexion (14 h 30, Niger)
        t._recovered_at["z1"] = 0
        t.recover_used(zone, Api(), now)  # même heure que l'horloge du faux routeur
        fu = store.db.execute("SELECT first_used FROM tickets WHERE code = '333333'").fetchone()[0]
        self.assertEqual(fu, calendar.timegm((2026, 11, 16, 13, 30, 0, 0, 0, 0)))
        self.assertIsNone(store.db.execute("SELECT first_used FROM tickets WHERE code = '111111'").fetchone()[0])
