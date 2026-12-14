# mp4-embedded-zip

**适配全平台**的小工具：从 MP4 等文件中恢复内嵌的 ZIP 压缩包，生成一个普通的标准 `.zip`，任何解压软件都能直接打开。

有些资源会把 ZIP 压缩包藏在 MP4（或其它文件）里。直接把 `.mp4` 改后缀成 `.zip` 经常打不开——因为 ZIP 内部记录的是**相对于压缩包嵌入起点的中央目录偏移**，从文件头开始读就会定位失败。本脚本会把内嵌 ZIP 精确切出来，重建为标准 ZIP。

## 特性

- 纯 Python 3 标准库实现，无第三方依赖
- Windows / macOS / Linux 通用
- 支持普通 ZIP 与 ZIP64（4GB 以上）
- 自动解析 EOCD / ZIP64 EOCD / Locator，定位压缩包真实起点
- `--list` 列出条目，`--verify` 校验完整性
- 只做文件切分，不修改输入文件；内层若原本加密，解压时使用原密码即可（本工具不解除密码）

## 用法

```bash
# 默认输出与输入同名的 .zip
python3 mp4_to_zip.py input.mp4

# 指定输出路径
python3 mp4_to_zip.py input.mp4 -o output.zip

# 列出恢复出的 ZIP 内容
python3 mp4_to_zip.py input.mp4 --list

# 完整性校验（较慢，会读完整个压缩包）
python3 mp4_to_zip.py input.mp4 --verify
```

Windows 下的 `python3` 可换成 `py -3`：

```powershell
py -3 mp4_to_zip.py input.mp4
```

macOS / Linux 下也可以先 `chmod +x mp4_to_zip.py` 再直接 `./mp4_to_zip.py input.mp4`。

## 原理

1. 从文件尾部向前分块搜索 EOCD 记录（`PK\x05\x06`）。
2. 若 EOCD 字段为 ZIP64 标记，则读取 ZIP64 定位器（`PK\x06\x07`）与 ZIP64 EOCD（`PK\x06\x06`）。
3. 用 `中央目录实际位置 - 中央目录相对偏移` 反推出压缩包在文件中的真实起始位置；失败时回退为扫描本地文件头候选。
4. 精确切片 `[起始位置, EOCD 注释结尾]`，写出为标准 `.zip`。

## 限制

- 只处理单个内嵌 ZIP 的情况（不支持分卷 / 多个内嵌压缩包）。
- 内层压缩包若已加密，仍需用普通解压工具配合原密码解压。
- 输出 ZIP 的条目与内嵌原始压缩包完全一致，不会做任何解压或重编码。

## 许可

[MIT](LICENSE)
