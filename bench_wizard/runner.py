"""Run planned steps one at a time, keeping logs and publishing progress."""
import os
import queue
import signal
import subprocess
import threading
import time

from .gitauth import scrub
from .sites import diagnose, diagnose_install


class Runner:
    def __init__(self, steps, log_dir, env, services=(), parallel=False):
        self.steps = steps
        self.parallel = parallel  # run every step side by side, e.g. migrate on several sites
        self.services = list(services)  # {"argv", "cwd", "before": step id}
        self._service_procs = []
        self.log_dir = log_dir
        self.env = dict(env, GIT_TERMINAL_PROMPT="0")
        self.state = "idle"  # idle, running, failed, done, cancelled
        self.failed_index = None
        self._states = {s.id: "waiting" for s in steps}
        self._durations = {s.id: None for s in steps}
        self._lock = threading.Lock()
        self._subscribers = []
        self._procs = set()
        self._cancelled = False
        self._thread = None
        os.makedirs(log_dir, exist_ok=True)

    # -- subscriptions -------------------------------------------------
    def subscribe(self):
        q = queue.Queue()
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _publish(self, event):
        with self._lock:
            subscribers = list(self._subscribers)
        for q in subscribers:
            q.put(event)

    # -- state ---------------------------------------------------------
    def snapshot(self):
        return {
            "state": self.state,
            "parallel": self.parallel,
            "failed": self.steps[self.failed_index].id if self.failed_index is not None else None,
            "steps": [{
                "id": s.id, "title": s.title, "command": s.display(),
                "state": self._states[s.id], "duration": self._durations[s.id],
                "cleanup": s.display(s.cleanup, s.cleanup_secret_args) if s.cleanup else None,
                "cleanup_required": s.cleanup_required,
                "cleanup_optin": s.cleanup_optin,
                "diagnosis": self._diagnosis(s),
            } for s in self.steps],
        }

    def _diagnosis(self, step):
        """Why a failed migrate failed (the patch it was in and what the error usually means), or which other
        app broke a failed install-app."""
        if self._states[step.id] != "failed":
            return None
        if step.id.startswith("migrate"):
            return diagnose(self.read_log(step.id))
        if step.id.startswith("install-"):
            return diagnose_install(self.read_log(step.id), step.id[len("install-"):])
        return None

    def log_path(self, step_id):
        return os.path.join(self.log_dir, f"{step_id}.log")

    def read_log(self, step_id):
        try:
            with open(self.log_path(step_id), errors="replace") as fh:
                return fh.read()
        except OSError:
            return ""

    def _set_run(self, state):
        self.state = state
        self._publish({"type": "run", "state": state})

    def _set_step(self, step, state, duration=None):
        self._states[step.id] = state
        self._durations[step.id] = duration
        self._publish({"type": "step", "id": step.id, "state": state, "duration": duration,
                       "diagnosis": self._diagnosis(step)})

    def _log(self, step, line):
        line = scrub(line)  # a credential inside a URL must not reach the log
        with open(self.log_path(step.id), "a") as fh:
            fh.write(line + "\n")
        self._publish({"type": "log", "id": step.id, "line": line})

    # -- control -------------------------------------------------------
    def start(self):
        if self.state != "idle":
            raise RuntimeError("run already started")
        self._launch(0, False, False)

    def retry(self, cleanup):
        if self.state != "failed":
            raise RuntimeError("nothing to retry")
        self._launch(self.failed_index, True, cleanup)

    def _launch(self, index, retrying, cleanup):
        self.failed_index = None
        self._cancelled = False
        self._set_run("running")
        self._thread = threading.Thread(target=self._run, args=(index, retrying, cleanup), daemon=True)
        self._thread.start()

    def cancel(self):
        self._cancelled = True
        for proc in list(self._procs):
            if proc.poll() is None:
                self._kill(proc, signal.SIGTERM)
                threading.Timer(5, lambda p=proc: p.poll() is None and self._kill(p, signal.SIGKILL)).start()

    @staticmethod
    def _kill(proc, sig):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass

    # -- execution -----------------------------------------------------
    def _start_services(self, upto):
        """Start every service whose step is at or before index `upto` and is not running yet."""
        ids = [s.id for s in self.steps]
        started = False
        for service in self.services:
            if service.get("proc") or service["before"] not in ids or ids.index(service["before"]) > upto:
                continue
            try:
                service["proc"] = subprocess.Popen(
                    service["argv"], cwd=service["cwd"], env=self.env, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                started = True
            except OSError:
                service["proc"] = None  # e.g. already provided by a running bench
        if started:
            time.sleep(1)

    def _stop_services(self):
        for service in self.services:
            proc = service.pop("proc", None)
            if proc is not None and proc.poll() is None:
                self._kill(proc, signal.SIGTERM)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._kill(proc, signal.SIGKILL)

    def _run(self, index, retrying, cleanup):
        try:
            self._run_steps(index, retrying, cleanup)
        finally:
            self._stop_services()

    def _finish(self, state):
        # Services must be down before anyone is told the run has ended.
        self._stop_services()
        self._set_run(state)

    def _run_steps(self, index, retrying, cleanup):
        if self.parallel:
            return self._run_parallel(retrying, cleanup)
        for i in range(index, len(self.steps)):
            self._start_services(i)
            if not self._step(i, retrying and i == index, cleanup):
                self.failed_index = i
                return self._finish("cancelled" if self._cancelled else "failed")
        self._finish("done")

    def _run_parallel(self, retrying, cleanup):
        """Run every step not done yet side by side, with all services up; a retry runs only those again."""
        self._start_services(len(self.steps) - 1)
        todo = [i for i, s in enumerate(self.steps) if self._states[s.id] != "done"]
        ok = {}
        threads = [threading.Thread(target=lambda i=i: ok.__setitem__(i, self._step(i, retrying, cleanup)))
                   for i in todo]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        failed = [i for i in todo if not ok.get(i)]
        if failed:
            self.failed_index = failed[0]
            return self._finish("cancelled" if self._cancelled else "failed")
        self._finish("done")

    def _step(self, i, retrying, cleanup):
        """Run step i, with its cleanup and retry command when retrying. True when it succeeded."""
        step = self.steps[i]
        argv = step.argv
        started = time.time()
        self._set_step(step, "running")
        ok = True
        if retrying:
            if step.cleanup and (cleanup or step.cleanup_required):
                self._log(step, "$ " + step.display(step.cleanup, step.cleanup_secret_args))
                ok = self._exec(step, step.cleanup, step.cwd)
            argv = step.retry_argv or step.argv
        if ok and not self._cancelled:
            shown = step.display(argv, step.secret_args) if argv is step.argv else step.display(argv, ())
            self._log(step, "$ " + shown)
            ok = self._exec(step, argv, step.cwd)
        ok = ok and not self._cancelled
        self._set_step(step, "done" if ok else "failed", round(time.time() - started, 1))
        return ok

    def _exec(self, step, argv, cwd):
        try:
            proc = subprocess.Popen(argv, cwd=cwd, env=self.env,
                                    stdin=subprocess.DEVNULL if step.input is None else subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    errors="replace", bufsize=1, start_new_session=True)
        except OSError as exc:
            self._log(step, f"could not start {argv[0]}: {exc}")
            return False
        self._procs.add(proc)
        if step.input is not None:
            try:
                proc.stdin.write(step.input)
                proc.stdin.close()
            except OSError:
                pass  # it exited without reading: its output says why
        with proc.stdout:
            for line in proc.stdout:
                self._log(step, line.rstrip("\n"))
        code = proc.wait()
        self._procs.discard(proc)
        if code != 0:
            self._log(step, f"exit code {code}")
        return code == 0
