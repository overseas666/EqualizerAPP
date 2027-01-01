"""Проверка плагина высоты голоса на искусственном голосе: python test_voice.py"""
import ctypes as c, unittest
import numpy as np
import engine as e


def vowel(f0, sr=48000, secs=2, seed=3):
    """Гласная «а»: импульсы связок через четыре резонанса, высота немного гуляет."""
    n = int(secs * sr); f = f0 * (1 + .01 * np.sin(2 * np.pi * 4 * np.arange(n) / sr)); ph = np.cumsum(f) / sr
    x = np.diff(np.floor(ph), prepend=0) + 1e-3 * np.random.default_rng(seed).standard_normal(n); F = np.fft.rfftfreq(n, 1 / sr)
    h = sum(g / (1 - (F / r) ** 2 + 1j * F / r / q) for r, q, g in ((700, 7, 1), (1200, 10, .6), (2600, 14, .3), (3500, 15, .15)))
    x = np.fft.irfft(np.fft.rfft(x) * h, n); return np.column_stack([x, x]) * .25 / abs(x).max()


def pitch(x, sr=48000, lo=40, hi=700):
    """Высота по автокорреляции и то, насколько звук периодичен (1: идеально)."""
    f, r = [], []
    for i in range(sr // 2, len(x) - 4096, 4096):
        w = x[i:i + 4096] * np.hanning(4096); a = np.fft.irfft(abs(np.fft.rfft(w, 16384)) ** 2)[:2048]; a /= np.fft.irfft(abs(np.fft.rfft(np.hanning(4096), 16384)) ** 2)[:2048]; a /= a[0]
        s = a[sr // hi:sr // lo]; k = int(np.argmax(s > .93 * s.max())); k += int(np.argmax(s[k:k + sr // 2000 + 1])); f.append(sr / (k + sr // hi)); r.append(s[k])
    return float(np.median(f)), float(np.median(r))


def plug(line, sr=48000, block=480):
    s = e.stages(line)[0]; v = e.Vst('', s[1]); v.setnamed(s[2]); v.op(10, o=float(sr)); v.block = block; return v


class T(unittest.TestCase):
    def test_pitch(self):
        for f0 in (90, 120, 200):
            for st in (-7, -4, 5, 10):
                got, clean = pitch(plug(e.VOICE(st)).run(vowel(f0))[:, 0]); self.assertAlmostEqual(12 * np.log2(got / f0), st, delta=.35, msg=(f0, st, got)); self.assertGreater(clean, .8, (f0, st))
    def test_neutral_is_clean(self):
        x = vowel(120); y = plug(e.VOICE(0)).run(x)[:, 0]; d = 720; self.assertLess(abs(y[d:] - x[:-d, 0]).max(), 1e-4)
    def test_loudness_steady(self):
        for st in (-7, 10): y = plug(e.VOICE(st)).run(vowel(120))[24000:, 0]; r = e.db(np.sqrt((y[:len(y) // 2400 * 2400].reshape(-1, 2400) ** 2).mean(1))); self.assertLess(np.ptp(r), 3, st)
    def test_block_size_does_not_matter(self):
        x = vowel(120, secs=1); l = e.FX['ogre'][1][0]; a = plug(l).run(x); [np.testing.assert_allclose(plug(l, block=b).run(x), a, atol=1e-6) for b in (64, 441, 4800)]
    def test_rates_and_bad_input(self):
        """Плагин живёт в службе звука Windows: ни на каком входе нельзя падать и отдавать мусор."""
        for sr in e.RATES:
            for l in (e.FX['ogre'][1][0], e.FX['troll'][1][0], e.VOICE(-12, 12, .5, 1), e.VOICE(12, -12, .5, 1)):
                v = plug(l, sr); x = vowel(120, sr, 1); self.assertTrue(np.isfinite(v.run(x)).all()); x[::97] = np.nan; x[5::89] = np.inf; x[7::83] = 1e30; y = v.run(x); self.assertTrue(np.isfinite(y).all()); self.assertLess(abs(y).max(), 50)
        v = plug(e.VOICE(-7)); v.run(np.zeros((48000, 2))); self.assertEqual(abs(v.run(np.zeros((48000, 2)))).max(), 0)
    def test_params(self):
        v = plug(e.VOICE(-7, -12, .3, .5)); self.assertEqual([v.text(8, i) for i in range(4)], ['Pitch', 'Second', 'Mix', 'Wobble']); self.assertEqual(v.text(7, 0), '-7.0')
        v.e.setp(v.p, 99, 1.); v.e.setp(v.p, -1, 1.); v.e.setp(v.p, 0, 7.); v.e.setp(v.p, 0, float('nan')); self.assertEqual(v.text(7, 0), '-7.0')


if __name__ == '__main__': unittest.main()
