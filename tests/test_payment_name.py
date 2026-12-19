from task.task_display import task_name_from_path, save_payment_qr


def test_task_display_uses_parent_and_isolates_qr_files(tmp_path):
    name = task_name_from_path(tmp_path / "日场" / "票.json")
    assert name == "日场"
    a, b = [
        save_payment_qr("https://example.invalid", name, tmp_path) for _ in range(2)
    ]
    assert a != b and a.name == b.name == "日场.png"
    assert a.is_file() and b.is_file()
    assert save_payment_qr("test", "CON", tmp_path).name == "_CON.png"
    assert save_payment_qr("test", "../A", tmp_path).parent.parent == tmp_path
