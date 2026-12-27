"""Prepare the mounted SQLite directory before starting the unprivileged app."""
import os
import pwd
import sys

def main():
    if os.geteuid() == 0:
        account = pwd.getpwnam("twiggy")
        directory = os.open("/app/var", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fchown(directory, account.pw_uid, account.pw_gid)
        finally:
            os.close(directory)
        os.setgroups([])
        os.setgid(account.pw_gid)
        os.setuid(account.pw_uid)
    os.execv(sys.executable, [sys.executable, "/app/server.py"])

if __name__ == "__main__":
    main()
