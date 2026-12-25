"""Окно настроек: движок, модели, ключи API, диаризация, сохранение."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton,
    QVBoxLayout, QWidget,
)

from ..config import LANGUAGES, WHISPER_MODELS, AppConfig
from ..core import diarize
from .style import THEMES, apply_style


def _key_row(edit: QLineEdit) -> QWidget:
    """Поле ключа с кнопкой показать/скрыть."""
    edit.setEchoMode(QLineEdit.Password)
    btn = QPushButton("👁")
    btn.setFixedWidth(34)
    btn.setCheckable(True)

    def toggle(checked):
        edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)

    btn.toggled.connect(toggle)
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(edit, 1)
    lay.addWidget(btn)
    return w


class SettingsDialog(QDialog):
    def __init__(self, cfg: AppConfig, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.setWindowTitle("Настройки")
        self.setMinimumWidth(560)

        root = QVBoxLayout(self)
        root.setSpacing(10)

        # --- Движок -----------------------------------------------------
        g_engine = QGroupBox("Движок транскрибации")
        v = QVBoxLayout(g_engine)

        self.rb_local = QRadioButton("Локальный Whisper — офлайн и бесплатно (faster-whisper)")
        self.rb_cloud = QRadioButton("Облачный API — быстро, нужен API-ключ")
        v.addWidget(self.rb_local)

        local_form = QFormLayout()
        local_form.setContentsMargins(24, 0, 0, 8)
        self.cmb_model = QComboBox()
        for mid, label in WHISPER_MODELS:
            self.cmb_model.addItem(label, mid)
        self.cmb_device = QComboBox()
        self.cmb_device.addItem("Авто (GPU, если доступен)", "auto")
        self.cmb_device.addItem("CPU", "cpu")
        self.cmb_device.addItem("GPU (NVIDIA CUDA)", "cuda")
        self.chk_vad = QCheckBox("Фильтр тишины (VAD) — убирает галлюцинации на паузах")
        local_form.addRow("Модель:", self.cmb_model)
        local_form.addRow("Устройство:", self.cmb_device)
        local_form.addRow("", self.chk_vad)
        v.addLayout(local_form)

        v.addWidget(self.rb_cloud)
        cloud_form = QFormLayout()
        cloud_form.setContentsMargins(24, 0, 0, 0)
        self.cmb_provider = QComboBox()
        self.cmb_provider.addItem("Groq — whisper-large-v3, быстрый и дешёвый", "groq")
        self.cmb_provider.addItem("OpenAI — whisper-1", "openai")
        self.cmb_provider.addItem(
            "Google Gemini — сам определяет спикеров", "gemini")
        self.ed_groq = QLineEdit()
        self.ed_openai = QLineEdit()
        self.ed_gemini = QLineEdit()
        keys_hint = QLabel(
            'Получить ключ: <a href="https://console.groq.com/keys">Groq</a> · '
            '<a href="https://platform.openai.com/api-keys">OpenAI</a> · '
            '<a href="https://aistudio.google.com/apikey">Google Gemini</a>'
        )
        keys_hint.setOpenExternalLinks(True)
        cloud_form.addRow("Провайдер:", self.cmb_provider)
        # Видно поле ключа только выбранного провайдера — окно остаётся компактным
        key_rows = {}
        for prov, label, edit in (("groq", "Ключ Groq:", self.ed_groq),
                                  ("openai", "Ключ OpenAI:", self.ed_openai),
                                  ("gemini", "Ключ Google Gemini:", self.ed_gemini)):
            key_rows[prov] = _key_row(edit)
            cloud_form.addRow(label, key_rows[prov])

        def show_key_row():
            for prov, row in key_rows.items():
                cloud_form.setRowVisible(row, prov == self.cmb_provider.currentData())
            self._fit_height()

        self.cmb_provider.currentIndexChanged.connect(show_key_row)
        show_key_row()
        cloud_form.addRow("", keys_hint)
        self.chk_fallback = QCheckBox("При лимите — перейти на другой сервис")
        self.chk_fallback.setToolTip(
            "Остаток записи распознает Groq или Google Gemini (если задан ключ),\n"
            "а затем локальный Whisper. OpenAI сам не включается: он платный.")
        cloud_form.addRow("", self.chk_fallback)
        v.addLayout(cloud_form)
        root.addWidget(g_engine)

        # --- Диаризация ---------------------------------------------------
        g_diar = QGroupBox("Определение спикеров (диаризация)")
        f = QFormLayout(g_diar)
        self.ed_hf = QLineEdit()
        f.addRow("Токен Hugging Face:", _key_row(self.ed_hf))
        status = "установлены" if diarize.is_available() else \
            "не установлены — выполните install-diarization.bat"
        diar_hint = QLabel(
            "Для Google Gemini ничего из этого не нужно — спикеров определяет сам сервис.<br>"
            f"Пакеты pyannote/torch: <b>{status}</b>.<br>"
            'Токен: <a href="https://huggingface.co/settings/tokens">huggingface.co/settings/tokens</a> '
            "(бесплатно). Затем примите условия моделей:<br>"
            '<a href="https://huggingface.co/pyannote/speaker-diarization-3.1">speaker-diarization-3.1</a> и '
            '<a href="https://huggingface.co/pyannote/segmentation-3.0">segmentation-3.0</a>'
        )
        diar_hint.setOpenExternalLinks(True)
        diar_hint.setWordWrap(True)
        f.addRow("", diar_hint)
        root.addWidget(g_diar)

        # --- Общее ---------------------------------------------------------
        g_common = QGroupBox("Общее")
        f2 = QFormLayout(g_common)
        self.cmb_lang = QComboBox()
        for name, code in LANGUAGES:
            self.cmb_lang.addItem(name, code)
        self.cmb_theme = QComboBox()
        for name, code in THEMES:
            self.cmb_theme.addItem(name, code)
        self.ed_outdir = QLineEdit()
        btn_browse = QPushButton("Обзор…")

        def browse():
            d = QFileDialog.getExistingDirectory(self, "Папка для сохранения",
                                                 self.ed_outdir.text())
            if d:
                self.ed_outdir.setText(d)

        btn_browse.clicked.connect(browse)
        row = QWidget()
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.ed_outdir, 1)
        rl.addWidget(btn_browse)
        f2.addRow("Язык видео по умолчанию:", self.cmb_lang)
        f2.addRow("Папка сохранения:", row)
        f2.addRow("Тема оформления:", self.cmb_theme)
        root.addWidget(g_common)

        note = QLabel("Ключи хранятся локально в файле настроек на этом компьютере.")
        note.setObjectName("hint")
        root.addWidget(note)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Сохранить")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self._load()

    def _fit_height(self):
        """Не дать полям сплющиться: Qt не учитывает высоту подписей с переносом строк."""
        root = self.layout()
        root.activate()
        need = root.totalHeightForWidth(max(self.width(), self.minimumWidth()))
        need = min(need, self.screen().availableGeometry().height() - 40)
        if self.height() < need:
            self.resize(self.width(), need)

    def showEvent(self, e):
        super().showEvent(e)
        self._fit_height()

    # -------------------------------------------------------------------

    def _load(self):
        c = self.cfg
        (self.rb_local if c.engine == "local" else self.rb_cloud).setChecked(True)
        i = self.cmb_model.findData(c.local_model)
        self.cmb_model.setCurrentIndex(max(0, i))
        i = self.cmb_device.findData(c.device)
        self.cmb_device.setCurrentIndex(max(0, i))
        self.chk_vad.setChecked(c.vad_filter)
        self.chk_fallback.setChecked(c.auto_fallback)
        i = self.cmb_provider.findData(c.cloud_provider)
        self.cmb_provider.setCurrentIndex(max(0, i))
        self.ed_groq.setText(c.groq_api_key)
        self.ed_openai.setText(c.openai_api_key)
        self.ed_gemini.setText(c.gemini_api_key)
        self.ed_hf.setText(c.hf_token)
        i = self.cmb_lang.findData(c.default_language)
        self.cmb_lang.setCurrentIndex(max(0, i))
        self.ed_outdir.setText(c.output_dir)
        self.cmb_theme.setCurrentIndex(max(0, self.cmb_theme.findData(c.theme)))

    def accept(self):
        c = self.cfg
        c.engine = "local" if self.rb_local.isChecked() else "cloud"
        c.local_model = self.cmb_model.currentData()
        c.device = self.cmb_device.currentData()
        c.vad_filter = self.chk_vad.isChecked()
        c.auto_fallback = self.chk_fallback.isChecked()
        c.cloud_provider = self.cmb_provider.currentData()
        c.groq_api_key = self.ed_groq.text().strip()
        c.openai_api_key = self.ed_openai.text().strip()
        c.gemini_api_key = self.ed_gemini.text().strip()
        c.hf_token = self.ed_hf.text().strip()
        c.default_language = self.cmb_lang.currentData()
        if self.ed_outdir.text().strip():
            c.output_dir = self.ed_outdir.text().strip()
        c.theme = self.cmb_theme.currentData()
        c.save()
        apply_style(QApplication.instance(), c.theme)
        super().accept()
