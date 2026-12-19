# 语音工坊 · dsh-go Voice Studio

在 dsh-go 手机 App 里把 **txt / md / docx** 文件合成为带内嵌字幕的 MP3 音频，存到手机上随时听。

A dsh-go native plugin that turns **txt / md / docx** files into MP3 audio with embedded lyrics.

## 用法 / How to use

1. 输入框上方点「**语音工坊**」胶囊
2. 点「**选文件**」，从系统文件选择器里选一个 txt 或 docx
3. 点「**开始导出**」，进度条实时显示合成进度
4. 完成后得到带字幕的 `.mp3` 和同名 `.lrc`

音频保存在（按顺序取第一个可写的位置）：

- `/sdcard/Download/DSH-Go/朗读/`（手机下载目录）
- `~/Downloads/DSH-Go/朗读/`
- `~/workspace/朗读/`

## 字幕 / Lyrics

每次导出会自动写入两种字幕：

- **MP3 内嵌字幕**：ID3v2.4 `USLT` 保存完整原文，`SYLT` 保存逐句同步时间戳；不会重新编码音频。
- **同名 LRC 文件**：和 MP3 放在一起，兼容只读取外挂歌词的播放器。

旧 MP3 不会自动补字幕，需要用新版本重新导出一次。不同播放器读取内嵌歌词的方式不同；如果播放器不显示 `USLT`，请确认它同时支持旁边的 `.lrc` 文件。

## 音色 / Voices

内置 6 个中文音色（云希、云健、晓晓、晓伊、晓北、晓妮），默认云希、语速 +3%。

## 依赖 / Requirements

- 主机上的 `python3`
- Python 包 `edge-tts`

插件会自检；缺少 `edge-tts` 时面板里会出现「安装合成引擎」按钮，点一下即装。

合成使用微软 Edge 的在线语音服务，文字会发送到该服务。

## 格式说明 / Format notes

- **docx**：只读正文段落；页眉、页脚、脚注、批注和文本框里的文字不读。表格文字按行读出。
- 文件名沿用原文件名，同一文件名重复合成会覆盖；同名 `.lrc` 也会一起更新。

## 速度 / Speed

按约 120 字切段、24 路并发请求，数千字的文档通常几秒完成。

## 许可 / License

MIT
