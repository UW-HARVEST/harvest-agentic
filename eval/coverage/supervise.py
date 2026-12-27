"""Runs one command and ends only when every process that the command started has exited.

    python3 -I -S supervise.py [--limit-as BYTES] -- COMMAND...

The supervisor is a "child subreaper": a process whose parent exits becomes its child, also
when that process is in a session of its own. When the command ends, the supervisor kills
what is left and waits for it. It does the same when it gets SIGTERM, or when the tool that
started it dies. So an instrumented process cannot write coverage after its test ended.

The exit status is that of the command; for a command that a signal ended, the supervisor
ends with the same signal."""
import ctypes
import os
import resource
import signal
import sys

PR_SET_PDEATHSIG = 1
PR_SET_CHILD_SUBREAPER = 36
WAITED = {signal.SIGCHLD, signal.SIGTERM}


def descendants(root: int) -> list:
    """Process ids of all descendants of root, from the parent fields in /proc."""
    children = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % name, "rb") as f:
                fields = f.read().rpartition(b")")[2].split()
        except OSError:
            continue
        children.setdefault(int(fields[1]), []).append(int(name))
    found, todo = [], [root]
    while todo:
        for pid in children.get(todo.pop(), ()):
            found.append(pid)
            todo.append(pid)
    return found


def kill_all() -> None:
    """Kill and reap until this process has no child. Orphans become children of this
    process, so none can be missed."""
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if pid:
            continue
        for victim in descendants(os.getpid()):
            try:
                os.kill(victim, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            return


def start(command: list, limit) -> int:
    pid = os.fork()
    if pid:
        return pid
    try:
        # Python ignores these two signals, and an ignored signal stays ignored after exec.
        for number in (signal.SIGPIPE, signal.SIGXFSZ):
            signal.signal(number, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, WAITED)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if limit is not None:
            resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
        os.execvp(command[0], command)
    except BaseException as e:
        os.write(2, ("supervise.py: %s: %s\n" % (command[0], e)).encode())
    finally:
        os._exit(127)


def wait_for(child: int):
    """The wait status of the child, or None when SIGTERM came first."""
    while True:
        if signal.sigwait(WAITED) == signal.SIGTERM:
            return None
        while True:
            pid, status = os.waitpid(-1, os.WNOHANG)
            if pid == child:
                return status
            if pid == 0:
                break


def main() -> int:
    argv = sys.argv[1:]
    limit = None
    if argv[:1] == ["--limit-as"]:
        limit, argv = int(argv[1]), argv[2:]
    if argv[:1] != ["--"] or len(argv) < 2:
        raise SystemExit("usage: supervise.py [--limit-as BYTES] -- COMMAND...")
    # The signals stay blocked, so SIGTERM cannot interrupt the cleanup.
    signal.pthread_sigmask(signal.SIG_BLOCK, WAITED)
    parent = os.getppid()
    libc = ctypes.CDLL(None, use_errno=True)
    for option, value in ((PR_SET_CHILD_SUBREAPER, 1), (PR_SET_PDEATHSIG, signal.SIGTERM)):
        if libc.prctl(option, int(value), 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl(%d)" % option)
    if os.getppid() != parent:
        return 1  # the tool died before it could be noticed
    status = wait_for(start(argv[1:], limit))
    kill_all()
    if status is None:
        return 128 + signal.SIGTERM
    if os.WIFSIGNALED(status):
        number = os.WTERMSIG(status)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        if number != signal.SIGKILL:
            signal.signal(number, signal.SIG_DFL)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, WAITED)
        os.kill(os.getpid(), number)
    return os.WEXITSTATUS(status)


if __name__ == "__main__":
    sys.exit(main())
