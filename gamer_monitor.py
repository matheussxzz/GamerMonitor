"""GamerMonitor - monitor de CPU/GPU/RAM na bandeja do Windows, estilo gamer.
Três ícones na bandeja (CPU, GPU, RAM) com a porcentagem ao vivo.
Clique em um ícone: painel com o uso total + processos que mais consomem + botão FINALIZAR.
"""
import os
import sys
import threading
import time
from collections import defaultdict

import psutil
from PySide6.QtCore import Qt, QTimer, QRect, QPoint, Signal, QObject
from PySide6.QtGui import QIcon, QPixmap, QPainter, QColor, QFont, QPen, QAction, QCursor, QGuiApplication
from PySide6.QtWidgets import (QApplication, QSystemTrayIcon, QMenu, QWidget, QVBoxLayout, QHBoxLayout,
                               QLabel, QPushButton, QScrollArea, QFrame, QMessageBox)

try:
    import win32pdh
except Exception:
    win32pdh = None
try:
    import pynvml
    pynvml.nvmlInit()
    NV = pynvml.nvmlDeviceGetHandleByIndex(0)
    GPU_NAME = pynvml.nvmlDeviceGetName(NV)
    GPU_NAME = GPU_NAME.decode() if isinstance(GPU_NAME, bytes) else GPU_NAME
except Exception:
    NV = None
    GPU_NAME = "GPU"

ACCENT = {"CPU": "#00F0FF", "GPU": "#7CFF00", "RAM": "#FF2BD6"}
TOPN = 12
MY_PID = os.getpid()
CORES = psutil.cpu_count() or 1
# processos críticos: finalizar qualquer um deles pode travar o Windows (tela azul) ou derrubar a sessão
PROTECTED = {"system", "registry", "smss.exe", "csrss.exe", "wininit.exe", "winlogon.exe", "services.exe",
             "lsass.exe", "lsaiso.exe", "svchost.exe", "dwm.exe", "fontdrvhost.exe", "memory compression",
             "secure system", "sihost.exe", "ctfmon.exe", "audiodg.exe", "msmpeng.exe", "explorer.exe"}


# ---------------------------------------------------------------- coleta
class Collector(QObject):
    updated = Signal()

    def __init__(self):
        super().__init__()
        self.cpu = 0.0
        self.ram = 0.0
        self.ram_txt = ""
        self.gpu = 0.0
        self.gpu_txt = ""
        self.top = {"CPU": [], "GPU": [], "RAM": []}
        self._procs = {}
        self._pdh = None
        self._stop = False
        threading.Thread(target=self._loop, daemon=True).start()

    def _gpu_query(self):
        if win32pdh is None:
            return None
        try:
            q = win32pdh.OpenQuery()
            c = win32pdh.AddEnglishCounter(q, r"\GPU Engine(*)\Utilization Percentage")
            win32pdh.CollectQueryData(q)
            return q, c
        except Exception:
            return None

    def _gpu_per_pid(self):
        res = defaultdict(float)
        if self._pdh is None:
            self._pdh = self._gpu_query()
            return res
        q, c = self._pdh
        try:
            win32pdh.CollectQueryData(q)
            items = win32pdh.GetFormattedCounterArray(c, win32pdh.PDH_FMT_DOUBLE)
        except Exception:
            self._pdh = None  # instâncias mudam quando processos abrem/fecham
            return res
        per_engine = defaultdict(float)  # (pid, engtype) -> soma
        for name, val in items.items():
            try:
                pid = int(name.split("pid_")[1].split("_")[0])
                eng = name.split("engtype_")[1]
            except Exception:
                continue
            per_engine[(pid, eng)] += val
        for (pid, eng), v in per_engine.items():
            res[pid] = max(res[pid], v)  # como o Gerenciador de Tarefas: engine mais usado
        return res

    def _loop(self):
        psutil.cpu_percent(None)
        while not self._stop:
            try:
                self._sample()
                self.updated.emit()
            except Exception:
                pass
            time.sleep(1.5)

    def _sample(self):
        self.cpu = psutil.cpu_percent(None)
        vm = psutil.virtual_memory()
        self.ram = vm.percent
        self.ram_txt = f"{vm.used / 2**30:.1f} / {vm.total / 2**30:.1f} GB"
        gpp = self._gpu_per_pid()
        if NV is not None:
            try:
                self.gpu = float(pynvml.nvmlDeviceGetUtilizationRates(NV).gpu)
                m = pynvml.nvmlDeviceGetMemoryInfo(NV)
                t = pynvml.nvmlDeviceGetTemperature(NV, 0)
                self.gpu_txt = f"{GPU_NAME}  ·  VRAM {m.used / 2**30:.1f}/{m.total / 2**30:.1f} GB  ·  {t}°C"
            except Exception:
                pass
        else:
            self.gpu = min(100.0, max(gpp.values(), default=0.0))
            self.gpu_txt = GPU_NAME

        rows = []
        seen = set()
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            pid = p.info["pid"]
            if pid in (0, 4):
                continue
            seen.add(pid)
            proc = self._procs.get(pid)
            if proc is None:
                proc = p
                self._procs[pid] = p
                try:
                    proc.cpu_percent(None)
                except Exception:
                    pass
                c = 0.0
            else:
                try:
                    c = proc.cpu_percent(None) / CORES
                except Exception:
                    c = 0.0
            mem = p.info["memory_info"].rss if p.info["memory_info"] else 0
            rows.append((pid, p.info["name"] or "?", c, mem, gpp.get(pid, 0.0)))
        for pid in list(self._procs):
            if pid not in seen:
                del self._procs[pid]

        # agrupa por nome do programa (como o Gerenciador de Tarefas)
        def group(key):
            g = {}
            for pid, name, c, mem, gp in rows:
                e = g.setdefault(name, [name, 0.0, 0, 0.0, []])
                e[1] += c; e[2] += mem; e[3] += gp; e[4].append(pid)
            lst = list(g.values())
            lst.sort(key=key, reverse=True)
            return lst[:TOPN]

        self.top["CPU"] = group(lambda e: e[1])
        self.top["RAM"] = group(lambda e: e[2])
        self.top["GPU"] = group(lambda e: e[3])


# ---------------------------------------------------------------- ícones
def make_icon(label, value, color):
    s = 64
    pm = QPixmap(s, s)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#0B0E14"))
    p.setPen(Qt.NoPen)
    p.drawRoundedRect(0, 0, s, s, 12, 12)
    # barra de nível
    h = int((s - 8) * min(value, 100) / 100)
    col = QColor(color)
    if value >= 90:
        col = QColor("#FF3355")
    bar = QColor(col); bar.setAlpha(90)
    p.setBrush(bar)
    p.drawRoundedRect(4, s - 4 - h, s - 8, h, 6, 6)
    p.setPen(QPen(col, 3))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(2, 2, s - 4, s - 4, 11, 11)
    p.setPen(QColor("white"))
    f = QFont("Segoe UI", 15, QFont.Black)
    p.setFont(f)
    p.drawText(QRect(0, 4, s, 22), Qt.AlignCenter, label)
    f.setPointSize(23)
    p.setFont(f)
    p.drawText(QRect(0, 24, s, 38), Qt.AlignCenter, f"{int(round(value))}")
    p.end()
    return QIcon(pm)


# ---------------------------------------------------------------- painel
STYLE = """
QWidget#panel { background: #0B0E14; border: 2px solid %(c)s; border-radius: 14px; }
QLabel { color: #E6F1FF; font-family: 'Segoe UI'; }
QLabel#title { font-size: 15px; font-weight: 900; letter-spacing: 3px; color: %(c)s; }
QLabel#big { font-size: 46px; font-weight: 900; color: %(c)s; }
QLabel#sub { font-size: 11px; color: #7F8BA3; }
QLabel#name { font-size: 12px; font-weight: 600; }
QLabel#val { font-size: 12px; font-weight: 800; color: %(c)s; }
QPushButton#kill { background: transparent; color: #FF3355; border: 1px solid #FF3355; border-radius: 6px;
                   font-size: 10px; font-weight: 900; padding: 4px 8px; letter-spacing: 1px; }
QPushButton#kill:hover { background: #FF3355; color: #0B0E14; }
QPushButton#tab { background: #141925; color: #7F8BA3; border: 1px solid #222A3A; border-radius: 8px;
                  font-weight: 900; padding: 6px; letter-spacing: 2px; }
QPushButton#tab:checked { color: #0B0E14; background: %(c)s; border-color: %(c)s; }
QPushButton#x { background: transparent; color: #7F8BA3; border: none; font-size: 16px; font-weight: 900; }
QPushButton#x:hover { color: #FF3355; }
QFrame#row { background: #121722; border-radius: 8px; }
QFrame#row:hover { background: #1A2130; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: #0B0E14; width: 6px; }
QScrollBar::handle:vertical { background: #2A3448; border-radius: 3px; }
"""


class Bar(QWidget):
    def __init__(self, color):
        super().__init__()
        self.v = 0; self.c = color
        self.setFixedHeight(5)

    def set(self, v, c):
        self.v = v; self.c = c; self.update()

    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing); p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1C2333")); p.drawRoundedRect(self.rect(), 2, 2)
        w = int(self.width() * min(self.v, 100) / 100)
        p.setBrush(QColor(self.c)); p.drawRoundedRect(0, 0, w, self.height(), 2, 2)


class Panel(QWidget):
    def __init__(self, col):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.col = col
        self.kind = "CPU"
        self.history = {"CPU": [], "GPU": [], "RAM": []}
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0)
        self.box = QWidget(); self.box.setObjectName("panel"); outer.addWidget(self.box)
        lay = QVBoxLayout(self.box); lay.setContentsMargins(16, 12, 16, 14); lay.setSpacing(8)

        top = QHBoxLayout()
        self.title = QLabel(); self.title.setObjectName("title")
        x = QPushButton("✕"); x.setObjectName("x"); x.setCursor(Qt.PointingHandCursor); x.clicked.connect(self.hide)
        top.addWidget(self.title); top.addStretch(); top.addWidget(x)
        lay.addLayout(top)

        tabs = QHBoxLayout()
        self.tabs = {}
        for k in ("CPU", "GPU", "RAM"):
            b = QPushButton(k); b.setObjectName("tab"); b.setCheckable(True); b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=k: self.show_kind(k))
            tabs.addWidget(b); self.tabs[k] = b
        lay.addLayout(tabs)

        self.big = QLabel(); self.big.setObjectName("big")
        self.sub = QLabel(); self.sub.setObjectName("sub"); self.sub.setWordWrap(True)
        self.graph = Graph(self)
        lay.addWidget(self.big); lay.addWidget(self.sub); lay.addWidget(self.graph)

        hdr = QLabel("PROCESSOS"); hdr.setObjectName("sub")
        lay.addWidget(hdr)
        self.list = QWidget(); self.list_l = QVBoxLayout(self.list)
        self.list_l.setContentsMargins(0, 0, 4, 0); self.list_l.setSpacing(4)
        self.list_l.addStretch()
        self.rows = []
        self._busy = False
        sc = QScrollArea(); sc.setWidgetResizable(True); sc.setWidget(self.list)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setStyleSheet("background: transparent;")
        lay.addWidget(sc, 1)
        self.resize(400, 560)
        col.updated.connect(self.refresh)

    def show_kind(self, k):
        self.kind = k
        for kk, b in self.tabs.items():
            b.setChecked(kk == k)
        self.setStyleSheet(STYLE % {"c": ACCENT[k]})
        self.refresh(force=True)

    def popup(self, k):
        self.show_kind(k)
        scr = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        g = scr.availableGeometry()
        pos = QCursor.pos()
        x = min(max(pos.x() - self.width() // 2, g.left() + 8), g.right() - self.width() - 8)
        y = g.bottom() - self.height() - 8
        self.move(x, y)
        self.show(); self.raise_(); self.activateWindow()

    def value(self, k):
        return {"CPU": self.col.cpu, "GPU": self.col.gpu, "RAM": self.col.ram}[k]

    def refresh(self, force=False):
        for k in self.history:
            h = self.history[k]; h.append(self.value(k)); del h[:-60]
        if not self.isVisible() and not force:
            return
        k = self.kind
        self.title.setText(f"◢ {k} MONITOR")
        self.big.setText(f"{self.value(k):.0f}%")
        self.sub.setText({"CPU": f"{CORES} threads  ·  {psutil.cpu_freq().current / 1000:.2f} GHz" if psutil.cpu_freq() else "",
                          "GPU": self.col.gpu_txt, "RAM": self.col.ram_txt}[k])
        self.graph.set(self.history[k], ACCENT[k])
        # As linhas são reaproveitadas (não recriadas a cada 1,5 s): recriar apagava o botão
        # entre o apertar e o soltar do mouse, e o clique em FINALIZAR se perdia.
        if self._busy:
            return
        rows = self.col.top[k]
        mx = max((self._metric(e) for e in rows), default=1) or 1
        while len(self.rows) < len(rows):
            r = self._make_row()
            self.list_l.insertWidget(len(self.rows), r)
            self.rows.append(r)
        for i, r in enumerate(self.rows):
            if i < len(rows):
                self._fill_row(r, rows[i], mx)
                r.show()
            else:
                r.hide()

    def _metric(self, e):
        return {"CPU": e[1], "RAM": e[2] / 2**20, "GPU": e[3]}[self.kind]

    def _make_row(self):
        f = QFrame(); f.setObjectName("row")
        l = QHBoxLayout(f); l.setContentsMargins(10, 6, 8, 6)
        v = QVBoxLayout(); v.setSpacing(3)
        f.nm = QLabel(); f.nm.setObjectName("name")
        f.bar = Bar(ACCENT[self.kind])
        v.addWidget(f.nm); v.addWidget(f.bar)
        f.val = QLabel(); f.val.setObjectName("val"); f.val.setFixedWidth(70)
        f.val.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        k = QPushButton("FINALIZAR"); k.setObjectName("kill"); k.setCursor(Qt.PointingHandCursor)
        f.entry = None
        k.clicked.connect(lambda _=False, f=f: f.entry and self.kill(f.entry[0], list(f.entry[4])))
        l.addLayout(v, 1); l.addWidget(f.val); l.addWidget(k)
        return f

    def _fill_row(self, f, e, mx):
        name, c, mem, gp, pids = e
        f.entry = e
        f.nm.setText(name.replace(".exe", "") + (f"  ×{len(pids)}" if len(pids) > 1 else ""))
        m = self._metric(e)
        f.bar.set(100 * m / mx if self.kind == "RAM" else m, ACCENT[self.kind])
        f.val.setText(f"{mem / 2**20:,.0f} MB".replace(",", ".") if self.kind == "RAM" else f"{m:.1f}%")

    def _msg(self, icon, text, buttons=QMessageBox.Ok):
        mb = QMessageBox(icon, "Finalizar tarefa", text, buttons, self)
        mb.setWindowFlags(mb.windowFlags() | Qt.WindowStaysOnTopHint)
        mb.setStyleSheet("QMessageBox{background:#0B0E14;} QLabel{color:#E6F1FF;}"
                         "QPushButton{background:#141925;color:#E6F1FF;border:1px solid #FF3355;"
                         "border-radius:6px;padding:5px 14px;} QPushButton:hover{background:#FF3355;color:#0B0E14;}")
        return mb.exec()

    def kill(self, name, pids):
        if MY_PID in pids or name.lower() in PROTECTED:
            self._msg(QMessageBox.Warning,
                      f"{name} é um processo essencial do Windows e não pode ser finalizado por aqui.")
            return
        self._busy = True
        try:
            r = self._msg(QMessageBox.Question,
                          f"Finalizar {name} ({len(pids)} processo(s))?\nDados não salvos serão perdidos.",
                          QMessageBox.Yes | QMessageBox.No)
            if r != QMessageBox.Yes:
                return
            fails = 0
            for pid in pids:
                try:
                    psutil.Process(pid).kill()
                except psutil.NoSuchProcess:
                    pass
                except Exception:
                    fails += 1
            if fails:
                self._msg(QMessageBox.Warning,
                          f"{fails} processo(s) de {name} não puderam ser finalizados.\n"
                          "Para processos de outros usuários/serviços, abra o GamerMonitor como administrador.")
        finally:
            self._busy = False
            self.refresh(force=True)


class Graph(QWidget):
    def __init__(self, parent):
        super().__init__(parent); self.h = []; self.c = "#fff"; self.setFixedHeight(60)

    def set(self, h, c):
        self.h = list(h); self.c = c; self.update()

    def paintEvent(self, e):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        r = self.rect()
        p.setPen(QPen(QColor("#1C2333"), 1))
        for i in range(1, 4):
            y = r.height() * i // 4; p.drawLine(0, y, r.width(), y)
        if len(self.h) < 2:
            return
        n = 60; step = r.width() / (n - 1)
        off = n - len(self.h)
        pts = [QPoint(int((off + i) * step), int(r.height() - 2 - (r.height() - 4) * min(v, 100) / 100))
               for i, v in enumerate(self.h)]
        fill = QColor(self.c); fill.setAlpha(45)
        from PySide6.QtGui import QPolygon
        poly = QPolygon(pts + [QPoint(pts[-1].x(), r.height()), QPoint(pts[0].x(), r.height())])
        p.setPen(Qt.NoPen); p.setBrush(fill); p.drawPolygon(poly)
        p.setPen(QPen(QColor(self.c), 2)); p.drawPolyline(QPolygon(pts))


# ---------------------------------------------------------------- app
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "GamerMonitor"


def launch_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pyw}" "{os.path.abspath(__file__)}"'


def autostart_enabled():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_NAME)
            return True
    except OSError:
        return False


def set_autostart(on):
    """Usa a chave Run do próprio usuário (HKCU): sem admin e sem criar scripts."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, launch_cmd())
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def main():
    # instância única: se já estiver aberto, não abre outro
    try:
        import win32event, win32api, winerror
        global _MUTEX
        _MUTEX = win32event.CreateMutex(None, False, "Local\\GamerMonitorSingleInstance")
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            return
    except Exception:
        pass
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    col = Collector()
    panel = Panel(col)

    menu = QMenu()
    menu.setStyleSheet("QMenu{background:#0B0E14;color:#E6F1FF;border:1px solid #00F0FF;}"
                       "QMenu::item:selected{background:#00F0FF;color:#0B0E14;}")
    auto = QAction("Iniciar com o Windows", menu, checkable=True)
    auto.setChecked(autostart_enabled())
    if autostart_enabled():
        set_autostart(True)  # atualiza o caminho se o .exe foi movido
    auto.toggled.connect(set_autostart)
    menu.addAction(auto)
    menu.addSeparator()
    menu.addAction("Sair", app.quit)

    trays = {}
    # criados na ordem inversa: o Windows coloca o mais novo à esquerda -> CPU GPU RAM
    for k in ("RAM", "GPU", "CPU"):
        t = QSystemTrayIcon(make_icon(k, 0, ACCENT[k]))
        t.setContextMenu(menu)
        t.activated.connect(lambda reason, k=k: panel.popup(k)
                            if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick) else None)
        t.show()
        trays[k] = t

    def upd():
        vals = {"CPU": col.cpu, "GPU": col.gpu, "RAM": col.ram}
        for k, t in trays.items():
            t.setIcon(make_icon(k, vals[k], ACCENT[k]))
            extra = {"CPU": "", "GPU": "\n" + col.gpu_txt, "RAM": "\n" + col.ram_txt}[k]
            t.setToolTip(f"{k}: {vals[k]:.0f}%{extra}")
    col.updated.connect(upd)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
