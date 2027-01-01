"""EqualizerAPP: подбор звука микрофона для EqualizerAPO. Запуск: python app.py

Локальный сервер только для этого компьютера + страница в браузере. Голос никуда не отправляется.
"""
import argparse, glob, json, os, queue, re, secrets, shutil, subprocess, sys, tempfile, threading, time, urllib.request, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
import apo, engine, mic
from engine import Problem

HERE = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
PORT, MAX_UPLOAD = 8317, 48000 * 8 * 300
TOKEN = secrets.token_hex(16)


class Engine:
    """Рабочий процесс со звуком. Если плагин его уронит, запускаем новый и загружаем запись снова."""
    def __init__(self, plugins, tmp, log, tag): self.args, self.log, self.p, self.loaded, self.lock = [plugins, tmp, tag], log, None, None, threading.Lock()

    def start(self):
        exe = [sys.executable] if getattr(sys, 'frozen', False) else [sys.executable, os.path.abspath(__file__)]
        self.p = subprocess.Popen(exe + ['--worker'] + self.args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log, text=True, encoding='utf-8', creationflags=0x08000000)

    def send(self, cmd, args):
        self.p.stdin.write(json.dumps(dict(cmd=cmd, args=args)) + '\n'); self.p.stdin.flush()
        t = threading.Timer(60, self.p.kill); t.start()          # плагин мог зависнуть
        try: l = self.p.stdout.readline()
        finally: t.cancel()
        if not l: raise OSError
        return json.loads(l)

    def call(self, cmd, **args):
        with self.lock:
            if cmd == 'load': self.loaded = args['path']           # запоминаем сразу: после падения загрузим снова
            try:
                if not self.p or self.p.poll() is not None:
                    self.start()
                    if self.loaded and cmd != 'load': self.send('load', dict(path=self.loaded))
                r = self.send(cmd, args)
            except OSError:
                if self.p: self.p.kill()
                raise Problem('Один из звуковых плагинов упал или завис. Запись сохранена, попробуй ещё раз или выключи шумодав')
            if 'error' in r: raise Problem(r['error'])
            return r['ok']

    def close(self):
        if self.p and self.p.poll() is None: self.p.kill(); self.p.wait()


class Pool:
    """Три одинаковых рабочих процесса: варианты для быстрого переключения готовятся одновременно."""
    def __init__(self, *a):
        self.all = [Engine(*a, t) for t in 'abc']; self.free = queue.LifoQueue(); [self.free.put(e) for e in self.all]; self.loading = threading.Lock()

    def call(self, cmd, **args):
        e = self.free.get()
        try: return e.call(cmd, **args)
        finally: self.free.put(e)

    def load(self, path):
        with self.loading:
            es = [self.free.get() for _ in self.all]              # ждём, пока все закончат со старой записью
            try: r = es[0].call('load', path=path)
            except BaseException: [self.free.put(e) for e in es]; raise
        def rest(e):
            try:
                if e is not es[0]: e.call('load', path=path); e.call('warm')
            except Problem: pass                                  # та же ошибка покажется при расчёте варианта
            finally: self.free.put(e)
        for e in es: threading.Thread(target=rest, args=(e,), daemon=True).start()
        return r

    def close(self): [e.close() for e in self.all]


class App:
    def __init__(self, data, config_dir=None):
        for d in glob.glob(os.path.join(glob.escape(tempfile.gettempdir()), 'EqualizerAPP_*')):     # голос после аварийного закрытия не храним
            if time.time() - os.path.getmtime(d) > 86400: shutil.rmtree(d, ignore_errors=True)
        self.data = data; os.makedirs(data, exist_ok=True); self.tmp = tempfile.mkdtemp(prefix='EqualizerAPP_'); self.log = open(os.path.join(data, 'log.txt'), 'w', encoding='utf-8')
        self.apo = apo.Apo(data, config_dir); self.test_config = bool(config_dir); self.recovered, self.start_error = False, None
        try: self.recovered = self.apo.ok and self.apo.recover()
        except Problem as e: self.start_error = str(e)
        self.engine = Pool(self.apo.plugins, self.tmp, self.log); self.presets_file = os.path.join(data, 'presets.json')
        self.rec = dict(state='idle'); self.stop = threading.Event(); self.texts = {}; self.nrec = 0; self.seen = time.monotonic(); self.busy = threading.Lock()

    def mic_name(self, guid):
        n = next((d['name'] for d in mic.devices() if d['guid'] == guid), None)
        if not n: raise Problem('Микрофон не найден. Возможно, он отключён')
        return n

    def presets(self):
        try:
            with open(self.presets_file, encoding='utf-8') as f: return json.load(f)
        except (FileNotFoundError, ValueError): return []

    def save_presets(self, p):
        t = self.presets_file + '.tmp'
        with open(t, 'w', encoding='utf-8') as f: json.dump(p, f, ensure_ascii=False, indent=1)
        os.replace(t, self.presets_file)

    def load(self, x):
        self.nrec += 1; p = os.path.join(self.tmp, f'rec{self.nrec}.npy'); np.save(p, np.asarray(x, 'f4')); return self.engine.load(p)

    # ---------- команды страницы ----------
    def do_state(self):
        s = self.apo.status(); d = self.apo.plugins
        return dict(apo=s, test=self.test_config, mics=mic.devices(), noise=os.path.exists(os.path.join(d, engine.NOISE_DLL)), limiter=os.path.exists(os.path.join(d, engine.LIMIT_DLL)), plugins=d,
                    presets=self.presets(), recovered=self.recovered, error=self.start_error or s['error'], backups=self.apo.backups)

    def spawn(self, f):
        if not self.busy.acquire(blocking=False): raise Problem('Запись уже идёт')
        self.stop.clear(); self.rec = dict(state='prepare')
        def go():
            try: r = f(); self.rec = dict(state='done', **r)
            except (Problem, OSError) as e: self.rec = dict(state='error', error=str(e))
            except Exception as e: self.rec = dict(state='error', error=f'Внутренняя ошибка: {e}'); print(repr(e), file=self.log, flush=True)
            finally: self.busy.release()
        threading.Thread(target=go).start(); return {}

    def tick(self, t, lev): self.rec = dict(state='recording', t=t, level=lev); self.seen = time.monotonic()

    def do_record(self, guid, seconds=25):
        self.mic_name(guid); seconds = min(60, max(5, float(seconds)))
        def f():
            with self.apo.bypass(guid):
                time.sleep(.8)                                    # APO нужно время, чтобы перечитать конфиг
                x = mic.record(guid, seconds + .4, self.stop.is_set, self.tick)
            self.rec = dict(state='analyse'); return dict(info=self.load(x[19200:]))     # щелчок в начале выбрасываем
        return self.spawn(f)

    def do_check(self, guid):
        """Живая проверка: посреди записи убавляем громкость на 40 дБ. Если APO работает, запись станет тише."""
        self.mic_name(guid)
        def f():
            with self.apo.bypass(guid) as put:
                time.sleep(.8); done = []
                def tick(t, lev):
                    self.tick(t, lev)
                    if t >= 3 and not done: done.append(1); put(b'Preamp: -40 dB\r\n')
                x = mic.record(guid, 6, self.stop.is_set, tick)
            if len(x) < 48000 * 5.9: raise Problem('Проверка остановлена')
            r = lambda a, b: float(engine.db(np.sqrt((x[int(a * 48000):int(b * 48000)] ** 2).mean(0).max())))
            a, b = r(.5, 2.9), r(4, 6); return dict(check='silent' if a < -65 else 'works' if a - b > 20 else 'off' if a - b < 8 else 'unclear', drop=round(a - b, 1))
        return self.spawn(f)

    def do_record_status(self): return self.rec
    def do_record_stop(self): self.stop.set(); return {}

    def do_current(self, guid):
        """Нынешний звук этого микрофона в APO, если мы умеем его точно повторить."""
        try:
            t = self.apo.current(guid, self.mic_name(guid))
            if not engine.stages(t): return dict(text=None, why='В APO для этого микрофона сейчас нет обработки')
            return dict(text=t, base=engine.split_current(t))
        except Problem as e: return dict(text=None, why=f'Нынешний звук из APO не получится повторить: {e}')

    def do_render(self, items):
        r = self.engine.call('render', items=items)
        for i in r:
            if i['text']: self.texts[i['id']] = i['text']
            i.pop('text')
        return r

    def do_round(self, base=None, scale=1, seen=()): return self.engine.call('round', base=base, scale=min(2.5, max(.5, float(scale))), seen=list(seen))

    def do_install(self, guid, id, name):
        self.mic_name(guid)
        if id not in self.texts: raise Problem('Сначала послушай этот вариант')
        if self.busy.locked(): raise Problem('Дождись конца записи')
        return dict(backup=self.apo.install_preset(guid, self.texts[id], str(name)[:60]))

    def do_undo(self, force=False): return self.apo.undo(bool(force))
    def do_remove(self): self.apo.remove(); return {}

    def do_save(self, preset):
        p = engine.clean_preset(preset); self.save_presets([q for q in self.presets() if q['name'] != p['name']] + [p]); return self.presets()

    def do_delete(self, name): self.save_presets([q for q in self.presets() if q['name'] != name]); return self.presets()
    def do_ping(self): return dict(app='EqualizerAPP')

    def close(self):
        self.stop.set()
        with self.busy: pass                                      # дождаться, пока запись вернёт конфиг на место
        self.engine.close(); self.log.close(); shutil.rmtree(self.tmp, ignore_errors=True)


def handler(app, port):
    hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}

    class H(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *a): pass

        def out(self, code, body, kind='application/json; charset=utf-8'):
            if not isinstance(body, bytes): body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code); self.send_header('Content-Type', kind); self.send_header('Content-Length', str(len(body))); self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Frame-Options', 'DENY'); self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            if self.headers.get('Host') not in hosts: return self.out(403, {})
            if self.path == '/':
                with open(os.path.join(HERE, 'web', 'index.html'), encoding='utf-8') as f: return self.out(200, f.read().replace('__TOKEN__', TOKEN).encode(), 'text/html; charset=utf-8')
            if self.path == '/ping': return self.out(200, app.do_ping())
            if m := re.fullmatch(r'/audio/([abc]\d+)\.wav', self.path):
                try:
                    with open(os.path.join(app.tmp, m[1] + '.wav'), 'rb') as f: return self.out(200, f.read(), 'audio/wav')
                except FileNotFoundError: pass
            self.out(404, {})

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            if self.headers.get('Host') not in hosts or self.headers.get('X-Token') != TOKEN or n > MAX_UPLOAD: self.close_connection = True; return self.out(403, dict(error='Страница устарела. Обнови её'))
            body = self.rfile.read(n); app.seen = time.monotonic(); cmd = self.path[5:] if self.path.startswith('/api/') else ''
            try:
                if cmd == 'upload':
                    x = np.frombuffer(body, '<f4').reshape(-1, 2)
                    if not np.isfinite(x).all(): raise Problem('Файл повреждён')
                    return self.out(200, app.load(x))
                f = getattr(app, 'do_' + cmd, None) if re.fullmatch('[a-z_]+', cmd) else None
                if not f: return self.out(404, dict(error='Нет такой команды'))
                self.out(200, f(**json.loads(body or b'{}')))
            except (Problem, OSError) as e: self.out(400, dict(error=str(e)))
            except (TypeError, ValueError, KeyError) as e: print(repr(e), file=app.log, flush=True); self.out(400, dict(error='Некорректный запрос'))
    return H


def fail(text):
    import ctypes; ctypes.windll.user32.MessageBoxW(None, text, 'EqualizerAPP', 0x10)


def main():
    if sys.argv[1:2] == ['--worker']: return engine.main(*sys.argv[2:5])
    ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=PORT); ap.add_argument('--config-dir', help='папка с копией конфига, для проверки'); ap.add_argument('--data', default=os.path.join(os.path.expanduser('~'), 'EqualizerAPP'))
    ap.add_argument('--no-browser', action='store_true'); a = ap.parse_args(); url = f'http://127.0.0.1:{a.port}/'
    try:                                                          # уже запущено: просто открыть страницу
        if json.load(urllib.request.urlopen(url + 'ping', timeout=1)).get('app') == 'EqualizerAPP': webbrowser.open(url); return
    except (OSError, ValueError): pass
    ThreadingHTTPServer.allow_reuse_address = False; ThreadingHTTPServer.daemon_threads = True
    try: srv = ThreadingHTTPServer(('127.0.0.1', a.port), BaseHTTPRequestHandler)
    except OSError: return fail(f'Порт {a.port} занят другой программой. Закрой её или перезагрузи компьютер.')
    try: app = App(a.data, a.config_dir)
    except OSError as e: return fail(f'Не получилось запуститься: {e}')
    if sys.stderr is None: sys.stderr = app.log                   # запуск без консоли
    srv.RequestHandlerClass = handler(app, a.port)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not a.no_browser: webbrowser.open(url)
    try:
        while a.no_browser or time.monotonic() - app.seen < 300: time.sleep(1)     # страницу закрыли: через 5 минут выключаемся
    except KeyboardInterrupt: pass
    finally: srv.shutdown(); app.close()


if __name__ == '__main__': main()
