"""Exercise the wizard menus through a real pseudo-terminal."""
import errno
import os
from pathlib import Path
import pty
import select
import signal
import time
import unittest

CLI = Path(__file__).parents[1] / "wp-migrate"
# Load the functions without the final dispatch, which would start the wizard.
LOAD = """source <(sed '/^if (($# == 0)); then$/,$d' "$0"); """
CONFIRM = LOAD + "if confirm 'Question?'; then echo RESULT=yes; else echo RESULT=no; fi"
CHOOSE = LOAD + r"""
name=$(wizard_choose_container Label skipped second $'first\tone' $'skipped\tx' $'second\ttwo')
echo "RESULT=$name"
"""
UP, DOWN = b"\x1b[A", b"\x1b[B"


def run(script, keys):
    pid, terminal = pty.fork()
    if pid == 0:
        os.execvp("bash", ["bash", "-c", script, str(CLI)])
    output = bytearray()
    sent = False
    deadline = time.monotonic() + 10
    try:
        while select.select([terminal], [], [], max(0, deadline - time.monotonic()))[0]:
            try:
                chunk = os.read(terminal, 4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            output.extend(chunk)
            # The marker of the selected row appears once the menu is ready.
            if not sent and b"\n> " in output:
                os.write(terminal, keys)
                sent = True
        else:
            os.kill(pid, signal.SIGKILL)
            raise TimeoutError(output.decode(errors="replace"))
    finally:
        os.close(terminal)
        _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), output.decode()


class WizardMenuTest(unittest.TestCase):
    def test_confirm(self):
        for keys, expected in (
            (b"\n", "no"),
            (UP + b"\n", "yes"),
            (UP + UP + b"\n", "yes"),
            (UP + DOWN + b"\n", "no"),
            (b"yes\n", "no"),
        ):
            with self.subTest(keys=keys):
                status, output = run(CONFIRM, keys)
                self.assertEqual(status, 0, output)
                self.assertIn(f"RESULT={expected}", output)
                self.assertIn("Question?", output)
                self.assertIn("  Да\r\n> Нет\r\n", output)

    def test_interrupted_confirm_does_not_continue(self):
        for keys in (b"\x03", b"\x04"):
            with self.subTest(keys=keys):
                status, output = run(CONFIRM, keys)
                self.assertNotEqual(status, 0)
                self.assertNotIn("RESULT=", output)

    def test_choose_container(self):
        for keys, expected in ((b"\n", "second"), (UP + b"\n", "first")):
            with self.subTest(keys=keys):
                status, output = run(CHOOSE, keys)
                self.assertEqual(status, 0, output)
                self.assertIn(f"RESULT={expected}\r\n", output)
                self.assertNotIn("skipped", output)


if __name__ == "__main__":
    unittest.main()
