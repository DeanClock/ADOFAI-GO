"""Compatibility exports for the extracted history page module."""

from adofai_publisher.ui import history_page, pages


def test_history_page_and_tuf_dialog_keep_pages_exports() -> None:
    assert pages.HistoryPage is history_page.HistoryPage
    assert pages.TufSubmissionListDialog is history_page.TufSubmissionListDialog


def test_history_page_helpers_keep_pages_exports() -> None:
    for name in (
        "_review_time_text",
        "_status_counts",
        "_field_name_text",
        "_diagnostics_text",
        "_status_text",
    ):
        assert getattr(pages, name) is getattr(history_page, name)
