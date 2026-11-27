# bilibilidownloader-win7


一个在win7上使用的哔哩哔哩下载工具，专门为那些只能装win7的老电脑打造的。

## 原理

- **登录**：走官方 `passport-login/web/qrcode` 接口扫码，拿到 SESSDATA 那几个 Cookie 后存到 `%USERPROFILE%\.bili_downloader_cookie.json`，下次开程序自动读回来，不用反复扫。
- **拉列表**：`x/space/wbi/arc/search` 接口，需要 WBI 签名，逻辑在 `enc_wbi()` 里。B 站有时候会换 mixin key 表，换了就得手动改 （稍微有点麻烦）`MIXIN_KEY_ENC_TAB`。
- **下载**：交给 yt-dlp，Cookie 临时导成 Netscape 格式的 txt 放到系统临时目录给它读。
- **合并**：用 imageio-ffmpeg 自带的 ffmpeg，不用自己装。

## 环境

Windows 7 SP1 及以上，Python 3.8（Win7 能装到最后的版本就是 3.8）。

```
pip install requests qrcode[pil] PyQt5 yt-dlp imageio-ffmpeg
```

## 用法

```
python bilibili_downloader.py
```

1. 点「扫码登录」，用哔哩哔哩 App 扫码确认。
2. 顶栏输入 UP 主 UID（纯数字）会抓他的全部投稿；也可以直接粘视频链接，一次多个用空格或逗号分隔。带 `BV` 号的文本会优先按视频处理。
3. 点「获取列表」。
4. 表格里手动勾，或者在下面筛选框里输入 `1-10`、`3,5,7-9` 这种序号范围，也可以输入标题关键字、BV 号，回车即选中；「直接下载匹配」可以跳过勾选那步。
5. 选保存目录，开始下载。

默认目录是 `~/Downloads/bili_videos`，画质走 `bestvideo+bestaudio/best`。

## 打包成 exe

```
pyinstaller --onefile --noconsole --windowed --name BiliDownloader bilibili_downloader.py
```

## 关于 Cookie
没有cookie时不能一次性下载多个视频，B站有反爬，会412。

## 已知问题

- WBI 签名表不会自动更新，接口一改就得跟着改。
- 只测过 `bestvideo+bestaudio/best` 这一条路径。充电专属、需要大会员的视频会下载失败（也不敢做，伪造cookie很难）。
- 没做断点续传，重复下载直接覆盖。
- 界面只做了 Windows 下的样子，没有考虑高 DPI 缩放。

## License

MIT
