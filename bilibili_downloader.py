# -*- coding: utf-8 -*-
"""
依赖安装:
    pip install requests qrcode[pil] PyQt5 yt-dlp imageio-ffmpeg
打包命令:
    pyinstaller --onefile --noconsole --windowed --name BiliDownloader bilibili_downloader.py
"""
import sys, os, time, hashlib, urllib.parse, tempfile, re, json
from functools import reduce
from io import BytesIO

import requests
import qrcode
import yt_dlp
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QLineEdit, QTableWidget, QTableWidgetItem,
    QProgressBar, QTextEdit, QFileDialog, QMessageBox, QHeaderView,
    QGroupBox, QSplitter
)
from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtGui import QImage, QPixmap


def get_ffmpeg_path():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None

FFMPEG_PATH = get_ffmpeg_path()

HEADERS = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                   'AppleWebKit/537.36 (KHTML, like Gecko) '
                   'Chrome/120.0.0.0 Safari/537.36'),
    'Referer': 'https://www.bilibili.com',
}

COL_INDEX = 0
COL_CHECK = 1
COL_TITLE = 2
COL_BVID = 3
COL_DATE = 4

AUTO_COOKIE_FILE = os.path.join(
    os.path.expanduser('~'), '.bili_downloader_cookie.json')

# BV 号正则：BV 开头，后跟 10 位 [0-9A-Za-z]
BV_PATTERN = re.compile(r'BV[0-9A-Za-z]{10}')

# ---------------------------------------------------------------------------
# WBI 签名
# ---------------------------------------------------------------------------
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11,
    36, 20, 34, 44, 52
]


def _get_mixin_key(orig: str) -> str:
    return reduce(lambda s, i: s + orig[i], MIXIN_KEY_ENC_TAB, '')[:32]


def enc_wbi(params: dict, img_key: str, sub_key: str) -> dict:
    mixin_key = _get_mixin_key(img_key + sub_key)
    params['wts'] = int(time.time())
    params = dict(sorted(params.items()))
    params = {k: ''.join(filter(lambda c: c not in "!'()*", str(v)))
              for k, v in params.items()}
    query = urllib.parse.urlencode(params)
    params['w_rid'] = hashlib.md5((query + mixin_key).encode()).hexdigest()
    return params


def save_netscape_cookies(cookies: dict, path: str):
    with open(path, 'w', encoding='utf-8') as f:
        f.write("# Netscape HTTP Cookie File\n")
        for k, v in cookies.items():
            f.write(f".bilibili.com\tTRUE\t/\tFALSE\t0\t{k}\t{v}\n")


# ---------------------------------------------------------------------------
# 登录线程
# ---------------------------------------------------------------------------
class LoginThread(QThread):
    qr_ready = pyqtSignal(QImage)
    status = pyqtSignal(str)
    success = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._stop = False

    def run(self):
        try:
            r = requests.get(
                'https://passport.bilibili.com/x/passport-login/web/qrcode/generate',
                headers=HEADERS, timeout=10)
            data = r.json()['data']
            url, key = data['url'], data['qrcode_key']

            img = qrcode.make(url)
            buf = BytesIO()
            img.save(buf, format='PNG')
            qimg = QImage.fromData(buf.getvalue(), 'PNG')
            self.qr_ready.emit(qimg)
            self.status.emit('请使用哔哩哔哩 App 扫描二维码')

            last_status = ''
            while not self._stop:
                try:
                    resp = requests.get(
                        'https://passport.bilibili.com/x/passport-login/web/qrcode/poll',
                        params={'qrcode_key': key},
                        headers=HEADERS, timeout=10)
                    res = resp.json()
                    code = res.get('data', {}).get('code', -1)

                    if code == 0:
                        cookies = {}
                        for k, v in resp.cookies.items():
                            cookies[k] = v
                        redirect = res['data'].get('url', '')
                        if redirect:
                            qs = urllib.parse.parse_qs(
                                urllib.parse.urlparse(redirect).query)
                            for k in ('SESSDATA', 'bili_jct', 'DedeUserID',
                                      'DedeUserID__ckMd5', 'sid'):
                                if qs.get(k):
                                    cookies[k] = qs[k][0]
                        self.success.emit(cookies)
                        return
                    elif code == 86038:
                        self.failed.emit('二维码已过期')
                        return
                    elif code == 86090 and last_status != 'scan':
                        last_status = 'scan'
                        self.status.emit('已扫描，请在手机上确认登录')
                    elif code == 86101 and last_status != 'wait':
                        last_status = 'wait'
                        self.status.emit('等待扫描中...')
                except Exception:
                    pass
                time.sleep(2)
        except Exception as e:
            self.failed.emit(f'生成二维码失败: {e}')

    def stop(self):
        self._stop = True


# ---------------------------------------------------------------------------
# 校验 Cookie 线程
# ---------------------------------------------------------------------------
class ValidateCookieThread(QThread):
    result = pyqtSignal(bool, str)

    def __init__(self, cookies: dict):
        super().__init__()
        self.cookies = cookies

    def run(self):
        try:
            r = requests.get('https://api.bilibili.com/x/web-interface/nav',
                             headers=HEADERS, cookies=self.cookies,
                             timeout=8)
            data = r.json()
            if data.get('code') == 0 and data.get('data', {}).get('isLogin'):
                uname = data['data'].get('uname', '')
                self.result.emit(True, uname)
            else:
                self.result.emit(False, 'Cookie 已失效')
        except Exception as e:
            self.result.emit(False, f'网络错误: {e}')


# ---------------------------------------------------------------------------
# 获取 UP 主视频列表线程
# ---------------------------------------------------------------------------
class FetchVideosThread(QThread):
    videos_ready = pyqtSignal(list)
    status = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, mid: int, cookies: dict):
        super().__init__()
        self.mid = mid
        self.cookies = cookies

    def run(self):
        try:
            nav = requests.get('https://api.bilibili.com/x/web-interface/nav',
                               headers=HEADERS, cookies=self.cookies,
                               timeout=10).json()
            wbi = nav['data']['wbi_img']
            img_key = wbi['img_url'].rsplit('/', 1)[-1].split('.')[0]
            sub_key = wbi['sub_url'].rsplit('/', 1)[-1].split('.')[0]

            all_videos, pn = [], 1
            while True:
                params = {
                    'mid': self.mid, 'ps': 30, 'pn': pn,
                    'order': 'pubdate', 'platform': 'web',
                    'web_location': 1550101,
                }
                signed = enc_wbi(params, img_key, sub_key)
                r = requests.get(
                    'https://api.bilibili.com/x/space/wbi/arc/search',
                    params=signed, headers=HEADERS,
                    cookies=self.cookies, timeout=10)
                data = r.json()
                if data.get('code') != 0:
                    self.failed.emit(
                        f"接口错误: {data.get('message', '未知错误')}")
                    return
                vlist = data['data']['list']['vlist']
                if not vlist:
                    break
                all_videos.extend(vlist)
                total = data['data']['page']['count']
                self.status.emit(f'已获取 {len(all_videos)} / {total} 个视频')
                if len(all_videos) >= total:
                    break
                pn += 1
                time.sleep(0.6)

            self.videos_ready.emit(all_videos)
        except Exception as e:
            self.failed.emit(f'获取失败: {e}')


# ---------------------------------------------------------------------------
# 通过 BV 号获取视频信息线程（支持多个链接）
# ---------------------------------------------------------------------------
class FetchVideoInfoThread(QThread):
    videos_ready = pyqtSignal(list)
    status = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, bvids: list, cookies: dict):
        super().__init__()
        self.bvids = bvids
        self.cookies = cookies

    def run(self):
        try:
            all_videos = []
            failed_list = []
            total = len(self.bvids)
            for i, bvid in enumerate(self.bvids):
                self.status.emit(f'正在解析 {i + 1}/{total}: {bvid}')
                try:
                    r = requests.get(
                        'https://api.bilibili.com/x/web-interface/view',
                        params={'bvid': bvid},
                        headers=HEADERS, cookies=self.cookies, timeout=10)
                    data = r.json()
                    if data.get('code') == 0:
                        d = data['data']
                        all_videos.append({
                            'bvid': d['bvid'],
                            'title': d.get('title', bvid),
                            'created': d.get('pubdate', 0),
                        })
                    else:
                        failed_list.append(
                            f"{bvid}: {data.get('message', '未知错误')}")
                except Exception as e:
                    failed_list.append(f'{bvid}: {e}')
                time.sleep(0.3)

            if failed_list:
                self.status.emit(
                    '以下视频解析失败: ' + '; '.join(failed_list))

            if all_videos:
                self.videos_ready.emit(all_videos)
            else:
                self.failed.emit('未获取到任何有效视频')
        except Exception as e:
            self.failed.emit(f'解析失败: {e}')


# ---------------------------------------------------------------------------
# 下载线程
# ---------------------------------------------------------------------------
class DownloadThread(QThread):
    progress = pyqtSignal(int, int)
    log = pyqtSignal(str)
    finished_all = pyqtSignal()

    def __init__(self, videos: list, cookie_file: str, output_dir: str):
        super().__init__()
        self.videos = videos
        self.cookie_file = cookie_file
        self.output_dir = output_dir
        self._stop = False

    def run(self):
        total = len(self.videos)
        for i, v in enumerate(self.videos):
            if self._stop:
                self.log.emit('已停止下载')
                break
            bvid, title = v['bvid'], v['title']
            self.log.emit(f'[{i + 1}/{total}] 开始下载: {title}')
            self.progress.emit(i + 1, total)
            try:
                ydl_opts = {
                    'outtmpl': os.path.join(self.output_dir,
                                            '%(title)s.%(ext)s'),
                    'format': 'bestvideo+bestaudio/best',
                    'merge_output_format': 'mp4',
                    'cookiefile': self.cookie_file,
                    'quiet': True,
                    'no_warnings': True,
                    'noprogress': True,
                    'ignoreerrors': True,
                }
                if FFMPEG_PATH and os.path.exists(FFMPEG_PATH):
                    ydl_opts['ffmpeg_location'] = FFMPEG_PATH
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download([f'https://www.bilibili.com/video/{bvid}'])
                self.log.emit(f'✓ 完成: {title}')
            except Exception as e:
                self.log.emit(f'✗ 失败: {title} -> {e}')
        self.finished_all.emit()

    def stop(self):
        self._stop = True


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('B站 UP 主视频批量下载器')
        self.resize(1200, 760)

        self.cookies = {}
        self.videos = []
        self.login_thread = None
        self.fetch_thread = None
        self.download_thread = None
        self.validate_thread = None
        self.cookie_file = os.path.join(tempfile.gettempdir(),
                                        'bili_cookies.txt')
        self.output_dir = os.path.join(
            os.path.expanduser('~'), 'Downloads', 'bili_videos')
        os.makedirs(self.output_dir, exist_ok=True)

        self._build_ui()
        self._auto_load_cookies()
        if FFMPEG_PATH and os.path.exists(FFMPEG_PATH):
            self._log(f'ffmpeg 已就绪: {FFMPEG_PATH}')
        else:
            self._log('警告: 未找到 ffmpeg，高清视频可能无法合并音视频')

    # -------- UI 构建 --------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        top1 = QHBoxLayout()
        top1.addWidget(QLabel('UID / 视频链接:'))
        self.uid_input = QLineEdit()
        self.uid_input.setPlaceholderText(
            '输入 UP 主 UID，或粘贴视频链接（可多个，用空格/逗号分隔）')
        self.uid_input.setMinimumWidth(320)
        top1.addWidget(self.uid_input, 1)

        self.login_btn = QPushButton('扫码登录')
        self.login_btn.clicked.connect(self.on_login)
        top1.addWidget(self.login_btn)

        self.import_cookie_btn = QPushButton('导入 Cookie')
        self.import_cookie_btn.clicked.connect(self.on_import_cookies)
        top1.addWidget(self.import_cookie_btn)

        self.export_cookie_btn = QPushButton('导出 Cookie')
        self.export_cookie_btn.clicked.connect(self.on_export_cookies)
        self.export_cookie_btn.setEnabled(False)
        top1.addWidget(self.export_cookie_btn)

        self.fetch_btn = QPushButton('获取列表')
        self.fetch_btn.clicked.connect(self.on_fetch)
        self.fetch_btn.setEnabled(False)
        top1.addWidget(self.fetch_btn)

        top1.addStretch()
        self.status_label = QLabel('状态: 未登录')
        top1.addWidget(self.status_label)
        root.addLayout(top1)

        splitter = QSplitter(Qt.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(
            ['序号', '选择', '标题', 'BV号', '发布时间'])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(COL_TITLE, QHeaderView.Stretch)
        self.table.setColumnWidth(COL_INDEX, 55)
        self.table.setColumnWidth(COL_CHECK, 48)
        self.table.setColumnWidth(COL_BVID, 130)
        self.table.setColumnWidth(COL_DATE, 100)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        left_layout.addWidget(self.table)

        tbl_ops = QHBoxLayout()
        btn_all = QPushButton('全选')
        btn_all.clicked.connect(lambda: self._set_all_checked(True))
        btn_none = QPushButton('全不选')
        btn_none.clicked.connect(lambda: self._set_all_checked(False))
        tbl_ops.addWidget(btn_all)
        tbl_ops.addWidget(btn_none)
        tbl_ops.addStretch()
        self.count_label = QLabel('共 0 个视频')
        tbl_ops.addWidget(self.count_label)
        left_layout.addLayout(tbl_ops)

        filter_ops = QHBoxLayout()
        filter_ops.addWidget(QLabel('筛选:'))
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText(
            '输入 视频标题 / BV号 / 序号，或范围如 1-10、3,5,7-9（回车=选中）')
        self.filter_input.returnPressed.connect(self.on_apply_selection)
        filter_ops.addWidget(self.filter_input, 1)

        apply_btn = QPushButton('选中匹配')
        apply_btn.clicked.connect(self.on_apply_selection)
        filter_ops.addWidget(apply_btn)

        dl_match_btn = QPushButton('直接下载匹配')
        dl_match_btn.clicked.connect(self.on_download_by_input)
        filter_ops.addWidget(dl_match_btn)

        left_layout.addLayout(filter_ops)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)

        qr_group = QGroupBox('扫码登录')
        qr_layout = QVBoxLayout(qr_group)
        self.qr_label = QLabel('点击"扫码登录"显示二维码\n或点击"导入 Cookie"直接登录')
        self.qr_label.setAlignment(Qt.AlignCenter)
        self.qr_label.setMinimumSize(260, 260)
        self.qr_label.setStyleSheet('border: 1px dashed #bbb; color:#888;')
        qr_layout.addWidget(self.qr_label)
        self.login_status = QLabel('')
        self.login_status.setAlignment(Qt.AlignCenter)
        qr_layout.addWidget(self.login_status)
        right_layout.addWidget(qr_group)

        log_group = QGroupBox('日志')
        log_layout = QVBoxLayout(log_group)
        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        log_layout.addWidget(self.log_text)
        right_layout.addWidget(log_group)

        splitter.addWidget(right)
        splitter.setSizes([780, 400])
        root.addWidget(splitter, 1)

        bottom = QHBoxLayout()
        bottom.addWidget(QLabel('保存目录:'))
        self.dir_label = QLineEdit(self.output_dir)
        self.dir_label.setReadOnly(True)
        bottom.addWidget(self.dir_label, 1)

        dir_btn = QPushButton('选择目录')
        dir_btn.clicked.connect(self.on_choose_dir)
        bottom.addWidget(dir_btn)

        self.download_btn = QPushButton('开始下载')
        self.download_btn.clicked.connect(self.on_download)
        self.download_btn.setEnabled(False)
        bottom.addWidget(self.download_btn)

        self.stop_btn = QPushButton('停止下载')
        self.stop_btn.clicked.connect(self.on_stop)
        self.stop_btn.setEnabled(False)
        bottom.addWidget(self.stop_btn)
        root.addLayout(bottom)

        self.progress = QProgressBar()
        self.progress.setValue(0)
        root.addWidget(self.progress)

    # -------- 工具方法 --------
    def _log(self, msg: str):
        self.log_text.append(msg)

    def _set_all_checked(self, checked: bool):
        state = Qt.Checked if checked else Qt.Unchecked
        for i in range(self.table.rowCount()):
            item = self.table.item(i, COL_CHECK)
            if item:
                item.setCheckState(state)

    # -------- 输入识别 --------
    def parse_input(self, text: str):
        """
        返回 (mode, value):
        - ('uid', int)        纯数字 UID
        - ('videos', [bvid])  输入包含视频链接 / BV 号
        - (None, None)        无法识别
        """
        text = text.strip()
        if not text:
            return None, None

        # 优先识别 BV 号（不管前面是否带 https://... 直接抓取）
        bvids = BV_PATTERN.findall(text)
        if bvids:
            seen = set()
            uniq = []
            for b in bvids:
                if b not in seen:
                    seen.add(b)
                    uniq.append(b)
            return 'videos', uniq

        # 纯数字 = UID
        if re.fullmatch(r'\d+', text):
            return 'uid', int(text)

        return None, None

    # -------- 输入解析（用于筛选下载） --------
    def parse_selection_input(self, text: str):
        text = text.strip()
        if not text:
            return []

        if re.fullmatch(r'[\d\s,\-]+', text):
            indices = set()
            for part in text.split(','):
                part = part.strip()
                if not part:
                    continue
                if '-' in part:
                    try:
                        a, b = part.split('-', 1)
                        a, b = int(a.strip()), int(b.strip())
                        if a > b:
                            a, b = b, a
                        if b - a > 100000:
                            continue
                        indices.update(range(a, b + 1))
                    except ValueError:
                        continue
                else:
                    try:
                        indices.add(int(part))
                    except ValueError:
                        continue

            result = []
            for i in sorted(indices):
                if 1 <= i <= len(self.videos):
                    result.append((i - 1, self.videos[i - 1]))
            return result

        text_lower = text.lower()
        result = []
        if text_lower.startswith('bv'):
            for i, v in enumerate(self.videos):
                bvid = v.get('bvid', '').lower()
                if bvid == text_lower or bvid.startswith(text_lower):
                    result.append((i, v))
        else:
            for i, v in enumerate(self.videos):
                title = v.get('title', '').lower()
                if text_lower in title:
                    result.append((i, v))
        return result

    def on_apply_selection(self):
        if not self.videos:
            QMessageBox.information(self, '提示', '请先获取视频列表')
            return
        text = self.filter_input.text()
        matches = self.parse_selection_input(text)
        if not matches:
            QMessageBox.information(self, '提示', '未匹配到任何视频')
            return

        self._set_all_checked(False)
        for idx, _ in matches:
            item = self.table.item(idx, COL_CHECK)
            if item:
                item.setCheckState(Qt.Checked)

        self.table.scrollToItem(
            self.table.item(matches[0][0], COL_TITLE))
        self._log(f'已选中 {len(matches)} 个视频（输入: {text!r}）')

    def on_download_by_input(self):
        if not self.videos:
            QMessageBox.information(self, '提示', '请先获取视频列表')
            return
        text = self.filter_input.text()
        matches = self.parse_selection_input(text)
        if not matches:
            QMessageBox.information(self, '提示', '未匹配到任何视频')
            return

        self._set_all_checked(False)
        for idx, _ in matches:
            item = self.table.item(idx, COL_CHECK)
            if item:
                item.setCheckState(Qt.Checked)

        self._log(f'按输入匹配到 {len(matches)} 个视频，开始下载')
        self.on_download()

    # -------- Cookie 相关 --------
    def _apply_cookies(self, cookies: dict, source: str = '', save_auto=True):
        if not cookies:
            return
        self.cookies = cookies
        self.login_btn.setText('重新登录')
        self.fetch_btn.setEnabled(True)
        self.export_cookie_btn.setEnabled(True)
        self.status_label.setText(
            f"状态: 已登录 (UID {cookies.get('DedeUserID', '?')})")
        self.login_status.setText('Cookie 已加载')
        self._log(f'Cookie 加载成功（{source}），共 {len(cookies)} 项')
        if save_auto:
            self._save_auto_cookies()

    def _save_auto_cookies(self):
        if not self.cookies:
            return
        try:
            data = {
                'cookies': self.cookies,
                'saved_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'uid': self.cookies.get('DedeUserID', ''),
            }
            with open(AUTO_COOKIE_FILE, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self._log(f'自动保存 Cookie 失败: {e}')

    def _auto_load_cookies(self):
        if not os.path.exists(AUTO_COOKIE_FILE):
            return
        try:
            with open(AUTO_COOKIE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            cookies = data.get('cookies', {})
            if not cookies:
                return
            self.cookies = cookies
            self.login_btn.setText('重新登录')
            self.fetch_btn.setEnabled(True)
            self.export_cookie_btn.setEnabled(True)
            self.status_label.setText(
                f"状态: 已登录 (UID {cookies.get('DedeUserID', '?')})")
            self.login_status.setText('已从上次登录恢复')
            self._log('已自动加载上次保存的 Cookie，正在验证有效性...')
            self._validate_cookies(cookies, on_fail_clear=True)
        except Exception as e:
            self._log(f'自动加载 Cookie 失败: {e}')

    def _validate_cookies(self, cookies: dict, on_fail_clear=False):
        self.validate_thread = ValidateCookieThread(cookies)

        def on_result(ok, info):
            if ok:
                self._log(f'Cookie 有效（用户: {info}）')
                self.login_status.setText(f'Cookie 有效 ✓  {info}')
            else:
                self._log(f'Cookie 无效: {info}')
                self.login_status.setText('Cookie 已失效，请重新登录')
                if on_fail_clear:
                    self.cookies = {}
                    self.login_btn.setText('扫码登录')
                    self.fetch_btn.setEnabled(False)
                    self.export_cookie_btn.setEnabled(False)
                    self.status_label.setText('状态: Cookie 已失效')
                    try:
                        if os.path.exists(AUTO_COOKIE_FILE):
                            os.remove(AUTO_COOKIE_FILE)
                    except Exception:
                        pass

        self.validate_thread.result.connect(on_result)
        self.validate_thread.start()

    def on_export_cookies(self):
        if not self.cookies:
            QMessageBox.warning(self, '提示', '当前没有可导出的 Cookie，请先登录')
            return
        path, _ = QFileDialog.getSaveFileName(
            self, '导出 Cookie', 'bili_cookie.json', 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            data = {
                'cookies': self.cookies,
                'export_time': time.strftime('%Y-%m-%d %H:%M:%S'),
                'uid': self.cookies.get('DedeUserID', ''),
            }
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self._log(f'已导出 Cookie 到: {path}')
            QMessageBox.information(self, '导出成功',
                                    f'Cookie 已保存到:\n{path}')
        except Exception as e:
            QMessageBox.critical(self, '导出失败', str(e))

    def on_import_cookies(self):
        path, _ = QFileDialog.getOpenFileName(
            self, '导入 Cookie', '', 'JSON 文件 (*.json)')
        if not path:
            return
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            cookies = data.get('cookies') or data
            if not isinstance(cookies, dict) or not cookies:
                raise ValueError('文件中没有有效的 cookies 字段')
            self._apply_cookies(cookies, source=os.path.basename(path),
                                save_auto=True)
            QMessageBox.information(self, '导入成功',
                                    'Cookie 已导入并保存，可直接使用')
            self._validate_cookies(cookies)
        except Exception as e:
            QMessageBox.critical(self, '导入失败', str(e))

    # -------- 登录 --------
    def on_login(self):
        if self.login_thread and self.login_thread.isRunning():
            return
        self.login_btn.setEnabled(False)
        self.qr_label.setText('正在生成二维码...')
        self.qr_label.setPixmap(QPixmap())
        self.login_status.setText('')

        self.login_thread = LoginThread()
        self.login_thread.qr_ready.connect(self._on_qr_ready)
        self.login_thread.status.connect(self.login_status.setText)
        self.login_thread.success.connect(self._on_login_success)
        self.login_thread.failed.connect(self._on_login_failed)
        self.login_thread.start()

    def _on_qr_ready(self, qimg: QImage):
        pix = QPixmap.fromImage(qimg).scaled(
            240, 240, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.qr_label.setPixmap(pix)
        self.qr_label.setStyleSheet('border: 1px solid #ddd;')

    def _on_login_success(self, cookies: dict):
        self.login_btn.setEnabled(True)
        self._apply_cookies(cookies, source='扫码登录', save_auto=True)
        self.login_status.setText('登录成功 ✓')

    def _on_login_failed(self, msg: str):
        self.login_btn.setEnabled(True)
        self.login_status.setText(msg)
        self._log(f'登录失败: {msg}')

    # -------- 获取视频（UID 或 链接）--------
    def on_fetch(self):
        text = self.uid_input.text().strip()
        if not text:
            QMessageBox.warning(self, '提示', '请输入 UID 或视频链接')
            return
        if not self.cookies:
            QMessageBox.warning(self, '提示', '请先登录或导入 Cookie')
            return

        mode, value = self.parse_input(text)
        if mode is None:
            QMessageBox.warning(
                self, '提示',
                '无法识别输入内容。\n'
                '请输入 UP 主 UID（纯数字）或视频链接（包含 BV 号）')
            return

        self.fetch_btn.setEnabled(False)
        self.table.setRowCount(0)
        self.videos = []

        if mode == 'uid':
            self._log(f'识别为 UID: {value}，开始获取该 UP 主所有视频...')
            self.fetch_thread = FetchVideosThread(value, self.cookies)
        else:  # videos
            self._log(f'识别到 {len(value)} 个视频链接，开始解析标题...')
            self.fetch_thread = FetchVideoInfoThread(value, self.cookies)

        self.fetch_thread.status.connect(self._log)
        self.fetch_thread.videos_ready.connect(self._on_videos_ready)
        self.fetch_thread.failed.connect(self._on_fetch_failed)
        self.fetch_thread.start()

    def _on_videos_ready(self, videos: list):
        self.videos = videos
        self.table.setRowCount(len(videos))
        for i, v in enumerate(videos):
            idx_item = QTableWidgetItem(str(i + 1))
            idx_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(i, COL_INDEX, idx_item)

            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Checked)
            self.table.setItem(i, COL_CHECK, chk)

            self.table.setItem(i, COL_TITLE, QTableWidgetItem(v.get('title', '')))
            self.table.setItem(i, COL_BVID, QTableWidgetItem(v.get('bvid', '')))
            ct = v.get('created', 0)
            date = time.strftime('%Y-%m-%d', time.localtime(ct)) if ct else ''
            self.table.setItem(i, COL_DATE, QTableWidgetItem(date))

        self.count_label.setText(f'共 {len(videos)} 个视频')
        self.fetch_btn.setEnabled(True)
        self.download_btn.setEnabled(True)
        self._log(f'视频列表加载完成，共 {len(videos)} 个')

    def _on_fetch_failed(self, msg: str):
        self.fetch_btn.setEnabled(True)
        self._log(msg)
        QMessageBox.critical(self, '获取失败', msg)

    # -------- 下载 --------
    def on_choose_dir(self):
        d = QFileDialog.getExistingDirectory(self, '选择保存目录',
                                             self.output_dir)
        if d:
            self.output_dir = d
            self.dir_label.setText(d)

    def on_download(self):
        selected = []
        for i in range(self.table.rowCount()):
            item = self.table.item(i, COL_CHECK)
            if item and item.checkState() == Qt.Checked:
                selected.append(self.videos[i])

        if not selected:
            QMessageBox.warning(self, '提示', '请至少选择一个视频')
            return

        save_netscape_cookies(self.cookies, self.cookie_file)

        self.download_btn.setEnabled(False)
        self.fetch_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress.setMaximum(len(selected))
        self.progress.setValue(0)

        self.download_thread = DownloadThread(
            selected, self.cookie_file, self.output_dir)
        self.download_thread.log.connect(self._log)
        self.download_thread.progress.connect(self._on_download_progress)
        self.download_thread.finished_all.connect(self._on_download_finished)
        self.download_thread.start()

    def _on_download_progress(self, current: int, total: int):
        self.progress.setMaximum(total)
        self.progress.setValue(current)
        self.status_label.setText(f'下载中 {current}/{total}')

    def _on_download_finished(self):
        self.download_btn.setEnabled(True)
        self.fetch_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.status_label.setText('状态: 下载结束')
        self._log('全部任务结束')
        QMessageBox.information(self, '完成', '下载任务已结束')

    def on_stop(self):
        if self.download_thread and self.download_thread.isRunning():
            self.download_thread.stop()
            self._log('正在停止...')

    def closeEvent(self, event):
        self._save_auto_cookies()
        if self.login_thread and self.login_thread.isRunning():
            self.login_thread.stop()
            self.login_thread.wait(2000)
        if self.download_thread and self.download_thread.isRunning():
            self.download_thread.stop()
            self.download_thread.wait(3000)
        event.accept()


def main():
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
