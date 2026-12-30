#!/usr/bin/env python3
"""Entrypoint sandbox make.fun untuk Kortopi Crypto Steady.

Menyalin PREDICTED.json (bind agent predicted.gg) ke /output/PREDICTED.json
setelah validasi JSON, dengan tulis atomik agar output tidak setengah jadi.
Tidak ada trading atau kredensial di sini; runner live ada di bot.py.
"""
import json
import os
import shutil


def find_source():
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in ("/bot/PREDICTED.json", "PREDICTED.json",
                      os.path.join(here, "PREDICTED.json")):
        if os.path.isfile(candidate):
            return candidate
    return None


def main():
    src = find_source()
    if src is None:
        raise SystemExit("PREDICTED.json tidak ditemukan")
    with open(src, encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict) or not payload:
        raise SystemExit("PREDICTED.json harus objek JSON tidak kosong")
    os.makedirs("/output", exist_ok=True)
    tmp = "/output/PREDICTED.json.tmp"
    shutil.copyfile(src, tmp)
    fd = os.open(tmp, os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.path.getsize(tmp) != os.path.getsize(src):
        raise SystemExit("Salinan PREDICTED.json tidak lengkap")
    os.replace(tmp, "/output/PREDICTED.json")


if __name__ == "__main__":
    main()
