"""Проверка установки и отката на временной папке. Настоящий конфиг не используется: python test_apo.py"""
import json, os, tempfile, unittest
from unittest import mock
import apo
from apo import Apo, OWN, wrap, unwrap
from engine import Problem
G, G2 = '{5e8951f4-c680-4a02-8e90-57a0b54a9d13}', '{11111111-c680-4a02-8e90-57a0b54a9d13}'
ORIG = ['Preamp: -3 dB', '', 'a\r\nb\r\n', '\ufeffDevice: Наушники\nPreamp: -5 dB\n']


class T(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.c = os.path.join(self.t.name, 'c'); os.mkdir(self.c); self.put(b'Preamp: -3 dB'); self.a = self.new()
    def tearDown(self): self.t.cleanup()
    def new(self): return Apo(os.path.join(self.t.name, 'd'), self.c)
    def put(self, b):
        with open(os.path.join(self.c, 'config.txt'), 'wb') as f: f.write(b)
    def state(self): return self.a.read('config.txt'), self.a.read(OWN)

    def test_wrap_is_lossless(self):
        for s in [o.encode() for o in ORIG] + ['Привет'.encode('cp1251')]:
            self.assertEqual(unwrap(wrap(s, G)), (s, G)); self.assertEqual(unwrap(wrap(s, G).replace(b'\r\n', b'\n'))[1], G)
    def test_install_undo(self):
        s0 = self.state(); self.a.install_preset(G, 'Preamp: 1 dB\n', 'x'); s1 = self.state(); self.a.install_preset(G2, 'Preamp: 2 dB\n', 'y')
        self.assertEqual(self.a.status()['guid'], G2); self.assertEqual(self.a.undo(), dict(changed=False)); self.assertEqual(self.state(), s1)
        self.a.undo(); self.assertEqual(self.state(), s0); self.assertRaises(Problem, self.a.undo)
    def test_undo_notices_manual_edit(self):
        s0 = self.state(); self.a.install_preset(G, 'Preamp: 1 dB\n', 'x'); self.put(self.state()[0] + b'# mine'); s = self.state()
        self.assertEqual(self.a.undo(), dict(changed=True)); self.assertEqual(self.state(), s); self.a.undo(True); self.assertEqual(self.state(), s0)
    def test_remove_keeps_later_edits(self):
        self.a.install_preset(G, 'Preamp: 1 dB\n', 'x'); self.put(self.state()[0].replace(b'-3', b'-4') + b'# tail'); self.a.remove()
        self.assertEqual(self.state(), (b'Preamp: -4 dB# tail', None))
    def test_bypass_restores(self):
        for first in (True, False):
            s = self.state()
            with self.assertRaises(ValueError):
                with self.a.bypass(G): self.assertNotEqual(self.state(), s); raise ValueError
            self.assertEqual(self.state(), s); self.assertFalse(os.path.exists(self.a.journal)); self.a.install_preset(G, 'Preamp: 1 dB\n', 'x')
    def test_crash_then_restart(self):
        s = self.state(); cm = self.a.bypass(G); cm.__enter__()
        self.assertNotEqual(self.state(), s); b = self.new(); self.assertTrue(b.recover()); self.assertEqual(self.state(), s); self.assertFalse(b.recover())
    def test_crash_then_edit_keeps_edit(self):
        cm = self.a.bypass(G); cm.__enter__(); self.put(self.state()[0].replace(b'-3', b'-4')); self.new().recover(); self.assertEqual(self.state(), (b'Preamp: -4 dB', None))
    def test_broken_block_refused(self):
        self.put(b'# >>> EqualizerAPP broken'); self.assertRaises(Problem, self.a.install_preset, G, 'x', 'x'); self.assertEqual(self.state()[0], b'# >>> EqualizerAPP broken')
    def test_failed_write_rolls_back(self):
        s = self.state(); w = self.a.write; n = []
        def bad(f, b):
            if f == 'config.txt' and not n: n.append(1); raise Problem('нет прав')
            w(f, b)
        self.a.write = bad; self.assertRaises(Problem, self.a.install_preset, G, 'Preamp: 1 dB\n', 'x'); self.assertEqual(self.state(), s)
    def test_bad_guid(self): self.assertRaises(Problem, self.a.install_preset, 'x"\r\nPreamp: 9', 'x', 'x')
    def test_current_by_device(self):
        self.put(f'Preamp: -1 dB\nDevice: Наушники\nPreamp: -5 dB\nDevice: Mic {G}\nPreamp: -7 dB\nDevice: all\nPreamp: -2 dB'.encode())
        self.assertEqual(self.a.current(G, 'Mic Fifine').split('\n'), ['Preamp: -1 dB', 'Preamp: -7 dB', 'Preamp: -2 dB'])

    def test_attached(self):
        """Реестр подменён: микрофон без APO, с APO, с APO другой версии во вложенном ключе и неизвестный."""
        import winreg; B = rf'SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Capture\{G}'; C = '{12345678-FAED-4822-828A-82A81A6F018F}'
        def check(tree, dll=''):
            class K:
                def __init__(s, p): s.p = p
                def __enter__(s): return s
                def __exit__(s, *a): pass
            def op(r, p, *a):
                if p not in tree: raise FileNotFoundError
                return K(p)
            def qv(r, p):
                if C not in p or not dll: raise FileNotFoundError
                return dll
            kids = lambda k: [p[len(k.p) + 1:] for p in tree if p.startswith(k.p + '\\') and '\\' not in p[len(k.p) + 1:]]
            with mock.patch.multiple(winreg, OpenKey=op, QueryValue=qv, QueryInfoKey=lambda k: (len(kids(k)), len(tree[k.p]), 0), EnumValue=lambda k, i: ('x', tree[k.p][i], 1), EnumKey=lambda k, i: kids(k)[i]): return apo.attached(G)
        F = B + r'\FxProperties'
        self.assertIsNone(check({})); self.assertIs(check({B: []}), False); self.assertIs(check({B: [], F: ['{27384E53-9860-0AC3-9519-C60EBCAA2C71}', 5, b'x']}), False)
        self.assertIs(check({B: [], F: [apo.CLASSES[1].lower()]}), True); self.assertIs(check({B: [], F: [], F + r'\User': [['a', C]]}, r'C:\x\EqualizerAPO.dll'), True); self.assertIs(check({B: [], F: [C]}, r'C:\x\other.dll'), False)
    def test_picker(self):
        d = self.a.install = os.path.join(self.t.name, 'apo'); os.mkdir(d); self.assertIsNone(self.a.picker())
        for n, s in (('Configurator.exe', 'Configurator'), ('DeviceSelector.exe', 'Device Selector')): open(os.path.join(d, n), 'w').close(); self.assertEqual(os.path.basename(self.a.picker()), n); self.assertEqual(self.a.status()['picker'], s)
    def test_clear_and_back(self):
        s0 = self.state(); self.a.clear(G, 'Мой'); self.assertEqual(self.a.cleared(G), 'Мой'); self.assertIsNone(self.a.cleared(G2))
        self.assertIn(b'Preamp: -3 dB', self.state()[0]); self.a.undo(); self.assertEqual(self.state(), s0); self.assertIsNone(self.a.cleared(G))


class Stash(unittest.TestCase):
    """Пресет сохраняется слово в слово, снимается и возвращается."""
    def setUp(self):
        import app, mic; self.t = tempfile.TemporaryDirectory(); self.c = os.path.join(self.t.name, 'c'); os.mkdir(self.c)
        self.m, mic.devices = (mic, mic.devices), lambda: [dict(guid=G, name='Mic', default=True, index=0)]; self.app = app
    def tearDown(self): self.a.close(); self.m[0].devices = self.m[1]; self.t.cleanup()
    def start(self, b):
        with open(os.path.join(self.c, 'config.txt'), 'wb') as f: f.write(b)
        self.a = self.app.App(os.path.join(self.t.name, 'd'), self.c)
    def test_round_trip(self):
        t = '# мой\r\nPreamp: -3 dB\r\nFilter: ON PK Fc 100 Hz Gain 3 dB Q 1'; self.start(t.encode()); a = self.a
        self.assertEqual(a.do_current(G)['chain'], ['Громкость −3,0 дБ', 'Эквалайзер']); n = a.do_stash(G, ' Мой  пресет ')['name']; self.assertEqual(n, 'Мой пресет')
        c = a.do_current(G); self.assertEqual((c['chain'], c['cleared'], c['text']), ([], n, None)); self.assertRaises(Problem, a.do_stash, G, 'x')
        a.do_restore(G, n); c = a.do_current(G); self.assertEqual((c['text'].split('\n'), c['saved']), (t.split('\r\n'), n))
        self.assertEqual(a.do_stash(G, 'другое')['name'], n); self.assertEqual(len(a.presets()), 1); a.texts['a1'] = '# x\nPreamp: 1 dB\n'; self.assertRaises(Problem, a.do_save, dict(name=n), 'a1')
    def test_unusual_lines_kept(self):
        self.start('GraphicEQ: 25 0; 40 3'.encode()); self.a.do_stash(G, 'Г'); p = self.a.presets()[0]; self.assertTrue(p['locked']); self.assertEqual(p['text'], 'GraphicEQ: 25 0; 40 3')
    def test_not_saved_not_removed(self):
        self.start(b'Preamp: -3 dB'); self.a.save_presets = lambda p: None; self.assertRaises(Problem, self.a.do_stash, G, 'x'); self.assertEqual(self.a.do_current(G)['text'], 'Preamp: -3 dB')
    def test_name_taken(self):
        self.start(b'Preamp: -3 dB'); self.a.texts['a1'] = '# x\nPreamp: 1 dB\n'; self.a.do_save(dict(name='А'), 'a1'); self.assertEqual(self.a.do_stash(G, 'А')['name'], 'А 2'); self.assertEqual(len(self.a.presets()), 2)

    def test_save_and_turn_on(self):
        self.start(b'Preamp: -3 dB'); a = self.a; self.assertRaises(Problem, a.do_save, dict(name='А'), 'a1'); a.texts['a1'] = '# EqualizerAPP: x\nPreamp: 1 dB\n'; a.texts['a2'] = '# x\nPreamp: 2 dB\n'
        self.assertRaises(Problem, a.do_save, dict(name='  '), 'a1'); a.do_save(dict(name=' Мой   голос ', tilt=-2, hum=True), 'a1'); p = a.presets()[0]; self.assertEqual((p['name'], p['tilt'], p['hum']), ('Мой голос', -2, True))
        a.do_restore(G, 'Мой голос'); c = a.do_current(G); self.assertEqual((c['text'], c['saved']), ('# EqualizerAPP: Мой голос\nPreamp: 1 dB', 'Мой голос'))
        self.assertEqual(a.do_stash(G, 'x')['name'], 'Мой голос'); self.assertEqual(len(a.presets()), 1)          # свой пресет второй раз не сохраняем
        a.do_save(dict(name='Б'), 'a2'); a.do_save(dict(name='Мой голос'), 'a2'); self.assertEqual([q['name'] for q in a.presets()], ['Мой голос', 'Б']); self.assertIn('Preamp: 2 dB', a.presets()[0]['ready'])
        a.do_install(G, 'a2', 'Мой голос'); self.assertEqual(a.do_current(G)['saved'], 'Мой голос')

    def test_recording_kept(self):
        import numpy as np; self.start(b'Preamp: -3 dB'); a = self.a; got = []; a.engine.load = lambda p: got.append(np.load(p)) or dict(notes=[]); n = lambda: [f for f in os.listdir(a.data) if f.startswith('recording_')]
        self.assertFalse(a.do_state()['last']); self.assertRaises(Problem, a.do_resume); i = a.load(np.ones((9, 2)))['rec']; self.assertEqual(n(), [f'recording_{i}.npy']); self.assertTrue(a.do_state()['last'])
        j = a.load(np.full((5, 2), 2))['rec']; self.assertEqual(n(), [f'recording_{j}.npy']); a.close(); self.a = a = self.app.App(a.data, self.c); a.engine.load = lambda p: got.append(np.load(p)) or dict(notes=[])   # хранится только последняя, переживает перезапуск
        self.assertEqual(a.do_resume()['rec'], j); self.assertEqual(got[-1].tolist(), [[2, 2]] * 5)
        def bad(p): raise Problem('тишина')
        a.engine.load = bad; self.assertRaises(Problem, a.load, np.zeros((5, 2))); self.assertEqual(n(), [f'recording_{j}.npy']); a.do_forget(); self.assertEqual(n(), [])                                 # неудачная запись хорошую не затирает
    def test_echo_files(self):
        self.start(b'Preamp: -3 dB'); a = self.a; w = lambda: sorted(n for n in os.listdir(self.c) if n.endswith('.wav')); t = '# x\nConvolution: EqualizerAPP_echo_`sampleRate`.wav\n'
        a.texts['a1'] = t; a.do_save(dict(name='Э', fx=['echo']), 'a1'); self.assertEqual(w(), []); a.do_restore(G, 'Э'); self.assertEqual(len(w()), 6); self.assertEqual(a.do_current(G)['chain'], ['Отзвук'])
        a.do_remove(); self.assertEqual(w(), []); a.do_undo(); self.assertEqual(len(w()), 6)                        # вернули пресет: вернулись и файлы

    def test_voice_plugin(self):
        import engine as e; self.start(b'Preamp: -3 dB'); a = self.a; a.apo.plugins = d = os.path.join(self.t.name, 'p'); os.mkdir(d); t = '# x\n' + '\n'.join(e.FX['ogre'][1]) + '\n'
        a.texts['a1'] = t; a.do_install(G, 'a1', 'Огр'); self.assertEqual(os.listdir(d), [])     # проверочный режим настоящую папку APO не трогает
        a.test_config = False; a.do_install(G, 'a1', 'Огр'); self.assertEqual(os.listdir(d), [e.VOICE_DLL]); self.assertEqual(a.do_current(G)['chain'], ['Высота голоса', 'Эквалайзер'])
        os.remove(os.path.join(d, e.VOICE_DLL)); s = [a.apo.read(n) for n in ('config.txt', OWN)]
        with mock.patch.object(self.app, 'put_voice', side_effect=PermissionError), mock.patch.object(self.app.ctypes, 'windll') as w:          # права не дали: в APO ничего не меняется
            w.shell32.ShellExecuteW.return_value = 5; self.assertRaises(Problem, a.do_install, G, 'a1', 'Огр')
        self.assertEqual([a.apo.read(n) for n in ('config.txt', OWN)], s)
    def test_quit_while_recording(self):
        self.start(b'Preamp: -3 dB')
        with self.a.busy: self.assertRaises(Problem, self.a.do_quit); self.assertFalse(self.a.quit); self.a.do_quit(force=True); self.assertTrue(self.a.quit)


class Preset(unittest.TestCase):
    def test_fx(self):
        import engine as e; c = lambda *v: e.clean_preset(dict(fx=list(v)))['fx']
        self.assertEqual(c('echo', 'bass', 'нет', 5), ['bass', 'echo']); self.assertEqual(c('phone', 'walkie'), ['walkie']); self.assertEqual(e.clean_preset(dict(fx='echo'))['fx'], [])
        for i in e.FX: p = e.clean_preset(dict(fx=[i])); l = e.eq_lines(p) + e.space_lines(p); self.assertEqual(len(e.stages('\n'.join(l))), len(l))
        self.assertRaises(e.Problem, e.stages, 'Convolution: other.wav')
    def test_voice_order(self):
        import engine as e; p = e.clean_preset(dict(fx=['phone', 'troll', 'ogre', 'bass'])); self.assertEqual(p['fx'], ['bass', 'ogre', 'phone']); l = e.eq_lines(p)     # сначала тембр, потом высота, потом телефон
        self.assertLess(l.index(e.FX['bass'][1][0]), l.index(e.FX['ogre'][1][0])); self.assertLess(l.index(e.FX['ogre'][1][0]), l.index(e.FX['phone'][1][0]))
    def test_lines(self):
        import engine as e; f = lambda **k: e.eq_lines(e.clean_preset(dict(hp=False, **k)))
        self.assertEqual(f(), []); self.assertEqual(f(gains=dict(mid=1), tilt=5)[2], 'Filter: ON PK Fc 1200 Hz Gain 3 dB Q 0.9'); self.assertEqual(f(hum=True, humf=320, humg=4), ['Filter: ON PK Fc 320 Hz Gain -4 dB Q 1.2'])
        self.assertEqual(f(hum=False, humg=4), []); self.assertIn('Filter: ON PK Fc 3000 Hz Gain -4 dB Q 0.9', f(tilt=-5)); self.assertEqual(e.clean_preset(dict(tilt=99, push='3', humf=1))['tilt'], 5)
        for p in (dict(tilt=-3.3, gains=dict(air=2)), dict(hum=True)): self.assertEqual(len(e.stages('\n'.join(f(**p)))), len(f(**p)))     # каждую строку понимает и рендер


if __name__ == '__main__': unittest.main()
