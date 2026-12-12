from app.motions import decision, primary_index


def test_carried_motion_to_deny_is_a_denial():
    assert decision("passed", "Deny the request for a special use permit") == "denied"
    assert decision("passed", "Recommend denial of rezoning application Z-25-00770") == "denied"
    assert decision("passed", "Motion to defer the public hearing to Jan 12") == "deferred"
    assert decision("passed", "Approve the FY 2026 Carryover Review") == "passed"
    # a motion to deny that fails is just a failed motion
    assert decision("failed", "Deny the request") == "failed"


def test_failed_amendment_does_not_decide_the_item():
    motions = [("failed", "Amendment to remove $900,000 for Chantilly Arts Hub"),
               ("passed", "Approve FY 2026 Carryover Review package")]
    assert primary_index(motions) == 1


def test_last_carried_main_motion_decides():
    motions = [("passed", "Deny the request for a special use permit"),
               ("passed", "Recommend denial of rezoning application")]
    assert primary_index(motions) == 1
    assert primary_index([("failed", "Approve X")]) == 0
    assert primary_index([]) is None
