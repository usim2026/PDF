"""Pick images, drag them into order, and hand that order back for a PDF."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from app.pdf.images import IMAGE_SUFFIXES, images_in_folder, natural_sort_key

_IMAGE_FILTER = "图片 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff *.webp *.gif)"


class ImageOrderList(QListWidget):
    """Internal drag to reorder, plus dropping image files from outside."""

    def __init__(self, dialog: ImageToPdfDialog) -> None:
        super().__init__(dialog)
        self._dialog = dialog
        self.setIconSize(QSize(72, 96))
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event) -> None:
        if _image_urls(event.mimeData().urls()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if _image_urls(event.mimeData().urls()):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        paths = _image_urls(event.mimeData().urls())
        if paths:
            self._dialog.add_paths(paths)
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class ImageToPdfDialog(QDialog):
    def __init__(self, parent=None, start_dir: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle("图片转 PDF")
        self.resize(520, 560)
        self._start_dir = start_dir
        layout = QVBoxLayout(self)
        hint = QLabel("按顺序生成，一页一张图。拖动缩略图可以改顺序。")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.images = ImageOrderList(self)
        layout.addWidget(self.images, stretch=1)

        buttons = QHBoxLayout()
        add = QPushButton("添加图片")
        add.clicked.connect(self._add_files)
        folder = QPushButton("添加文件夹")
        folder.clicked.connect(self._add_folder)
        remove = QPushButton("移除所选")
        remove.clicked.connect(self._remove_selected)
        buttons.addWidget(add)
        buttons.addWidget(folder)
        buttons.addWidget(remove)
        layout.addLayout(buttons)

        layout_row = QHBoxLayout()
        layout_row.addWidget(QLabel("页面"))
        self.layout_box = QComboBox()
        self.layout_box.addItem("放入 A4（横图自动横向）", "a4")
        self.layout_box.addItem("按图片像素（约 96 DPI）", "native")
        layout_row.addWidget(self.layout_box, stretch=1)
        layout.addLayout(layout_row)

        actions = QHBoxLayout()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        generate = QPushButton("生成 PDF")
        generate.clicked.connect(self._accept_if_ready)
        generate.setDefault(True)
        actions.addStretch(1)
        actions.addWidget(cancel)
        actions.addWidget(generate)
        layout.addLayout(actions)

    def add_paths(self, paths: list[str]) -> None:
        existing = set(self.image_paths())
        ordered = list(dict.fromkeys(paths))
        ordered.sort(key=lambda path: natural_sort_key(Path(path).name))
        for path in ordered:
            if path in existing or Path(path).suffix.lower() not in IMAGE_SUFFIXES:
                continue
            if not Path(path).is_file():
                continue
            item = QListWidgetItem(Path(path).name)
            item.setIcon(QIcon(_thumbnail(path)))
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setToolTip(path)
            item.setFlags(
                Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsDragEnabled
                | Qt.ItemFlag.ItemIsDropEnabled
            )
            self.images.addItem(item)
            existing.add(path)
        if self.images.count() and self.images.currentRow() < 0:
            self.images.setCurrentRow(0)

    def image_paths(self) -> list[str]:
        paths: list[str] = []
        for index in range(self.images.count()):
            path = self.images.item(index).data(Qt.ItemDataRole.UserRole)
            if path:
                paths.append(str(path))
        return paths

    def layout_mode(self) -> str:
        return str(self.layout_box.currentData())

    def _add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(self, "添加图片", self._start_dir, _IMAGE_FILTER)
        if paths:
            self._start_dir = str(Path(paths[0]).parent)
            self.add_paths(paths)

    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "添加文件夹里的图片", self._start_dir)
        if not folder:
            return
        self._start_dir = folder
        paths = images_in_folder(folder)
        if not paths:
            QMessageBox.information(self, "图片转 PDF", "这个文件夹里没有图片。只看这一层，不含子文件夹。")
            return
        self.add_paths(paths)

    def _remove_selected(self) -> None:
        for item in self.images.selectedItems():
            self.images.takeItem(self.images.row(item))

    def _accept_if_ready(self) -> None:
        if not self.image_paths():
            QMessageBox.information(self, "图片转 PDF", "先添加至少一张图片。")
            return
        self.accept()


def _image_urls(urls) -> list[str]:
    paths: list[str] = []
    for url in urls:
        local = url.toLocalFile()
        if local and Path(local).suffix.lower() in IMAGE_SUFFIXES and Path(local).is_file():
            paths.append(local)
    return paths


def _thumbnail(path: str) -> QPixmap:
    pixmap = QPixmap(path)
    if pixmap.isNull():
        return QPixmap(72, 96)
    return pixmap.scaled(72, 96, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
