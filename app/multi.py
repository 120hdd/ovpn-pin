"""Several exits at once, each on a port of its own.

The main connection is one worker on one port with Windows pointed at it.
This is more of the same worker, started the same way, on other ports - and
pointed at by nothing. A browser profile, a download manager or a script is
told `127.0.0.1:<port>` and goes out through that exit; everything else on
the machine is left exactly where it was.

What is kept between runs is the list: which config on which port. Whether
one is running is never stored - it is read off the record every worker
writes for itself (see read_states in core/ovpn-proxy.py), so a worker
that was killed outside the app reads as stopped rather than as running.

Loopback only. Share on Wi-Fi is about the main connection and comes with
its own password; these ports are for programs on this PC.
"""
import os
import socket
import subprocess
import threading
import time

import paths

MAX_SLOTS = 12
PORT_MIN, PORT_MAX = 1024, 65535
FIRST_PORT = 9101
START_SECONDS = 20


class Refused(Exception):
    """A request the list will not take, in words for the window."""

    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


def clean_port(value):
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        raise Refused('A port is a number.', 'port')
    if not PORT_MIN <= port <= PORT_MAX:
        raise Refused(f'Use a port from {PORT_MIN} to {PORT_MAX}.', 'port')
    return port


def bindable(port, host=paths.LOOPBACK_HOST):
    """Whether nothing is listening on the port right now."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        # Without SO_EXCLUSIVEADDRUSE Windows lets a second bind succeed on a
        # port that something else holds with SO_REUSEADDR.
        if os.name == 'nt':
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


class Multi:
    """The list, and the workers behind it.

    `find(file)` turns a config's file name into the Server it is, or None
    when it is no longer there; the caller decides which folders count.
    """

    def __init__(self, engine, settings, save, find, px=None, relay=None):
        self.engine = engine
        # Brings the person's relay up and answers (host, port) to dial a
        # slot's exit through; raises Refused when it cannot. None when this
        # copy has no relay at all.
        self._relay = relay
        # core/ovpn-proxy.py, as engine.py loads it.
        self.px = px if px is not None else engine.px
        self._settings = settings
        self._save = save
        self._find = find
        self.lock = threading.RLock()
        self.children = {}      # port -> Popen, reaped on stop
        self.errors = {}        # port -> why the last start failed
        self.starting = set()

    # -- the list ------------------------------------------------------------

    def slots(self):
        out = []
        for s in self._settings.get('multi') or []:
            try:
                out.append({'file': str(s['file']), 'port': int(s['port']),
                            'relay': bool(s.get('relay'))})
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def _put(self, slots):
        self._settings['multi'] = slots
        self._save(self._settings)

    def _slot(self, port):
        port = int(port)
        return next((s for s in self.slots() if s['port'] == port), None)

    def _check_port(self, port, ignore=None):
        port = clean_port(port)
        if port == int(self.engine.port):
            raise Refused(f'{port} is the main connection\'s port.', 'port')
        if any(s['port'] == port and s['port'] != ignore for s in self.slots()):
            raise Refused(f'{port} is already in the list.', 'port')
        return port

    def free_port(self):
        taken = {s['port'] for s in self.slots()} | {int(self.engine.port)}
        port = FIRST_PORT
        while port <= PORT_MAX and (port in taken or not bindable(port)):
            port += 1
        return port

    def add(self, file, port=None, relay=False):
        with self.lock:
            slots = self.slots()
            if len(slots) >= MAX_SLOTS:
                raise Refused(f'At most {MAX_SLOTS} at once.')
            if not self._find(file):
                raise Refused(f'{file} is no longer in the list.')
            if relay and self._relay is None:
                raise Refused('There is no relay to go through.')
            port = self.free_port() if port in (None, '') else self._check_port(port)
            slots.append({'file': file, 'port': port, 'relay': bool(relay)})
            self._put(slots)
            return {'file': file, 'port': port, 'relay': bool(relay)}

    def set_relay(self, port, on):
        """Through the relay or straight to the exit. Only while stopped,
        like the port: a running worker has already dialled its exit."""
        with self.lock:
            port = int(port)
            if self.running(port) or port in self.starting:
                raise Refused('Stop it first, then change how it goes.')
            if on and self._relay is None:
                raise Refused('There is no relay to go through.')
            slots = self.slots()
            if not any(s['port'] == port for s in slots):
                raise Refused('That row is not in the list any more.')
            for s in slots:
                if s['port'] == port:
                    s['relay'] = bool(on)
            self._put(slots)
            self.errors.pop(port, None)

    def stop_relayed(self):
        """Stop the ports that go through the relay: it is about to go away
        or change, and what they dial through goes with it."""
        for s in self.slots():
            if s.get('relay'):
                try:
                    self.stop(s['port'])
                except Exception:
                    pass

    def set_port(self, old, new):
        with self.lock:
            old = int(old)
            if self.running(old) or old in self.starting:
                raise Refused('Stop it first, then change the port.', 'port')
            new = self._check_port(new, ignore=old)
            slots = self.slots()
            for s in slots:
                if s['port'] == old:
                    s['port'] = new
            self._put(slots)
            self.errors.pop(old, None)
            return new

    def remove(self, port):
        port = int(port)
        self.stop(port)
        with self.lock:
            self._put([s for s in self.slots() if s['port'] != port])
            self.errors.pop(port, None)

    # -- running -------------------------------------------------------------

    def _record(self, port):
        return self.px.read_state(port)

    def _kill(self, rec):
        self.px.kill(rec['pid'])

    def _traffic(self, port):
        return self.px.read_traffic(port)

    def _launch(self, ip, host, port, auth, via=None):
        out_path = os.path.join(paths.STATE_DIR, f'proxy-{port}.out')
        os.makedirs(paths.STATE_DIR, exist_ok=True)
        argv = paths.worker_argv(ip, host, port, auth,
                                 listen=paths.LOOPBACK_HOST,
                                 via=via or getattr(self.engine, 'via', None))
        env = dict(os.environ)
        # Never shared, so never handed the Wi-Fi password either.
        env.pop(self.px.LAN_PASSWORD_ENV, None)
        flags = 0x08 | 0x200 if os.name == 'nt' else 0   # DETACHED, NEW_GROUP
        with open(out_path, 'w', encoding='utf-8') as out:
            child = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=out,
                stderr=subprocess.STDOUT, creationflags=flags, env=env)
        return child, out_path

    def _wait(self, child, out_path, port):
        for _ in range(START_SECONDS * 4):
            rec = self._record(port)
            if rec and rec['pid'] == child.pid:
                return rec
            if child.poll() is not None:
                break
            time.sleep(0.25)
        said = ''
        if out_path:
            try:
                with open(out_path, encoding='utf-8') as f:
                    said = f.read().strip()
            except OSError:
                pass
        if child.poll() is None:
            try:
                self.px.kill(child.pid)
            except Exception:
                pass
        if 'cannot listen on' in said:
            raise Refused(f'Something else is listening on {port}. '
                          'Choose another port.', 'port')
        last = said.splitlines()[-1] if said else ''
        raise Refused(f'It did not come up. {last}'.strip())

    def running(self, port, slot=None):
        """The worker record on that port, when it is this slot's exit."""
        rec = self._record(port)
        if not rec:
            return None
        slot = slot or self._slot(port)
        server = self._find(slot['file']) if slot else None
        if server is None:
            return None
        try:
            ip, _ = self.px.read_config(server.path)
        except BaseException:
            return None
        return rec if rec.get('ip') == ip else None

    def start(self, port):
        port = int(port)
        try:
            ip, host, auth = self._prepare(port)
        except Refused as e:
            # Kept for the row, so it says why rather than only flashing it.
            self.errors[port] = str(e)
            raise
        if ip is None:
            return
        via = None
        try:
            slot = self._slot(port)
            if slot and slot.get('relay'):
                if self._relay is None:
                    raise Refused('There is no relay to go through.')
                # Outside the lock: bringing the relay up can take seconds.
                via = self._relay()
        except Refused as e:
            self.errors[port] = str(e)
            self.starting.discard(port)
            raise
        try:
            child, out_path = self._launch(ip, host, port, auth, via=via)
            self.children[port] = child
            self._wait(child, out_path, port)
        except Refused as e:
            self.errors[port] = str(e)
            self.children.pop(port, None)
            raise
        except Exception as e:
            self.errors[port] = str(e)
            self.children.pop(port, None)
            raise Refused(str(e))
        finally:
            self.starting.discard(port)

    def _prepare(self, port):
        """Everything start() checks before a worker exists. (ip, host, auth),
        or (None, None, None) when there is nothing to do; the port is in
        `starting` on the way out unless it is the latter."""
        with self.lock:
            slot = self._slot(port)
            if not slot:
                raise Refused('That row is not in the list any more.')
            if self.running(port, slot) or port in self.starting:
                return None, None, None
            server = self._find(slot['file'])
            if server is None:
                raise Refused(f'{slot["file"]} is no longer in the list.')
            if port == int(self.engine.port):
                raise Refused(f'{port} is the main connection\'s port.', 'port')
            if self._record(port) or not bindable(port):
                raise Refused(f'Something else is listening on {port}. '
                              'Choose another port.', 'port')
            try:
                ip, host = self.px.read_config(server.path)
            except BaseException:
                raise Refused(f'{slot["file"]} could not be read.')
            auth = self.engine.auth_file_for(server)
            try:
                self.engine.read_auth(auth)
            except RuntimeError:
                import accounts
                who = accounts.LABELS.get(server.provider, server.provider)
                raise Refused(f'Sign in to {who} first, in Accounts.')
            self.starting.add(port)
            self.errors.pop(port, None)
            return ip, host, auth

    def stop(self, port):
        port = int(port)
        rec = self.running(port)
        if rec:
            try:
                self._kill(rec)
            except Exception:
                pass
        child = self.children.pop(port, None)
        if child is not None:
            try:
                child.wait(timeout=5)
            except Exception:
                pass
        # A worker killed with /F leaves its line and its meter behind.
        try:
            self.px.put_states(self.px.read_states())
        except Exception:
            pass
        try:
            os.remove(self.px.traffic_path(port))
        except OSError:
            pass

    def stop_all(self):
        for s in self.slots():
            try:
                self.stop(s['port'])
            except Exception:
                pass

    def ports(self):
        """Ports with a worker of ours behind them right now."""
        return {s['port'] for s in self.slots() if self.running(s['port'], s)}

    def status(self):
        rows = []
        for s in self.slots():
            port = s['port']
            row = {'file': s['file'], 'port': port, 'known': bool(self._find(s['file'])),
                   'relay': bool(s.get('relay'))}
            if port in self.starting:
                row['state'] = 'starting'
            elif self.running(port, s):
                row['state'] = 'on'
                got = self._traffic(port) or {}
                stale = (time.time() - float(got.get('at') or 0)) > 5
                row['traffic'] = {
                    'up': int(got.get('up') or 0),
                    'down': int(got.get('down') or 0),
                    'upRate': 0.0 if stale else float(got.get('up_bps') or 0),
                    'downRate': 0.0 if stale else float(got.get('down_bps') or 0),
                }
            elif port in self.errors:
                row['state'] = 'failed'
                row['error'] = self.errors[port]
            else:
                row['state'] = 'off'
            rows.append(row)
        return rows
