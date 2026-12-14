#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mp4_to_zip.py — 从 MP4 等文件中恢复内嵌 ZIP，重建可直接解压的标准 ZIP。

适用于 Windows / macOS / Linux（纯 Python 3 标准库，无第三方依赖）。

原理：有些资源把 ZIP 压缩包藏在 MP4（或别的文件）内部，且 ZIP 内部的
中央目录偏移是相对于压缩包嵌入起点计算的。直接把 .mp4 改名成 .zip
或用压缩软件打开会定位失败。本脚本会：

  1. 在文件中定位 ZIP 的 EOCD（含 ZIP64 支持）；
  2. 利用中央目录偏移反推出压缩包的真实起始位置；
  3. 把 [起始位置, EOCD 注释结尾] 精确切片出来，写成标准 .zip。

用法：
    python3 mp4_to_zip.py input.mp4
    python3 mp4_to_zip.py input.mp4 -o output.zip
    python3 mp4_to_zip.py input.mp4 --list
    python3 mp4_to_zip.py input.mp4 --verify
"""

from __future__ import annotations

import argparse
import os
import struct
import sys
import zipfile
from pathlib import Path

EOCD_SIG = b"PK\x05\x06"
Z64_LOC_SIG = b"PK\x06\x07"
Z64_EOCD_SIG = b"PK\x06\x06"
LFH_SIG = b"PK\x03\x04"
CDH_SIG = b"PK\x01\x02"

CHUNK = 8 * 1024 * 1024
OVERLAP = 4


class RecoveryError(Exception):
    """无法定位或恢复内嵌 ZIP。"""


def _parse_zip64(f, eocd_pos, fsize):
    """解析 ZIP64 EOCD 定位器及其记录，返回关键字段。"""
    loc_pos = eocd_pos - 20
    if loc_pos < 0:
        return None
    f.seek(loc_pos)
    loc = f.read(20)
    if len(loc) != 20 or loc[:4] != Z64_LOC_SIG:
        return None
    z64_record_offset = struct.unpack("<Q", loc[8:16])[0]

    def parse_record(rec_pos):
        if rec_pos < 0:
            return None
        f.seek(rec_pos)
        rec = f.read(56)
        if len(rec) != 56 or rec[:4] != Z64_EOCD_SIG:
            return None
        size_field = struct.unpack("<Q", rec[4:12])[0]
        if rec_pos + 12 + size_field != loc_pos:
            return None
        return {
            "rec_pos": rec_pos,
            "z64_record_offset": z64_record_offset,
            "n_total": struct.unpack("<Q", rec[32:40])[0],
            "cd_size": struct.unpack("<Q", rec[40:48])[0],
            "cd_off": struct.unpack("<Q", rec[48:56])[0],
        }

    # 常见情况：ZIP64 EOCD 紧贴在定位器之前（标准 56 字节记录）
    found = parse_record(loc_pos - 56)
    if found:
        return found

    # 回退：在定位器之前最多 4MB 范围内向后搜索 ZIP64 EOCD 签名
    scan_from = max(0, loc_pos - 4 * 1024 * 1024)
    f.seek(scan_from)
    tail = f.read(loc_pos - scan_from)
    idx = tail.rfind(Z64_EOCD_SIG)
    while idx != -1:
        found = parse_record(scan_from + idx)
        if found:
            return found
        idx = tail.rfind(Z64_EOCD_SIG, 0, idx)
    return None


def _parse_eocd(f, pos, fsize):
    """解析 pos 处的 EOCD；合法则返回字段 dict，否则 None。"""
    if pos < 0 or pos + 22 > fsize:
        return None
    f.seek(pos)
    head = f.read(22)
    if len(head) < 22 or head[:4] != EOCD_SIG:
        return None
    disk, cd_disk, n_disk, n_total, cd_size, cd_off, clen = struct.unpack(
        "<4H2LH", head[4:22]
    )
    end = pos + 22 + clen
    if end > fsize:
        return None

    z64 = None
    need_z64 = (
        n_total == 0xFFFF
        or n_disk == 0xFFFF
        or cd_size == 0xFFFFFFFF
        or cd_off == 0xFFFFFFFF
    )
    if need_z64:
        z64 = _parse_zip64(f, pos, fsize)
        if z64 is None:
            return None
        n_total = z64["n_total"]
        cd_size = z64["cd_size"]
        cd_off = z64["cd_off"]

    return {
        "eocd_pos": pos,
        "end": end,
        "n_total": n_total,
        "cd_size": cd_size,
        "cd_off": cd_off,
        "comment_bytes": clen,
        "zip64": z64,
    }


def _find_eocd(f, fsize):
    """从文件末尾向前分块扫描，返回最后一个合法的 EOCD 信息。"""
    pos = fsize
    while pos > 0:
        start = max(0, pos - CHUNK)
        read_len = min(pos - start + OVERLAP, fsize - start)
        f.seek(start)
        data = f.read(read_len)
        idx = data.rfind(EOCD_SIG)
        while idx != -1:
            cand = _parse_eocd(f, start + idx, fsize)
            if cand is not None:
                return cand
            idx = data.rfind(EOCD_SIG, 0, idx)
        pos = start
    return None


def _cd_signature_bytes(f, pos):
    f.seek(pos)
    return f.read(4)


def _locate_zip_start(f, fsize, info):
    """返回内嵌 ZIP 在文件中的真实起始偏移。"""
    # 首选：中央目录实际位置 - 中央目录相对偏移 = 压缩包起始位置
    z64 = info["zip64"]
    if z64 is not None:
        cd_actual = z64["rec_pos"] - z64["cd_size"]
        cd_off = z64["cd_off"]
    else:
        cd_actual = info["eocd_pos"] - info["cd_size"]
        cd_off = info["cd_off"]

    if cd_actual >= 0 and _cd_signature_bytes(f, cd_actual) == CDH_SIG:
        start = cd_actual - cd_off
        if 0 <= start <= cd_actual:
            return start

    # 回退：扫描本地文件头候选，按“S + cd_off 指向中央目录”验证
    pos = 0
    candidates_checked = 0
    while True:
        f.seek(pos)
        data = f.read(CHUNK)
        if not data:
            break
        idx = 0
        while True:
            idx = data.find(LFH_SIG, idx)
            if idx == -1:
                break
            start = pos + idx
            target = start + cd_off
            if 0 <= target < fsize and _cd_signature_bytes(f, target) == CDH_SIG:
                return start
            candidates_checked += 1
            idx += 4
            if candidates_checked > 100000:
                break
        if candidates_checked > 100000:
            break
        pos += len(data) - (len(LFH_SIG) - 1)

    raise RecoveryError("找到了 EOCD，但无法反推出内嵌 ZIP 的起始位置")


def _slice_copy(f, start, end, output_path, quiet):
    """把 [start, end) 原样复制到输出文件。"""
    total = end - start
    f.seek(start)
    remaining = total
    done = 0
    next_report = 512 * 1024 * 1024
    with open(output_path, "wb") as out:
        while remaining > 0:
            chunk = f.read(min(CHUNK, remaining))
            if not chunk:
                raise RecoveryError("读取输入文件时提前结束")
            out.write(chunk)
            remaining -= len(chunk)
            done += len(chunk)
            if not quiet and done >= next_report:
                print(f"  ...已复制 {done / 1024 / 1024:.0f} MiB / {total / 1024 / 1024:.0f} MiB")
                next_report += 512 * 1024 * 1024
    return total


def _describe_zip(path, show_entries):
    """打开恢复出的 ZIP 并打印概要。"""
    with zipfile.ZipFile(path) as z:
        infos = z.infolist()
        encrypted = any(i.flag_bits & 1 for i in infos)
        print(f"  条目数: {len(infos)}")
        print(f"  含加密条目: {encrypted}")
        names = [i.filename for i in infos]
        if show_entries:
            for i in infos:
                print(f"    {i.file_size:>12}  {i.filename}")
        if not show_entries and names:
            for n in names[:5]:
                print(f"    {n}")
            if len(names) > 5:
                print(f"    ... 另有 {len(names) - 5} 个条目")
        return len(infos), encrypted


def recover(input_path, output_path=None, show_entries=False, verify=False, quiet=False):
    in_path = Path(input_path)
    if not in_path.is_file():
        raise RecoveryError(f"输入文件不存在: {in_path}")
    if output_path is None:
        out_path = in_path.with_suffix(".zip")
        if out_path.exists():
            out_path = in_path.with_name(in_path.stem + ".recovered.zip")
    else:
        out_path = Path(output_path)
    if out_path.exists():
        raise RecoveryError(f"输出文件已存在: {out_path}（使用 --force 覆盖）")

    fsize = in_path.stat().st_size
    print(f"输入: {in_path}  ({fsize} 字节)")
    with open(in_path, "rb") as f:
        info = _find_eocd(f, fsize)
        if info is None:
            raise RecoveryError("未找到内嵌 ZIP 的 EOCD 记录")
        start = _locate_zip_start(f, fsize, info)
        end = info["end"]
        print(f"  找到 EOCD @ {info['eocd_pos']:#x}，压缩包起始 @ {start:#x}，长度 {end - start}")
        print(f"  ZIP64: {'是' if info['zip64'] else '否'}，条目数: {info['n_total']}")
        written = _slice_copy(f, start, end, out_path, quiet)

    print(f"输出: {out_path}  ({written} 字节)")
    try:
        _describe_zip(out_path, show_entries)
    except zipfile.BadZipFile as exc:
        raise RecoveryError(f"输出的 ZIP 无法解析: {exc}")

    if verify:
        try:
            with zipfile.ZipFile(out_path) as z:
                bad = z.testzip()
            if bad is None:
                print("  完整性校验: 通过")
            else:
                print(f"  完整性校验: 首个损坏条目 {bad}")
                return 2
        except NotImplementedError:
            print("  完整性校验: 跳过（ZIP 使用了 Python 不支持的压缩方式，例如 AES 加密）")
        except RuntimeError as exc:
            print(f"  完整性校验: 跳过（{exc}）")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(
        description="从 MP4 等文件中恢复内嵌 ZIP，重建为可直接解压的标准 ZIP"
    )
    p.add_argument("input", help="包含内嵌 ZIP 的文件（如 .mp4）")
    p.add_argument("-o", "--output", help="输出的 .zip 路径（默认与输入同名 .zip）")
    p.add_argument("--list", action="store_true", help="列出恢复出的 ZIP 内全部条目")
    p.add_argument("--verify", action="store_true", help="对恢复出的 ZIP 做完整性校验（较慢）")
    p.add_argument("--force", action="store_true", help="覆盖已存在的输出文件")
    p.add_argument("-q", "--quiet", action="store_true", help="减少输出")
    args = p.parse_args(argv)

    if args.force and args.output:
        try:
            os.remove(args.output)
        except FileNotFoundError:
            pass
    elif args.force and not args.output:
        default = Path(args.input).with_suffix(".zip")
        if default.exists():
            os.remove(default)

    try:
        return recover(
            args.input,
            args.output,
            show_entries=args.list,
            verify=args.verify,
            quiet=args.quiet,
        )
    except RecoveryError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
