"""Проверка обновления без интернета: python test_update.py"""
import hashlib, io, json, os, shutil, unittest
from unittest import mock
import update
from engine import Problem
DATA = b'MZ' + b'x' * 600000
SHA = hashlib.sha256(DATA).hexdigest()
URL = f'https://github.com/{update.REPO}/releases/download/v9.0.0/{update.ASSET}'


def release(tag='v9.0.0', digest='sha256:' + SHA, url=URL, name=update.ASSET): return json.dumps(dict(tag_name=tag, body=' Новое ', assets=[dict(name=name, digest=digest, browser_download_url=url)])).encode()
def net(b): return mock.patch.object(update, 'get', side_effect=b if isinstance(b, Exception) else lambda *a: io.BytesIO(b))


class T(unittest.TestCase):
    def test_finds_newer(self):
        with net(release()): self.assertEqual(update.latest(), dict(version='9.0.0', notes='Новое', url=URL, sha=SHA))
    def test_compares_as_numbers(self):
        with mock.patch.object(update, 'CURRENT', '1.9.0'):
            with net(release('v1.10.0')): self.assertEqual(update.latest()['version'], '1.10.0')
            for old in ('v1.9.0', 'v1.8.9', 'v0.99.0'):
                with net(release(old)): self.assertIsNone(update.latest())
    def test_ignores_everything_suspicious(self):
        for b in (release('beta'), release(digest=None), release(digest='sha256:12'), release(url='https://evil.example/' + update.ASSET), release(name='other.exe'), b'{}', b'[]', b'not json', OSError()):
            with net(b): self.assertIsNone(update.latest())
    def test_download_checks_sum(self):
        with net(DATA): p = update.download(dict(url=URL, sha=SHA))
        with open(p, 'rb') as f: self.assertEqual(f.read(), DATA)
        shutil.rmtree(os.path.dirname(p))
        for b in (DATA + b'!', OSError()):
            with net(b): self.assertRaises(Problem, update.download, dict(url=URL, sha=SHA))
    def test_size_limit(self):
        with net(DATA), mock.patch.object(update, 'MAX_SIZE', 1000): self.assertRaises(Problem, update.download, dict(url=URL, sha=SHA))


if __name__ == '__main__': unittest.main()
