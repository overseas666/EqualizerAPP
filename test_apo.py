"""Проверка установки и отката на временной папке. Настоящий конфиг не используется: python test_apo.py"""
import json, os, tempfile, unittest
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


if __name__ == '__main__': unittest.main()
