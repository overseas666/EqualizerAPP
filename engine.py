"""Звук: запуск VST2-плагинов вне APO, фильтры APO, замеры, варианты с равной громкостью.

Работает отдельным процессом (app.py --worker): если чужой плагин упадёт, приложение останется живым.
"""
import base64, ctypes as c, functools, json, os, re, shlex, sys, wave
import numpy as np

SR, BLOCK = 48000, 480
NOISE_DLL, LIMIT_DLL = 'rnnoise_stereo.dll', 'LoudMax64.dll'
LIMIT_LINE = f'VSTPlugin: Library {LIMIT_DLL} Thresh 1 Output 0.9675'   # потолок -1 дБ
db = lambda v: 20 * np.log10(np.maximum(v, 1e-9))


class Problem(Exception):
    """Ошибка, текст которой можно показать человеку."""


# ---------- VST2-хост ----------
P, I, F, Z = c.c_void_p, c.c_int32, c.c_float, c.c_ssize_t
CB = c.CFUNCTYPE(Z, P, I, I, Z, P, F)
FP = c.POINTER(c.POINTER(F))


class AEffect(c.Structure):
    _fields_ = [('magic', I), ('disp', CB), ('proc', P), ('setp', c.CFUNCTYPE(None, P, I, F)), ('getp', c.CFUNCTYPE(F, P, I)),
                ('nprog', I), ('npar', I), ('nin', I), ('nout', I), ('flags', I), ('r1', Z), ('r2', Z), ('delay', I), ('rq', I),
                ('oq', I), ('ratio', F), ('obj', P), ('user', P), ('uid', I), ('ver', I), ('pr', c.CFUNCTYPE(None, P, FP, FP, I))]


_cb = CB(lambda e, op, i, v, p, o: {1: 2400, 16: SR, 17: BLOCK}.get(op, 0))


class Vst:
    def __init__(self, folder, name):
        path = name if os.path.isabs(name) else os.path.join(folder, name)
        if not os.path.exists(path): raise Problem(f'Не найден плагин {name}')
        try: self.dll = c.WinDLL(path)
        except OSError: raise Problem(f'Плагин {name} не загружается. Возможно, он 32-битный или повреждён')
        main = getattr(self.dll, 'VSTPluginMain', None) or self.dll.main
        main.restype, main.argtypes = P, [CB]
        self.p = main(_cb)
        if not self.p: raise Problem(f'Плагин {name} не запустился')
        self.e = c.cast(self.p, c.POINTER(AEffect)).contents
        self.block = BLOCK if 'rnnoise' in name.lower() else 4800      # крупные блоки быстрее
        self.op(0); self.op(10, o=float(SR)); self.op(11, v=self.block)

    def op(self, op, i=0, v=0, p=None, o=0.): return self.e.disp(self.p, op, i, v, p, o)

    def text(self, op, i):
        b = c.create_string_buffer(512); self.op(op, i, 0, c.cast(b, P)); return b.value.decode('latin1')

    def setchunk(self, b):
        self._b = c.create_string_buffer(b, len(b)); self.op(24, 1, len(b), c.cast(self._b, P))

    def setnamed(self, pairs):
        names = {self.text(8, i): i for i in range(self.e.npar)}
        for k, v in pairs:
            if k not in names: raise Problem(f'У плагина нет параметра {k!r}. Возможно, установлена другая версия')
            self.e.setp(self.p, names[k], float(v))

    def run(self, x):
        n, B = len(x), self.block; x = np.concatenate([x, np.zeros((-n % B, 2))])
        k, ko = max(2, self.e.nin), max(2, self.e.nout)
        y = np.zeros((len(x), 2)); self.op(12, v=1)
        for a in range(0, len(x), B):
            ib = [np.ascontiguousarray(x[a:a + B, min(j, 1)], 'f4') for j in range(k)]
            ob = [np.zeros(B, 'f4') for _ in range(ko)]
            arr = lambda bs: (c.POINTER(F) * len(bs))(*[b.ctypes.data_as(c.POINTER(F)) for b in bs])
            self.e.pr(self.p, arr(ib), arr(ob), B)
            y[a:a + B, 0], y[a:a + B, 1] = ob[0], ob[1]
        self.op(12, v=0)
        return y[:n]


# ---------- строки пресета APO ----------
NUM = r'([-+]?[\d.]+)'
FILTER = re.compile(rf'Filter[^:]*:\s*ON\s+(PK|PEQ|HP|HPQ|LP|LPQ|LSC|HSC)\s+Fc\s+{NUM}\s*Hz(?:\s+Gain\s+{NUM}\s*dB)?(?:\s+Q\s+{NUM})?$', re.I)
KIND = {'PEQ': 'PK', 'HPQ': 'HP', 'LPQ': 'LP'}


def stages(text):
    """Незнакомая строка = ошибка: лучше отказаться, чем дать послушать не то, что будет в системе."""
    out = []
    for l in text.splitlines():
        l = l.strip()
        if not l or l[0] == '#' or re.match(r'Filter[^:]*:\s*OFF', l, re.I): continue
        if m := re.match(rf'Preamp:\s*{NUM}\s*dB$', l, re.I): out.append(('gain', float(m[1]), l))
        elif m := re.match(r'VSTPlugin:\s*Library\s+("[^"]+"|\S+)\s*(.*)', l, re.I):
            t = shlex.split(m[2]); out.append(('vst', m[1].strip('"'), list(zip(t[::2], t[1::2])), l))
        elif m := FILTER.match(l):
            k = KIND.get(m[1].upper(), m[1].upper())
            if k in ('LSC', 'HSC') and not m[4]: raise Problem(f'Строка не поддержана: {l[:70]}')
            out.append(('eq', k, float(m[2]), float(m[3] or 0), float(m[4] or 2 ** -.5), l))
        elif m := re.match(r'Copy:\s*([LR])=([LR])$', l): out.append(('copy', m[1], m[2], l))
        else: raise Problem(f'Строка не поддержана: {l[:70]}')
    return out


def biquad(t, f, g, q, freqs, zz=None):
    w = 2 * np.pi * f / SR; cs, al, A = np.cos(w), np.sin(w) / (2 * q), 10 ** (g / 40); r = 2 * np.sqrt(A) * al
    if t == 'PK': b, a = [1 + al * A, -2 * cs, 1 - al * A], [1 + al / A, -2 * cs, 1 - al / A]
    elif t in ('LSC', 'HSC'):
        s = 1 if t == 'LSC' else -1
        b = [A * (A + 1 - s * (A - 1) * cs + r), s * 2 * A * (A - 1 - s * (A + 1) * cs), A * (A + 1 - s * (A - 1) * cs - r)]
        a = [A + 1 + s * (A - 1) * cs + r, -s * 2 * (A - 1 + s * (A + 1) * cs), A + 1 + s * (A - 1) * cs - r]
    else:
        s = 1 if t == 'HP' else -1
        b, a = [(1 + s * cs) / 2, -s * (1 + s * cs), (1 + s * cs) / 2], [1 + al, -2 * cs, 1 - al]
    z, z2 = zz or (z := np.exp(-2j * np.pi * freqs / SR), z * z)
    return (b[0] + b[1] * z + b[2] * z2) / (a[0] + a[1] * z + a[2] * z2)


@functools.lru_cache(2)
def grid(n): f = np.fft.rfftfreq(n, 1 / SR); z = np.exp(-2j * np.pi * f / SR); return z, z * z


@functools.lru_cache(16)
def curve(t, f, g, q, n): return biquad(t, f, g, q, None, grid(n))
@functools.lru_cache(2)
def kweight(n): return curve('HSC', 1681, 4, .707, n) * curve('HP', 38.1, 0, .5, n)


def fmul(x, h, n):
    f = lambda v: np.fft.irfft(np.fft.rfft(v, n) * h, n)[:len(x)]
    a = f(x[:, 0])                                                # голос обычно одинаков в обоих каналах: считаем один
    return np.column_stack([a, a if np.array_equal(x[:, 0], x[:, 1]) else f(x[:, 1])])


def fftlen(n): return -(-(n + SR // 2) // 12000) * 12000          # запас, чтобы хвост фильтра не завернулся в начало; кратность ускоряет FFT


class Chain:
    """Плагины загружаются один раз и переиспользуются."""
    def __init__(self, folder): self.folder, self.cache = folder, {}

    def vst(self, s):
        v = self.cache.get(s[3])
        if not v:
            v = Vst(self.folder, s[1]); d = dict(s[2])
            if 'ChunkData' in d: v.setchunk(base64.b64decode(d['ChunkData']))
            else: v.setnamed(s[2])
            self.cache[s[3]] = v
        return v

    def run(self, x, sts):
        n = fftlen(len(x)); h = None
        for s in sts:
            if s[0] in ('gain', 'eq'):
                if h is None: h = np.ones(n // 2 + 1, complex)
                h = h * (10 ** (s[1] / 20) if s[0] == 'gain' else curve(*s[1:5], n))
                continue
            if h is not None: x, h = fmul(x, h, n), None
            if s[0] == 'vst': x = self.vst(s).run(x)
            else: x = x.copy(); x[:, 'LR'.index(s[1])] = x[:, 'LR'.index(s[2])]
        return x if h is None else fmul(x, h, n)


# ---------- замеры ----------
def frames(x, h=4800): return x[:len(x) // h * h].reshape(-1, h)
def level(x): return db(np.sqrt((frames(x) ** 2).mean(1)))
def speech(x): f = level(x); return f > f.max() - 25


BANDS = 100 * 2 ** (np.arange(21) / 3)
# Средний спектр речи по третям октавы, 160 Гц - 10 кГц (ориентир по Byrne et al., 1994, округлённо)
TARGET_F = BANDS[2:21]
TARGET = np.array([57, 60, 60, 59, 62, 62, 60.5, 57, 54, 53, 52, 49, 48, 47, 45.5, 44.5, 44, 43.5, 43.5])


def tone(x, sp):
    g = np.fft.rfftfreq(4800, 1 / SR); p = (abs(np.fft.rfft(frames(x)[sp] * np.hanning(4800), axis=1)) ** 2).sum(0)
    return np.array([10 * np.log10(p[(g >= b / 1.123) & (g < b * 1.123)].sum() + 1e-20) for b in BANDS])


def lufs(x, sp):
    """Громкость речи по кривой K. Паузы не считаются."""
    n = fftlen(len(x))
    k = fmul(x, kweight(n), n)
    return float(-.691 + 10 * np.log10(sum((frames(k[:, i])[sp] ** 2).mean() for i in (0, 1)) + 1e-12))


# ---------- эквалайзер приложения ----------
# id, тип, Гц, Q
EQ = [('low', 'LSC', 130, .7), ('chest', 'PK', 210, 1.0), ('box', 'PK', 420, 1.0), ('mid', 'PK', 1200, .9),
      ('clar', 'PK', 3000, .9), ('sib', 'PK', 7000, 1.4), ('air', 'HSC', 10500, .7)]
IDS = [e[0] for e in EQ]
STYLES = {'Ровный': {}, 'Тёплый': dict(low=4, chest=4, clar=-3, air=-3), 'Чёткий': dict(low=-3, chest=-2, box=-5, mid=2, clar=5, air=3),
          'Плотный': dict(low=7, box=-6, clar=2, air=2), 'Мягкий': dict(mid=-3, clar=-4, sib=-5, air=-2), 'Яркий': dict(box=-2, clar=3, sib=2, air=7),
          'Глубокий': dict(low=7, chest=3, mid=-3), 'Лёгкий': dict(low=-6, chest=-4, clar=2, air=2)}


def eq_response(gains):
    return sum(db(abs(biquad(t, f, gains.get(i, 0), q, BANDS))) for i, t, f, q in EQ)


def distance(a, b):
    """Насколько тембры отличаются на слух, дБ: общий сдвиг громкости не считается."""
    d = (eq_response(a) - eq_response(b))[1:]; return float(np.sqrt(((d - d.mean()) ** 2).mean()))


def clean_preset(p):
    """Данные приходят из браузера, поэтому всё приводим к числам и границам."""
    lim = lambda v, a, b: float(min(b, max(a, float(v))))
    g = p.get('gains') or {}
    return dict(name=re.sub(r'[\r\n]+', ' ', str(p.get('name', 'Без названия')))[:60], noise=bool(p.get('noise', True)), vad=round(lim(p.get('vad', .35), 0, .95), 2),
                hp=bool(p.get('hp', True)), loud=lim(p.get('loud', -20), -30, -12), base=str(p.get('base') or ''),
                gains={i: round(lim(g.get(i, 0), -15, 15), 1) for i in IDS})


def front_lines(p, fix):
    return ([f'Copy: {fix}'] if fix else []) + ([f'VSTPlugin: Library {NOISE_DLL} "VAD Threshold" {p["vad"]:g}'] if p['noise'] else [])


def eq_lines(p):
    return [l for l in p['base'].splitlines() if l.strip()] + (['Filter: ON HPQ Fc 75 Hz Q 0.707'] if p['hp'] else []) + \
        [f'Filter: ON {t} Fc {f} Hz Gain {p["gains"][i]:g} dB Q {q:g}' for i, t, f, q in EQ if p['gains'][i]]


def split_current(text):
    """Нынешний пресет -> основа для подстройки: шумодав и лимитер отдельно, остальное сохраняется дословно."""
    sts = stages(text); noise = any(s[0] == 'vst' and 'rnnoise' in s[1].lower() for s in sts)
    rest = [s for s in sts if not (s[0] == 'vst' and ('rnnoise' in s[1].lower() or 'loudmax' in s[1].lower())) and s[0] != 'copy']
    if rest and rest[-1][0] == 'gain': rest = rest[:-1]     # последний Preamp подбирается заново
    return dict(name='На основе нынешнего', noise=noise, vad=.35, hp=False, gains={}, base='\n'.join(s[-1] for s in rest))


# ---------- рабочий процесс ----------
def read_wav(path):
    with wave.open(path) as w: return np.frombuffer(w.readframes(w.getnframes()), '<i2').reshape(-1, 2) / 32768


def write_wav(path, x):
    with wave.open(path, 'wb') as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).round().astype('<i2').tobytes())


class Worker:
    def __init__(self, plugins, tmp, tag=''):
        self.tag, self.plugins, self.tmp, self.chain, self.n = tag, plugins, tmp, Chain(plugins), 0
        self.x = None

    def has(self, dll): return os.path.exists(os.path.join(self.plugins, dll))

    def load(self, path):
        x = np.load(path); x = x[:len(x) // 4800 * 4800].astype(float)
        if len(x) < 3 * SR: raise Problem('Запись короче 3 секунд. Нужна речь хотя бы на 10 секунд')
        r = db(np.sqrt((x ** 2).mean(0)))
        if r.max() < -75: raise Problem('В записи тишина. Проверь, тот ли микрофон выбран, не выключен ли он кнопкой и разрешён ли доступ к микрофону в Windows')
        fix = '' if abs(r[0] - r[1]) < 12 else ('R=L' if r[0] > r[1] else 'L=R')
        m = x[:, 0] if fix != 'L=R' else x[:, 1]
        f = level(m); sp = speech(m); peak = float(db(abs(x).max())); clip = int((abs(x) >= .999).sum())
        talk = float(10 * np.log10((10 ** (f[sp] / 10)).mean())); pause = float(np.percentile(f, 5)); secs = float(sp.sum() / 10)
        notes = []
        add = lambda bad, title, text: notes.append(dict(bad=bad, title=title, text=text))
        if clip > 5: add(True, 'Запись с перегрузом', 'Голос местами хрипит, эквалайзер это не исправит. Убавь громкость микрофона в Windows или отодвинься и запиши ещё раз.')
        if talk < -48: add(True, 'Очень тихо', 'Вместе с голосом придётся сильно поднять и шум. Прибавь громкость микрофона в Windows или сядь ближе.')
        if secs < 5: add(True, 'Мало речи', f'Речи всего {secs:.0f} с. Для хорошего подбора нужно хотя бы 10.')
        if talk - pause < 18: add(True, 'Шум близко к голосу', 'Либо в комнате шумно, либо в записи нет пауз. Шумодав поможет, но ближе к микрофону будет лучше.')
        if fix: add(False, 'Звук только в одном канале', 'Это исправляется само: голос будет скопирован в оба канала.')
        if not notes: add(False, 'Запись хорошая', f'Речь на {talk - pause:.0f} дБ громче фона, перегруза нет.')
        # для прослушивания берём 12 секунд, где больше всего речи
        w = min(120, len(f)); st = int(np.argmax(np.convolve(sp, np.ones(w), 'valid'))) * 4800
        self.x, self.fix, self.seg, self.pre = x, fix, (st, st + w * 4800), {}
        self.sp = sp[st // 4800:st // 4800 + w]; self.auto = None
        return dict(notes=notes, seconds=len(x) / SR, listen=w / 10)

    def front(self, lines):
        """Шумодав долгий, но от эквалайзера не зависит: считаем один раз. Секунда в начале нужна плагинам на разгон."""
        k = '\n'.join(lines)
        if k not in self.pre:
            a, b = self.seg; x = self.x[max(0, a - SR):b]
            if a < SR: x = np.concatenate([self.x[:SR], self.x[:b]]) if a == 0 else np.concatenate([self.x[:SR - a], x])
            self.pre[k] = self.chain.run(x, stages(k))
        return self.pre[k]

    def warm(self):
        """Заранее считает шумодав, чтобы первый вариант появился сразу."""
        if self.has(NOISE_DLL): self.front(front_lines(dict(noise=True, vad=.35), self.fix))

    def finish(self, x, target, limiter):
        """Громкость выравнивается последним Preamp, работа лимитера учитывается."""
        sts = stages(LIMIT_LINE) if limiter else []; g = target - lufs(x[SR:], self.sp)
        for _ in range(6):
            g = round(float(np.clip(g, -40, 50)), 1)
            o = self.chain.run(x * 10 ** (g / 20), sts)[SR:]; L = lufs(o, self.sp)
            if abs(target - L) < .08: break
            g += target - L
        if not limiter and (pk := db(abs(o).max())) > -1:      # без лимитера громче нельзя: будет хрип
            g = round(g - float(pk) - 1.05, 1); o = self.chain.run(x * 10 ** (g / 20), [])[SR:]; L = lufs(o, self.sp)
        return o, g, L

    def render_one(self, it):
        if self.x is None: raise Problem('Сначала нужна запись голоса')
        kind = it['kind']; lim = self.has(LIMIT_DLL); target = float(it.get('loud', -20)); text = None
        if kind == 'raw': o, g, L = self.finish(self.front([f'Copy: {self.fix}'] if self.fix else []), target, lim)
        elif kind == 'current':
            sts = stages(it['text']); gi = max((i for i, s in enumerate(sts) if s[0] == 'gain'), default=None)
            k = next((i + 1 for i, s in enumerate(sts) if s[0] == 'vst' and 'rnnoise' in s[1].lower()), 0)
            x = self.front([s[-1] for s in sts[:k]])
            own = self.chain.run(x, sts[k:])[SR:]; real = lufs(own, self.sp)
            # лимитер из нынешнего пресета уже после Preamp; для честного сравнения меняем только его Preamp
            body, tail = (sts[k:], []) if gi is None or gi < k else (sts[k:gi], sts[gi + 1:])
            x = self.chain.run(x, body); g = target - lufs(x[SR:], self.sp)
            for _ in range(6):
                o = self.chain.run(x * 10 ** (g / 20), tail)[SR:]; L = lufs(o, self.sp)
                if abs(target - L) < .08: break
                g += target - L
        else:
            p = clean_preset(it['preset']); target = p['loud']; stages(p['base'])
            if p['noise'] and not self.has(NOISE_DLL): p['noise'] = False
            a, b = front_lines(p, self.fix), eq_lines(p)
            o, g, L = self.finish(self.chain.run(self.front(a), stages('\n'.join(b))), target, lim)
            text = '\n'.join([f'# EqualizerAPP: {p["name"]}'] + a + b + [f'Preamp: {g:.1f} dB'] + ([LIMIT_LINE] if lim else [])) + '\n'
        r = db(np.sqrt((o ** 2).mean(0)))
        if abs(r[0] - r[1]) > 12: raise Problem('Плагин отдаёт звук только в один канал. Такой вариант ставить нельзя')
        self.n += 1; path = os.path.join(self.tmp, f'{self.tag}{self.n}.wav'); write_wav(path, o)
        old = os.path.join(self.tmp, f'{self.tag}{self.n - 60}.wav')
        if os.path.exists(old): os.remove(old)
        res = dict(id=f'{self.tag}{self.n}', text=text, preamp=g, lufs=round(L, 2), quiet=bool(target - L > .5), peak=float(db(abs(o).max())))
        if kind == 'current': res['real'] = round(real, 1)
        return res

    def render(self, items): return [self.render_one(i) for i in items]

    def auto_gains(self):
        """Осторожно подтягиваем голос к среднему спектру речи. Ниже 160 Гц не трогаем: там многое решает высота голоса."""
        if self.auto is None:
            lines = front_lines(dict(noise=self.has(NOISE_DLL), vad=.35), self.fix)
            t = tone(self.front(lines)[SR:, 0], self.sp)[2:21]
            want = TARGET - t; want -= want.mean(); ids = [e for e in EQ if e[0] != 'low']
            A = np.array([db(abs(biquad(ty, f, 1, q, TARGET_F))) for _, ty, f, q in ids]).T
            A = np.column_stack([A, np.ones(len(TARGET_F))])       # последний столбец: общая громкость
            reg = np.diag([1.] * len(ids) + [1e-6])
            s = np.linalg.solve(A.T @ A + reg, A.T @ want)[:-1] * .6
            self.auto = {e[0]: round(float(np.clip(v, -5, 5)), 1) for e, v in zip(ids, s)}
        return self.auto

    def round(self, base, scale, seen):
        """Четыре варианта вокруг base. Каждый заметно (от 3 дБ) отличается и от base, и от соседей."""
        first = base is None
        if first: base = dict(name='Ровный', noise=True, vad=.35, hp=True, gains=self.auto_gains(), base='')
        base = clean_preset(base); order = [s for s in STYLES if first or s != 'Ровный']
        if not first: order = [s for s in order if s not in seen] + [s for s in order if s in seen]
        out = [dict(base, style='Ровный')] if first else []
        for s in order:
            if s == 'Ровный' or len(out) == 4: continue
            k = scale if first else scale * .6
            while True:
                g = {i: float(np.clip(base['gains'][i] + k * STYLES[s].get(i, 0), -10, 10)) for i in IDS}
                near = min([distance(g, base['gains'])] + [distance(g, o['gains']) for o in out])
                if near >= 3 * max(1, scale * .8) or k > 3: break
                k += .15
            if near >= 2: out.append(clean_preset(dict(base, name=s if first else f'{base["name"]}, {s.lower()}', gains=g)) | dict(style=s))
        return out

    def split(self, text): return split_current(text)


def main(plugins, tmp, tag):
    for s in (sys.stdin, sys.stdout): s.reconfigure(encoding='utf-8')
    w = Worker(plugins, tmp, tag); out = sys.stdout; sys.stdout = sys.stderr
    for line in sys.stdin:
        try: m = json.loads(line); r = dict(ok=getattr(w, m['cmd'])(**m['args']))
        except Problem as e: r = dict(error=str(e))
        except Exception as e:
            import traceback; traceback.print_exc(); r = dict(error=f'Внутренняя ошибка: {type(e).__name__}: {e}')
        out.write(json.dumps(r, ensure_ascii=False) + '\n'); out.flush()
    os._exit(0)        # некоторые плагины падают при выгрузке
