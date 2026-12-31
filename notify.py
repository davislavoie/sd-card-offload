#!/usr/bin/env python3
"""Phone notifications through ntfy.sh. Optional: a problem here never fails the copy.

Anyone who knows the topic name can read the messages, so it's a long random one, kept out of
the repo in ~/.config/sd-offload/ntfy-topic. Messages hold only counts and the reason for a failure.
"""
import logging, os, sys, urllib.request
from pathlib import Path

TOPIC_FILE = Path.home() / ".config/sd-offload/ntfy-topic"
log = logging.getLogger("offload")


def send(title, message, urgent=False):
    if not TOPIC_FILE.exists():
        log.info("no notification: %s isn't set up", TOPIC_FILE)
        return False
    try:
        req = urllib.request.Request("https://ntfy.sh/" + TOPIC_FILE.read_text().strip(), data=message.encode(),
                                     headers={"Title": title, "Priority": "high" if urgent else "default"})
        with urllib.request.urlopen(req, timeout=10):
            return True
    except Exception as e:
        log.warning("notification not sent: %s", e)
        return False


def service_ended(env):
    """Run by systemd when the job ends: report what offload.py couldn't, such as a card that won't mount."""
    if env.get("SERVICE_RESULT", "success") != "success" and env.get("EXIT_STATUS") != "1":   # 1: already reported
        send("SD card failed", f"The copy didn't run or was stopped ({env['SERVICE_RESULT']}). Take the card out and try again.", True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--service-ended"]:
        service_ended(os.environ)
    else:
        sys.exit(not send("SD card test", "Notifications work."))
