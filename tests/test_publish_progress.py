from adofai_publisher.models import Draft
from adofai_publisher.publish_progress import publish_progress


def test_progress_starts_with_bilibili_upload():
    step = publish_progress(Draft())
    assert step.next_action == "上传到 B 站"
    assert step.step == "B 站投稿"
    assert not step.done


def test_bili_only_with_bvid_is_done():
    step = publish_progress(Draft(bvid="BV1xx411c7mD"), "bili_only")
    assert step.next_action == "已完成"
    assert step.done
    assert step.step == "仅 B 站投稿"


def test_bvid_then_tuf_then_review():
    assert publish_progress(Draft(bvid="BV1xx411c7mD")).next_action == "提交 TUF 记录"
    assert publish_progress(
        Draft(bvid="BV1xx411c7mD", tuf_record_id="71967")
    ).next_action == "刷新审核状态"
    assert publish_progress(
        Draft(
            bvid="BV1xx411c7mD",
            tuf_record_id="71967",
            review_status="pending",
        )
    ).next_action == "等待 TUF 审核"


def test_approved_and_declined_have_distinct_next_steps():
    approved = publish_progress(
        Draft(
            bvid="BV1xx411c7mD",
            tuf_record_id="71967",
            review_status="approved",
        )
    )
    assert approved.next_action == "已完成"
    assert approved.done

    declined = publish_progress(
        Draft(
            bvid="BV1xx411c7mD",
            tuf_record_id="71967",
            review_status="declined",
        )
    )
    assert declined.next_action == "查看审核结果"
    assert not declined.done


def test_submitted_without_record_id_does_not_prompt_resubmission():
    draft = Draft(status="submitted", bvid="BVsynthetic", tuf_record_id="  ")
    assert publish_progress(draft).done
    draft.review_status = "declined"
    assert publish_progress(draft).next_action == "查看审核结果"


def test_unknown_review_status_falls_back_to_refresh():
    step = publish_progress(
        Draft(
            bvid="BV1xx411c7mD",
            tuf_record_id="71967",
            review_status="something-else",
        )
    )
    assert step.next_action == "刷新审核状态"
