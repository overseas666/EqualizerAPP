"""Обновление через релизы GitHub: узнать о новой версии, скачать установщик, проверить его и запустить."""
import ctypes, hashlib, json, os, re, tempfile, urllib.request
from engine import Problem

CURRENT = '1.1.0'                                                 # поднять перед каждым выпуском, метка в git: v1.0.0
REPO, ASSET, MAX_SIZE = 'overseas666/EqualizerAPP', 'EqualizerAPP-Setup.exe', 300 * 2 ** 20


def number(v):
    """'v1.2.3' -> (1, 2, 3), непонятное -> None."""
    m = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', str(v)); return m and tuple(map(int, m.groups()))


def get(url, timeout): return urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'EqualizerAPP', 'Accept': '*/*'}), timeout=timeout)


def latest():
    """Новая версия или None. Нет интернета или релизов: тоже None, работать это не мешает."""
    try:
        with get(f'https://api.github.com/repos/{REPO}/releases/latest', 8) as r: j = json.loads(r.read(2 ** 21))
        v = number(j['tag_name']); a = next(a for a in j['assets'] if a['name'] == ASSET)
        sha = re.fullmatch('sha256:([0-9a-f]{64})', a.get('digest') or '')
        if not v or v <= number(CURRENT) or not sha or not a['browser_download_url'].startswith(f'https://github.com/{REPO}/releases/download/'): return None
        return dict(version='.'.join(map(str, v)), notes=(j.get('body') or '').strip()[:1000], url=a['browser_download_url'], sha=sha[1])
    except (OSError, ValueError, KeyError, TypeError, StopIteration): return None


def download(new):
    """Установщик запускается, только если его контрольная сумма совпала с той, что показывает GitHub."""
    path = os.path.join(tempfile.mkdtemp(prefix='EqualizerAPP_update_'), ASSET); h, n = hashlib.sha256(), 0
    try:
        with get(new['url'], 30) as r, open(path, 'wb') as f:
            while b := r.read(2 ** 18):
                n += len(b); h.update(b); f.write(b)
                if n > MAX_SIZE: raise Problem('Файл обновления слишком большой, я его не запускаю')
    except OSError: raise Problem('Обновление не скачалось. Проверь интернет и попробуй ещё раз')
    if h.hexdigest() != new['sha']: os.remove(path); raise Problem('Файл обновления повреждён, я его не запускаю. Попробуй ещё раз')
    return path


def launch(path):
    """Права администратора запрашивает сам установщик."""
    if ctypes.windll.shell32.ShellExecuteW(None, 'open', path, '/SILENT /NORESTART /UPDATE=1', None, 1) <= 32: raise Problem('Обновление не запустилось: Windows не дала разрешение')
