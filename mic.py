"""Запись с микрофона через winmm (стандартный звук Windows, лишние библиотеки не нужны)."""
import ctypes as c, time
from ctypes import wintypes as w
import numpy as np

SR, CHUNK = 48000, 4800
mm = c.WinDLL('winmm')
H = c.c_void_p


class CAPS(c.Structure):
    _fields_ = [('mid', w.WORD), ('pid', w.WORD), ('ver', w.UINT), ('name', c.c_wchar * 32), ('formats', w.DWORD), ('ch', w.WORD), ('r', w.WORD)]


class FMT(c.Structure):
    _pack_ = 1; _layout_ = 'ms'
    _fields_ = [('tag', w.WORD), ('ch', w.WORD), ('sr', w.DWORD), ('bps', w.DWORD), ('align', w.WORD), ('bits', w.WORD), ('extra', w.WORD)]


class HDR(c.Structure):
    _fields_ = [('data', c.c_void_p), ('len', w.DWORD), ('rec', w.DWORD), ('user', c.c_size_t), ('flags', w.DWORD), ('loops', w.DWORD), ('next', H), ('res', c.c_size_t)]


mm.waveInGetDevCapsW.argtypes = [c.c_size_t, H, w.UINT]
mm.waveInMessage.argtypes = [H, w.UINT, c.c_size_t, c.c_size_t]
mm.waveInOpen.argtypes = [H, c.c_size_t, H, c.c_size_t, c.c_size_t, w.DWORD]
for f in ('waveInPrepareHeader', 'waveInUnprepareHeader', 'waveInAddBuffer'): getattr(mm, f).argtypes = [H, H, w.UINT]
for f in ('waveInStart', 'waveInReset', 'waveInClose'): getattr(mm, f).argtypes = [H]


def devices():
    """[{index, guid, name, default}]. guid тот же, что в строках Device: у APO."""
    d = w.DWORD(0xffffffff); st = w.DWORD()
    mm.waveInMessage(H(0xffffffff), 0x2015, c.addressof(d), c.addressof(st))          # микрофон по умолчанию
    out = []
    for i in range(mm.waveInGetNumDevs()):
        k = CAPS(); n = w.ULONG()
        if mm.waveInGetDevCapsW(i, c.byref(k), c.sizeof(k)): continue
        if mm.waveInMessage(H(i), 0x0812, c.addressof(n), 0) or not n.value: continue  # размер идентификатора
        b = c.create_unicode_buffer(n.value // 2 + 1)
        if mm.waveInMessage(H(i), 0x0811, c.addressof(b), n.value): continue
        out.append(dict(index=i, guid=b.value.split('.')[-1], name=full_name(b.value.split('.')[-1]) or k.name, default=i == d.value))
    return out


def full_name(guid):
    """winmm обрезает имя до 31 знака, полное лежит в реестре."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture\{guid}\Properties', 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            a = winreg.QueryValueEx(k, '{a45c254e-df1c-4efd-8020-67d146a850e0},2')[0]
            b = winreg.QueryValueEx(k, '{b3f8fa53-0004-438e-9003-51a46e139bfc},6')[0]
            return f'{a} {b}'
    except OSError: return None


def record(guid, seconds, stop=lambda: False, tick=lambda t, lev: None):
    """Возвращает float32 [n, 2]. tick вызывается примерно каждые 100 мс."""
    dev = next((d for d in devices() if d['guid'] == guid), None)
    if not dev: raise OSError('Микрофон не найден. Возможно, он отключён')
    f = FMT(1, 2, SR, SR * 4, 4, 16, 0); h = H()
    e = mm.waveInOpen(c.byref(h), dev['index'], c.byref(f), 0, 0, 0)
    if e: raise OSError(f'Windows не даёт открыть микрофон (код {e}). Проверь «Параметры → Конфиденциальность → Микрофон» и не занят ли он другой программой')
    n = int(seconds * SR / CHUNK); buf = np.zeros((n, CHUNK, 2), '<i2'); hs = (HDR * n)()
    try:
        for i in range(n):
            hs[i].data = buf[i].ctypes.data; hs[i].len = CHUNK * 4
            if mm.waveInPrepareHeader(h, c.byref(hs[i]), c.sizeof(HDR)) or mm.waveInAddBuffer(h, c.byref(hs[i]), c.sizeof(HDR)): raise OSError('Не удалось начать запись')
        if mm.waveInStart(h): raise OSError('Не удалось начать запись')
        done, last = 0, time.monotonic()
        while done < n and not stop():
            if hs[done].flags & 1:
                x = buf[done] / 32768; done += 1; last = time.monotonic()
                tick(done * CHUNK / SR, float(20 * np.log10(max(1e-5, abs(x).max()))))
            elif time.monotonic() - last > 4: raise OSError('Микрофон не присылает звук. Переподключи его и попробуй ещё раз')
            else: time.sleep(.02)
    finally:
        mm.waveInReset(h)
        for i in range(n): mm.waveInUnprepareHeader(h, c.byref(hs[i]), c.sizeof(HDR))
        mm.waveInClose(h)
    return (buf[:done].reshape(-1, 2) / 32768).astype('f4')
