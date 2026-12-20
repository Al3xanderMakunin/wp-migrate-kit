import gzip
import importlib.util
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

spec = importlib.util.spec_from_file_location("backup", Path(__file__).parents[1] / "lib/backup.py")
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)

STEM = "backup_2026-01-01-0000_fixture_123456789abc"
SQL = "".join(f"CREATE TABLE {name} (id INT);\n" for name in ("wp_options", "wp_posts", "wp_users"))


class BackupTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.out = self.root / "stage"
        self.out.mkdir()

    def test_edit_wordpress_urls(self):
        config = (
            b"<?php\r\n"
            b"// define('WP_SITEURL', 'https://example.invalid');\r\n"
            b"define('WP_HOME', 'https://old.example');\r\n"
            b"require_once ABSPATH . 'wp-settings.php';\r\n"
        )
        home = "https://new.example"
        siteurl = home + "/wordpress"
        updated = backup.edit_urls(config, home, siteurl)
        self.assertEqual(updated, config.replace(b"https://old.example", home.encode()).replace(
            b"require_once", b"define( 'WP_SITEURL', 'https://new.example/wordpress' );\r\n\r\nrequire_once"))
        self.assertEqual(backup.edit_urls(updated, home, siteurl), updated)
        with self.assertRaises(ValueError):
            backup.edit_urls(config, "javascript:alert(1)", siteurl)

    def write_zip(self, name, *entries):
        with zipfile.ZipFile(self.root / name, "w") as archive:
            for entry in entries:
                archive.writestr(entry, b"fixture")
        return self.root / name

    def updraft(self):
        with gzip.open(self.root / (STEM + "-db.gz"), "wt") as stream:
            stream.write(SQL)
        backup.stage_backup(self.out, 1, "wp_", self.root, STEM, "", "")

    def test_split_archives_merge(self):
        self.write_zip(STEM + "-uploads.zip", "uploads/file-a")
        self.write_zip(STEM + "-uploads2.zip", "uploads/file-b")
        self.updraft()
        self.assertEqual(len(list((self.out / "content/uploads").iterdir())), 2)

    def test_missing_part(self):
        self.write_zip(STEM + "-uploads.zip", "uploads/file-a")
        self.write_zip(STEM + "-uploads3.zip", "uploads/file-b")
        with self.assertRaisesRegex(ValueError, "Missing UpdraftPlus"):
            self.updraft()

    def test_mu_plugins_split_archives(self):
        self.write_zip(STEM + "-mu-plugins.zip", "mu-plugins/loader.php")
        self.write_zip(STEM + "-mu-plugins2.zip", "mu-plugins/site/config.php")
        self.updraft()
        plugins = self.out / "content/mu-plugins"
        self.assertEqual((plugins / "loader.php").read_bytes(), b"fixture")
        self.assertEqual((plugins / "site/config.php").read_bytes(), b"fixture")

    def test_traversal_is_blocked(self):
        self.write_zip(STEM + "-others.zip", "../outside")
        with self.assertRaisesRegex(ValueError, "Unsafe archive path"):
            self.updraft()
        self.assertFalse((self.root / "outside").exists())

    def test_symlink_is_blocked(self):
        entry = zipfile.ZipInfo("wp-content/link")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive = self.write_zip("files.zip", entry)
        with self.assertRaisesRegex(ValueError, "Unsupported ZIP entry"):
            backup.Stage(self.out, 1024).zip(archive, None)

    def test_normal_backup_and_prefix_check(self):
        archive = self.write_zip("files.zip", "wp-content/themes/style.css", "wp-config.php")
        sql = self.root / "dump.sql"
        sql.write_text(SQL, encoding="ascii")
        backup.stage_backup(self.out, 1, "wp_", "", "", archive, sql)
        self.assertEqual((self.out / "source-prefix").read_text(), "wp_\n")
        self.assertTrue((self.out / "content/themes/style.css").is_file())
        self.assertFalse((self.out / "content/wp-config.php").exists())

    def test_source_prefix(self):
        def tables(prefix, *extra):
            return {prefix + name for name in ("options", "posts", "users", "usermeta", *extra)}

        self.assertEqual(backup.source_prefix(tables("wp_", "2_options", "2_posts"), "new_"), "wp_")
        # A dump that already uses the target prefix needs no change.
        self.assertEqual(backup.source_prefix(tables("wp_") | tables("new_"), "new_"), "new_")
        for names, prefix, error in (
            ({"wp_options", "wp_posts"}, "new_", "expected CREATE TABLE"),
            (tables(""), "new_", "expected CREATE TABLE"),
            (tables("a_") | tables("b_"), "new_", "several WordPress table prefixes: a_, b_"),
            (tables("wp_") - {"wp_usermeta"}, "new_", "usermeta is missing"),
            (tables("wp_", "blogs"), "new_", "Multisite"),
            (tables("wp_", "x" * 61), "new_", "too long"),
            (tables("wp_") | {"new_posts"}, "new_", "already exists"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                backup.source_prefix(names, prefix)

    def test_limit(self):
        archive = self.write_zip("files.zip", "wp-content/file")
        with self.assertRaisesRegex(ValueError, "size limit"):
            backup.Stage(self.out, 1).zip(archive, None)

    def test_duplicate_file_is_rejected(self):
        first = self.write_zip("first.zip", "uploads/file")
        second = self.write_zip("second.zip", "uploads/file")
        stage = backup.Stage(self.out, 1024)
        stage.zip(first, "uploads")
        with self.assertRaises(FileExistsError):
            stage.zip(second, "uploads")

    def test_snapshot_detects_corruption(self):
        (self.out / "content").mkdir()
        (self.out / "db.sql").write_text(SQL, encoding="ascii")
        before = backup.snapshot_manifest(self.out)
        (self.out / "content/new-file").write_bytes(b"new")
        self.assertNotEqual(before, backup.snapshot_manifest(self.out))


if __name__ == "__main__":
    unittest.main()
