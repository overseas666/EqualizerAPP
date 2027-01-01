"""Собирает плагин высоты голоса: python voice/build.py. Нужен пакет ziglang (в нём компилятор C).

Готовый DLL лежит в репозитории, поэтому для запуска и для установщика компилятор не нужен.
Изменился звук плагина: подними номер в имени (VOICE_DLL в engine.py). Старые пресеты останутся на прежнем файле.
"""
import os, subprocess, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, os.path.dirname(HERE))
import engine
out = os.path.join(HERE, engine.VOICE_DLL)
subprocess.run([sys.executable, '-m', 'ziglang', 'cc', '-shared', '-O2', '-s', '-Wall', '-Wextra', '-target', 'x86_64-windows-gnu', '-o', out, os.path.join(HERE, 'voice.c')], check=True)
for n in ('voice.lib', os.path.splitext(engine.VOICE_DLL)[0] + '.pdb'):     # побочные файлы сборки
    if os.path.exists(p := os.path.join(HERE, n)): os.remove(p)
print(out, os.path.getsize(out), 'байт')
