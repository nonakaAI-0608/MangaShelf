"""圧縮・解凍・追加のような時間のかかる作業を、頼まれた順に1つずつ、本棚を止めずに動かす。"""
import threading
import traceback

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMenu, QMessageBox, QProgressBar, QToolButton, QVBoxLayout,
                               QWidget)


class Task:
    """1つの作業。work だけが別のスレッドで動く。ほかは画面のスレッドで、確認画面やメニューが出ていないときに呼ばれる。"""
    after_scan = False      # フォルダの確認が終わってから始めるか

    def __init__(self):
        self.stop = False
        self.waited = False         # ほかの作業の後に始まったか。頼んだときと様子が変わっているかもしれない
        self.over = False
        self.size, self.total = 0, 1
        self.now = ''

    def prepare(self):
        """始める直前に、今も進められるかを確かめる。やめるなら偽を返す。finish は呼ばれる。"""
        return True

    def work(self):
        pass

    def tick(self):
        """動いている間、ときどき呼ばれる。"""

    def finish(self):
        pass

    def add_size(self, size):
        self.size += size


class TaskBar(QWidget):
    """作業の進み具合と結果を出す、本棚の下の帯。作業も順番に動かす。"""

    def __init__(self, scanning, dragging, changed):
        """scanning: フォルダを確認しているか / dragging: 本を動かしている途中か / changed: 作業の合間に呼ぶ"""
        super().__init__()
        self.scanning, self.dragging, self.changed = scanning, dragging, changed
        self.current, self.waiting = None, []
        self.inside, self.details = False, []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.work_row = QWidget(objectName='news')
        self.work_row.setAttribute(Qt.WA_StyledBackground)
        line = QHBoxLayout(self.work_row)
        line.setContentsMargins(12, 5, 12, 5)
        self.text = self._label()
        self.progress = QProgressBar(textVisible=False, minimum=0, maximum=1000)
        self.progress.setFixedWidth(220)
        self.cancel_button = QToolButton(text='中止')
        self.cancel_button.clicked.connect(lambda: self._cancel_menu())
        for w in (self.text, self.progress, self.cancel_button):
            line.addWidget(w, 1 if w is self.text else 0)
        self.result_row = QWidget(objectName='news')
        self.result_row.setAttribute(Qt.WA_StyledBackground)
        line = QHBoxLayout(self.result_row)
        line.setContentsMargins(12, 5, 12, 5)
        self.result = self._label()
        self.detail_button = QToolButton(text='理由を見る')
        self.detail_button.clicked.connect(lambda: self.show_details())
        close = QToolButton(text='閉じる')
        close.clicked.connect(lambda: self.close_result())
        for w in (self.result, self.detail_button, close):
            line.addWidget(w, 1 if w is self.result else 0)
        layout.addWidget(self.result_row)
        layout.addWidget(self.work_row)
        self.work_row.hide()
        self.result_row.hide()
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self.tick)

    @staticmethod
    def _label():
        label = QLabel()
        label.setTextFormat(Qt.PlainText)
        label.setMinimumWidth(10)
        return label

    # ---- 作業 ----
    def running(self):
        """今、動いている作業があるか。"""
        return self.current is not None

    def busy(self):
        """動いているか、順番を待っている作業があるか。"""
        return self.current is not None or bool(self.waiting)

    def add(self, task):
        task.waited = self.busy()
        self.waiting.append(task)
        self.timer.start()
        self.tick()

    def cancel(self, everything=False):
        if everything:
            self.waiting.clear()
        if self.current:
            self.current.stop = True
        self._show()

    def _cancel_menu(self):
        if not self.waiting:
            self.cancel()
            return
        menu = QMenu(self)
        menu.addAction('今の作業だけを中止', lambda: self.cancel())
        menu.addAction('順番待ちの%d件も、すべて中止' % len(self.waiting), lambda: self.cancel(True))
        menu.exec(self.cancel_button.mapToGlobal(self.cancel_button.rect().topLeft()))
        menu.deleteLater()

    def calm(self):
        """本の場所や一覧を変えてもよいか。確認画面やメニューが、変わる前の本を指していることがある。"""
        return not (QApplication.activeModalWidget() or QApplication.activePopupWidget() or self.dragging())

    def tick(self):
        if self.inside:             # 後片付けの途中で呼ばれた
            return
        self.inside = True
        try:
            if self.calm():
                self._step()
        except Exception:
            traceback.print_exc()
            self.tell('作業の後片付けで問題が起きました。詳細は data フォルダの error.log にあります。')
        finally:
            self.inside = False
        self._show()
        if not self.busy():
            self.timer.stop()
        self.changed()

    def _step(self):
        task = self.current
        if task:
            task.tick()
            if not task.over:
                return
            task.thread.join()
            self.current = None
            task.finish()
        if not self.waiting or self.waiting[0].after_scan and self.scanning():
            return
        task = self.waiting.pop(0)
        if not task.prepare():
            task.finish()
            return
        self.current = task
        task.thread = threading.Thread(target=self._run, args=(task,), daemon=True)
        task.thread.start()

    @staticmethod
    def _run(task):
        try:
            task.work()
        except Exception:
            traceback.print_exc()
        finally:
            task.over = True

    def _show(self):
        task = self.current
        self.work_row.setVisible(self.busy())
        if not self.busy():
            return
        more = '   (ほか%d件が順番待ち)' % len(self.waiting) if task and self.waiting else ''
        self.text.setText(('中止しています…' if task.stop else task.now or '準備しています…') + more if task else
                          'フォルダの確認が終わるのを待っています…')
        self.cancel_button.setEnabled(not (task and task.stop) or bool(self.waiting))
        self.progress.setValue(min(999, int(1000 * task.size / max(1, task.total))) if task else 0)

    # ---- 結果 ----
    def tell(self, text, details=()):
        """作業の結果を出す。閉じるまで残る。details: うまくいかなかったもの"""
        self.details += details
        self.result.setText(text)
        self.result.setToolTip(text)
        self.detail_button.setText('うまくいかなかった%d件' % len(self.details))
        self.detail_button.setVisible(bool(self.details))
        self.result_row.show()

    def show_details(self):
        shown = self.details[:12]
        QMessageBox.warning(self.window(), 'うまくいかなかったもの', '\n'.join(shown) + (
            '\nほか%d件' % (len(self.details) - len(shown)) if len(self.details) > len(shown) else ''))

    def close_result(self):
        self.details = []
        self.result_row.hide()
