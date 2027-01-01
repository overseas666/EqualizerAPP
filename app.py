"""EqualizerAPP: подбор звука микрофона для EqualizerAPO. Запуск: python app.py

Своё окно (WebView2, часть Windows), внутри страница с локального сервера. Голос никуда не отправляется.
"""
import argparse, ctypes, glob, json, os, queue, re, secrets, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import numpy as np
import apo, engine, mic, update
from engine import Problem

HERE = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
PORT, MAX_UPLOAD = 8317, 48000 * 8 * 300
TOKEN = secrets.token_hex(16)
FROZEN = getattr(sys, 'frozen', False)
# по этому числу новая копия узнаёт, что уже запущена старая
VERSION = int(os.path.getmtime(sys.executable)) if FROZEN else max(int(os.path.getmtime(os.path.join(HERE, f))) for f in ('web/index.html', 'app.py', 'engine.py', 'apo.py', 'mic.py', 'update.py') if os.path.exists(os.path.join(HERE, f)))


class Engine:
    """Рабочий процесс со звуком. Если плагин его уронит, запускаем новый и загружаем запись снова."""
    def __init__(self, plugins, tmp, log, tag): self.args, self.log, self.p, self.loaded, self.lock = [plugins, tmp, tag], log, None, None, threading.Lock()

    def start(self):
        exe = [sys.executable] if FROZEN else [sys.executable, os.path.abspath(__file__)]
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
        self.rec = dict(state='idle'); self.stop = threading.Event(); self.texts = {}; self.nrec = 0; self.busy = threading.Lock(); self.quit = False; self.new = None; self.window = None

    def mic_name(self, guid):
        n = next((d['name'] for d in mic.devices() if d['guid'] == guid), None)
        if not n: raise Problem('Микрофон не найден. Возможно, он отключён')
        return n

    def presets(self):
        try:
            with open(self.presets_file, encoding='utf-8') as f: return json.load(f)
        except FileNotFoundError: return []
        except ValueError: shutil.copy(self.presets_file, self.presets_file + '.broken'); return []     # не теряем то, что не прочиталось

    def save_presets(self, p):
        t = self.presets_file + '.tmp'
        with open(t, 'w', encoding='utf-8') as f: json.dump(p, f, ensure_ascii=False, indent=1)
        os.replace(t, self.presets_file)

    def load(self, x):
        """Новая запись: проверяем, отдаём звуковым процессам и запоминаем до следующей, чтобы не записывать голос каждый раз."""
        self.nrec += 1; p = os.path.join(self.tmp, f'rec{self.nrec}.npy'); np.save(p, np.asarray(x, 'f4')); r = self.engine.load(p)
        old = self.recordings(); i = str(time.time_ns()); d = os.path.join(self.data, f'recording_{i}.npy')
        try: shutil.copyfile(p, d + '.tmp'); os.replace(d + '.tmp', d)
        except OSError as e: print(repr(e), file=self.log, flush=True); return dict(r, rec=None)          # не запомнилось: работать можно и так
        for f in old: os.remove(f)
        return dict(r, rec=i)

    def recordings(self): return sorted(glob.glob(os.path.join(glob.escape(self.data), 'recording_*.npy')))

    # ---------- команды страницы ----------
    def do_state(self):
        s = self.apo.status(); d = self.apo.plugins
        return dict(apo=s, test=self.test_config, mics=[dict(m, apo=apo.attached(m['guid'])) for m in mic.devices()], noise=os.path.exists(os.path.join(d, engine.NOISE_DLL)), limiter=os.path.exists(os.path.join(d, engine.LIMIT_DLL)), plugins=d,
                    presets=self.presets(), recovered=self.recovered, last=bool(self.recordings()), version=VERSION, app=update.CURRENT, fx={k: v[0] for k, v in engine.FX.items()}, tilt=dict(warm=engine.WARM, clear=engine.CLEAR), error=self.start_error or s['error'], backups=self.apo.backups)

    def do_picker(self):
        """Открыть окно APO, где отмечают микрофоны. Права администратора Windows спросит сама."""
        p = self.apo.picker()
        if not p: raise Problem('Не нашёл окно выбора устройств EqualizerAPO. Поищи его в меню «Пуск»: Device Selector или Configurator')
        if ctypes.windll.shell32.ShellExecuteW(None, 'open', p, None, self.apo.install, 1) <= 32: raise Problem('Окно выбора устройств не открылось. Нажми «Да», когда Windows спросит разрешение')
        return {}

    def spawn(self, f):
        if not self.busy.acquire(blocking=False): raise Problem('Запись уже идёт')
        self.stop.clear(); self.rec = dict(state='prepare')
        def go():
            try: r = f(); self.rec = dict(state='done', **r)
            except (Problem, OSError) as e: self.rec = dict(state='error', error=str(e))
            except Exception as e: self.rec = dict(state='error', error=f'Внутренняя ошибка: {e}'); print(repr(e), file=self.log, flush=True)
            finally: self.busy.release()
        threading.Thread(target=go).start(); return {}

    def tick(self, t, lev): self.rec = dict(state='recording', t=t, level=lev)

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

    def do_resume(self):
        """Последняя запись из прошлого раза."""
        self.idle(); f = self.recordings()
        if not f: raise Problem('Прошлой записи нет')
        self.nrec += 1; p = os.path.join(self.tmp, f'rec{self.nrec}.npy'); shutil.copyfile(f[-1], p)
        try: return dict(self.engine.load(p), rec=re.search(r'_(\d+)\.npy$', f[-1])[1])
        except Problem: raise Problem('Прошлая запись не читается. Запиши голос ещё раз')

    def do_forget(self):
        for f in self.recordings(): os.remove(f)
        return {}

    def do_current(self, guid):
        """Нынешний звук этого микрофона в APO, если мы умеем его точно повторить."""
        try:
            t = '\n'.join(self.apo.current(guid, self.mic_name(guid)).splitlines()); chain = engine.describe(t)
            r = dict(text=None, chain=chain, cleared=self.apo.cleared(guid), saved=next((p['name'] for p in self.presets() if t in (p.get('text'), p.get('ready'))), None))
            m = re.match(r'# EqualizerAPP: (.+)', t); r['title'] = m[1] if m and chain else None
        except Problem as e: return dict(text=None, chain=[], why=str(e), error=str(e))
        if not chain: return dict(r, why='В APO для этого микрофона сейчас нет обработки')
        try: return dict(r, text=t, base=engine.split_current(t))
        except Problem as e: return dict(r, why=f'Нынешний звук из APO не получится повторить: {e}')

    def do_stash(self, guid, name):
        """Сохранить нынешний пресет микрофона слово в слово и только потом снять его."""
        self.idle(); t = '\n'.join(self.apo.current(guid, self.mic_name(guid)).splitlines()); ps = self.presets()
        if not engine.describe(t): raise Problem('У этого микрофона сейчас нет обработки, сохранять нечего')
        have = next((p['name'] for p in ps if t in (p.get('text'), p.get('ready'))), None); name = have or re.sub(r'\s+', ' ', str(name)).strip()[:50] or 'Мой пресет'
        if not have:
            used, n, k = {p['name'] for p in ps}, name, 2
            while n in used: n = f'{name} {k}'; k += 1
            name = n
            try: p = engine.clean_preset(engine.split_current(t))
            except Problem: p = dict(locked=True)                 # необычные строки: вернуть можно, подстраивать нельзя
            self.save_presets(ps + [dict(p, name=name, text=t, chain=engine.describe(t))])
            if not any(p['name'] == name and p.get('text') == t for p in self.presets()): raise Problem('Пресет не сохранился, поэтому из APO я его не убираю')
        self.apo.clear(guid, name); return dict(name=name)

    def do_restore(self, guid, name):
        self.idle(); self.mic_name(guid); p = next((p for p in self.presets() if p['name'] == name and (p.get('text') or p.get('ready'))), None)
        if not p: raise Problem(f'Пресет «{name}» не найден')
        t = (p.get('text') or p['ready']) + '\n'; self.sounds(t); self.apo.install_preset(guid, t, name); return {}

    def idle(self):
        if self.busy.locked(): raise Problem('Дождись конца записи')

    def do_render(self, items):
        r = self.engine.call('render', items=items)
        for i in r:
            if i['text']: self.texts[i['id']] = i['text']
            i.pop('text')
        return r

    def sounds(self, text):
        """Эху и залу нужны файлы отзвука рядом с config.txt, голосам огра и тролля свой плагин. Кладём их раньше, чем пресет."""
        if engine.VOICE_DLL in text and not self.test_config and not os.path.exists(os.path.join(self.apo.plugins, engine.VOICE_DLL)): self.voice()
        for n in engine.impulses(text):
            if not all(os.path.exists(self.apo.path(f'EqualizerAPP_{n}_{sr}.wav')) for sr in engine.RATES): engine.write_impulse(self.apo.dir, n)

    def voice(self):
        """Обычно плагин кладёт установщик. Если его нет, копируем сами, а в закрытую папку через запрос прав администратора."""
        try: return put_voice(self.apo.plugins)
        except PermissionError: pass
        except OSError as e: raise Problem(f'Не получилось поставить плагин высоты голоса: {e}')
        if ctypes.windll.shell32.ShellExecuteW(None, 'runas', sys.executable, ('' if FROZEN else f'"{os.path.abspath(__file__)}" ') + '--put-voice', None, 0) > 32:
            for _ in range(60):
                if os.path.exists(os.path.join(self.apo.plugins, engine.VOICE_DLL)): return
                time.sleep(.25)
        raise Problem('Для этого голоса нужно один раз положить плагин в папку EqualizerAPO. Попробуй ещё раз и нажми «Да», когда Windows спросит разрешение')

    def titled(self, id, name):
        if id not in self.texts: raise Problem('Звук ещё готовится, попробуй через секунду')
        return '\n'.join([f'# EqualizerAPP: {name}'] + self.texts[id].splitlines()[1:])

    def do_advise(self): return self.engine.call('advise')

    def do_install(self, guid, id, name):
        self.mic_name(guid)
        self.idle(); self.sounds(self.texts.get(id, ''))
        return dict(backup=self.apo.install_preset(guid, self.titled(id, re.sub(r'\s+', ' ', str(name)).strip()[:60]) + '\n', str(name)[:60]))

    def do_undo(self, force=False):
        r = self.apo.undo(bool(force)); self.sounds('\n'.join(apo.decode(self.apo.read(apo.OWN) or b'').splitlines())); return r
    def do_remove(self): self.apo.remove(); return {}

    def do_save(self, preset, id):
        """Вместе с настройками храним готовый текст для APO: такой пресет можно включить и без новой записи."""
        p = engine.clean_preset(preset); p['name'] = re.sub(r'\s+', ' ', p['name']).strip()
        if not p['name']: raise Problem('Напиши название пресета')
        if any(q['name'] == p['name'] and q.get('text') for q in self.presets()): raise Problem('Под этим именем лежит пресет из APO. Выбери другое название')
        p['ready'] = self.titled(id, p['name'])
        ps = self.presets(); k = next((i for i, q in enumerate(ps) if q['name'] == p['name']), len(ps)); ps[k:k + 1] = [p]
        self.save_presets(ps); return self.presets()

    def do_delete(self, name): self.save_presets([q for q in self.presets() if q['name'] != name]); return self.presets()
    def do_ping(self): return dict(app='EqualizerAPP', version=VERSION)

    # ---------- обновление ----------
    def do_update_check(self):
        """Есть ли на GitHub версия новее. Запуск из исходников не обновляется: там файлы меняют руками."""
        self.new = update.latest() if FROZEN else None
        return dict(new=self.new and self.new['version'], notes=self.new['notes'] if self.new else '', dev=not FROZEN)

    def do_update(self):
        self.idle()
        if not self.new: raise Problem('Новой версии нет')
        update.launch(update.download(self.new)); return dict(version=VERSION)     # дальше установщик сам закроет программу и откроет новую

    def do_quit(self, force=False):
        """force: окно закрывает сам человек, запись можно прервать. Без него просят установщик и новая копия программы."""
        if not force: self.idle()
        self.quit = True; return {}

    def do_show(self):
        """Программу запустили второй раз: показываем окно, которое уже открыто."""
        if not self.window: raise Problem('Окна нет')
        u, h = ctypes.windll.user32, ctypes.c_void_p(self.window.native.Handle.ToInt64())
        if u.IsIconic(h): u.ShowWindow(h, 9)
        u.SetForegroundWindow(h); return {}

    def close(self):
        self.stop.set()
        with self.busy: pass                                      # дождаться, пока запись вернёт конфиг на место
        self.engine.close(); self.log.close(); shutil.rmtree(self.tmp, ignore_errors=True)


def put_voice(plugins):
    """Сначала рядом, потом на место: недописанный файл служба звука не увидит."""
    p = os.path.join(plugins, engine.VOICE_DLL); shutil.copyfile(engine.VOICE_FILE, p + '.tmp'); os.replace(p + '.tmp', p)


def handler(app, port, window):
    hosts = {f'127.0.0.1:{port}', f'localhost:{port}'}
    with open(os.path.join(HERE, 'web', 'index.html'), encoding='utf-8') as f: page = f.read().replace('__TOKEN__', TOKEN).replace('__WINDOW__', json.dumps(window)).encode()     # одна версия со страницей

    class H(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *a): pass

        def out(self, code, body, kind='application/json; charset=utf-8'):
            if not isinstance(body, bytes): body = json.dumps(body, ensure_ascii=False).encode()
            try:
                self.send_response(code); self.send_header('Content-Type', kind); self.send_header('Content-Length', str(len(body))); self.send_header('Cache-Control', 'no-store')
                self.send_header('X-Frame-Options', 'DENY'); self.end_headers(); self.wfile.write(body)
            except ConnectionError: self.close_connection = True          # окно закрыли раньше, чем был готов ответ

        def do_GET(self):
            if self.headers.get('Host') not in hosts: return self.out(403, {})
            if self.path == '/':
                return self.out(200, page, 'text/html; charset=utf-8')
            if self.path == '/ping': return self.out(200, app.do_ping())
            if m := re.fullmatch(r'/audio/([abc]\d+)\.wav', self.path):
                try:
                    with open(os.path.join(app.tmp, m[1] + '.wav'), 'rb') as f: return self.out(200, f.read(), 'audio/wav')
                except FileNotFoundError: pass
            self.out(404, {})

        def do_POST(self):
            n = int(self.headers.get('Content-Length') or 0)
            if self.headers.get('Host') not in hosts or self.headers.get('X-Token') != TOKEN or n > MAX_UPLOAD: self.close_connection = True; return self.out(403, dict(error='Окно устарело. Закрой программу и открой снова'))
            body = self.rfile.read(n); cmd = self.path[5:] if self.path.startswith('/api/') else ''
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
    ctypes.windll.user32.MessageBoxW(None, text, 'EqualizerAPP', 0x10)


def stop_old(port):
    """Самые первые версии не умеют закрываться по просьбе. Останавливаем процесс, который держит наш порт, если это Python или EqualizerAPP."""
    run = lambda *c: subprocess.run(c, capture_output=True, creationflags=0x08000000).stdout.decode('ascii', 'ignore')
    m = re.search(rf'127\.0\.0\.1:{port}\s+0\.0\.0\.0:0\s+\S*\s+(\d+)', run('netstat', '-ano', '-p', 'TCP'))
    if not m or not re.match(r'"(python|pythonw|EqualizerAPP)[\w.]*\.exe"', run('tasklist', '/fi', f'pid eq {m[1]}', '/fo', 'csv', '/nh').strip(), re.I): return False
    run('taskkill', '/f', '/pid', m[1]); return True


def running(port):
    """Ответ уже запущенной программы или None, если на порту её нет."""
    try: p = json.loads(ask(port, 'ping'))
    except (OSError, ValueError): return None
    return p if isinstance(p, dict) and p.get('app') == 'EqualizerAPP' else None


def ask(port, u, body=None, token=''):
    q = urllib.request.Request(f'http://127.0.0.1:{port}/{u}', data=body, headers={'X-Token': token}); return urllib.request.urlopen(q, timeout=5).read().decode()


def token_of(port): return re.search(r"TOKEN='(\w+)'", ask(port, ''))[1]


def show_old(port):
    """Поднимаем окно запущенной программы. Передний план ей уступает тот, кого только что запустил человек, то есть мы."""
    ctypes.windll.user32.AllowSetForegroundWindow(-1)
    try: ask(port, 'api/show', b'{}', token_of(port)); return True
    except (OSError, ValueError, TypeError): return False


def close_old(port):
    """Просим запущенную программу закрыться. False: идёт запись, мешать нельзя."""
    try:
        token = token_of(port)
        if json.loads(ask(port, 'api/record_status', b'{}', token))['state'] in ('prepare', 'recording', 'analyse'): return False
        try: ask(port, 'api/quit', b'{}', token)
        except urllib.error.HTTPError:
            if not stop_old(port): return False
        for _ in range(40): time.sleep(.25); ask(port, 'ping')
    except (OSError, ValueError, TypeError, KeyError): pass
    return True


def replace_old(port):
    """Программа уже запущена. Та же версия: True. Другая: закрываем её и запускаемся вместо неё."""
    p = running(port); return bool(p) and (p.get('version') == VERSION or not close_old(port))


def has_webview():
    """Окно рисует Microsoft Edge WebView2. В Windows 11 он есть всегда, в Windows 10 почти всегда, иначе его ставит установщик."""
    import winreg
    for root, path in ((winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\WOW6432Node'), (winreg.HKEY_CURRENT_USER, 'Software')):
        try:
            with winreg.OpenKey(root, path + r'\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}') as k:
                if winreg.QueryValueEx(k, 'pv')[0] not in ('', '0.0.0.0'): return True
        except OSError: pass
    return False


def show_window(app, url):
    """Держит окно открытым, пока его не закроют. Вызывать только из главного потока."""
    import webview
    u = ctypes.windll.user32; k = u.GetDpiForSystem() / 96; asked = [0.]
    if not FROZEN: ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('overseas666.EqualizerAPP')     # иначе на панели задач будет значок Python
    w = app.window = webview.create_window('EqualizerAPP', url, width=min(1600, int(u.GetSystemMetrics(16) / k)), height=min(1000, int(u.GetSystemMetrics(17) / k)), min_size=(760, 560), background_color='#080808')

    def leave():
        try: w.evaluate_js('leave()')                             # страница спросит про несохранённое и сама попросит закрыться
        except Exception as e: print(repr(e), file=app.log, flush=True); app.quit = True

    def closing():
        # Windows выключается или страница не отвечает и крестик нажали дважды: закрываемся без вопросов
        if app.quit or u.GetSystemMetrics(0x2000) or time.monotonic() - asked[0] < 3: app.quit = True; return None
        asked[0] = time.monotonic(); threading.Thread(target=leave, daemon=True).start(); return False

    def watch():
        while not app.quit: time.sleep(.1)
        time.sleep(.2)                                            # ответ на просьбу закрыться должен дойти
        if webview.windows: w.destroy()
    w.events.closing += closing
    try: webview.start(watch, gui='edgechromium', private_mode=False, storage_path=os.path.join(app.data, 'window'), icon=None if FROZEN else os.path.join(HERE, 'installer', 'icon.ico'))
    finally: app.quit = True


def main():
    if sys.argv[1:2] == ['--worker']: return engine.main(*sys.argv[2:5])
    ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=PORT); ap.add_argument('--config-dir', help='папка с копией конфига, для проверки'); ap.add_argument('--data', default=os.path.join(os.path.expanduser('~'), 'EqualizerAPP'))
    ap.add_argument('--no-window', action='store_true', help='только сервер, страница открывается в браузере: для проверки'); ap.add_argument('--put-voice', action='store_true', help='положить плагин высоты голоса в APO')
    ap.add_argument('--quit', action='store_true', help='закрыть запущенную программу'); ap.add_argument('--uninstall', action='store_true', help='закрыть программу и убрать её из APO')
    a = ap.parse_args(); url = f'http://127.0.0.1:{a.port}/'
    if a.put_voice: return put_voice(os.path.join(apo.reg('InstallPath'), 'VSTPlugins'))
    if a.quit or a.uninstall:                                     # так программу вызывает установщик
        ok = not running(a.port) or close_old(a.port); time.sleep(2)     # звуковым процессам нужно время, чтобы отпустить файлы
        if a.uninstall and ok:
            try: apo.Apo(a.data, a.config_dir).remove()
            except (Problem, OSError): pass                       # в APO ничего нашего нет
        sys.exit(0 if ok else 1)
    if replace_old(a.port):
        if not a.no_window and not show_old(a.port): fail('Программа уже запущена и сейчас записывает голос. Дождись конца записи и открой её снова.')
        return
    if not a.no_window and not has_webview(): return fail('Для окна программы нужен Microsoft Edge WebView2. Запусти установщик EqualizerAPP ещё раз или поставь WebView2 с сайта Microsoft.')
    ThreadingHTTPServer.allow_reuse_address = False; ThreadingHTTPServer.daemon_threads = True
    try: srv = ThreadingHTTPServer(('127.0.0.1', a.port), BaseHTTPRequestHandler)
    except OSError: return fail(f'Порт {a.port} занят другой программой. Закрой её или перезагрузи компьютер.')
    try: app = App(a.data, a.config_dir)
    except OSError as e: return fail(f'Не получилось запуститься: {e}')
    if sys.stderr is None: sys.stderr = app.log                   # запуск без консоли
    srv.RequestHandlerClass = handler(app, a.port, not a.no_window)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        if not a.no_window: show_window(app, url)
        while not app.quit: time.sleep(.5)
    except KeyboardInterrupt: pass
    finally: srv.shutdown(); app.close()


if __name__ == '__main__': main()
