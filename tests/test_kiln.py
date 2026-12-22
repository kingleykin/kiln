"""Tests for scripts/kiln.py. Run: python3 -m unittest discover -s tests"""

import io
import json
import plistlib
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import kiln  # noqa: E402

NOTES = "- Mới: Bản thử"


def make_ipa(path: Path, bundle="com.kin.demo", version="1.0.0", build="1", extra=None):
    info = {
        "CFBundleIdentifier": bundle,
        "CFBundleShortVersionString": version,
        "CFBundleVersion": build,
        "CFBundleDisplayName": "Demo",
        "CFBundleExecutable": "Runner",
        "MinimumOSVersion": "15.0",
        "NSCameraUsageDescription": "Scan covers",
        "UIBackgroundModes": ["audio"],
    }
    info.update(extra or {})
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Payload/Runner.app/Info.plist", plistlib.dumps(info))
        zf.writestr("Payload/Runner.app/Runner", b"\x00" * 64)
    return path


class KilnTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "apps").mkdir()
        (root / "public").mkdir()
        self._saved = (kiln.ROOT, kiln.APPS_DIR, kiln.CONFIG_PATH, kiln.SOURCE_PATH)
        kiln.ROOT = root
        kiln.APPS_DIR = root / "apps"
        kiln.CONFIG_PATH = root / "source.config.json"
        kiln.SOURCE_PATH = root / "public" / "source.json"
        kiln.write_json(kiln.CONFIG_PATH, {
            "name": "Kiln", "identifier": "io.test.kiln",
            "baseURL": "https://example.github.io/kiln/",
            "iconURL": "icons/kiln.png", "tintColor": "#C2552B", "keepVersions": 2,
        })
        kiln.write_json(kiln.APPS_DIR / "demo.json", {
            "id": "demo", "name": "Demo", "bundleIdentifier": "com.kin.demo",
            "developerName": "Kin", "localizedDescription": "Demo app",
            "iconURL": "icons/demo.png", "category": "utilities", "versions": [],
        })
        self.root = root

    def tearDown(self):
        kiln.ROOT, kiln.APPS_DIR, kiln.CONFIG_PATH, kiln.SOURCE_PATH = self._saved
        self.tmp.cleanup()

    def add(self, version, build, date):
        ipa = make_ipa(self.root / f"demo-{version}.ipa", version=version, build=build)
        url = f"https://github.com/x/kiln/releases/download/demo-v{version}/Demo.ipa"
        return kiln.add_version("demo", ipa, url, f"- Mới: Bản {version}", date)


class InspectTests(KilnTestCase):
    def test_reads_plist_and_permissions(self):
        meta = kiln.inspect_ipa(make_ipa(self.root / "a.ipa"))
        self.assertEqual(meta["bundleIdentifier"], "com.kin.demo")
        self.assertEqual((meta["version"], meta["buildVersion"]), ("1.0.0", "1"))
        self.assertEqual(meta["privacy"], {"NSCameraUsageDescription": "Scan covers"})
        self.assertEqual(meta["size"], (self.root / "a.ipa").stat().st_size)
        self.assertEqual(len(meta["sha256"]), 64)

    def test_rejects_non_zip(self):
        bad = self.root / "bad.ipa"
        bad.write_text("nope")
        with self.assertRaises(kiln.KilnError):
            kiln.inspect_ipa(bad)

    def test_rejects_zip_without_app(self):
        empty = self.root / "empty.ipa"
        with zipfile.ZipFile(empty, "w") as zf:
            zf.writestr("readme.txt", "x")
        with self.assertRaisesRegex(kiln.KilnError, "exactly one"):
            kiln.inspect_ipa(empty)


class AddVersionTests(KilnTestCase):
    def test_newest_version_goes_first(self):
        self.add("1.0.0", "1", "2026-11-01")
        self.add("1.0.1", "2", "2026-11-12")
        versions = kiln.load_json(kiln.APPS_DIR / "demo.json")["versions"]
        self.assertEqual([v["version"] for v in versions], ["1.0.1", "1.0.0"])
        self.assertEqual(versions[0]["minOSVersion"], "15.0")

    def test_duplicate_version_is_refused(self):
        self.add("1.0.0", "1", "2026-12-01")
        with self.assertRaisesRegex(kiln.KilnError, "already published"):
            self.add("1.0.0", "2", "2026-12-02")

    def test_bundle_id_change_is_refused(self):
        ipa = make_ipa(self.root / "other.ipa", bundle="com.kin.other")
        with self.assertRaisesRegex(kiln.KilnError, "must never change"):
            kiln.add_version("demo", ipa, "https://x/y.ipa", NOTES, "2026-12-01")

    def test_non_semver_is_refused(self):
        ipa = make_ipa(self.root / "v.ipa", version="1.0")
        with self.assertRaisesRegex(kiln.KilnError, "Major.Minor.Patch"):
            kiln.add_version("demo", ipa, "https://x/y.ipa", NOTES, "2026-12-01")

    def test_http_download_url_is_refused(self):
        ipa = make_ipa(self.root / "h.ipa")
        with self.assertRaisesRegex(kiln.KilnError, "https"):
            kiln.add_version("demo", ipa, "http://x/y.ipa", NOTES, "2026-12-01")

    def test_default_date_is_utc_timestamp_not_in_future(self):
        import datetime as dt
        entry = self.add("1.0.0", "1", None)
        self.assertRegex(entry["date"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertLessEqual(kiln.parse_date(entry["date"]), dt.datetime.now(dt.timezone.utc))

    def test_future_date_is_refused(self):
        # A future date makes SideStore show a countdown instead of Get.
        with self.assertRaisesRegex(kiln.KilnError, "countdown"):
            self.add("1.0.0", "1", "2999-01-01T00:00:00Z")

    def test_bad_date_is_refused(self):
        with self.assertRaisesRegex(kiln.KilnError, "must be"):
            self.add("1.0.0", "1", "12/12/2026")

    def test_permissions_follow_latest_ipa(self):
        self.add("1.0.0", "1", "2026-12-01")
        app = kiln.load_json(kiln.APPS_DIR / "demo.json")
        self.assertEqual(app["appPermissions"]["privacy"], {"NSCameraUsageDescription": "Scan covers"})


class NotesTests(KilnTestCase):
    def problems(self, text):
        return "\n".join(kiln.check_notes(text))

    def test_good_notes_in_both_languages(self):
        self.assertEqual(kiln.check_notes(
            "- Mới: Tách riêng nghe và đọc\n- Mới: Màn Nghe\n- Sửa lỗi: Thống kê chương\n"), [])
        self.assertEqual(kiln.check_notes("- New: Listen screen\n- Fixed: Chapter count"), [])

    def test_version_name_and_commit_messages_are_refused(self):
        # What 1.0.11 to 1.0.16 of KReader were published with.
        self.assertIn("must look like", self.problems("KReader 1.0.15"))
        self.assertIn("unknown label", self.problems("- fix(audio): bỏ qua đoạn lỗi"))
        self.assertIn("empty", self.problems(" \n"))

    def test_limits(self):
        line = "- Mới: " + "a" * 93
        self.assertEqual(len(line), 100)
        self.assertEqual(kiln.check_notes(line), [])
        self.assertIn("101 characters", self.problems(line + "a"))
        self.assertEqual(len("\n".join([line] * 5)), 504)
        self.assertIn("504 characters, the limit is 500", self.problems("\n".join([line] * 5)))
        self.assertIn("7 lines", self.problems("\n".join(["- Mới: a"] * 7)))

    def test_text_that_shows_differently_or_breaks_store_rules(self):
        self.assertIn("Markdown", self.problems("- Mới: **Màn Nghe**"))
        self.assertIn("Markdown", self.problems("- Mới: <b>Màn Nghe</b>"))
        self.assertIn("links", self.problems("- Mới: Màn Nghe (#196)"))
        self.assertIn("links", self.problems("- Mới: Xem https://example.com"))
        for name in ("SideStore", "CHPlay", "CH Play", "App Store", "android"):
            self.assertIn("platform", self.problems(f"- Mới: Có trên {name}"))

    def test_label_order_and_one_language(self):
        self.assertIn("in this order", self.problems("- Sửa lỗi: a\n- Mới: b"))
        self.assertIn("one language", self.problems("- Mới: a\n- Fixed: b"))

    def test_add_version_refuses_bad_notes(self):
        ipa = make_ipa(self.root / "n.ipa")
        for notes in ("", "Demo 1.0.0", "- feat: a"):
            with self.assertRaisesRegex(kiln.KilnError, "standard"):
                kiln.add_version("demo", ipa, "https://x/y.ipa", notes, "2026-12-01")
        self.assertEqual(kiln.load_json(kiln.APPS_DIR / "demo.json")["versions"], [])

    def test_check_notes_command(self):
        path = self.root / "1.0.0.txt"
        path.write_text(NOTES + "\n", encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(kiln.main(["check-notes", str(path)]), 0)
        self.assertIn("/500 characters", out.getvalue())
        with redirect_stderr(io.StringIO()):
            self.assertEqual(kiln.main(["check-notes", str(self.root / "none.txt")]), 1)


class GenerateValidateTests(KilnTestCase):
    def test_app_without_versions_is_left_out(self):
        source = kiln.build_source()
        self.assertEqual(source["apps"], [])
        self.assertEqual(source["sourceURL"], "https://example.github.io/kiln/source.json")

    def test_generate_keeps_limit_and_absolute_urls(self):
        for i, day in enumerate(["01", "02", "03"]):
            self.add(f"1.0.{i}", str(i + 1), f"2026-12-{day}")
        source = kiln.build_source()
        app = source["apps"][0]
        self.assertEqual([v["version"] for v in app["versions"]], ["1.0.2", "1.0.1"])
        self.assertEqual(app["iconURL"], "https://example.github.io/kiln/icons/demo.png")
        self.assertEqual(source["featuredApps"], ["com.kin.demo"])
        self.assertEqual(kiln.validate_source(source), [])

    def test_validate_catches_stale_source(self):
        self.add("1.0.0", "1", "2026-12-01")
        self.assertEqual(kiln.main(["generate"]), 0)
        self.assertEqual(kiln.main(["validate"]), 0)
        self.add("1.0.1", "2", "2026-12-02")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(kiln.main(["validate"]), 1)
        self.assertIn("out of date", err.getvalue())

    def test_validate_catches_wrong_order_and_types(self):
        self.add("1.0.0", "1", "2026-12-01")
        self.add("1.0.1", "2", "2026-12-05")
        source = kiln.build_source()
        versions = source["apps"][0]["versions"]
        versions.reverse()
        versions[0]["size"] = "12 MB"
        problems = "\n".join(kiln.validate_source(source))
        self.assertIn("newest first", problems)
        self.assertIn("size must be", problems)

    def test_order_compares_real_times_across_formats(self):
        # 2026-11-12 is midnight UTC, earlier than 07:00 UTC the same day.
        self.add("1.0.0", "1", "2026-11-12")
        self.add("1.0.1", "2", "2026-11-12T07:00:00+07:00")  # 00:00 UTC, same instant
        self.add("1.0.2", "3", "2026-11-12T07:00:00Z")
        self.assertEqual(kiln.validate_source(kiln.build_source()), [])

    def test_output_is_strict_json(self):
        self.add("1.0.0", "1", "2026-12-01")
        kiln.main(["generate"])
        json.loads(kiln.SOURCE_PATH.read_text(encoding="utf-8"))

    def test_release_tag(self):
        self.assertEqual(kiln.release_tag("kreader", "1.0.1"), "kreader-v1.0.1")


if __name__ == "__main__":
    unittest.main()
