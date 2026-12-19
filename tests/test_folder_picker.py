import json
import pytest
from tab.ticket_folder import scan_folder, selected_paths


def test_nested_selection_and_change_detection(tmp_path):
    folder = tmp_path / "日场"
    folder.mkdir()
    p = folder / "ticket.JSON"
    data = dict(
        detail="日场",
        project_id=1,
        count=1,
        sku_id=1,
        screen_id=1,
        pay_money=1,
        buyer="demo",
        tel="example",
        buyer_info=[dict(name="demo", personal_id="sample")],
        deliver_info=dict(name="demo", tel="example", addr_id=1, addr="demo"),
        cookies=[dict(name="example", value="test-only")],
    )
    p.write_text(json.dumps(data), encoding="utf-8-sig")
    (folder / "unrelated.json").write_text('{"cookies_path":"missing"}')
    scan = scan_folder(str(tmp_path))
    assert len(scan.entries) == 1 and scan.skipped == 1
    assert "test-only" not in str(scan.choices())
    picked = selected_paths(scan, list(scan.entries), [])[0]
    assert picked.task_name == "日场"
    with pytest.raises(ValueError):
        selected_paths(scan, ["invalid"], [])
    p.write_text(json.dumps(dict(data, count=2)))
    with pytest.raises(ValueError):
        picked.verified()
