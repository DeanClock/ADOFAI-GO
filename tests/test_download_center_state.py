"""下载中心重复刷新时，操作按钮必须跟随当前任务状态。"""

import pytest
from PySide6.QtWidgets import QApplication, QPushButton

from adofai_publisher.download_tasks import DownloadQueue
from adofai_publisher.models import LevelInfo
from adofai_publisher.ui.download_center import DownloadTasksDialog


@pytest.mark.parametrize("stage", [None, "download", "extract"])
def test_cancel_button_disables_when_existing_row_starts_cancelling(stage):
    app = QApplication.instance() or QApplication([])
    queue = DownloadQueue()
    task = queue.add(LevelInfo(tuf_id=901, song="合成下载"))
    queue.take_next()
    if stage:
        queue.set_stage(task.task_id, stage)
    dialog = DownloadTasksDialog()
    dialog.set_tasks(queue.tasks())
    button = dialog.table.cellWidget(0, 4).findChild(QPushButton)
    requested = []
    dialog.cancelRequested.connect(requested.append)

    def cancel(task_id):
        queue.request_cancel(task_id)
        dialog.set_tasks(queue.tasks())

    dialog.cancelRequested.connect(cancel)
    button.click()
    app.processEvents()
    assert requested == [task.task_id]
    assert dialog.table.item(0, 1).text() == "正在取消"
    assert not button.isEnabled()
    button.click()
    app.processEvents()
    assert requested == [task.task_id]

    # 取消结束后的“重试”以及重试后的“取消”均须恢复可用。
    queue.mark_cancelled(task.task_id)
    dialog.set_tasks(queue.tasks())
    app.processEvents()
    retry = dialog.table.cellWidget(0, 4).layout().itemAt(0).widget()
    assert retry.text() == "重试"
    assert retry.isEnabled()
    queue.retry(task.task_id)
    dialog.set_tasks(queue.tasks())
    app.processEvents()
    cancel_button = dialog.table.cellWidget(0, 4).layout().itemAt(0).widget()
    assert cancel_button.text() == "取消"
    assert cancel_button.isEnabled()
