"""Opt-in, process-local diagnostics for `flow tap` (FDGN-664).

WARG_TAP_TIMING=1 emits one JSON line to logs/flow-tap-timing.jsonl, or
WARG_TAP_TIMING_LOG. No SQL values, message bodies, argv bodies or credentials
are recorded. All intervals use a monotonic clock. Nested operations subtract
child time so phase_ms plus unattributed_ms equals total_ms. Each operation is
measured; repeated operations are aggregated by name/caller with count/max.

Only the CLI enables this module. Disabled commands install no hooks. The
external-call interval includes child startup, transport, retries inside the
child and shutdown; it cannot claim to separate those without child telemetry.
"""
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

class Recorder:
    def __init__(self, started, callback, path):
        self.started, self.path = started, path
        parts = callback.split('|')
        valid = (len(parts) in (4, 5, 6) and parts[0] == 'flow'
                 and (len(parts) != 6 or parts[5] in ('c', 'p'))
                 and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', parts[1])
                 and parts[2].isdigit() and re.fullmatch(r'[A-Za-z0-9_]{1,64}', parts[3]))
        self.tap = (dict(zip(('prefix', 'sid', 'version', 'event'), parts[:4]))
                    if valid else {'valid_callback': False})
        self.stack, self.rows, self.phases = [], {}, {}
        self.external_calls = []
        self.run_depth = 0
        self.restore = []
        self.profile_frames = {}

    def begin(self, phase, name):
        token = [phase, name, time.perf_counter(), 0.0]
        self.stack.append(token)
        return token

    def end(self, token, outcome=None):
        elapsed = time.perf_counter() - token[2]
        self.stack.pop()
        if self.stack:
            self.stack[-1][3] += elapsed
        own = max(0.0, elapsed - token[3])
        self.phases[token[0]] = self.phases.get(token[0], 0.0) + own
        key = (token[0], token[1], str(outcome) if outcome is not None else '')
        row = self.rows.setdefault(key, dict(phase=key[0], name=key[1],
                                             outcome=key[2], count=0,
                                             elapsed_ms=0.0, self_ms=0.0, max_ms=0.0))
        row['count'] += 1
        row['elapsed_ms'] += elapsed * 1000
        row['self_ms'] += own * 1000
        row['max_ms'] = max(row['max_ms'], elapsed * 1000)

    def patch(self, obj, name, value):
        self.restore.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def wrap(self, phase, name, fn):
        def measured(*args, **kwargs):
            token = self.begin(phase, name)
            outcome = 'ok'
            try:
                return fn(*args, **kwargs)
            except BaseException as exc:
                outcome = type(exc).__name__
                raise
            finally:
                self.end(token, outcome)
        return measured

    def profile(self, frame, event, arg):
        if event == 'call':
            module = frame.f_globals.get('__name__', '')
            name = frame.f_code.co_name
            phase = None
            if name == '<module>':
                phase = 'import'
            elif module == 'session_flow' and name in ('load', 'save'):
                phase = 'state_' + name
            elif module == 'flow_adapter' and name in (
                    'refresh_prescriptions', '_table_from_set_table', 'post', 'prep_owed_card'):
                phase = name
            elif module == 'flow_set_add' and name in (
                    'do_add', '_arm', '_live_next', '_refresh_card', '_publish_table'):
                phase = 'set_add' + name
            elif module == 'flow_exercise_enter' and name in ('do_refresh_card', 'gather_card_state'):
                phase = 'pin_' + name
            elif module == 'execution_identity' and name in ('begin', 'finish'):
                phase = 'execution_journal'
            elif module == 'session_flow' and name == 'step':
                phase = 'transition'
            if phase:
                self.profile_frames[id(frame)] = self.begin(phase, module + '.' + name)
        elif event == 'return':
            token = self.profile_frames.pop(id(frame), None)
            if token is not None:
                self.end(token)

    def install(self):
        recorder = self
        connect = sqlite3.connect

        def sql_phase(sql):
            word = str(sql).lstrip().split(None, 1)
            word = word[0].upper() if word else 'EMPTY'
            return ('db_read' if word in ('SELECT', 'EXPLAIN') else
                    'db_write' if word in ('INSERT', 'UPDATE', 'DELETE', 'REPLACE',
                                          'CREATE', 'ALTER', 'DROP') else 'db_statement'), word

        def statement(fn, sql, *args, **kwargs):
            phase, word = sql_phase(sql)
            # Caller location identifies the lookup without logging its SQL/data.
            frame = sys._getframe(2)
            while frame.f_code.co_filename == __file__ and frame.f_back:
                frame = frame.f_back
            caller = '%s:%s' % (os.path.basename(frame.f_code.co_filename), frame.f_lineno)
            return recorder.wrap(phase, word + '@' + caller, fn)(sql, *args, **kwargs)

        class Cursor(sqlite3.Cursor):
            def execute(self, sql, *args, **kwargs):
                return statement(super().execute, sql, *args, **kwargs)

            def executemany(self, sql, *args, **kwargs):
                return statement(super().executemany, sql, *args, **kwargs)

            def executescript(self, sql, *args, **kwargs):
                return recorder.wrap('db_statement', 'executescript', super().executescript)(sql, *args, **kwargs)

            def fetchone(self):
                return recorder.wrap('db_fetch', 'fetchone', super().fetchone)()

            def fetchmany(self, *args, **kwargs):
                return recorder.wrap('db_fetch', 'fetchmany', super().fetchmany)(*args, **kwargs)

            def fetchall(self):
                return recorder.wrap('db_fetch', 'fetchall', super().fetchall)()

            def __next__(self):
                return recorder.wrap('db_fetch', 'next', super().__next__)()

        cursor_types = {}

        class Connection(sqlite3.Connection):
            def cursor(self, factory=None):
                factory = factory or Cursor
                if not issubclass(factory, Cursor):
                    if factory not in cursor_types:
                        cursor_types[factory] = type('TimedCursor', (Cursor, factory), {})
                    factory = cursor_types[factory]
                return super().cursor(factory)

            def execute(self, sql, *args, **kwargs):
                return self.cursor().execute(sql, *args, **kwargs)

            def executemany(self, sql, *args, **kwargs):
                return self.cursor().executemany(sql, *args, **kwargs)

            def executescript(self, sql, *args, **kwargs):
                return self.cursor().executescript(sql, *args, **kwargs)

            def commit(self):
                return recorder.wrap('db_write', 'commit', super().commit)()

            def rollback(self):
                return recorder.wrap('db_write', 'rollback', super().rollback)()

            def __exit__(self, *args):
                return recorder.wrap('db_write', 'transaction_exit', super().__exit__)(*args)

            def close(self):
                return recorder.wrap('db_close', 'close', super().close)()

        def timed_connect(*args, **kwargs):
            # Respect an explicitly requested Connection implementation.
            if len(args) < 6 and 'factory' not in kwargs:
                kwargs['factory'] = Connection
            return recorder.wrap('db_connect', 'connect', connect)(*args, **kwargs)

        run = subprocess.run

        def timed_run(*args, **kwargs):
            argv = args[0] if args else kwargs.get('args', [])
            argv = [argv] if isinstance(argv, (str, bytes)) else argv
            name = os.path.basename(os.fsdecode(argv[0])) if argv else 'unknown'
            if name.startswith('python') and len(argv) > 1:
                name += ':' + os.path.basename(str(argv[1]))
            # Allowlisted flags only; never record text, token or callback args.
            operation = next((flag for flag in ('--capabilities', '--edit', '--delete', '--text')
                              if flag in argv), '')
            phase = 'telegram' if name.endswith('push.sh') or operation else 'external'
            token = recorder.begin(phase, name + ':' + operation)
            outcome = 'error'
            recorder.run_depth += 1
            try:
                result = run(*args, **kwargs)
                outcome = result.returncode
                return result
            finally:
                recorder.run_depth -= 1
                recorder.end(token, outcome)
                recorder.external_calls.append(dict(phase=phase, name=token[1],
                    rc=outcome, elapsed_ms=round((time.perf_counter() - token[2]) * 1000, 3)))

        popen = subprocess.Popen

        class Popen(popen):
            def __init__(self, args, *a, **kw):
                # run() already times its child through completion. A direct
                # Popen (e.g. a timer worker) contributes only its launch cost.
                if recorder.run_depth:
                    super().__init__(args, *a, **kw)
                    return
                argv = [args] if isinstance(args, (str, bytes)) else args
                name = 'spawn:' + os.path.basename(os.fsdecode(argv[0]))
                token = recorder.begin('external', name)
                outcome = 'error'
                try:
                    super().__init__(args, *a, **kw)
                    outcome = 'spawned'
                finally:
                    recorder.end(token, outcome)
                    recorder.external_calls.append(dict(phase='external', name=name,
                        rc=outcome, elapsed_ms=round((time.perf_counter() - token[2]) * 1000, 3)))

        flock = fcntl.flock

        def timed_flock(fd, operation):
            if operation & fcntl.LOCK_UN:
                return flock(fd, operation)
            return recorder.wrap('lock_wait', 'flock', flock)(fd, operation)

        self.patch(sqlite3, 'connect', timed_connect)
        self.patch(subprocess, 'run', timed_run)
        self.patch(subprocess, 'Popen', Popen)
        self.patch(fcntl, 'flock', timed_flock)
        self.old_profile = sys.getprofile()
        self.phases['startup_import'] = time.perf_counter() - self.started
        sys.setprofile(self.profile)

    def finish(self, rc):
        sys.setprofile(self.old_profile)
        for obj, name, original in reversed(self.restore):
            setattr(obj, name, original)
        total = (time.perf_counter() - self.started) * 1000
        phases = {key: value * 1000 for key, value in self.phases.items()}
        phases['unattributed'] = max(0.0, total - sum(phases.values()))
        record = dict(schema='health.flow_tap_timing.v1', tap=self.tap, pid=os.getpid(),
                      clock_scope='python_entry_to_before_log_write',
                      rc=rc, total_ms=round(total, 3),
                      phase_ms={k: round(v, 3) for k, v in sorted(phases.items())},
                      unattributed_ms=round(phases['unattributed'], 3),
                      operations=list(self.rows.values()), external_calls=self.external_calls)
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            # One append/write per tap; diagnostic failures never fail a tap.
            line = (json.dumps(record, separators=(',', ':')) + '\n').encode()
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        except OSError:
            pass


def start(started, callback, root):
    path = os.environ.get('WARG_TAP_TIMING_LOG') or os.path.join(root, 'logs', 'flow-tap-timing.jsonl')
    recorder = Recorder(started, callback, path)
    recorder.install()
    return recorder
