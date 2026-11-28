#!/usr/bin/env python3
"""chief-permission-wait-alarm.py — Notification (permission_prompt): tell your phone when the chief of
staff has sat on a permission dialog for a minute.

A dialog stops the chief, and with it every session waiting on the chief, until someone answers it at
the Mac. So when the chief raises a permission dialog this hook starts a detached timer and returns at
once. After 60 s the timer asks herdr whether the chief's pane still holds that session and still reads
`blocked`; if so it posts "chief waiting: <tool> <path or command>, reason <the dialog's own text>" to
your phone through the phone bridge, once per dialog, in the topic `permission`. It approves nothing and
presses nothing: answering stays with you.

Scoped to the chief alone, found the way every chief tool finds it (claude_chief_of_staff_find.py in
~/bin), so it follows the chief across /successor handovers. Every other session pays the finder's file
reads per dialog and nothing else.

The reason is read off the screen, because no hook is given it: the lines between the dialog's top
rule and its "Do you want" question, less the title, the path line and the diff. herdr unreadable:
the alarm still posts from the transcript (the newest tool call with no result) and says it could
not look.

Log: ~/.claude/state/state_chief_permission_alarm.log (timer, quiet, posted, ERROR); dialogs already
sent: state_chief_permission_alarm.json beside it. A failed post is not marked sent.
Test knobs (environment), never set in a real session: CHIEF_ALARM_WAIT seconds, CHIEF_ALARM_HERDR herdr
binary, CHIEF_ALARM_POST command that takes the text on stdin.
"""
import json, os, subprocess, sys, time

HOME = os.path.expanduser("~")
BIN = os.path.join(HOME, "bin")
STATE = os.path.expanduser(os.environ.get("CLAUDE_STATE_DIR", "~/.claude/state"))
LOG = os.path.join(STATE, "state_chief_permission_alarm.log")
SEEN = os.path.join(STATE, "state_chief_permission_alarm.json")
# The interpreter and flags the bridge's own LaunchAgent runs it with.
POST = ["/usr/bin/python3", "-I", os.path.join(BIN, "claude_chief_of_staff_phone_bridge.py"),
        "--post", "--topic", "permission | Chief waiting on a permission dialog"]


def log(msg):
    try:
        with open(LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


def is_chief(sid):
    sys.path.insert(0, BIN)
    import claude_chief_of_staff_find as finder
    return bool(sid) and finder.is_chief(sid)


def pending_call(transcript):
    """The newest tool call with no result yet, as (id, name, input), else None."""
    try:
        with open(transcript, "rb") as f:
            f.seek(max(0, os.path.getsize(transcript) - 4_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    uses, done = [], set()
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        content = (d.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                uses.append((b.get("id"), b.get("name"), b.get("input") or {}))
            elif b.get("type") == "tool_result":
                done.add(b.get("tool_use_id"))
    waiting = [u for u in uses if u[0] not in done]
    return waiting[-1] if waiting else None


def herdr(*args):
    p = subprocess.run([os.environ.get("CHIEF_ALARM_HERDR", "herdr"), *args], capture_output=True, text=True, timeout=15)
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or "herdr exit %d" % p.returncode)
    return p.stdout


def pane_state(pane, sid):
    """'blocked', 'answered', 'gone' (the pane no longer holds this session), or None when herdr cannot say."""
    try:
        agents = json.loads(herdr("agent", "list"))["result"]["agents"]
    except Exception:
        return None
    for a in agents:
        if a.get("pane_id") == pane:
            if (a.get("agent_session") or {}).get("value") != sid:
                return "gone"
            return "blocked" if a.get("agent_status") == "blocked" else "answered"
    return "gone"


def dialog_reason(pane, target):
    """The dialog's own explanation, off the screen; empty when there is none to read."""
    try:
        screen = herdr("pane", "read", pane, "--source", "visible", "--lines", "60", "--format", "text").splitlines()
    except Exception:
        return ""
    ask = max((i for i, l in enumerate(screen) if l.strip().startswith("Do you want")), default=None)
    if ask is None:
        return ""
    top = max((i for i, l in enumerate(screen[:ask]) if l.strip() and set(l.strip()) == {"─"}), default=-1)
    body, in_diff = [], False
    for l in screen[top + 1:ask][1:]:                     # [1:] drops the title ("Edit file", "Bash command")
        s = l.strip()
        if s and set(s) == {"╌"}:
            in_diff = not in_diff
            continue
        if not s or in_diff:
            continue
        if target and (s in target or target.endswith(s.lstrip(". ").lstrip("/"))):
            continue                                      # the path or command line the alert already names
        body.append(s)
    return " ".join(body) or screen[ask].strip()


def tilde(s):
    return s.replace(HOME, "~")


def wait(payload):
    time.sleep(float(os.environ.get("CHIEF_ALARM_WAIT", "60")))
    sid, pane = payload["session_id"], payload.get("pane") or ""
    call = pending_call(payload.get("transcript_path") or "")
    state = pane_state(pane, sid) if pane else None
    if state in ("answered", "gone"):
        log("quiet %s: %s after the wait" % (sid[:8], state))
        return
    if call is None:
        log("quiet %s: no call is waiting in the transcript" % sid[:8])
        return
    cid, name, inp = call
    try:
        seen = json.load(open(SEEN))
    except (OSError, ValueError):
        seen = {}
    if cid in seen:
        return
    target = inp.get("file_path") or inp.get("command") or inp.get("url") or inp.get("pattern") or ""
    reason = dialog_reason(pane, target) if state == "blocked" else ""
    text = "chief waiting: %s %s, reason %s" % (name, tilde(" ".join(str(target).split()))[:300],
                                                tilde(reason)[:400] or "not shown")
    if state is None:
        text += " (herdr could not be read, so the dialog is not confirmed on screen)"
    argv = os.environ["CHIEF_ALARM_POST"].split() if os.environ.get("CHIEF_ALARM_POST") else POST
    env = {**os.environ, "PATH": BIN + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")}   # agent_get_credential, for the bot token
    try:
        p = subprocess.run(argv, input=text, capture_output=True, text=True, timeout=60, env=env)
        ok, said = p.returncode == 0, (p.stdout.strip().splitlines() or [""])[0]
    except Exception as e:
        ok, said = False, str(e)
    log(("posted %s %s (%s): " % (sid[:8], cid, said) if ok else "ERROR post failed %s %s: %s; text: " % (sid[:8], cid, said)) + text)
    if ok:
        now = time.time()
        seen = {k: v for k, v in seen.items() if now - v < 86400}
        seen[cid] = now
        tmp = SEEN + ".tmp"
        json.dump(seen, open(tmp, "w"))
        os.replace(tmp, SEEN)


def main():
    if sys.argv[1:2] == ["--wait"]:
        wait(json.loads(sys.argv[2]))
        return
    p = json.load(sys.stdin)
    if p.get("notification_type") != "permission_prompt" or not is_chief(p.get("session_id") or ""):
        return
    os.makedirs(STATE, exist_ok=True)
    payload = {"session_id": p["session_id"], "transcript_path": p.get("transcript_path"), "pane": os.environ.get("HERDR_PANE_ID", "")}
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--wait", json.dumps(payload)], start_new_session=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log("timer %s pane %s" % (p["session_id"][:8], payload["pane"] or "unknown"))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:                                # a hook must never break the session it serves
        log("ERROR %s: %s" % (type(e).__name__, e))
    sys.exit(0)
