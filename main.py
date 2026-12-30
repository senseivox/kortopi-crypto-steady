#!/usr/bin/env python3
"""Entrypoint sandbox make.fun: salin PREDICTED.json ke /output/PREDICTED.json.

Perbaikan kecil: fsync file tujuan agar salinan benar-benar tersimpan di
disk sebelum proses keluar, dan verifikasi ukuran salinan sama dengan sumber
agar kegagalan tulis tidak lolos diam-diam.
"""
import os
import shutil


def main():
    src = None
    for candidate in ("/bot/PREDICTED.json", "PREDICTED.json",
                      os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")):
        if os.path.exists(candidate):
            src = candidate
            break
    if src is None:
        raise SystemExit("PREDICTED.json tidak ditemukan")
    os.makedirs("/output", exist_ok=True)
    dst = "/output/PREDICTED.json"
    shutil.copyfile(src, dst)
    # Pastikan isi tersimpan sebelum sandbox membaca output.
    fd = os.open(dst, os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.path.getsize(dst) != os.path.getsize(src):
        raise SystemExit("Salinan PREDICTED.json tidak lengkap")


if __name__ == "__main__":
    main()
