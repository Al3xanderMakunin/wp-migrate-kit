"""Drive the wizard's S3 source step through a pseudo-terminal with a fake AWS CLI."""
import errno
import os
from pathlib import Path
import pty
import select
import signal
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
DOWN = "\x1b[B"
SECRET = "fixture-secret"
STEM = "backup_2026-01-01-0000_site_123456789abc"
STEM_2 = "backup_2026-02-01-0000_site_123456789abc"

FAKE_AWS = r"""#!/usr/bin/env bash
set -euo pipefail
[[ $AWS_ACCESS_KEY_ID == fixture-access && $AWS_SECRET_ACCESS_KEY == fixture-secret ]] || exit 9
[[ -z ${AWS_SESSION_TOKEN+x} && -z ${AWS_PROFILE+x} ]] || exit 9
printf '%s\n' "$*" >> "$AWS_LOG"
case "$*" in
  *list-buckets*)
    [[ -z ${DENY_BUCKETS-} ]] || { echo 'AccessDenied: ListBuckets' >&2; exit 254; }
    printf 'other\ttest-bucket\n' ;;
  *--bucket=test-bucket*)
    [[ -z ${DENY_OBJECTS-} ]] || { echo 'AccessDenied: ListObjectsV2' >&2; exit 254; }
    case "$*" in
      *--prefix=site/migration/*) printf 'None\tsite/migration/STEM-db.gz\tsite/migration/STEM2-db.gz\n' ;;
      *--prefix=site/*) printf 'site/empty/\tsite/migration/\tNone\n' ;;
      # Two pages, as the AWS CLI applies --query to each page in text mode.
      *) printf 'a/\tbad name/\tNone\nsite/\tNone\n' ;;
    esac ;;
  *) exit 8 ;;
esac
""".replace("STEM2", STEM_2).replace("STEM", STEM)


class WizardS3Test(unittest.TestCase):
    def run_source(self, steps, **env):
        """Answer each (prompt, keys) step in order and return status, output, args and AWS calls."""
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            source = (ROOT / "wp-migrate").read_text(encoding="utf-8")
            functions, _ = source.rsplit("\nif (($# == 0)); then", 1)
            script = folder / "wizard.sh"
            script.write_text(functions + (
                '\nif wizard_source; then printf "%s\\n" "${source_args[@]}" > "$ARGS_FILE"; else exit 3; fi\n'
                'if env | grep -q fixture-secret; then exit 4; fi\n'
            ), encoding="utf-8")
            aws = folder / "aws"
            aws.write_text(FAKE_AWS, encoding="utf-8")
            aws.chmod(0o700)
            log, args = folder / "log", folder / "args"
            environment = {
                **os.environ, "PATH": f"{folder}:{os.environ['PATH']}", "AWS_LOG": str(log),
                "ARGS_FILE": str(args), "AWS_PROFILE": "ignored", **env,
            }
            pid, terminal = pty.fork()
            if pid == 0:
                os.execvpe("bash", ["bash", str(script)], environment)
            output, seen, pending = b"", 0, list(steps)
            deadline = time.monotonic() + 15
            try:
                while True:
                    if not select.select([terminal], [], [], max(0, deadline - time.monotonic()))[0]:
                        os.kill(pid, signal.SIGKILL)
                        self.fail(f"Timed out; pending {pending[:1]}; output:\n{output.decode(errors='replace')}")
                    try:
                        chunk = os.read(terminal, 4096)
                    except OSError as error:
                        if error.errno != errno.EIO:
                            raise
                        break
                    if not chunk:
                        break
                    output += chunk
                    while pending and (found := output.find(pending[0][0].encode(), seen)) >= 0:
                        prompt, keys = pending.pop(0)
                        seen = found + len(prompt.encode())
                        os.write(terminal, keys.encode())
            finally:
                os.close(terminal)
                _, status = os.waitpid(pid, 0)
            text = output.decode(errors="replace")
            self.assertEqual(pending, [], text)
            self.assertNotIn(SECRET, text)
            calls = log.read_text() if log.exists() else ""
            self.assertNotIn(SECRET, calls)
            return (os.waitstatus_to_exitcode(status), text,
                    args.read_text().splitlines() if args.exists() else [], calls)

    connect = [
        ("Откуда загрузить", "1\n"),
        ("HTTPS endpoint", "https://fixture.r2.cloudflarestorage.com\n"),
        ("Регион S3", "\n"),
        ("access key ID", "fixture-access\n"),
        ("secret access key", SECRET + "\n"),
        ("session token", "\n"),
    ]
    expected = [
        "--s3", "s3://test-bucket/site/migration/", "--s3-prompt",
        "--endpoint", "https://fixture.r2.cloudflarestorage.com",
        "--set", STEM_2, "--max-gib", "50",
    ]
    finish = [("Формат резервной", "1\n"), ("Номер набора", "2\n"), ("Лимит", "\n")]

    def test_browse_to_folder_and_pick_set(self):
        status, text, args, calls = self.run_source([
            *self.connect,
            ("Бакет (", DOWN + "\n"),
            ("Папка в s3://test-bucket/ (", DOWN + "\n"),
            ("Папка в s3://test-bucket/site/ (", DOWN + "\n"),
            ("наборов UpdraftPlus: 2", "\n"),
            *self.finish,
        ])
        self.assertEqual(status, 0, text)
        self.assertEqual(args, self.expected)
        self.assertIn("--region auto", calls)
        self.assertIn("пробел", text)

    def test_go_up_one_level(self):
        status, text, args, _ = self.run_source([
            *self.connect,
            ("Бакет (", DOWN + "\n"),
            ("Папка в s3://test-bucket/ (", DOWN + "\n"),
            ("Папка в s3://test-bucket/site/ (", "\x1b[A\n"),
            ("Папка в s3://test-bucket/ (", DOWN + "\n"),
            ("Папка в s3://test-bucket/site/ (", DOWN + "\n"),
            ("наборов UpdraftPlus: 2", "\n"),
            *self.finish,
        ])
        self.assertEqual((status, args), (0, self.expected), text)

    def test_bucket_scoped_keys_ask_for_bucket_name(self):
        status, text, args, _ = self.run_source([
            *self.connect,
            ("Имя бакета", "test-bucket\n"),
            ("Папка в s3://test-bucket/ (", DOWN + "\n"),
            ("Папка в s3://test-bucket/site/ (", DOWN + "\n"),
            ("наборов UpdraftPlus: 2", "\n"),
            *self.finish,
        ], DENY_BUCKETS="1")
        self.assertEqual((status, args), (0, self.expected), text)
        self.assertIn("AccessDenied: ListBuckets", text)

    def test_listing_failure_falls_back_to_typed_path_and_set(self):
        status, text, args, _ = self.run_source([
            *self.connect,
            ("Имя бакета", "test-bucket\n"),
            ("Путь S3", "s3://test-bucket/site/migration\n"),
            ("Путь S3", "s3://test-bucket/site/migration/\n"),
            ("Формат резервной", "1\n"),
            ("Имя набора UpdraftPlus", STEM_2 + "\n"),
            ("Лимит", "\n"),
        ], DENY_BUCKETS="1", DENY_OBJECTS="1")
        self.assertEqual((status, args), (0, self.expected), text)
        self.assertIn("AccessDenied: ListObjectsV2", text)

    def test_folder_without_sets_returns_to_browser(self):
        status, text, args, _ = self.run_source([
            *self.connect,
            ("Бакет (", DOWN + "\n"),
            ("Папка в s3://test-bucket/ (", DOWN + "\n"),
            ("Папка в s3://test-bucket/site/ (", "\x1b[A\x1b[A\n"),
            ("Формат резервной", "1\n"),
            ("нет наборов UpdraftPlus", ""),
            ("Бакет (", DOWN + "\n"),
            ("Папка в s3://test-bucket/ (", DOWN + "\n"),
            ("Папка в s3://test-bucket/site/ (", DOWN + "\n"),
            ("наборов UpdraftPlus: 2", "\n"),
            ("Номер набора", "2\n"),
            ("Лимит", "\n"),
        ])
        self.assertEqual((status, args), (0, self.expected), text)

    def test_plain_http_endpoint_is_rejected_before_credentials(self):
        status, text, _, calls = self.run_source([
            ("Откуда загрузить", "1\n"),
            ("HTTPS endpoint", "http://storage.example\n"),
        ])
        self.assertEqual(status, 3, text)
        self.assertNotIn("access key", text)
        self.assertEqual(calls, "")


if __name__ == "__main__":
    unittest.main()
