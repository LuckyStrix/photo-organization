"""The app's requests, made over real HTTP as the page does."""

import http.client
import json
import os
import threading
import time
from unittest import mock

from photo_organizer import app as app_module

from .helpers import LibraryTest


class AppTest(LibraryTest):
    def setUp(self):
        super().setUp()
        self.library.close()
        patch = mock.patch.dict(os.environ, PHOTO_ORGANIZER_CONFIG=str(self.root / "config"))
        patch.start()
        self.addCleanup(patch.stop)
        self.tidy = self.root / "new tidy"
        self.open_app()

    def open_app(self):
        self.app = app_module.App()
        self.addCleanup(lambda app=self.app: app.library and app.library.close())
        server, url = app_module.make_server(self.app)
        self.port, self.token = server.server_port, url.partition("#")[2]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

    def request(self, method, path, body=None, token=None, host=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        self.addCleanup(connection.close)
        connection.request(method, path, body, {"X-Token": self.token if token is None else token,
                                                "Host": host or f"127.0.0.1:{self.port}"})
        reply = connection.getresponse()
        return reply.status, reply.read()

    def call(self, name, /, **arguments):
        status, body = self.request("POST", f"/api/{name}", json.dumps(arguments))
        self.assertEqual(status, 200)
        reply = json.loads(body)
        if "error" in reply:
            raise AssertionError(reply["error"])
        return reply["result"]

    def run_job(self, name, **options):
        self.call("start", name=name, **options)
        for _ in range(400):
            job = self.call("state")["job"]
            if job["finished"]:
                self.call("clear_job")
                self.assertIsNone(job["error"])
                return job["result"]
            time.sleep(0.05)
        self.fail("the job didn't finish")

    def set_up_library(self):
        self.call("open_library", path=str(self.tidy), sources=[str(self.messy)], settings={"camera_in_names": False})
        self.run_job("scan")

    def test_from_setup_to_undo(self):
        self.add("2010-01 Trip/a.jpg", taken="2010:01:02 03:04:05")
        self.add("Tractor/b.jpg", taken="2011:01:02 03:04:05")
        self.add("mystery/c.jpg")
        before = self.snapshot()
        self.assertIsNone(self.call("state")["library"])
        self.set_up_library()
        self.assertEqual(self.call("state")["counts"]["waiting"], 1)
        [group] = self.call("questions")
        self.call("answer_dates", ids=[group["photos"][0]["id"]], text="14 June 1985")
        found = self.call("list_albums")
        self.assertEqual([a["name"] for a in found["albums"]], ["Trip"])
        tractor = next(o["path"] for o in found["others"] if o["label"] == "Tractor")
        self.call("make_album", folders=[tractor], name="Tractor", type="subject", by_year=False)
        self.assertEqual([f["path"] for f in self.call("preview")["folders"]],
                         ["1985/1985-06 June", "2010/2010-01-02 Trip", "Subjects/Tractor"])
        self.assertEqual(len(self.call("preview_folder", path="Subjects/Tractor")), 1)
        self.assertEqual(self.run_job("copy")["copied"], 3)
        self.assertTrue(self.run_job("check")["all_safe"])
        self.assertTrue(os.path.exists(self.call("save_report")["path"]))
        self.assertEqual(self.run_job("undo")["removed"], 3)
        self.assertEqual(self.snapshot(), before)

    def test_clean_up_requests(self):
        from .test_cleanup import picture
        self.add("Trip/a.jpg", picture(1, taken="2010:01:02 03:04:05", camera="PowerShot"))
        self.add("Trip/small.jpg", picture(1, size=(320, 240)))
        self.add("Trip/b.jpg", picture(2, taken="2010:01:05 03:04:05", camera="PowerShot"))
        self.add("Screenshot_1.png", picture(3, form="PNG"))
        self.set_up_library()
        self.assertEqual(self.call("state")["counts"]["cleanUp"], 2)
        self.assertEqual(self.call("keep_best_copies"), {"groups": 1})
        self.assertEqual(self.call("keep_best_copies"), {"groups": 0})
        [junk] = self.call("clean_up")["junk"]
        self.call("set_aside", ids=[p["id"] for p in junk["photos"]])
        view = self.call("clean_up")
        self.assertEqual(sorted(p["name"] for p in view["aside"]), ["Screenshot_1.png", "small.jpg"])
        self.assertEqual(self.run_job("copy")["copied"], 4)
        self.call("bring_back", ids=[p["id"] for p in view["aside"] if p["name"] == "small.jpg"])
        self.assertEqual(self.run_job("move")["moved"], 0 if self.call("state")["counts"]["waiting"] else 1)

        [camera] = self.call("list_cameras")["cameras"]
        photos = self.call("camera_photos", camera=camera["camera"])
        change = {"camera": camera["camera"], "id": photos[0]["id"], "text": "2 January 2012 3:04 am"}
        self.assertEqual(self.call("set_clock", **change)["to"], "2012-01-02 to 2012-01-05")
        self.assertEqual(self.call("list_cameras")["fixes"], [])  # that was only a preview
        self.call("set_clock", **change, save=True)
        [fix] = self.call("list_cameras")["fixes"]
        self.call("remove_clock_fix", id=fix["id"])
        for text in ("2012", "2 January 2012 25:00", "soon", "2 January 2090"):
            with self.subTest(text), self.assertRaises(AssertionError) as caught:
                self.call("set_clock", **change | {"text": text})
            self.assertNotIn("unexpected", str(caught.exception))
        status, content = self.request("GET", f"/picture?id={photos[0]['id']}&t={self.token}&big=1")
        self.assertEqual((status, content[:2]), (200, b"\xff\xd8"))

    def test_incoming_folder(self):
        self.add("a.jpg")
        incoming = self.root / "incoming"
        incoming.mkdir()
        self.set_up_library()
        self.call("set_incoming", path=str(incoming))
        self.run_job("scan")
        (incoming / "new.jpg").write_bytes(b"\xff\xd8 new")
        self.app.library.close()
        self.open_app()
        self.assertEqual(self.call("state")["incomingNew"], 1)
        self.run_job("scan")
        self.assertEqual(self.call("state")["incomingNew"], 0)

    def test_remembers_the_library(self):
        self.add("a.jpg")
        self.set_up_library()
        self.call("set_theme", theme="dark")
        self.app.library.close()
        self.open_app()
        state = self.call("state")
        self.assertEqual((state["library"], state["theme"]), (str(self.tidy), "dark"))

    def test_several_libraries(self):
        self.add("a.jpg")
        self.set_up_library()
        self.call("change_settings", settings={"layout": "year"})
        second = self.root / "second"
        other = self.root / "other photos"
        other.mkdir()
        self.call("open_library", path=str(second), sources=[str(other)])
        self.assertEqual([x["name"] for x in self.call("state")["libraries"]], ["second", "new tidy"])
        self.call("open_library", path=str(self.tidy), sources=[str(self.messy)], settings={"layout": "month"})  # through setup again
        state = self.call("state")
        self.assertEqual((state["sources"], state["settings"]["layout"], state["scanned"]), ([str(self.messy)], "year", True))

        moved = self.root / "unplugged"
        second.rename(moved)
        with self.assertRaisesRegex(AssertionError, "no tidy library"):
            self.call("open_library", path=str(second), existing=True)
        state = self.call("state")
        self.assertEqual(state["library"], str(self.tidy))  # the open one stays open
        self.assertEqual([x["found"] for x in state["libraries"]], [True, False])
        self.assertFalse(second.exists())
        self.call("forget_library", path=str(second))
        self.assertEqual(len(self.call("state")["libraries"]), 1)
        self.assertTrue(moved.exists())
        with self.assertRaisesRegex(AssertionError, "is open"):
            self.call("forget_library", path=str(self.tidy))

    def test_library_that_cannot_be_opened(self):
        self.add("a.jpg")
        self.set_up_library()
        self.app.library.close()
        self.tidy.rename(self.root / "unplugged")
        self.open_app()
        self.assertIn("no tidy library", self.call("state")["problem"])
        self.assertFalse(self.tidy.exists())

    def test_only_the_page_can_use_it(self):
        self.assertEqual(self.request("POST", "/api/state", "{}", token="wrong")[0], 403)
        self.assertEqual(self.request("POST", "/api/state", "{}", token="")[0], 403)
        self.assertEqual(self.request("POST", "/api/state", "{}", host="evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/save_config", "{}")[0], 403)
        self.assertEqual(self.request("GET", "/picture?id=1&t=wrong")[0], 403)
        for path in ("/../app.py", "/web/../../README.md", "/config.json", "//etc/passwd"):
            self.assertEqual(self.request("GET", path)[0], 404)
        for path in ("/", "/app.js", "/style.css", "/icon.svg"):
            self.assertEqual(self.request("GET", path)[0], 200)

    def test_mistakes_get_a_plain_answer(self):
        self.add("a.jpg")
        for name, arguments in [
            ("preview", {}), ("open_library", {"path": str(self.messy), "sources": [str(self.messy)]}),
            ("open_library", {"path": str(self.root), "sources": [str(self.messy)]}), ("folders", {"path": str(self.root / "no")}),
            ("read_date", {"text": "soon"}), ("read_date", {"text": "2003 to 2005"}), ("start", {"name": "nothing"}),
        ]:
            with self.subTest(name, arguments=arguments), self.assertRaises(AssertionError) as caught:
                self.call(name, **arguments)
            self.assertNotIn("unexpected", str(caught.exception))
        self.set_up_library()
        for name, arguments in [("change_settings", {"settings": {"layout": "x"}}), ("change_settings", {"settings": {"nope": True}}),
                                ("show_folder", {"path": "../.."}), ("make_album", {"folders": [], "name": " "})]:
            with self.subTest(name, arguments=arguments), self.assertRaises(AssertionError) as caught:
                self.call(name, **arguments)
            self.assertNotIn("unexpected", str(caught.exception))
        self.assertFalse((self.root / ".photo-organizer").exists())

    def test_dates_people_type(self):
        for text, shown in (("1985", "1985"), ("June 1985", "June 1985"), ("14 June 1985", "1985-06-14"), ("June 14, 1985", "1985-06-14"),
                            ("1980s", "1980s"), ("6/14/1985", "1985-06-14"), ("6/7/1985", "1985"), ("1985-06-14", "1985-06-14")):
            with self.subTest(text):
                self.assertEqual(self.call("read_date", text=text), shown)

    def test_stopping_and_being_busy(self):
        for i in range(6):
            self.add(f"{i}.jpg", taken="2010:01:02 03:04:05")
        self.set_up_library()
        waiting, real = threading.Event(), app_module.organize._copy_one

        def slow(*args):
            waiting.wait(10)
            return real(*args)
        with mock.patch("photo_organizer.organize._copy_one", slow):
            self.call("start", name="copy")
            with self.assertRaisesRegex(AssertionError, "busy"):
                self.call("preview")
            for name, arguments in (("start", {"name": "scan"}), ("open_library", {"path": str(self.root / "other")})):
                with self.assertRaisesRegex(AssertionError, "busy"):
                    self.call(name, **arguments)
            self.call("stop")
            waiting.set()
            while not self.call("state")["job"]["finished"]:
                time.sleep(0.02)
        self.assertIn("Stopped", self.call("state")["job"]["error"])
        self.call("clear_job")
        self.run_job("copy")
        self.assertTrue(self.run_job("check")["all_safe"])

    def test_opening_it_again_returns_to_the_same_one(self):
        url = f"http://127.0.0.1:{self.port}/#{self.token}"
        self.assertFalse(app_module._answers(url + "wrong"))
        self.assertFalse(app_module._answers("http://127.0.0.1:1/#x"))
        self.assertFalse(app_module._answers(""))
        (self.root / "config").mkdir(exist_ok=True)
        (self.root / "config" / "running").write_text(url, "utf-8")
        with mock.patch("webbrowser.open") as opened, mock.patch.object(app_module, "make_server") as second:
            self.assertEqual(app_module.main(), 0)
        opened.assert_called_once_with(url)
        second.assert_not_called()
