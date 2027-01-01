"""Собирает dist/EqualizerAPP-Setup.exe: python installer/build.py [--test ПАПКА] [--skip-app]

Нужны пакеты из requirements.txt и Inno Setup 6.7. Шумодав скачивается с GitHub автора, сумма проверяется.
"""
import argparse, glob, hashlib, os, subprocess, sys, tempfile, urllib.request, zipfile
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, ROOT)
import engine, update
RNN = ('https://github.com/werman/noise-suppression-for-voice/releases/download/v1.22/win-rnnoise.zip', '7fc1a031438c27cb5731bdd4b627cc890387752c26436fd7e7b29a9c67cc708e')
WORK = os.path.join(tempfile.gettempdir(), 'eqapp_build')          # не в папке проекта: её синхронизирует OneDrive


def fetch(url, sha):
    p = os.path.join(HERE, 'cache', url.rsplit('/', 1)[1]); os.makedirs(os.path.dirname(p), exist_ok=True)
    if not os.path.exists(p): urllib.request.urlretrieve(url, p)
    with open(p, 'rb') as f:
        if hashlib.sha256(f.read()).hexdigest() != sha: sys.exit(f'Не сошлась контрольная сумма: {p}')
    return p


def iscc():
    for b in (os.environ.get('LOCALAPPDATA', '') + r'\Programs', os.environ.get('ProgramFiles(x86)', ''), os.environ.get('ProgramFiles', '')):
        if os.path.exists(p := os.path.join(b, 'Inno Setup 6', 'ISCC.exe')): return p
    sys.exit('Не найден Inno Setup 6')


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('--test'); ap.add_argument('--skip-app', action='store_true'); a = ap.parse_args(); os.makedirs(WORK, exist_ok=True)
    v = '.'.join(map(str, update.number(update.CURRENT)))
    plugin = os.path.join(WORK, 'rnnoise_stereo.dll')
    with zipfile.ZipFile(fetch(*RNN)) as z, open(plugin, 'wb') as f: f.write(z.read('win-rnnoise/vst/rnnoise_stereo.dll'))
    if not a.skip_app:
        info = os.path.join(WORK, 'version.txt'); n = tuple(update.number(v)) + (0,)
        with open(info, 'w', encoding='utf-8') as f:
            f.write(f"VSVersionInfo(ffi=FixedFileInfo(filevers={n}, prodvers={n}), kids=[StringFileInfo([StringTable('041904B0', [StringStruct('FileDescription', 'EqualizerAPP'), StringStruct('ProductName', 'EqualizerAPP'), StringStruct('FileVersion', '{v}'), StringStruct('ProductVersion', '{v}')])]), VarFileInfo([VarStruct('Translation', [1049, 1200])])])")
        subprocess.run([sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--log-level', 'WARN', '--windowed', '--onedir', '--name', 'EqualizerAPP', '--icon', os.path.join(HERE, 'icon.ico'), '--version-file', info,
                        '--add-data', os.path.join(ROOT, 'web', 'index.html') + os.pathsep + 'web', '--add-data', engine.VOICE_FILE + os.pathsep + 'voice', '--exclude-module', 'tkinter', '--exclude-module', 'PIL',
                        '--distpath', os.path.join(WORK, 'dist'), '--workpath', os.path.join(WORK, 'work'), '--specpath', WORK, os.path.join(ROOT, 'app.py')], check=True)
    out = a.test or os.path.join(ROOT, 'dist')
    subprocess.run([iscc(), '/Qp', f'/DVersion={v}', f'/DDist={os.path.join(WORK, "dist", "EqualizerAPP")}', f'/DPlugin={plugin}', f'/DVoice={engine.VOICE_FILE}', f'/DOut={out}'] + ([f'/DTestRoot={a.test}'] if a.test else []) + [os.path.join(HERE, 'setup.iss')], check=True)
    for p in glob.glob(os.path.join(out, 'EqualizerAPP-Setup*.exe')): print(p, round(os.path.getsize(p) / 2 ** 20, 1), 'МБ')


if __name__ == '__main__': main()
