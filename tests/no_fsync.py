"""测试专用：临时库不强制落盘，临时目录放内存盘。test_pages.py、test_farm.py 开头各导入一次，站点的代码不碰它。

为什么：farm.py 与 launcher.py 每记一条就开关一次库，每次都要等磁盘落盘几回；测试反复跑它们几万次
（test_farm.py 一遍要落盘约 36 万次，test_pages.py 约 9 万次）。磁盘一忙，测试就跟着等。
测试用的库跑完就删，断电保不保得住没有意义。只关「等落盘」，别的行为都不变。
关了落盘，同一个文件反复盖写时 ext4 仍会在关闭那一刻往盘上送，盘忙就排队，每个进程八成多的时间在等它。
临时目录改放 /dev/shm（容器里常常只有 64 MB，八个进程一起最多用 4.6 MB）；没有、快满了、不许执行（有几段要跑临时目录里的脚本），就还用原来的。
"""
import os
import sqlite3
import tempfile

_connect = sqlite3.connect


def connect(*args, **kwargs):
    db = _connect(*args, **kwargs)
    try:
        db.execute("PRAGMA synchronous = OFF")
    except sqlite3.DatabaseError:
        pass  # 坏库：留给被测的代码自己碰到
    return db


sqlite3.connect = connect


def in_memory(place="/dev/shm") -> bool:
    try:
        room = os.statvfs(place)
    except OSError:
        return False
    return os.access(place, os.W_OK | os.X_OK) and not room.f_flag & os.ST_NOEXEC and room.f_bavail * room.f_frsize >= 32 << 20


if in_memory():
    tempfile.tempdir = "/dev/shm"
