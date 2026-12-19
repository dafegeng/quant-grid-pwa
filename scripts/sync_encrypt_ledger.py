#!/usr/bin/env python3
r"""
sync_encrypt_ledger.py — 本地加密打包量化账本（仅打包 live_account，零明文入库）| v1.0 | 2026-12-19
====================================================================================================
安全红线：
1. 只读本地 D:\Dropbox\Dropbox\协作中转\项目部\01_量化部\任务与产出\quant_ledger\daily_state.json，绝不修改源文件；
2. 仅提取 live_account（方案⑤ 3只网格模拟组合），自动剥离顶层历史 000783 字段；
3. 使用与每日情报 PWA 相同的 PBKDF2-SHA256 (200,000次) + AES-256-GCM 加密写入 data/ledger.enc.json；
4. 加密后立即执行一次内存解密回读校验，确保密文 100% 完整可用。
"""

import sys

sys.dont_write_bytecode = True

import argparse
import base64
import datetime
import getpass
import json
import os
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

DEFAULT_LOCAL_LEDGER = Path(
    r"D:\Dropbox\Dropbox\协作中转\项目部\01_量化部\任务与产出\quant_ledger\daily_state.json"
)
ITERATIONS = 200_000
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))


def derive_key(passphrase: str, salt: bytes, iterations: int = ITERATIONS) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_json(obj: dict, passphrase: str) -> dict:
    salt = os.urandom(16)
    iv = os.urandom(12)
    key = derive_key(passphrase, salt, ITERATIONS)
    plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(key).encrypt(iv, plain, None)
    return {
        "v": 1,
        "alg": "AES-256-GCM",
        "kdf": "PBKDF2-SHA256",
        "iter": ITERATIONS,
        "salt": base64.b64encode(salt).decode("ascii"),
        "iv": base64.b64encode(iv).decode("ascii"),
        "ct": base64.b64encode(ct).decode("ascii"),
    }


def decrypt_json(enc_obj: dict, passphrase: str) -> dict:
    salt = base64.b64decode(enc_obj["salt"])
    iv = base64.b64decode(enc_obj["iv"])
    ct = base64.b64decode(enc_obj["ct"])
    iters = int(enc_obj.get("iter", ITERATIONS))
    key = derive_key(passphrase, salt, iters)
    plain = AESGCM(key).decrypt(iv, ct, None)
    return json.loads(plain.decode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description="Encrypt local live_account ledger for Quant PWA")
    parser.add_argument("--src", default=str(DEFAULT_LOCAL_LEDGER), help="Path to local daily_state.json")
    parser.add_argument("--out", default="data/ledger.enc.json", help="Output encrypted ledger path")
    args = parser.parse_args()

    src_path = Path(args.src)
    if not src_path.is_file():
        print(f"[ERROR] 找不到本地账本文件：{src_path}")
        return 1

    passphrase = os.environ.get("QUANT_PASSPHRASE", "").strip()
    if not passphrase:
        passphrase = getpass.getpass("请输入 QUANT_PASSPHRASE 解锁口令（输入时不显示）：").strip()
    if len(passphrase) < 4:
        print("[ERROR] 口令长度至少 4 位。")
        return 2

    raw = json.loads(src_path.read_text(encoding="utf-8"))
    live_account = raw.get("live_account")
    if not isinstance(live_account, dict) or not live_account.get("stocks"):
        print("[ERROR] daily_state.json 缺少有效的 live_account.stocks。")
        return 3

    payload = {
        "synced_at": datetime.datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S"),
        "live_account": live_account,
    }
    enc_obj = encrypt_json(payload, passphrase)

    # 内存回读验证
    check = decrypt_json(enc_obj, passphrase)
    assert check["live_account"].get("processed_date") == live_account.get("processed_date")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(enc_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    st_cnt = len(live_account.get("stocks") or {})
    pdate = live_account.get("processed_date", "-")
    print(f"[OK] 已加密同步 {st_cnt} 只标的账本（processed_date={pdate}）-> {out_path} ({out_path.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
