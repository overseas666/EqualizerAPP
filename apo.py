"""Конфиг EqualizerAPO: установка, временное отключение на время записи, откат.

Чужие строки не редактируются. config.txt оборачивается условием: для выбранного микрофона
подключается EqualizerAPP.txt, для всех остальных устройств работает прежнее содержимое.
"""
import base64, contextlib, datetime, hashlib, json, os, re, subprocess, threading
from engine import Problem

OWN = 'EqualizerAPP.txt'
GUID = re.compile(r'^\{[0-9a-fA-F-]{36}\}$')
HEAD = b'# >>> EqualizerAPP: start, do not edit this block\r\nIf: deviceGuid == "%s"\r\nInclude: EqualizerAPP.txt\r\nElse:\r\n# --- original config below\r\n'
TAIL = b'\r\n# <<< EqualizerAPP: end\r\nEndIf:\r\n'
WRAPPED = re.compile(rb'# >>> EqualizerAPP[^\n]*\nIf: deviceGuid == "(\{[^"]+\})"\r?\nInclude: EqualizerAPP\.txt\r?\nElse:\r?\n# --- original[^\n]*\n(.*?)\r?\n# <<< EqualizerAPP[^\n]*\r?\nEndIf:[^\n]*(?:\n|$)(.*)\Z', re.S)
sha = lambda b: None if b is None else hashlib.sha256(b).hexdigest()


def reg(key, default=None):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\EqualizerAPO', 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k: return winreg.QueryValueEx(k, key)[0]
    except OSError: return default


CLASSES = ('{EACD2258-FCAC-4FF4-B36D-419E924A6D79}', '{EC1CC9CE-FAED-4822-828A-82A81A6F018F}')      # обработчики EqualizerAPO до и после смешивания


def attached(guid):
    """Подключён ли APO к микрофону. Без этого Windows его не зовёт, и никакой пресет не слышен. None: узнать не вышло."""
    import winreg
    mode = winreg.KEY_READ | winreg.KEY_WOW64_64KEY; base = rf'SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture\{guid}'

    def texts(path):
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, mode) as k:
            subs, vals, _ = winreg.QueryInfoKey(k)
            for i in range(vals):
                v = winreg.EnumValue(k, i)[1]
                for s in v if isinstance(v, list) else [v]:
                    if isinstance(s, str): yield s.upper()
            names = [winreg.EnumKey(k, i) for i in range(subs)]
        for n in names: yield from texts(path + '\\' + n)

    def ours(s):
        if s in CLASSES: return True
        try: return winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, rf'SOFTWARE\Classes\CLSID\{s}\InprocServer32').lower().endswith('equalizerapo.dll')
        except OSError: return False
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base, 0, mode): pass
    except OSError: return None
    try: return any(ours(s) for s in set(texts(base + r'\FxProperties')) if GUID.match(s))
    except FileNotFoundError: return False
    except OSError: return None


def wrap(orig, guid):
    bom = orig[:3] if orig[:3] == b'\xef\xbb\xbf' else b''
    return bom + HEAD % guid.encode() + orig[len(bom):] + TAIL


def unwrap(b):
    """(исходный конфиг, guid микрофона или None)"""
    bom = b[:3] if b[:3] == b'\xef\xbb\xbf' else b''; t = b[len(bom):]; m = WRAPPED.search(t)
    if m: return bom + t[:m.start()] + m[2] + m[3], m[1].decode()
    if b'EqualizerAPP' in t: raise Problem('Блок EqualizerAPP в config.txt изменён вручную. Чтобы ничего не испортить, программа его не трогает. Верни config.txt из резервной копии')
    return b, None


def decode(b):
    try: return b.decode('utf-8-sig')
    except UnicodeDecodeError: return b.decode('mbcs', 'replace')


class Apo:
    def __init__(self, data, config_dir=None):
        self.install = reg('InstallPath'); self.dir = config_dir or reg('ConfigPath') or (self.install and self.install + r'\config')
        self.plugins = os.path.join(self.install or '', 'VSTPlugins'); self.data = data; self.lock = threading.RLock()
        self.backups = os.path.join(os.path.normpath(data), 'backups'); self.journal = os.path.join(data, 'bypass.json'); os.makedirs(self.backups, exist_ok=True)

    @property
    def ok(self): return bool(self.dir and os.path.exists(self.path('config.txt')))
    def path(self, n): return os.path.join(self.dir, n)

    def picker(self):
        """Окно APO, где отмечают устройства. С версии 1.4 называется иначе."""
        return next((p for n in ('DeviceSelector.exe', 'Configurator.exe') if self.install and os.path.exists(p := os.path.join(self.install, n))), None)

    def read(self, n):
        try:
            with open(self.path(n), 'rb') as f: return f.read()
        except FileNotFoundError: return None

    def write(self, n, b):
        try:
            if b is None:
                if os.path.exists(self.path(n)): os.remove(self.path(n))
            else:
                with open(self.path(n), 'wb') as f: f.write(b)
        except PermissionError: raise Problem(f'Windows не разрешает менять {self.path(n)}. Запусти программу от имени администратора')
        if self.read(n) != b: raise Problem(f'Файл {n} записался с ошибкой')

    def config(self):
        b = self.read('config.txt') if self.dir else None
        if b is None: raise Problem('EqualizerAPO не найден. Установи его и перезапусти программу')
        if b[:2] in (b'\xff\xfe', b'\xfe\xff'): raise Problem('config.txt сохранён в UTF-16, такой формат не поддерживается')
        return b

    def write_both(self, own, conf):
        """Если вторая запись не удалась, возвращаем первую. Порядок важен: сначала файл, потом ссылка на него."""
        o, k = self.read(OWN), self.config()
        try:
            if own is None: self.write('config.txt', conf); self.write(OWN, None)
            else: self.write(OWN, own); self.write('config.txt', conf)
        except Exception:
            with contextlib.suppress(Exception): self.write('config.txt', k); self.write(OWN, o)
            raise

    def status(self):
        s = dict(ok=self.ok, dir=self.dir, guid=None, error=None, undo=bool(self.metas()), picker='Configurator' if (self.picker() or '').endswith('Configurator.exe') else 'Device Selector')
        if s['ok']:
            try: s['guid'] = unwrap(self.config())[1]
            except Problem as e: s['error'] = str(e)
        r = subprocess.run(['tasklist', '/fi', 'imagename eq Editor.exe', '/nh'], capture_output=True, creationflags=0x08000000)
        s['editor'] = b'Editor.exe' in r.stdout
        return s

    def current(self, guid, name):
        """Строки, которые сейчас действуют на этот микрофон."""
        orig, g = unwrap(self.config())
        if g == guid: return decode(self.read(OWN) or b'')
        on, out, full = True, [], f'{name} {guid}'.lower()
        for l in decode(orig).splitlines():
            if m := re.match(r'\s*Device:\s*(.*)', l): on = any(p.strip().lower() == 'all' or (p.split() and all(w.lower() in full for w in p.split())) for p in m[1].split(';'))
            elif on: out.append(l)
        return '\n'.join(out)

    def cleared(self, guid):
        """Если пресет сняли через программу: имя, под которым он сохранён."""
        m = re.match(r'# EqualizerAPP: clean\r?\n# saved: ([^\r\n]*)', self.current(guid, '')) if unwrap(self.config())[1] == guid else None
        return m and m[1]

    def clear(self, guid, name): return self.install_preset(guid, f'# EqualizerAPP: clean\n# saved: {name}\n', 'снятие пресета')

    # ---------- временное отключение ----------
    @contextlib.contextmanager
    def bypass(self, guid, text=b'# EqualizerAPP: recording, processing is off\r\n'):
        """На время записи микрофон идёт без обработки. Журнал нужен, чтобы вернуть всё даже после аварийного закрытия."""
        if not GUID.match(guid): raise Problem('Не выбран микрофон')
        with self.lock:
            self.recover(); conf, own = self.config(), self.read(OWN); orig, _ = unwrap(conf); new = wrap(orig, guid)
            e = lambda b: None if b is None else base64.b64encode(b).decode()
            with open(self.journal, 'w') as f:
                json.dump(dict(config=e(conf), own=e(own), config_new=sha(new)), f); f.flush(); os.fsync(f.fileno())
            try:
                self.write_both(text, new)
                yield lambda b: self.write(OWN, b)
            finally: self.recover()

    def recover(self):
        """Возвращает состояние до записи. True, если было что возвращать."""
        with self.lock:
            if not os.path.exists(self.journal): return False
            try:
                with open(self.journal) as f: j = json.load(f)
            except ValueError: os.remove(self.journal); return False    # журнал не дописан: конфиг ещё не меняли
            d = lambda v: None if v is None else base64.b64decode(v)
            now = self.read('config.txt')
            if sha(now) == j['config_new'] or now == d(j['config']) or not now: self.write('config.txt', d(j['config'])); self.write(OWN, d(j['own']))
            else:                                                       # config.txt поменяли за это время: чужие правки не затираем
                if d(j['own']) is not None: self.write(OWN, d(j['own']))
                else: self.write('config.txt', unwrap(now)[0]); self.write(OWN, None)
            os.remove(self.journal); return True

    # ---------- установка и откат ----------
    def metas(self):
        out = []
        for n in sorted(os.listdir(self.backups)):
            p = os.path.join(self.backups, n, 'meta.json')
            if os.path.exists(p):
                with open(p, encoding='utf-8') as f: m = json.load(f)
                if not m.get('undone') and m['dir'] == self.dir: out.append((p, m))
        return out

    def backup(self, new_conf, new_own, name):
        d = os.path.join(self.backups, f'{datetime.datetime.now():%Y-%m-%d_%H%M%S_%f}'); os.makedirs(d)
        for n in ('config.txt', OWN):
            b = self.read(n)
            if b is not None:
                with open(os.path.join(d, n), 'wb') as f: f.write(b)
                with open(os.path.join(d, n), 'rb') as f:
                    if f.read() != b: raise Problem('Резервная копия не совпала, ничего не меняю')
        with open(os.path.join(d, 'meta.json'), 'w', encoding='utf-8') as f: json.dump(dict(name=name, dir=self.dir, config=sha(new_conf), own=sha(new_own)), f, ensure_ascii=False)
        return d

    def install_preset(self, guid, text, name):
        if not GUID.match(guid): raise Problem('Не выбран микрофон')
        with self.lock:
            self.recover(); orig, _ = unwrap(self.config()); conf, own = wrap(orig, guid), text.replace('\n', '\r\n').encode('utf-8')
            d = self.backup(conf, own, name); self.write_both(own, conf); return d

    def undo(self, force=False):
        with self.lock:
            self.recover(); ms = self.metas()
            if not ms: raise Problem('Возвращать нечего: установок из этой программы не было')
            p, m = ms[-1]
            if not force and (sha(self.read('config.txt')) != m['config'] or sha(self.read(OWN)) != m['own']): return dict(changed=True)
            if force: self.backup(None, None, 'перед принудительным откатом'); self.mark(self.metas()[-1])
            def g(n):
                f = os.path.join(os.path.dirname(p), n)
                if not os.path.exists(f): return None
                with open(f, 'rb') as h: return h.read()
            self.write_both(g(OWN), g('config.txt')); self.mark((p, m)); return dict(changed=False)

    def mark(self, pm):
        pm[1]['undone'] = True
        with open(pm[0], 'w', encoding='utf-8') as f: json.dump(pm[1], f, ensure_ascii=False)

    def remove(self):
        """Убрать всё, что добавила программа. Остальной config.txt остаётся как есть."""
        with self.lock:
            self.recover(); orig, g = unwrap(self.config())
            if g is None: raise Problem('EqualizerAPP сейчас не установлен в APO')
            self.backup(orig, None, 'удаление EqualizerAPP'); self.write_both(None, orig)
            for n in os.listdir(self.dir):
                if re.fullmatch(r'EqualizerAPP_[a-z]+_\d+\.wav', n): os.remove(self.path(n))
