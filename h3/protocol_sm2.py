# -*- coding: utf-8 -*-
"""
纯 Python SM2 实现 (GB/T 32918.4-2016)
匹配 browser sm2 helper 的 sm2Encrypt(data, pub, 1) 行为:
  - 先 base64(utf8(data)) 得到 ASCII 串, 再对该串的字节做 SM2 加密
  - cipherMode = 1 -> C1C3C2
  - 输出 '04' + x1 + y1 + C3 + C2 (全 hex)
"""
import hashlib
import base64
import os

# ---------- SM3 ----------
IV = 0x7380166f, 0x4914b2b9, 0x172442d7, 0xda8a0600, 0xa96f30bc, 0x163138aa, 0xe38dee4d, 0xb0fb0e4e
T1 = 0x79cc4519
T2 = 0x7a879d8a


def _rotl(x, n):
    n %= 32
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def _ff(x, y, z, j):
    return (x ^ y ^ z) if j < 16 else ((x & y) | (x & z) | (y & z))


def _gg(x, y, z, j):
    return (x ^ y ^ z) if j < 16 else ((x & y) | ((~x & 0xFFFFFFFF) & z))


def _p0(x):
    return x ^ _rotl(x, 9) ^ _rotl(x, 17)


def _p1(x):
    return x ^ _rotl(x, 15) ^ _rotl(x, 23)


def sm3(msg: bytes) -> bytes:
    m = bytearray(msg)
    l = len(msg) * 8
    m.append(0x80)
    while (len(m) % 64) != 56:
        m.append(0)
    m += l.to_bytes(8, 'big')
    v = list(IV)
    for i in range(0, len(m), 64):
        b = m[i:i + 64]
        w = [int.from_bytes(b[j * 4:j * 4 + 4], 'big') for j in range(16)]
        for j in range(16, 68):
            w.append(_p1(w[j - 16] ^ w[j - 9] ^ _rotl(w[j - 3], 15)) ^ _rotl(w[j - 13], 7) ^ w[j - 6])
        w1 = [w[j] ^ w[j + 4] for j in range(64)]
        a, bb, c, d, e, f, g, h = v
        for j in range(64):
            if j < 16:
                t = _rotl(T1, j)
            else:
                t = _rotl(T2, j)
            ss1 = _rotl((_rotl(a, 12) + e + t) & 0xFFFFFFFF, 7)
            ss2 = ss1 ^ _rotl(a, 12)
            tt1 = (_ff(a, bb, c, j) + d + ss2 + w1[j]) & 0xFFFFFFFF
            tt2 = (_gg(e, f, g, j) + h + ss1 + w[j]) & 0xFFFFFFFF
            d = c
            c = _rotl(bb, 9)
            bb = a
            a = tt1
            h = g
            g = _rotl(f, 19)
            f = e
            e = _p0(tt2)
        v = [x ^ y for x, y in zip(v, [a, bb, c, d, e, f, g, h])]
    return b''.join(x.to_bytes(4, 'big') for x in v)


# ---------- SM2 曲线 ----------
SM2_P = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFF
SM2_A = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF00000000FFFFFFFFFFFFFFFC
SM2_B = 0x28E9FA9E9D9F5E344D5A9E4BCF6509A7F39789F515AB8F92DDBCBD414D940E93
SM2_N = 0xFFFFFFFEFFFFFFFFFFFFFFFFFFFFFFFF7203DF6B21C6052B53BBF40939D54123
SM2_GX = 0x32C4AE2C1F1981195F9904466A39C9948FE30BBFF2660BE1715A4589334C74C7
SM2_GY = 0xBC3736A2F4F6779C59BDCEE36B692153D0A9877CC62A474002DF32E52139F0A0
G = (SM2_GX, SM2_GY)


def _inv(a, n):
    return pow(a, n - 2, n)


def _add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % SM2_P == 0:
        return None
    if p1 == p2:
        lam = (3 * x1 * x1 + SM2_A) * _inv(2 * y1, SM2_P) % SM2_P
    else:
        lam = (y2 - y1) * _inv((x2 - x1) % SM2_P, SM2_P) % SM2_P
    x3 = (lam * lam - x1 - x2) % SM2_P
    y3 = (lam * (x1 - x3) - y1) % SM2_P
    return (x3, y3)


def _mul(k, p):
    r = None
    while k:
        if k & 1:
            r = _add(r, p)
        p = _add(p, p)
        k >>= 1
    return r


def _kdf(z: bytes, klen: int) -> bytes:
    out = b''
    ct = 1
    while len(out) < klen:
        out += sm3(z + ct.to_bytes(4, 'big'))
        ct += 1
    return out[:klen]


def _coords(data: bytes):
    x = int.from_bytes(data[:32], 'big')
    y = int.from_bytes(data[32:64], 'big')
    return x, y


def sm2_encrypt_hex(msg: bytes, pub_hex: str, cipher_mode: int = 1) -> str:
    """返回 '04' + hex(C1x||C1y||C3||C2) (mode=1) 或 '04'+hex(C1x||C1y||C2||C3) (mode=0)"""
    pk = pub_hex[2:] if pub_hex.startswith('04') and len(pub_hex) > 130 else pub_hex
    pk = pk[-128:]
    P = _coords(bytes.fromhex(pk))
    while True:
        k = int.from_bytes(os.urandom(32), 'big') % (SM2_N - 1) + 1
        C1 = _mul(k, G)
        S = _mul(k, P)
        if S is None:
            continue
        x2, y2 = S
        z = x2.to_bytes(32, 'big') + y2.to_bytes(32, 'big')
        t = _kdf(z, len(msg))
        if not any(t):
            continue
        C2 = bytes(a ^ b for a, b in zip(msg, t))
        C3 = sm3(x2.to_bytes(32, 'big') + msg + y2.to_bytes(32, 'big'))
        x1 = C1[0].to_bytes(32, 'big')
        y1 = C1[1].to_bytes(32, 'big')
        if cipher_mode == 0:
            body = x1 + y1 + C2 + C3
        else:
            body = x1 + y1 + C3 + C2
        return '04' + body.hex()


def encrypt_field(plain: str, pub_hex: str) -> str:
    """复刻 sm2.js: sm2Encrypt(plain, pub, 1) —— 先 base64 再加密"""
    inner = base64.b64encode(plain.encode('utf-8')).decode('ascii')
    return sm2_encrypt_hex(inner.encode('ascii'), pub_hex, 1)


DEFAULT_PUBLIC_KEY = ("043b2759c70dab4718520cad55ac41eea6f8922c1309afb788f7578b3e585b16781"
               "1023effefc2b9193cd93ae9c9a2a864e5fffbf7517c679f40cbf4c4630aa28c")
