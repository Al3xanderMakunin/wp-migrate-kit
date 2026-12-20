"""Respond to the S3 prompts through a real pseudo-terminal."""
import errno
import os
import pty
import select
import signal
import sys
import time

command = sys.argv[1:]
wizard = command[0] == "--wizard"
if wizard:
    command.pop(0)
    before_keys, _, after_keys = sys.stdin.buffer.read().partition(b"@@CREDENTIALS@@\n")
    # Every answer gets a newline when sent.
    before_keys, after_keys = before_keys.removesuffix(b"\n"), after_keys.removesuffix(b"\n")
rollback = wizard and command[0] == "--rollback"
if rollback:
    command.pop(0)

credentials = (
    (b"S3 access key ID: ", b"fixture-access"),
    (b"S3 secret access key: ", b"fixture-secret"),
    (b"S3 session token (Enter to skip): ", b"fixture-token"),
)

prompts = credentials
if wizard:
    prompts = (
        ("Действие (1 — миграция, 2 — откат, 0 — выход) [1]: ".encode(), before_keys),
        *credentials,
        ("Бакет (".encode(), after_keys),
        ("Восстановить данные?".encode(), b"\x1b[A"),
        ("Трафик закрыт".encode(), b"\x1b[A"),
        ("Изменить WP_HOME и WP_SITEURL".encode(), b"\x1b[A"),
        ("Путь к wp-config.php внутри контейнера".encode(), b""),
        ("WP_HOME (публичный адрес сайта)".encode(), b"https://new.example"),
        ("WP_SITEURL (адрес установки WordPress)".encode(), b"https://new.example/wordpress"),
        ("Запустить WordPress сейчас?".encode(), b"\x1b[A"),
    )
if rollback:
    prompts = (
        prompts[0],
        ("Откатить данные".encode(), b"\x1b[A"),
        ("Трафик закрыт".encode(), b"\x1b[A"),
        ("Запустить WordPress сейчас?".encode(), b""),
    )

pid, terminal = pty.fork()
if pid == 0:
    os.execvp(command[0], command)

output = bytearray()
index = 0
deadline = time.monotonic() + 30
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
        if index < len(prompts) and prompts[index][0] in output:
            os.write(terminal, prompts[index][1] + b"\n")
            index += 1
    else:
        os.kill(pid, signal.SIGKILL)
        raise TimeoutError("Timed out waiting for S3 prompts")
finally:
    os.close(terminal)
    _, status = os.waitpid(pid, 0)

if any(value in output for _, value in credentials):
    sys.exit("A credential appeared in terminal output")
sys.stdout.buffer.write(output)
if status or index != len(prompts):
    sys.exit("Interactive download failed")
