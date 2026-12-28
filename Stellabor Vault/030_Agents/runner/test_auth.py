"""Login and schedule API tests: starts a real server on temporary folders (STELLABOR_AUTH_DIR) and checks it over HTTP.
Run: py -m unittest test_auth   (never touches your real password or events)"""
import os as _os; _os.environ["STELLABOR_NO_CONNECTOR"] = "1"   # tests never call the real Google connector (claude)
import http.client, json, os, pathlib, tempfile, threading, unittest, http.server

TMP = tempfile.mkdtemp(prefix="stellabor_auth_test_")
os.environ["STELLABOR_AUTH_DIR"] = TMP
import auth  # noqa: E402  (import after the environment variable)
import stellabor_sched  # noqa: E402
import server  # noqa: E402

stellabor_sched.STORE = pathlib.Path(TMP) / "_stellabor_events.json"
stellabor_sched.MAPPING = pathlib.Path(TMP) / "_map.md"
stellabor_sched.TOKEN = pathlib.Path(TMP) / ".google_token.json"
stellabor_sched.CLIENT = pathlib.Path(TMP) / ".google_client.json"
stellabor_sched.CACHE = pathlib.Path(TMP) / "_google_cache.json"
TEST_PW = "test-only-pw-1234"     # used only in this test (hashed in a temporary folder)


class AuthUnit(unittest.TestCase):
    def setUp(self):
        for f in (auth.AUTH_FILE, auth.SESS_FILE):
            if f.exists(): f.unlink()
        auth._fails.clear()

    def test_hash_only(self):
        auth.set_password(TEST_PW)
        raw = auth.AUTH_FILE.read_text(encoding="utf-8")
        self.assertNotIn(TEST_PW, raw)
        self.assertTrue(auth.verify_password(TEST_PW))
        self.assertFalse(auth.verify_password(TEST_PW + "x"))

    def test_min_length(self):
        with self.assertRaises(auth.AuthError):
            auth.set_password("short")

    def test_session_roundtrip_and_logout(self):
        auth.set_password(TEST_PW)
        tok, ttl = auth.login(TEST_PW, "1.1.1.1", True)
        self.assertTrue(auth.check_session(tok))
        self.assertNotIn(tok, auth.SESS_FILE.read_text(encoding="utf-8"))   # the token itself is not stored
        auth.logout(tok)
        self.assertFalse(auth.check_session(tok))

    def test_password_change_logs_out_all(self):
        auth.set_password(TEST_PW)
        tok, _ = auth.login(TEST_PW, "1.1.1.1", False)
        auth.set_password(TEST_PW + "-new")
        self.assertFalse(auth.check_session(tok))

    def test_lockout_after_failures(self):
        auth.set_password(TEST_PW)
        for _ in range(5):
            with self.assertRaises(auth.AuthError):
                auth.login("wrong-password", "2.2.2.2", False)
        with self.assertRaises(auth.AuthError) as cm:
            auth.login(TEST_PW, "2.2.2.2", False)       # even the right password is refused while locked
        self.assertIn("Too many", str(cm.exception))


class AuthHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_port

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        for f in (auth.AUTH_FILE, auth.SESS_FILE, stellabor_sched.STORE):
            if f.exists(): f.unlink()
        auth._fails.clear()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": "127.0.0.1:%d" % self.port}
        if body is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse(); data = r.read(); c.close()
        return r, data

    def login_cookie(self):
        auth.set_password(TEST_PW)
        r, _ = self.req("POST", "/session/login", {"password": TEST_PW, "remember": True})
        self.assertEqual(r.status, 200)
        sc = r.getheader("Set-Cookie")
        self.assertIn("HttpOnly", sc); self.assertIn("SameSite=Strict", sc); self.assertIn("Max-Age", sc)
        return sc.split(";")[0]

    def test_unauthenticated_blocked(self):
        r, _ = self.req("GET", "/state")
        self.assertEqual(r.status, 401)
        r, _ = self.req("GET", "/", headers={"Accept": "text/html"})
        self.assertEqual(r.status, 302); self.assertEqual(r.getheader("Location"), "/login")
        r, _ = self.req("GET", "/api/sched")
        self.assertEqual(r.status, 401)
        r, _ = self.req("POST", "/api/sched/save", {"title": "x", "date": "2026-10-22"})
        self.assertEqual(r.status, 401)

    def test_public_pages(self):
        r, d = self.req("GET", "/login")
        self.assertEqual(r.status, 200); self.assertIn(b"Stellabor", d)
        r, d = self.req("GET", "/session/me")
        self.assertEqual(json.loads(d)["authed"], False)

    def test_no_wildcard_cors(self):
        cookie = self.login_cookie()
        r, _ = self.req("GET", "/state", headers={"Cookie": cookie})
        self.assertEqual(r.status, 200)
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))

    def test_first_setup_only_once(self):
        r, _ = self.req("POST", "/session/setup", {"password": TEST_PW, "remember": False})
        self.assertEqual(r.status, 200)
        r, _ = self.req("POST", "/session/setup", {"password": "another-pass-999"})
        self.assertEqual(r.status, 409)
        self.assertTrue(auth.verify_password(TEST_PW))

    def test_setup_rejects_cross_origin(self):
        r, _ = self.req("POST", "/session/setup", {"password": TEST_PW}, headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status, 403)
        self.assertFalse(auth.has_password())

    def test_wrong_password(self):
        auth.set_password(TEST_PW)
        r, _ = self.req("POST", "/session/login", {"password": "nope-nope-nope"})
        self.assertEqual(r.status, 401)

    def test_service_token(self):
        r, _ = self.req("GET", "/state", headers={"X-Stellabor-Token": auth.service_token()})
        self.assertEqual(r.status, 200)
        r, _ = self.req("GET", "/state", headers={"X-Stellabor-Token": "wrong"})
        self.assertEqual(r.status, 401)

    def test_logout(self):
        cookie = self.login_cookie()
        r, _ = self.req("POST", "/session/logout", {}, headers={"Cookie": cookie})
        self.assertEqual(r.status, 200)
        r, _ = self.req("GET", "/state", headers={"Cookie": cookie})
        self.assertEqual(r.status, 401)

    def test_sched_crud(self):
        cookie = self.login_cookie()
        r, d = self.req("POST", "/api/sched/save", {"title": "Interview", "date": "2026-11-03", "start": "14:00", "end": "15:00", "push": False},
                        headers={"Cookie": cookie})
        self.assertEqual(r.status, 200, d); item = json.loads(d)
        self.assertTrue(item["id"].startswith("s"))
        r, d = self.req("GET", "/api/sched?from=2026-11-01&to=2026-11-30", headers={"Cookie": cookie})
        self.assertEqual([x["title"] for x in json.loads(d)["items"]], ["Interview"])
        r, d = self.req("POST", "/api/sched/save", {"id": item["id"], "title": "Interview (moved)", "date": "2026-11-04"}, headers={"Cookie": cookie})
        self.assertEqual(json.loads(d)["title"], "Interview (moved)")
        r, d = self.req("POST", "/api/sched/save", {"title": "", "date": "2026-11-04"}, headers={"Cookie": cookie})
        self.assertEqual(r.status, 400)
        r, d = self.req("POST", "/api/sched/save", {"title": "x", "date": "2026-11-04", "start": "15:00", "end": "14:00"}, headers={"Cookie": cookie})
        self.assertEqual(r.status, 400)
        r, d = self.req("POST", "/api/sched/delete", {"id": item["id"]}, headers={"Cookie": cookie})
        self.assertTrue(json.loads(d)["ok"])

    def test_push_without_google_keeps_item(self):
        cookie = self.login_cookie()
        r, d = self.req("POST", "/api/sched/save", {"title": "Event to send", "date": "2026-11-05", "push": True}, headers={"Cookie": cookie})
        res = json.loads(d)
        self.assertEqual(r.status, 200)
        self.assertIn("Could not send to Google", res["push_result"])     # before connecting it is only saved, and the failure is reported
        self.assertEqual(len(stellabor_sched.list_items()), 1)


if __name__ == "__main__":
    unittest.main()
